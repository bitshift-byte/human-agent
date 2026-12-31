"""Regression tests for bugs surfaced by open-source agent benchmarks (BFCL v4 Memory, TB2, SWE-bench)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from langchain_core.messages import ToolMessage

from human_agent.adapters.storage.sqlite.memory_store import SQLiteMemoryStore
from human_agent.adapters.subagent_runtime.builtin_tools import bind_file_readback, build_workspace_tools
from human_agent.adapters.subagent_runtime.command_sandbox import (
    WorkspaceBoundaryError,
    WorkspaceFiles,
    build_command_sandbox,
)
from human_agent.adapters.subagent_runtime.langgraph_runner.code_runtime import (
    BuiltinCodeRuntime,
    _discover_test_command,
)
from human_agent.adapters.subagent_runtime.langgraph_runner.runner import _TaskProgress
from human_agent.adapters.subagent_runtime.langgraph_runner.targets import output_paths, required_sources
from human_agent.contracts import DesktopSnapshot, OrganTicket, RecallRequest, SubAgentRunOutput, WorktreeSpec, is_test_command
from human_agent.core.acceptance import test_evidence
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.supervisor.desktop_builder import DesktopBuilder
from human_agent.core.supervisor.recall_helpers import recall_workspace


class TestAgentBenchmarkFixes(unittest.TestCase):
    def test_workspace_files_normalizes_internal_abs_path_and_rejects_external(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "notes.txt").write_text("hello\n", encoding="utf-8")
            ws = WorkspaceFiles(root)
            rel = ws.relative_path(str(root / "notes.txt"))
            self.assertEqual(rel, Path("notes.txt"))
            with self.assertRaises(WorkspaceBoundaryError):
                ws.relative_path("/etc/passwd")

    def test_apply_patch_accepts_workspace_abs_path_and_records_write_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            receipts: dict = {}
            tools = {t.name: t for t in build_workspace_tools(root, toolset_kind="engineering", write_receipts=receipts)}
            res = tools["apply_patch"].invoke({
                "rel_path": str(root / "regex.txt"),
                "operation": "create",
                "content": "2025-08-12\n",
            })
            self.assertIn("regex.txt", res)
            self.assertIn("regex.txt", receipts)
            vf = receipts["regex.txt"]()
            self.assertIsNotNone(vf)
            expected_digest = hashlib.sha256(b"2025-08-12\n").hexdigest()
            self.assertEqual(vf.digest, expected_digest)

            tools["apply_patch"].invoke({
                "rel_path": "regex.txt",
                "operation": "delete",
                "hunks": [{"old_block": "2025-08-12\n", "new_block": ""}],
            })
            self.assertNotIn("regex.txt", receipts)

    def test_output_paths_matches_english_task_instructions(self) -> None:
        self.assertEqual(output_paths("Write a CSV file /tmp/ws/summary.csv with header"), {"/tmp/ws/summary.csv"})
        self.assertEqual(output_paths("Create `/tmp/ws/meeting_scheduled.ics` with attendees."), {"/tmp/ws/meeting_scheduled.ics"})
        self.assertEqual(output_paths("Save your regex in /tmp/ws/regex.txt"), {"/tmp/ws/regex.txt"})
        self.assertEqual(
            output_paths("create a JSON file in /tmp/ws/recover.json. The output format is..."),
            {"/tmp/ws/recover.json"},
        )
        self.assertEqual(
            output_paths("Generate merged dataset to /tmp/ws/merged_users.parquet"),
            {"/tmp/ws/merged_users.parquet"},
        )
        self.assertEqual(output_paths("Analyze logs without writing any files."), set())

    def test_binary_source_satisfied_by_successful_command_inspection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            db_file = root / "trunc.db"
            db_file.write_bytes(b"SQLite format 3\x00" + b"\x01\x02\x03\x04" * 20)
            progress = _TaskProgress(
                root,
                lambda _t: None,
                source_needed=str(db_file),
                user_request=f"Recover rows from {db_file} and create a JSON file in {root / 'recover.json'}.",
                auto_confirm_exact=True,
            )
            self.assertFalse(progress.has_source)
            run_id = uuid4()

            async def exercise() -> None:
                await progress.on_tool_start(
                    {"name": "run_workspace_command"},
                    "",
                    run_id=run_id,
                    inputs={"command": "python3 -c \"print(open('trunc.db','rb').read()[:16])\""},
                )
                msg = ToolMessage(
                    content="b'SQLite format 3\\x00'",
                    tool_call_id="call_1",
                    name="run_workspace_command",
                    artifact={"executed": True, "exit_code": 0, "command": "python3 -c \"print(open('trunc.db','rb').read()[:16])\""},
                )
                await progress.on_tool_end(msg, run_id=run_id)

            asyncio.run(exercise())
            self.assertTrue(progress.has_source)

    @unittest.skipUnless(sys.platform == "darwin", "macOS Seatbelt specific check")
    def test_macos_seatbelt_allows_uname_and_git_version(self) -> None:
        sb = build_command_sandbox("auto")
        with tempfile.TemporaryDirectory() as tmp:
            ws = WorkspaceFiles(Path(tmp).resolve())
            out_git, art_git = sb.execute(ws, "git --version", timeout_s=15)
            self.assertEqual(art_git.get("exit_code"), 0, out_git)
            out_np, art_np = sb.execute(ws, 'python3 -c "import platform; print(platform.machine())"', timeout_s=15)
            self.assertEqual(art_np.get("exit_code"), 0, out_np)

    def test_hcme_full_text_retrieval_and_recall_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            store = SQLiteMemoryStore(db_path)
            try:
                engine = HippocampalMemoryEngine(store, project_key="proj")
                padding = " ".join(f"General greeting sentence number {i} about coffee shop setup." for i in range(18))
                long_text = (
                    f"{padding} My favorite occasional latte is strawberry matcha, and my kitchen counter is 38 square feet."
                )
                engine.ingest_episode(
                    session_id="sess_a",
                    topic_id="sess_a::t1",
                    project_key="proj",
                    user_text=long_text,
                    assistant_text="Got it, noted your preferences.",
                    episode_id="ep_long_1",
                )
                bundle = engine.assemble_context(
                    session_id="sess_b",
                    topic_id="sess_b::t2",
                    project_key="proj",
                    query="What kind of latte do I occasionally like?",
                )
                self.assertTrue(bundle.recent_episodes)
                self.assertIn("strawberry matcha", bundle.recent_episodes[0].summary.lower())

                # Empty workspace_turns should fall back cleanly to memory_engine.search_episodes
                fake_conv = MagicMock()
                fake_conv.search_workspace_turns.return_value = []
                fake_conv.search_session_turns.return_value = []
                builder = DesktopBuilder()
                desktop = builder.build(
                    "How many square feet is my kitchen counter?",
                    active_tasks=[],
                    lit_neurons=[],
                    organs={},
                )
                updated, outcome, _ = asyncio.run(
                    recall_workspace(
                        fake_conv,
                        builder,
                        desktop,
                        "sess_b",
                        RecallRequest(query="kitchen counter square feet", scope="workspace"),
                        "kitchen counter square feet",
                        4,
                        memory_engine=engine,
                        project_key="proj",
                    )
                )
                self.assertEqual(outcome, "pin_note")
                self.assertTrue(any("38 square feet" in n.summary.lower() for n in updated.recalled_notes))
            finally:
                store.close()

    def test_alias_roots_normalize_main_workspace_paths_inside_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            main_ws = Path(t1).resolve()
            worktree = Path(t2).resolve()
            src_rel = Path("data/source_a/users.json")
            (worktree / src_rel).parent.mkdir(parents=True)
            (worktree / src_rel).write_text('[{"id": 101}]', encoding="utf-8")

            ws = WorkspaceFiles(worktree, alias_roots=(main_ws,))
            self.assertEqual(ws.relative_path(str(main_ws / src_rel)), src_rel)

            progress = _TaskProgress(
                worktree,
                lambda _t: None,
                source_needed=str(main_ws / src_rel),
                user_request=f"Merge {main_ws / src_rel}",
                auto_confirm_exact=True,
                alias_roots=(main_ws,),
            )
            self.assertFalse(progress.has_source)
            run_id = uuid4()

            async def read_rel() -> None:
                await progress.on_tool_start(
                    {"name": "read_file_slice"},
                    "",
                    run_id=run_id,
                    inputs={"rel_path": src_rel.as_posix()},
                )
                msg = ToolMessage(
                    content='[data/source_a/users.json 共 1 行，当前显示 1~1 行]\n1: [{"id": 101}]',
                    tool_call_id="call_r",
                    name="read_file_slice",
                )
                await progress.on_tool_end(msg, run_id=run_id)

            asyncio.run(read_rel())
            self.assertTrue(progress.has_source)

    def test_required_sources_ignores_example_filenames_in_parentheses(self) -> None:
        req = "Each log file name follows YYYY-MM-DD_<source>.log (e.g., 2025-08-10_db.log)."
        self.assertEqual(required_sources("", req), set())
        self.assertEqual(required_sources("logs/ (e.g., 2025-08-10_db.log)", req), set())

    def test_write_binary_file_roundtrip_receipt_and_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            receipts: dict = {}
            tools = {t.name: t for t in build_workspace_tools(root, toolset_kind="engineering", write_receipts=receipts)}
            raw = b"PAR1\x00\x01\x02\xffbinary-payloadPAR1"
            b64 = base64.b64encode(raw).decode("ascii")
            res = tools["write_binary_file"].invoke({"rel_path": "merged_users.parquet", "content_base64": b64})
            self.assertIn("merged_users.parquet", res)
            self.assertEqual((root / "merged_users.parquet").read_bytes(), raw)
            vf = receipts["merged_users.parquet"]()
            self.assertIsNotNone(vf)
            self.assertEqual(vf.digest, hashlib.sha256(raw).hexdigest())
            self.assertEqual(vf.lines, ())
            # Overwriting an existing binary artifact must succeed and refresh the digest receipt.
            raw2 = b"PAR1\x09\x08updatedPAR1"
            res2 = tools["write_binary_file"].invoke({
                "rel_path": "merged_users.parquet",
                "content_base64": base64.b64encode(raw2).decode("ascii"),
            })
            self.assertIn("merged_users.parquet", res2)
            self.assertEqual((root / "merged_users.parquet").read_bytes(), raw2)
            self.assertEqual(receipts["merged_users.parquet"]().digest, hashlib.sha256(raw2).hexdigest())
            bad = tools["write_binary_file"].invoke({"rel_path": "bad.bin", "content_base64": "!!!not-base64!!!"})
            self.assertIn("Base64", bad)
            self.assertFalse((root / "bad.bin").exists())

    def test_is_test_command_and_test_evidence_accept_env_prefix(self) -> None:
        cmd = "PYTHONPATH=src:. pytest -p no:cacheprovider tests/test_blueprints.py"
        self.assertTrue(is_test_command(cmd))
        self.assertTrue(test_evidence(cmd, "1 passed in 0.03s"))
        cmd_env = "env PYTHONPATH=. python3 -m pytest -q tests/test_foo.py"
        self.assertTrue(is_test_command(cmd_env))
        self.assertTrue(test_evidence(cmd_env, "3 passed in 0.10s"))
        self.assertFalse(is_test_command("PYTHONPATH=src:. pytest tests/a.py; echo hi"))
        self.assertFalse(is_test_command("PYTHONPATH=src:. pytest --collect-only tests/a.py"))

    def test_discover_test_command_detects_pytest_src_and_unittest_repos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            # pytest + src/ layout (both tests/ and testing/ conventions)
            p1 = Path(tmp1).resolve()
            (p1 / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths = ['tests']\n", encoding="utf-8")
            (p1 / "src" / "pkg" / "sub").mkdir(parents=True)
            (p1 / "src" / "pkg" / "sub" / "widget.py").write_text("x = 1\n", encoding="utf-8")
            (p1 / "tests").mkdir()
            (p1 / "tests" / "test_widget.py").write_text("def test_ok(): pass\n", encoding="utf-8")
            self.assertEqual(
                _discover_test_command(str(p1), ["src/pkg/sub/widget.py"]),
                "PYTHONPATH=src:. python3 -m pytest -q tests/test_widget.py",
            )
            (p1 / "tests" / "test_widget.py").unlink()
            (p1 / "testing" / "sub").mkdir(parents=True)
            (p1 / "testing" / "sub" / "test_widget.py").write_text("def test_ok(): pass\n", encoding="utf-8")
            self.assertEqual(
                _discover_test_command(str(p1), ["src/pkg/sub/widget.py"]),
                "PYTHONPATH=src:. python3 -m pytest -q testing/sub/test_widget.py",
            )

            # Plain unittest repo stays on python3 -m unittest
            p2 = Path(tmp2).resolve()
            (p2 / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
            (p2 / "calc_test.py").write_text("import unittest\n", encoding="utf-8")
            self.assertEqual(
                _discover_test_command(str(p2), ["calc.py"]),
                "python3 -m unittest calc_test",
            )

    def test_rg_search_normalizes_file_type_and_clamps_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "demo.py").write_text("alpha = 1\nbeta = 2\ngamma = 3\n", encoding="utf-8")
            (root / "demo.txt").write_text("beta = 999\n", encoding="utf-8")
            tools = {t.name: t for t in build_workspace_tools(root, toolset_kind="engineering")}
            res_glob = tools["rg_search"].invoke({"pattern": "beta", "file_type": "*.py", "context": 10})
            self.assertIn("demo.py", res_glob)
            self.assertNotIn("demo.txt", res_glob)
            res_alias = tools["rg_search"].invoke({"pattern": "beta", "file_type": "python", "context": 1})
            self.assertIn("demo.py", res_alias)
            res_bad = tools["rg_search"].invoke({"pattern": "beta", "file_type": "../bad", "context": 0})
            self.assertIn("无效", res_bad)

    @unittest.skipUnless(sys.platform == "darwin", "macOS Seatbelt specific check")
    def test_macos_seatbelt_sets_writable_pytest_cache_in_scratch(self) -> None:
        sb = build_command_sandbox("auto")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = WorkspaceFiles(root)
            out, art = sb.execute(ws, 'python3 -c "import os; print(os.environ.get(\'PYTEST_ADDOPTS\', \'\'))"', timeout_s=15)
            self.assertEqual(art.get("exit_code"), 0, out)
            self.assertIn("-o cache_dir=", out)
            self.assertNotIn(str(root), out)

    def test_idf_weighted_memory_ranks_rare_token_first_and_isolates_namespaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.db"
            store = SQLiteMemoryStore(db_path)
            try:
                engine = HippocampalMemoryEngine(store, project_key="proj")
                for i in range(30):
                    engine.ingest_episode(
                        session_id=f"s_common_{i}",
                        topic_id=f"s_common_{i}::t1",
                        project_key="proj",
                        user_text=f"I placed an order for coffee beans batch {i} and checked coffee delivery status.",
                        assistant_text="Noted your coffee order.",
                        episode_id=f"ep_common_{i}",
                    )
                engine.ingest_episode(
                    session_id="s_rare",
                    topic_id="s_rare::t1",
                    project_key="proj",
                    user_text="My coffee order included an AcmeWidget accessory priced at 49.99 dollars.",
                    assistant_text="Saved your AcmeWidget details.",
                    episode_id="ep_rare",
                )
                # Pollute a separate namespace with AcmeWidget to verify namespace isolation.
                engine.ingest_episode(
                    session_id="s_other_ns",
                    topic_id="s_other_ns::t1",
                    project_key="proj",
                    user_text="AcmeWidget internal note in another namespace.",
                    assistant_text="Private.",
                    episode_id="ep_other_ns",
                    namespace="organ:other",
                )
                fts_hits = store.search_episodes_fts("order coffee AcmeWidget", limit=5, namespace="global")
                self.assertTrue(fts_hits)
                self.assertEqual(fts_hits[0].episode_id, "ep_rare")
                self.assertNotIn("ep_other_ns", {e.episode_id for e in fts_hits})

                search_hits = engine.search_episodes("coffee order AcmeWidget", project_key="proj", limit=5, namespace="global")
                self.assertTrue(search_hits)
                self.assertEqual(search_hits[0].episode_id, "ep_rare")

                bundle = engine.assemble_context(
                    session_id="s_query",
                    topic_id="s_query::t1",
                    project_key="proj",
                    query="How much was the AcmeWidget in my coffee order?",
                    namespace="global",
                )
                self.assertTrue(bundle.recent_episodes)
                self.assertEqual(bundle.recent_episodes[0].episode_id, "ep_rare")
                self.assertIn("49.99", bundle.recent_episodes[0].summary)
            finally:
                store.close()

    def test_submit_for_merge_rebinds_document_readbacks_to_main_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as t_main, tempfile.TemporaryDirectory() as t_wt:
            main_ws = Path(t_main).resolve()
            wt_ws = Path(t_wt).resolve()
            logs = main_ws / "data" / "logs"
            (wt_ws / "summary.csv").write_text("period,severity,count\ntoday,ERROR,1\n", encoding="utf-8")
            wt_files = WorkspaceFiles(wt_ws)
            digest = hashlib.sha256((wt_ws / "summary.csv").read_bytes()).digest()
            cb = bind_file_readback(wt_files, Path("summary.csv"), "summary.csv", digest)

            worktrees = MagicMock()
            worktrees.summarize.return_value = ("abc123", ["summary.csv"], "1 file changed")
            worktrees.merge_to_main.return_value = True

            def fake_merge(*args, **kwargs):
                (main_ws / "summary.csv").write_bytes((wt_ws / "summary.csv").read_bytes())
                return True

            worktrees.merge_to_main.side_effect = fake_merge

            async def approve(*args, **kwargs) -> bool:
                return True

            runtime = BuiltinCodeRuntime(
                runtime=MagicMock(),
                worktrees=worktrees,
                workspace=main_ws,
                logs=logs,
                authorize=approve,
                on_artifacts=lambda _tid, _paths: None,
            )
            spec = WorktreeSpec(
                worktree_id="wt1",
                worktree_path=str(wt_ws),
                branch_name="ha/t1/task",
                base_ref="HEAD",
                target_ref="refs/heads/main",
                target_commit="base000",
            )
            ticket = OrganTicket(
                task_id="t1",
                organ_id="organ_code_hands",
                user_request="Write summary.csv",
                instruction="Write summary.csv",
                expected_result="file",
            )
            outcome = SubAgentRunOutput(
                success=True,
                one_line_summary="ok",
                commit_sha="abc123",
                document_readbacks=(cb,),
                file_readback=None,
            )
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.code_runtime.save_worktree_patch", return_value=None):
                merged = asyncio.run(runtime._submit_for_merge(ticket, spec, outcome))
            self.assertTrue(merged.success)
            self.assertEqual(len(merged.document_readbacks), 1)
            self.assertIsNotNone(merged.file_readback)
            # Delete temp worktree contents to prove callbacks read main_ws
            (wt_ws / "summary.csv").unlink()
            vf = merged.document_readbacks[0]()
            self.assertIsNotNone(vf)
            self.assertEqual(vf.digest, digest.hex())

    def test_fts_filters_english_stopwords_across_many_filler_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            try:
                engine = HippocampalMemoryEngine(store, project_key="proj")
                for i in range(60):
                    engine.ingest_episode(
                        session_id=f"s{i}",
                        topic_id=f"s{i}::t",
                        project_key="proj",
                        user_text="How much did I estimate the shipping box to be and what is my name?",
                        assistant_text="Noted.",
                        episode_id=f"filler_{i}",
                    )
                engine.ingest_episode(
                    session_id="target",
                    topic_id="target::t",
                    project_key="proj",
                    user_text="The mystery charge on my card statement was around $49.99.",
                    assistant_text="Got it.",
                    episode_id="target_ep",
                )
                hits = store.search_episodes_fts("How much did I estimate the mystery charge to be?", limit=5)
                self.assertTrue(hits)
                self.assertEqual(hits[0].episode_id, "target_ep")
            finally:
                store.close()

    @unittest.skipUnless(
        sys.platform == "darwin" and Path("/tmp/oss-agent-bench/swe-venv/bin/python").is_file(),
        "requires local macOS swe-venv",
    )
    def test_seatbelt_supports_readonly_sandbox_python_override(self) -> None:
        import subprocess
        swe_py = "/tmp/oss-agent-bench/swe-venv/bin/python"
        expected_ver = subprocess.check_output(
            [swe_py, "-c", "import sys; print(sys.version.split()[0])"], text=True, timeout=10,
        ).strip()
        with patch.dict(os.environ, {"HUMAN_AGENT_SANDBOX_PYTHON": swe_py}):
            sb = build_command_sandbox("auto")
            with tempfile.TemporaryDirectory() as tmp:
                ws = WorkspaceFiles(Path(tmp).resolve())
                out, art = sb.execute(ws, "python3 -c 'import sys; print(sys.version.split()[0])'", timeout_s=15)
                self.assertEqual(art.get("exit_code"), 0, out)
                self.assertIn(expected_ver, out)
                _, art_w = sb.execute(ws, "python3 -c \"open('/tmp/oss-agent-bench/swe-venv/x.txt','w').write('x')\"", timeout_s=15)
                self.assertNotEqual(art_w.get("exit_code"), 0)


if __name__ == "__main__":
    unittest.main()
