"""Tests for Stage 2 procedural skill distillation, admission gate, and HTTP review endpoints."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from human_agent.adapters.skills import AgentSkillRegistry, parse_skill_frontmatter, render_skill_markdown
from human_agent.adapters.sleep import JSONSkillDraftStore, TrajectorySkillDistiller
from human_agent.bootstrap import assemble_system
from human_agent.contracts import SkillDraftProposal
from human_agent.core.skill_evolution import extract_trace_evidence


def _write_trace(
    logs_dir: Path,
    name: str,
    *,
    task_id: str,
    organ_id: str = "organ_code_hands",
    instruction: str,
    step_count: int,
    tools: list[str],
    commands: list[tuple[str, int]] | None = None,
    tool_outputs: list[str] | None = None,
    final_summary: str = "任务已完成并通过验证。",
) -> Path:
    messages: list[dict[str, object]] = [{"type": "human", "content": instruction}]
    for idx, tname in enumerate(tools):
        messages.append({
            "type": "ai",
            "content": "",
            "tool_calls": [{"name": tname, "args": {"command": commands[idx][0]} if commands and idx < len(commands) else {}, "id": f"c_{idx}"}],
        })
        msg: dict[str, object] = {
            "type": "tool",
            "name": tname,
            "content": tool_outputs[idx] if tool_outputs and idx < len(tool_outputs) else "ok",
        }
        if commands and idx < len(commands):
            cmd_str, code = commands[idx]
            msg["command_result"] = {"executed": True, "exit_code": code, "command": cmd_str}
        messages.append(msg)
    messages.append({"type": "ai", "content": final_summary})
    payload = {
        "task_id": task_id,
        "organ_id": organ_id,
        "instruction": instruction,
        "step_count": step_count,
        "messages": messages,
    }
    path = logs_dir / f"{name}_react_trace.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class SkillDistillationTests(unittest.IsolatedAsyncioTestCase):
    def test_file_request_with_only_reads_is_observed_but_not_admitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = _write_trace(
                root, "quote", task_id="quote", instruction="读取资料后生成报价文件 quote.md",
                step_count=5, tools=["list_workspace_dir", "read_file_slice"],
                tool_outputs=["input.txt", "报价 100 元"], final_summary="已生成 quote.md，客观验收通过。",
            )
            raw = json.loads(trace.read_text())
            raw["expected_result"] = "file"
            for message in raw["messages"]:
                if message["type"] == "tool":
                    message["status"] = "success"
            trace.write_text(json.dumps(raw))
            store = JSONSkillDraftStore(root / "drafts.json")
            distiller = TrajectorySkillDistiller(logs_dir=root, draft_store=store, workspace_dir=root)
            self.assertEqual(distiller.run(), [])
            self.assertEqual(json.loads(store.path.read_text())["processed_traces"][trace.name]["outcome"], "unverified")
            self.assertFalse((root / ".human-agent").exists())
            self.assertEqual(distiller.run(), [])

    def test_inspection_and_write_evidence_survive_review_without_claiming_reuse(self):
        for expected, tool, status in (
            ("inspect", "read_file_slice", "read_observed"),
            ("file", "write_workspace_file", "write_observed"),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                trace = _write_trace(
                    root, expected, task_id=expected, instruction="核对报价明细", step_count=5,
                    tools=["list_workspace_dir", tool], tool_outputs=["quote.md", "quote.md 100 元"],
                )
                raw = json.loads(trace.read_text())
                raw["expected_result"] = expected
                for message in raw["messages"]:
                    if message["type"] == "tool":
                        message["status"] = "success"
                trace.write_text(json.dumps(raw))
                store = JSONSkillDraftStore(root / "drafts.json")
                distiller = TrajectorySkillDistiller(logs_dir=root, draft_store=store, workspace_dir=root)
                [draft] = distiller.run()
                self.assertNotIn("客观验收通过", draft.evidence_summary)
                self.assertNotIn("已验证", draft.description)
                self.assertIn("尚未验证复用", draft.evidence_summary)
                self.assertEqual((draft.status, draft.verification_status), ("pending", status))
                self.assertFalse((root / ".human-agent").exists())
                approved = distiller.approve_draft(draft.draft_id)
                self.assertEqual((approved.status, approved.verification_status), ("approved", status))
                self.assertEqual(store.get_draft(draft.draft_id).verification_status, status)

    def test_proposed_or_blocked_actions_and_invalid_receipts_are_not_evidence(self):
        command = {"executed": True, "exit_code": 0, "command": "pytest"}
        ai = {"type": "ai", "tool_calls": [{"name": "run_workspace_command", "args": {"command": "pytest"}}]}
        tool = {"type": "tool", "name": "run_workspace_command", "status": "success", "command_result": command}
        for expected, results in (
            ("command", []),
            ("command", [{**tool, "command_result": {**command, "executed": False}}]),
            ("command", [{**tool, "command_result": {**command, "exit_code": False}}]),
            ("command", [{**tool, "status": "error"}]),
            ("file", [tool]),
            ("inspect", [{"type": "tool", "name": "read_file_slice", "status": "error", "content": "拒绝访问"}]),
            ("inspect", [{"type": "tool", "name": "read_file_slice", "status": "success", "content": ""}]),
            ("inspect", [{"type": "tool", "name": "request_missing_input", "status": "success", "content": "缺材料"}]),
            ("tests", [{**tool, "content": "Ran 0 tests in 0.000s"}]),
            ("tests", [{**tool, "command_result": {**command, "command": "pwd"}}]),
            ("tests", [{**tool, "command_result": {**command, "command": "pytest --collect-only"}}]),
        ):
            with self.subTest(expected=expected, results=results):
                raw = {"expected_result": expected, "step_count": 4,
                       "messages": [ai, *results, {"type": "ai", "content": "已验收"}]}
                self.assertFalse(extract_trace_evidence(raw, "blocked.json").succeeded)

    def test_legacy_draft_missing_verification_does_not_repeat_a_blanket_pass_claim(self):
        item = SkillDraftProposal.from_dict({
            "draft_id": "old", "fingerprint": "old", "skill_id": "old", "name": "旧流程",
            "description": "从已验证 4 步轨迹沉淀：报价", "skill_markdown": "# 旧流程",
            "evidence_summary": "基于轨迹 old.json（客观验收通过）。", "status": "approved",
        })
        self.assertNotIn("客观验收通过", item.evidence_summary)
        self.assertNotIn("已验证", item.description)
        self.assertEqual((item.status, item.verification_status), ("approved", "unverified"))

    def test_verified_multistep_trace_creates_pending_draft_without_overwriting_active_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()

            existing_dir = root / ".agents" / "skills" / "existing_checker"
            existing_dir.mkdir(parents=True)
            existing_md = existing_dir / "SKILL.md"
            original_content = render_skill_markdown("Existing Checker", "Unrelated skill.", "# Existing\nKeep untouched.")
            existing_md.write_text(original_content, encoding="utf-8")

            # Verified multi-step trace (>= 3 steps, exit_code == 0)
            _write_trace(
                logs,
                "task_good",
                task_id="task_good",
                instruction="Run Python unit test pipeline and inspect logs",
                step_count=4,
                tools=["list_workspace_dir", "read_file_slice", "run_shell_command"],
                commands=[("", 0), ("", 0), (".venv/bin/python -m unittest discover -s tests", 0)],
            )
            # Trivial single-step trace (blocked by admission gate)
            _write_trace(
                logs,
                "task_trivial",
                task_id="task_trivial",
                instruction="Just read README quickly",
                step_count=1,
                tools=["read_file_slice"],
            )
            # Failed trace (blocked from new_skill)
            _write_trace(
                logs,
                "task_fail",
                task_id="task_fail",
                instruction="Deploy service check",
                step_count=4,
                tools=["run_shell_command"],
                commands=[("deploy --check", 1)],
                tool_outputs=["PermissionError: denied"],
                final_summary="执行失败，缺少权限。",
            )

            registry = AgentSkillRegistry.from_workspace(root, include_user_home=False)
            store = JSONSkillDraftStore(root / "data" / "skill_drafts.json")
            distiller = TrajectorySkillDistiller(
                logs_dir=logs, draft_store=store, workspace_dir=root, skill_registry=registry,
            )

            created = distiller.run()
            self.assertEqual(len(created), 1)
            draft = created[0]
            self.assertEqual(draft.kind, "new_skill")
            self.assertNotIn("客观验收通过", draft.evidence_summary)
            self.assertEqual(draft.verification_status, "command_succeeded")
            self.assertEqual(draft.status, "pending")
            self.assertEqual(existing_md.read_text(encoding="utf-8"), original_content)
            self.assertFalse((root / ".human-agent" / "skills").exists())

            fm, body = parse_skill_frontmatter(draft.skill_markdown)
            self.assertIn("name", fm)
            self.assertIn("description", fm)
            self.assertIn("run_shell_command", body)

            # Re-running is idempotent
            self.assertEqual(distiller.run(), [])

            # Approve materializes SKILL.md into .human-agent/skills and registry discovers it
            approved = distiller.approve_draft(draft.draft_id, note="looks good")
            self.assertEqual(approved.status, "approved")
            self.assertIsNotNone(approved.applied_path)
            self.assertTrue(Path(approved.applied_path).is_file())

            discovered_ids = {s.skill_id for s in registry.list_skills()}
            self.assertIn(draft.skill_id, discovered_ids)

            with self.assertRaises(ValueError):
                distiller.approve_draft(draft.draft_id)

    def test_recurring_failures_propose_refine_patch_and_rejection_prevents_reproposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()

            skill_dir = root / ".agents" / "skills" / "api_verifier"
            skill_dir.mkdir(parents=True)
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text(
                render_skill_markdown("API Verifier", "Run api_verifier smoke tests.", "# Steps\n1. Run smoke check."),
                encoding="utf-8",
            )

            for idx in (1, 2):
                _write_trace(
                    logs,
                    f"task_err_{idx}",
                    task_id=f"task_err_{idx}",
                    instruction=f"Use api_verifier smoke test batch {idx}",
                    step_count=3,
                    tools=["run_shell_command"],
                    commands=[("python smoke.py", 1)],
                    tool_outputs=["ModuleNotFoundError: No module named 'httpx'"],
                    final_summary="运行失败：缺少 httpx 模块。",
                )

            registry = AgentSkillRegistry.from_workspace(root, include_user_home=False)
            store = JSONSkillDraftStore(root / "data" / "skill_drafts.json")
            distiller = TrajectorySkillDistiller(
                logs_dir=logs, draft_store=store, workspace_dir=root, skill_registry=registry,
            )

            patches = distiller.run()
            self.assertEqual(len(patches), 1)
            patch_draft = patches[0]
            self.assertEqual(patch_draft.kind, "refine_patch")
            self.assertEqual(patch_draft.verification_status, "failure_observed")
            self.assertEqual(patch_draft.skill_id, "api_verifier")
            self.assertIn("ModuleNotFoundError", patch_draft.diff_preview)
            self.assertNotIn("踩坑与防错清单", skill_file.read_text(encoding="utf-8"))

            # Reject once, then add 2 more traces with same failure -> must NOT re-propose
            rejected = distiller.reject_draft(patch_draft.draft_id, note="环境问题已修复")
            self.assertEqual(rejected.status, "rejected")
            for idx in (3, 4):
                _write_trace(
                    logs,
                    f"task_err_{idx}",
                    task_id=f"task_err_{idx}",
                    instruction=f"Use api_verifier smoke test batch {idx}",
                    step_count=3,
                    tools=["run_shell_command"],
                    commands=[("python smoke.py", 1)],
                    tool_outputs=["ModuleNotFoundError: No module named 'httpx'"],
                    final_summary="运行失败：缺少 httpx 模块。",
                )
            self.assertEqual(distiller.run(), [])

            # Distinct recurring failure produces a new patch that appends cleanly on approval
            for idx in (5, 6):
                _write_trace(
                    logs,
                    f"task_perm_{idx}",
                    task_id=f"task_perm_{idx}",
                    instruction=f"Use api_verifier smoke test auth {idx}",
                    step_count=3,
                    tools=["run_shell_command"],
                    commands=[("python smoke.py", 1)],
                    tool_outputs=["PermissionError: Operation not permitted on socket"],
                    final_summary="执行失败：权限受限。",
                )
            second_batch = distiller.run()
            self.assertEqual(len(second_batch), 1)
            approved = distiller.approve_draft(second_batch[0].draft_id)
            self.assertEqual(approved.status, "approved")
            merged_text = skill_file.read_text(encoding="utf-8")
            self.assertIn("1. Run smoke check.", merged_text)
            self.assertIn("PermissionError", merged_text)

    async def test_dashboard_sleep_distills_and_approves_skill_draft_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "data" / "logs"
            logs.mkdir(parents=True)
            _write_trace(
                logs,
                "task_e2e_ok",
                task_id="task_e2e_ok",
                instruction="Audit repository layout and run unit verification",
                step_count=5,
                tools=["list_workspace_dir", "read_file_slice", "run_shell_command"],
                commands=[("", 0), ("", 0), ("python -m unittest discover -s tests", 0)],
            )

            app = assemble_system(root, db_path=root / "data" / "brain.db", port=0, include_user_skills=False)
            assert app.dashboard is not None
            app.bus.start()
            await app.dashboard.start()
            base_url = f"http://127.0.0.1:{app.dashboard.bound_port}"
            try:
                async with httpx.AsyncClient(trust_env=False, base_url=base_url) as client:
                    sleep_res = await client.post("/api/sleep", json={})
                    self.assertEqual(sleep_res.status_code, 200)
                    report = sleep_res.json()["report"]
                    self.assertEqual(report["skill_drafts_created"], 1)
                    self.assertGreaterEqual(report["precompiled_facts"], 1)

                    drafts_res = await client.get("/api/skill-drafts?status=pending")
                    self.assertEqual(drafts_res.status_code, 200)
                    drafts = drafts_res.json()["drafts"]
                    self.assertEqual(len(drafts), 1)
                    draft_id = drafts[0]["draft_id"]

                    approve_res = await client.post(f"/api/skill-drafts/{draft_id}/approve", json={})
                    self.assertEqual(approve_res.status_code, 200)
                    self.assertEqual(approve_res.json()["draft"]["status"], "approved")

                    skills_res = await client.get("/api/skills")
                    self.assertEqual(skills_res.status_code, 200)
                    skill_ids = [s["skill_id"] for s in skills_res.json()["skills"]]
                    self.assertIn(drafts[0]["skill_id"], skill_ids)
            finally:
                await app.dashboard.stop()
                await app.bus.stop()
                app.store.close()

    def test_llm_semantic_refiner_enriches_draft_and_falls_back_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            _write_trace(
                logs,
                "task_sem_1",
                task_id="task_sem_1",
                instruction="Check project git status and run smoke tests cleanly",
                step_count=4,
                tools=["list_workspace_dir", "run_shell_command"],
                commands=[("", 0), ("pytest -q", 0)],
            )
            _write_trace(
                logs,
                "task_sem_2",
                task_id="task_sem_2",
                instruction="Format frontend bundle and verify TypeScript compile",
                step_count=4,
                tools=["list_workspace_dir", "read_file_slice", "run_shell_command"],
                commands=[("", 0), ("", 0), ("npm run build", 0)],
            )

            registry = AgentSkillRegistry.from_workspace(root, include_user_home=False)
            store = JSONSkillDraftStore(root / "data" / "skill_drafts.json")

            def _refiner(draft, raw_trace):
                if "pytest" in json.dumps(raw_trace):
                    return (
                        "---\n"
                        "name: Smoke Test Pipeline\n"
                        "description: Run repository inspection followed by pytest -q cleanly.\n"
                        "allowed-tools: list_workspace_dir run_shell_command\n"
                        "---\n\n"
                        "# Smoke Test Pipeline\n\n"
                        "## 执行步骤\n1. 先浏览目录确认环境，再执行 `pytest -q` 验证通过。\n"
                    )
                raise RuntimeError("simulated transient model error")

            distiller = TrajectorySkillDistiller(
                logs_dir=logs,
                draft_store=store,
                workspace_dir=root,
                skill_registry=registry,
                semantic_refiner=_refiner,
            )
            drafts = distiller.run()
            self.assertEqual(len(drafts), 2)
            enriched = next(d for d in drafts if d.name == "Smoke Test Pipeline")
            self.assertIn("pytest -q", enriched.skill_markdown)
            self.assertIn("LLM 语义精炼", enriched.evidence_summary)
            self.assertEqual(enriched.status, "pending")

            fallback = next(d for d in drafts if d.draft_id != enriched.draft_id)
            self.assertEqual(fallback.status, "pending")
            self.assertIn("npm run build", fallback.skill_markdown)
            self.assertNotIn("LLM 语义精炼", fallback.evidence_summary)


if __name__ == "__main__":
    unittest.main()
