"""Regression tests covering D0-D5 brain mechanism defect optimizations."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.contracts import (
    AssertionRule,
    AttentionThreshold,
    BiTemporalEdge,
    BudgetUsage,
    EventKind,
    FeedbackVerdict,
    HabitContextItem,
    NeuralEvent,
    ObservationAdmission,
    ObservationSourceKind,
    OrganResult,
    OrganTicket,
    ProactiveMode,
    ProceduralKnowledgeItem,
    SalienceWeights,
    SignalLamp,
    TargetedReplacement,
    TaskContextPack,
    TrustTier,
    VerificationContract,
    VerifiedFile,
    WorkspaceBrief,
)
from human_agent.core.evaluation import (
    VerifierPackRegistry,
    apply_targeted_patch,
    evaluate_contract,
    verify_non_regression_patch,
)
from human_agent.core.bus import NerveBus
from human_agent.core.cognition import (
    PreDispatchIntuitionCompiler,
    ShadowDeliveryObserver,
    TrustPolicyEngine,
    UnifiedKnowledgeIndex,
)
from human_agent.core.evaluation import AblationTaskCase, run_intuition_ablation
from human_agent.core.memory import (
    FactSlotRegistry,
    HippocampalMemoryEngine,
    StructuredFactProposal,
)
from human_agent.core.proactive import SalienceGate, ThresholdCalibrator
from human_agent.core.supervisor import SupervisorBrain


class _StubLLM:
    provider_name = "stub"
    review_enabled = False

    async def decide(self, *args, **kwargs):
        raise RuntimeError("unused")


class _StubOrgan:
    organ_id = "organ_search_eyes"
    display_name = "检索专员"
    core_summary = "检索"
    skill_doc_path = "SKILL.md"
    supported_results = ("file", "answer", "review")
    trigger_cues = ("检索", "清单")
    read_only = True

    def is_available(self) -> bool:
        return True

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        return OrganResult(
            task_id=ticket.task_id,
            organ_id=self.organ_id,
            success=True,
            one_line_summary="已完成",
            deliverable_text=ticket.instruction,
            exit_code=0,
        )


class _DummyDomainPack:
    pack_id = "custom_banner_pack"

    def supports(self, spec: dict) -> bool:
        return bool(spec.get("require_banner"))

    def evaluate(
        self,
        spec: dict,
        *,
        text: str | None = None,
        sources: dict[str, str] | None = None,
        result: OrganResult | None = None,
    ) -> dict[str, tuple[bool | None, str]]:
        ok = bool(text and text.startswith("BANNER:"))
        return {"banner": (ok, "首行包含 BANNER: 前缀" if ok else "缺少 BANNER: 前缀")}


class TestBrainDefectOptimizations(unittest.IsolatedAsyncioTestCase):
    # --- D0: on_cron_tick missing `b = self._brain` ---
    async def test_d0_on_cron_tick_dispatches_observation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            bus = NerveBus()
            brain = SupervisorBrain(bus, store, _StubLLM())
            seen: list[NeuralEvent] = []

            async def _capture(event: NeuralEvent) -> None:
                seen.append(event)

            brain._on_observation = _capture  # type: ignore[method-assign]
            await brain._on_cron_tick(
                NeuralEvent(
                    kind=EventKind.CRON_TICK,
                    lamp=SignalLamp.GREEN,
                    source="scheduler",
                    payload={"check_name": "磁盘巡检", "anomaly": True, "detail": "usage 92%"},
                )
            )
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0].kind, EventKind.OBSERVATION_RECEIVED)
            self.assertEqual(seen[0].payload["observation"].title, "磁盘巡检")

    # --- D1: VerificationContract, VerifierPackRegistry, TargetedReplacement, Non-regression ---
    def test_d1_verification_contract_rules(self) -> None:
        contract = VerificationContract(
            contract_id="vc_demo",
            version=1,
            artifact="out.json",
            rules=(
                AssertionRule(key="nonempty", kind="file_nonempty"),
                AssertionRule(key="keys", kind="json_keys", expected=["service", "count"]),
                AssertionRule(key="forbid_todo", kind="text_forbid", expected="TODO"),
                AssertionRule(key="num", kind="numeric_tolerance", pattern='"count":', expected=20, tolerance=0),
                AssertionRule(key="cmd", kind="command_exit_zero"),
                AssertionRule(key="src", kind="source_contains", target="input.txt", expected="alpha"),
            ),
        )
        res = OrganResult("t1", "organ_code_hands", True, "ok", exit_code=0, verification_passed=True)
        rows = evaluate_contract(
            contract,
            text='{"service": "alpha", "count": 20}',
            sources={"input.txt": "service is alpha"},
            result=res,
        )
        self.assertTrue(all(r["status"] == "passed" for r in rows), rows)

        csv_contract = VerificationContract(
            contract_id="vc_csv",
            version=1,
            artifact="orders.csv",
            rules=(
                AssertionRule(
                    key="schema",
                    kind="csv_schema",
                    expected={"columns": ["order_id", "amount_yuan"], "exact_rows": 2},
                ),
            ),
        )
        csv_ok = evaluate_contract(csv_contract, text="order_id,amount_yuan\nO1,120\nO2,240\n")
        self.assertEqual(csv_ok[0]["status"], "passed")
        csv_bad = evaluate_contract(csv_contract, text="order_id,amount_yuan\nO1,120\n")
        self.assertEqual(csv_bad[0]["status"], "failed")

        py_contract = VerificationContract(
            contract_id="vc_py",
            version=1,
            artifact="mod.py",
            rules=(AssertionRule(key="ast", kind="python_ast_symbols", expected=["Foo", "bar"]),),
        )
        py_ok = evaluate_contract(py_contract, text="class Foo:\n    pass\n\ndef bar():\n    return 1\n")
        self.assertEqual(py_ok[0]["status"], "passed")
        py_bad = evaluate_contract(py_contract, text="def bar(:\n    pass\n")
        self.assertEqual(py_bad[0]["status"], "failed")

    def test_d1_targeted_patch_and_non_regression_gate(self) -> None:
        original = "# 流程图（18 条消息）\n\n流程共 18 条消息。\n"
        # Ambiguous replacement without anchor must be rejected.
        ambiguous = apply_targeted_patch(original, (TargetedReplacement(old="18 条消息", new="20 条消息"),))
        self.assertIsNone(ambiguous)

        patched = apply_targeted_patch(
            original,
            (
                TargetedReplacement(old="18 条消息", new="20 条消息", anchor_before="（", anchor_after="）"),
                TargetedReplacement(old="18 条消息", new="20 条消息", anchor_before="流程共 ", anchor_after="。"),
            ),
        )
        self.assertEqual(patched, "# 流程图（20 条消息）\n\n流程共 20 条消息。\n")

        contract = VerificationContract(
            contract_id="vc_flow",
            version=1,
            artifact="flow.md",
            rules=(
                AssertionRule(key="title_20", kind="first_line_contains", expected="# 流程图（20 条消息）"),
                AssertionRule(key="body_20", kind="text_contains", expected="共 20 条消息"),
            ),
        )
        # A6-style regression: title updated to 20, body number dropped.
        regressed_candidate = "# 流程图（20 条消息）\n\n流程已完成。\n"
        ok, _, regressed = verify_non_regression_patch(contract, patched or "", regressed_candidate)
        self.assertFalse(ok)
        self.assertEqual(regressed, ["body_20"])

        ok_good, _, regressed_good = verify_non_regression_patch(contract, original, patched or "")
        self.assertTrue(ok_good)
        self.assertEqual(regressed_good, [])

    def test_d1_acceptance_verifier_and_domain_pack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            artifact = ws / "report.txt"
            content = "BANNER: OK\nline2\n"
            artifact.write_text(content, encoding="utf-8")
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()

            verifier = AcceptanceVerifier(ws)
            self.assertTrue(verifier.matches("report.txt", digest))
            self.assertEqual(verifier.read_bytes("report.txt"), content.encode("utf-8"))

            contract = VerificationContract(
                contract_id="vc_lines",
                version=1,
                artifact="report.txt",
                rules=(AssertionRule(key="two_lines", kind="line_count", expected=2),),
            )
            passed = evaluate_contract(contract, text=content)
            self.assertEqual(passed[0]["status"], "passed")
            failed = evaluate_contract(contract, text="only one line")
            self.assertEqual(failed[0]["status"], "failed")

    # --- D2: UnifiedKnowledgeIndex & ReviewCoordinator ---
    def test_d2_unified_knowledge_index_and_fact_conflicts(self) -> None:
        items = UnifiedKnowledgeIndex.collect_procedural(
            habits=[
                {"item_id": "h1", "scope": "proj_a", "summary": "生成周报时使用三段式结构", "tags": ["周报", "报告"]},
                {"item_id": "h_other", "scope": "project:proj_b", "summary": "其它项目规范", "tags": ["周报"]},
            ],
            skills=[
                {"item_id": "s1", "scope": "proj_a", "summary": "json 清单须含 endpoints", "tags": ["json", "清单"], "verified_count": 3},
            ],
            methods=[
                {"item_id": "m1", "scope": "proj_a", "summary": "订单按订单号去重并换算分元", "tags": ["订单", "csv"], "verified_count": 4},
            ],
            lessons=[
                {"item_id": "l1", "scope": "global", "summary": "引用原文须带行号", "tags": ["引用", "原文"]},
            ],
            project_key="proj_a",
        )
        ids = {it.item_id for it in items}
        self.assertEqual(ids, {"h1", "s1", "m1", "l1"})

        selected = UnifiedKnowledgeIndex.select_relevant(items, query="帮我写本周周报")
        self.assertEqual([i.item_id for i in selected], ["h1"])

        overridden = UnifiedKnowledgeIndex.select_relevant(items, query="不要按三段式写周报")
        self.assertEqual(overridden, [])

        unified = UnifiedKnowledgeIndex.unify_facts(
            memory_edges=[
                BiTemporalEdge(
                    edge_id="e1",
                    src_id="pref:database",
                    relation="uses_database",
                    dst_id="choice:postgres",
                    fact_text="postgres",
                    source_episode_id="ep1",
                    valid_from="2026-12-01T00:00:00Z",
                ),
            ],
            cognition_facts=[
                {
                    "subject": "database",
                    "metric": "uses_database",
                    "value": "sqlite",
                    "unit": "",
                    "state": "active",
                },
            ],
        )
        self.assertEqual(len(unified["conflicts"]), 1)
        self.assertTrue(unified["conflicts"][0]["cross_layer"])

    # --- D3: PreDispatchIntuitionCompiler & 3-Arm Ablation ---
    async def test_d3_intuition_compiler_and_supervisor_toggle(self) -> None:
        compiler = PreDispatchIntuitionCompiler(max_chars=180, max_items=3)
        empty = compiler.compile(query="你好世界", knowledge_items=())
        self.assertEqual(empty.render_prompt_block(), "")
        self.assertEqual(empty.char_count, 0)

        items = (
            ProceduralKnowledgeItem(
                item_id="skill_1",
                source_kind="skill",
                scope="default",
                trigger_tags=("json", "清单"),
                guidance="输出 JSON 必须包含 service 和 endpoints。",
                confidence=0.9,
                verified_count=3,
                status="active",
            ),
        )
        pack = compiler.compile(query="生成 json 清单", knowledge_items=items, failure_counts={"json_keys": 3})
        block = pack.render_prompt_block()
        self.assertIn("输出 JSON 必须包含", block)
        self.assertIn("failure:json_keys", pack.applied_item_ids)
        self.assertLessEqual(pack.char_count, 180)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HUMAN_AGENT_PRE_DISPATCH_INTUITION": "1"}):
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            brain = SupervisorBrain(NerveBus(), store, _StubLLM())
            organ = _StubOrgan()
            brain.register_organ(organ)
            ticket = OrganTicket(
                task_id="task_int_1",
                organ_id=organ.organ_id,
                instruction="生成 json 清单",
                user_request="生成 json 清单",
                expected_result="answer",
                read_only=True,
                context_pack=TaskContextPack(
                    applied_habits=[
                        HabitContextItem(
                            habit_id="habit_json",
                            title="JSON 清单规范",
                            summary="生成 json 清单时必须包含 service 和 version。",
                        )
                    ]
                ),
            )
            brain._start_task(organ, ticket, "")
            running = brain._running_tickets["task_int_1"]
            self.assertIn("habit_json", running.routing.get("intuition_item_ids", []))
            self.assertIn("提交前自查清单", running.routing.get("intuition_prompt", ""))
            self.assertEqual(running.instruction, "生成 json 清单")
            await brain.stop()

    def test_d3_failure_counts_filtered_by_artifact_and_task_context(self) -> None:
        compiler = PreDispatchIntuitionCompiler()
        noisy_counts = {
            "csv_schema": 5,
            "json_keys": 4,
            "python_ast_symbols": 3,
            "messages": 3,
            "diagram": 2,
        }

        py_pack = compiler.compile(
            query="编写校验模块",
            failure_counts=noisy_counts,
            task_kind="file",
            artifact_paths=["data/artifacts/validator.py"],
        )
        self.assertEqual(py_pack.applied_item_ids, ("failure:python_ast_symbols",))

        mermaid_pack = compiler.compile(
            query="画一份 Mermaid 时序图说明文档",
            failure_counts=noisy_counts,
            task_kind="file",
            artifact_paths=["data/artifacts/flow.md"],
        )
        self.assertEqual(set(mermaid_pack.applied_item_ids), {"failure:messages", "failure:diagram"})

        json_pack = compiler.compile(
            query="生成服务清单",
            failure_counts=noisy_counts,
            task_kind="file",
            artifact_paths=["data/artifacts/manifest.json"],
        )
        self.assertEqual(json_pack.applied_item_ids, ("failure:json_keys",))

    def test_d3_three_arm_ablation_metrics(self) -> None:
        case = AblationTaskCase(
            case_id="c1",
            task_kind="file",
            query="生成 json 配置",
            contract=VerificationContract(
                contract_id="c1",
                version=1,
                artifact="a.json",
                rules=(AssertionRule(key="keys", kind="json_keys", expected=["a", "b"]),),
            ),
            bare_first_draft='{"a": 1}',
            intuition_first_draft='{"a": 1, "b": 2}',
            repair_replacements=(TargetedReplacement(old='"a": 1}', new='"a": 1, "b": 2}'),),
            knowledge_items=(
                ProceduralKnowledgeItem(
                    item_id="k1",
                    source_kind="skill",
                    scope="default",
                    trigger_tags=("json", "配置"),
                    guidance="JSON 必须包含 a 和 b 键。",
                    confidence=0.9,
                    verified_count=3,
                    status="active",
                ),
            ),
            regressing_draft='{"b": 2}',
        )
        comp = run_intuition_ablation([case])
        self.assertEqual(comp.arms["bare_baseline"].first_pass_rate, 0.0)
        self.assertEqual(comp.arms["post_hoc_only"].first_pass_rate, 0.0)
        self.assertEqual(comp.arms["post_hoc_only"].final_pass_rate, 1.0)
        self.assertEqual(comp.arms["intuition_full"].first_pass_rate, 1.0)
        self.assertEqual(comp.deltas["intuition_vs_post_hoc_first_pass"], 1.0)
        self.assertEqual(comp.arms["post_hoc_only"].regression_blocked_count, 1)

    # --- D4: TrustPolicyEngine & ShadowDeliveryObserver ---
    def test_d4_trust_tiers_and_shadow_observer(self) -> None:
        policy = TrustPolicyEngine()
        d0 = policy.evaluate("shadow_observe", observe_enabled=True)
        self.assertEqual(d0.tier, TrustTier.TIER_0_OBSERVE)
        self.assertTrue(d0.allowed)
        self.assertFalse(d0.require_approval)
        self.assertTrue(d0.shadow_only)

        d2 = policy.evaluate("staged_repair", session_write_approved=False)
        self.assertEqual(d2.tier, TrustTier.TIER_2_REVERSIBLE_WRITE)
        self.assertFalse(d2.allowed)
        self.assertTrue(d2.require_approval)

        d3 = policy.evaluate("merge_branch", session_write_approved=True, explicit_step_approved=False)
        self.assertEqual(d3.tier, TrustTier.TIER_3_IRREVERSIBLE)
        self.assertFalse(d3.allowed)
        self.assertTrue(d3.require_approval)

        d3_ok = policy.evaluate("merge_branch", explicit_step_approved=True)
        self.assertTrue(d3_ok.allowed)

        observer = ShadowDeliveryObserver(enabled=True, policy=policy)
        for idx in range(3):
            observer.observe(
                root_task_id=f"r{idx}",
                session_id="s1",
                task_kind="file",
                organ_id="organ_search_eyes",
                first_pass=False,
                failed_check_keys=("citation",),
                duration_ms=100.0,
            )
        # Deduplicate by root_task_id.
        observer.observe(
            root_task_id="r0",
            session_id="s1",
            task_kind="file",
            organ_id="organ_search_eyes",
            first_pass=False,
            failed_check_keys=("citation",),
        )
        self.assertEqual(len(observer.records), 3)
        gaps = observer.summarize_gaps(observer.records, min_samples=3)
        self.assertEqual(gaps[0]["check_key"], "citation")
        self.assertEqual(gaps[0]["failures"], 3)
        removed = observer.purge(session_id="s1")
        self.assertEqual(removed, 3)
        self.assertEqual(len(observer.records), 0)

    # --- D5: Adaptive SalienceWeights & Open StructuredFactProposal ---
    def test_d5_adaptive_salience_weights(self) -> None:
        gate = SalienceGate()
        admission = ObservationAdmission(
            mode=ProactiveMode.ACTIVE,
            attention=AttentionThreshold(threshold=0.5),
            budget=BudgetUsage(),
        )
        default_verdict = gate.evaluate(
            admission,
            severity=0.8,
            source_kind=ObservationSourceKind.WORKSPACE_FS,
            intention_boost=0.4,
            neuron_energy=0.2,
        )
        custom_weights = SalienceWeights.normalized(0.6, 0.2, 0.2)
        custom_verdict = gate.evaluate(
            admission,
            severity=0.8,
            source_kind=ObservationSourceKind.WORKSPACE_FS,
            intention_boost=0.4,
            neuron_energy=0.2,
            weights=custom_weights,
        )
        self.assertAlmostEqual(default_verdict.salience_score, round(0.45 * 0.8 + 0.30 * 0.4 + 0.25 * 0.2, 4))
        self.assertGreater(custom_verdict.salience_score, default_verdict.salience_score)

        cal = ThresholdCalibrator()
        w = SalienceWeights()
        for _ in range(20):
            w = cal.calibrate_weights(w, FeedbackVerdict.HELPFUL, prior=1.0, intention=0.0, energy=0.0)
        self.assertLessEqual(w.prior, 0.70)
        self.assertGreaterEqual(w.energy, 0.15)
        self.assertAlmostEqual(w.prior + w.intention + w.energy, 1.0, places=3)

        for _ in range(20):
            w = cal.calibrate_weights(w, FeedbackVerdict.DISMISSED, prior=1.0, intention=0.0, energy=0.0)
        self.assertGreaterEqual(w.prior, 0.15)
        self.assertAlmostEqual(w.prior + w.intention + w.energy, 1.0, places=3)

    def test_d5_open_structured_fact_slots_and_safety_gates(self) -> None:
        # Reject assistant suggestions, questions, negations, low confidence.
        bad_cases = [
            StructuredFactProposal("ci_provider", "uses_ci", "github_actions", "我们用 GitHub Actions", speaker="assistant"),
            StructuredFactProposal("ci_provider", "uses_ci", "github_actions", "要不要改用 GitHub Actions？"),
            StructuredFactProposal("ci_provider", "uses_ci", "github_actions", "不要使用 GitHub Actions"),
            StructuredFactProposal("ci_provider", "uses_ci", "github_actions", "以后用 GitHub Actions", confidence=0.5),
            StructuredFactProposal("Bad-Key!", "uses_ci", "github_actions", "以后用 GitHub Actions"),
        ]
        for bad in bad_cases:
            ok, _ = FactSlotRegistry.validate_proposal(bad)
            self.assertFalse(ok, bad)

        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(mem_store, project_key="proj_open")
            engine.store_workspace_brief(
                WorkspaceBrief(
                    project_key="proj_open",
                    workspace_root=tmp,
                    active_constraints=["old summary"],
                )
            )
            ok1, _ = engine.apply_structured_fact(
                StructuredFactProposal("ci_provider", "uses_ci", "gitlab_ci", "本项目 CI 统一用 GitLab CI"),
                session_id="s1",
            )
            self.assertTrue(ok1)
            # Precompiled workspace summaries must be invalidated immediately.
            self.assertEqual(
                mem_store.list_active_edges(src_id="workspace:proj_open", relation="workspace_rules"),
                [],
            )
            ok2, _ = engine.apply_structured_fact(
                StructuredFactProposal("ci_provider", "uses_ci", "github_actions", "本项目 CI 改为 GitHub Actions"),
                session_id="s2",
            )
            self.assertTrue(ok2)
            active = mem_store.list_active_edges(
                src_id="pref:ci_provider",
                relation="uses_ci",
                project_key="proj_open",
            )
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].dst_id, "choice:github_actions")

    def test_code_task_filters_doc_failure_noise_and_bilingual_memory_extraction(self) -> None:
        compiler = PreDispatchIntuitionCompiler()
        pack = compiler.compile(
            query="重构认证中间件并补单测",
            failure_counts={"citation": 5, "date": 4, "number": 3, "tests": 3},
            task_kind="code_change",
            artifact_paths=["human_agent/core/auth.py"],
        )
        self.assertEqual(pack.applied_item_ids, ("failure:tests",))

        doc_pack = compiler.compile(
            query="写一份华东销售月报并引用原文",
            failure_counts={"citation": 5, "tests": 3},
            task_kind="file",
            artifact_paths=["data/artifacts/report.md"],
        )
        self.assertEqual(doc_pack.applied_item_ids, ("failure:citation",))

        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(mem_store, project_key="proj_bi")
            engine.ingest_episode(
                session_id="s1",
                topic_id="t1",
                user_text="We must use uv for dependencies. We switched cache to Redis. 部署方式改用蓝绿发布。",
                assistant_text="Noted.",
            )
            state = mem_store.get_topic_state("t1")
            self.assertIsNotNone(state)
            assert state is not None
            self.assertTrue(any("must use uv" in c.lower() for c in state.constraints), state.constraints)
            self.assertTrue(any("switched cache to redis" in d["text"].lower() for d in state.decisions), state.decisions)

            cache_edges = mem_store.list_active_edges(src_id="pref:cache_backend", relation="uses_cache", project_key="proj_bi")
            self.assertEqual(len(cache_edges), 1)
            self.assertEqual(cache_edges[0].dst_id, "choice:Redis")

            deploy_edges = mem_store.list_active_edges(
                src_id="pref:deploy_strategy", relation="uses_deploy_strategy", project_key="proj_bi",
            )
            self.assertEqual(len(deploy_edges), 1)
            self.assertEqual(deploy_edges[0].dst_id, "choice:蓝绿发布")


if __name__ == "__main__":
    unittest.main()
