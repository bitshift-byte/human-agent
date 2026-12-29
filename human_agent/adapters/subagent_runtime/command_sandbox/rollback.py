"""Task-level atomic workspace operation rollback backed by content-addressed CoW blobs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import string
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any
from uuid import uuid4

from human_agent.contracts import utc_now_iso

from .workspace import WorkspaceBoundaryError, WorkspaceFiles, clone_fd_cow

_TASK_ID_CHARS = frozenset(string.ascii_letters + string.digits + "._-")
_HEX_LOWER = frozenset("0123456789abcdef")
_STATE_LOCK = RLock()


def _is_valid_task_id(value: str) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 128 and all(ch in _TASK_ID_CHARS for ch in value)


def _is_valid_sha256(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in _HEX_LOWER for ch in value)


class RollbackConflictError(RuntimeError):
    """One or more files changed after the task completed; force=True is required to overwrite."""

    def __init__(self, message: str, conflicts: list[str]) -> None:
        super().__init__(message)
        self.conflicts = conflicts


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    with NamedTemporaryFile(dir=path.parent, prefix=".rollback-", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(raw)
            tmp.flush()
            tmp.close()
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)


def _hash_stream(stream) -> str:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _ordinary_regular(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise WorkspaceBoundaryError("回滚仅支持常规文件。")
    return info


class WorkspaceRollbackStore:
    """Persists pre/post task file checkpoints under `.human-agent/rollbacks/` for atomic rollback."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace = workspace_root.resolve()
        self._files = WorkspaceFiles(self.workspace)
        git_dir = self.workspace / ".git"
        if git_dir.is_dir():
            self._root = git_dir / "human-agent-rollbacks"
        else:
            self._root = self.workspace / ".human-agent" / "rollbacks"
        self._blobs = self._root / "blobs"
        self._tasks = self._root / "tasks"

    def _manifest_path(self, task_id: str) -> Path:
        if not _is_valid_task_id(task_id):
            raise ValueError("无效的任务编号。")
        return self._tasks / f"{task_id}.json"

    def _load_manifest(self, task_id: str) -> dict[str, Any] | None:
        path = self._manifest_path(task_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _save_manifest(self, task_id: str, manifest: dict[str, Any]) -> None:
        _write_json_atomic(self._manifest_path(task_id), manifest)

    def _rel_key(self, rel_path: Path | str) -> Path:
        value = rel_path.as_posix() if isinstance(rel_path, Path) else str(rel_path)
        relative = self._files.relative_path(value)
        if not relative.parts:
            raise WorkspaceBoundaryError("无效的工作区文件路径。")
        return relative

    def _store_blob(self, target: Path) -> tuple[str, int]:
        self._blobs.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("rb") as source:
            info = os.fstat(source.fileno())
            digest = _hash_stream(source)
            blob_path = self._blobs / digest
            if not blob_path.is_file():
                tmp_path = self._blobs / f".tmp-{uuid4().hex}"
                try:
                    source.seek(0)
                    if not clone_fd_cow(source.fileno(), tmp_path):
                        with tmp_path.open("wb") as dest:
                            shutil.copyfileobj(source, dest, length=1024 * 1024)
                    tmp_path.chmod(0o400)
                    os.replace(tmp_path, blob_path)
                finally:
                    tmp_path.unlink(missing_ok=True)
            return digest, stat.S_IMODE(info.st_mode)

    def _current_state(self, relative: Path) -> tuple[bool, str | None]:
        target = self.workspace / relative
        info = _ordinary_regular(target)
        if info is None:
            return False, None
        with target.open("rb") as stream:
            return True, _hash_stream(stream)

    def capture_before(self, task_id: str, rel_path: Path | str) -> None:
        relative = self._rel_key(rel_path)
        key = relative.as_posix()
        with _STATE_LOCK:
            manifest = self._load_manifest(task_id) or {
                "task_id": task_id,
                "created_at": utc_now_iso(),
                "rolled_back_at": None,
                "git_before_sha": None,
                "git_after_sha": None,
                "entries": {},
            }
            entries = manifest.setdefault("entries", {})
            if key in entries:
                return
            target = self.workspace / relative
            info = _ordinary_regular(target)
            if info is None:
                entries[key] = {
                    "existed": False,
                    "before_sha256": None,
                    "before_mode": None,
                    "after_existed": None,
                    "after_sha256": None,
                }
            else:
                digest, mode = self._store_blob(target)
                entries[key] = {
                    "existed": True,
                    "before_sha256": digest,
                    "before_mode": mode,
                    "after_existed": None,
                    "after_sha256": None,
                }
            self._save_manifest(task_id, manifest)

    def capture_after(
        self,
        task_id: str,
        rel_path: Path | str,
        *,
        git_before_sha: str | None = None,
        git_after_sha: str | None = None,
    ) -> None:
        relative = self._rel_key(rel_path)
        key = relative.as_posix()
        with _STATE_LOCK:
            manifest = self._load_manifest(task_id)
            if manifest is None:
                return
            entries = manifest.setdefault("entries", {})
            entry = entries.get(key)
            if entry is None:
                return
            after_existed, after_sha = self._current_state(relative)
            if not entry.get("existed") and not after_existed:
                entries.pop(key, None)
            else:
                entry["after_existed"] = after_existed
                entry["after_sha256"] = after_sha
            if git_before_sha:
                manifest["git_before_sha"] = git_before_sha
            if git_after_sha:
                manifest["git_after_sha"] = git_after_sha
            self._save_manifest(task_id, manifest)

    def summary(self, task_id: str) -> dict[str, Any] | None:
        manifest = self._load_manifest(task_id)
        if not manifest:
            return None
        entries = manifest.get("entries") or {}
        files = sorted(
            name for name, item in entries.items()
            if item.get("existed") or item.get("after_existed")
        )
        rolled_back_at = manifest.get("rolled_back_at")
        if not files and not rolled_back_at:
            return None
        return {
            "available": bool(not rolled_back_at and files),
            "rolled_back": bool(rolled_back_at),
            "rolled_back_at": rolled_back_at,
            "files": files,
        }

    def _restore_blob(self, sha256: str, destination: Path, mode: int | None) -> None:
        if not _is_valid_sha256(sha256):
            raise ValueError("回滚备份校验值无效。")
        blob_path = self._blobs / sha256
        if not blob_path.is_file() or blob_path.is_symlink():
            raise FileNotFoundError(f"缺少回滚备份内容：{sha256[:12]}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = destination.parent / f".human-agent-rollback-{uuid4().hex}"
        try:
            with blob_path.open("rb") as source:
                if _hash_stream(source) != sha256:
                    raise ValueError("回滚备份内容校验失败。")
                source.seek(0)
                if not clone_fd_cow(source.fileno(), tmp_path):
                    with tmp_path.open("wb") as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
            tmp_path.chmod(mode if mode is not None else 0o644)
            os.replace(tmp_path, destination)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _prune_empty_parents(self, path: Path) -> None:
        current = path.parent
        while current != self.workspace and current.is_relative_to(self.workspace):
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent

    def _rewind_git_head_if_matching(self, git_before_sha: str | None, git_after_sha: str | None) -> bool:
        if not git_before_sha or not git_after_sha or not (self.workspace / ".git").exists():
            return False
        git = shutil.which("git")
        if not git:
            return False
        head = subprocess.run(
            [git, "rev-parse", "HEAD"], cwd=self.workspace, capture_output=True, text=True, check=False,
        )
        if head.returncode != 0 or head.stdout.strip() != git_after_sha:
            return False
        reset = subprocess.run(
            [git, "reset", "--mixed", git_before_sha], cwd=self.workspace, capture_output=True, text=True, check=False,
        )
        return reset.returncode == 0

    def rollback_task(self, task_id: str, *, force: bool = False) -> dict[str, Any]:
        with _STATE_LOCK:
            manifest = self._load_manifest(task_id)
            if manifest is None:
                raise FileNotFoundError("找不到该任务的回滚记录。")
            if manifest.get("rolled_back_at"):
                return {
                    "ok": True,
                    "already_rolled_back": True,
                    "task_id": task_id,
                    "restored": [],
                    "deleted": [],
                    "rolled_back_at": manifest["rolled_back_at"],
                    "rollback": self.summary(task_id),
                }
            entries: dict[str, dict[str, Any]] = manifest.get("entries") or {}
            conflicts: list[str] = []
            if not force:
                for key, item in sorted(entries.items()):
                    after_existed = item.get("after_existed")
                    after_sha = item.get("after_sha256")
                    if after_existed is None:
                        continue
                    cur_existed, cur_sha = self._current_state(self._rel_key(key))
                    if cur_existed != after_existed or (after_existed and cur_sha != after_sha):
                        conflicts.append(key)
            if conflicts:
                raise RollbackConflictError("部分文件在任务结束后被手动修改，无法安全回滚。", conflicts)

            restored: list[str] = []
            deleted: list[str] = []
            for key, item in sorted(entries.items()):
                relative = self._rel_key(key)
                target = self.workspace / relative
                if item.get("existed"):
                    self._restore_blob(str(item["before_sha256"]), target, item.get("before_mode"))
                    restored.append(key)
                else:
                    if target.exists() or target.is_symlink():
                        target.unlink()
                    self._prune_empty_parents(target)
                    deleted.append(key)

            git_rewound = self._rewind_git_head_if_matching(
                manifest.get("git_before_sha"), manifest.get("git_after_sha"),
            )
            rolled_back_at = utc_now_iso()
            manifest["rolled_back_at"] = rolled_back_at
            self._save_manifest(task_id, manifest)
            return {
                "ok": True,
                "already_rolled_back": False,
                "task_id": task_id,
                "restored": restored,
                "deleted": deleted,
                "git_rewound": git_rewound,
                "rolled_back_at": rolled_back_at,
                "rollback": self.summary(task_id),
            }
