"""Git-backed isolation. Only merge_to_main can update the operator's checkout."""

from __future__ import annotations

import os
import re
import selectors
import shutil
import subprocess
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from tempfile import TemporaryDirectory

from human_agent.contracts import WorktreeSpec, scope_contains
from human_agent.ports import WorktreeError

_COMPONENT = r"[A-Za-z0-9_-]{1,96}"
_BRANCH = re.compile(rf"ha/{_COMPONENT}/{_COMPONENT}")
_ROOT = ".human-agent-worktrees"


class WorktreeManager:
    def __init__(self, workspace: Path, managed_paths: Collection[Path] = ()) -> None:
        self.workspace = workspace.resolve()
        self.root = self.workspace / _ROOT
        self._lock = RLock()
        self._git_path = shutil.which("git") or "git"
        self._managed_paths = tuple(
            path.relative_to(self.workspace).as_posix() for path in map(Path.resolve, managed_paths)
            if path.is_relative_to(self.workspace) and path != self.workspace
        )

    def _invocation(self, directory: Path, args: tuple[str, ...]) -> tuple[list[str], dict[str, str]]:
        command = [
            self._git_path, "-C", str(directory), "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false",
            "-c", "commit.gpgsign=false", "-c", "merge.autoStash=false",
            "-c", "user.name=Human Agent", "-c", "user.email=human-agent@localhost",
            "-c", "protocol.allow=never",
        ]
        env = {
            "PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
        }
        return [*command, *args], env

    def _git(
        self, directory: Path, *args: str, check: bool = True, index: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command, env = self._invocation(directory, args)
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        try:
            result = subprocess.run(
                command, env=env, capture_output=True, text=True, errors="surrogateescape",
                stdin=subprocess.DEVNULL, timeout=45, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorktreeError(f"Git 命令无法执行或超时（{args[0]}）。") from exc
        if check and result.returncode:
            raise WorktreeError(f"Git {args[0]} 失败。{result.stderr.strip()[:360]}")
        return result

    def is_git_repo(self) -> bool:
        result = self._git(self.workspace, "rev-parse", "--show-toplevel", check=False)
        return result.returncode == 0 and Path(result.stdout.strip()).resolve() == self.workspace

    def current_target(self) -> tuple[str, str]:
        if not self.is_git_repo():
            raise WorktreeError("写任务需要 Git 仓库根目录。请指定已有提交的仓库，或先初始化并提交基线。")
        branch = self._git(self.workspace, "symbolic-ref", "-q", "HEAD", check=False)
        tip = self._git(self.workspace, "rev-parse", "--verify", "HEAD", check=False)
        if branch.returncode or tip.returncode:
            raise WorktreeError("请先切换到有基线提交的本地目标分支。")
        return branch.stdout.strip(), tip.stdout.strip()

    def _commit(self, directory: Path, ref: str) -> str:
        return self._git(directory, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").stdout.strip()

    def _reject_external_git_commands(self, directory: Path) -> None:
        command_keys = r"^(filter\..*\.(clean|smudge|process)|merge\..*\.driver|include\.path|includeif\..*\.path)$"
        config = self._git(directory, "config", "--no-includes", "--name-only", "--get-regexp", command_keys, check=False)
        if config.returncode != 1:
            raise WorktreeError("仓库配置了外部 Git 过滤器、合并驱动或条件包含。请使用无外部 Git 命令的验收工作区。")

    def _exclude_root(self) -> None:
        exclude = Path(self._git(self.workspace, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").stdout.strip())
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = set(exclude.read_text(encoding="utf-8", errors="replace").splitlines()) if exclude.exists() else set()
        rules = [f"/{_ROOT}/", *(f"/{path}" for path in self._managed_paths)]
        missing = [rule for rule in rules if rule not in existing and "\n" not in rule]
        if missing:
            with exclude.open("a", encoding="utf-8") as stream:
                stream.write("\n" + "\n".join(missing) + "\n")

    def create_worktree(
        self, task_id: str, branch_name: str, base_ref: str | None = None, read_only: bool = False,
    ) -> WorktreeSpec:
        if not re.fullmatch(_COMPONENT, task_id) or not _BRANCH.fullmatch(branch_name):
            raise WorktreeError("工作树标识或分支名无效。")
        with self._lock:
            target, target_commit = self.current_target()
            self._reject_external_git_commands(self.workspace)
            base_commit = self._commit(self.workspace, base_ref or target_commit)
            self.root.mkdir(mode=0o700, exist_ok=True)
            path = self.root / task_id
            if self.root.resolve() != self.root or path.exists() or path.is_symlink():
                raise WorktreeError("任务工作树路径已存在或指向仓库之外。")
            self._exclude_root()
            self._git(self.workspace, "worktree", "add", "-b", branch_name, str(path), base_commit)
            return WorktreeSpec(task_id, branch_name, str(path), base_commit, read_only, target, target_commit)

    def _path(self, spec: WorktreeSpec) -> Path:
        path = self.root / spec.worktree_id
        if (
            not re.fullmatch(_COMPONENT, spec.worktree_id) or not _BRANCH.fullmatch(spec.branch_name)
            or str(path) != spec.worktree_path or path.resolve() != path
        ):
            raise WorktreeError("任务工作树信息无效。")
        branch = self._git(path, "symbolic-ref", "--short", "HEAD").stdout.strip()
        if branch != spec.branch_name:
            raise WorktreeError("任务工作树的分支已变更。")
        return path

    def summarize(self, spec: WorktreeSpec, base_ref: str, *, head_ref: str = "HEAD") -> tuple[str, list[str], str]:
        path = self._path(spec)
        base, head = self._commit(path, base_ref), self._commit(path, head_ref)
        common = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames")
        raw = self._git(path, *common, "--name-only", "-z", base, head, "--").stdout
        stat = self._git(path, *common, "--stat=100,70,20", base, head, "--").stdout
        return head, [name for name in raw.split("\0") if name], stat.strip()

    def inspect_changes(
        self, spec: WorktreeSpec, *, scope_paths: list[str] | None = None,
    ) -> tuple[str | None, list[str], str]:
        path = self._path(spec)
        if spec.read_only:
            return self._commit(path, "HEAD"), [], ""
        self._reject_external_git_commands(path)
        self._git(path, "add", "-A", "--")
        changes = self._git(path, "diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD", "--").stdout
        files = [name for name in changes.split("\0") if name]
        outside = [name for name in files if scope_paths and not any(scope_contains(p, name) for p in scope_paths)]
        if outside:
            raise WorktreeError(f"改动超出负责范围。{'、'.join(outside[:8])}")
        names = (path / name for name in files)
        if any(name.is_symlink() or (name.exists() and (not name.is_file() or name.stat().st_nlink != 1)) for name in names):
            raise WorktreeError("任务改动含符号链接、硬链接或嵌套仓库，已保留现场。")
        merge_head = self._git(path, "rev-parse", "--verify", "MERGE_HEAD", check=False)
        if files or merge_head.returncode == 0:
            if merge_head.returncode == 0:
                check = self._git(path, "diff", "--cached", "--check", check=False)
                if "leftover conflict marker" in check.stdout + check.stderr:
                    raise WorktreeError("集成提交仍含未处理的冲突标记。")
            self._git(path, "commit", "--no-verify", "-m", f"Human Agent: {spec.worktree_id}")
        return self.summarize(spec, spec.base_ref)

    def diff(self, spec: WorktreeSpec, base_ref: str, *, head_ref: str = "HEAD") -> str:
        path = self._path(spec)
        base, head = self._commit(path, base_ref), self._commit(path, head_ref)
        return self._git(path, "diff", "--no-ext-diff", "--no-textconv", base, head, "--").stdout

    @contextmanager
    def snapshot_commit(self, commit_sha: str) -> Iterator[Path]:
        with TemporaryDirectory(prefix="human-agent-verified-") as directory:
            path = Path(directory).resolve() / "tree"
            with self._lock:
                self._reject_external_git_commands(self.workspace)
                commit = self._commit(self.workspace, commit_sha)
                self._git(self.workspace, "worktree", "add", "--detach", str(path), commit)
            try:
                yield path
            finally:
                with self._lock:
                    self._git(self.workspace, "worktree", "remove", str(path))

    def integrate_branch(self, spec: WorktreeSpec, branch: str) -> list[str]:
        with self._lock:
            path = self._path(spec)
            self._reject_external_git_commands(path)
            tip = self._commit(path, branch)
            attempt = self._git(path, "merge", "--no-edit", tip, check=False)
            if not attempt.returncode:
                return []
            conflicts = self._git(path, "diff", "--name-only", "--diff-filter=U", "-z").stdout
            files = [name for name in conflicts.split("\0") if name]
            if not files:
                raise WorktreeError(f"临时集成失败。{attempt.stderr.strip()[:240]}")
            return files

    def merge_branches_into_integration(
        self, plan_id: str, branches: list[str], base_ref: str | None = None,
    ) -> tuple[WorktreeSpec, list[str]]:
        spec = self.create_worktree(f"{plan_id}-integration", f"ha/{plan_id}/integration", base_ref)
        for branch in branches:
            conflicts = self.integrate_branch(spec, branch)
            if conflicts:
                return spec, conflicts
        return spec, []

    def merge_to_main(
        self, branch_name: str, commit_message: str, *,
        expected_commit: str | None = None, expected_target: tuple[str, str] | None = None,
    ) -> bool:
        if not _BRANCH.fullmatch(branch_name):
            return False
        with self._lock:
            try:
                target = self.current_target()
                if expected_target is not None and target != expected_target:
                    return False
                tip = self._commit(self.workspace, f"refs/heads/{branch_name}")
                if expected_commit is not None and tip != expected_commit:
                    return False
                self._reject_external_git_commands(self.workspace)
                if self._git(self.workspace, "merge-base", "--is-ancestor", target[1], tip, check=False).returncode:
                    return False
                return self._fast_forward(target, tip, commit_message)
            except (OSError, subprocess.SubprocessError, WorktreeError):
                return False

    def _fast_forward(self, target: tuple[str, str], tip: str, message: str) -> bool:
        # Git's index lock excludes other checkouts while the prepared ref transaction
        # locks HEAD and its referent. Read-tree performs the checked-out file update.
        index_path = Path(self._git(self.workspace, "rev-parse", "--path-format=absolute", "--git-path", "index").stdout.strip())
        index_lock = index_path.with_name(index_path.name + ".lock")
        fd = os.open(index_lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with TemporaryDirectory(prefix="ha-merge-", dir=index_path.parent) as temp:
                scratch = Path(temp) / "index"
                shutil.copyfile(index_path, scratch)
                return self._apply_fast_forward(target, tip, message, scratch, index_path, index_lock, fd)
        finally:
            try:
                original, present = os.fstat(fd), index_lock.lstat()
                if (original.st_dev, original.st_ino) == (present.st_dev, present.st_ino):
                    index_lock.unlink()
            except FileNotFoundError:
                pass
            finally:
                os.close(fd)

    def _apply_fast_forward(
        self, target: tuple[str, str], tip: str, message: str, scratch: Path, index_path: Path,
        index_lock: Path, index_fd: int,
    ) -> bool:
        command, env = self._invocation(self.workspace, ("update-ref", "-m", message, "--stdin"))
        process = subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
        _, old = target
        changed = False
        committed = False
        try:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(f"start\nupdate HEAD {tip} {old}\nprepare\n".encode("ascii"))
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                response = b""
                while response.count(b"\n") < 2:
                    if not selector.select(4) or not (piece := os.read(process.stdout.fileno(), 256)):
                        return False
                    response += piece
            if response != b"start: ok\nprepare: ok\n" or self.current_target() != target:
                return False
            status = self._git(self.workspace, "status", "--porcelain=v1", "--untracked-files=all", index=scratch)
            if status.stdout or self._ignored_obstruction(old, tip, scratch):
                return False
            self._git(self.workspace, "read-tree", "-m", "-u", old, tip, index=scratch)
            changed = True
            with scratch.open("rb") as updated, os.fdopen(os.dup(index_fd), "wb") as locked:
                shutil.copyfileobj(updated, locked)
                locked.flush()
                os.fsync(locked.fileno())
            process.stdin.write(b"commit\n")
            output, _ = process.communicate(timeout=6)
            committed = process.returncode == 0 and output == b"commit: ok\n"
            if committed:
                os.replace(index_lock, index_path)
            return committed
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=6)
            if changed and not committed:
                if self.current_target() == (target[0], tip):
                    os.replace(index_lock, index_path)
                else:
                    self._git(self.workspace, "read-tree", "-m", "-u", tip, old, index=scratch, check=False)

    def _ignored_obstruction(self, old: str, tip: str, index: Path) -> bool:
        pending = self._git(self.workspace, "diff", "--no-ext-diff", "--name-only", "--no-renames", "-z",
                            old, tip, "--", index=index).stdout
        ignored = self._git(self.workspace, "ls-files", "--others", "--ignored", "--exclude-standard",
                            "--directory", "-z", index=index).stdout

        def normalize(paths: str) -> list[str]:
            return [unicodedata.normalize("NFC", path).casefold() for path in paths.split("\0") if path]

        local_paths = normalize(ignored)
        return any(scope_contains(path, local) or scope_contains(local, path)
                   for path in normalize(pending) for local in local_paths)

    def cleanup_worktree(self, spec: WorktreeSpec, delete_branch: bool = False) -> None:
        with self._lock:
            path = self._path(spec)
            self._git(self.workspace, "worktree", "remove", str(path))
            if delete_branch:
                self._git(self.workspace, "branch", "-d", spec.branch_name)
