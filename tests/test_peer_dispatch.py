"""Exercise the existing conversation and approval lifecycles for remote work."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from human_agent.adapters.collaboration.observations import chart_artifacts, has_verified_chart_artifact
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType, BrainDecision, EventKind, NeuralEvent, OrganResult, PeerCandidate, PeerProfile, SignalLamp,
)


class PeerModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class PeerDispatchTests(unittest.IsolatedAsyncioTestCase):
    def test_public_data_specialty_uses_a_real_scoped_chart_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "data.csv").write_text("标签,计数\n类别一,2\n", encoding="utf-8")
            (workspace / "fake.svg").write_text("任意字符串", encoding="utf-8")
            self.assertEqual(chart_artifacts("请整理普通说明", ["data.csv"]), ())
            self.assertTrue(has_verified_chart_artifact(workspace, chart_artifacts("请生成图表", ["data.csv"])))
            self.assertFalse(has_verified_chart_artifact(workspace, ("fake.svg",)))

    async def test_peer_advice_cannot_access_write_or_command_tools_and_does_not_earn_credit(self):
        with tempfile.TemporaryDirectory() as tmp:
            share = Path(tmp) / "share"
            share.mkdir()
            audit = Path(tmp) / "private"
            self.assertEqual(
                {tool.name for tool in build_workspace_tools(share, "peer")},
                {"list_workspace_dir", "rg_search", "read_file_slice"},
            )
            model = PeerModel(responses=[AIMessage("建议把检查步骤写成可执行的短清单。")])
            runtime = LangGraphSubAgentRuntime(share, api_key="test", logs_dir=audit)
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                result = await runtime.run_task(
                    task_id="peer_test", organ_id="peer", system_skill_md="", instruction="怎样写检查步骤？",
                    toolset_kind="peer",
                )
            self.assertTrue(result.success)
            self.assertIsNone(result.learning_outcome)
            self.assertEqual(list(share.iterdir()), [])
            self.assertTrue((audit / "peer_test_react_trace.json").is_file())

    async def test_peer_consultation_reads_a_named_shared_file_before_model_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            share = Path(tmp) / "share"
            share.mkdir()
            (share / "规格.md").write_text("回归批次 KB-174 已冻结。", encoding="utf-8")
            model = PeerModel(responses=[AIMessage("冻结编号是 KB-174。")])
            runtime = LangGraphSubAgentRuntime(share, api_key="test", logs_dir=Path(tmp) / "audit")
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                result = await runtime.run_task(
                    task_id="peer_material", organ_id="peer", system_skill_md="", instruction="说明冻结编号。",
                    toolset_kind="peer", source_needed="规格.md",
                )
            self.assertTrue(result.success)
            self.assertTrue(result.learning_outcome)
            self.assertIn("KB-174", result.one_line_summary)
            self.assertEqual([item.name for item in share.iterdir()], ["规格.md"])

    async def test_remote_payload_is_held_then_the_exact_ticket_runs_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            system = assemble_system(Path(tmp), enable_dashboard=False)
            org = Mock(organ_id="peer_space_remote", display_name="Atlas", skill_doc_path=None)
            org.execute = AsyncMock(side_effect=lambda ticket: OrganResult(ticket.task_id, org.organ_id, True, "核验完成"))
            peers = Mock()
            peers.candidates.return_value = []
            peers.organ.return_value = org
            system.brain.set_peer_collaboration(peers)
            events = []
            finished = asyncio.Event()

            def capture(event):
                events.append(event)
                if event.kind == EventKind.ORGAN_RESULT:
                    finished.set()

            system.bus.tap(capture)
            system.bus.start()
            try:
                proposal = BrainDecision(
                    ActionType.ASK_PEER, "交给 Atlas 协助。", "atlas", "查看共享指南。", source_needed="共享指南.md",
                )
                with patch.object(system.brain._llm, "decide", return_value=proposal):
                    await system.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "请外援帮我核对指南。"},
                    ))
                    await system.bus.drain_until_idle()
                [hold] = system.brain.get_status_snapshot()["held_approvals"]
                self.assertEqual(hold["organ_name"], "Atlas")
                self.assertEqual(hold["matched_rule"], "peer_consultation")
                self.assertIn("共享指南.md", hold["instruction"])
                org.execute.assert_not_awaited()

                approval = {"task_id": hold["task_id"], "approved": True}
                for _ in range(2):
                    await system.bus.publish(NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test", approval))
                await asyncio.wait_for(finished.wait(), 2)
                await system.bus.drain_until_idle()
                org.execute.assert_awaited_once()
                ticket = org.execute.await_args.args[0]
                self.assertEqual((ticket.instruction, ticket.source_needed), ("查看共享指南。", "共享指南.md"))
                self.assertEqual(ticket.task_id, hold["task_id"])
                recent = system.brain.get_status_snapshot()["recent_tasks"][0]
                self.assertEqual(recent["status"], "completed")
                self.assertEqual(recent["acceptance"]["outcome"], "unknown")
                self.assertTrue(recent["acceptance"]["manual_review"])
            finally:
                await system.bus.stop()
                await system.brain.stop()
                system.telemetry.close()
                system.store.close()

    async def test_material_followup_reoffers_the_original_peer_and_requires_new_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            system = assemble_system(Path(tmp), enable_dashboard=False)
            org = Mock(organ_id="peer_atlas", display_name="Atlas", skill_doc_path=None)
            org.execute = AsyncMock(side_effect=lambda ticket: OrganResult(
                ticket.task_id, org.organ_id, False, "请补充回归规格。", needs_input=True,
            ))
            profile = PeerCandidate(PeerProfile("atlas", "Atlas"), "testing", .9, .7, "测试专长")
            peers = Mock()
            peers.candidates.side_effect = lambda text: [profile] if "测试" in text else []
            peers.organ.return_value = org
            system.brain.set_peer_collaboration(peers)
            snapshots = []
            finished = asyncio.Event()
            system.bus.tap(lambda ev: finished.set() if ev.kind == EventKind.ORGAN_RESULT else None)

            async def decide(desktop):
                snapshots.append(desktop)
                return BrainDecision(ActionType.ASK_PEER, "请 Atlas 核对。", "atlas", "核对回归规格。",
                                     source_needed="specs.md", peer_capability="testing")

            system.bus.start()
            try:
                with patch.object(system.brain._llm, "decide", side_effect=decide):
                    async def chat(text):
                        await system.bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": text}))
                        await system.bus.drain_until_idle()

                    await chat("请 Atlas 帮我核对回归测试。")
                    [first] = system.brain.get_status_snapshot()["held_approvals"]
                    await system.bus.publish(NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test", {
                        "task_id": first["task_id"], "approved": True,
                    }))
                    await asyncio.wait_for(finished.wait(), 2)
                    await system.bus.drain_until_idle()
                    await chat("文件在 specs.md")
                    self.assertEqual(snapshots[-1].available_peers, [profile])
                    [second] = system.brain.get_status_snapshot()["held_approvals"]
                    self.assertNotEqual(second["task_id"], first["task_id"])
                    org.execute.assert_awaited_once()
            finally:
                await system.bus.stop()
                await system.brain.stop()
                system.telemetry.close()
                system.store.close()
