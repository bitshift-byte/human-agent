"""Tests for agentskills.io discovery, 3-layer progressive disclosure, and dynamic organ import."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from human_agent.adapters.skills import (
    AgentSkillRegistry,
    build_skill_tools,
    parse_skill_frontmatter,
    render_skill_markdown,
)
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.core.dynamic_organs import DynamicOrganManager


class _FakeSkillChat(FakeMessagesListChatModel):
    bound_tool_names: list[str] = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tool_names = [t.name for t in tools]
        return self


class AgentSkillsTests(unittest.IsolatedAsyncioTestCase):
    def test_frontmatter_parsing_rendering_and_priority(self) -> None:
        rendered = render_skill_markdown(
            "release-checklist",
            "Run release verification and changelog checks.",
            "# Steps\n1. Check tests\n2. Verify tag",
            allowed_tools=["read_file_slice", "rg_search"],
        )
        fm, body = parse_skill_frontmatter(rendered)
        self.assertEqual(fm["name"], "release-checklist")
        self.assertIn("release verification", fm["description"])
        self.assertIn("1. Check tests", body)

        plain_fm, plain_body = parse_skill_frontmatter("# Plain Skill\nJust markdown instructions.")
        self.assertEqual(plain_fm, {})
        self.assertIn("Just markdown instructions.", plain_body)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_skills = root / "ws" / ".agents" / "skills" / "deploy_helper"
            home_skills = root / "home" / ".agents" / "skills" / "deploy_helper"
            ws_skills.mkdir(parents=True)
            home_skills.mkdir(parents=True)
            (ws_skills / "SKILL.md").write_text(
                render_skill_markdown("Deploy Helper WS", "Workspace override deploy steps", "# WS Body"),
                encoding="utf-8",
            )
            (home_skills / "SKILL.md").write_text(
                render_skill_markdown("Deploy Helper Home", "Home deploy steps", "# Home Body"),
                encoding="utf-8",
            )
            registry = AgentSkillRegistry([("workspace", root / "ws" / ".agents" / "skills"),
                                           ("user_home", root / "home" / ".agents" / "skills")])
            skills = registry.list_skills()
            self.assertEqual(len(skills), 1)
            self.assertEqual(skills[0].source, "workspace")
            self.assertEqual(skills[0].name, "Deploy Helper WS")

    def test_progressive_tools_traversal_guard_and_import_to_organ(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill_dir = root / ".agents" / "skills" / "sql_auditor"
            refs_dir = skill_dir / "references"
            scripts_dir = skill_dir / "scripts"
            refs_dir.mkdir(parents=True)
            scripts_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                render_skill_markdown(
                    "SQL Auditor",
                    "Audit SQL migrations for destructive locks and missing indexes.",
                    "# SQL Audit Guide\nAlways inspect migration DDL before running.",
                ),
                encoding="utf-8",
            )
            (refs_dir / "lock_rules.md").write_text("Avoid ALTER TABLE DROP COLUMN on hot tables.", encoding="utf-8")
            (scripts_dir / "check.py").write_text("print('check')\n", encoding="utf-8")
            outside = root / "secret.txt"
            outside.write_text("TOP_SECRET", encoding="utf-8")
            (refs_dir / "escape.md").symlink_to(outside)

            registry = AgentSkillRegistry.from_workspace(root, include_user_home=False)
            tools = {t.name: t for t in build_skill_tools(registry)}

            search_out = tools["skill_search"].invoke({"query": "SQL"})
            self.assertIn("sql_auditor", search_out)

            load_out = tools["skill_load"].invoke({"skill_id": "sql_auditor"})
            self.assertIn("Always inspect migration DDL", load_out)
            self.assertIn("references/lock_rules.md", load_out)

            ref_out = tools["skill_read_reference"].invoke({
                "skill_id": "sql_auditor", "rel_path": "references/lock_rules.md",
            })
            self.assertIn("Avoid ALTER TABLE", ref_out)

            with self.assertRaises(Exception):
                registry.read_reference("sql_auditor", "../secret.txt")
            with self.assertRaises(Exception):
                registry.read_reference("sql_auditor", "scripts/check.py")
            with self.assertRaises(Exception):
                registry.read_reference("sql_auditor", "references/escape.md")

            db = SQLiteGraphStore(root / "brain.db")
            try:
                organ_store = db.open_dynamic_organs(root)
                manager = DynamicOrganManager(organ_store)
                proposal = registry.import_to_organ_proposal("sql_auditor")
                spec = manager.create_manual(proposal)
                self.assertEqual(spec.display_name, "SQL Auditor")
                self.assertIn("Always inspect migration DDL", manager.read_skill(spec.organ_id))
            finally:
                db.close()

    async def test_langgraph_runner_injects_skill_tools_except_in_peer_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill_dir = root / ".agents" / "skills" / "api_checker"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                render_skill_markdown("API Checker", "Check REST API contract schemas.", "# Guide\nCheck OpenAPI."),
                encoding="utf-8",
            )
            registry = AgentSkillRegistry.from_workspace(root, include_user_home=False)
            runtime = LangGraphSubAgentRuntime(root, api_key="test", skill_registry=registry)

            model = _FakeSkillChat(responses=[
                AIMessage("", tool_calls=[{"id": "s1", "name": "skill_load", "args": {"skill_id": "api_checker"}}]),
                AIMessage("已按 API Checker 技能完成核对。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                res = await runtime.run_task(
                    task_id="sk_run", organ_id="organ_search_eyes", system_skill_md="", instruction="检查 API",
                )
            self.assertTrue(res.success)
            self.assertIn("skill_load", model.bound_tool_names)

            peer_model = _FakeSkillChat(responses=[AIMessage("同伴回复。")])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=peer_model):
                await runtime.run_task(
                    task_id="sk_peer", organ_id="peer_a", system_skill_md="", instruction="咨询", toolset_kind="peer",
                )
            self.assertNotIn("skill_load", peer_model.bound_tool_names)


if __name__ == "__main__":
    unittest.main()
