"""Tests for Stage 2 SleepContextPrecompiler and HCME v2 bi-temporal workspace briefs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.sleep import SleepContextPrecompiler
from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
from human_agent.core.memory import HippocampalMemoryEngine


class SleepPrecompilerTests(unittest.TestCase):
    def test_precompiler_indexes_workspace_and_supersedes_changes_bitemporally(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "human_agent").mkdir()
            (root / "tests").mkdir()
            (root / "web").mkdir()
            (root / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            (root / "web" / "package.json").write_text('{"name":"demo-web"}\n', encoding="utf-8")

            logs = root / "logs"
            logs.mkdir()
            for idx in (1, 2):
                (logs / f"task_err_{idx}_react_trace.json").write_text(
                    json.dumps({
                        "task_id": f"t_{idx}",
                        "organ_id": "organ_code_hands",
                        "instruction": "Run test suite",
                        "step_count": 2,
                        "messages": [
                            {"type": "ai", "content": "", "tool_calls": [{"name": "run_shell_command", "args": {"command": "pytest"}}]},
                            {
                                "type": "tool",
                                "name": "run_shell_command",
                                "content": "ImportError: cannot import name 'missing_symbol'",
                                "command_result": {"executed": True, "exit_code": 1, "command": "pytest"},
                            },
                            {"type": "ai", "content": "执行失败：导入报错。"},
                        ],
                    }, ensure_ascii=False),
                    encoding="utf-8",
                )

            mem_store = SQLiteMemoryStore(root / "memory.db")
            self.addCleanup(mem_store.close)
            engine = HippocampalMemoryEngine(mem_store, project_key="demo_ws")
            engine.ingest_episode(
                session_id="s1",
                topic_id="t1",
                project_key="demo_ws",
                sequence=1,
                user_text="记住：必须保持 Ports & Adapters 边界，不要在 core 引入 sqlite3。",
                assistant_text="收到，已确认。",
            )

            precompiler = SleepContextPrecompiler(
                workspace_dir=root, memory_engine=engine, logs_dir=logs, project_key="demo_ws",
            )
            brief1, count1 = precompiler.run()
            self.assertEqual(count1, 3)
            self.assertIn("human_agent", brief1.top_modules)
            self.assertIn("pyproject.toml", brief1.entrypoints)
            self.assertTrue(any("unittest" in cmd for cmd in brief1.test_commands))
            self.assertTrue(any("ImportError" in err for err in brief1.recurring_errors))

            # Re-running without changes must remain idempotent
            brief2, count2 = precompiler.run()
            self.assertEqual(brief2.fingerprint, brief1.fingerprint)
            self.assertEqual(count2, 3)
            hist_before = [e for e in engine.query_facts(include_historical=True) if e.valid_until is not None]
            self.assertEqual(len(hist_before), 0)

            # Mutate workspace -> old workspace_map edge is invalidated rather than deleted
            (root / "scripts").mkdir()
            brief3, _ = precompiler.run()
            self.assertNotEqual(brief3.fingerprint, brief1.fingerprint)
            all_edges = engine.query_facts(include_historical=True)
            map_edges = [e for e in all_edges if e.relation == "workspace_map"]
            self.assertEqual(len(map_edges), 2)
            active_maps = [e for e in map_edges if e.valid_until is None]
            superseded_maps = [e for e in map_edges if e.valid_until is not None]
            self.assertEqual(len(active_maps), 1)
            self.assertEqual(len(superseded_maps), 1)
            self.assertEqual(superseded_maps[0].superseded_by, active_maps[0].edge_id)

            # Fast-path wake context surfaces pre-compiled workspace facts under 80ms
            bundle = engine.assemble_context(
                session_id="s2",
                topic_id="t2",
                project_key="demo_ws",
                query="看下项目结构和测试命令",
            )
            self.assertLess(bundle.assembly_ms, 80.0)
            self.assertTrue(any("工作区预编译结构" in f.fact_text for f in bundle.active_facts))


if __name__ == "__main__":
    unittest.main()
