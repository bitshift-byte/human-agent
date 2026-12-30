"""Tests for the 2026-12-20 brain mechanism optimizations."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openai.types.chat import ChatCompletion

from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages, build_messages_with_budget
from human_agent.adapters.telemetry.file_logger import TelemetryLogger
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.contracts import (
    ActionType,
    ActivatedNode,
    ActiveTaskItem,
    BiTemporalEdge,
    BrainDecision,
    BrainReviewAction,
    BrainReviewDecision,
    DesktopSnapshot,
    EventKind,
    HabitContextItem,
    LearnedHabitSpec,
    MemoryEpisode,
    MemoryNode,
    NeuralEvent,
    Neuron,
    NeuronType,
    OrganReportPacket,
    OrganResult,
    OrganTicket,
    RecalledContextItem,
    SignalLamp,
    TaskContextPack,
    TopicSummary,
    VerifiedFile,
    WorkspaceBrief,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import FactSlotRegistry, FactSlotSpec, HippocampalMemoryEngine
from human_agent.core.plasticity import SynapticPlasticity
from human_agent.core.supervisor import ContextBudgetArbiter, ContextSection, SupervisorBrain
from human_agent.core.supervisor.organ_review import can_fast_deliver


class TestGraphRecallAndFunnel(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SQLiteMemoryStore(Path(self.tmp.name) / "memory.db")
        self.addCleanup(self.store.close)
        self.engine = HippocampalMemoryEngine(self.store, project_key="demo")

    def test_deterministic_mention_edge_ids(self) -> None:
        self.engine.ingest_episode(
            session_id="s1",
            topic_id="t1",
            user_text="排查 AlphaModule.py 的异常",
            assistant_text="已检查 AlphaModule.py",
            episode_id="ep_det_1",
        )
        edges = [e for e in self.store.list_active_edges(limit=100, project_key="demo") if e.relation == "mentions"]
        self.assertTrue(edges)
        for edge in edges:
            expected_suffix = hashlib.sha256(edge.src_id.encode("utf-8")).hexdigest()[:12]
            self.assertEqual(edge.edge_id, f"mention_ep_det_1_{expected_suffix}")

    def test_ppr_hub_dampening_penalizes_super_hubs(self) -> None:
        edges: list[BiTemporalEdge] = []
        # Super-hub connected to 16 noise episodes
        for i in range(16):
            edges.append(BiTemporalEdge(
                edge_id=f"hub_{i}",
                src_id="ent:common",
                relation="mentions",
                dst_id=f"ep:noise_{i}",
                fact_text="",
                weight=0.6,
                confidence=0.8,
            ))
        # Specific rare bridge connected to only 2 episodes
        for dst in ("ep:seed", "ep:rare_target"):
            edges.append(BiTemporalEdge(
                edge_id=f"rare_{dst}",
                src_id="ent:rare_token",
                relation="mentions",
                dst_id=dst,
                fact_text="",
                weight=0.6,
                confidence=0.8,
            ))
        # Seed connects to both super-hub and rare token
        edges.append(BiTemporalEdge(
            edge_id="seed_to_hub",
            src_id="ent:common",
            relation="mentions",
            dst_id="ep:seed",
            fact_text="",
            weight=0.6,
            confidence=0.8,
        ))
        stats: dict[str, int] = {}
        scores = self.engine._run_ppr(edges, {"ep:seed": 1.0}, stats=stats)
        self.assertGreater(stats.get("hub_edges_dampened", 0), 0)
        self.assertGreater(scores.get("ep:rare_target", 0.0), scores.get("ep:noise_0", 0.0))

    def test_local_ep_frontier_expansion_and_funnel_telemetry(self) -> None:
        # Target episode linked via rare entity
        self.engine.ingest_episode(
            session_id="s1",
            topic_id="t_old",
            user_text="昨天排查 ZetaBridge.py 连接超时",
            assistant_text="根因是 ZetaBridge.py 的重连退避",
            episode_id="ep_target",
        )
        # Seed episode sharing ZetaBridge.py and matching query keywords directly
        self.engine.ingest_episode(
            session_id="s2",
            topic_id="t_seed",
            user_text="今天继续看网关闪断和 ZetaBridge.py",
            assistant_text="正在跟进网关闪断",
            episode_id="ep_seed",
        )
        # Saturate active edges list (>400 mentions edges) so global cap drops old edges
        for i in range(42):
            self.store.save_episode(MemoryEpisode(
                episode_id=f"ep_filler_{i}",
                session_id="s_noise",
                topic_id="t_noise",
                project_key="demo",
                sequence=i + 1,
                user_text=f"日常无关记录 {i} 涉及 NoiseItem{i}.py",
                assistant_text="好的",
            ))
        bundle = self.engine.assemble_context(
            session_id="s3",
            topic_id="t_now",
            query="网关闪断怎么修",
        )
        data = bundle.to_dict()
        self.assertIn("funnel", data)
        for key in (
            "fts_hits", "recent_hits", "semantic_hits", "graph_added",
            "candidate_pool", "scored_pass", "selected_episodes",
            "active_facts_selected", "hub_edges_dampened",
        ):
            self.assertIn(key, data["funnel"])
        self.assertGreaterEqual(data["funnel"]["fts_hits"], 1)
        self.assertGreaterEqual(data["funnel"]["candidate_pool"], 1)


class TestFactSlotRegistry(unittest.TestCase):
    def test_builtin_new_slots_and_bitemporal_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            try:
                engine = HippocampalMemoryEngine(store, project_key="proj")
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="t1",
                    user_text="我们决定包管理器使用 pip。",
                    assistant_text="好的。",
                    episode_id="ep_pm_1",
                )
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="t1",
                    user_text="另外我们决定本项目包管理器改用 uv。",
                    assistant_text="已切换。",
                    episode_id="ep_pm_2",
                )
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="t1",
                    user_text="测试框架改用 pytest。",
                    assistant_text="已记录。",
                    episode_id="ep_tr_1",
                )
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="t1",
                    user_text="输出格式统一用 JSON。",
                    assistant_text="已记录。",
                    episode_id="ep_fmt_1",
                )
                # Question should NOT overwrite active choice
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="t1",
                    user_text="要不要把包管理器改用 poetry？",
                    assistant_text="可以考虑 poetry。",
                    episode_id="ep_pm_q",
                )
                active_pm = store.list_active_edges(relation="uses_package_manager", project_key="proj")
                self.assertEqual([e.dst_id for e in active_pm], ["choice:uv"])
                all_pm = store.list_edges(include_historical=True, limit=20)
                pm_dsts = {e.dst_id for e in all_pm if e.relation == "uses_package_manager"}
                self.assertEqual(pm_dsts, {"choice:pip", "choice:uv"})

                active_tr = store.list_active_edges(relation="uses_test_runner", project_key="proj")
                self.assertEqual([e.dst_id for e in active_tr], ["choice:pytest"])
                active_fmt = store.list_active_edges(relation="uses_doc_format", project_key="proj")
                self.assertEqual([e.dst_id for e in active_fmt], ["choice:json"])
            finally:
                store.close()

    def test_custom_registered_fact_slot_is_instance_isolated(self) -> None:
        reg = FactSlotRegistry()
        reg.register(FactSlotSpec(
            src_id="pref:queue",
            relation="uses_queue",
            subjects=("消息队列", "队列"),
            candidates=(("rabbitmq", ("rabbitmq",)), ("kafka", ("kafka",))),
        ))
        self.assertEqual(
            reg.technology_choices(["消息队列改用 kafka"]),
            {("pref:queue", "uses_queue"): "kafka"},
        )
        default_reg = FactSlotRegistry()
        self.assertNotIn("uses_queue", default_reg.slot_relations())


class TestPluggableHabitVerifiers(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(self.db.close)
        self.scorer = SynapticPlasticity()
        self.writes: dict = {}
        tools = build_workspace_tools(self.root, write_receipts=self.writes)
        self.write = next(t for t in tools if t.name == "write_workspace_file")

    def _make_ticket(self, key: str, summary: str) -> tuple[OrganTicket, str, str]:
        habit, [edge], _ = self.scorer.encode_new_habit(self.db, LearnedHabitSpec(key, key, ["报告"], summary))
        pack = TaskContextPack(applied_habits=[HabitContextItem(key, summary, habit_id=habit.neuron_id)])
        ticket = OrganTicket(
            f"task_{key}", "eyes", "生成报告", [edge.edge_id],
            expected_result="file", root_task_id=f"root_{key}", context_pack=pack,
        )
        return ticket, habit.neuron_id, edge.edge_id

    def test_multiline_required_section_and_forbidden_literal_via_real_readback(self) -> None:
        # Place the required section and forbidden marker beyond line 2 to verify full-file readback.
        content = "# 标题\n2026-12-20\n正文第一段\n## 风险评估\n暂无高风险事项\n"
        self.write.invoke({"rel_path": "report.md", "content": content})
        rb = self.writes["report.md"]
        self.assertGreater(len(rb().lines), 3)

        t_sec, _, e_sec = self._make_ticket("sec", "报告必须包含「风险评估」章节")
        r_sec = OrganResult(t_sec.task_id, "eyes", True, "done", lamp=SignalLamp.GREEN,
                            learning_outcome=True, artifact_paths=["report.md"], file_readback=rb)
        updated_sec = self.scorer.assess_delivery(self.db, t_sec, r_sec)
        self.assertEqual([e.edge_id for e in updated_sec], [e_sec])

        t_forbid, _, e_forbid = self._make_ticket("forbid", "报告禁止出现「机密」")
        r_forbid = OrganResult(t_forbid.task_id, "eyes", True, "done", lamp=SignalLamp.GREEN,
                               learning_outcome=True, artifact_paths=["report.md"], file_readback=rb)
        updated_forbid = self.scorer.assess_delivery(self.db, t_forbid, r_forbid)
        self.assertEqual([e.edge_id for e in updated_forbid], [e_forbid])

        # Violating forbidden marker must NOT reward
        self.write.invoke({"rel_path": "bad.md", "content": "1\n2\n3\n包含机密内容"})
        t_bad, _, e_bad = self._make_ticket("forbid_bad", "报告禁止出现「机密」")
        r_bad = OrganResult(t_bad.task_id, "eyes", True, "done", lamp=SignalLamp.GREEN,
                            learning_outcome=True, artifact_paths=["bad.md"], file_readback=self.writes["bad.md"])
        self.assertEqual(self.scorer.assess_delivery(self.db, t_bad, r_bad), [])
        self.assertEqual(self.db.get_synapses([e_bad])[0].success_streak, 0)

    def test_json_format_verifier_and_custom_verifier(self) -> None:
        self.write.invoke({"rel_path": "ok.json", "content": '{"a": 1,\n"b": 2}'})
        t_ok, _, e_ok = self._make_ticket("json_ok", "输出必须是合法 JSON")
        r_ok = OrganResult(t_ok.task_id, "eyes", True, "done", lamp=SignalLamp.GREEN,
                           learning_outcome=True, artifact_paths=["ok.json"], file_readback=self.writes["ok.json"])
        self.assertEqual([e.edge_id for e in self.scorer.assess_delivery(self.db, t_ok, r_ok)], [e_ok])

        self.write.invoke({"rel_path": "bad.json", "content": "{not json"})
        t_bad, _, _ = self._make_ticket("json_bad", "输出必须是合法 JSON")
        r_bad = OrganResult(t_bad.task_id, "eyes", True, "done", lamp=SignalLamp.GREEN,
                            learning_outcome=True, artifact_paths=["bad.json"], file_readback=self.writes["bad.json"])
        self.assertEqual(self.scorer.assess_delivery(self.db, t_bad, r_bad), [])

        def custom_verifier(ticket, item, file):
            if "末尾有EOF" in item.summary and file:
                return ("met" if file.lines[-1] == "EOF" else "violated"), "custom:eof"
            return None

        self.scorer.register_verifier(custom_verifier)
        self.write.invoke({"rel_path": "eof.txt", "content": "a\nb\nc\nEOF"})
        t_c, _, e_c = self._make_ticket("eof", "末尾有EOF")
        r_c = OrganResult(t_c.task_id, "eyes", True, "done", lamp=SignalLamp.GREEN,
                          learning_outcome=True, artifact_paths=["eof.txt"], file_readback=self.writes["eof.txt"])
        self.assertEqual([e.edge_id for e in self.scorer.assess_delivery(self.db, t_c, r_c)], [e_c])


class TestContextBudgetArbiter(unittest.TestCase):
    def test_priority_admission_truncation_and_display_order(self) -> None:
        sections = [
            ContextSection("task_board", 100, "【正在进行的任务】\n- t1", required=True),
            ContextSection("lit_neurons", 90, "【偏好】\n- p1"),
            ContextSection("recent_episodes", 60, "【背景】\n" + "\n".join(f"- episode line {i} " + "x" * 60 for i in range(10))),
            ContextSection("other_topics", 30, "【目录】\n" + "y" * 600),
        ]
        result = ContextBudgetArbiter(max_tokens=160).arbitrate(sections)
        self.assertIn("task_board", result.included_names)
        self.assertIn("lit_neurons", result.included_names)
        self.assertIn("other_topics", result.dropped_names)
        self.assertIn("recent_episodes", result.truncated_names)
        # Display order matches original order
        self.assertEqual(
            [s.name for s in result.sections],
            ["task_board", "lit_neurons", "recent_episodes"],
        )

    def test_build_messages_respects_history_budget_tokens(self) -> None:
        desktop = DesktopSnapshot(
            baseline_rules="rule",
            recent_turns=[],
            current_input="之前我们聊过什么？",
            task_board=[ActiveTaskItem("t1", "organ_search_eyes", "眼睛", "running")],
            lit_neurons=[ActivatedNode(Neuron("n1", NeuronType.HABIT, "偏好", ["偏好"], "简洁输出"), 0.9)],
            other_topics=[TopicSummary("old_t", "旧话题", "这是非常长的摘要" * 80, "")],
            recall_available=True,
        )
        msgs = build_messages(desktop, history_budget_tokens=120)
        history_block = msgs[1]["content"]
        self.assertIn("正在进行的任务", history_block)
        self.assertIn("相关资料和偏好", history_block)
        self.assertNotIn("其他近期话题目录", history_block)


class TestModelTieringAndReviewRepair(unittest.IsolatedAsyncioTestCase):
    def test_env_model_tiering_and_reconfigure(self) -> None:
        env = {
            "OPENAI_API_KEY": "sk-test",
            "OPENAI_MODEL": "main-model",
            "OPENAI_FAST_MODEL": "fast-model",
            "OPENAI_ROUTER_MODEL": "router-model",
            "OPENAI_REVIEW_MODEL": "review-model",
        }
        with patch.dict(os.environ, env, clear=False):
            client = OpenAICompatClient()
            self.assertEqual(client._model, "main-model")
            self.assertEqual(client._fast_model, "fast-model")
            self.assertEqual(client._router_model, "router-model")
            self.assertEqual(client._review_model, "review-model")
            client.reconfigure(model="next-main")
            self.assertEqual(client._model, "next-main")
            self.assertEqual(client._review_model, "review-model")

    async def test_review_organ_result_one_shot_json_repair(self) -> None:
        calls: list[dict] = []
        responses = [
            ChatCompletion.model_validate({
                "id": "r1", "object": "chat.completion", "created": 0, "model": "review-m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{bad json"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }),
            ChatCompletion.model_validate({
                "id": "r2", "object": "chat.completion", "created": 0, "model": "review-m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant",
                    "content": '{"action":"deliver","user_reply":"修复后交付"}',
                }}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
            }),
        ]

        async def fake_create(**kwargs):
            calls.append(kwargs)
            return responses[len(calls) - 1]

        client = OpenAICompatClient(api_key="sk-test", model="main-m", review_model="review-m")
        client._client = SimpleNamespace(
            with_options=lambda **_: SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)),
            ),
        )
        packet = OrganReportPacket(
            user_request="检查", current_goal="", organ_id="eyes", organ_name="眼睛",
            followup_round=0, one_line_summary="ok", structured_findings="", success=True,
            exit_code=0, verification_passed=True, merge_approved=None, needs_input=False,
            changed_files=(), artifact_paths=(),
        )
        decision = await client.review_organ_result(packet, frozenset({BrainReviewAction.DELIVER}), [])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["model"], "review-m")
        self.assertEqual(calls[1]["model"], "review-m")
        self.assertEqual(decision.action, BrainReviewAction.DELIVER)
        self.assertEqual(decision.user_reply, "修复后交付")
        self.assertEqual(decision.review_tokens, 43)


class TestFastReviewAndCoordinators(unittest.IsolatedAsyncioTestCase):
    def test_can_fast_deliver_guardrails(self) -> None:
        cmd_ticket = OrganTicket("t1", "code", "run tests", expected_result="tests")
        cmd_res = OrganResult("t1", "code", True, "passed", lamp=SignalLamp.GREEN,
                              exit_code=0, verification_passed=True, command_summary="3 passed")
        cmd_packet = OrganReportPacket(
            user_request="run tests", current_goal="", organ_id="code", organ_name="code",
            followup_round=0, one_line_summary="3 passed", structured_findings="", success=True,
            exit_code=0, verification_passed=True, merge_approved=None, needs_input=False,
            changed_files=(), artifact_paths=(),
        )
        self.assertTrue(can_fast_deliver(cmd_ticket, cmd_res, cmd_packet))

        # Goal steps, failed checks, or prose deliverables must NOT bypass review
        goal_ticket = OrganTicket("t2", "code", "run", expected_result="tests", goal_step=True)
        self.assertFalse(can_fast_deliver(goal_ticket, cmd_res, cmd_packet))
        prose_packet = OrganReportPacket(
            user_request="report", current_goal="", organ_id="eyes", organ_name="eyes",
            followup_round=0, one_line_summary="ok", structured_findings="", success=True,
            exit_code=0, verification_passed=True, merge_approved=True, needs_input=False,
            changed_files=(), artifact_paths=(),
            merge_completed=True, deliverable_text="详细分析报告",
        )
        self.assertFalse(can_fast_deliver(cmd_ticket, cmd_res, prose_packet))

    async def test_supervisor_fast_review_skip_avoids_llm_review_call(self) -> None:
        review_calls = 0

        class CountingLLM:
            provider_name = "test"

            async def decide(self, desktop):
                return BrainDecision(
                    ActionType.DISPATCH_ORGAN, "已派单", "worker", desktop.current_input,
                    expected_result="tests",
                )

            async def review_organ_result(self, packet, allowed_actions, available_organs):
                nonlocal review_calls
                review_calls += 1
                return BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="llm reviewed")

        class TestWorker:
            organ_id = display_name = "worker"
            trigger_cues = ["测试"]
            core_summary = "run tests"
            skill_doc_path = None
            expected_results = frozenset({"inspect", "tests"})

            async def execute(self, ticket):
                return OrganResult(
                    ticket.task_id, self.organ_id, True, "5 passed", lamp=SignalLamp.YELLOW,
                    exit_code=0, verification_passed=True, command_summary="5 passed",
                )

        bus = NerveBus()
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        brain = SupervisorBrain(bus, store, CountingLLM(), fast_review_skip=True)
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        brain.register_organ(TestWorker())

        done = asyncio.Event()
        replies: list[str] = []

        def tap(ev: NeuralEvent) -> None:
            if ev.kind == EventKind.BRAIN_REPLY:
                replies.append(ev.payload["text"])
                if ev.payload.get("task_id"):
                    done.set()

        bus.tap(tap)
        bus.start()
        await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "跑一下测试"}))
        await asyncio.wait_for(done.wait(), 2.0)
        self.assertEqual(review_calls, 0)
        self.assertIn("5 passed", replies[-1])
        timeline = brain.get_status_snapshot()["recent_tasks"][0]["followup_timeline"][0]
        self.assertEqual(timeline["reason"], "fast_path_verified")
        self.assertEqual(timeline["review_tokens"], 0)


class TestObservabilityAndInvalidation(unittest.IsolatedAsyncioTestCase):
    async def test_client_decide_emits_context_budget_and_model_tiers(self) -> None:
        traces: list[dict] = []
        resp = ChatCompletion.model_validate({
            "id": "d1", "object": "chat.completion", "created": 0, "model": "main-m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "好的"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        })

        async def fake_create(**kwargs):
            return resp

        client = OpenAICompatClient(
            api_key="sk-test", model="main-m", fast_model="fast-m", router_model="router-m", review_model="review-m",
            on_trace=traces.append,
        )
        client._client = SimpleNamespace(
            with_options=lambda **_: SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)),
            ),
            chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)),
        )
        self.assertEqual(
            client.model_tiers,
            {"main": "main-m", "fast": "fast-m", "router": "router-m", "review": "review-m"},
        )
        desktop = DesktopSnapshot(
            baseline_rules="rule", lit_neurons=[], recent_turns=[], current_input="你好呀",
            task_board=[ActiveTaskItem("t1", "eyes", "眼睛", "running")],
        )
        msgs, budget_res = build_messages_with_budget(desktop)
        self.assertTrue(msgs)
        self.assertIn("task_board", budget_res.included_names)

        await client.decide(desktop)
        self.assertEqual(len(traces), 1)
        cb = traces[0]["context_budget"]
        self.assertLessEqual(cb["max_tokens"], 2600)
        self.assertIn("task_board", cb["included"])

        # Confirm TelemetryLogger formats both DESKTOP_ASSEMBLED funnel and LLM_TRACE budget lines cleanly
        lvl_d, line_d = TelemetryLogger._format_human_line(
            EventKind.DESKTOP_ASSEMBLED, "GREEN",
            {"memory_funnel": {"candidate_pool": 12, "selected_episodes": 3, "graph_added": 2, "hub_edges_dampened": 5}},
        )
        self.assertEqual(lvl_d, "DEBUG")
        self.assertIn("漏斗=cand:12->sel:3,graph:+2,hub_damp:5", line_d)
        lvl_l, line_l = TelemetryLogger._format_human_line(
            EventKind.LLM_TRACE, "GREEN",
            {
                "status": "ok", "latency_ms": 10, "model": "main-m", "parsed_action": "reply_now",
                "context_budget": {"used_tokens": 90, "max_tokens": 120, "dropped": ["other_topics"], "truncated": []},
            },
        )
        self.assertEqual(lvl_l, "INFO")
        self.assertIn("budget=90/120,drop=['other_topics']", line_l)

    async def test_supervisor_surfaces_funnel_and_snapshot_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            graph_store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(mem_store.close)
            self.addCleanup(graph_store.close)
            mem_engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            mem_engine.ingest_episode(
                session_id="s_old", topic_id="s_old::t1",
                user_text="排查网关超时问题", assistant_text="检查重试配置", episode_id="ep_obs_1",
            )

            class ReplyLLM:
                provider_name = "test-llm"
                model_tiers = {"main": "m1", "fast": "f1", "router": "r1", "review": "rv1"}

                async def decide(self, desktop):
                    return BrainDecision(ActionType.REPLY_NOW, "收到")

            bus = NerveBus()
            brain = SupervisorBrain(
                bus, graph_store, ReplyLLM(), memory_engine=mem_engine, project_key="proj", fast_review_skip=True,
            )
            self.addAsyncCleanup(bus.stop)
            self.addAsyncCleanup(brain.stop)

            desktop_events: list[dict] = []
            bus.tap(lambda ev: desktop_events.append(ev.payload) if ev.kind == EventKind.DESKTOP_ASSEMBLED else None)
            bus.start()
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "网关超时怎么查"}))
            await bus.drain_until_idle()
            await brain.wait_for_memory_writes()

            self.assertTrue(desktop_events)
            self.assertIn("memory_funnel", desktop_events[0])
            snap = brain.get_status_snapshot()
            self.assertTrue(snap["fast_review_skip"])
            self.assertEqual(snap["model_tiers"]["fast"], "f1")
            self.assertIn("candidate_pool", snap["latest_memory_funnel"])

    def test_memory_engine_invalidates_workspace_summaries_on_state_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            self.addCleanup(store.close)
            engine = HippocampalMemoryEngine(store, project_key="proj")

            def seed_rules(tag: str) -> None:
                brief = WorkspaceBrief(
                    project_key="proj", workspace_root=tmp,
                    active_constraints=[f"规则 {tag}"], active_decisions=[f"决策 {tag}"],
                )
                engine.store_workspace_brief(brief)

            def active_rules() -> list[BiTemporalEdge]:
                return store.list_active_edges(src_id="workspace:proj", relation="workspace_rules")

            # 1. Fact slot update
            seed_rules("r1")
            self.assertEqual(len(active_rules()), 1)
            engine.ingest_episode(
                session_id="s1", topic_id="t1",
                user_text="包管理器改用 uv。", assistant_text="好的", episode_id="ep_inv_1",
            )
            self.assertEqual(active_rules(), [])

            # 2. exclude_episode
            seed_rules("r2")
            self.assertEqual(len(active_rules()), 1)
            engine.exclude_episode("t1", "ep_inv_1")
            self.assertEqual(active_rules(), [])

            # 3. update_working_state
            seed_rules("r3")
            self.assertEqual(len(active_rules()), 1)
            engine.update_working_state("t1", constraints=["新约束"])
            self.assertEqual(active_rules(), [])

            # 4. revise_goal
            seed_rules("r4")
            self.assertEqual(len(active_rules()), 1)
            engine.revise_goal("t1", "全新目标", project_key="proj")
            self.assertEqual(active_rules(), [])

    async def test_forget_habit_propagates_invalidation_to_summaries_and_recalled_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            graph_store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(mem_store.close)
            self.addCleanup(graph_store.close)
            mem_engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            mem_engine.store_workspace_brief(WorkspaceBrief(
                project_key="proj", workspace_root=tmp,
                active_constraints=["以后简报首行固定蓝杉简讯"], active_decisions=["采用旧模板"],
            ))
            habit, _, _ = SynapticPlasticity().encode_new_habit(
                graph_store, LearnedHabitSpec("memo_hdr", "简报首行", ["简报"], "以后简报首行固定蓝杉简讯"),
            )

            class ForgetLLM:
                provider_name = "test"

                async def decide(self, desktop):
                    return BrainDecision(
                        ActionType.REPLY_NOW, "好的", forgotten_habit_id=habit.neuron_id,
                    )

            bus = NerveBus()
            brain = SupervisorBrain(bus, graph_store, ForgetLLM(), memory_engine=mem_engine, project_key="proj")
            self.addAsyncCleanup(bus.stop)
            self.addAsyncCleanup(brain.stop)

            # Seed pinned recalled notes on default and another active session
            other_ctx = brain._context("s_other")
            other_ctx.desktop.append_turn("user", "开始讨论简报", topic_id="topic_x")
            other_ctx.desktop.pin_recalled_note(
                RecalledContextItem("src_t", "旧规则笔记", "以后简报首行固定蓝杉简讯", source_session_id="s_src"),
                topic_id="topic_x",
            )
            other_ctx.desktop.pin_recalled_note(
                RecalledContextItem("src_t", "无关笔记", "保持简洁的接口注释", source_session_id="s_src"),
                topic_id="topic_x",
            )
            syn_events: list[dict] = []
            bus.tap(lambda ev: syn_events.append(ev.payload) if ev.kind == EventKind.SYNAPSE_UPDATED else None)

            bus.start()
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "忘掉简报首行偏好"}))
            await bus.drain_until_idle()

            self.assertEqual(mem_store.list_active_edges(src_id="workspace:proj", relation="workspace_rules"), [])
            self.assertTrue(syn_events)
            self.assertEqual(syn_events[0]["invalidation"], {"invalidated_summaries": 1, "purged_notes": 1})
            remaining = [item.label for item in other_ctx.desktop._recalled_notes["topic_x"]]
            self.assertEqual(remaining, ["无关笔记"])


if __name__ == "__main__":
    unittest.main()
