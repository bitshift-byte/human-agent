"""Specialist model options, execution controls, and portable YAML manuals."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage

from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import OrganTicket, SubAgentRunOutput
from human_agent.organs.dynamic import DynamicOrganAdapter

from test_organ_runtime_config import _ToolModel, proposal


class OrganExecutionPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_intersection_and_verification_defaults_are_bound_to_ticket(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, db_path=":memory:", port=0)
            self.addCleanup(app.store.close)
            manager = app.brain.dynamic_organs
            spec = manager.create_manual(proposal(
                capability_profile="engineering_sandbox",
                config={"execution": {
                    "default_scope_paths": ["docs/**"], "default_verify_command": "python -m unittest",
                    "disallowed_tools": ["apply_patch", "request_missing_input"],
                }},
            ))
            read, code = AsyncMock(), AsyncMock()
            code.run_ticket.return_value = SubAgentRunOutput(True, "done")
            adapter = DynamicOrganAdapter(spec, manager.store, read, code)
            ticket = OrganTicket("review", spec.organ_id, "fix docs", expected_result="code_change", scope_paths=["."])
            self.assertTrue((await adapter.execute(ticket)).success)
            bound = code.run_ticket.await_args.args[0]
            self.assertEqual(bound.scope_paths, ["docs"])
            self.assertEqual(bound.verify_command, "python -m unittest")
            self.assertNotIn("apply_patch", bound.restricted_tools)
            self.assertIn("request_missing_input", bound.restricted_tools)
            ticket.scope_paths = ["src"]
            self.assertFalse((await adapter.execute(ticket)).success)
            self.assertEqual(code.run_ticket.await_count, 1)

    async def test_model_override_step_limit_and_additional_approval(self):
        from human_agent.contracts import ExecutionPolicyConfig, ModelOverrideConfig, ModelProfileCredentials, OrganRuntimeConfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "doc.txt").write_text("Source fixture.")
            grants = []

            async def authorize(task_id, organ_id, description, *, rule=None):
                grants.append(rule)
                return False

            bound = OrganRuntimeConfig(
                model=ModelOverrideConfig(provider_profile="test", model="selected-model", temperature=0.0, reasoning_effort="high"),
                execution=ExecutionPolicyConfig(max_steps=1, allow_web_search=False, extra_approval_tools=["read_file_slice"]),
            )
            runtime = LangGraphSubAgentRuntime(
                root, api_key="default", on_tool_action=authorize,
                resolve_model_profile=lambda profile: ModelProfileCredentials("temporary", "https://model.invalid/v1", "profile-model"),
            )
            fake = _ToolModel(responses=[
                AIMessage("", tool_calls=[{"id": "read", "name": "read_file_slice", "args": {"rel_path": "doc.txt"}}]),
                AIMessage("Extra step must not run."),
            ])
            target = "human_agent.adapters.subagent_runtime.langgraph_runner.runner"
            with patch(f"{target}.ChatOpenAI", return_value=fake) as chat:
                result = await runtime.run_task(
                    task_id="model", organ_id="reviewer", instruction="Read the fixture", system_skill_md="Review",
                    organ_config=bound,
                )
            kwargs = chat.call_args.kwargs
            self.assertEqual((kwargs["api_key"], kwargs["base_url"]), ("temporary", "https://model.invalid/v1"))
            self.assertEqual((kwargs["model"], kwargs["temperature"], kwargs["reasoning_effort"]), ("selected-model", 0.0, "high"))
            self.assertEqual(grants, ["organ_extra_tool_approval"])
            self.assertFalse(result.success)
            self.assertIn("步数", result.one_line_summary)

    async def test_pinned_references_and_blocked_workspace_tool(self):
        from human_agent.contracts import ExecutionPolicyConfig, OrganRuntimeConfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("REFERENCE_TEXT")
            (root / ".env").write_text("PROTECTED_TEXT")
            (root / "alias.md").symlink_to(".env")
            fake = _ToolModel(responses=[
                AIMessage("", tool_calls=[{"id": "read", "name": "read_file_slice", "args": {"rel_path": "README.md"}}]),
                AIMessage("Checked."),
            ])
            import langchain.agents
            target = "human_agent.adapters.subagent_runtime.langgraph_runner.runner"
            with patch(f"{target}.ChatOpenAI", return_value=fake), patch(f"{target}.create_agent", wraps=langchain.agents.create_agent) as graph:
                await LangGraphSubAgentRuntime(root, api_key="test").run_task(
                    task_id="refs", organ_id="reviewer", instruction="Inspect", system_skill_md="Review",
                    organ_config=OrganRuntimeConfig(execution=ExecutionPolicyConfig(
                        disallowed_tools=["read_file_slice", "request_missing_input"],
                        allow_web_search=False, pinned_reference_files=["README.md", ".env", "alias.md"],
                        output_style_hint="STYLE_HINT",
                    )),
                )
            names = {tool.name for tool in graph.call_args.kwargs["tools"]}
            self.assertFalse({"read_file_slice", "web_search"} & names)
            self.assertIn("request_missing_input", names)
            prompt = graph.call_args.kwargs["system_prompt"]
            self.assertIn("REFERENCE_TEXT", prompt)
            self.assertIn("STYLE_HINT", prompt)
            self.assertNotIn("PROTECTED_TEXT", prompt)


class OrganFrontmatterTests(unittest.TestCase):
    def test_frontmatter_round_trip_and_sqlite_authority(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, db_path=root / "brain.db", port=0)
            self.addCleanup(app.store.close)
            manager = app.brain.dynamic_organs
            spec = manager.create_manual(proposal(
                config={"skills": {"mode": "scoped", "allowed_skills": ["docs"]},
                        "execution": {"max_steps": 12}, "extra": {"routes": ["desk"]}},
            ))
            exported = manager.export_skill(spec.organ_id)
            self.assertTrue(exported.startswith("---\n"))
            path = Path(spec.skill_doc_path)
            self.assertEqual(path.read_text(), exported)
            path.write_text(exported.replace("max_steps: 12", "max_steps: 60"))
            self.assertEqual(manager.get_spec(spec.organ_id).config.execution.max_steps, 12)
            imported = manager.edit(spec.organ_id, {"skill_markdown": path.read_text()})
            self.assertEqual(imported.config.execution.max_steps, 60)
            self.assertEqual(imported.config.extra, {"routes": ["desk"]})
            self.assertEqual(manager.read_skill(spec.organ_id), proposal()["skill_markdown"])
            clone = manager.create_manual({"skill_markdown": manager.export_skill(spec.organ_id)})
            self.assertEqual(clone.config, imported.config)
            self.assertEqual(manager.read_skill(clone.organ_id), manager.read_skill(spec.organ_id))
            for header in (
                "api_key: credential",
                "capability_profile: engineering_sandbox",
                "model: {temperature: 3}",
                "skills: {mode: none, mode: scoped}",
            ):
                with self.subTest(header=header), self.assertRaises(ValueError):
                    manager.edit(spec.organ_id, {"skill_markdown": f"---\n{header}\n---\n# Attempt"})
            self.assertEqual(manager.get_spec(spec.organ_id).config, imported.config)
