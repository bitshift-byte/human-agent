"""Tests for Feishu / Telegram omnichannel IM gateway, HMAC verification, and Dashboard HTTP routes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from human_agent.bootstrap import assemble_system
from human_agent.channels.im_gateway import IMChannelGateway, JSONIMChannelStore, compute_feishu_signature
from human_agent.contracts import SECRET_MASK, EventKind, IMChannelConfig, NeuralEvent, SignalLamp
from human_agent.core.bus import NerveBus


class IMGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_feishu_telegram_inbound_auth_dedup_and_outbound_signing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = JSONIMChannelStore(root / "im.json")

            outbound_requests: list[tuple[str, dict]] = []

            async def _handler(request: httpx.Request) -> httpx.Response:
                outbound_requests.append((str(request.url), json.loads(request.content.decode("utf-8"))))
                return httpx.Response(200, json={"ok": True, "code": 0})

            bus = NerveBus()
            received_user_msgs: list[NeuralEvent] = []

            async def _on_user(ev: NeuralEvent) -> None:
                received_user_msgs.append(ev)

            bus.subscribe(EventKind.USER_MESSAGE, _on_user)
            gateway = IMChannelGateway(
                store=store,
                bus=bus,
                http_transport=httpx.MockTransport(_handler),
            )
            gateway.upsert_channel(IMChannelConfig(
                channel_id="feishu_ops",
                kind="feishu",
                display_name="Feishu Ops",
                webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/secret-hook-1234",
                verification_token="fs-verify-xyz",
                signing_secret="fs-sign-secret",
                allowed_sender_ids=["ou_allowed"],
            ))
            gateway.upsert_channel(IMChannelConfig(
                channel_id="tg_main",
                kind="telegram",
                display_name="Telegram Main",
                bot_token="123456:ABC_SECRET",
                verification_token="tg-header-secret",
                default_chat_id="998877",
                allowed_sender_ids=["10001"],
            ))

            # Secret masking & preservation
            masked = gateway.list_channels(mask_secrets=True)
            tg_masked = next(c for c in masked if c["channel_id"] == "tg_main")
            self.assertEqual(tg_masked["bot_token"], SECRET_MASK)
            gateway.upsert_channel(IMChannelConfig(
                channel_id="tg_main",
                kind="telegram",
                display_name="Telegram Updated",
                bot_token=SECRET_MASK,
                verification_token=SECRET_MASK,
                default_chat_id="998877",
                allowed_sender_ids=["10001"],
            ))
            self.assertEqual(store.get_channel("tg_main").bot_token, "123456:ABC_SECRET")

            bus.start()
            gateway.start()
            try:
                # 1. Feishu URL challenge
                code, bad_chal = await gateway.handle_webhook("feishu_ops", {}, {
                    "type": "url_verification", "token": "wrong", "challenge": "abc",
                })
                self.assertEqual(code, 403)
                code, ok_chal = await gateway.handle_webhook("feishu_ops", {}, {
                    "type": "url_verification", "token": "fs-verify-xyz", "challenge": "chal_123",
                })
                self.assertEqual((code, ok_chal), (200, {"challenge": "chal_123"}))

                # 2. Feishu unauthorized sender rejected
                code, _ = await gateway.handle_webhook("feishu_ops", {}, {
                    "header": {"token": "fs-verify-xyz"},
                    "event": {
                        "sender": {"sender_id": {"open_id": "ou_stranger"}},
                        "message": {"message_id": "m0", "chat_id": "oc_1", "content": '{"text":"hi"}'},
                    },
                })
                self.assertEqual(code, 403)

                # 3. Feishu authorized inbound & deduplication
                payload = {
                    "header": {"token": "fs-verify-xyz"},
                    "event": {
                        "sender": {"sender_id": {"open_id": "ou_allowed"}},
                        "message": {"message_id": "m1", "chat_id": "oc_1", "content": '{"text":"查一下服务状态"}'},
                    },
                }
                code1, body1 = await gateway.handle_webhook("feishu_ops", {}, payload)
                code2, body2 = await gateway.handle_webhook("feishu_ops", {}, payload)
                self.assertEqual(code1, 200)
                self.assertEqual(code2, 200)
                self.assertTrue(body2.get("duplicate"))
                await bus.drain_until_idle()
                self.assertEqual(len(received_user_msgs), 1)
                fs_session = body1["session_id"]

                # 4. Outbound BRAIN_REPLY & SPINAL_HOLD relay to Feishu with valid HMAC signature
                await bus.publish(NeuralEvent(EventKind.BRAIN_REPLY, SignalLamp.GREEN, "supervisor", {
                    "session_id": fs_session, "text": "所有指标正常。",
                }))
                await bus.publish(NeuralEvent(EventKind.SPINAL_HOLD, SignalLamp.RED, "spinal_guard", {
                    "session_id": fs_session, "organ_name": "代码手", "reason": "危险删除命令需要批准",
                }))
                await gateway.stop()

                self.assertEqual(len(outbound_requests), 2)
                fs_url, fs_body1 = outbound_requests[0]
                self.assertIn("secret-hook-1234", fs_url)
                self.assertEqual(
                    fs_body1["sign"],
                    compute_feishu_signature("fs-sign-secret", fs_body1["timestamp"]),
                )
                self.assertEqual(fs_body1["content"]["text"], "所有指标正常。")
                self.assertIn("需要审批", outbound_requests[1][1]["content"]["text"])

                # 5. Telegram webhook secret token + inbound -> outbound sendMessage
                gateway.start()
                tg_code, _ = await gateway.handle_webhook(
                    "tg_main",
                    {"x-telegram-bot-api-secret-token": "wrong"},
                    {"message": {"message_id": 7, "from": {"id": 10001}, "chat": {"id": 555}, "text": "hello"}},
                )
                self.assertEqual(tg_code, 403)
                tg_ok, tg_body = await gateway.handle_webhook(
                    "tg_main",
                    {"X-Telegram-Bot-Api-Secret-Token": "tg-header-secret"},
                    {"message": {"message_id": 7, "from": {"id": 10001}, "chat": {"id": 555}, "text": "hello tg"}},
                )
                self.assertEqual(tg_ok, 200)
                await bus.publish(NeuralEvent(EventKind.BRAIN_REPLY, SignalLamp.GREEN, "supervisor", {
                    "session_id": tg_body["session_id"], "text": "TG 已收到。",
                }))
                await gateway.stop()
                tg_url, tg_out = outbound_requests[-1]
                self.assertEqual(tg_url, "https://api.telegram.org/bot123456:ABC_SECRET/sendMessage")
                self.assertEqual(tg_out["chat_id"], "555")
                self.assertEqual(tg_out["text"], "TG 已收到。")
            finally:
                await gateway.stop()
                await bus.stop()

    async def test_dashboard_http_im_channels_and_webhook_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, db_path=root / "brain.db", port=0, include_user_skills=False)
            assert app.dashboard is not None
            assert app.im_gateway is not None
            app.bus.start()
            if hasattr(app.im_gateway, "start"):
                app.im_gateway.start()
            await app.dashboard.start()
            base_url = f"http://127.0.0.1:{app.dashboard.bound_port}"
            try:
                async with httpx.AsyncClient(trust_env=False, base_url=base_url) as client:
                    post_ch = await client.post("/api/im/channels", json={
                        "channel_id": "feishu_http",
                        "kind": "feishu",
                        "display_name": "HTTP Feishu",
                        "verification_token": "tok_http_123",
                        "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/abcdef1234",
                    })
                    self.assertEqual(post_ch.status_code, 201)
                    self.assertEqual(post_ch.json()["channel"]["verification_token"], SECRET_MASK)

                    chal = await client.post("/api/im/webhook/feishu_http", json={
                        "type": "url_verification",
                        "token": "tok_http_123",
                        "challenge": "pong_99",
                    })
                    self.assertEqual(chal.status_code, 200)
                    self.assertEqual(chal.json()["challenge"], "pong_99")

                    del_ch = await client.delete("/api/im/channels/feishu_http")
                    self.assertEqual(del_ch.status_code, 200)
            finally:
                await app.dashboard.stop()
                if hasattr(app.im_gateway, "stop"):
                    await app.im_gateway.stop()
                await app.bus.stop()
                app.store.close()


if __name__ == "__main__":
    unittest.main()
