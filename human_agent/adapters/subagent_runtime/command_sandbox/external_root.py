"""Extract and validate explicit read-only host paths outside the active workspace."""

from __future__ import annotations

import os
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Literal

_URL_STOP = frozenset("<>\"'（）()【】《》")
_OPEN_QUOTES = frozenset("`\"'“《「『")
_CLOSE_QUOTES = frozenset("`\"'”》」』")
_BARE_STOP = frozenset(",;:!?，。；：！？)）]】》」』\"'`")
_BARE_PREV_FORBIDDEN = frozenset(":/\\.-")
_TRAILING_PUNCT = ",.;:!?，。；：！？)）]】》」』'\"`"

_KNOWN_HOST_ROOTS = frozenset({
    "Users", "home", "Volumes", "mnt", "media", "opt", "srv", "tmp", "private", "var",
    "etc", "System", "Library", "Applications", "usr", "bin", "sbin", "root", "proc",
    "sys", "dev", "boot",
})
_TOP_LEVEL_CONTAINERS = (
    "/Users", "/home", "/Volumes", "/mnt", "/media",
)
_FORBIDDEN_SYSTEM_ROOTS = (
    "/System", "/Library", "/usr", "/bin", "/sbin", "/etc", "/private/etc",
    "/var/db", "/private/var/db", "/var/root", "/private/var/root",
    "/proc", "/sys", "/dev", "/root", "/boot", "/Applications",
)
_SENSITIVE_NAMES = frozenset({
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".netrc", ".npmrc", ".pypirc",
    ".env", ".envrc", ".human-agent", ".claude", ".codex", ".opencode",
    "keychains", "brain.db", "memory.db", "shadow.db",
})


@dataclass(frozen=True, slots=True)
class ExternalReadTarget:
    status: Literal["ok", "missing", "forbidden", "ambiguous"]
    raw: str
    root: Path | None = None
    display_path: str = ""
    allowed_files: tuple[Path, ...] | None = None
    reason: str = ""


def _strip_trailing_punct(raw: str) -> str:
    return raw.strip().rstrip(_TRAILING_PUNCT)


def _is_windows_drive(raw: str) -> bool:
    return len(raw) >= 3 and raw[0].isascii() and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("/", "\\")


def _path_prefix_len(text: str, pos: int) -> int:
    n = len(text)
    if pos >= n:
        return 0
    ch = text[pos]
    if ch == "/":
        return 1
    if ch == "~" and pos + 1 < n and text[pos + 1] in ("/", "\\"):
        return 2
    if pos + 2 < n and ch.isascii() and ch.isalpha() and text[pos + 1] == ":" and text[pos + 2] in ("/", "\\"):
        return 3
    return 0


def _strip_urls(text: str) -> str:
    lower = text.lower()
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        idx_http = lower.find("http://", pos)
        idx_https = lower.find("https://", pos)
        candidates = [idx for idx in (idx_http, idx_https) if idx != -1]
        if not candidates:
            out.append(text[pos:])
            break
        start = min(candidates)
        out.append(text[pos:start])
        scheme_len = 8 if start == idx_https else 7
        end = start + scheme_len
        while end < n and not text[end].isspace() and text[end] not in _URL_STOP:
            end += 1
        if end > start + scheme_len:
            out.append(" ")
        else:
            out.append(text[start:end])
        pos = end
    return "".join(out)


def _is_prev_path_char(ch: str) -> bool:
    return ch == "_" or ch.isalnum() or ch in _BARE_PREV_FORBIDDEN


def _iter_quoted_paths(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        if text[pos] in _OPEN_QUOTES and _path_prefix_len(text, pos + 1) > 0:
            end = pos + 1
            while end < n and text[end] not in _CLOSE_QUOTES and text[end] not in ("\r", "\n"):
                end += 1
            if end < n and text[end] in _CLOSE_QUOTES:
                found.append((pos, end + 1, text[pos + 1 : end]))
                pos = end + 1
                continue
        pos += 1
    return found


def _iter_bare_paths(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        prefix_len = _path_prefix_len(text, pos)
        if prefix_len > 0 and (pos == 0 or not _is_prev_path_char(text[pos - 1])):
            end = pos + prefix_len
            while end < n and not text[end].isspace() and text[end] not in _BARE_STOP:
                end += 1
            if end > pos + prefix_len:
                found.append((pos, end, text[pos:end]))
                pos = end
                continue
        pos += 1
    return found


def _looks_like_host_path(raw: str, *, quoted: bool = False) -> bool:
    if raw == "/":
        return quoted
    if raw.startswith(("~/", "~\\")) or _is_windows_drive(raw):
        return True
    if not raw.startswith("/"):
        return False
    parts = Path(raw).parts
    if len(parts) < 2:
        return False
    if parts[1] in _KNOWN_HOST_ROOTS:
        return True
    try:
        return Path(raw).exists()
    except OSError:
        return False


def _extract_raw_candidates(*texts: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        cleaned = _strip_urls(text)
        consumed_spans: list[tuple[int, int]] = []
        for start, end, raw_inner in _iter_quoted_paths(cleaned):
            cand = _strip_trailing_punct(raw_inner)
            consumed_spans.append((start, end))
            if cand and cand not in seen and _looks_like_host_path(cand, quoted=True):
                seen.add(cand)
                found.append(cand)
        for start, end, raw_bare in _iter_bare_paths(cleaned):
            if any(s <= start and end <= e for s, e in consumed_spans):
                continue
            cand = _strip_trailing_punct(raw_bare)
            if cand and cand not in seen and _looks_like_host_path(cand, quoted=False):
                seen.add(cand)
                found.append(cand)
    return found


def _expand_pair(raw: str) -> tuple[Path, Path]:
    expanded = Path(raw).expanduser()
    logical = Path(os.path.abspath(expanded))
    try:
        resolved = expanded.resolve(strict=False)
    except OSError:
        resolved = logical
    return logical, resolved


def _windows_system_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        val = os.environ.get(key, "").strip()
        if val:
            roots.append(Path(val).resolve(strict=False))
    return tuple(roots)


def _has_sensitive_part(path: Path) -> bool:
    for part in path.parts:
        low = part.casefold()
        if low in _SENSITIVE_NAMES or low.startswith(".env."):
            return True
        if low.startswith(("brain.db-", "memory.db-", "shadow.db-")):
            return True
    return False


def _is_forbidden_path(
    candidate: Path,
    *,
    workspace_resolved: Path,
    protected_paths: Collection[Path],
) -> bool:
    if candidate == candidate.parent:
        return True
    try:
        home_resolved = Path.home().resolve(strict=False)
    except OSError:
        home_resolved = None
    home_library = (home_resolved / "Library") if home_resolved is not None else None
    if home_resolved is not None and candidate == home_resolved:
        return True
    if _has_sensitive_part(candidate):
        return True

    # Windows absolute paths checked on POSIX or Windows
    if os.name == "nt" or _is_windows_drive(str(candidate)):
        win = PureWindowsPath(str(candidate))
        if str(win) == win.anchor:
            return True
        for sys_root in _windows_system_roots():
            if candidate.is_relative_to(sys_root):
                return True

    for container in _TOP_LEVEL_CONTAINERS:
        cp = Path(container)
        if candidate == cp:
            return True
        try:
            cp_res = cp.resolve(strict=False)
        except OSError:
            cp_res = cp
        if candidate == cp_res:
            return True

    forbidden_roots = [Path(p) for p in _FORBIDDEN_SYSTEM_ROOTS]
    if home_library is not None:
        forbidden_roots.append(home_library)
    for root in forbidden_roots:
        try:
            root_res = root.resolve(strict=False)
        except OSError:
            root_res = root
        if candidate.is_relative_to(root) or candidate.is_relative_to(root_res):
            return True

    # Never mount an ancestor of the active workspace (or the workspace itself).
    if workspace_resolved.is_relative_to(candidate):
        return True

    for prot in protected_paths:
        prot_abs = Path(os.path.abspath(prot))
        try:
            prot_res = prot.resolve(strict=False)
        except OSError:
            prot_res = prot_abs
        for pp in (prot_abs, prot_res):
            if candidate.is_relative_to(pp) or pp.is_relative_to(candidate):
                return True
    return False


def _collapse_nested(items: list[tuple[str, Path, Path]]) -> list[tuple[str, Path, Path]]:
    """Collapse parent/child external candidates into their outermost directory."""
    kept: list[tuple[str, Path, Path]] = []
    for raw, logical, resolved in items:
        if any(
            resolved != existing_res and resolved.is_relative_to(existing_res)
            for _, _, existing_res in kept
        ):
            continue
        kept = [
            entry for entry in kept
            if not (entry[2] != resolved and entry[2].is_relative_to(resolved))
        ]
        kept.append((raw, logical, resolved))
    return kept


def resolve_external_read_target(
    *,
    workspace: Path,
    protected_paths: Collection[Path] = (),
    user_request: str = "",
    source_needed: str | None = None,
) -> ExternalReadTarget | None:
    """Resolve an explicit host path outside `workspace` for approval-gated read-only access."""
    raws = _extract_raw_candidates(user_request, source_needed or "")
    if not raws:
        return None
    workspace_resolved = workspace.resolve(strict=False)
    external_items: list[tuple[str, Path, Path]] = []
    for raw in raws:
        logical, resolved = _expand_pair(raw)
        # Paths inside the active workspace keep standard workspace behavior.
        if resolved.is_relative_to(workspace_resolved) or logical.is_relative_to(workspace_resolved):
            continue
        external_items.append((raw, logical, resolved))
    if not external_items:
        return None

    collapsed = _collapse_nested(external_items)
    if len(collapsed) > 1:
        return ExternalReadTarget(
            status="ambiguous",
            raw=collapsed[0][0],
            display_path="、".join(item[0] for item in collapsed[:3]),
            reason="一次任务仅支持临时只读访问一个工作区外路径，请指定单个项目目录或分次排查。",
        )

    raw, logical, resolved = collapsed[0]
    # Security checks run on both logical and symlink-resolved paths before probing exists().
    if _is_forbidden_path(
        logical, workspace_resolved=workspace_resolved, protected_paths=protected_paths,
    ) or _is_forbidden_path(
        resolved, workspace_resolved=workspace_resolved, protected_paths=protected_paths,
    ):
        return ExternalReadTarget(
            status="forbidden",
            raw=raw,
            display_path=str(resolved),
            reason=f"安全策略禁止访问该工作区外路径：{resolved}。",
        )

    try:
        exists = resolved.exists()
    except OSError:
        exists = False
    if not exists:
        return ExternalReadTarget(
            status="missing",
            raw=raw,
            display_path=str(resolved),
            reason=f"未找到指定路径：{raw}。请确认目录或文件路径是否正确。",
        )

    try:
        if resolved.is_dir():
            return ExternalReadTarget(
                status="ok",
                raw=raw,
                root=resolved,
                display_path=str(resolved),
                allowed_files=None,
            )
        if resolved.is_file():
            return ExternalReadTarget(
                status="ok",
                raw=raw,
                root=resolved.parent,
                display_path=str(resolved),
                allowed_files=(Path(resolved.name),),
            )
    except OSError:
        pass
    return ExternalReadTarget(
        status="forbidden",
        raw=raw,
        display_path=str(resolved),
        reason=f"安全策略禁止访问该非常规路径：{resolved}。",
    )
