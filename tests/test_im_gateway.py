"""Tests for Feishu / Telegram omnichannel IM gateway, HMAC verification, and Dashboard HTTP routes."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from human_agent.bootstrap import assemble_system
from human_agent.channels.im_gateway import IMChannelGateway, JSONIMChannelStore, compute_feishu_signature
from human_agent.channels.scheduler import UserScheduleManager
from human_agent.contracts import SECRET_MASK, EventKind, IMChannelConfig, NeuralEvent, SignalLamp, UserScheduleSpec
from human_agent.core.bus import NerveBus


class IMGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_routes_only_its_own_replies_to_original_destinations(self):
        with tempfile.TemporaryDirectory() as folder:
            sent = []
            delivered = asyncio.Event()

            async def receive(request):
                body = json.loads(request.content)
                sent.append((body["text"], body["chat_id"]))
                if len(sent) == 3:
                    delivered.set()
                return httpx.Response(200, json={"ok": True})

            bus = NerveBus()
            gateway = IMChannelGateway(
                store=JSONIMChannelStore(Path(folder) / "im.json"), bus=bus, http_transport=httpx.MockTransport(receive),
            )
            manager = UserScheduleManager(db_path=Path(folder) / "brain.db", bus=bus)
            scopes = []

            def capture(event):
                if event.kind == EventKind.USER_MESSAGE:
                    scopes.append({key: event.payload[key] for key in ("session_id", "request_id")})

            def channel(chat):
                gateway.upsert_channel(IMChannelConfig(
                    channel_id="ops", kind="telegram", display_name="Ops", bot_token="test", default_chat_id=chat,
                ))

            def reply(scope, text, **extra):
                bus.emit_nowait(NeuralEvent(EventKind.BRAIN_REPLY, SignalLamp.YELLOW, "supervisor",
                                            {**scope, "text": text, **extra}))

            bus.tap(capture)
            gateway.start()
            channel("123")
            try:
                spec = manager.upsert_schedule(UserScheduleSpec(
                    "daily", "日报", "检查进度", "0 9 * * *", session_id="work", deliver_to_im=True,
                ))
                await manager.trigger_now(spec.schedule_id)
                await manager.trigger_now(spec.schedule_id)
                first, second = scopes
                reply(first, "接单", dispatched_task_id="job")
                reply(second, "第二次")
                reply({"session_id": "work", "request_id": "web"}, "私人回复")
                reply({**first, "session_id": "other"}, "其他会话")
                reply(first, "交付", task_id="job")
                reply(first, "重复交付")
                await manager.trigger_now(spec.schedule_id)
                manager.delete_schedule(spec.schedule_id)
                reply({"session_id": "work", "request_id": "later"}, "删除后的普通对话")
                reply({"session_id": "work"}, "缺少请求编号")
                await asyncio.wait_for(delivered.wait(), 2)
                channel("456")
                reply(scopes[-1], "不能转给新的收件人")
            finally:
                await manager.stop()
                await gateway.stop()
            self.assertEqual(sent, [("接单", "123"), ("第二次", "123"), ("交付", "123")])

    async def test_schedule_in_an_im_session_cannot_bypass_opt_out_or_destination_change(self):
        with tempfile.TemporaryDirectory() as folder:
            sent = []

            async def receive(request):
                sent.append(json.loads(request.content)["content"]["text"])
                return httpx.Response(200, json={"code": 0})

            bus = NerveBus()
            gateway = IMChannelGateway(
                store=JSONIMChannelStore(Path(folder) / "im.json"), bus=bus, http_transport=httpx.MockTransport(receive),
            )
            gateway.start()
            self.addAsyncCleanup(gateway.stop)

            def configure(target):
                gateway.upsert_channel(IMChannelConfig(
                    channel_id="ops", kind="feishu", display_name="Ops", verification_token="test",
                    webhook_url=f"https://open.feishu.cn/open-apis/bot/v2/hook/{target}",
                ))

            configure("first")
            code, body = await gateway.handle_webhook("ops", {}, {
                "header": {"token": "test"}, "event": {
                    "sender": {"sender_id": {"open_id": "who"}},
                    "message": {"message_id": "m", "chat_id": "chat", "content": '{"text":"任务"}'},
                },
            })
            self.assertEqual(code, 200)
            for rid, enabled in [("off", False), ("on", True)]:
                scope = {"session_id": body["session_id"], "request_id": rid}
                bus.emit_nowait(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "user_schedule",
                                            {**scope, "deliver_to_im": enabled}))
                if enabled:
                    configure("second")
                bus.emit_nowait(NeuralEvent(EventKind.BRAIN_REPLY, SignalLamp.YELLOW, "supervisor", {**scope, "text": rid}))
            await gateway.stop()
            self.assertEqual(sent, [])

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
