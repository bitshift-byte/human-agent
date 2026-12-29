"""Content-addressed directory worktrees for projects without a Git executable."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import stat
import string
import sys
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock

from human_agent.contracts import WorktreeSpec, scope_contains
from human_agent.ports import WorktreeError

from .command_sandbox import WorkspaceBoundaryError, WorkspaceFiles, WorkspaceRollbackStore

_COMPONENT_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
_TASK_ID_CHARS = _COMPONENT_CHARS | frozenset(".")
_HEX_LOWER = frozenset("0123456789abcdef")
_TARGET = "snapshot:workspace"
Entry = tuple[str, int]
Tree = dict[str, Entry]


def _is_valid_component(value: str) -> bool:
    return 1 <= len(value) <= 96 and all(ch in _COMPONENT_CHARS for ch in value)


def _is_valid_branch(value: str) -> bool:
    parts = value.split("/")
    return len(parts) == 3 and parts[0] == "ha" and _is_valid_component(parts[1]) and _is_valid_component(parts[2])


def _is_valid_hash(value: str) -> bool:
    return len(value) == 64 and all(ch in _HEX_LOWER for ch in value)


def _is_valid_task_id(value: str) -> bool:
    return 1 <= len(value) <= 128 and all(ch in _TASK_ID_CHARS for ch in value)


def _has_conflict_markers(content: bytes) -> bool:
    for line in content.split(b"\n"):
        if (
            line.startswith(b"<<<<<<< ")
            or line.startswith(b">>>>>>> ")
            or line in (b"=======", b"=======\r")
        ):
            return True
    return False


@dataclass
class _Checkout:
    spec: WorktreeSpec
    head: str
    merge_parent: str | None = None
    conflicts: tuple[str, ...] = ()


def _changed(before: Tree, after: Tree) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def _validate_tree(tree: Tree) -> None:
    names: dict[str, str] = {}
    for name in tree:
        parents = [path.as_posix() for path in PurePosixPath(name).parents if path.parts]
        if any(parent in tree for parent in parents):
            raise WorktreeError("相同路径同时被用作文件和目录。")
        for entry in [name, *parents]:
            normalized = unicodedata.normalize("NFC", entry).casefold()
            if names.setdefault(normalized, entry) != entry:
                raise WorktreeError("快照包含仅大小写或 Unicode 形式不同的路径。")


def _write_atomic(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _application_state() -> Path:
    if sys.platform == "darwin":
        parent = Path.home() / "Library" / "Caches" / "HumanAgent"
    elif os.name == "nt":
        parent = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "HumanAgent"
    else:
        parent = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "human-agent"
    # Resolve standard OS aliases, but preserve the final entry so symlinks are rejected.
    return parent.resolve() / "worktree-snapshots"


def _clone_file(source: Path, destination: Path) -> bool:
    if sys.platform != "darwin":
        return False
    from ctypes import CDLL, c_char_p, c_int
    clonefile = getattr(CDLL(None), "clonefile", None)
    if clonefile is None:
        return False
    clonefile.argtypes = (c_char_p, c_char_p, c_int)
    clonefile.restype = c_int
    return clonefile(os.fsencode(source), os.fsencode(destination), 0) == 0


class SnapshotWorktreeManager:
    """Pins immutable file contents and promotes the reviewed revision through the existing approval port."""

    def __init__(
        self, workspace: Path, managed_paths: Collection[Path] = (), *, state_dir: Path | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self._default_state = state_dir is None
        self._state_base = _application_state()
        configured = Path(os.path.abspath(state_dir)) if state_dir else None
        key = hashlib.sha256(os.fsencode(self.workspace)).hexdigest()
        self.root = configured.parent.resolve() / configured.name if configured else self._state_base / key
        if self.root.is_relative_to(self.workspace):
            raise WorktreeError("快照状态必须存放在项目目录外。")
        protected = (*managed_paths, self.root, self.workspace / ".human-agent",
                     self.workspace / ".human-agent-workspace.lock", self.workspace / "data" / "logs",
                     self.workspace / "data" / "artifacts")
        self._managed = [path.relative_to(self.workspace) for item in protected
                         if (path := (self.workspace / item).resolve()).is_relative_to(self.workspace)
                         and path != self.workspace]
        self._files = WorkspaceFiles(self.workspace, self._managed)
        self._lock = RLock()

    def _directory(self, name: str) -> Path:
        path = self.root / name
        if path.resolve() != path:
            raise WorktreeError("快照状态目录不能指向符号链接。")
        if self._default_state:
            self._state_base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._default_state and os.name == "posix":
            for directory in (self._state_base, self.root):
                meta = directory.lstat()
                if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                    raise WorktreeError("快照状态目录需要当前用户独占权限。")
        path.mkdir(mode=0o700, exist_ok=True)
        return path

    def _store_bytes(self, bucket: str, raw: bytes) -> str:
        key = hashlib.sha256(raw).hexdigest()
        destination = self._directory(bucket) / key
        if not destination.is_file():
            _write_atomic(destination, raw)
        return key

    def _object(self, bucket: str, key: str) -> Path:
        if not _is_valid_hash(key):
            raise WorktreeError("快照版本标识无效。")
        path = self._directory(bucket) / key
        if not path.is_file() or path.is_symlink():
            raise WorktreeError("找不到指定的快照版本。")
        return path

    def _read_object(self, bucket: str, key: str) -> bytes:
        raw = self._object(bucket, key).read_bytes()
        if hashlib.sha256(raw).hexdigest() != key:
            raise WorktreeError("快照内容与已记录的摘要不一致。")
        return raw

    def _revision(self, tree: Tree, parents: tuple[str, ...] = ()) -> str:
        payload = json.dumps({"tree": tree, "parents": parents}, sort_keys=True, separators=(",", ":")).encode()
        return self._store_bytes("revisions", payload)

    def _read_revision(self, ref: str) -> tuple[Tree, list[str]]:
        payload = json.loads(self._read_object("revisions", ref))
        return {name: tuple(entry) for name, entry in payload["tree"].items()}, payload["parents"]

    def _capture(self, files: WorkspaceFiles) -> Tree:
        try:
            with files.snapshot(preserve_mode=True) as snapshot:
                entries: Tree = {}
                for path in sorted(snapshot.rglob("*")):
                    if path.is_file():
                        name = path.relative_to(snapshot).as_posix()
                        entries[name] = self._store_bytes("blobs", path.read_bytes()), stat.S_IMODE(path.stat().st_mode)
                _validate_tree(entries)
                return entries
        except (OSError, WorkspaceBoundaryError) as exc:
            raise WorktreeError(f"无法读取工作区快照。{exc}") from exc

    def _materialize(self, tree: Tree, root: Path) -> None:
        root.mkdir(mode=0o700, parents=True)
        files = WorkspaceFiles(root, self._managed)
        for name, (blob, mode) in tree.items():
            relative = files.relative_path(name)
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            source = self._object("blobs", blob)
            if not _clone_file(source, path):
                shutil.copyfile(source, path)
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != blob:
                    raise WorktreeError("快照文件复制后与已记录的摘要不一致。")
            path.chmod(mode)

    def is_git_repo(self) -> bool:
        return (self.workspace / ".git").exists()

    def has_baseline(self) -> bool:
        return self.workspace.is_dir()

    def inspect_baseline_bootstrap(self) -> str | None:
        if not self.has_baseline():
            raise WorktreeError("请选择可读取的工作区目录。")
        return None

    def bootstrap_baseline(self) -> tuple[str, str]:
        return self.current_target()

    def current_target(self) -> tuple[str, str]:
        with self._lock:
            self._recover_interrupted_write()
            return _TARGET, self._revision(self._capture(self._files))

    def _read_checkout(self, task_id: str) -> _Checkout:
        if not _is_valid_component(task_id):
            raise WorktreeError("任务工作树标识无效。")
        folder = self._directory("tasks") / task_id
        if folder.resolve() != folder:
            raise WorktreeError("任务工作树位置发生变化。")
        path = folder / "checkout.json"
        if not path.is_file() or path.is_symlink():
            raise WorktreeError("找不到指定的任务快照。")
        saved = json.loads(path.read_bytes())
        return _Checkout(WorktreeSpec(**saved["spec"]), saved["head"], saved["merge_parent"], tuple(saved["conflicts"]))

    def _save_checkout(self, checkout: _Checkout) -> None:
        path = self._directory("tasks") / checkout.spec.worktree_id / "checkout.json"
        _write_atomic(path, json.dumps(asdict(checkout), ensure_ascii=False).encode("utf-8"))

    def _checkout(self, spec: WorktreeSpec) -> _Checkout:
        saved = self._read_checkout(spec.worktree_id)
        path = self._directory("tasks") / spec.worktree_id / "tree"
        if saved.spec != spec or str(path) != spec.worktree_path or path.resolve() != path or not path.is_dir():
            raise WorktreeError("任务工作树与原有工单不一致。")
        return saved

    def _branch(self, name: str) -> _Checkout:
        if not _is_valid_branch(name):
            raise WorktreeError("任务分支标识无效。")
        for folder in self._directory("tasks").iterdir():
            if not _is_valid_component(folder.name) or not (folder / "checkout.json").is_file():
                continue
            checkout = self._read_checkout(folder.name)
            if checkout.spec.branch_name == name:
                return checkout
        raise WorktreeError("找不到指定的任务分支。")

    def _resolve(self, ref: str) -> str:
        return self._branch(ref).head if _is_valid_branch(ref) else ref

    def create_worktree(
        self, task_id: str, branch_name: str, base_ref: str | None = None, read_only: bool = False,
    ) -> WorktreeSpec:
        if not _is_valid_component(task_id) or not _is_valid_branch(branch_name):
            raise WorktreeError("工作树标识或分支名无效。")
        with self._lock:
            base = self._resolve(base_ref) if base_ref else self.current_target()[1]
            tree, _ = self._read_revision(base)
            target = self._common_base(base, base, root=True)
            folder = self._directory("tasks") / task_id
            folder.mkdir(mode=0o700)
            path = folder / "tree"
            spec = WorktreeSpec(task_id, branch_name, str(path), base, read_only, _TARGET, target)
            try:
                self._materialize(tree, path)
                self._save_checkout(_Checkout(spec, base))
            except BaseException:
                shutil.rmtree(folder)
                raise
            return spec

    def summarize(self, spec: WorktreeSpec, base_ref: str, *, head_ref: str = "HEAD") -> tuple[str, list[str], str]:
        with self._lock:
            checkout = self._checkout(spec)
            if head_ref == "HEAD" and checkout.conflicts:
                raise WorktreeError("集成快照仍有未解决冲突。")
            head = checkout.head if head_ref == "HEAD" else self._resolve(head_ref)
            before, _ = self._read_revision(self._resolve(base_ref))
            after, _ = self._read_revision(head)
            files = _changed(before, after)
            return head, files, f"{len(files)} 个文件有变更"

    def diff(self, spec: WorktreeSpec, base_ref: str, *, head_ref: str = "HEAD") -> str:
        with self._lock:
            head, names, _ = self.summarize(spec, base_ref, head_ref=head_ref)
            before, _ = self._read_revision(self._resolve(base_ref))
            after, _ = self._read_revision(head)
            chunks: list[str] = []
            for name in names:
                old, new = before.get(name), after.get(name)
                a, b = self._content(old) or b"", self._content(new) or b""
                try:
                    if b"\0" in a or b"\0" in b:
                        raise ValueError("binary")
                    old_lines, new_lines = a.decode("utf-8").splitlines(True), b.decode("utf-8").splitlines(True)
                except (ValueError, UnicodeError):
                    chunks.append(f"Binary files a/{name} and b/{name} differ\n")
                    continue
                origin, dest = (f"a/{name}" if old else "/dev/null"), (f"b/{name}" if new else "/dev/null")
                if old and new and old[1] != new[1]:
                    chunks.append(f"diff --git a/{name} b/{name}\nold mode {old[1]:06o}\nnew mode {new[1]:06o}\n")
                if a == b and (old is None or new is None):
                    chunks.append(f"--- {origin}\n+++ {dest}\n")
                for line in difflib.unified_diff(old_lines, new_lines, fromfile=origin, tofile=dest):
                    chunks.append(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n")
            return "".join(chunks)

    def _content(self, entry: Entry | None) -> bytes | None:
        return self._read_object("blobs", entry[0]) if entry else None

    def _read_file(self, files: WorkspaceFiles, name: str) -> bytes | None:
        try:
            with files.open_file(files.relative_path(name)) as stream:
                return stream.read()
        except FileNotFoundError:
            return None

    def inspect_changes(
        self, spec: WorktreeSpec, *, scope_paths: list[str] | None = None,
    ) -> tuple[str | None, list[str], str]:
        with self._lock:
            checkout = self._checkout(spec)
            if spec.read_only:
                return checkout.head, [], ""
            files = WorkspaceFiles(Path(spec.worktree_path), self._managed)
            before, _ = self._read_revision(checkout.head)
            after = self._capture(files)
            names = _changed(before, after)
            outside = [name for name in names if scope_paths and not any(scope_contains(p, name) for p in scope_paths)]
            if outside:
                raise WorktreeError(f"改动超出负责范围。{'、'.join(outside[:8])}")
            for name in names:
                if name not in after and self._read_file(files, name) is not None:
                    raise WorktreeError("工作树读取期间有变化，请重新验收。")
            for name in checkout.conflicts:
                if _has_conflict_markers(self._content(after.get(name)) or b""):
                    raise WorktreeError(f"集成快照仍含未处理的冲突标记。{name}")
            if names or checkout.merge_parent:
                parents = (checkout.head, checkout.merge_parent) if checkout.merge_parent else (checkout.head,)
                self._save_checkout(_Checkout(spec, self._revision(after, parents)))
            return self.summarize(spec, spec.base_ref)

    @contextmanager
    def snapshot_commit(self, commit_sha: str) -> Iterator[Path]:
        with TemporaryDirectory(prefix="human-agent-verified-") as temp:
            path = Path(temp).resolve() / "tree"
            with self._lock:
                tree, _ = self._read_revision(self._resolve(commit_sha))
                self._materialize(tree, path)
            yield path

    def _ancestry(self, head: str) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        pending = [head]
        while pending:
            ref = pending.pop()
            if ref not in found:
                _, parents = self._read_revision(ref)
                found[ref] = parents
                pending.extend(parents)
        return found

    def _common_base(self, left: str, right: str, *, root: bool = False) -> str:
        first = self._ancestry(left)
        if root:
            candidates = {ref for ref, parents in first.items() if not parents}
        else:
            shared = first.keys() & self._ancestry(right).keys()
            candidates = shared - {parent for ref in shared for parent in first[ref]}
        if len(candidates) != 1:
            raise WorktreeError("无法确定唯一的共同快照基线。")
        return next(iter(candidates))

    @staticmethod
    def _conflict_markers(name: str, local: bytes, incoming: bytes) -> bytes:
        try:
            local.decode("utf-8")
            incoming.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorktreeError(f"无法自动集成二进制冲突文件。{name}") from exc
        if b"\0" in local or b"\0" in incoming:
            raise WorktreeError(f"无法自动集成二进制冲突文件。{name}")
        return "<<<<<<< 当前步骤\n".encode() + local.rstrip(b"\n") + b"\n=======\n" + (
            incoming.rstrip(b"\n") + "\n>>>>>>> 待集成步骤\n".encode()
        )

    def integrate_branch(self, spec: WorktreeSpec, branch: str) -> list[str]:
        with self._lock:
            checkout = self._checkout(spec)
            if spec.read_only or checkout.conflicts:
                raise WorktreeError("工作树只读或仍有未解决冲突。")
            left, right = checkout.head, self._resolve(branch)
            base = self._common_base(left, right)
            original, _ = self._read_revision(base)
            local, _ = self._read_revision(left)
            incoming, _ = self._read_revision(right)
            files = WorkspaceFiles(Path(spec.worktree_path), self._managed)
            if self._capture(files) != local:
                raise WorktreeError("集成工作树已有尚未记录的改动。")
            if right == base:
                return []
            merged = dict(local)
            conflict_entries: dict[str, Entry] = {}
            for name in _changed(original, incoming):
                ours, theirs = local.get(name), incoming.get(name)
                if ours == theirs:
                    continue
                if ours != original.get(name):
                    marker = self._conflict_markers(name, self._content(ours) or b"", self._content(theirs) or b"")
                    conflict_entries[name] = self._store_bytes("blobs", marker), (ours or theirs)[1]
                elif theirs is None:
                    merged.pop(name, None)
                else:
                    merged[name] = theirs
            self._apply(files, local, {**merged, **conflict_entries})
            if conflict_entries:
                self._save_checkout(_Checkout(spec, left, right, tuple(sorted(conflict_entries))))
            else:
                head = right if left == base else self._revision(merged, (left, right))
                self._save_checkout(_Checkout(spec, head))
            return sorted(conflict_entries)

    def merge_branches_into_integration(
        self, plan_id: str, branches: list[str], base_ref: str | None = None,
    ) -> tuple[WorktreeSpec, list[str]]:
        spec = self.create_worktree(f"{plan_id}-integration", f"ha/{plan_id}/integration", base_ref)
        for branch in branches:
            if conflicts := self.integrate_branch(spec, branch):
                return spec, conflicts
        return spec, []

    def _apply(self, files: WorkspaceFiles, before: Tree, after: Tree) -> None:
        _validate_tree(after)
        names = _changed(before, after)
        for name in names:
            if self._read_file(files, name) != self._content(before.get(name)):
                raise WorktreeError(f"文件已发生变化。{name}")
        applied = []
        try:
            for name in names:
                old, new = before.get(name), after.get(name)
                files.replace_file(files.relative_path(name), self._content(new), expected=self._content(old),
                                   mode=new[1] if new else None)
                applied.append(name)
        except (OSError, WorkspaceBoundaryError):
            for name in reversed(applied):
                old, new = before.get(name), after.get(name)
                files.replace_file(files.relative_path(name), self._content(old), expected=self._content(new),
                                   mode=old[1] if old else None)
            raise

    def _recover_interrupted_write(self) -> None:
        journal = self.root / "promotion.json"
        if not journal.is_file():
            return
        if journal.is_symlink():
            raise WorktreeError("写回记录位置无效。")
        old_ref, new_ref = json.loads(journal.read_bytes())
        original, _ = self._read_revision(old_ref)
        desired, _ = self._read_revision(new_ref)
        actual = dict(original)
        for name in _changed(original, desired):
            current = self._read_file(self._files, name)
            if current == self._content(desired.get(name)):
                if name not in desired:
                    actual.pop(name, None)
                else:
                    actual[name] = desired[name]
            elif current != self._content(original.get(name)):
                raise WorktreeError(f"上次写回中断，且文件已由其他程序修改。请核对 {name}。")
        self._apply(self._files, actual, original)
        journal.unlink()

    def merge_to_main(
        self, branch_name: str, commit_message: str, *, expected_commit: str, expected_target: tuple[str, str],
    ) -> bool:
        with self._lock:
            journal = self.root / "promotion.json"
            try:
                checkout = self._branch(branch_name)
                if checkout.spec.read_only or checkout.conflicts or checkout.head != expected_commit:
                    return False
                if self.current_target() != expected_target or expected_target[1] not in self._ancestry(checkout.head):
                    return False
                before, _ = self._read_revision(expected_target[1])
                after, _ = self._read_revision(expected_commit)
                changed_names = _changed(before, after)
                # Validate pinned blobs before persisting the rollback intent.
                for name in changed_names:
                    self._content(before.get(name))
                    self._content(after.get(name))
                task_id = commit_message.removeprefix("Human Agent: ").strip()
                if not _is_valid_task_id(task_id):
                    task_id = checkout.spec.worktree_id
                rollback_store = WorkspaceRollbackStore(self.workspace)
                for name in changed_names:
                    rollback_store.capture_before(task_id, name)
                _write_atomic(journal, json.dumps([expected_target[1], expected_commit]).encode())
                self._apply(self._files, before, after)
                journal.unlink()
                for name in changed_names:
                    rollback_store.capture_after(task_id, name)
                return True
            except (OSError, WorktreeError, WorkspaceBoundaryError):
                with suppress(OSError, WorktreeError, WorkspaceBoundaryError):
                    self._recover_interrupted_write()
                return False

    def cleanup_worktree(self, spec: WorktreeSpec, delete_branch: bool = False) -> None:
        with self._lock:
            self._checkout(spec)
            path = Path(spec.worktree_path)
            shutil.rmtree(path.parent if delete_branch else path)
