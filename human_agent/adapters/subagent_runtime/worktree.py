"""Git-backed isolation. Only merge_to_main can update the operator's checkout."""

from __future__ import annotations

import os
import selectors
import shutil
import stat
import string
import subprocess
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from tempfile import TemporaryDirectory

from human_agent.contracts import WorktreeSpec, scope_contains
from human_agent.ports import WorktreeError, WorktreeManagerPort

from .command_sandbox import WorkspaceRollbackStore
from .snapshot_worktree import SnapshotWorktreeManager

_COMPONENT_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
_TASK_ID_CHARS = _COMPONENT_CHARS | frozenset(".")
_ROOT = ".human-agent-worktrees"


def _is_valid_component(value: str) -> bool:
    return 1 <= len(value) <= 96 and all(ch in _COMPONENT_CHARS for ch in value)


def _is_valid_branch(value: str) -> bool:
    parts = value.split("/")
    return len(parts) == 3 and parts[0] == "ha" and _is_valid_component(parts[1]) and _is_valid_component(parts[2])


def _is_valid_task_id(value: str) -> bool:
    return 1 <= len(value) <= 128 and all(ch in _TASK_ID_CHARS for ch in value)
_BOOTSTRAP_EXCLUDES = (
    "/.env", ".env.local", ".env.*.local", "/.envrc", "/.npmrc", "/.pypirc", "/.netrc",
    "/.venv/", "/venv/", "node_modules/", "__pycache__/", "*.py[cod]",
    ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", ".DS_Store", "*.tsbuildinfo",
)
_MAX_BOOTSTRAP_FILES = 10_000
_MAX_BOOTSTRAP_BYTES = 512 * 1024 * 1024


class WorktreeManager:
    def __init__(self, workspace: Path, managed_paths: Collection[Path] = ()) -> None:
        self.workspace = workspace.resolve()
        self.root = self.workspace / _ROOT
        self._lock = RLock()
        self._git_path = shutil.which("git") or "git"
        self._managed_paths = tuple(sorted({
            candidate.relative_to(self.workspace).as_posix()
            for path in managed_paths
            for candidate in (Path(os.path.abspath(self.workspace / path)), (self.workspace / path).resolve())
            if candidate.is_relative_to(self.workspace) and candidate != self.workspace
        }))

    def _reject_managed_changes(self, files: Collection[str]) -> None:
        managed = tuple(unicodedata.normalize("NFC", path).casefold() for path in self._managed_paths)
        for file in files:
            normalized = unicodedata.normalize("NFC", file).casefold()
            if any(scope_contains(path, normalized) for path in managed):
                raise WorktreeError("改动包含受保护的应用数据或专员操作手册。")

    def _invocation(
        self, directory: Path, args: tuple[str, ...], *, git_dir: Path | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        location = (
            [f"--git-dir={git_dir}", f"--work-tree={directory}"]
            if git_dir is not None else ["-C", str(directory)]
        )
        command = [
            self._git_path, *location, "-c", "core.hooksPath=/dev/null",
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
        self, directory: Path, *args: str, check: bool = True, index: Path | None = None, git_dir: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command, env = self._invocation(directory, args, git_dir=git_dir)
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

    def has_baseline(self) -> bool:
        if not self.is_git_repo():
            return False
        branch = self._git(self.workspace, "symbolic-ref", "-q", "HEAD", check=False)
        tip = self._git(self.workspace, "rev-parse", "--verify", "HEAD", check=False)
        return branch.returncode == 0 and tip.returncode == 0

    def current_target(self) -> tuple[str, str]:
        if not self.is_git_repo():
            raise WorktreeError("写任务需要 Git 仓库根目录。请指定已有提交的仓库，或先初始化并提交基线。")
        branch = self._git(self.workspace, "symbolic-ref", "-q", "HEAD", check=False)
        tip = self._git(self.workspace, "rev-parse", "--verify", "HEAD", check=False)
        if branch.returncode or tip.returncode:
            raise WorktreeError("请先切换到有基线提交的本地目标分支。")
        return branch.stdout.strip(), tip.stdout.strip()

    def _exclude_rules(self, *, include_defaults: bool = False) -> list[str]:
        base = [f"/{_ROOT}/", *(f"/{path}" for path in self._managed_paths)]
        if not include_defaults:
            return base
        return list(dict.fromkeys([*base, *_BOOTSTRAP_EXCLUDES]))

    def _scan_bootstrap_candidates(self, *, existing_repo: bool) -> tuple[int, list[str]]:
        with TemporaryDirectory(prefix="ha-git-probe-") as temp:
            probe_git = Path(temp).resolve() / "git"
            self._git(self.workspace, "init", "-q", "-b", "main", git_dir=probe_git)
            probe_exclude = probe_git / "info" / "exclude"
            probe_exclude.parent.mkdir(parents=True, exist_ok=True)
            lines: list[str] = []
            if existing_repo:
                current_exclude = Path(
                    self._git(self.workspace, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").stdout.strip()
                )
                if current_exclude.is_file():
                    lines.extend(current_exclude.read_text(encoding="utf-8", errors="replace").splitlines())
            lines.extend(self._exclude_rules(include_defaults=True))
            probe_exclude.write_text("\n".join(line for line in lines if "\n" not in line) + "\n", encoding="utf-8")
            others = self._git(
                self.workspace, "ls-files", "--others", "--exclude-standard", "-z", git_dir=probe_git,
            ).stdout.split("\0")
            cached = (
                self._git(self.workspace, "ls-files", "--cached", "-z").stdout.split("\0")
                if existing_repo else []
            )
        entries = sorted({item for item in [*others, *cached] if item})
        count = 0
        total_bytes = 0
        samples: list[str] = []
        checked_parents: set[Path] = set()
        for entry in entries:
            if entry.endswith("/"):
                raise WorktreeError(f"发现嵌套 Git 仓库（{entry.rstrip('/')}），请先移除或忽略后再初始化工作区基线。")
            rel = Path(entry)
            for parent in rel.parents:
                if parent == Path(".") or parent in checked_parents:
                    continue
                checked_parents.add(parent)
                if (self.workspace / parent / ".git").exists():
                    raise WorktreeError(f"发现嵌套 Git 仓库（{parent.as_posix()}），请先移除或忽略后再初始化工作区基线。")
            full = self.workspace / rel
            try:
                info = full.lstat()
            except FileNotFoundError:
                continue
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                raise WorktreeError(f"工作区包含非常规设备或管道文件（{entry}），无法自动建立 Git 基线。")
            count += 1
            if stat.S_ISREG(info.st_mode):
                total_bytes += info.st_size
            if count > _MAX_BOOTSTRAP_FILES or total_bytes > _MAX_BOOTSTRAP_BYTES:
                raise WorktreeError("当前目录文件过多或体积过大，请先补充 .gitignore 或指定具体项目根目录。")
            if len(samples) < 6:
                samples.append(entry)
        return count, samples

    def inspect_baseline_bootstrap(self) -> str | None:
        top = self._git(self.workspace, "rev-parse", "--show-toplevel", check=False)
        if top.returncode == 0:
            resolved_top = Path(top.stdout.strip()).resolve()
            if resolved_top != self.workspace:
                raise WorktreeError(f"当前工作区位于上层 Git 仓库（{resolved_top}）的子目录中，请将该仓库根目录设为工作区。")
            branch = self._git(self.workspace, "symbolic-ref", "-q", "HEAD", check=False)
            tip = self._git(self.workspace, "rev-parse", "--verify", "HEAD", check=False)
            if branch.returncode == 0 and tip.returncode == 0:
                return None
            if branch.returncode != 0:
                raise WorktreeError("请先切换到有基线提交的本地目标分支。")
            self._reject_external_git_commands(self.workspace)
            action = "建立 Git 初始基线提交"
            target_branch = branch.stdout.strip()
            existing_repo = True
        else:
            if (self.workspace / ".git").exists() or (self.workspace / ".git").is_symlink():
                raise WorktreeError("当前目录存在无法识别的 .git 元数据，请检查后再试。")
            action = "初始化 Git 仓库并建立初始基线提交"
            target_branch = "refs/heads/main"
            existing_repo = False
        count, samples = self._scan_bootstrap_candidates(existing_repo=existing_repo)
        scope_desc = (
            f"{count} 个项目文件（自动排除 .env、虚拟环境、依赖缓存与运行态目录）"
            if count else "空目录（将创建空基线提交）"
        )
        sample_suffix = "…" if count > len(samples) else ""
        sample_line = f"\n示例 {'、'.join(samples)}{sample_suffix}" if samples else ""
        return f"{action}\n目录 {self.workspace}\n分支 {target_branch}\n范围 {scope_desc}{sample_line}"

    def bootstrap_baseline(self) -> tuple[str, str]:
        with self._lock:
            if self.has_baseline():
                return self.current_target()
            proposal = self.inspect_baseline_bootstrap()
            if proposal is None:
                return self.current_target()
            if not self.is_git_repo():
                self._git(self.workspace, "init", "-b", "main")
            self._reject_external_git_commands(self.workspace)
            self._exclude_root(include_defaults=True)
            self._git(self.workspace, "add", "-A", "--")
            self._git(self.workspace, "commit", "--allow-empty", "--no-verify", "-m", "Human Agent: initial baseline")
            return self.current_target()

    def _commit(self, directory: Path, ref: str) -> str:
        return self._git(directory, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").stdout.strip()

    def _reject_external_git_commands(self, directory: Path) -> None:
        command_keys = r"^(filter\..*\.(clean|smudge|process)|merge\..*\.driver|include\.path|includeif\..*\.path)$"
        config = self._git(directory, "config", "--no-includes", "--name-only", "--get-regexp", command_keys, check=False)
        if config.returncode != 1:
            raise WorktreeError("仓库配置了外部 Git 过滤器、合并驱动或条件包含。请使用无外部 Git 命令的验收工作区。")

    def _exclude_root(self, *, include_defaults: bool = False) -> None:
        exclude = Path(self._git(self.workspace, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude").stdout.strip())
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = set(exclude.read_text(encoding="utf-8", errors="replace").splitlines()) if exclude.exists() else set()
        rules = self._exclude_rules(include_defaults=include_defaults)
        missing = [rule for rule in rules if rule not in existing and "\n" not in rule]
        if missing:
            with exclude.open("a", encoding="utf-8") as stream:
                stream.write("\n" + "\n".join(missing) + "\n")

    def create_worktree(
        self, task_id: str, branch_name: str, base_ref: str | None = None, read_only: bool = False,
    ) -> WorktreeSpec:
        if not _is_valid_component(task_id) or not _is_valid_branch(branch_name):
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
            not _is_valid_component(spec.worktree_id) or not _is_valid_branch(spec.branch_name)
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
        committed = self._git(path, "diff", "--no-renames", "--name-only", "-z", spec.base_ref, "HEAD", "--").stdout
        self._reject_managed_changes([*files, *(name for name in committed.split("\0") if name)])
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
        if not _is_valid_branch(branch_name):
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
                changes = self._git(
                    self.workspace, "diff", "--no-renames", "--name-only", "-z", target[1], tip, "--",
                ).stdout
                changed_files = [path for path in changes.split("\0") if path]
                self._reject_managed_changes(changed_files)
                task_id = commit_message.removeprefix("Human Agent: ").strip()
                if not _is_valid_task_id(task_id):
                    task_id = branch_name.split("/")[1]
                rollback_store = WorkspaceRollbackStore(self.workspace)
                for rel in changed_files:
                    rollback_store.capture_before(task_id, rel)
                ok = self._fast_forward(target, tip, commit_message)
                if ok:
                    for rel in changed_files:
                        rollback_store.capture_after(task_id, rel, git_before_sha=target[1], git_after_sha=tip)
                return ok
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
                if index_path.exists():
                    shutil.copyfile(index_path, scratch)
                else:
                    self._git(self.workspace, "read-tree", "HEAD", index=scratch)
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
            # A reverted local edit can have clean contents with a stale stat cache.
            self._git(self.workspace, "update-index", "--refresh", index=scratch)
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
                try:
                    process.communicate(input=b"abort\n", timeout=6)
                except subprocess.TimeoutExpired:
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


def build_worktree_manager(
    workspace: Path, managed_paths: Collection[Path] = (), *, backend: str = "auto",
) -> WorktreeManagerPort:
    if backend not in {"auto", "git", "snapshot"}:
        raise ValueError("HUMAN_AGENT_WORKTREE_BACKEND 请选择 auto、git 或 snapshot。")
    if backend == "git":
        return WorktreeManager(workspace, managed_paths)
    if backend == "auto" and shutil.which("git"):
        git = WorktreeManager(workspace, managed_paths)
        if git.is_git_repo():
            return git
    return SnapshotWorktreeManager(workspace, managed_paths)
