"""Regression tests for all root causes observed in the 2026-12-20 weekly-report session."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.langgraph_runner.runner import LangGraphSubAgentRuntime
from human_agent.contracts import (
    ActionType,
    ActiveTaskItem,
    BrainDecision,
    DesktopSnapshot,
    EventKind,
    NeuralEvent,
    OrganCapabilityProfile,
    OrganResult,
    OrganTicket,
    SignalLamp,
    TopicRouteDecision,
    VerifiedFile,
)
from human_agent.core.bus import NerveBus
from human_agent.core.cognition import GlobalDelivery
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.supervisor import SupervisorBrain


class _ScriptedChatModel:
    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self._idx = 0

    def bind_tools(self, tools, **kwargs):
        return self

    async def ainvoke(self, messages, config=None, **kwargs):
        msg = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return msg


class _StubOrgan:
    organ_id = "organ_search_eyes"
    display_name = "检索专员"
    core_summary = "只读检索与整理报告"
    capability_profile = OrganCapabilityProfile.RESEARCH_READONLY
    skill_doc_path = ""
    trigger_cues = ("周报", "目录", "检索")
    available = True

    def __init__(self, result_factory) -> None:
        self._result_factory = result_factory

    def describe_availability(self) -> dict[str, object]:
        return {"available": True, "reason": ""}

    async def execute(self, ticket: OrganTicket, bus: NerveBus | None = None) -> OrganResult:
        return self._result_factory(ticket)


class _ScriptedBrainLLM:
    provider_name = "scripted-brain"
    review_enabled = False

    def __init__(self) -> None:
        self.snapshots: list[DesktopSnapshot] = []
        self.decisions: list[BrainDecision] = []
        self.routes: list[TopicRouteDecision | None] = []

    async def route_topic(self, text: str, summaries) -> TopicRouteDecision | None:
        return self.routes.pop(0) if self.routes else None

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        self.snapshots.append(desktop)
        return self.decisions.pop(0)


class TestGlobalDeliveryInstructionAndDirectoryTargets(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(self.db.close)
        self.store = self.db.open_conversations()
        self.store.create_session("s1")
        self.gate = GlobalDelivery(self.store, "p", AcceptanceVerifier(self.root))
        (self.root / "data/artifacts/92eeb28d-072").mkdir(parents=True)
        (self.root / "data/artifacts/req1").mkdir(parents=True)
        (self.root / "docs").mkdir(parents=True)

    def _file_result(self, task_id: str, rel_path: str, data: bytes) -> OrganResult:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        vf = VerifiedFile(rel_path, digest, ())
        return OrganResult(
            task_id, "organ_search_eyes", True, "已生成周报。",
            artifact_paths=[rel_path], file_readback=lambda: vf,
        )

    def test_extracts_concrete_target_from_instruction_when_scope_paths_empty(self) -> None:
        ticket = OrganTicket(
            "task_turn6",
            "organ_search_eyes",
            "整理本周研发进展周报，保存为 data/artifacts/92eeb28d-072/weekly_report.md。",
            expected_result="file",
            scope_paths=[],
            session_id="s1",
            user_request="你不会自己找吗？",
            source_needed="docs/、2026-12-17-brain-optimization.md",
        )
        prepared = self.gate.prepare(ticket)
        self.assertEqual(
            prepared.routing["delivery"]["contract"]["targets"],
            ["data/artifacts/92eeb28d-072/weekly_report.md"],
        )
        res = self._file_result(
            "task_turn6", "data/artifacts/92eeb28d-072/weekly_report.md", b"# Weekly Report\n",
        )
        audit = self.gate.finish(prepared, res, {})
        self.assertEqual(audit["outcome"], "passed")
        self.assertEqual(audit["manifest"][0]["path"], "data/artifacts/92eeb28d-072/weekly_report.md")
        self.assertEqual(
            self.store.get_artifact("task_turn6", 0)[1],
            "sha256:" + hashlib.sha256(b"# Weekly Report\n").hexdigest(),
        )

    def test_open_filename_directory_target_and_security_checks(self) -> None:
        ticket = OrganTicket(
            "task_dir_ok",
            "organ_search_eyes",
            "整理周报，保存到 data/artifacts/req1/ 目录下，文件名以 _report.md 结尾。",
            expected_result="file",
            scope_paths=[],
            session_id="s1",
            user_request="所以目标没有完成，你就提前结束了",
        )
        prepared = self.gate.prepare(ticket)
        contract = prepared.routing["delivery"]["contract"]
        self.assertEqual(contract["targets"], [])
        self.assertEqual(contract["target_dirs"], ["data/artifacts/req1/"])

        # Valid verified write inside allowed dir passes.
        ok = self._file_result("task_dir_ok", "data/artifacts/req1/weekly_report.md", b"# Report\n")
        self.assertEqual(self.gate.finish(prepared, ok, {})["outcome"], "passed")

        # Write outside allowed dir is rejected.
        t_outside = self.gate.prepare(replace(ticket, task_id="task_dir_out"))
        outside = self._file_result("task_dir_out", "data/artifacts/other/weekly_report.md", b"# Report\n")
        self.assertNotEqual(self.gate.finish(t_outside, outside, {})["outcome"], "passed")

        # Missing readback is rejected.
        t_noread = self.gate.prepare(replace(ticket, task_id="task_dir_noread"))
        noread = OrganResult(
            "task_dir_noread", "organ_search_eyes", True, "ok",
            artifact_paths=["data/artifacts/req1/no_receipt.md"],
        )
        audit_noread = self.gate.finish(t_noread, noread, {})
        self.assertNotEqual(audit_noread["outcome"], "passed")
        self.assertIn("写入回执", audit_noread["checks"][-1]["detail"])

        # Mutated file on disk fails integrity verification.
        t_mut = self.gate.prepare(replace(ticket, task_id="task_dir_mut"))
        mut = self._file_result("task_dir_mut", "data/artifacts/req1/mut_report.md", b"original")
        (self.root / "data/artifacts/req1/mut_report.md").write_bytes(b"tampered")
        self.assertNotEqual(self.gate.finish(t_mut, mut, {})["outcome"], "passed")

        # Legacy pending contract omitting target_dirs falls back to data/artifacts/ safely.
        import json, time
        legacy_id = "task_dir_legacy"
        legacy_contract = {
            "inputs": {}, "kind": "file", "goal": "legacy", "targets": [],
            "review": False, "mode": "enforce", "version": 1, "required": ["path"],
        }
        legacy_row = {
            "root": legacy_id, "skill_id": "", "eligible": False, "risk": "unknown",
            "attempt": legacy_id, "nonce": "legacy_nonce", "generation": self.store.session_generation("s1"),
            "contract": legacy_contract, "round": 0, "writer": "organ_search_eyes",
            "started": int(time.time()), "group": "", "request": "",
        }
        with self.store.decision_scope("p", "s1", self.store.session_generation("s1")):
            self.store.put_decision("delivery_pending", legacy_id, legacy_row)
        t_legacy = replace(ticket, task_id=legacy_id, routing={"delivery": legacy_row})
        ok_legacy = self._file_result(legacy_id, "data/artifacts/req1/legacy_report.md", b"# Legacy\n")
        self.assertEqual(self.gate.finish(t_legacy, ok_legacy, {})["outcome"], "passed")


class TestContextEpochAsyncDeliveryAndGoalAnchor(unittest.IsolatedAsyncioTestCase):
    async def test_epoch_and_memory_receive_real_specialist_replies_and_preserve_initial_goal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem_store = SQLiteMemoryStore(root / "memory.db")
            graph_store = SQLiteGraphStore(root / "brain.db")
            self.addCleanup(mem_store.close)
            self.addCleanup(graph_store.close)
            engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            bus = NerveBus()
            llm = _ScriptedBrainLLM()

            brain = SupervisorBrain(
                bus=bus,
                store=graph_store,
                llm=llm,
                memory_engine=engine,
                project_key="proj",
                context_epoch_mode="on",
            )
            dir_summary = "1. `docs/` — 核心设计文档与计划\n2. `data/logs/` — 任务执行记录"
            brain._organs["organ_search_eyes"] = _StubOrgan(
                lambda ticket: OrganResult(
                    ticket.task_id, "organ_search_eyes", True, dir_summary,
                    deliverable_text=dir_summary,
                )
            )
            # Also seed an acceptance-checked needs_input scenario via review_coordinator
            llm.decisions = [
                BrainDecision(
                    ActionType.DISPATCH_ORGAN, "",
                    target_organ="organ_search_eyes",
                    organ_instruction="整理本周周报",
                    expected_result="inspect",
                ),
                BrainDecision(
                    ActionType.DISPATCH_ORGAN, "",
                    target_organ="organ_search_eyes",
                    organ_instruction="盘点工作目录",
                    expected_result="inspect",
                ),
                BrainDecision(ActionType.REPLY_NOW, "好的，按第 1 项 docs/ 目录继续整理周报。"),
            ]
            llm.routes = []

            sid = "s_weekly_epoch"
            # Turn 1: cold start with weekly report goal
            await brain._process_user_message(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                {"text": "帮我整理一份本周项目的研发进展周报。", "session_id": sid, "request_id": "req1"},
            ))
            # Simulate Turn 1 async specialist delivery (needs_input with unaccepted artifact)
            ctx = brain._context(sid)
            topic1 = llm.snapshots[-1].topic_id
            llm.routes = [
                TopicRouteDecision("continue", topic1, "", ""),
                TopicRouteDecision("continue", topic1, "", ""),
            ]
            ticket1 = OrganTicket(
                "t1", "organ_search_eyes", "整理周报", expected_result="file",
                session_id=sid, request_id="req1", topic_id=topic1,
                user_request="帮我整理一份本周项目的研发进展周报。",
            )
            task1 = ActiveTaskItem("t1", "organ_search_eyes", "检索专员", "running", session_id=sid, request_id="req1", topic_id=topic1)
            task1.acceptance = {"outcome": "unknown", "checks": [{"key": "publication", "status": "unknown", "detail": "待补材料"}]}
            brain._active_tasks["t1"] = task1
            await brain._review_coord.review_and_finish(
                ticket1,
                OrganResult("t1", "organ_search_eyes", False, "请告诉我本周文档目录。", needs_input=True, artifact_paths=["data/artifacts/unaccepted.md"]),
                task1,
            )
            await brain.wait_for_memory_writes(sid)

            # Turn 1's epoch turn should contain the real assistant question, not "交给检索专员处理。"
            epoch_turns = ctx.epoch.active_turns(topic1)
            self.assertTrue(any("请告诉我本周文档目录" in t["content"] for t in epoch_turns if t["role"] == "assistant"))
            self.assertFalse(any(t["content"] == "交给检索专员处理。" for t in epoch_turns))
            # Memory episode should also update to the question WITHOUT storing unaccepted artifact paths
            rows = mem_store._conn.execute(
                "SELECT assistant_text, artifact_paths_json FROM memory_episodes WHERE session_id=?", (sid,)
            ).fetchall()
            self.assertTrue(any("请告诉我本周文档目录" in r[0] and r[1] == "[]" for r in rows))

            # Turn 2: directory scan while preserving Turn 1's goal
            await brain._process_user_message(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                {"text": "看看有哪些正在工作的目录？", "session_id": sid, "request_id": "req2"},
            ))
            topic2 = llm.snapshots[-1].topic_id
            ticket2 = OrganTicket(
                "t2", "organ_search_eyes", "盘点目录", expected_result="inspect",
                session_id=sid, request_id="req2", topic_id=topic2,
                user_request="看看有哪些正在工作的目录？",
            )
            task2 = ActiveTaskItem("t2", "organ_search_eyes", "检索专员", "running", session_id=sid, request_id="req2", topic_id=topic2)
            brain._active_tasks["t2"] = task2
            await brain._review_coord.review_and_finish(
                ticket2,
                OrganResult("t2", "organ_search_eyes", True, dir_summary, deliverable_text=dir_summary),
                task2,
            )
            await brain.wait_for_memory_writes(sid)

            # Turn 3: "选择1" sees the real directory list AND Turn 1's goal is still intact
            await brain._process_user_message(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                {"text": "选择1", "session_id": sid, "request_id": "req3"},
            ))
            turn3_snap = llm.snapshots[-1]
            self.assertIn("帮我整理一份本周项目的研发进展周报。", turn3_snap.current_goal)
            assistant_history = [t["content"] for t in turn3_snap.recent_turns if t["role"] == "assistant"]
            self.assertTrue(any("1. `docs/`" in txt for txt in assistant_history))
            self.assertFalse(any(txt == "交给检索专员处理。" for txt in assistant_history))

            # Explicit revise_goal updates current_goal as expected
            llm.routes = [TopicRouteDecision("revise_goal", turn3_snap.topic_id, "改写目标", "改为仅输出三行摘要")]
            llm.decisions = [BrainDecision(ActionType.REPLY_NOW, "好的，已更新目标。")]
            await brain._process_user_message(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                {"text": "算了，改为仅输出三行摘要", "session_id": sid, "request_id": "req4"},
            ))
            self.assertEqual(llm.snapshots[-1].current_goal, "改为仅输出三行摘要")


class TestSourceConfirmationLoopBreakerAndSnapshot(unittest.IsolatedAsyncioTestCase):
    async def test_broad_source_scope_accepts_doc_and_rejects_boilerplate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            excerpt = "本周完成大脑机制优化建议稿与SQLite索引实测。"
            (root / "docs/plan.md").write_text(excerpt, encoding="utf-8")
            (root / "README.md").write_text("项目总览说明文档，不含本周进展。", encoding="utf-8")
            runtime = LangGraphSubAgentRuntime(root, api_key="test")
            broad_label = "工作区近7天的研发记录与交付物（data/artifacts/ 目录、会话记录、git log 等）"

            # Boilerplate README.md is rejected; docs/plan.md is accepted and allows writing.
            model = _ScriptedChatModel([
                AIMessage("", tool_calls=[
                    {"id": "r1", "name": "read_file_slice", "args": {"rel_path": "README.md"}},
                ]),
                AIMessage("", tool_calls=[
                    {"id": "c1", "name": "confirm_task_source", "args": {"source": "README.md", "excerpt": "项目总览说明文档，不含本周进展。"}},
                ]),
                AIMessage("", tool_calls=[
                    {"id": "r2", "name": "read_file_slice", "args": {"rel_path": "docs/plan.md"}},
                ]),
                AIMessage("", tool_calls=[
                    {"id": "c2", "name": "confirm_task_source", "args": {"source": "docs/plan.md", "excerpt": excerpt}},
                ]),
                AIMessage("", tool_calls=[
                    {"id": "w1", "name": "write_workspace_file", "args": {"rel_path": "data/artifacts/weekly.md", "content": excerpt}},
                ]),
                AIMessage("周报已保存到 data/artifacts/weekly.md。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                res = await runtime.run_task(
                    task_id="broad_ok", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="整理本周周报并保存到 data/artifacts/weekly.md",
                    user_request="帮我整理一份本周项目的研发进展周报。",
                    source_needed=broad_label, expected_result="file",
                )
            self.assertTrue(res.success, res.one_line_summary)
            self.assertEqual(res.artifact_paths, ["data/artifacts/weekly.md"])
            self.assertTrue((root / "data/artifacts/weekly.md").is_file())

    async def test_loop_breaker_aborts_and_preserves_missing_input_and_proxy_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/a.md").write_text("第一行内容用于测试重复读取保护。\n", encoding="utf-8")
            runtime = LangGraphSubAgentRuntime(root, api_key="test")

            # 1) Repeated identical calls hit nudge at 3 and abort at 5 (never fake "我没读到").
            model_loop = _ScriptedChatModel([
                AIMessage("", tool_calls=[
                    {"id": f"dup_{i}", "name": "read_file_slice", "args": {"rel_path": "docs/a.md", "start_line": 1, "end_line": 1}},
                ])
                for i in range(6)
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_loop):
                res_loop = await runtime.run_task(
                    task_id="loop_guard", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="整理周报", source_needed="docs/", expected_result="file",
                )
            self.assertFalse(res_loop.success)
            self.assertFalse(res_loop.needs_input)
            self.assertIn("重复调用", res_loop.one_line_summary)
            self.assertNotIn("我没读到", res_loop.one_line_summary)

            # 2) Long request_missing_input (>120 chars) is preserved verbatim.
            long_q = "我已通读当前目录中的主要设计文档与测试记录，但仍缺少以下信息以便完成周报：" + ("具体里程碑日期、" * 15) + "请补充其中任意一项。"
            self.assertGreater(len(long_q), 120)
            model_missing = _ScriptedChatModel([
                AIMessage("", tool_calls=[
                    {"id": "m1", "name": "request_missing_input", "args": {"question": long_q}},
                ]),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_missing):
                res_missing = await runtime.run_task(
                    task_id="missing_long", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="整理周报", source_needed="采购合同原文", expected_result="file",
                )
            self.assertFalse(res_missing.success)
            self.assertTrue(res_missing.needs_input)
            self.assertIn("我已通读当前目录中的主要设计文档", res_missing.one_line_summary)
            self.assertNotIn("我没读到", res_missing.one_line_summary)

            # 3) Upstream proxy loop-stop message is detected and not mislabeled as missing input.
            model_proxy = _ScriptedChatModel([
                AIMessage("这一轮在发给模型之前已被停止：Agent 连续 9 次调用了同一个工具，每次得到的结果都一样。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_proxy):
                res_proxy = await runtime.run_task(
                    task_id="proxy_stop", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="整理周报", source_needed="docs/", expected_result="file",
                )
            self.assertFalse(res_proxy.success)
            self.assertFalse(res_proxy.needs_input)
            self.assertIn("重复调用", res_proxy.one_line_summary)
            self.assertNotIn("我没读到", res_proxy.one_line_summary)

    def test_rg_search_ignores_large_binary_files_beyond_snapshot_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/note.md").write_text("MATCH_MARKER_20261220 研发进展周报\n", encoding="utf-8")
            # Create a 65 MiB binary file (> 64 MiB snapshot cap).
            with (root / "huge.bin").open("wb") as fh:
                fh.seek(65 * 1024 * 1024)
                fh.write(b"\x00")
            tools = {t.name: t for t in build_workspace_tools(root, "research")}
            out_md = tools["rg_search"].invoke({"pattern": "MATCH_MARKER_20261220", "file_type": "md"})
            out_all = tools["rg_search"].invoke({"pattern": "MATCH_MARKER_20261220"})
            self.assertIn("MATCH_MARKER_20261220", out_md)
            self.assertIn("MATCH_MARKER_20261220", out_all)


if __name__ == "__main__":
    unittest.main()
