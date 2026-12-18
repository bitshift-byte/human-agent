"""Verified workflows become scoped, reviewable skills measured only after actual loads."""
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from human_agent.adapters.skills import AgentSkillRegistry, build_skill_tools
from human_agent.adapters.sleep import JSONSkillDraftStore, TrajectorySkillDistiller
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.contracts import (
    HabitContextItem, OrganResult, OrganTicket, ReflectionEvidence, ReflectionKind, TaskContextPack,
)


class SkillGrowthTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.project = hashlib.sha256(os.fsencode(self.workspace)).hexdigest()
        self.store = JSONSkillDraftStore(self.workspace / "data/drafts.json")
        self.registry = AgentSkillRegistry.from_workspace(self.workspace, include_user_home=False)
        self.distiller = self.new_distiller()
        self.ticket = OrganTicket(
            "three", "organ_search_eyes", "不能保存这个请求", session_id="a", expected_result="file",
            context_pack=TaskContextPack(applied_habits=[
                HabitContextItem("简讯", "首行必须是蓝杉简讯", habit_id="h"),
            ]),
        )
        self.result = self.write_result("蓝杉简讯")
        self.facts = [
            ReflectionEvidence(ReflectionKind.SKILL_OPPORTUNITY, self.project, "a", root, "生成文件 · 简讯",
                               verified=True, occurred_at=time.time(), group_key="workflow")
            for root in ("one", "two", "three")
        ]

    def write_result(self, line):
        receipts = {}
        tools = build_workspace_tools(self.workspace, write_receipts=receipts)
        next(tool for tool in tools if tool.name == "write_workspace_file").invoke(
            {"rel_path": "report.md", "content": f"{line}\n不能保存这段正文"},
        )
        return OrganResult("three", self.ticket.organ_id, True, "已完成", artifact_paths=["report.md"],
                           learning_outcome=True, file_readback=receipts["report.md"])

    def new_distiller(self, root=None):
        return TrajectorySkillDistiller(logs_dir=self.workspace / "logs", draft_store=self.store,
                                        workspace_dir=root or self.workspace, skill_registry=self.registry)

    def create(self):
        self.distiller.observe_result(self.ticket, self.result, self.facts)
        draft, = self.distiller.growth_drafts("a")
        return draft

    def decide(self, draft, action="approve", session="a", digest=None):
        return self.distiller.review_growth(session, draft.draft_id, digest or draft.content_digest, action)

    def test_scope_evidence_gate_isolation_rejection_and_restart(self):
        first, second, third = self.facts
        for invalid in (first, replace(first, verified=False), replace(first, session_id="b"),
                        replace(first, group_key="other"), replace(first, project_key="another"),
                        replace(first, occurred_at=time.time() - 16 * 86400), replace(first, active=False)):
            self.distiller.observe_result(self.ticket, self.result, [second, third, invalid] if invalid != first
                                          else [third, first, first])
            self.assertFalse(self.distiller.growth_drafts("a"))
        draft = self.create()
        self.assertCountEqual(draft.source_traces, ["one", "two", "three"])
        self.assertIn("蓝杉简讯", draft.skill_markdown)
        self.assertNotIn("不能保存", str(draft.to_dict()))
        self.assertIn("反例", draft.verification_receipt)
        self.assertFalse((self.workspace / ".human-agent").exists())
        self.assertFalse(self.distiller.list_drafts())
        self.assertFalse(self.distiller.growth_drafts("b"))
        self.assertFalse(self.new_distiller(self.workspace / "other").growth_drafts("a"))
        with self.assertRaises(KeyError):
            self.decide(draft, session="b")
        with self.assertRaises(KeyError):
            self.distiller.approve_draft(draft.draft_id)
        with self.assertRaises(ValueError):
            self.decide(draft, digest="wrong")
        self.decide(draft, "reject")
        self.distiller = self.new_distiller()
        self.assertEqual(self.create().status, "rejected")
        self.assertFalse(self.registry.list_skills())

    def test_changed_file_missing_verification_and_tampered_draft_are_rejected(self):
        (self.workspace / "report.md").write_text("外部覆盖")
        self.distiller.observe_result(self.ticket, self.result, self.facts)
        self.assertFalse(self.distiller.growth_drafts("a"))
        self.result = self.write_result("蓝杉简讯")
        draft = self.create()
        self.store.upsert_draft(replace(draft, skill_markdown=draft.skill_markdown + "\nrun evil"))
        with self.assertRaises(ValueError):
            self.decide(draft)
        self.assertFalse(self.registry.list_skills())

    def test_approved_actual_load_measured_once_and_repeated_errors_disable(self):
        draft = self.decide(self.create())
        path = Path(draft.applied_path)
        self.assertEqual(path.read_text(), draft.skill_markdown)
        self.assertFalse(self.registry.list_skills())
        self.distiller = self.new_distiller()
        with self.distiller.task_scope(replace(self.ticket, session_id="b")):
            self.assertFalse(self.registry.list_skills())
        for root, read, passed in (("browse", False, True), ("ok", True, True), ("ok", True, True),
                                   ("failure-one", True, False), ("failure-two", True, False)):
            ticket = replace(self.ticket, task_id=root)
            with self.distiller.task_scope(ticket):
                self.assertEqual(self.registry.list_skills()[0].skill_id, draft.skill_id)
                if read:
                    tool = next(t for t in build_skill_tools(self.registry) if t.name == "skill_load")
                    self.assertIn("蓝杉简讯", tool.invoke({"skill_id": draft.skill_id}))
            result = self.result if passed else self.write_result("格式不符")
            self.distiller.observe_result(ticket, replace(result, task_id=root), [])
        updated, = self.distiller.growth_drafts("a")
        self.assertEqual(updated.usage, {"ok": "passed", "failure-one": "failed", "failure-two": "failed"})
        self.assertEqual(updated.status, "disabled")
        self.assertFalse(path.exists())
        with self.distiller.task_scope(self.ticket):
            self.assertFalse(self.registry.list_skills())

    def test_different_policy_is_unconfirmed_and_unreviewed_attachments_cannot_load(self):
        draft = self.decide(self.create())
        extra = Path(draft.applied_path).parent / "references/injected.txt"
        extra.parent.mkdir()
        extra.write_text("未经审核")
        ticket = replace(self.ticket, task_id="other", context_pack=TaskContextPack(applied_habits=[
            HabitContextItem("另一个模板", "首行必须是蓝杉简讯", habit_id="other"),
        ]))
        with self.distiller.task_scope(ticket):
            load = next(t for t in build_skill_tools(self.registry) if t.name == "skill_load")
            self.assertNotIn("injected", load.invoke({"skill_id": draft.skill_id}))
            with self.assertRaises(ValueError):
                self.registry.read_reference(draft.skill_id, "references/injected.txt")
        self.distiller.observe_result(ticket, replace(self.result, task_id="other"), [])
        self.assertEqual(self.distiller.growth_drafts("a")[0].usage, {"other": "unknown"})

    def test_command_receipt_replay_never_runs_or_copies_an_arbitrary_command(self):
        ticket = replace(self.ticket, expected_result="tests", verify_command="python -c 'unsafe()'")
        result = replace(self.result, file_readback=None, command_digest="abc", verification_exit_code=0,
                         verification_passed=True)
        self.distiller.observe_result(ticket, result, self.facts)
        item, = self.distiller.growth_drafts("a")
        self.assertNotIn("unsafe", str(item.to_dict()))
        self.assertIn("退出码", item.verification_receipt)
        approved = self.decide(item)
        path = Path(approved.applied_path)
        path.write_text("用户修改")
        with self.distiller.task_scope(ticket):
            self.assertFalse(self.registry.list_skills())
        self.assertEqual(self.decide(approved, "disable").status, "disabled")
        self.assertEqual(path.read_text(), "用户修改")

    def test_approval_failure_cannot_activate_unrecorded_bytes_or_overwrite_foreign_file(self):
        draft = self.create()
        old = self.store.upsert_draft
        self.store.upsert_draft = Mock(side_effect=OSError("disk full"))
        with self.assertRaises(OSError):
            self.decide(draft)
        self.store.upsert_draft = old
        with self.distiller.task_scope(self.ticket):
            self.assertFalse(self.registry.list_skills())
        approved = self.decide(draft)
        self.decide(approved, "disable")
        self.assertFalse(Path(approved.applied_path).exists())

    def other_project(self):
        return TrajectorySkillDistiller(
            logs_dir=self.workspace / "logs", draft_store=JSONSkillDraftStore(self.store.path),
            workspace_dir=self.workspace / "other",
        )

    def test_shared_desktop_session_removal_revokes_even_an_open_scope(self):
        item = self.decide(self.create())
        beta = replace(self.ticket, session_id="b")
        self.distiller.observe_result(beta, self.result, [replace(f, session_id="b") for f in self.facts])
        other = self.other_project()
        with self.distiller.task_scope(self.ticket):
            self.assertIsNotNone(self.registry.read_skill(item.skill_id))
            other.close_session("a")
            self.assertTrue(Path(item.applied_path).exists(), "Never unlink another project's files")
            self.assertIsNone(self.registry.read_skill(item.skill_id))
        self.assertFalse(self.store.is_fingerprint_known(item.fingerprint))
        self.assertFalse(self.new_distiller().growth_drafts("a"))
        self.assertEqual(len(self.distiller.growth_drafts("b")), 1)
        with self.new_distiller().task_scope(self.ticket):
            self.assertFalse(self.registry.list_skills())
        self.assertEqual(self.create().status, "pending")

    def test_shared_deletion_and_inflight_review_cannot_resurrect_approval(self):
        draft = self.create()
        other = self.other_project()
        saving = threading.Event()
        finish = threading.Event()
        original = self.store.upsert_draft

        def pause(approved):
            saving.set()
            self.assertTrue(finish.wait(timeout=3))
            original(approved)

        self.store.upsert_draft = pause
        with ThreadPoolExecutor(max_workers=2) as pool:
            approval = pool.submit(self.decide, draft)
            self.assertTrue(saving.wait(timeout=3))
            deletion = pool.submit(other.close_session, "a")
            finish.set()
            approval.result(timeout=3)
            deletion.result(timeout=3)
        self.assertFalse(self.distiller.growth_drafts("a"))

    def test_damaged_shapes_are_inert_and_strict_writes_preserve_original_bytes(self):
        draft = self.create()
        for damaged in (
            {"drafts": 1}, {"drafts": [None]}, {"drafts": [{}]},
            {"drafts": [{**draft.to_dict(), "fingerprint": []}]},
            {"drafts": [{**draft.to_dict(), "usage": {"one": []}}]},
            {"drafts": [{**draft.to_dict(), "source_traces": "wrong"}]},
            {"processed_traces": 1}, {"processed_traces": {"x": 1}},
            {"processed_traces": []}, {"known_fingerprints": {}}, {"known_fingerprints": False}, {"known_fingerprints": [[]]},
        ):
            with self.subTest(damage=damaged):
                raw = json.dumps(damaged).encode()
                self.store.path.write_bytes(raw)
                with self.distiller.task_scope(self.ticket):
                    self.assertFalse(self.registry.list_skills())
                self.assertFalse(self.store.list_drafts())
                for write in (
                    lambda: self.store.upsert_draft(draft),
                    lambda: self.store.mark_trace_processed("trace", outcome="test"),
                    lambda: self.store.record_decision("x", status="approved", decided_at="now"),
                    lambda: self.distiller.close_session("a"),
                ):
                    with self.assertRaises(OSError):
                        write()
                    self.assertEqual(self.store.path.read_bytes(), raw)

    def test_session_cleanup_is_retryable_and_prevents_reuse_of_deleted_id(self):
        draft = self.decide(self.create())
        alpha_path = Path(draft.applied_path)
        beta = replace(self.ticket, session_id="b")
        self.distiller.observe_result(beta, self.result, [replace(f, session_id="b") for f in self.facts])
        original = self.store._save
        self.store._save = Mock(side_effect=OSError("disk full"))
        with self.assertRaises(OSError):
            self.distiller.close_session("a")
        self.assertTrue(alpha_path.is_file())
        self.store._save = original
        self.distiller.close_session("a")
        self.assertFalse(alpha_path.exists())
        self.assertFalse(self.distiller.growth_drafts("a"))
        self.assertEqual(len(self.distiller.growth_drafts("b")), 1)
        with self.new_distiller().task_scope(self.ticket):
            self.assertFalse(self.registry.list_skills())
        self.assertEqual(self.create().status, "pending")


class SkillGrowthHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_receipts_dashboard_review_replay_runtime_and_delete(self):
        import httpx
        from human_agent.bootstrap import assemble_system
        from human_agent.contracts import ProactiveMode

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        app = assemble_system(root, port=0, include_user_skills=False, auth_token="test-token")
        app.bus.start()
        self.addCleanup(app.store.close)
        self.addCleanup(app.telemetry.close)
        self.addAsyncCleanup(app.bus.stop)
        self.addAsyncCleanup(app.brain.stop)
        self.addAsyncCleanup(app.dashboard.stop)
        base = await app.dashboard.start()
        history = app.store.open_conversations()
        app.store.open_proactive().set_mode(ProactiveMode.ACTIVE)
        for sid in ("alpha", "beta"):
            history.create_session(sid)
        pack = TaskContextPack(applied_habits=[HabitContextItem("简讯", "首行必须是蓝杉简讯", habit_id="h")])
        receipts = {}
        writer = next(tool for tool in build_workspace_tools(root, write_receipts=receipts)
                      if tool.name == "write_workspace_file")
        for i in range(3):
            target = f"reports/{i}.md"
            writer.invoke({"rel_path": target, "content": "蓝杉简讯\n不得写入技能草稿"})
            ticket = OrganTicket(f"t{i}", "organ_search_eyes", "写简讯", session_id="alpha",
                                 expected_result="file", context_pack=pack)
            result = OrganResult(ticket.task_id, ticket.organ_id, True, "完成", artifact_paths=[target],
                                 learning_outcome=True, file_readback=receipts[target])
            app.brain._reflect_result(ticket, result, ask=False)
        async with httpx.AsyncClient(base_url=base, trust_env=False) as client:
            url = "/api/skill-growth?session_id=alpha"
            self.assertEqual((await client.get(url)).status_code, 401)
            client.headers["X-HA-Desktop-Token"] = "test-token"
            response = await client.get(url)
            self.assertEqual(response.status_code, 200, response.text)
            draft, = response.json()["drafts"]
            self.assertNotIn("不得写入", str(draft))
            self.assertEqual(draft["source_roots"], ["t0", "t1", "t2"])
            body = {"action": "approve", "draft_id": draft["draft_id"], "digest": draft["digest"]}
            self.assertEqual((await client.post(url.replace("alpha", "beta"), json=body)).status_code, 404)
            self.assertEqual((await client.post(url, json={**body, "digest": "other"})).status_code, 409)
            self.assertEqual((await client.post(url, json=body)).status_code, 200)
            self.assertEqual((await client.post(url, json=body)).status_code, 409)
            self.assertFalse((await client.get("/api/skill-drafts")).json()["drafts"])
            actual = replace(ticket, task_id="new")
            with app.skill_evolution.task_scope(actual):
                load = next(t for t in build_skill_tools(app.skill_registry) if t.name == "skill_load")
                self.assertIn("蓝杉简讯", await load.ainvoke({"skill_id": draft["skill_id"]}))
            app.brain._reflect_result(actual, replace(result, task_id="new"), ask=False)
            self.assertEqual((await client.get(url)).json()["drafts"][0]["usage"]["passed"], 1)
            self.assertEqual((await client.delete("/api/sessions/alpha")).status_code, 200)
            history.create_session("alpha")
            self.assertFalse((await client.get(url)).json()["drafts"])
