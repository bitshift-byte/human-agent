"""A choice, an actual tool load and verified use are three different observations."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from human_agent.adapters.skills import AgentSkillRegistry, build_skill_tools, preload_skill_markdown
from human_agent.adapters.sleep import JSONSkillDraftStore, TrajectorySkillDistiller
from human_agent.contracts import (
    HabitContextItem, OrganResult, OrganRuntimeConfig, OrganTicket, ReflectionEvidence, ReflectionKind,
    SkillBindingConfig, TaskContextPack, VerifiedFile,
)
from human_agent.dashboard.api.skill_growth import skill_growth_request


class SkillTransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = JSONSkillDraftStore(self.root / "drafts.json")
        self.registry = AgentSkillRegistry.from_workspace(self.root, include_user_home=False)
        self.source = self.distiller(self.root)
        self.ticket = OrganTicket("job", "organ_search_eyes", "整理本次材料",
                                  user_request="继续按上次的样式整理第三场活动。", session_id="alpha",
                                  expected_result="file")
        self.draft = self.approve_template("蓝杉简讯")
        self.loader = next(t for t in build_skill_tools(self.registry) if t.name == "skill_load")
        env = patch.dict(os.environ, HUMAN_AGENT_SKILL_AUTO_MATCH="1", HUMAN_AGENT_SKILL_SESSION_TRANSFER="1",
                         HUMAN_AGENT_SKILL_PROJECT_TRANSFER="0")
        env.start()
        self.addCleanup(env.stop)

    def distiller(self, root):
        return TrajectorySkillDistiller(logs_dir=root / "logs", draft_store=self.store, workspace_dir=root)

    def approve_template(self, title):
        project = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        pack = TaskContextPack(applied_habits=[HabitContextItem("简讯", f"首行必须是{title}", habit_id=title)])
        facts = [
            ReflectionEvidence(ReflectionKind.SKILL_OPPORTUNITY, project, "alpha", root, "生成文件",
                               verified=True, occurred_at=time.time(), group_key=title)
            for root in ("first", "second", "job")
        ]
        self.source.observe_result(replace(self.ticket, context_pack=pack), self.result(title), facts)
        draft = next(d for d in self.source.growth_drafts("alpha") if d.workflow_key == title)
        return self.source.review_growth("alpha", draft.draft_id, draft.content_digest, "approve")

    def result(self, title):
        file = VerifiedFile("report.md", hashlib.sha256(title.encode()).hexdigest(), (title, "保密正文"))
        return OrganResult("job", self.ticket.organ_id, True, "完成", artifact_paths=[file.path],
                           file_readback=lambda: file, learning_outcome=True)

    def test_default_preload_pins_only_selected_and_counts_actual_use(self):
        ticket = self.source.prepare_ticket(self.ticket)
        match = ticket.routing["skill_match"]
        self.assertEqual(match["selected"], self.draft.skill_id)
        self.assertEqual(match["digest"], self.draft.content_digest)
        self.assertEqual(match["loaded"], [])
        self.assertIsNone(ticket.context_pack)
        self.assertNotIn("蓝杉", str(match))
        with self.source.task_scope(ticket):
            self.assertEqual(preload_skill_markdown(self.registry, [], char_budget=10), "")
            self.assertIn("蓝杉简讯", preload_skill_markdown(self.registry, [], char_budget=1000))
        self.source.observe_result(ticket, self.result("蓝杉简讯"), [])
        self.assertEqual(match["loaded"], [self.draft.skill_id])
        self.assertEqual(match["verdict"], "passed")
        self.assertEqual(self.source.growth_drafts("alpha")[0].usage, {"job": "passed"})

    def test_override_no_match_and_permissions_cannot_be_bypassed_by_direct_tool(self):
        for ticket in (
            replace(self.ticket, user_request="这次不要标题，只给日期。"),
            replace(self.ticket, user_request="把报告改用 JSON 格式，按上次材料整理。"),
            replace(self.ticket, user_request="请写一份旅游攻略"),
            replace(self.ticket, user_request="本次不要用技能 " + self.draft.skill_id),
            replace(self.ticket, session_id="beta"),
            replace(self.ticket, read_only=True),
            replace(self.ticket, restricted_tools=["skill_search"]),
            replace(self.ticket, organ_config=OrganRuntimeConfig(skills=SkillBindingConfig(mode="none"))),
            replace(self.ticket, organ_config=OrganRuntimeConfig(skills=SkillBindingConfig(mode="scoped"))),
            replace(self.ticket, context_pack=TaskContextPack(applied_habits=[
                HabitContextItem("新版", "首行必须是新简讯", habit_id="n"),
            ])),
        ):
            with self.subTest(ticket=ticket):
                current = self.source.prepare_ticket(ticket)
                self.assertFalse(current.routing["skill_match"]["selected"])
                with self.source.task_scope(current):
                    self.assertNotIn("蓝杉", self.loader.invoke({"skill_id": self.draft.skill_id}))
                    self.assertFalse(preload_skill_markdown(self.registry, [self.draft.skill_id], char_budget=2000))
        self.assertEqual(self.source.growth_drafts("alpha")[0].status, "approved")
        self.assertTrue(self.source.prepare_ticket(self.ticket).routing["skill_match"]["selected"])

    def test_ambiguity_asks_for_format_and_explicit_choice_suppresses_other_tools(self):
        other = self.approve_template("橙叶记录")
        match = self.source.prepare_ticket(self.ticket).routing["skill_match"]
        self.assertEqual(match["decision"], "ambiguous")
        self.assertIn("蓝杉简讯", match["question"])
        self.assertIn("橙叶记录", match["question"])
        self.assertFalse(match["selected"])
        for request in ("请按蓝杉简讯的样式整理", "用技能 " + self.draft.skill_id):
            current = self.source.prepare_ticket(replace(self.ticket, user_request=request))
            self.assertEqual(current.routing["skill_match"]["selected"], self.draft.skill_id)
            with self.source.task_scope(current):
                self.assertNotIn("橙叶", self.loader.invoke({"skill_id": other.skill_id}))

    def test_revoked_queued_or_recreated_session_cannot_recover_old_version(self):
        ticket = self.source.prepare_ticket(self.ticket)
        with self.source.task_scope(ticket):
            self.source.close_session("alpha")
            new = self.approve_template("蓝杉简讯")
            self.assertNotEqual(new.content_digest, self.draft.content_digest)
            self.assertFalse(self.registry.read_skill(self.draft.skill_id))
        with self.source.task_scope(ticket):
            self.assertFalse(self.registry.list_skills())
        self.assertEqual(ticket.routing["skill_match"]["decision"], "unavailable")
        with self.assertRaises(ValueError):
            self.source.review_growth("alpha", self.draft.draft_id, self.draft.content_digest, "disable")
        current = self.source.prepare_ticket(self.ticket)
        Path(new.applied_path).write_text("修改过的内容")
        with self.source.task_scope(current):
            self.assertFalse(self.registry.list_skills())
        self.assertEqual(current.routing["skill_match"]["decision"], "unavailable")

    def test_explicit_transfer_rechecks_target_and_revocation(self):
        other = self.distiller(self.root / "target")
        self.assertEqual(self.source.prepare_ticket(replace(
            self.ticket, user_request="另一个项目也这样做。"
        )).routing["skill_match"]["decision"], "transfer_required")
        with self.assertRaises(ValueError):
            self.issue("project")
        code = self.issue("session")
        self.assertNotIn("蓝杉", code)
        with self.assertRaises(ValueError):
            other.redeem_transfer("beta", code, {"1": "绿萝速报"})
        with self.assertRaises(ValueError):
            self.source.redeem_transfer("beta", code, {"1": "../old/private"})
        pending = self.source.redeem_transfer("beta", code, {"1": "绿萝速报"})
        self.assertEqual(pending.status, "pending")
        self.assertFalse(pending.source_traces)
        self.assertIn("反例", pending.verification_receipt)
        for forbidden in ("蓝杉", "保密正文", "report.md", "alpha", "first", str(self.root)):
            self.assertNotIn(forbidden, str(pending.to_dict()))
        with self.assertRaises(ValueError):
            self.source.redeem_transfer("gamma", code, {"1": "绿萝速报"})
        target = replace(self.ticket, session_id="beta")
        self.assertFalse(self.source.prepare_ticket(target).routing["skill_match"]["selected"])
        self.source.review_growth("beta", pending.draft_id, pending.content_digest, "approve")
        prepared = self.source.prepare_ticket(target)
        with self.source.task_scope(prepared):
            self.assertIn("绿萝速报", preload_skill_markdown(self.registry, [], char_budget=1000))
            self.source.review_growth("alpha", self.draft.draft_id, self.draft.content_digest, "disable")
            self.assertIsNone(self.registry.read_skill(pending.skill_id))
        self.assertFalse(self.source.prepare_ticket(target).routing["skill_match"]["selected"])

    def issue(self, kind):
        return self.source.issue_transfer("alpha", self.draft.draft_id, self.draft.content_digest, kind)

    def test_cross_project_requires_separate_switch_and_new_approval(self):
        other = self.distiller(self.root / "target")
        with patch.dict(os.environ, HUMAN_AGENT_SKILL_PROJECT_TRANSFER="1", HUMAN_AGENT_SKILL_SESSION_TRANSFER="0"):
            with self.assertRaises(ValueError):
                self.issue("session")
            code = self.issue("project")
            with self.assertRaises(ValueError):
                self.source.redeem_transfer("beta", code, {"1": "目标简报"})
            pending = other.redeem_transfer("beta", code, {"1": "目标简报"})
            other.review_growth("beta", pending.draft_id, pending.content_digest, "approve")
            ticket = other.prepare_ticket(replace(self.ticket, session_id="beta"))
            self.assertEqual(ticket.routing["skill_match"]["selected"], pending.skill_id)
            registry = AgentSkillRegistry.from_workspace(self.root / "target", include_user_home=False)
            with other.task_scope(ticket):
                body = preload_skill_markdown(registry, [], char_budget=1000)
                self.assertIn("目标简报", body)
                self.assertNotIn("蓝杉", body)
        with other.task_scope(ticket):
            self.assertFalse(registry.list_skills())

    def test_gate_rejection_and_inconclusive_measurement_do_not_count_as_success(self):
        for i, verdict in enumerate(("unknown", "failed", "failed")):
            key = f"task{i}"
            ticket = self.source.prepare_ticket(replace(self.ticket, task_id=key))
            with self.source.task_scope(ticket):
                self.assertTrue(preload_skill_markdown(self.registry, [], char_budget=1000))
            self.source.observe_result(ticket, replace(self.result("蓝杉简讯"), task_id=key, acceptance_outcome=verdict), [])
            self.assertEqual(ticket.routing["skill_match"]["verdict"], verdict)
        self.assertEqual(self.source.growth_drafts("alpha")[0].status, "disabled")

    def test_api_requires_explicit_consent_and_rejects_stale_or_replayed_codes(self):
        class History:
            def get_session(self, session):
                return session in {"alpha", "beta"}

        def request(session, **data):
            return skill_growth_request(self.source, History(), "POST" if data else "GET",
                                        {"session_id": [session]}, data)

        status, response = request("alpha")
        self.assertEqual(status, 200)
        self.assertEqual(response["transfer"], {"session": True, "project": False})
        source = {"action": "issue_transfer", "draft_id": self.draft.draft_id, "digest": self.draft.content_digest,
                  "kind": "session"}
        self.assertEqual(request("beta", **source)[0], 404)
        self.assertEqual(request("alpha", **{**source, "digest": "bad"})[0], 409)
        code = request("alpha", **source)[1]["code"]
        self.assertNotIn(code, str(request("alpha")))
        self.assertNotIn(code, self.store.path.read_text())
        self.assertEqual(request("beta", action="redeem_transfer", code=code, fields=["绿萝简讯"])[0], 400)
        proposal = {"action": "redeem_transfer", "code": code, "fields": {"1": "绿萝简讯"}}
        self.assertEqual(request("deleted", **proposal)[0], 404)
        self.assertEqual(request("beta", **proposal)[1]["draft"]["status"], "pending")
        self.assertEqual(request("beta", **proposal)[0], 409)
        self.assertNotIn("蓝杉", str(request("beta")))

    def test_partial_load_copied_execution_context_and_reserved_id_cannot_escape_scope(self):
        import contextvars

        ticket = self.source.prepare_ticket(self.ticket)
        shadow = self.root / ".agents/skills" / self.draft.skill_id / "SKILL.md"
        shadow.parent.mkdir(parents=True)
        shadow.write_text("未批准版本")
        with self.source.task_scope(ticket):
            self.assertFalse(preload_skill_markdown(self.registry, [], char_budget=90))
            copied = contextvars.copy_context()
            self.assertIsNotNone(self.registry.read_skill(self.draft.skill_id))
            with self.assertRaises(ValueError):
                self.registry.import_to_organ_proposal(self.draft.skill_id)
        self.assertEqual(ticket.routing["skill_match"]["loaded"], [])
        self.assertIsNone(copied.run(self.registry.read_skill, self.draft.skill_id))
        self.assertIsNone(self.registry.read_skill(self.draft.skill_id))

    def test_expiry_reissue_and_queued_permission_change(self):
        old = self.issue("session")
        code = self.issue("session")
        with self.assertRaises(ValueError):
            self.source.redeem_transfer("beta", old, {"1": "新标题"})
        with patch("human_agent.adapters.sleep.skill_transfer.time.time", return_value=time.time() + 901):
            with self.assertRaises(ValueError):
                self.source.redeem_transfer("beta", code, {"1": "新标题"})
        queued = self.source.prepare_ticket(self.ticket)
        changed = replace(queued, user_request="这次只要日期")
        with self.source.task_scope(changed):
            self.assertIsNone(self.registry.read_skill(self.draft.skill_id))
        with patch.dict(os.environ, HUMAN_AGENT_SKILL_AUTO_MATCH="0"):
            ticket = self.source.prepare_ticket(self.ticket)
            self.assertFalse(ticket.routing["skill_match"]["selected"])
            with self.source.task_scope(queued):
                self.assertFalse(preload_skill_markdown(self.registry, [], char_budget=1000))

    def test_matching_uses_concrete_policy_without_old_prompt_or_newly_supplied_title(self):
        pack = TaskContextPack(applied_habits=[HabitContextItem("简讯", "首行必须是蓝杉简讯", habit_id="h")])
        original = replace(self.ticket, user_request="为今天的活动写一份简讯", context_pack=pack)
        self.assertEqual(self.source.prepare_ticket(original).routing["skill_match"]["selected"], self.draft.skill_id)
        for text in ("按上次的样式整理，标题写成「其他简讯」。", "不要蓝杉简讯，换个写法。", "拒绝迁移到另一个项目。"):
            ticket = self.source.prepare_ticket(replace(original, user_request=text))
            self.assertFalse(ticket.routing["skill_match"]["selected"], text)
            self.assertFalse(ticket.routing["skill_match"]["question"], text)
        self.assertIs(original.context_pack, pack)

    def test_http_real_session_store_activation_and_revoke(self):
        import asyncio
        import httpx
        from human_agent.bootstrap import assemble_system

        async def exercise():
            app = assemble_system(self.root, port=0, include_user_skills=False, auth_token="gate")
            app.bus.start()
            try:
                base = await app.dashboard.start()
                history = app.store.open_conversations()
                for session in ("alpha", "beta"):
                    history.create_session(session)
                store = JSONSkillDraftStore(self.root / "data/skill_drafts.json")
                store.upsert_draft(self.draft)
                async with httpx.AsyncClient(base_url=base, trust_env=False) as client:
                    source = "/api/skill-growth?session_id=alpha"
                    target = "/api/skill-growth?session_id=beta"
                    grant = {"draft_id": self.draft.draft_id, "digest": self.draft.content_digest,
                             "action": "issue_transfer", "kind": "session"}
                    self.assertEqual((await client.post(source, json=grant)).status_code, 401)
                    client.headers["X-HA-Desktop-Token"] = "gate"
                    code = (await client.post(source, json=grant)).json()["code"]
                    request = {"action": "redeem_transfer", "code": code, "fields": {"1": "新简讯"}}
                    pending = (await client.post(target, json=request)).json()["draft"]
                    self.assertEqual(pending["status"], "pending")
                    self.assertNotIn("蓝杉", str(pending))
                    approve = {"action": "approve", "draft_id": pending["draft_id"], "digest": pending["digest"]}
                    self.assertEqual((await client.post(target, json=approve)).status_code, 200)
                    ticket = app.skill_evolution.prepare_ticket(replace(self.ticket, session_id="beta"))
                    with app.skill_evolution.task_scope(ticket):
                        self.assertIn("新简讯", preload_skill_markdown(app.skill_registry, [], char_budget=1000))
                        self.assertEqual((await client.delete("/api/sessions/alpha")).status_code, 200)
                        self.assertIsNone(app.skill_registry.read_skill(pending["skill_id"]))
                    history.create_session("alpha")
                    self.assertFalse(app.skill_evolution.prepare_ticket(ticket).routing["skill_match"]["selected"])
                    self.assertIn("撤回", (await client.get(target)).json()["drafts"][0]["disabled_reason"])
            finally:
                await app.dashboard.stop()
                await app.brain.stop()
                await app.bus.stop()
                app.telemetry.close()
                app.store.close()

        asyncio.run(exercise())

    def test_frozen_date_line_and_declared_title_win_over_ambiguous_repeat(self):
        for spec in ({"kind": "card", "title": "另一种格式"}, {"kind": "card", "date_line": 1},
                     {"kind": "sheet"}):
            current = self.source.prepare_ticket(replace(self.ticket, requirements=spec))
            self.assertFalse(current.routing["skill_match"]["selected"])
        current = self.source.prepare_ticket(replace(
            self.ticket, user_request="按上次样式做，第二行用本次活动日期。",
            requirements={"kind": "card", "date_line": 2, "line_count": 2, "title": "蓝杉简讯"},
        ))
        self.assertEqual(current.routing["skill_match"]["selected"], self.draft.skill_id)

    def test_repeated_prepare_does_not_refresh_a_queued_version(self):
        old = self.source.prepare_ticket(self.ticket)
        self.source.close_session("alpha")
        self.approve_template("蓝杉简讯")
        again = self.source.prepare_ticket(old)
        self.assertEqual(again.routing["skill_match"]["decision"], "unavailable")
        with self.source.task_scope(again):
            self.assertFalse(self.registry.list_skills())
        still_old = self.source.prepare_ticket(again)
        self.assertFalse(still_old.routing["skill_match"]["selected"])

    def test_actual_langgraph_prompt_separates_method_and_current_material(self):
        import asyncio
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
        from langchain_core.messages import AIMessage
        from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime

        prompts = []

        class Chat(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages, *args, **kwargs):
                prompts.append(str(messages[0].content))
                return super()._generate(messages, *args, **kwargs)

        async def run(request):
            runtime = LangGraphSubAgentRuntime(self.root, api_key="test", skill_registry=self.registry)
            ticket = self.source.prepare_ticket(replace(self.ticket, user_request=request))
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI",
                       return_value=Chat(responses=[AIMessage("结束。")])):
                with self.source.task_scope(ticket):
                    await runtime.run_task(task_id=ticket.task_id, organ_id=ticket.organ_id, system_skill_md="",
                                           instruction=ticket.instruction, user_request=ticket.user_request,
                                           expected_result="file")
            return ticket.routing["skill_match"]

        first = asyncio.run(run("按上次样式整理第三场活动。"))
        self.assertIn("第1行应逐字写入「蓝杉简讯」。", prompts[-1])
        self.assertNotIn("保密正文", prompts[-1])
        self.assertEqual(first["loaded"], [self.draft.skill_id])
        second = asyncio.run(run("这次不要标题，只给日期。"))
        self.assertNotIn("蓝杉简讯", prompts[-1])
        self.assertEqual(second["loaded"], [])

    def test_verified_date_card_reuses_rule_and_never_copies_previous_date(self):
        spec = {"kind": "card", "line_count": 2, "date_line": 2, "title": "山茶简讯",
                "required": ["path", "structure", "title", "date"]}
        pack = TaskContextPack(applied_habits=[HabitContextItem("简讯", "首行必须是山茶简讯", habit_id="m")])
        ticket = replace(self.ticket, context_pack=pack, requirements=spec)
        result = replace(self.result("山茶简讯"), acceptance_outcome="passed",
                         file_readback=lambda: VerifiedFile("report.md", "digest", ("山茶简讯", "2026-01-02")))
        facts = [ReflectionEvidence(ReflectionKind.SKILL_OPPORTUNITY, self.draft.project_key, "alpha", root,
                                    "简讯", verified=True, occurred_at=time.time(), group_key="card")
                 for root in ("a", "b", "job")]
        self.source.observe_result(ticket, result, facts)
        draft = next(d for d in self.source.growth_drafts("alpha") if d.workflow_key == "card")
        self.assertIn("本次材料的日期", draft.skill_markdown)
        self.assertIn("日期反例", draft.verification_receipt)
        self.assertNotIn("2026-01-02", str(draft.to_dict()))
        self.source.review_growth("alpha", draft.draft_id, draft.content_digest, "approve")
        self.assertEqual(self.source.prepare_ticket(ticket).routing["skill_match"]["selected"], draft.skill_id)
        from human_agent.adapters.acceptance import AcceptanceVerifier
        from human_agent.core.goals import DeliveryReview
        history = unittest.mock.Mock()
        history.session_generation.return_value = "g"
        history.acceptance_history.return_value = []
        review = DeliveryReview(history, draft.project_key, AcceptanceVerifier(self.root), None, repairs_enabled=False)
        (self.root / "input4.txt").write_text("活动日期为 2026-12-21。")
        reuse = replace(self.ticket, context_pack=pack, user_request="读取 input4.txt，按上次样式生成文件 next.md。")
        bound = review.prepare(self.source.prepare_ticket(reuse), None)
        self.assertEqual(bound.requirements["title"], "山茶简讯")
        self.assertEqual(bound.requirements["date_line"], 2)
        self.assertEqual(bound.requirements["sources"][0]["path"], "input4.txt")
        for request in ("按上次样式整理，第一行写「山茶简讯」，第二行写「地点待定」。", "不要使用山茶简讯。"):
            conflict = replace(ticket, user_request=request)
            self.assertEqual(self.source.prepare_ticket(conflict).routing["skill_match"]["decision"], "override")
        code = self.source.issue_transfer("alpha", draft.draft_id, draft.content_digest, "session")
        target = self.source.redeem_transfer("beta", code, {"1": "青松简讯"})
        self.assertIn("本次材料的日期", target.skill_markdown)
        self.assertNotIn("山茶", str(target.to_dict()))
        self.assertNotIn("2026-01-02", str(target.to_dict()))
        self.source.review_growth("beta", target.draft_id, target.content_digest, "approve")
        foreign = replace(self.ticket, session_id="beta", instruction="沿用 onlydate.md，不要标题。",
                          user_request="读取 input4.txt，按上次样式生成文件 pine.md。",
                          context_pack=TaskContextPack(applied_habits=pack.applied_habits,
                                                       recent_artifacts=["onlydate.md"],
                                                       recent_context="上个对话临时要求不要标题"))
        current = review.prepare(self.source.prepare_ticket(foreign), None)
        self.assertEqual(current.requirements["title"], "青松简讯")
        self.assertNotIn("onlydate.md", current.instruction)
        self.assertNotIn("不要标题", current.context_pack.recent_context)
        self.assertEqual(current.source_needed, "input4.txt")
        with self.source.task_scope(current):
            from human_agent.adapters.skills import active_skill_scope
            self.assertEqual(active_skill_scope.get().card, ("input4.txt", "pine.md", "青松简讯"))
        override = self.source.prepare_ticket(replace(foreign, user_request="按上次样式，第一行写「松林通讯」。"))
        self.assertFalse(override.routing["skill_match"]["selected"])
