from __future__ import annotations

import asyncio
import os
import socket
import unittest
from collections.abc import Callable
from unittest.mock import patch
from uuid import uuid4

try:
    from redis.asyncio import Redis
except ModuleNotFoundError as exc:
    if exc.name != "redis":
        raise
    raise unittest.SkipTest("Redis compatibility requires the redis extra") from exc

from human_agent.adapters.peer_space import PeerSpaceSettings, RedisPeerSpace
from human_agent.contracts import PeerReply, PeerRequest


REDIS_URL = os.getenv("HUMAN_AGENT_TEST_REDIS_URL", "")


async def _wait_for(predicate: Callable[[], bool], timeout: float = 6) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def _unused_handler(request: PeerRequest) -> PeerReply:
    raise AssertionError("A request was delivered to an unrelated peer")


class TestPeerSpaceSettings(unittest.IsolatedAsyncioTestCase):
    def test_environment_is_opt_in_and_announces_configured_profile(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(PeerSpaceSettings.from_env())
        with patch.dict(os.environ, {
            "HUMAN_AGENT_SPACE_URL": "redis://127.0.0.1:6379",
            "HUMAN_AGENT_INSTANCE_ID": "case-review",
            "HUMAN_AGENT_INSTANCE_NAME": "罗小宁",
            "HUMAN_AGENT_INSTANCE_TITLE": "审阅专员",
            "HUMAN_AGENT_INSTANCE_CAPABILITIES": " legal, research, legal ",
        }, clear=True):
            settings = PeerSpaceSettings.from_env()
        self.assertEqual(settings.space_name, "office")
        self.assertEqual(settings.instance_id, "case-review")
        self.assertEqual(settings.instance_name, "罗小宁")
        self.assertEqual(settings.instance_title, "审阅专员")
        self.assertEqual(settings.instance_capabilities, ("legal", "research"))

    def test_invalid_room_identity_and_capability_are_rejected(self):
        with self.assertRaises(ValueError):
            PeerSpaceSettings("redis://localhost", "other:room")
        with self.assertRaises(ValueError):
            PeerSpaceSettings("redis://localhost", "correct", instance_capabilities=("unknown",))

    async def test_unavailable_broker_does_not_block_start_or_leak_url(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            url = f"redis://:secret-transport-test@127.0.0.1:{port}"
            peer = RedisPeerSpace(PeerSpaceSettings(url, "offline", request_timeout=0.5))
            self.addAsyncCleanup(peer.close)
            await asyncio.wait_for(peer.start(_unused_handler), 0.1)
            await _wait_for(lambda: peer.status()["state"] == "unavailable")
            self.assertFalse(await peer.wait_until_connected(0.05))
            self.assertNotIn("secret-transport-test", repr(peer.status()))
            self.assertFalse((await peer.delegate("elsewhere", "offline", "approved", "research")).success)


@unittest.skipUnless(REDIS_URL, "Set HUMAN_AGENT_TEST_REDIS_URL to a disposable Redis 7 instance")
class TestRedisPeerSpace(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.room = f"test-{uuid4().hex}"
        self.broker = Redis.from_url(REDIS_URL, decode_responses=True)
        self.addAsyncCleanup(self.broker.aclose)

    async def make_peer(
        self, peer_id, *, handler=_unused_handler, request_timeout=8, room=None, online=True, url=REDIS_URL, **profile
    ):
        settings = PeerSpaceSettings(
            url, peer_id, space_name=room or self.room, request_timeout=request_timeout, **profile
        )
        peer = RedisPeerSpace(settings)
        self.addAsyncCleanup(peer.close)
        await peer.start(handler)
        if online:
            self.assertTrue(await peer.wait_until_connected(6))
        return peer

    async def test_directory_and_public_outcomes_stay_inside_the_room(self):
        sender = await self.make_peer("sender")
        peer = await self.make_peer(
            "colleague", instance_name="小王", instance_title="图表专员", instance_capabilities=("data_analysis",)
        )
        outsider = await self.make_peer("outsider", room=f"{self.room}-different")
        await _wait_for(lambda: len(sender.peers()) == 1)
        profile, = sender.peers()
        self.assertEqual((profile.peer_id, profile.name, profile.title), ("colleague", "小王", "图表专员"))
        self.assertEqual(profile.capabilities, ("data_analysis",))
        self.assertEqual(outsider.peers(), ())

        self.assertTrue(await peer.publish_observation("evidence-1", "testing"))
        self.assertTrue(await peer.publish_observation("evidence-1", "testing"))
        self.assertFalse(await peer.publish_observation("source data belongs in a private request", "testing"))
        await _wait_for(lambda: len(sender.observations()) == 1)
        observation, = sender.observations()
        self.assertEqual((observation.peer_id, observation.observation_id, observation.capability),
                         ("colleague", "evidence-1", "testing"))
        self.assertEqual(outsider.observations(), ())

        stream = f"human-agent:space:v1:{{{self.room}}}:observations"
        entry, = await self.broker.xrange(stream)
        self.assertEqual(entry[1], {
            "peer_id": "colleague", "observation_id": "evidence-1", "capability": "testing"
        })
        await peer.close()
        await _wait_for(lambda: sender.peers() == ())
        self.assertEqual(sender.known_peers(), (profile,))
        await sender.close()
        restarted = await self.make_peer("sender")
        self.assertEqual(restarted.peers(), ())
        self.assertEqual(restarted.known_peers(), (profile,))

    async def test_direct_dialog_preserves_approved_text_and_deduplicates_request(self):
        sender = await self.make_peer("sender")
        requests = []

        async def receive(request):
            requests.append(request)
            await asyncio.sleep(0.05)
            return PeerReply(True, "已核对", verified=True)

        await self.make_peer("colleague", handler=receive)
        await self.make_peer("bystander")
        stages = []
        approved = "  只审阅这个已经批准的指令。\n"
        arguments = ("colleague", "request-1", approved, "legal", "请提供条款编号")
        first, duplicate = await asyncio.gather(
            sender.delegate(*arguments, on_progress=stages.append),
            sender.delegate(*arguments),
        )
        self.assertEqual(first, PeerReply(True, "已核对", verified=True))
        self.assertEqual(duplicate, first)
        self.assertEqual(stages, ["queued", "running"])
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual((request.requester_id, request.peer_id, request.request_id),
                         ("sender", "colleague", "request-1"))
        self.assertEqual((request.instruction, request.source_needed),
                         (approved, "请提供条款编号"))
        changed = await sender.delegate("colleague", "request-1", "变更范围", "legal")
        self.assertFalse(changed.success)
        self.assertFalse((await sender.delegate("missing", "request-2", approved, "legal")).success)
        self.assertEqual(len(requests), 1)

    async def test_interleaved_requests_keep_their_own_results(self):
        sender = await self.make_peer("sender")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def receive(request):
            if request.request_id == "slow":
                entered.set()
                await release.wait()
            return PeerReply(True, request.instruction, verified=True)

        await self.make_peer("colleague", handler=receive)
        slow = asyncio.create_task(sender.delegate("colleague", "slow", "第一个问题", "research"))
        await asyncio.wait_for(entered.wait(), 3)
        try:
            fast = await asyncio.wait_for(sender.delegate("colleague", "fast", "第二个问题", "testing"), 3)
            self.assertEqual(fast.text, "第二个问题")
            self.assertFalse(slow.done())
        finally:
            release.set()
        self.assertEqual((await slow).text, "第一个问题")

    async def test_resp3_streams_deliver_a_direct_request(self):
        url = REDIS_URL + ("&" if "?" in REDIS_URL else "?") + "protocol=3"

        async def receive(request):
            return PeerReply(True, request.instruction)

        sender = await self.make_peer("sender", url=url)
        await self.make_peer("colleague", handler=receive, url=url)
        self.assertEqual(
            await sender.delegate("colleague", "resp3", "核对正文", "research"),
            PeerReply(True, "核对正文"),
        )

    async def test_cancelled_progress_callback_preserves_the_result(self):
        sender = await self.make_peer("sender")

        async def receive(request):
            return PeerReply(True, request.instruction)

        async def cancelled_progress(_stage):
            callback = asyncio.get_running_loop().create_future()
            callback.cancel()
            await callback

        await self.make_peer("colleague", handler=receive)
        self.assertEqual(
            await sender.delegate("colleague", "cancelled", "核对正文", "research", on_progress=cancelled_progress),
            PeerReply(True, "核对正文"),
        )
        self.assertEqual(sender.status()["progress_callback_errors"], 2)

    async def test_only_one_process_can_hold_identity_and_takeover_recovers_pending(self):
        sender = await self.make_peer("sender")
        entered = asyncio.Event()
        calls = []

        async def interruptible(request):
            calls.append(request.request_id)
            entered.set()
            await asyncio.Event().wait()

        original = await self.make_peer("colleague", handler=interruptible)
        standby = await self.make_peer("colleague", online=False)
        await _wait_for(lambda: standby.status()["state"] == "duplicate_id")
        request = asyncio.create_task(sender.delegate("colleague", "interrupted", "approved", "research"))
        await asyncio.wait_for(entered.wait(), 3)
        await original.close()
        await _wait_for(lambda: standby.status()["connected"])
        outcome = await asyncio.wait_for(request, 6)
        self.assertFalse(outcome.success)
        self.assertIn("中断", outcome.text)
        self.assertIs(outcome.verified, False)
        self.assertEqual(calls, ["interrupted"])

    async def test_handler_error_has_a_result_and_later_requests_keep_working(self):
        sender = await self.make_peer("sender")

        async def receive(request):
            if request.request_id == "error":
                raise RuntimeError("private local handler error")
            return PeerReply(False, "请补齐材料", needs_input=True)

        async def bad_progress(_stage):
            raise RuntimeError("private progress callback error")

        await self.make_peer("colleague", handler=receive)
        failure = await sender.delegate("colleague", "error", "approved", "research", on_progress=bad_progress)
        self.assertFalse(failure.success)
        self.assertNotIn("private", failure.text)
        self.assertEqual(sender.status()["progress_callback_errors"], 2)
        self.assertEqual(
            await sender.delegate("colleague", "needs-input", "approved", "research"),
            PeerReply(False, "请补齐材料", needs_input=True),
        )

    async def test_expired_pending_request_is_acknowledged_without_execution(self):
        sender = await self.make_peer("sender", request_timeout=1)
        calls = []

        async def receive(request):
            calls.append(request.request_id)
            return PeerReply(True, "已执行")

        prefix = f"human-agent:space:v1:{{{self.room}}}"
        inbox = f"{prefix}:inbox:colleague"
        lease = f"{prefix}:lease:colleague"
        await self.broker.xgroup_create(inbox, "recipient", id="0-0", mkstream=True)
        await self.broker.set(lease, "simulated-crashed-consumer", px=2_000)
        pending = asyncio.create_task(sender.delegate("colleague", "expiry", "approved", "research"))
        claimed = await self.broker.xreadgroup("recipient", "colleague", {inbox: ">"}, count=1, block=500)
        self.assertEqual(claimed[0][1][0][1]["request_id"], "expiry")
        await self.broker.delete(lease)
        expired = await pending
        self.assertFalse(expired.success)
        self.assertIsNone(expired.verified)
        await self.make_peer("colleague", handler=receive)
        self.assertEqual(await sender.delegate("colleague", "new", "approved", "research"),
                         PeerReply(True, "已执行"))
        async with asyncio.timeout(5):
            while (await self.broker.xpending(inbox, "recipient"))["pending"]:
                await asyncio.sleep(0.02)
        self.assertEqual(calls, ["new"])

    async def test_delivered_request_timing_out_records_negative_evidence(self):
        sender = await self.make_peer("sender", request_timeout=0.8)
        stages = []

        async def finish_or_block(request):
            if request.request_id == "quick":
                return PeerReply(True, "已核验", verified=True)
            await asyncio.Event().wait()

        await self.make_peer("colleague", handler=finish_or_block)
        success = await sender.delegate("colleague", "quick", "立即核对", "testing")
        self.assertIs(success.verified, True)
        expired = await sender.delegate("colleague", "slow", "较慢核对", "testing", on_progress=stages.append)
        self.assertEqual(stages, ["queued", "running"])
        self.assertFalse(expired.success)
        self.assertIs(expired.verified, False)

    async def test_missing_receipt_at_deadline_does_not_penalize_peer(self):
        sender = await self.make_peer("sender", request_timeout=0.8)
        running = asyncio.Event()

        async def block(_request):
            await asyncio.Event().wait()

        def progress(stage):
            if stage == "running":
                running.set()

        await self.make_peer("colleague", handler=block)
        pending = asyncio.create_task(
            sender.delegate("colleague", "missing", "核对正文", "research", on_progress=progress)
        )
        await asyncio.wait_for(running.wait(), 2)
        await self.broker.delete(f"human-agent:space:v1:{{{self.room}}}:dialog:sender:missing")
        expired = await pending
        self.assertFalse(expired.success)
        self.assertIsNone(expired.verified)
