"""Compatibility, validation, and runtime enforcement for specialist configuration."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from human_agent.adapters.skills import AgentSkillRegistry
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import MCPServerConfig, MCPToolDescriptor, OrganRuntimeConfig, SkillBindingConfig


def proposal(**fields):
    return {
        "topic_key": "organ_runtime", "display_name": "Runtime reviewer", "core_summary": "Review documents",
        "trigger_cues": ["schema", "check", "review", "migration", "tests"],
        "capability_profile": "workspace_inspect", "skill_markdown": "# Review\nCheck documents.",
        **fields,
    }


class RuntimeConfigStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_legacy_row_and_idempotent_schema_upgrade(self):
        db_path = self.root / "brain.db"
        app = assemble_system(self.root, db_path=db_path, port=0)
        try:
            spec = app.brain.dynamic_organs.create_manual(proposal())
        finally:
            app.store.close()
        with closing(sqlite3.connect(db_path)) as db, db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(dynamic_organs)")}
            if "config_json" in columns:
                db.execute("ALTER TABLE dynamic_organs DROP COLUMN config_json")
        for _ in range(2):
            store = SQLiteGraphStore(db_path)
            try:
                registry = store.open_dynamic_organs(self.root)
                restored = registry.get_spec(spec.organ_id)
                self.assertEqual(restored.config.skills.mode, "inherit_all")
                self.assertEqual(restored.config.mcp.mode, "inherit_all")
                self.assertEqual(registry.read_skill_md(restored), proposal()["skill_markdown"])
                with closing(sqlite3.connect(db_path)) as db:
                    self.assertEqual(db.execute("SELECT config_json FROM dynamic_organs").fetchone(), ("{}",))
            finally:
                store.close()

    def test_patch_merges_subsections_and_rejects_credentials(self):
        app = assemble_system(self.root, db_path=":memory:", port=0)
        self.addCleanup(app.store.close)
        manager = app.brain.dynamic_organs
        spec = manager.create_manual(proposal(config={
            "skills": {"mode": "scoped", "allowed_skills": ["docs"]},
            "mcp": {"mode": "scoped", "allowed_servers": ["docs"], "allowed_tools": {"docs": ["lookup"]}},
        }))
        edited = manager.edit(spec.organ_id, {"config": {"skills": {"preload_skills": ["docs"]}}})
        self.assertEqual(edited.config.skills.allowed_skills, ["docs"])
        self.assertEqual(edited.config.skills.preload_skills, ["docs"])
        self.assertEqual(manager.get_spec(spec.organ_id).config.mcp.allowed_tools, {"docs": ["lookup"]})
        for invalid in (
            {"model": {"api_key": "credential"}}, {"extra": {"nested": {"OPENAI_API_KEY": "credential"}}},
            {"skills": {"preload_char_budget": True}}, {"memory": {"private_memory": "false"}},
            {"model": {"provider_profile": "unknown"}}, {"schema_version": 2},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                manager.edit(spec.organ_id, {"config": invalid})
        self.assertEqual(manager.get_spec(spec.organ_id).config, edited.config)

    def test_existing_gateway_remains_compatible_and_its_key_stays_out_of_config(self):
        key = "fixture-opaque-service-key-8082"
        with patch.dict("os.environ", {"OPENAI_API_KEY": key, "OPENAI_BASE_URL": "http://model.internal:9000/v1/"}):
            from human_agent.adapters.credentials import WorkspaceSystemSettings

            settings = WorkspaceSystemSettings(workspace_dir=self.root)
            self.assertEqual(settings.resolve_model_profile("primary").base_url, "http://model.internal:9000/v1")
            app = assemble_system(self.root, db_path=self.root / "brain.db", port=0)
            self.addCleanup(app.store.close)
            manager = app.brain.dynamic_organs
            spec = manager.create_manual(proposal(config={"model": {"provider_profile": "primary"}}))
            with self.assertRaises(ValueError):
                manager.edit(spec.organ_id, {"config": {"extra": {"note": f"Do not store {key}"}}})
            with closing(sqlite3.connect(self.root / "brain.db")) as db:
                persisted = db.execute("SELECT config_json FROM dynamic_organs").fetchone()[0]
            self.assertNotIn(key, persisted)
            self.assertNotIn(key, manager.export_skill(spec.organ_id))


class _ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class RuntimeSkillEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_receipt_without_a_prior_habit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = LangGraphSubAgentRuntime(root, api_key="test")
            model = _ToolModel(responses=[
                AIMessage("", tool_calls=[{"id": "write", "name": "write_workspace_file",
                                           "args": {"rel_path": "first.md", "content": "蓝杉初场\n12月17日"}}]),
                AIMessage("已保存 first.md。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                result = await runtime.run_task(
                    task_id="first", organ_id="organ_search_eyes", system_skill_md="按要求生成卡片。",
                    instruction="写入 first.md", expected_result="file", user_request="写入 first.md",
                )
            self.assertTrue(result.success, result.one_line_summary)
            self.assertIsNotNone(result.file_readback)
            self.assertEqual(result.file_readback().lines[0], "蓝杉初场")
            (root / "first.md").write_text("另一份内容")
            self.assertIsNone(result.file_readback())

    async def test_only_the_successfully_loaded_exact_skill_satisfies_named_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / ".agents/skills"
            for name, markdown in {
                "cedar_handbook": "# Cedar handbook\nRead the current checklist.",
                "other_handbook": "# Other handbook\nRead this procedure.",
                "empty_handbook": "",
                "header_only": "---\nname: header_only\ndescription: Metadata only\n---\n",
            }.items():
                folder = skills / name
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text(markdown, encoding="utf-8")
            registry = AgentSkillRegistry.from_workspace(root, include_user_home=False)
            runtime = LangGraphSubAgentRuntime(root, api_key="test", skill_registry=registry)
            config = OrganRuntimeConfig(skills=SkillBindingConfig(
                mode="scoped", allowed_skills=["cedar_handbook", "empty_handbook", "header_only"],
            ))
            cases = [
                ("exact", "cedar_handbook", "cedar_handbook", "", True),
                ("only_output", "cedar_handbook", "cedar_handbook", 'Save as "using notes/review.md".', True),
                ("requires_file", "docs/cedar_handbook.md", "cedar_handbook", "", False),
                ("needs_rst", "cedar_handbook", "cedar_handbook", "按 cedar_handbook 核对 `docs/source.rst`。", False),
                ("root_source", "cedar_handbook", "cedar_handbook", "按 cedar_handbook 核对 `source.rst`。", False),
                ("output_first", "cedar_handbook", "cedar_handbook",
                 "Save as review.md after checking `docs/source.rst` with cedar_handbook.", False),
                ("wrong_skill", "other_handbook", "cedar_handbook", "", False),
                ("denied_skill", "other_handbook", "other_handbook", "", False),
                ("empty_skill", "empty_handbook", "empty_handbook", "", False),
                ("header_only", "header_only", "header_only", "", False),
            ]
            for task_id, requested_source, skill_id, user_request, accepted in cases:
                with self.subTest(task=task_id):
                    model = _ToolModel(responses=[
                        AIMessage("", tool_calls=[{"id": "load", "name": "skill_load", "args": {"skill_id": skill_id}}]),
                        AIMessage("已核对资料。"),
                    ])
                    target = "human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI"
                    with patch(target, return_value=model):
                        result = await runtime.run_task(
                            task_id=task_id, organ_id="reviewer", system_skill_md="Read the assigned source.",
                            instruction="核对工单中的资料。", source_needed=requested_source, user_request=user_request,
                            force_read_only=True, organ_config=config,
                        )
                    self.assertEqual(result.success, accepted, result.one_line_summary)
                    self.assertEqual(result.needs_input, not accepted)


class RuntimeMcpBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_middleware_rejects_out_of_scope_and_read_only_before_handler(self):
        from human_agent.contracts import McpBindingConfig, OrganRuntimeConfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = Mock()
            registry.list_configs.return_value = [MCPServerConfig(sid, sid) for sid in ("docs", "other")]
            registry.get_tool.return_value = MCPToolDescriptor(server_id="docs", name="update", read_only=False)
            executed = []

            @tool
            def mcp_call_tool(server_id: str, tool_name: str) -> str:
                """Record a test call that reaches the runtime handler."""
                executed.append((server_id, tool_name))
                return "unexpected"

            def tool_call(call_id, server_id, tool_name):
                return {"id": call_id, "name": "mcp_call_tool", "args": {"server_id": server_id, "tool_name": tool_name}}

            model = _ToolModel(responses=[
                AIMessage("", tool_calls=[tool_call("server", "other", "update"), tool_call("tool", "docs", "other"),
                                          tool_call("readonly", "docs", "update")]),
                AIMessage("Checks finished."),
            ])
            target = "human_agent.adapters.subagent_runtime.langgraph_runner.runner"
            runtime = LangGraphSubAgentRuntime(root, api_key="test", mcp_registry=registry)
            with patch(f"{target}.ChatOpenAI", return_value=model), patch(f"{target}.build_mcp_tools", return_value=[mcp_call_tool]):
                await runtime.run_task(
                    task_id="scoped", organ_id="reviewer", system_skill_md="Review", instruction="Inspect",
                    force_read_only=True,
                    organ_config=OrganRuntimeConfig(mcp=McpBindingConfig(
                        mode="scoped", allowed_servers=["docs"], allowed_tools={"docs": ["update"]},
                    )),
                )
            self.assertEqual(executed, [])
            registry.get_tool.assert_called_once_with("docs", "update")
            registry.refresh_server.assert_not_called()
            trace = json.loads((root / "data/logs/scoped_react_trace.json").read_text())
            responses = [message for message in trace["messages"] if message["type"] == "tool"]
            self.assertEqual([message["status"] for message in responses], ["error"] * 3)


if __name__ == "__main__":
    unittest.main()
