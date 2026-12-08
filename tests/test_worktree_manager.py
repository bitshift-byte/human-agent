from pathlib import Path
import subprocess
import tempfile
import unittest

from human_agent.adapters.subagent_runtime import WorktreeError, WorktreeManager


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True, stderr=subprocess.STDOUT).strip()


class WorktreeManagerTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        git(self.root, "init", "-b", "main")
        (self.root / "hello.txt").write_text("original\n")
        git(self.root, "add", "hello.txt")
        git(self.root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "initial")
        self.manager = WorktreeManager(self.root)
        self.original = git(self.root, "rev-parse", "HEAD")

    def change(self, spec, text):
        (Path(spec.worktree_path) / "hello.txt").write_text(text)
        return self.manager.inspect_changes(spec)

    def test_independent_worktrees_inherit_the_commit_and_merge_only_when_asked(self):
        first = self.manager.create_worktree("first", "ha/test/first")
        commit, files, diff = self.change(first, "first\n")
        self.assertEqual(files, ["hello.txt"])
        self.assertIn("hello.txt", diff)
        second = self.manager.create_worktree("second", "ha/test/second", commit)
        self.assertEqual((Path(second.worktree_path) / "hello.txt").read_text(), "first\n")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.original)
        tip, _, _ = self.change(second, "second\n")
        self.assertTrue(self.manager.merge_to_main(second.branch_name, "finish", expected_commit=tip,
                                                   expected_target=("refs/heads/main", self.original)))
        self.assertEqual((self.root / "hello.txt").read_text(), "second\n")
        self.manager.cleanup_worktree(second, delete_branch=True)
        self.assertFalse(Path(second.worktree_path).exists())

    def test_integration_detects_conflict_and_main_is_unchanged(self):
        first = self.manager.create_worktree("first", "ha/test/first")
        second = self.manager.create_worktree("second", "ha/test/second")
        one, *_ = self.change(first, "one\n")
        two, *_ = self.change(second, "two\n")
        integration, conflicts = self.manager.merge_branches_into_integration("test", [one, two], self.original)
        self.assertEqual(conflicts, ["hello.txt"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.original)
        self.assertIn("<<<<<<<", (Path(integration.worktree_path) / "hello.txt").read_text())

    def test_merge_requires_the_reviewed_tip_and_a_clean_unchanged_target(self):
        first = self.manager.create_worktree("first", "ha/test/first")
        old_tip, *_ = self.change(first, "old\n")
        new_tip, *_ = self.change(first, "new\n")
        self.assertFalse(self.manager.merge_to_main(first.branch_name, "finish", expected_commit=old_tip))
        (self.root / "hello.txt").write_text("user change\n")
        self.assertFalse(self.manager.merge_to_main(first.branch_name, "finish", expected_commit=new_tip))
        self.assertEqual((self.root / "hello.txt").read_text(), "user change\n")
        (self.root / "hello.txt").write_text("original\n")
        self.assertTrue(self.manager.merge_to_main(first.branch_name, "retry", expected_commit=new_tip))
        self.assertEqual((self.root / "hello.txt").read_text(), "new\n")

    def test_non_git_nested_directory_and_unsafe_paths_are_rejected(self):
        nested = self.root / "child"
        nested.mkdir()
        manager = WorktreeManager(nested)
        self.assertFalse(manager.is_git_repo())
        with self.assertRaises(WorktreeError):
            manager.create_worktree("first", "ha/test/first")
        with self.assertRaises(WorktreeError):
            self.manager.create_worktree("../outside", "ha/test/first")

    def test_snapshot_uses_commit_and_excludes_ignored_worktree_inputs(self):
        (self.root / ".gitignore").write_text("fixture.tmp\n")
        git(self.root, "add", ".gitignore")
        git(self.root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "ignore")
        spec = self.manager.create_worktree("first", "ha/test/first")
        (Path(spec.worktree_path) / "fixture.tmp").write_text("only local")
        tip, *_ = self.change(spec, "committed\n")
        (Path(spec.worktree_path) / "hello.txt").write_text("later edit\n")
        with self.manager.snapshot_commit(tip) as checkout:
            self.assertEqual((checkout / "hello.txt").read_text(), "committed\n")
            self.assertFalse((checkout / "fixture.tmp").exists())

    def test_ignored_operator_file_and_external_git_config_are_protected(self):
        spec = self.manager.create_worktree("first", "ha/test/first")
        (Path(spec.worktree_path) / "operator.local").write_text("proposed")
        tip, *_ = self.manager.inspect_changes(spec)
        with (self.root / ".git/info/exclude").open("a") as stream:
            stream.write("\n/operator.local\n")
        (self.root / "operator.local").write_text("keep")
        self.assertFalse(self.manager.merge_to_main(spec.branch_name, "finish", expected_commit=tip))
        self.assertEqual((self.root / "operator.local").read_text(), "keep")
        git(self.root, "config", "--local", "filter.example.clean", "cat")
        with self.assertRaisesRegex(WorktreeError, "外部 Git"):
            self.manager.create_worktree("second", "ha/test/second")

    def test_fast_forward_locks_the_reviewed_symbolic_head(self):
        git(self.root, "branch", "other")
        spec = self.manager.create_worktree("first", "ha/test/first")
        tip, *_ = self.change(spec, "approved\n")
        original_git = self.manager._git
        attempts = []

        def try_switch(directory, *args, **kwargs):
            if args[0] == "read-tree":
                attempt = subprocess.run(
                    ["git", "-C", str(self.root), "symbolic-ref", "HEAD", "refs/heads/other"],
                    capture_output=True, check=False,
                )
                attempts.append(attempt.returncode)
            return original_git(directory, *args, **kwargs)

        self.manager._git = try_switch
        self.assertTrue(self.manager.merge_to_main(spec.branch_name, "finish", expected_commit=tip,
                                                   expected_target=("refs/heads/main", self.original)))
        self.assertEqual(len(attempts), 1)
        self.assertNotEqual(attempts[0], 0)
        self.assertEqual(git(self.root, "symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(git(self.root, "rev-parse", "other"), self.original)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")

    def test_bootstrap_baseline_initializes_plain_empty_and_unborn_workspaces_safely(self):
        with tempfile.TemporaryDirectory() as outer:
            plain = Path(outer).resolve() / "plain"
            (plain / "src").mkdir(parents=True)
            (plain / "src" / "app.py").write_text("x = 1\n")
            (plain / ".env").write_text("OPENAI_API_KEY=secret\n")
            (plain / "node_modules" / "pkg").mkdir(parents=True)
            (plain / "node_modules" / "pkg" / "index.js").write_text("export {}\n")
            (plain / "data" / "logs").mkdir(parents=True)
            (plain / "data" / "logs" / "run.log").write_text("log\n")
            manager = WorktreeManager(plain, managed_paths=(plain / "data" / "logs", plain / ".human-agent"))
            self.assertFalse(manager.has_baseline())
            proposal = manager.inspect_baseline_bootstrap()
            self.assertIsNotNone(proposal)
            self.assertIn("1 个项目文件", proposal)
            self.assertIn("src/app.py", proposal)
            self.assertFalse((plain / ".git").exists())

            branch, base = manager.bootstrap_baseline()
            self.assertEqual(branch, "refs/heads/main")
            self.assertTrue(manager.has_baseline())
            self.assertEqual(git(plain, "ls-files"), "src/app.py")
            self.assertEqual(git(plain, "status", "--porcelain=v1", "--untracked-files=all"), "")
            # Idempotent on concurrent / repeated calls
            self.assertEqual(manager.bootstrap_baseline(), (branch, base))

            empty = Path(outer).resolve() / "empty"
            empty.mkdir()
            empty_manager = WorktreeManager(empty)
            self.assertIn("空目录", empty_manager.inspect_baseline_bootstrap())
            target = empty_manager.bootstrap_baseline()
            (empty / ".git" / "index").unlink(missing_ok=True)
            spec = empty_manager.create_worktree("first", "ha/empty/first")
            (Path(spec.worktree_path) / "new.txt").write_text("created\n")
            tip, files, _ = empty_manager.inspect_changes(spec)
            self.assertEqual(files, ["new.txt"])
            self.assertTrue(empty_manager.merge_to_main(spec.branch_name, "init-merge", expected_commit=tip, expected_target=target))
            self.assertEqual((empty / "new.txt").read_text(), "created\n")

            unborn = Path(outer).resolve() / "unborn"
            unborn.mkdir()
            git(unborn, "init", "-b", "trunk")
            (unborn / "readme.md").write_text("# doc\n")
            unborn_manager = WorktreeManager(unborn)
            self.assertTrue(unborn_manager.is_git_repo())
            self.assertFalse(unborn_manager.has_baseline())
            self.assertIn("refs/heads/trunk", unborn_manager.inspect_baseline_bootstrap())
            branch_ref, _ = unborn_manager.bootstrap_baseline()
            self.assertEqual(branch_ref, "refs/heads/trunk")

    def test_bootstrap_rejects_parent_repo_subdirectory_and_nested_git(self):
        nested_sub = self.root / "subdir"
        nested_sub.mkdir()
        sub_manager = WorktreeManager(nested_sub)
        with self.assertRaisesRegex(WorktreeError, "上层 Git 仓库"):
            sub_manager.inspect_baseline_bootstrap()

        with tempfile.TemporaryDirectory() as outer:
            parent = Path(outer).resolve() / "project"
            child_repo = parent / "vendor" / "lib"
            child_repo.mkdir(parents=True)
            git(child_repo, "init", "-b", "main")
            (child_repo / "lib.py").write_text("1\n")
            git(child_repo, "add", ".")
            git(child_repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "sub")
            (parent / "main.py").write_text("2\n")
            with self.assertRaisesRegex(WorktreeError, "嵌套 Git 仓库"):
                WorktreeManager(parent).inspect_baseline_bootstrap()
