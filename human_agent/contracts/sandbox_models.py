"""Explicit workspace and multi-mount execution scope contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class MountSpec:
    """One additional directory or file allowlist mounted for a single task."""

    path: str
    mode: Literal["ro", "rw"] = "ro"
    alias: str = ""
    allowed_files: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionScope:
    """Resolved workspace root and explicit mounts shared across runtime, sandbox, and verification."""

    workspace_root: str
    mounts: tuple[MountSpec, ...] = ()
    allow_workspace_writes: bool = False
    is_external_workspace: bool = False
    source_display_path: str = ""
    allowed_files: tuple[str, ...] = ()
