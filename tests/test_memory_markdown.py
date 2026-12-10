"""Tests for bidirectional USER.md / MEMORY.md <-> HCME v2 sync and HTTP endpoints."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import httpx

from human_agent.adapters.memory_markdown import WorkspaceMemoryMarkdownBridge
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.bootstrap import assemble_system
from human_agent.contracts import LearnedHabitSpec
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.plasticity import SynapticPlasticity


class MemoryMarkdownTests(unittest.IsolatedAsyncioTestCase):
    def test_bidirectional_sync_preserves_user_edits_and_supersedes_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = SQLiteGraphStore(root / "brain.db")
            self.addCleanup(graph.close)
            mem_store = SQLiteMemoryStore(root / "memory.db")
            self.addCleanup(mem_store.close)

            plasticity = SynapticPlasticity()
            plasticity.encode_new_habit(
                graph,
                LearnedHabitSpec("report_tone", "报告风格", ["周报"], "结论先行，保留真实路径"),
            )
            engine = HippocampalMemoryEngine(mem_store, project_key="md_proj")
            bridge = WorkspaceMemoryMarkdownBridge(
                base_dir=root / ".human-agent",
                graph_store=graph,
                memory_engine=engine,
                project_key="md_proj",
            )

            # Initial read exports existing habits into USER.md
            user_doc = bridge.read_document("user")
            self.assertIn("报告风格", user_doc.content)

            # Human adds custom explicit rule outside synced block
            edited_user = (
                "# USER.md\n\n## 我的显式偏好\n- database_engine: PostgreSQL\n\n"
                "<!-- human-agent:synced:start -->\n- placeholder\n<!-- human-agent:synced:end -->\n"
            )
            sync1 = bridge.write_and_sync("user", edited_user)
            self.assertEqual(sync1.imported_count, 1)

            # Exporting from memory must preserve human-edited content verbatim
            bridge.export_from_memory("user")
            after_export = bridge.read_document("user").content
            self.assertIn("- database_engine: PostgreSQL", after_export)
            self.assertIn("报告风格", after_export)
            self.assertNotIn("- placeholder", after_export)

            # Updating the same slot in USER.md supersedes the old bi-temporal fact
            updated_user = edited_user.replace("PostgreSQL", "SQLite")
            bridge.write_and_sync("user", updated_user)
            all_edges = engine.query_facts(include_historical=True, limit=40)
            active_pref = [e for e in all_edges if e.relation == "user_preference" and e.valid_until is None]
            superseded_pref = [e for e in all_edges if e.relation == "user_preference" and e.valid_until is not None]
            self.assertTrue(any("SQLite" in e.fact_text for e in active_pref))
            self.assertTrue(any("PostgreSQL" in e.fact_text for e in superseded_pref))

            # Memory.md categorizes headings cleanly
            mem_sync = bridge.write_and_sync(
                "memory",
                "# MEMORY.md\n\n## 核心约束\n- 严禁在 core/ 中直接引入 sqlite3\n\n## 关键决策\n- 选用 APScheduler 驱动定时任务\n",
            )
            self.assertEqual(mem_sync.imported_count, 2)
            active_mem = engine.query_facts(include_historical=False, limit=40)
            self.assertTrue(any(e.relation == "memory_constraint" for e in active_mem))
            self.assertTrue(any(e.relation == "memory_decision" for e in active_mem))

    def test_symlink_target_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md_dir = root / ".human-agent"
            md_dir.mkdir()
            outside = root / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            try:
                os.symlink(outside, md_dir / "USER.md")
            except (OSError, NotImplementedError):
                self.skipTest("Platform does not support symlink creation")

            graph = SQLiteGraphStore(":memory:")
            self.addCleanup(graph.close)
            mem_store = SQLiteMemoryStore(":memory:")
            self.addCleanup(mem_store.close)
            bridge = WorkspaceMemoryMarkdownBridge(
                base_dir=md_dir,
                graph_store=graph,
                memory_engine=HippocampalMemoryEngine(mem_store),
            )
            with self.assertRaises(ValueError):
                bridge.read_document("user")

    async def test_dashboard_http_memory_markdown_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, db_path=root / "brain.db", port=0, include_user_skills=False)
            assert app.dashboard is not None
            app.bus.start()
            await app.dashboard.start()
            base_url = f"http://127.0.0.1:{app.dashboard.bound_port}"
            try:
                async with httpx.AsyncClient(trust_env=False, base_url=base_url) as client:
                    get_resp = await client.get("/api/memory/markdown?kind=user")
                    self.assertEqual(get_resp.status_code, 200)
                    self.assertIn("USER.md", get_resp.json()["document"]["content"])

                    put_resp = await client.put("/api/memory/markdown", json={
                        "kind": "memory",
                        "content": "# MEMORY.md\n\n## 核心约束\n- 保持严格 Ports & Adapters 分层\n",
                    })
                    self.assertEqual(put_resp.status_code, 200)
                    self.assertEqual(put_resp.json()["result"]["imported_count"], 1)

                    exp_resp = await client.post("/api/memory/markdown/export", json={"kind": "memory"})
                    self.assertEqual(exp_resp.status_code, 200)
                    self.assertIn("保持严格 Ports & Adapters 分层", exp_resp.json()["document"]["content"])
            finally:
                await app.dashboard.stop()
                await app.bus.stop()
                app.store.close()


if __name__ == "__main__":
    unittest.main()
