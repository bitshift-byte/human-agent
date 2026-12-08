"""Dynamic specialist registry, isolation, and graph compatibility."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import tempfile
from contextlib import closing
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.bootstrap import assemble_system
from human_agent.contracts import OrganTicket, SubAgentRunOutput
from human_agent.organs.dynamic import DynamicOrganAdapter
from human_agent.ports import WorktreeError


def proposal(**extra):
    return {
        "topic_key": "schema_review",
        "display_name": "Schema specialist",
        "core_summary": "Review schema migration plans.",
        "trigger_cues": ["schema review", "migration", "DDL", "schema history", "schema constraints"],
        "capability_profile": "workspace_inspect",
        "skill_markdown": "# Review\nRead the schema and report risks.",
        **extra,
    }


class RegistryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        db = self.workspace / "old.db"
        legacy = sqlite3.connect(db)
        legacy.executescript("""
            CREATE TABLE previous_data (content TEXT);
            INSERT INTO previous_data VALUES ('keep me');
        """)
        legacy.close()
        self.app = assemble_system(self.workspace, db_path=db, port=0)
        self.addCleanup(self.app.store.close)
        self.registry = self.app.brain.dynamic_organs

    async def test_manual_create_edit_archive_and_revive_survive_reopen(self):
        spec = self.registry.create_manual(proposal(pinned=False))
        self.assertEqual((spec.status.value, spec.origin.value, spec.weight), ("active", "manual", 0.78))
        self.assertIn(spec.organ_id, self.app.brain.get_status_snapshot()["available_plan_organs"])
        changes = self.registry.edit(spec.organ_id, {"skill_markdown": "# New", "display_name": "New name"})
        self.assertEqual(changes.display_name, "New name")
        archived = self.registry.lifecycle(spec.organ_id, "retire")
        self.assertEqual(archived.status.value, "retired")
        self.assertNotIn(spec.organ_id, self.app.brain.get_status_snapshot()["available_plan_organs"])
        self.assertIsNotNone(self.app.store.get_neuron(spec.organ_id).retired_at)
        with closing(sqlite3.connect(self.workspace / "old.db")) as db:
            self.assertEqual(db.execute("SELECT content FROM previous_data").fetchone()[0], "keep me")
        reopened = SQLiteGraphStore(self.workspace / "old.db")
        self.addCleanup(reopened.close)
        store = reopened.open_dynamic_organs(self.workspace)
        self.assertEqual(store.read_skill_md(store.get_spec(spec.organ_id)), "# New")
        revived = self.registry.lifecycle(spec.organ_id, "revive")
        self.assertEqual(revived.weight, 0.65)
        self.assertIsNone(self.app.store.get_neuron(spec.organ_id).retired_at)
        self.assertTrue(any(edge.to_id == spec.organ_id for edge in self.app.store.list_synapses()))

    async def test_tool_profile_filters_and_skill_is_read_each_time(self):
        spec = self.registry.create_manual(proposal(allowed_tools=["read_file_slice"]))
        read = AsyncMock(return_value=SubAgentRunOutput(True, "result"))
        code = AsyncMock()
        adapter = DynamicOrganAdapter(spec, self.app.store.open_dynamic_organs(self.workspace), read, code)
        ticket = OrganTicket("work", spec.organ_id, "Write to the main checkout", expected_result="code_change")
        out = await adapter.execute(ticket)
        self.assertFalse(out.success)
        read.run_task.assert_not_called()
        code.run_ticket.assert_not_called()
        ticket.expected_result = "inspect"
        await adapter.execute(ticket)
        self.assertEqual(read.run_task.call_args.kwargs["allowed_tools"], frozenset({"read_file_slice", "request_missing_input"}))
        self.assertTrue(read.run_task.call_args.kwargs["force_read_only"])
        self.registry.edit(spec.organ_id, {"skill_markdown": "new instructions"})
        await adapter.execute(ticket)
        self.assertIn("new instructions", read.run_task.call_args.kwargs["system_skill_md"])
        Path(spec.skill_doc_path).unlink()
        await adapter.execute(ticket)
        self.assertIn(spec.core_summary, read.run_task.call_args.kwargs["system_skill_md"])

    async def test_rejects_permission_escalation_and_symlink_skill(self):
        with self.assertRaises(ValueError):
            self.registry.create_manual(proposal(allowed_tools=["run_workspace_command"]))
        spec = self.registry.create_manual(proposal())
        target = self.workspace / "safe.txt"
        target.write_text("untouched", encoding="utf-8")
        path = Path(spec.skill_doc_path)
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises((ValueError, OSError)):
            self.registry.edit(spec.organ_id, {"display_name": "Broken", "skill_markdown": "malicious"})
        self.assertEqual(target.read_text(encoding="utf-8"), "untouched")
        self.assertEqual(self.registry.get_spec(spec.organ_id).display_name, spec.display_name)

    async def test_engineering_profile_rejects_unavailable_tools(self):
        for tool in ("read_collab_board", "post_collab_note"):
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, "白名单"):
                self.registry.create_manual(proposal(
                    capability_profile="engineering_sandbox", allowed_tools=[tool],
                ))

    async def test_git_managed_skill_cannot_be_merged_even_if_tracked(self):
        spec = self.registry.create_manual(proposal())
        managed = self.workspace / ".human-agent"
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        managers = WorktreeManager(self.workspace, managed_paths=[managed])
        managers._git(self.workspace, "add", "-f", spec.skill_doc_path)
        managers._git(self.workspace, "commit", "-qm", "existing tracked skill")
        wt = managers.create_worktree("test", "ha/test/skill")
        file = Path(wt.worktree_path) / Path(spec.skill_doc_path).relative_to(self.workspace.resolve())
        file.write_text("changed in sandbox", encoding="utf-8")
        with self.assertRaises(WorktreeError):
            managers.inspect_changes(wt)
        managers._git(Path(wt.worktree_path), "commit", "-qm", "direct commit")
        self.assertFalse(managers.merge_to_main(wt.branch_name, "must not merge"))
        self.assertEqual(self.registry.read_skill(spec.organ_id), proposal()["skill_markdown"])

    async def test_http_crud(self):
        assert self.app.dashboard
        await self.app.dashboard.start()
        self.addAsyncCleanup(self.app.dashboard.stop)

        async def request(method, path, data=None):
            reader, writer = await asyncio.open_connection("127.0.0.1", self.app.dashboard.bound_port)
            body = json.dumps(data).encode() if data is not None else b""
            writer.write(f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            await writer.drain()
            raw = await reader.read()
            writer.close()
            await writer.wait_closed()
            head, payload = raw.split(b"\r\n\r\n", 1)
            return int(head.split()[1]), json.loads(payload)

        status, spec = await request("POST", "/api/organs", proposal())
        self.assertEqual(status, 201)
        url = f"/api/organs/{spec['organ_id']}"
        self.assertEqual((await request("GET", url + "/skill"))[1]["skill_markdown"], proposal()["skill_markdown"])
        self.assertEqual((await request("PATCH", url, {"skill_markdown": "# Updated", "pinned": False}))[0], 200)
        self.assertEqual((await request("POST", url + "/lifecycle", {"action": "retire"}))[1]["status"], "retired")
        self.assertEqual((await request("POST", url + "/lifecycle", {"action": "revive"}))[1]["status"], "active")
        self.assertEqual((await request("GET", url + "/skill"))[1]["skill_markdown"], "# Updated")
        self.assertEqual((await request("GET", "/api/organs/missing/skill"))[0], 404)
        self.assertIn("builtin", {organ["origin"] for organ in (await request("GET", "/api/organs"))[1]["organs"]})
