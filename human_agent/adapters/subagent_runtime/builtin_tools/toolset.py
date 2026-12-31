"""Built-in LangChain tools with workspace and network boundaries."""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Collection
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from langchain_core.tools import ToolException, tool

from human_agent.adapters.verified_delivery import active_draft
from human_agent.contracts import MountSpec, VerifiedFile
from human_agent.ports import CommandSandboxPort

from ..command_sandbox import (
    CommandArtifact, WorkspaceBoundaryError, WorkspaceFiles, WorkspaceRollbackStore, command_refusal,
    execute_workspace_command,
)
from ..command_sandbox.workspace import _SNAPSHOT_EXCLUDED_DIR_NAMES, _SNAPSHOT_EXCLUDED_PATHS, _normalized_parts
from .structured_edits import PatchHunk, apply_text_patch, file_outline, read_text
from .web_reader import _parse_url, explicit_web_urls, read_public_webpage
from .web_search import search_public_web

_PACKAGED_BIN = Path(__file__).resolve().parents[3] / "bin"
_FILE_TYPE_ALIASES = {
    "python": "py", "typescript": "ts", "javascript": "js", "markdown": "md",
    "rust": "rs", "golang": "go", "yaml": "yml", "shell": "sh", "bash": "sh",
}
_FILE_TYPES = {
    "py": ("py", "pyi"), "python": ("py", "pyi"), "ts": ("ts", "tsx", "mts", "cts"),
    "typescript": ("ts", "tsx", "mts", "cts"), "js": ("js", "jsx", "mjs", "cjs"),
    "md": ("md", "markdown"), "markdown": ("md", "markdown"),
}
def _is_valid_extension(extension: str) -> bool:
    return (
        1 <= len(extension) <= 16
        and extension.isascii()
        and extension.isalnum()
        and extension == extension.lower()
    )


def _search_in_process(
    workspace: WorkspaceFiles, relative: Path, pattern: str,
    extensions: tuple[str, ...], context: int, *, deadline_s: float = 8.0,
) -> str:
    """Fast zero-copy case-insensitive substring workspace search preserving WorkspaceFiles boundaries."""
    needle = pattern.casefold()
    deadline = time.monotonic() + deadline_s
    ext_set = {ext.lower().lstrip(".") for ext in extensions if ext}
    candidates: list[Path] = []
    try:
        entries = workspace.entries(relative)
    except NotADirectoryError:
        candidates = [relative]
    else:
        pending = [relative]
        visited_entries = 0
        while pending:
            if time.monotonic() > deadline:
                raise ToolException("文件搜索超时，请缩小目录范围或简化搜索词。")
            directory = pending.pop()
            items = entries if directory == relative else workspace.entries(directory)
            visited_entries += len(items)
            if visited_entries > 5000:
                break
            for path, info in items:
                if stat.S_ISDIR(info.st_mode):
                    parts = _normalized_parts(path)
                    if (
                        parts[-1] in _SNAPSHOT_EXCLUDED_DIR_NAMES
                        or any(parts[:len(prefix)] == prefix for prefix in _SNAPSHOT_EXCLUDED_PATHS)
                    ):
                        continue
                    pending.append(path)
                else:
                    if ext_set and path.suffix.lower().lstrip(".") not in ext_set:
                        continue
                    if info.st_size > 2 * 1024 * 1024:
                        continue
                    candidates.append(path)
    hits = 0
    out_lines: list[str] = []
    for path in sorted(candidates):
        if time.monotonic() > deadline:
            raise ToolException("文件搜索超时，请缩小目录范围或简化搜索词。")
        if ext_set and path.suffix.lower().lstrip(".") not in ext_set:
            continue
        try:
            with workspace.open_file(path) as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                continue
            lines = raw.decode("utf-8").splitlines()
        except (OSError, UnicodeError, WorkspaceBoundaryError):
            continue
        matched: list[int] = []
        for index, line in enumerate(lines):
            if needle in line.casefold():
                matched.append(index)
                hits += 1
                if hits >= 30:
                    break
        if matched:
            shown = sorted({
                ln for index in matched for ln in range(max(0, index - context), min(len(lines), index + context + 1))
            })
            matched_set = set(matched)
            rel_str = path.as_posix()
            for index in shown:
                sep = ":" if index in matched_set else "-"
                out_lines.append(f"{rel_str}{sep}{index + 1}{sep} {lines[index][:240]}")
        if hits >= 30:
            break
    return "\n".join(out_lines).strip()[:3500] or f"未匹配到 '{pattern}'"


def bind_file_readback(
    files: WorkspaceFiles, relative: Path, display: str, digest: bytes,
) -> Callable[[], VerifiedFile | None]:
    """Bind to one successful write. Reopen with the original workspace restrictions at review time."""
    def readback() -> VerifiedFile | None:
        try:
            with files.open_file(relative) as stream:
                content = stream.read(4 * 1024 * 1024 + 1)
            if len(content) > 4 * 1024 * 1024 or hashlib.sha256(content).digest() != digest:
                return None
            try:
                lines = content.decode("utf-8-sig").split("\n", 2000)[:2000]
                return VerifiedFile(display, digest.hex(), tuple(line.removesuffix("\r") for line in lines))
            except UnicodeDecodeError:
                return VerifiedFile(display, digest.hex(), ())
        except (OSError, WorkspaceBoundaryError):
            return None

    return readback


def build_workspace_tools(
    workspace_dir: Path,
    toolset_kind: str = "research",
    can_write: Callable[[], bool] | None = None,
    *,
    can_run_command: Callable[[str], bool | str] | None = None,
    allowed_web_urls: Collection[str] = (),
    protected_paths: Collection[Path] = (),
    write_roots: Collection[Path] | None = None,
    command_sandbox: CommandSandboxPort | None = None,
    artifacts_dir: Path | None = None,
    enable_web_search: bool = True,
    command_timeout_s: int | None = None,
    write_receipts: dict[str, Callable[[], VerifiedFile | None]] | None = None,
    rollback_store: WorkspaceRollbackStore | None = None,
    rollback_task_id: str | None = None,
    alias_roots: Collection[Path] = (),
    allowed_files: Collection[Path] | None = None,
    extra_mounts: Collection[MountSpec] = (),
) -> list[Any]:
    """Bind tools to a workspace and the current ticket's capability checks."""
    workspace = WorkspaceFiles(
        workspace_dir, protected_paths, write_roots=write_roots, alias_roots=alias_roots,
        allowed_files=allowed_files,
    )
    artifacts = WorkspaceFiles(artifacts_dir) if artifacts_dir is not None else None
    mount_entries: list[tuple[str, MountSpec, WorkspaceFiles]] = []
    for mount in extra_mounts:
        m_root = Path(mount.path).resolve()
        m_alias = (mount.alias or m_root.name).strip("/")
        m_allowed = tuple(Path(p) for p in mount.allowed_files) if mount.allowed_files else None
        m_files = WorkspaceFiles(
            m_root, protected_paths,
            write_roots=None if mount.mode == "rw" else (),
            allowed_files=m_allowed,
        )
        mount_entries.append((m_alias, mount, m_files))
        if m_alias == "artifacts" and artifacts is None and mount.mode == "rw":
            artifacts = m_files
    web_urls = set(explicit_web_urls(allowed_web_urls))
    edit_lock = Lock()
    draft = active_draft.get()

    def location(value: str) -> tuple[WorkspaceFiles, Path]:
        raw = value.strip()
        if raw.startswith("@mount/"):
            rest = raw.removeprefix("@mount/")
            alias_name, _, sub = rest.partition("/")
            for m_alias, _, m_files in mount_entries:
                if m_alias == alias_name:
                    return m_files, m_files.relative_path(sub or ".")
            raise WorkspaceBoundaryError(f"未挂载的外部别名：@mount/{alias_name}")
        candidate = Path(raw)
        if candidate.is_absolute():
            resolved = candidate.resolve()
            for _, _, m_files in mount_entries:
                if resolved.is_relative_to(m_files.root):
                    rel = resolved.relative_to(m_files.root)
                    return m_files, m_files.relative_path(rel.as_posix() or ".")
        relative = workspace.relative_path(value)
        if artifacts is not None:
            for prefix in (Path("data/artifacts"), Path("data/logs")):
                if relative.is_relative_to(prefix):
                    name = relative.relative_to(prefix)
                    return artifacts, artifacts.relative_path(name.as_posix())
        return workspace, relative

    @tool
    def list_workspace_dir(rel_path: str = ".", max_depth: int = 1) -> str:
        """列出工作区（或 @mount/<别名>）下的目录结构与文件。
        探索仓库概览时建议一次传 max_depth=2~3，避免反复 depth=1 逐层列目录；已自动跳过常见缓存与依赖目录。"""
        depth = max(1, min(3, int(max_depth)))
        try:
            target_ws, relative = location(rel_path)
            try:
                entries = target_ws.entries(relative)
            except NotADirectoryError:
                with target_ws.open_file(relative) as stream:
                    return f"{rel_path} 是单个文件（{os.fstat(stream.fileno()).st_size} bytes）"
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except FileNotFoundError:
            return f"目录不存在: {rel_path}"
        except OSError as exc:
            raise ToolException("无法访问指定工作区目录。") from exc
        mount_hint_rows = [
            f"[MOUNT {m.mode}] @mount/{m_alias} -> {m.path}"
            for m_alias, m, _ in mount_entries
        ] if target_ws is workspace and relative == Path(".") else []
        if depth == 1:
            rows = [f"[{'DIR ' if stat.S_ISDIR(info.st_mode) else 'FILE'}] {path}" for path, info in entries[:120]]
            rows.extend(mount_hint_rows)
            return "\n".join(rows) or "（空目录）"
        rows: list[str] = []
        queue: list[tuple[int, list[tuple[Path, os.stat_result]]]] = [(1, entries)]
        while queue and len(rows) < 160:
            level, current = queue.pop(0)
            for path, info in current:
                if len(rows) >= 160:
                    break
                is_dir = stat.S_ISDIR(info.st_mode)
                rows.append(f"[{'DIR ' if is_dir else 'FILE'}] {path}")
                if is_dir and level < depth:
                    parts = _normalized_parts(path)
                    if (
                        parts[-1] in _SNAPSHOT_EXCLUDED_DIR_NAMES
                        or any(parts[:len(prefix)] == prefix for prefix in _SNAPSHOT_EXCLUDED_PATHS)
                    ):
                        continue
                    try:
                        sub_entries = target_ws.entries(path)
                    except (OSError, WorkspaceBoundaryError):
                        continue
                    queue.append((level + 1, sub_entries))
        rows.extend(mount_hint_rows)
        return "\n".join(rows) or "（空目录）"

    @tool
    def rg_search(pattern: str, rel_path: str = ".", file_type: str | None = None, context: int = 0) -> str:
        """按文本模式在工作区快速检索匹配行与文件路径。
        尽量传 file_type（如 py、ts、md）与 context（0~5 行）缩小范围；多个独立关键词可在同一轮并行检索。"""
        if not pattern or "\0" in pattern or len(pattern) > 4000:
            raise ToolException("搜索表达式为空、包含无效字符或超过长度限制。")
        raw_ext = (file_type or "").strip().lower().lstrip("*").lstrip(".")
        extension = _FILE_TYPE_ALIASES.get(raw_ext, raw_ext)
        if extension and not _is_valid_extension(extension):
            raise ToolException("上下文行数或文件类型无效。")
        context = max(0, min(5, int(context)))
        extensions = _FILE_TYPES.get(extension, (extension,)) if extension else ()
        try:
            target_ws, relative = location(rel_path)
            return _search_in_process(target_ws, relative, pattern, extensions, context)
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except OSError as exc:
            raise ToolException("无法搜索指定工作区路径。") from exc

    @tool
    def read_file_slice(rel_path: str, start_line: int = 1, end_line: int = 250) -> str:
        """按行号范围读取工作区内文本文件（默认 1~250 行，输出带行号）。
        读取大文件前先用 view_file_outline 或 rg_search 定位行号再分段精读；多个独立文件请在同一轮并行读取。二进制文件请改用 run_workspace_command 检查。"""
        try:
            source, relative = location(rel_path)
            if (draft and draft.writer is source and draft.text is not None
                    and draft.spec["artifact"] == relative.as_posix()):
                lines = draft.text.splitlines()
            else:
                lines = read_text(source, relative).splitlines()
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except UnicodeDecodeError as exc:
            raise ToolException(
                f"无法读取这个文件的文本。这是一个二进制文件，请改用 run_workspace_command（例如 Python 脚本）检查内容，或提供可读文本：{rel_path}"
            ) from exc
        except OSError as exc:
            raise ToolException(f"无法访问文件：{rel_path}") from exc
        start = max(1, start_line)
        end = min(len(lines), max(start, end_line))
        selected = lines[start - 1:end]
        if not any(line.strip() for line in selected):
            raise ToolException(f"指定行范围没有可读内容：{rel_path}")
        body = "\n".join(f"{i}: {line}" for i, line in enumerate(selected, start))
        return f"[{rel_path} 共 {len(lines)} 行，当前显示 {start}~{end} 行]\n{body}"[:12000]

    @tool
    def write_workspace_file(rel_path: str, content: str) -> str:
        """在工作区内创建或整文件写入文本（适用于报告、笔记、配置或新产物）。
        修改已有项目源码优先使用 apply_patch 以减少误改；需先读齐工单要求的原文后才允许写入。"""
        if can_write is not None and not can_write():
            raise ToolException("请先读取任务所需的原文。找不到时请告诉用户需要提供什么。")
        try:
            destination, relative = location(rel_path)
            with edit_lock:
                if draft:
                    if write_receipts is None:
                        raise WorkspaceBoundaryError("缺少本次验收回执。")
                    draft.put(destination, relative, content)
                    write_receipts[relative.as_posix()] = draft
                    return f"已暂存文件: {rel_path}，可以回读。通过验收后交付。"
                track_rollback = destination is workspace and rollback_store is not None and bool(rollback_task_id)
                if track_rollback:
                    assert rollback_store is not None and rollback_task_id is not None
                    rollback_store.capture_before(rollback_task_id, relative)
                if toolset_kind == "documents":
                    destination.replace_file(relative, content.encode("utf-8"), expected=None)
                else:
                    destination.write_text(relative, content)
                if track_rollback:
                    assert rollback_store is not None and rollback_task_id is not None
                    rollback_store.capture_after(rollback_task_id, relative)
                if write_receipts is not None:
                    display = ("app-artifacts/" if destination is artifacts else "") + relative.as_posix()
                    write_receipts[display] = bind_file_readback(
                        destination, relative, display, hashlib.sha256(content.encode("utf-8")).digest(),
                    )
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise ToolException("无法写入指定工作区文件。") from exc
        return f"已成功写入文件: {rel_path} ({len(content)} 字符)"

    @tool
    def view_file_outline(rel_path: str) -> str:
        """提取 Python、TypeScript 或 Markdown 的类/函数声明及标题行号。
        读大文件前优先调用本工具快速定位结构，再用 read_file_slice 读取目标行段，节省上下文。"""
        try:
            source, relative = location(rel_path)
            return file_outline(relative, read_text(source, relative))
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise ToolException(f"无法读取文件提纲：{rel_path}") from exc

    @tool
    def apply_patch(
        rel_path: str, hunks: list[PatchHunk] | None = None, operation: Literal["modify", "create", "delete"] = "modify",
        content: str | None = None,
    ) -> str:
        """对工作区文本源码做精确补丁变更（默认 operation=modify）。
        - modify：先用 read_file_slice 读到原文，每个 hunk 提供带足够上下文的唯一 old_block 与 new_block，多块按文件自上而下顺序提交。
        - create：新建文件时传 operation=create 与完整 content。
        - delete：删除文件时传 operation=delete，并提交完整原文及空新文本。
        若提示匹配失败或上下文不唯一，先重读对应行段再修正补丁，不要盲目重试相同内容。"""
        if can_write is not None and not can_write():
            raise ToolException("请先核对工单要求的原文，随后再编辑。")
        try:
            relative = workspace.relative_path(rel_path)
            with edit_lock:
                track_rollback = rollback_store is not None and bool(rollback_task_id)
                if track_rollback:
                    assert rollback_store is not None and rollback_task_id is not None
                    rollback_store.capture_before(rollback_task_id, relative)
                result = apply_text_patch(workspace, relative, hunks or [], operation, content)
                if track_rollback:
                    assert rollback_store is not None and rollback_task_id is not None
                    rollback_store.capture_after(rollback_task_id, relative)
                if write_receipts is not None:
                    key = relative.as_posix()
                    if operation == "delete":
                        if not (workspace.root / relative).exists():
                            write_receipts.pop(key, None)
                    elif (workspace.root / relative).is_file():
                        with workspace.open_file(relative) as stream:
                            final_bytes = stream.read(1_048_577)
                        if len(final_bytes) <= 1_048_576:
                            write_receipts[key] = bind_file_readback(
                                workspace, relative, key, hashlib.sha256(final_bytes).digest(),
                            )
                return result
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise ToolException(f"无法编辑此文本文件：{rel_path}") from exc

    @tool
    def fetch_webpage_text(url: str) -> str:
        """读取用户在工单里提供或由 web_search 返回的公开 HTTP(S) 网页正文。回答网页细节前须先调用本工具精读，勿仅凭搜索摘要臆断。"""
        return read_public_webpage(url, web_urls)

    @tool
    def web_search(query: str, max_results: int = 5) -> str:
        """在公开互联网检索资料，返回标题、链接与摘要，并自动放行结果 URL 供后续 fetch_webpage_text 精读。需要核对精确数据或条款时请继续精读原网页。"""
        results = search_public_web(query, max_results=max_results)
        lines: list[str] = []
        for idx, item in enumerate(results, 1):
            try:
                web_urls.add(_parse_url(item.url))
            except ToolException:
                continue
            snippet = f"\n   摘要: {item.snippet}" if item.snippet else ""
            lines.append(f"{idx}. {item.title}\n   URL: {item.url}{snippet}")
        return "\n".join(lines)[:3500]

    @tool(response_format="content_and_artifact")
    def run_workspace_command(command: str) -> tuple[str, CommandArtifact]:
        """在断网、环境变量已清空的只读工作区快照（根目录固定为 `.`）中执行单条命令，返回退出码与输出。
        - 每次调用相互独立，单独执行 `cd` 不会持久化；请提交单条直接命令，勿用 `&&`、`|`、`;` 拼接。
        - 命令失败时先分析输出定位根因并修改代码或命令，勿无改动重复执行同一失败命令。"""
        if can_run_command is not None:
            try:
                allowed = can_run_command(command)
            except ToolException as exc:
                return command_refusal(command, str(exc))
            if allowed is not True:
                message = allowed if isinstance(allowed, str) and allowed else "本工单未授权执行此命令。"
                return command_refusal(command, message)
        if command_sandbox is not None:
            kwargs: dict[str, Any] = {}
            if command_timeout_s is not None:
                kwargs["timeout_s"] = command_timeout_s
            if extra_mounts:
                kwargs["mounts"] = tuple(extra_mounts)
            return command_sandbox.execute(workspace, command, **kwargs)
        return execute_workspace_command(workspace, command, timeout_s=command_timeout_s)

    @tool
    def write_binary_file(rel_path: str, content_base64: str) -> str:
        """写入二进制文件（如 .parquet、.xlsx、.png、.db，上限 4 MiB）。先用 run_workspace_command 运行 Python 生成字节并 Base64 编码，再将结果传入本工具。"""
        if can_write is not None and not can_write():
            raise ToolException("请先读取任务所需的原文。找不到时请告诉用户需要提供什么。")
        try:
            raw = base64.b64decode(content_base64.strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ToolException("content_base64 不是有效的 Base64 编码。") from exc
        if len(raw) > 4 * 1024 * 1024:
            raise ToolException("二进制文件超出 4 MiB 上限。")
        try:
            destination, relative = location(rel_path)
            with edit_lock:
                track_rollback = destination is workspace and rollback_store is not None and bool(rollback_task_id)
                if track_rollback:
                    assert rollback_store is not None and rollback_task_id is not None
                    rollback_store.capture_before(rollback_task_id, relative)
                destination.replace_file(relative, raw)
                if track_rollback:
                    assert rollback_store is not None and rollback_task_id is not None
                    rollback_store.capture_after(rollback_task_id, relative)
                if write_receipts is not None:
                    display = ("app-artifacts/" if destination is artifacts else "") + relative.as_posix()
                    write_receipts[display] = bind_file_readback(
                        destination, relative, display, hashlib.sha256(raw).digest(),
                    )
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except OSError as exc:
            raise ToolException("无法写入指定二进制文件。") from exc
        return f"已成功写入二进制文件: {rel_path} ({len(raw)} bytes)"

    # A staged task has exactly one output. Return control to the verifier on that tool call.
    write_workspace_file.return_direct = draft is not None
    read_tools = [list_workspace_dir, rg_search, read_file_slice, view_file_outline]
    for workspace_tool in [*read_tools, write_workspace_file, write_binary_file, apply_patch, fetch_webpage_text, web_search]:
        workspace_tool.handle_tool_error = True
    if toolset_kind == "peer":
        return [list_workspace_dir, rg_search, read_file_slice]
    if toolset_kind == "engineering":
        return [*read_tools, write_workspace_file, write_binary_file, apply_patch, run_workspace_command]
    research_tools = [*read_tools, write_workspace_file, fetch_webpage_text]
    if enable_web_search:
        research_tools.append(web_search)
    return research_tools
