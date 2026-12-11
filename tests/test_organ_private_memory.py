"""Specialist memory transactions and program-mediated runtime writes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from langchain_core.messages import AIMessage

from human_agent.adapters.memory_markdown import SpecialistMemory
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import HabitContextItem, OrganOutcome, OrganResult, OrganTicket, TaskContextPack, estimate_text_tokens
from human_agent.core.dynamic_organs import objective_memory_lesson

from test_organ_runtime_config import _ToolModel, proposal


class SpecialistMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = assemble_system(self.root, db_path=self.root / "brain.db", port=0)
        self.addCleanup(self.app.store.close)
        self.manager = self.app.brain.dynamic_organs
        self.spec = self.manager.create_manual(proposal())

    def test_atomic_memory_rollback_and_symlink_checks(self):
        store = self.manager.store
        path = Path(self.spec.skill_doc_path).with_name("MEMORY.md")
        self.assertEqual(store.read_memory_md(self.spec.organ_id), "")
        with self.assertRaises(RuntimeError), store.transaction():
            store.write_memory_md(self.spec.organ_id, "first write")
            raise RuntimeError("rollback")
        self.assertFalse(path.exists())
        store.write_memory_md(self.spec.organ_id, "verified note")
        with self.assertRaises(RuntimeError), store.transaction():
            store.write_memory_md(self.spec.organ_id, "replace")
            raise RuntimeError("rollback")
        self.assertEqual(path.read_text(), "verified note")
        global_path = self.root / ".human-agent" / "USER.md"
        global_path.write_text("global note")
        path.unlink()
        path.symlink_to(global_path)
        with self.assertRaises((ValueError, OSError)):
            store.write_memory_md(self.spec.organ_id, "denied")
        self.assertEqual(global_path.read_text(), "global note")

    def test_global_memory_and_other_specialists_are_hidden_from_workspace_tools(self):
        user = self.root / ".human-agent" / "USER.md"
        user.write_text("original user preference")
        other = self.manager.create_manual(proposal(topic_key="other"))
        self.manager.store.write_memory_md(other.organ_id, "foreign private memory")
        tools = {t.name: t for t in build_workspace_tools(self.root, "engineering")}
        denied_write = tools["write_workspace_file"].invoke({
            "type": "tool_call", "id": "user", "name": "write_workspace_file",
            "args": {"rel_path": ".human-agent/USER.md", "content": "should not write"},
        })
        denied_read = tools["read_file_slice"].invoke({
            "type": "tool_call", "id": "foreign", "name": "read_file_slice",
            "args": {"rel_path": f".human-agent/organs/{other.organ_id}/MEMORY.md"},
        })
        self.assertEqual((denied_write.status, denied_read.status), ("error", "error"))
        self.assertEqual(user.read_text(), "original user preference")

    def test_nightly_distills_only_objectively_accepted_receipts_and_replays_once(self):
        ticket = OrganTicket("verified", self.spec.organ_id, "check the schema", expected_result="tests")
        failed = OrganResult("failed", self.spec.organ_id, True, "claimed success", verification_passed=False)
        prose_only = OrganResult("claimed", self.spec.organ_id, True, "claimed success")
        passed = OrganResult("verified", self.spec.organ_id, True, "checked", verification_passed=True)
        self.assertIsNone(objective_memory_lesson(ticket, failed))
        self.assertIsNone(objective_memory_lesson(ticket, prose_only))
        lesson = objective_memory_lesson(ticket, passed)
        self.assertTrue(lesson)
        self.manager.record_outcome(OrganOutcome("failed", self.spec.organ_id, False), memory_lesson="failed output")
        self.manager.record_outcome(OrganOutcome("verified", self.spec.organ_id, True), memory_lesson=lesson)
        self.assertEqual(self.manager.store.read_memory_md(self.spec.organ_id), "")
        self.app.consolidator.run_sleep_cycle()
        content = self.manager.store.read_memory_md(self.spec.organ_id)
        self.assertIn("check the schema", content)
        self.assertNotIn("failed output", content)
        engine = self.app.brain.memory_engine
        self.assertTrue(engine.recall_namespaces("schema", [f"organ:{self.spec.organ_id}"]))
        self.assertFalse(engine.recall_namespaces("schema", ["shared:other"]))
        self.app.consolidator.run_sleep_cycle()
        self.assertEqual(self.manager.store.read_memory_md(self.spec.organ_id), content)

    def test_human_erasing_a_private_note_retracts_its_recall(self):
        spec = self.manager.create_manual(proposal(
            capability_profile="engineering_sandbox", config={"memory": {"write_policy": "private_direct"}},
        ))
        memory = SpecialistMemory(self.manager.store, self.app.brain.memory_engine, self.root / ".human-agent")
        memory.write_direct(spec.organ_id, "unique schema receipt")
        self.assertIn("unique schema receipt", memory.recall(spec.organ_id, spec.config.memory, "schema"))
        self.manager.write_memory(spec.organ_id, "Reviewed manually.")
        self.assertNotIn("unique schema receipt", memory.recall(spec.organ_id, spec.config.memory, "schema"))
        with self.assertRaises(ValueError):
            memory.write_direct(self.spec.organ_id, "forbidden")
        with self.assertRaises(ValueError):
            memory.write_direct(spec.organ_id, "n" * 501)
        for index in range(32):
            memory.write_direct(spec.organ_id, f"note {index}")
        with self.assertRaises(ValueError):
            memory.write_direct(spec.organ_id, "another note")


class SpecialistMemoryRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_memory_http_revision_prevents_a_stale_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = assemble_system(Path(tmp), db_path=":memory:", port=0)
            self.addCleanup(app.store.close)
            app.bus.start()
            self.addAsyncCleanup(app.bus.stop)
            url = await app.dashboard.start()
            self.addAsyncCleanup(app.dashboard.stop)
            spec = app.brain.dynamic_organs.create_manual(proposal())
            path = f"/api/organs/{spec.organ_id}/memory"
            async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
                before = (await client.get(path)).json()
                saved = await client.put(path, json={"memory_markdown": "source checked", "expected_revision": before["revision"]})
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertNotEqual(saved.json()["revision"], before["revision"])
                stale = await client.put(path, json={"memory_markdown": "old draft", "expected_revision": before["revision"]})
                self.assertEqual(stale.status_code, 409, stale.text)
                current = (await client.get(path)).json()
                self.assertEqual(current, saved.json())
                second = await client.put(path, json={"memory_markdown": "", "expected_revision": current["revision"]})
                self.assertEqual(second.status_code, 200, second.text)
                self.assertEqual(second.json()["memory_markdown"], "")

    async def test_runtime_restricts_injection_recall_and_direct_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, db_path=root / "brain.db", port=0)
            self.addCleanup(app.store.close)
            manager = app.brain.dynamic_organs
            spec = manager.create_manual(proposal(
                capability_profile="engineering_sandbox",
                config={"memory": {
                    "inherit_user_profile": False, "inherit_project_context": False,
                    "shared_namespaces": ["ops"], "recall_mode": "on_demand_tool",
                    "write_policy": "private_direct", "context_token_budget": 36,
                }},
            ))
            manager.store.write_memory_md(spec.organ_id, "PRIVATE_RITUAL " + "x" * 500)
            (root / ".human-agent/USER.md").write_text("GLOBAL_PROFILE")
            (root / ".human-agent/MEMORY.md").write_text("GLOBAL_PROJECT")
            engine = app.brain.memory_engine
            shared = "shared operations schema"
            for namespace, text in (("shared:ops", shared), ("shared:foreign", "foreign operations schema")):
                engine.record_fact(src_id="src", dst_id="dest", relation="learned", fact_text=text, namespace=namespace)
            memory = SpecialistMemory(manager.store, engine, root / ".human-agent")
            runtime = LangGraphSubAgentRuntime(root, api_key="test", specialist_memory=memory)
            fake = _ToolModel(responses=[
                AIMessage("", tool_calls=[
                    {"id": "recall", "name": "organ_memory_recall", "args": {"query": "operations"}},
                    {"id": "denied", "name": "save_organ_memory", "args": {"note": "wrong namespace", "namespace": "global"}},
                    {"id": "allowed", "name": "save_organ_memory", "args": {"note": "use project checks before review"}},
                ]),
                AIMessage("Checked."),
            ])
            pack = TaskContextPack(topic_goal="GLOBAL_GOAL", applied_habits=[HabitContextItem("h", "GLOBAL_HABIT")])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=fake):
                result = await runtime.run_task(
                    task_id="isolated", organ_id=spec.organ_id, instruction="check", system_skill_md="Review",
                    organ_config=spec.config, context_pack=pack, toolset_kind="engineering",
                )
            self.assertTrue(result.success)
            trace = json.loads((root / "data/logs/isolated_react_trace.json").read_text())
            self.assertIn("PRIVATE_RITUAL", trace["context_pack"])
            self.assertNotIn("GLOBAL_", trace["context_pack"])
            self.assertLessEqual(estimate_text_tokens(trace["context_pack"]), 36)
            responses = [message for message in trace["messages"] if message["type"] == "tool"]
            self.assertIn(shared, responses[0]["content"])
            self.assertNotIn("foreign", responses[0]["content"])
            self.assertEqual([message["status"] for message in responses], ["success", "error", "success"])
            self.assertIn("use project checks", manager.read_memory(spec.organ_id))
            self.assertNotIn("wrong namespace", manager.read_memory(spec.organ_id))
