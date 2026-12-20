"""Tests for Codex-style 4-tier approval modes (untrusted / on-request / workspace-auto / never)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import httpx

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.bootstrap import assemble_system
from human_agent.contracts import ActiveTaskItem, ApprovalMode, EventKind, NeuralEvent, OrganTicket
from human_agent.core.bus import NerveBus
from human_agent.core.spinal_guard import SpinalGuard
from human_agent.core.supervisor import SupervisorBrain


class _StubLLM:
    provider_name = "stub"
    review_enabled = False

    async def decide(self, *args, **kwargs):
        raise RuntimeError("unused")


class TestApprovalModes(unittest.IsolatedAsyncioTestCase):
    def test_spinal_guard_matrix(self) -> None:
        guard = SpinalGuard()
        t_write = OrganTicket("t1", "organ_code_hands", "写入文件 app.py")
        t_cmd = OrganTicket("t2", "organ_code_hands", "pytest -q")
        t_merge = OrganTicket("t3", "organ_cerebellum", "合并到 main")
        t_delete = OrganTicket("t4", "organ_code_hands", "rm -rf /tmp/data")
        t_mcp = OrganTicket("t5", "organ_search_eyes", "调用外部 MCP")
        t_peer = OrganTicket("t6", "organ_search_eyes", "询问同伴", peer_capability="research")
        t_proactive = OrganTicket("t7", "organ_search_eyes", "主动修复", proactive=True, read_only=False)

        # UNTRUSTED holds even regular workspace_write & shell_command.
        guard.approval_mode = ApprovalMode.UNTRUSTED
        self.assertFalse(guard.check_or_hold(t_write, rule="workspace_write").allowed)
        self.assertFalse(guard.check_or_hold(t_cmd, rule="shell_command").allowed)
        self.assertFalse(guard.should_auto_approve("workspace_write", ApprovalMode.UNTRUSTED))

        # ON_REQUEST (default) allows safe workspace_write / shell_command, holds risky ones.
        guard.approval_mode = ApprovalMode.ON_REQUEST
        self.assertTrue(guard.check_or_hold(t_write, rule="workspace_write").allowed)
        self.assertTrue(guard.check_or_hold(t_cmd, rule="shell_command").allowed)
        self.assertFalse(guard.check_or_hold(t_merge, rule="merge_worktree_changes").allowed)
        self.assertFalse(guard.should_auto_approve("merge_worktree_changes", ApprovalMode.ON_REQUEST))

        # WORKSPACE_AUTO skips dev rules, keeps red-lines, MCP, peer, and proactive held.
        for dev_rule in ("workspace_write", "shell_command", "init_git_baseline", "merge_worktree_changes", "spawn_dynamic_organ", "organ_extra_tool_approval"):
            self.assertTrue(guard.should_auto_approve(dev_rule, ApprovalMode.WORKSPACE_AUTO))
        for external_or_red in ("destructive_delete", "financial_transfer", "external_broadcast", "mcp_external_action", "peer_consultation", "proactive_action"):
            self.assertFalse(guard.should_auto_approve(external_or_red, ApprovalMode.WORKSPACE_AUTO))
        self.assertFalse(guard.check_or_hold(t_delete).allowed)
        self.assertFalse(guard.check_or_hold(t_mcp, rule="mcp_external_action").allowed)
        self.assertFalse(guard.check_or_hold(t_peer).allowed)
        self.assertFalse(guard.check_or_hold(t_proactive, rule="proactive_action").allowed)

        # NEVER skips everything at the approval gate.
        for any_rule in ("destructive_delete", "financial_transfer", "mcp_external_action", "peer_consultation", "proactive_action"):
            self.assertTrue(guard.should_auto_approve(any_rule, ApprovalMode.NEVER))

    async def test_supervisor_auto_approve_emits_audit_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteGraphStore(Path(tmp) / "brain.db")
            proactive = store.open_proactive(project_key="proj_m")
            bus = NerveBus()
            events: list[NeuralEvent] = []

            async def _collect(ev: NeuralEvent) -> None:
                events.append(ev)

            bus.subscribe(EventKind.SYNAPSE_UPDATED, _collect)
            brain = SupervisorBrain(bus, store, _StubLLM(), proactive_store=proactive)
            self.assertEqual(brain.approval_mode, ApprovalMode.ON_REQUEST)

            brain.set_approval_mode(ApprovalMode.WORKSPACE_AUTO)
            self.assertEqual(proactive.approval_mode(), ApprovalMode.WORKSPACE_AUTO)
            self.assertFalse(any(r["source_kind"] == "settings" for r in proactive.attention_overrides()))

            brain._active_tasks["p1"] = ActiveTaskItem("p1", "organ_code_hands", "代码", "run")
            # merge_worktree_changes is auto-approved in workspace-auto mode.
            allowed_merge = await brain.authorize_tool_action("p1", "organ_code_hands", "合并分支", rule="merge_worktree_changes")
            self.assertTrue(allowed_merge)

            # Drain bus synchronously.
            bus.start()
            import asyncio
            await asyncio.sleep(0.05)
            await bus.stop()
            self.assertTrue(
                any(ev.payload.get("reason") == "approval_auto_skipped" and ev.payload.get("matched_rule") == "merge_worktree_changes" for ev in events),
                [ev.payload for ev in events],
            )
            store.close()

    async def test_persistence_and_http_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            db_path = ws / "data" / "brain.db"
            bundle = assemble_system(ws, db_path=db_path, port=0, enable_dashboard=True)
            assert bundle.dashboard is not None
            url = await bundle.dashboard.start()
            try:
                async with httpx.AsyncClient(base_url=url, timeout=10.0, trust_env=False) as client:
                    r_get = await client.get("/api/approval-mode")
                    self.assertEqual(r_get.status_code, 200)
                    self.assertEqual(r_get.json()["mode"], "on-request")

                    r_bad = await client.post("/api/approval-mode", json={"mode": "yolo"})
                    self.assertEqual(r_bad.status_code, 400)

                    r_set = await client.post("/api/approval-mode", json={"mode": "workspace-auto"})
                    self.assertEqual(r_set.status_code, 200)
                    self.assertEqual(r_set.json()["mode"], "workspace-auto")

                    r_state = await client.get("/api/state")
                    self.assertEqual(r_state.json()["status"]["approval_mode"], "workspace-auto")
            finally:
                await bundle.dashboard.stop()
                bundle.telemetry.close()
                if bundle.shadow_store is not None:
                    bundle.shadow_store.close()
                bundle.store.close()

            # Restart and confirm mode persisted in SQLite.
            bundle2 = assemble_system(ws, db_path=db_path, port=0, enable_dashboard=False)
            try:
                self.assertEqual(bundle2.brain.approval_mode, ApprovalMode.WORKSPACE_AUTO)
                self.assertEqual(bundle2.brain._spinal.approval_mode, ApprovalMode.WORKSPACE_AUTO)
            finally:
                bundle2.telemetry.close()
                if bundle2.shadow_store is not None:
                    bundle2.shadow_store.close()
                bundle2.store.close()


if __name__ == "__main__":
    unittest.main()
