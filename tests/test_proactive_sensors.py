from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from human_agent.adapters.sensors import WorkspaceProbe, parse_webhook
from human_agent.channels.im_gateway import IMChannelGateway, JSONIMChannelStore
from human_agent.contracts import EventKind, IMChannelConfig, ObservationSourceKind
from human_agent.core.bus import NerveBus


class ProactiveSensorsTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_receipt_is_bounded_and_cannot_follow_a_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            log = workspace / "application.log"
            log.write_text('ERROR Authorization: Bearer fake-credential\n', encoding="utf-8")
            probe = WorkspaceProbe(workspace, logs=["application.log"], test_reports=[])
            signals = await probe.collect()
            self.assertEqual(len(signals), 1)
            self.assertEqual(signals[0].source_kind, ObservationSourceKind.LOG_ANOMALY)
            self.assertNotIn("fake-credential", signals[0].summary)
            self.assertNotIn("fake-credential", await probe.read(signals[0]))
            self.assertEqual(await probe.collect(), [])
            outside = root / "outside.log"
            outside.write_text("private", encoding="utf-8")
            log.unlink()
            log.symlink_to(outside)
            self.assertEqual(await probe.read(signals[0]), "")
            with self.assertRaises(ValueError):
                parse_webhook({"source_id": "ci", "title": "门铃", "summary": "信号",
                               "evidence_path": "../outside.log"}, probe.reference)

    async def test_git_probe_reads_index_metadata_without_triggering_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git = ["git", "-C", tmp]
            subprocess.run([*git, "init", "-q"], check=True)
            (root / "feature.txt").write_text("before\n", encoding="utf-8")
            subprocess.run([*git, "add", "feature.txt"], check=True)
            subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                            "commit", "-qm", "baseline"], check=True)
            # The probe reads stat data even when Git could transform contents in an ordinary diff.
            (root / ".gitattributes").write_text("feature.txt filter=disabled_test\n", encoding="utf-8")
            subprocess.run([*git, "config", "filter.disabled_test.clean", "false"], check=True)
            subprocess.run([*git, "config", "filter.disabled_test.required", "true"], check=True)
            (root / "feature.txt").write_text("after update\n", encoding="utf-8")
            probe = WorkspaceProbe(root, logs=[], test_reports=[])
            signals = await probe.collect()
            self.assertEqual(len(signals), 1)
            self.assertIn("1 个已跟踪路径", signals[0].summary)
            self.assertNotIn("after update", await probe.read(signals[0]))

    async def test_telegram_group_ambient_and_direct_mentions_take_different_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = NerveBus()
            user_handler, observer = AsyncMock(), AsyncMock()
            bus.subscribe(EventKind.USER_MESSAGE, user_handler)
            bus.subscribe(EventKind.OBSERVATION_RECEIVED, observer)
            gateway = IMChannelGateway(store=JSONIMChannelStore(Path(tmp) / "im.json"), bus=bus)
            gateway.upsert_channel(IMChannelConfig("tg", "telegram", "验收", bot_mention_id="fixture_bot"))
            bus.start()
            try:
                for identifier, message in ((31, "构建情况"), (32, "@fixture_bot 请查构建")):
                    code, response = await gateway.handle_webhook("tg", {}, {"message": {
                        "message_id": identifier, "chat": {"id": -9, "type": "group"},
                        "from": {"id": 1}, "text": message,
                    }})
                    self.assertEqual(code, 200)
                    self.assertEqual(response.get("ambient", False), identifier == 31)
                await bus.drain_until_idle()
                user_handler.assert_awaited_once()
                observer.assert_awaited_once()
            finally:
                await bus.stop()
