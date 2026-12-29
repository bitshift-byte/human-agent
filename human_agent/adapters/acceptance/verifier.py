"""Read-only workspace boundary adapter for acceptance checks."""

from __future__ import annotations

from collections.abc import Collection
from hashlib import sha256
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceBoundaryError, WorkspaceFiles


class AcceptanceVerifier:
    """Provides bounded, read-only file access and SHA-256 verification."""

    def __init__(
        self,
        workspace: Path,
        protected_paths: Collection[Path] = (),
        *,
        artifacts_dir: Path | None = None,
    ) -> None:
        self.artifacts = WorkspaceFiles(artifacts_dir, (), write_roots=[]) if artifacts_dir else None
        self.files = WorkspaceFiles(workspace, protected_paths, write_roots=[])

    def read_bytes(self, path: str) -> bytes | None:
        if (
            not path
            or any(p in ("", ".", "..") for p in path.split("/"))
            or any(c in path for c in "\\:\0\n\r")
        ):
            return None
        try:
            files = self.files
            if path.startswith("app-artifacts/"):
                if not self.artifacts:
                    return None
                files, path = self.artifacts, path.removeprefix("app-artifacts/")
            with files.open_file(files.relative_path(path)) as stream:
                data = stream.read(1_048_577)
            return data if len(data) <= 1_048_576 else None
        except (OSError, WorkspaceBoundaryError):
            return None

    _read = read_bytes

    def digest(self, path: str) -> str:
        data = self.read_bytes(path)
        return sha256(data).hexdigest() if data is not None else ""

    def matches(self, path: str, digest: str) -> bool:
        return bool(digest) and self.digest(path) == digest
