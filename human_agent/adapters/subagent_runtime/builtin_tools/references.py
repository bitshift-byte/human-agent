"""Read pinned reference excerpts through the normal workspace boundary."""

from __future__ import annotations

import logging
from collections.abc import Collection
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceFiles

logger = logging.getLogger(__name__)


_WORKSPACE_INSTRUCTION_NAMES = ("AGENTS.md", "CLAUDE.md")


def _read_bounded_excerpt(files: WorkspaceFiles, rel_path: str, per_file_limit: int = 1200) -> str | None:
    try:
        if Path(rel_path).is_absolute():
            return None
        relative = files.relative_path(rel_path)
        with files.open_file(relative) as stream:
            text = stream.read(per_file_limit * 4).decode("utf-8", errors="replace")[:per_file_limit].strip()
        if text and "\0" not in text:
            return f"### {relative.as_posix()}\n{text}"
    except (OSError, ValueError):
        return None
    return None


def discover_workspace_instructions(
    workspace: Path,
    protected_paths: Collection[Path] = (),
    scope_paths: Collection[str] = (),
    exclude_paths: Collection[str] = (),
    *,
    max_chars: int = 2400,
) -> tuple[str, str]:
    """Discover AGENTS.md / CLAUDE.md conventions at root (static) and scoped subdirs (per-ticket)."""
    files = WorkspaceFiles(workspace, protected_paths)
    seen: set[str] = set()
    for raw in exclude_paths:
        try:
            if not Path(raw).is_absolute():
                seen.add(files.relative_path(raw).as_posix().casefold())
        except ValueError:
            continue

    root_sections: list[str] = []
    remaining = max(0, max_chars)
    for name in _WORKSPACE_INSTRUCTION_NAMES:
        if remaining <= 0 or name.casefold() in seen:
            continue
        excerpt = _read_bounded_excerpt(files, name, min(1200, remaining))
        if excerpt:
            seen.add(name.casefold())
            root_sections.append(excerpt[:remaining])
            remaining -= len(excerpt[:remaining]) + 2

    scoped_dirs: list[Path] = []
    seen_dirs: set[Path] = {Path(".")}
    for raw in scope_paths:
        cleaned = str(raw).strip().strip("/")
        if not cleaned or cleaned.startswith("@mount/") or Path(cleaned).is_absolute():
            continue
        rel = Path(cleaned)
        target_dir = rel if (workspace / rel).is_dir() else rel.parent
        chain: list[Path] = []
        cur = target_dir
        while cur != Path(".") and cur.parts:
            chain.append(cur)
            cur = cur.parent
        for d in reversed(chain):
            if d not in seen_dirs:
                seen_dirs.add(d)
                scoped_dirs.append(d)

    scoped_sections: list[str] = []
    for subdir in scoped_dirs:
        if remaining <= 0:
            break
        for name in _WORKSPACE_INSTRUCTION_NAMES:
            candidate = (subdir / name).as_posix()
            if remaining <= 0 or candidate.casefold() in seen:
                continue
            excerpt = _read_bounded_excerpt(files, candidate, min(900, remaining))
            if excerpt:
                seen.add(candidate.casefold())
                scoped_sections.append(excerpt[:remaining])
                remaining -= len(excerpt[:remaining]) + 2

    root_block = "\n\n".join(["## 项目级工作约定（自动发现，只读）", *root_sections]) if root_sections else ""
    scoped_block = (
        "子目录局部约定（自动发现，优先适用于对应目录）：\n" + "\n\n".join(scoped_sections)
        if scoped_sections else ""
    )
    return root_block, scoped_block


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
