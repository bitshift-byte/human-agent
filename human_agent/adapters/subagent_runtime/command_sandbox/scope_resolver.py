"""Unified workspace scope and multi-mount resolver implementing WorkspaceScopeResolverPort."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

from human_agent.contracts import ExecutionScope, MountSpec
from human_agent.ports import ScopeResolution

from .external_root import (
    _collapse_nested,
    _expand_pair,
    _extract_raw_candidates,
    _is_forbidden_path,
)


def _unique_alias(raw_name: str, used: set[str]) -> str:
    base = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in (raw_name or "ext")).strip("_.") or "ext"
    alias = base
    counter = 2
    while alias in used:
        alias = f"{base}_{counter}"
        counter += 1
    used.add(alias)
    return alias


class WorkspaceScopeResolver:
    """Resolve session-bound workspaces, multi-mount read scopes, and isolated write targets."""

    def __init__(
        self,
        default_workspace: Path,
        *,
        protected_paths: Collection[Path] = (),
        app_root: Path | None = None,
        artifacts_root: Path | None = None,
    ) -> None:
        self._default_workspace = default_workspace.resolve(strict=False)
        self._protected_paths = tuple(protected_paths)
        self._app_root = app_root.resolve(strict=False) if app_root is not None else None
        self._artifacts_root = artifacts_root.resolve(strict=False) if artifacts_root is not None else None

    @property
    def default_workspace(self) -> str:
        return str(self._default_workspace)

    def is_protected_app_workspace(self, workspace_root: str) -> bool:
        if self._app_root is None or not workspace_root:
            return False
        candidate = Path(workspace_root).resolve(strict=False)
        return candidate.is_relative_to(self._app_root) or self._app_root.is_relative_to(candidate)

    def validate_session_workspace(self, raw_path: str) -> tuple[str | None, str]:
        cleaned = (raw_path or "").strip()
        if not cleaned:
            return "", ""
        logical, resolved = _expand_pair(cleaned)
        if not logical.is_absolute():
            return None, "请填写本地项目目录的绝对路径（例如 /Users/.../project 或 ~/project）。"
        # Allow switching to the default workspace explicitly.
        if resolved == self._default_workspace:
            return str(resolved), ""
        # Check forbidden rules without rejecting directories that contain our own app when equal.
        if _is_forbidden_path(
            logical, workspace_resolved=self._default_workspace, protected_paths=self._protected_paths,
        ) or _is_forbidden_path(
            resolved, workspace_resolved=self._default_workspace, protected_paths=self._protected_paths,
        ):
            return None, f"安全策略禁止将工作区切换到该路径：{resolved}。"
        try:
            exists = resolved.exists()
            is_dir = resolved.is_dir() if exists else False
        except OSError:
            exists = False
            is_dir = False
        if not exists:
            return None, f"未找到指定目录：{cleaned}。"
        if not is_dir:
            return None, f"指定的路径不是目录：{cleaned}。"
        return str(resolved), ""

    def _check_single_external(
        self, raw: str, logical: Path, resolved: Path, *, base: Path,
    ) -> tuple[str, Path | None, tuple[str, ...], str]:
        """Return (status, root_dir, allowed_files, reason_or_display)."""
        if _is_forbidden_path(
            logical, workspace_resolved=base, protected_paths=self._protected_paths,
        ) or _is_forbidden_path(
            resolved, workspace_resolved=base, protected_paths=self._protected_paths,
        ):
            return "forbidden", None, (), f"安全策略禁止访问该工作区外路径：{resolved}。"
        try:
            exists = resolved.exists()
        except OSError:
            exists = False
        if not exists:
            return "missing", None, (), f"未找到指定路径：{raw}。请确认目录或文件路径是否正确。"
        try:
            if resolved.is_dir():
                return "ok", resolved, (), str(resolved)
            if resolved.is_file():
                return "ok", resolved.parent, (resolved.name,), str(resolved)
        except OSError:
            pass
        return "forbidden", None, (), f"安全策略禁止访问该非常规路径：{resolved}。"

    def resolve_ticket_scope(
        self,
        *,
        session_workspace: str,
        user_request: str,
        source_needed: str | None,
        expected_result: str,
        read_only: bool,
        require_isolated_write: bool,
        has_artifact_outputs: bool,
    ) -> ScopeResolution:
        base = Path(session_workspace).resolve(strict=False) if session_workspace else self._default_workspace
        session_is_external = base != self._default_workspace
        raws = _extract_raw_candidates(user_request, source_needed or "")

        external_items: list[tuple[str, Path, Path]] = []
        mentions_base = False
        for raw in raws:
            logical, resolved = _expand_pair(raw)
            if resolved.is_relative_to(base) or logical.is_relative_to(base):
                mentions_base = True
                continue
            external_items.append((raw, logical, resolved))

        if not external_items:
            if session_is_external:
                allow_writes = not self.is_protected_app_workspace(str(base))
                return ScopeResolution(
                    status="ok",
                    scope=ExecutionScope(
                        workspace_root=str(base),
                        allow_workspace_writes=allow_writes,
                        is_external_workspace=True,
                        source_display_path=str(base),
                    ),
                )
            return ScopeResolution(status="default")

        collapsed = _collapse_nested(external_items)
        if len(collapsed) > 2:
            return ScopeResolution(
                status="ambiguous",
                reason="一次任务最多支持同时访问两个工作区外路径，请缩小范围或分次排查。",
            )

        checked: list[tuple[str, Path, tuple[str, ...], str]] = []
        for raw, logical, resolved in collapsed:
            status, root_dir, allowed, detail = self._check_single_external(raw, logical, resolved, base=base)
            if status != "ok" or root_dir is None:
                return ScopeResolution(status=status, reason=detail)  # type: ignore[arg-type]
            checked.append((raw, root_dir, allowed, detail))

        # Dual-repo comparison: keep active workspace as primary and mount external path(s) read-only.
        wants_write = (expected_result == "code_change" or require_isolated_write) and not read_only
        if len(checked) == 2 or (mentions_base and len(checked) == 1 and not wants_write):
            if wants_write:
                return ScopeResolution(
                    status="ambiguous",
                    reason="跨多个项目目录时仅支持只读对比，如需修改代码请指定单个项目目录。",
                )
            used_aliases: set[str] = {"artifacts"}
            mounts: list[MountSpec] = []
            display_parts: list[str] = []
            for _, root_dir, allowed, detail in checked:
                alias = _unique_alias(root_dir.name, used_aliases)
                mounts.append(MountSpec(path=str(root_dir), mode="ro", alias=alias, allowed_files=allowed))
                display_parts.append(detail)
            if has_artifact_outputs and self._artifacts_root is not None:
                mounts.append(MountSpec(path=str(self._artifacts_root), mode="rw", alias="artifacts"))
            key = "ro:" + "|".join(sorted(str(item[1]) for item in checked))
            joined = "、".join(display_parts)
            return ScopeResolution(
                status="ok",
                scope=ExecutionScope(
                    workspace_root=str(base),
                    mounts=tuple(mounts),
                    allow_workspace_writes=False,
                    is_external_workspace=session_is_external,
                    source_display_path=joined,
                ),
                approval_key=key,
                approval_rule="external_directory_read",
                approval_text=f"只读挂载工作区外路径 {joined}",
            )

        _, target_root, target_allowed, display_path = checked[0]
        if wants_write:
            if target_allowed:
                return ScopeResolution(
                    status="missing",
                    reason=f"外部单文件 {display_path} 目前仅支持只读查看；如需修改，请指定其所属项目目录。",
                )
            if self.is_protected_app_workspace(str(target_root)):
                return ScopeResolution(
                    status="forbidden",
                    reason=f"安全策略禁止跨工作区修改正在运行的 Human Agent 自身源码：{target_root}。",
                )
            return ScopeResolution(
                status="ok",
                scope=ExecutionScope(
                    workspace_root=str(target_root),
                    allow_workspace_writes=True,
                    is_external_workspace=True,
                    source_display_path=display_path,
                ),
                approval_key=f"rw:{target_root}",
                approval_rule="external_directory_write",
                approval_text=f"在隔离工作树中修改工作区外项目 {target_root}（合并前仍需审批 Diff）",
            )

        mounts_list: list[MountSpec] = []
        if has_artifact_outputs and self._artifacts_root is not None:
            mounts_list.append(MountSpec(path=str(self._artifacts_root), mode="rw", alias="artifacts"))
        return ScopeResolution(
            status="ok",
            scope=ExecutionScope(
                workspace_root=str(target_root),
                mounts=tuple(mounts_list),
                allow_workspace_writes=False,
                is_external_workspace=True,
                source_display_path=display_path,
                allowed_files=target_allowed,
            ),
            approval_key=f"ro:{os.path.abspath(display_path)}",
            approval_rule="external_directory_read",
            approval_text=f"只读访问工作区外路径 {display_path}",
        )
