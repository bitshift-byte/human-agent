"""Tests for zero-limit CoW workspace snapshots and task-level atomic workspace rollback."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from human_agent.adapters.subagent_runtime import SnapshotWorktreeManager, WorktreeManager
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.command_sandbox import (
    RollbackConflictError,
    WorkspaceFiles,
    WorkspaceRollbackStore,
    build_command_sandbox,
)
from human_agent.bootstrap import assemble_system


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


class CowSnapshotAndRollbackTest(unittest.IsolatedAsyncioTestCase):
    def test_snapshot_handles_over_64mib_and_over_5000_entries_isolated(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            big = root / "big.bin"
            with big.open("wb") as fh:
                fh.seek(70 * 1024 * 1024)
                fh.write(b"END")
            many = root / "many"
            many.mkdir()
            for idx in range(5100):
                (many / f"f_{idx}.txt").write_text(str(idx), encoding="utf-8")

            # Also verify output/ is excluded from snapshot walk.
            out_dir = root / "output"
            out_dir.mkdir()
            (out_dir / "ignored.pdf").write_bytes(b"pdf")

            files = WorkspaceFiles(root)
            with files.snapshot() as snap:
                snap_big = snap / "big.bin"
                self.assertTrue(snap_big.is_file())
                self.assertEqual(snap_big.stat().st_size, big.stat().st_size)
                self.assertEqual(snap_big.stat().st_nlink, 1)
                self.assertEqual(big.stat().st_nlink, 1)
                self.assertTrue((snap / "many" / "f_5099.txt").is_file())
                self.assertFalse((snap / "output").exists())
                # Mutate snapshot and verify host file is untouched.
                (snap / "many" / "f_0.txt").write_text("mutated", encoding="utf-8")
                self.assertEqual((many / "f_0.txt").read_text(encoding="utf-8"), "0")

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "Unix native sandbox")
    def test_native_sandbox_runs_writable_command_in_over_64mib_workspace_and_discards(self) -> None:
        backend = build_command_sandbox("native")
        ok, detail = backend.is_available()
        if not ok:
            self.skipTest(detail)
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            big = root / "large_asset.bin"
            with big.open("wb") as fh:
                fh.seek(70 * 1024 * 1024)
                fh.write(b"OK")
            code = (
                "from pathlib import Path; "
                "Path('scratch_out.txt').write_text('temp'); "
                "print(Path('large_asset.bin').stat().st_size, Path('scratch_out.txt').read_text())"
            )
            out, evidence = backend.execute(
                WorkspaceFiles(root),
                "python3 -c " + shlex.quote(code),
                allow_write=True,
                timeout_s=10,
            )
            self.assertTrue(evidence["executed"], out)
            self.assertEqual(evidence["exit_code"], 0, out)
            self.assertIn("temp", out)
            self.assertFalse((root / "scratch_out.txt").exists())

    def test_write_and_patch_rollback_restores_deletes_and_detects_conflicts(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            existing = root / "app.py"
            existing.write_text("value = 1\n", encoding="utf-8")
            os.chmod(existing, 0o755)
            deleted = root / "old.txt"
            deleted.write_text("keep me\n", encoding="utf-8")

            store = WorkspaceRollbackStore(root)
            tools = {
                t.name: t
                for t in build_workspace_tools(
                    root,
                    "engineering",
                    rollback_store=store,
                    rollback_task_id="task_edit_1",
                )
            }
            tools["write_workspace_file"].invoke({"rel_path": "nested/new_dir/created.md", "content": "hello\n"})
            tools["write_workspace_file"].invoke({"rel_path": "app.py", "content": "value = 2\n"})
            tools["apply_patch"].invoke({
                "rel_path": "app.py",
                "hunks": [{"old_block": "value = 2", "new_block": "value = 3"}],
            })
            tools["apply_patch"].invoke({
                "rel_path": "old.txt",
                "operation": "delete",
                "content": "keep me\n",
            })

            summary = store.summary("task_edit_1")
            assert summary is not None
            self.assertTrue(summary["available"])
            self.assertFalse(summary["rolled_back"])
            self.assertEqual(summary["files"], ["app.py", "nested/new_dir/created.md", "old.txt"])

            # Simulate a user manually editing app.py after the task finished.
            existing.write_text("value = 999\n", encoding="utf-8")
            with self.assertRaises(RollbackConflictError) as ctx:
                store.rollback_task("task_edit_1", force=False)
            self.assertEqual(ctx.exception.conflicts, ["app.py"])

            # Force rollback restores exact original bytes + mode, recreates old.txt, deletes created.md & empty parents.
            res = store.rollback_task("task_edit_1", force=True)
            self.assertTrue(res["ok"])
            self.assertEqual(existing.read_text(encoding="utf-8"), "value = 1\n")
            self.assertEqual(existing.stat().st_mode & 0o777, 0o755)
            self.assertEqual(deleted.read_text(encoding="utf-8"), "keep me\n")
            self.assertFalse((root / "nested").exists())
            self.assertTrue(store.summary("task_edit_1")["rolled_back"])  # type: ignore[index]

    def test_git_and_snapshot_worktree_merge_rollback(self) -> None:
        # 1. GitWorktreeManager: rewind HEAD when matching + skip rewind when a newer commit exists.
        with TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Tester")
            (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "a.py")
            _git(repo, "commit", "-m", "initial")
            base_head = _git(repo, "rev-parse", "HEAD")

            wt = WorktreeManager(repo)
            target = wt.current_target()
            spec = wt.create_worktree("t_git_1", "ha/t_git_1/step", target[1])
            (Path(spec.worktree_path) / "a.py").write_text("x = 2\n", encoding="utf-8")
            tip, _, _ = wt.inspect_changes(spec, scope_paths=["a.py"])
            assert tip is not None
            self.assertTrue(wt.merge_to_main(spec.branch_name, "Human Agent: t_git_1", expected_commit=tip, expected_target=target))
            self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "x = 2\n")
            self.assertNotEqual(_git(repo, "rev-parse", "HEAD"), base_head)

            res = WorkspaceRollbackStore(repo).rollback_task("t_git_1")
            self.assertTrue(res["ok"])
            self.assertTrue(res["git_rewound"])
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), base_head)
            self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "x = 1\n")

            # Newer commit exists: rollback restores files without rewinding HEAD.
            target2 = wt.current_target()
            spec2 = wt.create_worktree("t_git_2", "ha/t_git_2/step", target2[1])
            (Path(spec2.worktree_path) / "a.py").write_text("x = 3\n", encoding="utf-8")
            tip2, _, _ = wt.inspect_changes(spec2, scope_paths=["a.py"])
            assert tip2 is not None
            self.assertTrue(wt.merge_to_main(spec2.branch_name, "Human Agent: t_git_2", expected_commit=tip2, expected_target=target2))
            (repo / "other.txt").write_text("keep\n", encoding="utf-8")
            _git(repo, "add", "other.txt")
            _git(repo, "commit", "-m", "later commit")
            later_head = _git(repo, "rev-parse", "HEAD")

            res2 = WorkspaceRollbackStore(repo).rollback_task("t_git_2")
            self.assertTrue(res2["ok"])
            self.assertFalse(res2["git_rewound"])
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), later_head)
            self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "x = 1\n")

        # 2. SnapshotWorktreeManager: non-git merge rollback.
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "plain"
            state = Path(tmp).resolve() / "state"
            root.mkdir()
            (root / "doc.md").write_text("v1\n", encoding="utf-8")
            mgr = SnapshotWorktreeManager(root, state_dir=state)
            target = mgr.current_target()
            spec = mgr.create_worktree("t_snap_1", "ha/t_snap_1/step", target[1])
            (Path(spec.worktree_path) / "doc.md").write_text("v2\n", encoding="utf-8")
            tip, _, _ = mgr.inspect_changes(spec, scope_paths=["doc.md"])
            assert tip is not None
            self.assertTrue(mgr.merge_to_main(spec.branch_name, "Human Agent: t_snap_1", expected_commit=tip, expected_target=target))
            self.assertEqual((root / "doc.md").read_text(encoding="utf-8"), "v2\n")
            res = WorkspaceRollbackStore(root).rollback_task("t_snap_1")
            self.assertTrue(res["ok"])
            self.assertEqual((root / "doc.md").read_text(encoding="utf-8"), "v1\n")

    async def test_dashboard_rollback_api_returns_200_409_404_and_replay_summary(self) -> None:
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            bundle = assemble_system(workspace, port=0)
            bundle.bus.start()
            url = await bundle.dashboard.start()
            client = httpx.AsyncClient(base_url=url, trust_env=False, timeout=5.0)
            try:
                store = WorkspaceRollbackStore(workspace)
                target = workspace / "note.txt"
                target.write_text("before\n", encoding="utf-8")
                store.capture_before("task_rb_api", "note.txt")
                target.write_text("after\n", encoding="utf-8")
                store.capture_after("task_rb_api", "note.txt")

                # Missing task -> 404
                r404 = await client.post("/api/tasks/missing_task/rollback", json={})
                self.assertEqual(r404.status_code, 404)

                # Conflict -> 409
                target.write_text("manual edit\n", encoding="utf-8")
                r409 = await client.post("/api/tasks/task_rb_api/rollback", json={})
                self.assertEqual(r409.status_code, 409)
                self.assertEqual(r409.json()["conflicts"], ["note.txt"])

                # Force rollback -> 200
                r200 = await client.post("/api/tasks/task_rb_api/rollback", json={"force": True})
                self.assertEqual(r200.status_code, 200)
                self.assertEqual(target.read_text(encoding="utf-8"), "before\n")
                self.assertTrue(r200.json()["rollback"]["rolled_back"])

                # Verify _display_turn attaches rollback metadata on replay.
                import sqlite3
                created_at = "2026-12-24T00:00:00+00:00"
                raw = {
                    "session_id": "rb_sess",
                    "request_id": "rb_req",
                    "user_text": "edit note",
                    "created_at": created_at,
                    "status": "replied",
                    "tasks": [{
                        "task_id": "task_rb_api",
                        "organ_id": "organ_code_hands",
                        "organ_name": "代码专员",
                        "one_line_status": "done",
                        "status": "completed",
                        "started_at": created_at,
                    }],
                    "approvals": [],
                    "replies": [],
                }
                with closing(sqlite3.connect(workspace / "data" / "brain.db")) as db, db:
                    db.execute(
                        "INSERT INTO workspace_sessions (session_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        ("rb_sess", "rollback", created_at, created_at),
                    )
                    db.execute(
                        "INSERT INTO workspace_turns (session_id, request_id, state_json, incomplete) VALUES (?, ?, ?, 0)",
                        ("rb_sess", "rb_req", json.dumps(raw, ensure_ascii=False)),
                    )
                snap = bundle.dashboard._workspace_snapshot("rb_sess")
                rb_meta = snap["turns"][0]["tasks"][0]["rollback"]
                self.assertTrue(rb_meta["rolled_back"])
                self.assertEqual(rb_meta["files"], ["note.txt"])
            finally:
                await client.aclose()
                await bundle.dashboard.stop()
                await bundle.bus.stop()
                await bundle.brain.stop()
                bundle.telemetry.close()
                bundle.store.close()


if __name__ == "__main__":
    unittest.main()
