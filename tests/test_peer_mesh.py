from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from human_agent.adapters.collaboration import WorkspacePeerService
from human_agent.adapters.peer_space import PeerSpaceSettings, build_peer_transport
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.peer_space.mesh_transport import MeshPeerTransport
from human_agent.contracts import PeerProfile, PeerReply
from human_agent.core.bus import NerveBus


class SettingsModesTest(unittest.TestCase):
    def test_room_hashes_are_mode_and_room_specific(self):
        local = PeerSpaceSettings(mode="lan")
        relay = PeerSpaceSettings(mode="relay", relay_url="ws://127.0.0.1:9876", room_code="123456")
        self.assertNotEqual(local.room_hash, relay.room_hash)
        with self.assertRaises(ValueError):
            PeerSpaceSettings(mode="relay", relay_url="ws://192.0.2.10", room_code="123456")

    def test_environment_is_opt_in_and_rejects_removed_or_invalid_settings(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(PeerSpaceSettings.from_env())
        with patch.dict(os.environ, {
            "HUMAN_AGENT_SPACE_MODE": "lan",
            "HUMAN_AGENT_INSTANCE_NAME": "罗小宁",
            "HUMAN_AGENT_INSTANCE_TITLE": "审阅专员",
            "HUMAN_AGENT_INSTANCE_CAPABILITIES": " legal, research, legal ",
        }, clear=True):
            settings = PeerSpaceSettings.from_env()
        self.assertIsNotNone(settings)
        assert settings is not None
        self.assertEqual(settings.mode, "lan")
        self.assertEqual(settings.space_name, "office")
        self.assertEqual(settings.instance_name, "罗小宁")
        self.assertEqual(settings.instance_title, "审阅专员")
        self.assertEqual(settings.instance_capabilities, ("legal", "research"))
        with self.assertRaises(ValueError):
            PeerSpaceSettings(mode="redis")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            PeerSpaceSettings(space_name="other:room")
        with self.assertRaises(ValueError):
            PeerSpaceSettings(instance_capabilities=("unknown",))


class PeerStatusTest(unittest.TestCase):
    def test_basic_discovered_profile_is_visible_without_claiming_expertise(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = SQLiteGraphStore(":memory:")
            self.addCleanup(graph.close)
            wire = Mock()
            wire.status.return_value = {"enabled": True, "connected": True, "instance_id": "local"}
            wire.peers.return_value = (PeerProfile("remote", "Fixture"),)
            wire.observations.return_value = ()
            with patch("human_agent.adapters.collaboration.service.build_peer_transport", return_value=wire):
                service = WorkspacePeerService(PeerSpaceSettings(mode="lan"), workspace=Path(directory),
                                               graph=graph, bus=NerveBus(), on_progress=lambda *_: None)
            self.assertEqual([p["name"] for p in service.status()["online_peers"]], ["Fixture"])
            self.assertEqual(service.candidates("请找资料"), [])


class RequestValidationTest(unittest.TestCase):
    def test_oversized_deadline_rejected_without_raising_overflow(self):
        self.assertFalse(MeshPeerTransport._valid_request({
            "instruction": "fixture", "deadline": 1 << 1024, "capability": "research",
        }))


class MeshDeliveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_same_request_is_delivered_once_and_can_be_replayed_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            calls = []
            state = root / "private"
            shared = {"mode": "lan", "space_name": "test-" + uuid4().hex, "lan_interfaces": ("127.0.0.1",),
                      "request_timeout": 8}
            settings_a = PeerSpaceSettings(**shared, instance_name="Fixture A")
            settings_b = PeerSpaceSettings(**shared, instance_name="Fixture B")
            (root / "a").mkdir()
            (root / "b").mkdir()
            sender = build_peer_transport(settings_a, root / "a", state_root=state)
            receiver = build_peer_transport(settings_b, root / "b", state_root=state)
            self.addAsyncCleanup(sender.close)
            self.addAsyncCleanup(receiver.close)

            async def answer(request):
                calls.append(request.request_id)
                return PeerReply(True, "fixture result", verified=True)

            await receiver.start(answer)
            await sender.start(answer)
            async with asyncio.timeout(12):
                while not sender.peers() or not receiver.peers():
                    await asyncio.sleep(0.05)
            peer_id = str(receiver.status()["instance_id"])
            self.assertEqual([peer.peer_id for peer in sender.peers()], [peer_id])
            self.assertEqual([peer.peer_id for peer in receiver.peers()], [sender.status()["instance_id"]])
            with sender._db:
                sender._db.execute("UPDATE mesh_peers SET seen=?", (time.time() - 49 * 3600,))
            sender._prune(time.time())
            self.assertEqual(sender.peers()[0].peer_id, peer_id)
            observed = []
            reply = await sender.delegate(peer_id, "task_a", "fixture command", "research",
                                          on_progress=observed.append)
            self.assertEqual(reply, PeerReply(True, "fixture result", verified=True))
            self.assertIn("queued", observed)
            self.assertEqual(calls, ["task_a"])
            ok = await sender.publish_observation("verified_case", "testing")
            self.assertTrue(ok)
            async with asyncio.timeout(8):
                while not receiver.observations():
                    await asyncio.sleep(0.05)
            self.assertEqual(receiver.observations()[0].capability, "testing")
            await sender.close()
            restored = build_peer_transport(settings_a, root / "a", state_root=state)
            self.addAsyncCleanup(restored.close)
            await restored.start(answer)
            self.assertEqual(restored.status()["instance_id"], sender.status()["instance_id"])
            reply = await restored.delegate(peer_id, "task_a", "fixture command", "research")
            self.assertEqual(reply.text, "fixture result")
            self.assertEqual(calls, ["task_a"])
            conflict = await restored.delegate(peer_id, "task_a", "different", "research")
            self.assertFalse(conflict.success)
