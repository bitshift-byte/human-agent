"""Tests for backend observability APIs wired into the frontend UI."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from human_agent.bootstrap import assemble_system


class FrontendObservabilityApisTest(unittest.TestCase):
    def test_state_memory_proactive_evaluation_and_settings_endpoints(self) -> None:
        async def run_test() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp) / "workspace"
                workspace.mkdir()
                eval_dir = workspace / "data" / "logs" / "eval"
                eval_dir.mkdir(parents=True)
                report_payload = {
                    "mode": "offline",
                    "generated_at": "2026-12-20T00:00:00+00:00",
                    "total": 2,
                    "passed": 2,
                    "pass_rate": 1.0,
                    "p50_latency_ms": 10.5,
                    "p95_latency_ms": 21.0,
                    "max_context_assembly_ms": 1.5,
                    "cases": [
                        {"id": "case_a", "dimension": "Memory", "passed": True, "latency_ms": 10.5, "detail": "ok"},
                        {"id": "case_b", "dimension": "Guard", "passed": True, "latency_ms": 21.0, "detail": "ok"},
                    ],
                }
                (eval_dir / "latest.json").write_text(json.dumps(report_payload), encoding="utf-8")
                (eval_dir / "eval_offline_20261220_000000.json").write_text(
                    json.dumps(report_payload), encoding="utf-8",
                )

                secret_token = "super-secret-webhook-token-12345"
                with patch.dict(os.environ, {
                    "OPENAI_API_KEY": "",
                    "HUMAN_AGENT_DISABLE_USER_SKILLS": "1",
                    "HUMAN_AGENT_PROACTIVE_WEBHOOK_TOKEN": secret_token,
                    "HUMAN_AGENT_FAST_REVIEW": "0",
                    "HUMAN_AGENT_PRE_DISPATCH_INTUITION": "1",
                    "HUMAN_AGENT_SANDBOX": "auto",
                }, clear=False):
                    system = assemble_system(
                        workspace_dir=workspace,
                        db_path=":memory:",
                        enable_dashboard=True,
                        port=0,
                    )
                    assert system.dashboard is not None
                    await system.dashboard.start()
                    try:
                        base = f"http://127.0.0.1:{system.dashboard.bound_port}"
                        async with httpx.AsyncClient(base_url=base, trust_env=False) as http:
                            # Create a session and simulate per-session memory funnel.
                            session_id = "sess-obs-1"
                            res_sess = await http.post("/api/sessions", json={"session_id": session_id, "title": "观测测试"})
                            self.assertEqual(res_sess.status_code, 201)
                            system.brain._latest_funnel[session_id] = {"candidates": 12, "selected": 4}

                            # 1) /api/state?session_id=... exposes runtime observability fields
                            res_state = await http.get(f"/api/state?session_id={session_id}")
                            self.assertEqual(res_state.status_code, 200)
                            status = res_state.json()["status"]
                            self.assertEqual(status["latest_memory_funnel"], {"candidates": 12, "selected": 4})
                            self.assertEqual(status["brain_mode"], "associative_v3")
                            self.assertIn("target_frame_tokens", status["frame_policy"])
                            self.assertIn("echoic_cap_tokens", status["frame_policy"])
                            self.assertIn("associative_cap_tokens", status["frame_policy"])
                            self.assertIn("unified_graph", status)
                            self.assertIsInstance(status["semantic_retrieval_enabled"], bool)
                            self.assertIn("compiled", status["precompiler"])
                            self.assertEqual(len(status["trust_tiers"]), 4)
                            self.assertIn("nightly_sleep", status)

                            # 2) /api/memory/context exposes consciousness_frame, brain_mode, frame_policy, unified_graph, funnel
                            res_mc = await http.get(f"/api/memory/context?session_id={session_id}")
                            self.assertEqual(res_mc.status_code, 200)
                            mc = res_mc.json()["memory_context"]
                            self.assertIn("consciousness_frame", mc)
                            self.assertEqual(mc["brain_mode"], "associative_v3")
                            self.assertIn("frame_policy", mc)
                            self.assertIn("unified_graph", mc)
                            self.assertIn("desktop_context", mc)
                            self.assertEqual(mc["funnel"]["candidates"], 12)
                            self.assertEqual(mc["funnel"]["selected"], 4)

                            # 3) /api/proactive?detail=1 exposes sensors and webhook WITHOUT leaking token
                            res_pro = await http.get(f"/api/proactive?detail=1&session_id={session_id}")
                            self.assertEqual(res_pro.status_code, 200)
                            pro_text = res_pro.text
                            self.assertNotIn(secret_token, pro_text)
                            pro = res_pro.json()
                            self.assertIn("sensors", pro)
                            self.assertIn("sources", pro["sensors"])
                            self.assertEqual(pro["webhook"]["endpoint"], "/api/proactive/webhook")
                            self.assertTrue(pro["webhook"]["token_configured"])

                            # 4) /api/evaluation exposes offline_report
                            res_eval = await http.get(f"/api/evaluation?session_id={session_id}")
                            self.assertEqual(res_eval.status_code, 200)
                            offline = res_eval.json()["offline_report"]
                            self.assertIsNotNone(offline)
                            self.assertEqual(offline["passed"], 2)
                            self.assertEqual(offline["total"], 2)
                            self.assertEqual(offline["history_count"], 1)
                            self.assertEqual(len(offline["cases"]), 2)

                            # 5) /api/settings/system persists & hot-applies microvm, fast_review_skip, pre_dispatch_intuition
                            res_save = await http.post("/api/settings/system", json={
                                "agent_policy": {
                                    "sandbox": "microvm",
                                    "fast_review_skip": True,
                                    "pre_dispatch_intuition": False,
                                },
                            })
                            self.assertEqual(res_save.status_code, 200)
                            policy = res_save.json()["agent_policy"]
                            self.assertEqual(policy["sandbox"], "microvm")
                            self.assertTrue(policy["fast_review_skip"])
                            self.assertFalse(policy["pre_dispatch_intuition"])
                            self.assertTrue(system.brain._fast_review_skip)
                            self.assertFalse(system.brain._pre_dispatch_intuition_enabled)

                            # Remove eval latest.json -> offline_report becomes None
                            (eval_dir / "latest.json").unlink()
                            res_eval_empty = await http.get(f"/api/evaluation?session_id={session_id}")
                            self.assertEqual(res_eval_empty.status_code, 200)
                            self.assertIsNone(res_eval_empty.json()["offline_report"])
                    finally:
                        await system.dashboard.stop()
                        await system.brain.stop()
                        system.store.close()
                        if system.shadow_store is not None:
                            system.shadow_store.close()

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
