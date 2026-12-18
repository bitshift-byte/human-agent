"""One in-memory draft per authorized task. Never re-open a file through a less restrictive writer."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceBoundaryError, WorkspaceFiles
from human_agent.contracts import VerifiedFile


def _read(files: WorkspaceFiles, path: Path) -> bytes | None:
    try:
        with files.open_file(path) as stream:
            data = stream.read(1_048_577)
        if len(data) > 1_048_576:
            raise WorkspaceBoundaryError("原文件过大，不能自动替换。")
        return data
    except FileNotFoundError:
        return None


def _version(data: bytes | None) -> str:
    return "absent" if data is None else hashlib.sha256(data).hexdigest()


@dataclass(slots=True)
class Draft:
    spec: dict
    root: Path
    text: str | None = None
    writer: WorkspaceFiles | None = None

    def put(self, writer: WorkspaceFiles, path: Path, text: str):
        if (writer.root != self.root or path.as_posix() != self.spec["artifact"]
                or len(text.encode()) > 65536):
            raise WorkspaceBoundaryError("只允许在当前步骤暂存指定的小型文本文件。")
        if self.text is not None:
            raise WorkspaceBoundaryError("本次内容已经暂存，不接受重复写入。")
        self.writer, self.text = writer, text

    def __call__(self) -> VerifiedFile | None:
        if self.text is None:
            return None
        return VerifiedFile(self.spec["artifact"], _version(self.text.encode()), tuple(self.text.splitlines()))


active_draft: ContextVar[Draft | None] = ContextVar("active_draft", default=None)


class StagedDelivery:
    def __init__(self, root: Path, protected_paths=()):
        self.files = WorkspaceFiles(root, protected_paths)

    def pin(self, spec: dict) -> None:
        path = self.files.relative_path(spec["artifact"])
        if path.as_posix() != spec["artifact"]:
            raise ValueError("请使用工作区相对路径。")
        spec["previous"] = _version(_read(self.files, path))

    @contextmanager
    def scope(self, spec: dict):
        token = active_draft.set(Draft(spec, self.files.root))
        try:
            yield
        finally:
            active_draft.reset(token)

    def candidate(self, receipt: Draft) -> str:
        if (not isinstance(receipt, Draft) or not receipt.writer or receipt.text is None
                or receipt.root != self.files.root):
            raise ValueError("没有可信的临时写入回执。")
        return receipt.text

    def publish(self, receipt: Draft, text: str):
        self.candidate(receipt)
        files = receipt.writer
        path = files.relative_path(receipt.spec["artifact"])
        before = _read(files, path)
        if _version(before) != receipt.spec["previous"]:
            raise WorkspaceBoundaryError("文件已有变化。已保留当前版本，请查看差异或另存。")
        data = text.encode()
        if len(data) > 65536:
            raise WorkspaceBoundaryError("自动修订超出文本限制。")
        files.replace_file(path, data, expected=before)
        digest = _version(data)

        def verify_written():
            try:
                written = _read(files, path)
                if written is not None and _version(written) == digest:
                    return VerifiedFile(path.as_posix(), digest, tuple(written.decode().splitlines()))
            except (OSError, UnicodeError, ValueError):
                return None
            return None
        return verify_written
