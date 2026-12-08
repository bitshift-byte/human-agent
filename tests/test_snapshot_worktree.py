from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import shutil
import unittest
from unittest.mock import patch

from human_agent.adapters.subagent_runtime import SnapshotWorktreeManager, build_worktree_manager
from human_agent.ports import WorktreeError


class SnapshotWorktreeTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "project"
        self.root.mkdir()
        self.state = self.root.parent / "state"
        (self.root / "left.py").write_text("left = 1\n")
        (self.root / "right.py").write_text("right = 1\n")
        (self.root / ".env").write_text("SYNTHETIC=fixture")
        self.manager = SnapshotWorktreeManager(self.root, state_dir=self.state)

    def task(self, name, base=None):
        return self.manager.create_worktree(name, f"ha/test/{name}", base)

    def edit(self, name, base, path, content):
        worktree = self.task(name, base)
        (Path(worktree.worktree_path) / path).write_text(content)
        self.manager.inspect_changes(worktree, scope_paths=[path])
        return worktree

    def test_auto_routes_plain_folders_and_missing_git_to_snapshot(self):
        self.assertIsInstance(build_worktree_manager(self.root, backend="auto"), SnapshotWorktreeManager)
        (self.root / ".git").mkdir()
        with patch("shutil.which", return_value=None):
            self.assertIsInstance(build_worktree_manager(self.root, backend="auto"), SnapshotWorktreeManager)
        self.assertTrue(self.manager.has_baseline())
        self.assertIsNone(self.manager.inspect_baseline_bootstrap())

    def test_two_concurrent_checkouts_integrate_disjoint_edits_before_approval(self):
        target = self.manager.current_target()
        with ThreadPoolExecutor(2) as pool:
            left = pool.submit(self.edit, "left", target[1], "left.py", "left = 7\n")
            right = pool.submit(self.edit, "right", target[1], "right.py", "right = 8\n")
            branches = [left.result(), right.result()]
        self.assertFalse((Path(branches[0].worktree_path) / ".env").exists())
        self.assertEqual((Path(branches[0].worktree_path) / "right.py").read_text(), "right = 1\n")
        self.assertEqual((Path(branches[1].worktree_path) / "left.py").read_text(), "left = 1\n")
        joined, conflicts = self.manager.merge_branches_into_integration(
            "combine", [branch.branch_name for branch in branches], target[1],
        )
        self.assertEqual(conflicts, [])
        tip, files, _ = self.manager.summarize(joined, target[1])
        self.assertEqual(files, ["left.py", "right.py"])
        diff = self.manager.diff(joined, target[1], head_ref=tip)
        self.assertIn("+++ b/left.py", diff)
        self.assertIn("+right = 8", diff)
        self.assertEqual((self.root / "left.py").read_text(), "left = 1\n")
        self.assertEqual(set(path.name for path in self.root.iterdir()), {"left.py", "right.py", ".env"})
        reopened = SnapshotWorktreeManager(self.root, state_dir=self.state)
        with reopened.snapshot_commit(tip) as frozen:
            (Path(joined.worktree_path) / "right.py").write_text("right = 100\n")
            self.assertEqual((frozen / "right.py").read_text(), "right = 8\n")
        self.assertTrue(reopened.merge_to_main(joined.branch_name, "approved", expected_commit=tip, expected_target=target))
        self.assertEqual((self.root / "left.py").read_text(), "left = 7\n")
        self.assertEqual((self.root / "right.py").read_text(), "right = 8\n")

    def test_conflict_and_rejection_cleanup_leave_workspace_unchanged(self):
        target = self.manager.current_target()
        a = self.edit("a", target[1], "left.py", "left = 2\n")
        b = self.edit("b", target[1], "left.py", "left = 3\n")
        joined, conflicts = self.manager.merge_branches_into_integration(
            "conflict", [a.branch_name, b.branch_name], target[1],
        )
        self.assertEqual(conflicts, ["left.py"])
        with self.assertRaises(WorktreeError):
            self.manager.inspect_changes(joined)
        for worktree in (a, b, joined):
            self.manager.cleanup_worktree(worktree, delete_branch=True)
            self.assertFalse(Path(worktree.worktree_path).exists())
        self.assertEqual((self.root / "left.py").read_text(), "left = 1\n")

    def test_default_state_is_outside_project_and_does_not_read_project_journal(self):
        forged = self.root / ".human-agent-worktrees" / "snapshot" / "promotion.json"
        forged.parent.mkdir(parents=True)
        forged.write_text("[\"crafted\", \"journal\"]")
        manager = SnapshotWorktreeManager(self.root)
        self.addCleanup(lambda: shutil.rmtree(manager.root, ignore_errors=True))
        self.assertFalse(manager.root.is_relative_to(self.root.resolve()))
        manager.current_target()
        self.assertEqual((self.root / "left.py").read_text(), "left = 1\n")

    def test_integration_rejects_colliding_portable_paths(self):
        target = self.manager.current_target()
        a = self.edit("upper", target[1], "Sample.py", "value = 2\n")
        b = self.edit("lower", target[1], "sample.py", "value = 3\n")
        joined = self.task("case", target[1])
        self.manager.integrate_branch(joined, a.branch_name)
        with self.assertRaisesRegex(WorktreeError, "大小写"):
            self.manager.integrate_branch(joined, b.branch_name)
        tip, paths, _ = self.manager.summarize(joined, target[1])
        self.assertEqual(paths, ["Sample.py"])
        self.assertFalse((self.root / "Sample.py").exists())
        self.assertTrue(tip)
    def test_tampered_blob_cannot_be_promoted_using_the_original_digest(self):
        target = self.manager.current_target()
        desired = b"left = 5\n"
        checkout = self.edit("tamper", target[1], "left.py", desired.decode())
        revision, _, _ = self.manager.summarize(checkout, target[1])
        blob = self.state / "blobs" / hashlib.sha256(desired).hexdigest()
        blob.write_text("left = 100\n")
        self.assertFalse(self.manager.merge_to_main(
            checkout.branch_name, "approved", expected_commit=revision, expected_target=target,
        ))
        self.assertEqual((self.root / "left.py").read_text(), "left = 1\n")
    def test_approval_rejects_stale_target_and_changes_outside_scope(self):
        target = self.manager.current_target()
        task = self.task("scope", target[1])
        (Path(task.worktree_path) / "right.py").write_text("right = 9\n")
        with self.assertRaises(WorktreeError):
            self.manager.inspect_changes(task, scope_paths=["left.py"])
        tip, _, _ = self.manager.inspect_changes(task, scope_paths=["right.py"])
        (self.root / "left.py").write_text("left = 99\n")
        self.assertFalse(self.manager.merge_to_main(task.branch_name, "approved", expected_commit=tip, expected_target=target))
        self.assertEqual((self.root / "right.py").read_text(), "right = 1\n")
