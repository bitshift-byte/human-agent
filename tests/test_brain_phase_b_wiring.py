"""Integration tests for Phase B1+B2 runtime wiring (D1, D3, D4, D5)."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore, SQLiteShadowStore
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    FeedbackVerdict,
    HabitContextItem,
    ObservationEvent,
    ObservationSourceKind,
    OrganResult,
    OrganTicket,
    ProactiveMode,
    SalienceVerdict,
    TaskContextPack,
    VerifiedFile,
    WorkspaceBrief,
)
from human_agent.core.acceptance import compile_contract_from_text, evaluate_contract
from human_agent.core.bus import NerveBus
from human_agent.core.cognition import ShadowDeliveryObserver
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.orchestration import CerebellumOrchestrator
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
        return OrganResult(ticket.task_id, self.organ_id, True, "ok", exit_code=0)


class TestPhaseBWiring(unittest.IsolatedAsyncioTestCase):
    async def test_b1_d3_intuition_reaches_task_context_pack_render(self) -> None:
        pack = TaskContextPack(
            user_request="生成接口清单",
            applied_habits=[HabitContextItem("JSON 规范", "包含 service 和 endpoints", habit_id="h_json")],
            intuition_prompt="【提交前自查清单】\n- 确认 JSON 包含 service 和 endpoints",
        )
        rendered = pack.render("生成接口清单")
        self.assertIn("【提交前自查清单】", rendered)
        self.assertIn("service 和 endpoints", rendered)
        roundtrip = TaskContextPack.from_dict(
            {
                "user_request": "生成接口清单",
                "intuition_prompt": "【提交前避坑提醒】\n- 禁止保留 TODO",
            }
        )
        self.assertIsNotNone(roundtrip)
        assert roundtrip is not None
        self.assertIn("禁止保留 TODO", roundtrip.render())

        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"HUMAN_AGENT_PRE_DISPATCH_INTUITION": "1"}):
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            brain = SupervisorBrain(NerveBus(), store, _StubLLM())
            organ = _StubOrgan()
            brain.register_organ(organ)
            ticket = OrganTicket(
                task_id="t_pack",
                organ_id=organ.organ_id,
                instruction="生成 json 清单",
                user_request="生成 json 清单",
                expected_result="answer",
                read_only=True,
                context_pack=TaskContextPack(
                    applied_habits=[HabitContextItem("JSON 清单规范", "生成 json 清单须包含 service", habit_id="h1")]
                ),
            )
            brain._start_task(organ, ticket, "")
            running = brain._running_tickets["t_pack"]
            self.assertEqual(running.instruction, "生成 json 清单")
            self.assertIsNotNone(running.context_pack)
            assert running.context_pack is not None
            self.assertIn("提交前自查清单", running.context_pack.intuition_prompt)
            self.assertIn("提交前自查清单", running.context_pack.render(running.instruction))
            await brain.stop()
            store.close()

    async def test_b1_d4_shadow_store_persists_across_restart_and_http_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "shadow.db"
            s1 = SQLiteShadowStore(db_path)
            obs1 = ShadowDeliveryObserver(enabled=True, store=s1)
            for idx in range(3):
                obs1.observe(
                    root_task_id=f"root_{idx}",
                    session_id="sess_a",
                    task_kind="file",
                    organ_id="organ_search_eyes",
                    first_pass=False,
                    failed_check_keys=("citation",),
                    duration_ms=42.0,
                )
            s1.close()

            s2 = SQLiteShadowStore(db_path)
            obs2 = ShadowDeliveryObserver(enabled=True, store=s2)
            snap = obs2.snapshot(min_samples=3)
            self.assertEqual(snap["count"], 3)
            self.assertEqual(snap["gaps"][0]["check_key"], "citation")
            s2.close()

            # Verify /api/shadow and /api/shadow/purge through assembled HTTP server.
            ws = Path(tmp) / "ws"
            ws.mkdir()
            bundle = assemble_system(ws, db_path=ws / "data" / "brain.db", port=0, enable_dashboard=True)
            assert bundle.dashboard is not None
            url = await bundle.dashboard.start()
            try:
                bundle.brain._shadow_observer.observe(
                    root_task_id="http_r1",
                    session_id="default",
                    task_kind="file",
                    organ_id="organ_code_hands",
                    first_pass=True,
                )
                async with httpx.AsyncClient(base_url=url, timeout=10.0, trust_env=False) as client:
                    get_res = await client.get("/api/shadow")
                    self.assertEqual(get_res.status_code, 200)
                    self.assertEqual(get_res.json()["count"], 1)
                    purge_res = await client.post("/api/shadow/purge", json={"session_id": "default"})
                    self.assertEqual(purge_res.status_code, 200)
                    self.assertEqual(purge_res.json()["removed"], 1)
                    self.assertEqual(purge_res.json()["remaining"], 0)
            finally:
                await bundle.dashboard.stop()
                bundle.telemetry.close()
                if bundle.shadow_store is not None:
                    bundle.shadow_store.close()
                bundle.store.close()

    def test_b2_d1_contract_compiler_and_cerebellum_non_regression(self) -> None:
        json_contract = compile_contract_from_text("生成 manifest.json，必须包含键 service, version, endpoints", "manifest.json")
        self.assertIsNotNone(json_contract)
        assert json_contract is not None
        rows = evaluate_contract(json_contract, text='{"service":"a","version":"1","endpoints":["/"]}')
        self.assertEqual(rows[0]["status"], "passed")

        csv_contract = compile_contract_from_text("输出 orders.csv，包含列 order_id、amount_yuan", "orders.csv")
        self.assertIsNotNone(csv_contract)
        assert csv_contract is not None
        self.assertEqual(evaluate_contract(csv_contract, text="order_id,amount_yuan\nO1,120\n")[0]["status"], "passed")

        py_contract = compile_contract_from_text("创建 helper.py，定义函数 normalize_row, check_total", "helper.py")
        self.assertIsNotNone(py_contract)
        assert py_contract is not None
        self.assertEqual(
            evaluate_contract(py_contract, text="def normalize_row():\n    pass\n\ndef check_total():\n    pass\n")[0]["status"],
            "passed",
        )

        # Verify CerebellumOrchestrator._audit_bundle flags non_regression when v2 drops a valid diagram.
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            v1_path = ws / "flow.md"
            v2_path = ws / "flow-v2.md"
            v1_text = "```mermaid\nsequenceDiagram\nA->>B: ping\n```\n共1条消息\n"
            v2_text = "```mermaid\nsequenceDiagram\nA->>B: ping\n"  # broken closing fence
            v1_path.write_text(v1_text, encoding="utf-8")
            v2_path.write_text(v2_text, encoding="utf-8")
            verifier = AcceptanceVerifier(ws)

            class _FakeRun:
                sources: dict[str, str] = {}
                revisions = {"flow.md": "flow-v2.md"}
                results: dict = {}

            orch = CerebellumOrchestrator(
                worktrees=None,  # type: ignore[arg-type]
                board=None,  # type: ignore[arg-type]
                execute_step=None,  # type: ignore[arg-type]
                authorize=None,  # type: ignore[arg-type]
                verify=None,  # type: ignore[arg-type]
                on_step=None,  # type: ignore[arg-type]
                organ_ids=(),
                verifier=verifier,
            )
            outcome = orch._audit_bundle(
                _FakeRun(),
                OrganResult("t_rev", "organ_cerebellum", True, "ok", exit_code=0),
            )
            self.assertFalse(outcome.success)
            self.assertTrue(any(c["key"] == "non_regression" and c["status"] == "failed" for c in outcome.bundle_checks))

    def test_b2_d5_proactive_salience_weights_persist_and_exclude_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "brain.db"
            store = SQLiteGraphStore(path)
            proactive = store.open_proactive(project_key="proj_w")
            proactive.set_mode(ProactiveMode.ACTIVE)
            obs = ObservationEvent.create(
                ObservationSourceKind.WORKSPACE_FS,
                "src_demo",
                "文件变更",
                "检测到配置修改",
                severity_hint=0.9,
            )
            saved = proactive.record_observation(
                obs,
                1000.0,
                lambda _adm: SalienceVerdict(
                    passed=True,
                    salience_score=0.75,
                    threshold=0.55,
                    features={"prior": 0.9, "intention": 0.1, "energy": 0.1},
                ),
            )
            self.assertTrue(saved)
            from human_agent.contracts import AppraisalDecision, AppraisalLevel
            proactive.finish_observation(
                obs.observation_id,
                "notified",
                AppraisalDecision(AppraisalLevel.NOTIFY_YELLOW, 0.8, "配置变更", "请确认", "检测到重要配置修改"),
            )
            proactive.mark_delivered(obs.observation_id)
            proactive.apply_feedback(obs.observation_id, FeedbackVerdict.HELPFUL, 1005.0)
            w_after = proactive.salience_weights(obs.source_kind, obs.source_id)
            self.assertGreater(w_after.prior, 0.45)
            # Must not pollute attention_overrides UI list.
            self.assertFalse(any(row["source_kind"] == "salience_weights" for row in proactive.attention_overrides()))
            store.close()

            # Reopen and verify persistence.
            store2 = SQLiteGraphStore(path)
            proactive2 = store2.open_proactive(project_key="proj_w")
            w_reloaded = proactive2.salience_weights(obs.source_kind, obs.source_id)
            self.assertAlmostEqual(w_reloaded.prior, w_after.prior, places=4)
            store2.close()

    def test_b2_d5_ingest_episode_extracts_open_fact_slots_and_invalidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(mem_store, project_key="proj_live")
            engine.store_workspace_brief(
                WorkspaceBrief(project_key="proj_live", workspace_root=tmp, active_constraints=["old"])
            )
            engine.ingest_episode(
                session_id="s1",
                topic_id="t1",
                user_text="本项目分支策略统一采用 trunk_based。",
                assistant_text="已记住。",
            )
            self.assertEqual(
                mem_store.list_active_edges(src_id="workspace:proj_live", relation="workspace_rules"),
                [],
            )
            first = mem_store.list_active_edges(
                src_id="pref:branch_strategy", relation="uses_branch_strategy", project_key="proj_live"
            )
            self.assertEqual([e.dst_id for e in first], ["choice:trunk_based"])

            # Uncertain question must NOT overwrite confirmed fact.
            engine.ingest_episode(
                session_id="s1",
                topic_id="t1",
                user_text="本项目分支策略要不要改为 gitflow？",
                assistant_text="可以考虑评估。",
            )
            still = mem_store.list_active_edges(
                src_id="pref:branch_strategy", relation="uses_branch_strategy", project_key="proj_live"
            )
            self.assertEqual([e.dst_id for e in still], ["choice:trunk_based"])

            # Explicit revision supersedes old edge cleanly.
            engine.ingest_episode(
                session_id="s1",
                topic_id="t1",
                user_text="本项目分支策略改为 gitflow。",
                assistant_text="已更新。",
            )
            updated = mem_store.list_active_edges(
                src_id="pref:branch_strategy", relation="uses_branch_strategy", project_key="proj_live"
            )
            self.assertEqual([e.dst_id for e in updated], ["choice:gitflow"])
            mem_store.close()


if __name__ == "__main__":
    unittest.main()
