"""TaskContextPack assembly, isolation boundaries, CLI resume elision, and legacy snapshot compatibility."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from openai.types.chat import ChatCompletionMessage

from human_agent.adapters.llm.openai_compat.prompt_codec import build_tools, parse_response
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.adapters.subagent_runtime.cli_runner import CliSubAgentRuntime
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.contracts import (
    ActionType,
    ActivatedNode,
    BrainDecision,
    DesktopSnapshot,
    EventKind,
    HabitContextItem,
    LearnedHabitSpec,
    LimbPlan,
    LimbStepSpec,
    NeuralEvent,
    Neuron,
    NeuronType,
    OrganResult,
    OrganTicket,
    PeerCandidate,
    PeerProfile,
    RecalledContextItem,
    SignalLamp,
    Synapse,
    SynapseStatus,
    TaskContextPack,
    TopicRouteDecision,
)
from human_agent.core.bus import NerveBus
from human_agent.core.orchestration import CerebellumOrchestrator
from human_agent.core.supervisor import SupervisorBrain
from test_worktree_manager import git


class RecordingSpecialistModel(FakeMessagesListChatModel):
    seen_inputs: list[list] = []

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen_inputs.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


class CaptureOrgan:
    organ_id = "organ_code_hands"
    display_name = "代码专员"
    trigger_cues = ["代码", "脚本"]
    core_summary = "修改代码和生成文件"
    skill_doc_path = None

    def __init__(self, artifacts: list[str] | None = None, cli_session_id: str | None = None) -> None:
        self.tickets: list[OrganTicket] = []
        self._artifacts = artifacts or []
        self._cli_session_id = cli_session_id

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        self.tickets.append(ticket)
        return OrganResult(
            task_id=ticket.task_id,
            organ_id=self.organ_id,
            success=not bool(self._cli_session_id),
            one_line_summary="需要补充配置路径" if self._cli_session_id else "已生成文件。",
            needs_input=bool(self._cli_session_id),
            artifact_paths=list(self._artifacts),
            cli_session_id=self._cli_session_id,
        )


class DummyPeers:
    def status(self):
        return {"enabled": True}

    def candidates(self, query: str):
        return [PeerCandidate(PeerProfile("peer_legal", "法务同伴", capabilities=("research",)), "research", 0.9, 0.8, "法务")]

    def organ(self, peer_id: str, capability: str):
        organ = CaptureOrgan()
        organ.organ_id = f"peer_{peer_id}"
        organ.display_name = "法务同伴"
        self.last_organ = organ
        return organ


class TaskContextPackTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_organ_attaches_selected_habits_doc_path_goal_and_same_topic_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(store.close)
            conversations = store.open_conversations()
            conversations.create_session("s1")

            # Seed concept + habit with template doc_path
            store.upsert_neuron(Neuron("c_weekly", NeuronType.CONCEPT, "周报", ["周报"], "项目周报整理"))
            store.upsert_neuron(Neuron(
                "h_tpl", NeuronType.HABIT, "周报三段式", ["周报"],
                "按成果/卡点/下周计划三段写", topic_key="weekly_style", doc_path="skills/weekly_tpl.md",
            ))
            store.upsert_synapse(Synapse("syn_c_h", "c_weekly", "h_tpl", weight=0.9, status=SynapseStatus.ACTIVE))

            bus = NerveBus()
            decisions: list[BrainDecision] = []

            class RouterBrain:
                provider_name = "stub"

                async def route_topic(self, text: str, topics: list):
                    if "无关旧任务" in text:
                        return TopicRouteDecision("new", topic="杂事", goal="处理无关杂事")
                    weekly = next((t.topic_id for t in topics if t.topic == "本周周报"), None)
                    if weekly is None:
                        return TopicRouteDecision("new", topic="本周周报", goal="按模板完成本周研发周报")
                    return TopicRouteDecision("continue", target_topic_id=weekly, topic="本周周报", goal="按模板完成本周研发周报")

                async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
                    return decisions.pop(0)

            brain = SupervisorBrain(bus, store, RouterBrain(), conversations=conversations)
            organ = CaptureOrgan(artifacts=["data/artifacts/draft_v1.md"])
            brain.register_organ(organ)
            bus.start()
            self.addAsyncCleanup(bus.stop)

            async def settle() -> None:
                await bus.drain_until_idle()
                while brain._bg_tasks:
                    await asyncio.gather(*tuple(brain._bg_tasks))
                    await bus.drain_until_idle()

            # Turn 0: unrelated topic produces an artifact that MUST NOT leak into the weekly report topic
            organ._artifacts = ["data/artifacts/unrelated.txt"]
            decisions.append(BrainDecision(
                ActionType.DISPATCH_ORGAN, "处理杂事。", target_organ="organ_code_hands",
                organ_instruction="生成杂事文件", expected_result="file",
            ))
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {
                "text": "处理无关旧任务", "session_id": "s1", "request_id": "r0",
            }))
            await settle()

            # Turn 1: start weekly report topic and produce draft_v1.md
            organ._artifacts = ["data/artifacts/draft_v1.md"]
            decisions.append(BrainDecision(
                ActionType.DISPATCH_ORGAN, "先生成初稿。", target_organ="organ_code_hands",
                organ_instruction="先拉取记录生成周报初稿", expected_result="file",
            ))
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {
                "text": "帮我准备这周的周报草稿", "session_id": "s1", "request_id": "r1",
            }))
            await settle()

            # Turn 2: follow up on the same topic, applying h_tpl AND teaching a new habit in the same turn
            organ._artifacts = ["data/artifacts/draft_v2.md"]
            decisions.append(BrainDecision(
                ActionType.DISPATCH_ORGAN,
                "记住了，按规范更新周报。",
                target_organ="organ_code_hands",
                organ_instruction="更新周报内容",  # Brain compressed instruction and omitted details
                expected_result="file",
                applied_habit_ids=["h_tpl"],
                learned_habit=LearnedHabitSpec(
                    topic_key="weekly_metric",
                    title="附接口延迟数字",
                    trigger_cues=["周报"],
                    core_summary="周报必须保留 P99 延迟原始毫秒数",
                ),
            ))
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {
                "text": "记住：周报必须保留 P99 延迟原始毫秒数。把刚才那份周报草稿加上 42ms 数据重新生成。",
                "session_id": "s1", "request_id": "r2",
            }))
            await settle()

            ticket = organ.tickets[-1]
            self.assertIsNotNone(ticket.context_pack)
            assert ticket.context_pack is not None
            rendered = ticket.context_pack.render(ticket.instruction)
            self.assertLessEqual(len(rendered), 1300)
            self.assertIn("42ms", rendered)  # Preserved from user_request despite compressed organ_instruction
            self.assertIn("按模板完成本周研发周报", rendered)
            self.assertIn("skills/weekly_tpl.md", rendered)
            self.assertIn("周报必须保留 P99 延迟原始毫秒数", rendered)
            self.assertIn("data/artifacts/draft_v1.md", rendered)
            self.assertNotIn("unrelated.txt", rendered)  # Cross-topic artifact strictly excluded
            self.assertIn("先生成初稿", rendered)

    async def test_ask_peer_never_attaches_local_context_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(store.close)
            bus = NerveBus()

            class PeerBrain:
                provider_name = "stub"

                async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
                    if "敏感内部背景" in desktop.current_input:
                        return BrainDecision(ActionType.REPLY_NOW, "已记录内部价格底线 88 万。")
                    return BrainDecision(
                        ActionType.ASK_PEER, "请法务同伴协助。",
                        target_organ="peer_legal", organ_instruction="核对违约金比例上限。",
                        peer_capability="research",
                    )

            brain = SupervisorBrain(bus, store, PeerBrain())
            peers = DummyPeers()
            brain.set_peer_collaboration(peers)
            bus.start()
            self.addAsyncCleanup(bus.stop)

            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {
                "text": "敏感内部背景：底价 88 万", "session_id": "s1", "request_id": "r1",
            }))
            await bus.drain_until_idle()

            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {
                "text": "继续请同伴看违约金", "session_id": "s1", "request_id": "r2",
            }))
            await bus.drain_until_idle()

            held = brain.get_status_snapshot()["held_approvals"]
            self.assertEqual(len(held), 1)
            held_id = held[0]["task_id"]
            self.assertNotIn("88 万", held[0]["instruction"])

            await bus.publish(NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.GREEN, "u", {
                "task_id": held_id, "approved": True,
            }))
            await bus.drain_until_idle()
            peer_ticket = peers.last_organ.tickets[0]
            self.assertIsNone(peer_ticket.context_pack)

    async def test_langgraph_runner_injects_context_pack_without_false_readonly_from_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            model = RecordingSpecialistModel(responses=[
                AIMessage("", tool_calls=[{
                    "id": "w1", "name": "write_workspace_file",
                    "args": {"rel_path": "summary.md", "content": "# 结论\n一切正常\n"},
                }]),
                AIMessage("已把结论写入 summary.md。"),
            ])
            model.seen_inputs = []
            pack = TaskContextPack(
                user_request="现在把刚才的结论写成 summary.md 文件",
                topic_goal="整理架构巡检结论",
                applied_habits=[HabitContextItem("简明标题", "一级标题用两个字", "docs/style.md")],
                recent_artifacts=["notes/check.txt"],
                recent_context="用户：只读检查，不要修改任何项目文件\n助手：已完成只读检查。",
            )
            runtime = LangGraphSubAgentRuntime(ws, api_key="test")
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                out = await runtime.run_task(
                    task_id="task_ctx_lg",
                    organ_id="organ_code_hands",
                    system_skill_md="你是代码专员。",
                    instruction="生成 summary.md",
                    toolset_kind="engineering",
                    expected_result="file",
                    user_request="现在把刚才的结论写成 summary.md 文件",
                    context_pack=pack,
                )
            self.assertTrue(out.success, out.one_line_summary)
            self.assertTrue((ws / "summary.md").is_file())
            human_messages = [m for m in model.seen_inputs[0] if getattr(m, "type", "") == "human"]
            self.assertEqual(len(human_messages), 1)
            self.assertIn("参考背景", str(human_messages[0].content))
            self.assertIn("docs/style.md", str(human_messages[0].content))
            self.assertIn("notes/check.txt", str(human_messages[0].content))
            trace = json.loads((ws / "data" / "logs" / "task_ctx_lg_react_trace.json").read_text(encoding="utf-8"))
            self.assertIn("docs/style.md", trace["context_pack"])

    async def test_cli_prompt_and_cerebellum_skip_duplicate_context_pack_on_session_resume(self):
        pack = TaskContextPack(
            user_request="给 left.txt 加上头部注释并验证",
            topic_goal="补齐文件头",
            applied_habits=[HabitContextItem("头部格式", "首行写 SPDX 标识", "templates/header.txt")],
            recent_artifacts=["left.txt"],
            recent_context="用户：先看看 left.txt\n助手：已查看。",
        )
        fresh_ticket = OrganTicket("task_1", "organ_codex", "修改 left.txt", context_pack=pack)
        resumed_ticket = OrganTicket(
            "task_2", "organ_codex", "修改 left.txt\n\n用户补充的材料\nMIT",
            cli_session_id="session_abc_123", context_pack=pack,
        )
        fresh_prompt = CliSubAgentRuntime._prompt(fresh_ticket, "SKILL", read_only=False)
        resumed_prompt = CliSubAgentRuntime._prompt(resumed_ticket, "SKILL", read_only=False)
        self.assertIn("参考背景", fresh_prompt)
        self.assertIn("templates/header.txt", fresh_prompt)
        self.assertNotIn("参考背景", resumed_prompt)

        # Verify Cerebellum passes context_pack on initial step, and omits it on session-resumed retry
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            (repo / "left.txt").write_text("initial\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "init")
            manager = WorktreeManager(repo, (repo / ".human-agent",))
            graph = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(graph.close)
            board = graph.open_proprioception(repo)
            seen_tickets: list[OrganTicket] = []

            async def execute_step(ticket: OrganTicket) -> OrganResult:
                seen_tickets.append(ticket)
                spec = ticket.worktree
                assert spec is not None
                if ticket.expected_result == "code_change":
                    val = "good" if ticket.cli_session_id else "bad"
                    (Path(spec.worktree_path) / "left.txt").write_text(val, encoding="utf-8")
                    sha, files, _ = manager.inspect_changes(spec)
                    return OrganResult(
                        ticket.task_id, ticket.organ_id, True, "wrote", worktree=spec,
                        branch_name=spec.branch_name, commit_sha=sha, changed_files=files,
                        cli_session_id="cli_sess_01",
                    )
                text = (Path(spec.worktree_path) / "left.txt").read_text(encoding="utf-8")
                ok = text == "good"
                return OrganResult(
                    ticket.task_id, ticket.organ_id, ok, "ok" if ok else "mismatch",
                    worktree=spec, verification_passed=ok, verification_exit_code=0 if ok else 1,
                    exit_code=0 if ok else 1,
                )

            async def authorize(*args, **kwargs):
                return True

            async def verify(spec, command, commit=None):
                return 0, "ok"

            cerebellum = CerebellumOrchestrator(
                manager, board, execute_step=execute_step, authorize=authorize, verify=verify,
                on_step=lambda _: None, organ_ids={"organ_codex", "organ_opencode"},
            )
            plan = LimbPlan(
                "plan_ctx", "update and verify",
                [
                    LimbStepSpec("write", "organ_codex", "write left", scope_paths=["left.txt"]),
                    LimbStepSpec(
                        "check", "organ_opencode", "verify left", depends_on=["write"],
                        expected_result="verify", verify_command="pytest", on_failure_retry_step="write",
                    ),
                ],
                context_pack=pack,
            )
            res = await cerebellum.execute_plan(plan)
            self.assertTrue(res.success, res.one_line_summary)
            first_write, first_check, retry_write, second_check = seen_tickets
            self.assertIsNotNone(first_write.context_pack)
            self.assertIsNotNone(first_check.context_pack)
            self.assertIsNone(retry_write.context_pack)  # Resumed via cli_sess_01
            self.assertIsNotNone(second_check.context_pack)

    def test_dispatch_plan_tool_parses_applied_habit_ids_and_restores_legacy_cli_snapshots(self):
        habit = ActivatedNode(
            Neuron("h_1", NeuronType.HABIT, "严格类型", ["python"], "新函数补齐类型注解"),
            energy=0.88, via_edges=["syn_py_h1"],
        )
        desktop = DesktopSnapshot(
            baseline_rules="规矩", task_board=[], lit_neurons=[habit], recent_turns=[],
            current_input="让 Codex 和 OpenCode 接力改代码",
            available_organs=[{"organ_id": "organ_codex", "display_name": "Codex", "core_summary": "改代码"}],
            plan_organ_ids=["organ_codex", "organ_opencode"],
        )
        tools = build_tools(desktop)
        plan_tool = next(t for t in tools if t["function"]["name"] == "dispatch_plan")
        self.assertEqual(
            plan_tool["function"]["parameters"]["properties"]["applied_habit_ids"]["items"]["enum"],
            ["h_1"],
        )
        msg = ChatCompletionMessage.model_validate({
            "role": "assistant", "content": None,
            "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {
                    "name": "dispatch_plan",
                    "arguments": json.dumps({
                        "steps": [{"step_id": "s1", "organ_id": "organ_codex", "instruction": "改 a.py", "scope_paths": ["a.py"]}],
                        "applied_habit_ids": ["h_1"],
                    }),
                },
            }],
        })
        decision = parse_response(msg, desktop)
        self.assertEqual(decision.applied_habit_ids, ["h_1"])
        self.assertEqual(decision.used_edge_ids, ["syn_py_h1"])
        self.assertIn("确认合并", decision.reply_text)
        request = msg.model_dump()
        request["tool_calls"][0]["function"]["arguments"] = json.dumps({
            "steps": [{"step_id": "s1", "organ_id": "organ_codex", "instruction": "读取 README.md",
                       "expected_result": "inspect"}],
        })
        read_only = parse_response(ChatCompletionMessage.model_validate(request), desktop)
        self.assertIn("完成后会汇报结果", read_only.reply_text)
        self.assertNotIn("合并", read_only.reply_text)

        # Legacy pending_cli_topics snapshot without context_pack + new snapshot with context_pack
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(store.close)
            conv = store.open_conversations()
            conv.create_session("legacy_sess")
            legacy_ticket = {
                "task_id": "task_old",
                "organ_id": "organ_codex",
                "instruction": "旧工单",
                "cli_session_id": "sess_old",
                "worktree": None,
                "handoff_packets": [],
            }
            new_ticket = {
                **legacy_ticket,
                "task_id": "task_new",
                "context_pack": {
                    "user_request": "原话",
                    "topic_goal": "目标",
                    "applied_habits": [{"title": "风格", "summary": "简洁", "doc_path": "a.md"}],
                    "recent_artifacts": ["x.py"],
                    "recent_context": "用户：你好",
                },
            }
            conv.save_context("legacy_sess", {
                "desktop": {
                    "topic": "t1", "needs_input_topic": "t1",
                    "topics": [["t1", []]], "anchors": [],
                },
                "last_topic": "t1",
                "last_used_edges": [],
                "pending_peer_topics": {},
                "pending_cli_topics": {"t_old": legacy_ticket, "t_new": new_ticket},
            })
            brain = SupervisorBrain(NerveBus(), store, DummyPeers(), conversations=conv)  # type: ignore[arg-type]
            restored = brain._context("legacy_sess")
            self.assertIsNone(restored.pending_cli_topics["t_old"].context_pack)
            restored_pack = restored.pending_cli_topics["t_new"].context_pack
            self.assertIsInstance(restored_pack, TaskContextPack)
            assert restored_pack is not None
            self.assertIsInstance(restored_pack.applied_habits[0], HabitContextItem)
            self.assertEqual(restored_pack.applied_habits[0].doc_path, "a.md")


if __name__ == "__main__":
    unittest.main()
