"""Read pinned reference excerpts through the normal workspace boundary."""

from __future__ import annotations

import logging
from collections.abc import Collection
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceFiles

logger = logging.getLogger(__name__)


def render_pinned_references(
    workspace: Path, paths: Collection[str], protected_paths: Collection[Path] = (),
) -> str:
    if not paths:
        return ""
    files = WorkspaceFiles(workspace, protected_paths)
    sections: list[str] = []
    remaining = 4800
    for path in paths:
        if remaining <= 0:
            break
        try:
            if Path(path).is_absolute():
                raise ValueError("Reference path must be relative")
            relative = files.relative_path(path)
            with files.open_file(relative) as stream:
                text = stream.read(1200 * 4).decode("utf-8", errors="replace")[:1200].strip()
            if text and "\0" not in text:
                excerpt = f"{relative.as_posix()}\n{text}"[:remaining]
                sections.append(excerpt)
                remaining -= len(excerpt) + 2
        except (OSError, ValueError):
            logger.warning("Pinned specialist reference unavailable: %s", path)
    return "\n".join(["固定参考资料（只读）", *sections]) if sections else ""
