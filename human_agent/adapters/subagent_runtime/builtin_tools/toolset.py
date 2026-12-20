"""Built-in LangChain tools with workspace and network boundaries."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Collection
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from langchain_core.tools import ToolException, tool

from human_agent.adapters.verified_delivery import active_draft
from human_agent.contracts import VerifiedFile
from human_agent.ports import CommandSandboxPort

from ..command_sandbox import (
    CommandArtifact, WorkspaceBoundaryError, WorkspaceFiles, command_refusal, execute_workspace_command,
)
from .structured_edits import PatchHunk, apply_text_patch, file_outline, read_text
from .web_reader import _parse_url, explicit_web_urls, read_public_webpage
from .web_search import search_public_web

_PACKAGED_BIN = Path(__file__).resolve().parents[3] / "bin"
_FILE_TYPES = {
    "py": ("py", "pyi"), "python": ("py", "pyi"), "ts": ("ts", "tsx", "mts", "cts"),
    "typescript": ("ts", "tsx", "mts", "cts"), "js": ("js", "jsx", "mjs", "cjs"),
    "md": ("md", "markdown"), "markdown": ("md", "markdown"),
}
_PYTHON_SEARCH = """
import re
import sys
from pathlib import Path
from threading import Lock

pattern = re.compile(sys.argv[1], re.IGNORECASE)
target = Path(sys.argv[2])
context = int(sys.argv[3])
extensions = sys.argv[4].split(",") if sys.argv[4] else []
files = [target] if target.is_file() else sorted(target.rglob("*"))
hits = 0
for path in files:
    if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        continue
    if extensions and path.suffix.lower().lstrip(".") not in extensions:
        continue
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        continue
    matched = []
    for index, line in enumerate(lines):
        if pattern.search(line):
            matched.append(index)
            hits += 1
            if hits >= 30:
                break
    shown = {line for index in matched for line in range(max(0, index-context), min(len(lines), index+context+1))}
    for index in sorted(shown):
        separator = ":" if index in matched else "-"
        print(f"{path}{separator}{index + 1}{separator} {lines[index][:240]}")
    if hits >= 30:
        break
sys.exit(0 if hits else 1)
"""


def _search_snapshot(
    workspace: WorkspaceFiles, snapshot: Path, relative: Path, pattern: str,
    extensions: tuple[str, ...], context: int,
) -> str:
    binary = "rg.exe" if os.name == "nt" else "rg"
    bundled = _PACKAGED_BIN / binary
    rg = str(bundled) if bundled.is_file() and os.access(bundled, os.X_OK) else shutil.which("rg")
    if extensions and (snapshot / relative).is_file() and relative.suffix.lower().lstrip(".") not in extensions:
        return f"未匹配到 '{pattern}'"
    if rg and not Path(rg).resolve().is_relative_to(workspace.root):
        arguments = [
            str(Path(rg).resolve()), "--no-config", "--no-ignore", "--hidden", "--color=never", "--ignore-case",
            "--with-filename", "-n", "--max-count=30", "--max-filesize=2M",
            "--max-columns=240", "--max-columns-preview", "--context", str(context),
            *(arg for ext in extensions for arg in ("--iglob", f"*.{ext}")),
            "-e", pattern, "--", str(relative),
        ]
    else:
        # Keep fallback regex evaluation in a fixed helper process with a deadline.
        arguments = [sys.executable, "-I", "-c", _PYTHON_SEARCH, pattern, str(relative), str(context), ",".join(extensions)]
    try:
        proc = subprocess.run(
            arguments, cwd=snapshot, capture_output=True, text=True, errors="replace", timeout=8,
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolException("文件搜索超时，请缩小目录范围或简化搜索表达式。") from exc
    if proc.returncode not in {0, 1}:
        raise ToolException("无法完成文件搜索，请检查搜索表达式和路径。")
    return proc.stdout.strip()[:3500] or f"未匹配到 '{pattern}'"


def bind_file_readback(
    files: WorkspaceFiles, relative: Path, display: str, digest: bytes,
) -> Callable[[], VerifiedFile | None]:
    """Bind to one successful write. Reopen with the original workspace restrictions at review time."""
    def readback() -> VerifiedFile | None:
        try:
            with files.open_file(relative) as stream:
                content = stream.read(1_048_577)
            if len(content) > 1_048_576 or hashlib.sha256(content).digest() != digest:
                return None
            lines = content.decode("utf-8-sig").split("\n", 2000)[:2000]
            return VerifiedFile(display, digest.hex(), tuple(line.removesuffix("\r") for line in lines))
        except (OSError, UnicodeError, WorkspaceBoundaryError):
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
) -> list[Any]:
    """Bind tools to a workspace and the current ticket's capability checks."""
    workspace = WorkspaceFiles(workspace_dir, protected_paths, write_roots=write_roots)
    artifacts = WorkspaceFiles(artifacts_dir) if artifacts_dir is not None else None
    web_urls = set(explicit_web_urls(allowed_web_urls))
    edit_lock = Lock()
    draft = active_draft.get()

    def location(value: str) -> tuple[WorkspaceFiles, Path]:
        relative = workspace.relative_path(value)
        if artifacts is not None:
            for prefix in (Path("data/artifacts"), Path("data/logs")):
                if relative.is_relative_to(prefix):
                    name = relative.relative_to(prefix)
                    return artifacts, artifacts.relative_path(name.as_posix())
        return workspace, relative

    @tool
    def list_workspace_dir(rel_path: str = ".") -> str:
        """列出工作区子目录中的可访问文件和文件夹。"""
        try:
            relative = workspace.relative_path(rel_path)
            try:
                entries = workspace.entries(relative)
            except NotADirectoryError:
                with workspace.open_file(relative) as stream:
                    return f"{rel_path} 是单个文件（{os.fstat(stream.fileno()).st_size} bytes）"
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except FileNotFoundError:
            return f"目录不存在: {rel_path}"
        except OSError as exc:
            raise ToolException("无法访问指定工作区目录。") from exc
        rows = [f"[{'DIR ' if stat.S_ISDIR(info.st_mode) else 'FILE'}] {path}" for path, info in entries[:120]]
        return "\n".join(rows) or "（空目录）"

    @tool
    def rg_search(pattern: str, rel_path: str = ".", file_type: str | None = None, context: int = 0) -> str:
        """搜索工作区文本。file_type 可填扩展名（如 py、ts、md），context 指定前后各显示 0 至 5 行。"""
        if not pattern or "\0" in pattern or len(pattern) > 4000:
            raise ToolException("搜索表达式为空、包含无效字符或超过长度限制。")
        extension = (file_type or "").lower().lstrip(".")
        if not 0 <= context <= 5 or (extension and not re.fullmatch(r"[a-z0-9]{1,16}", extension)):
            raise ToolException("上下文行数或文件类型无效。")
        extensions = _FILE_TYPES.get(extension, (extension,)) if extension else ()
        try:
            relative = workspace.relative_path(rel_path)
            with workspace.snapshot(relative, extensions=extensions, max_file_bytes=2 * 1024 * 1024) as snapshot:
                return _search_snapshot(workspace, snapshot, relative, pattern, extensions, context)
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except OSError as exc:
            raise ToolException("无法搜索指定工作区路径。") from exc

    @tool
    def read_file_slice(rel_path: str, start_line: int = 1, end_line: int = 120) -> str:
        """读取工作区内文本文件的指定行范围（默认 1~120 行）。"""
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
            raise ToolException(f"无法读取这个文件的文本。请提供可读文本或粘贴相关内容：{rel_path}") from exc
        except OSError as exc:
            raise ToolException(f"无法访问文件：{rel_path}") from exc
        start = max(1, start_line)
        end = min(len(lines), max(start, end_line))
        selected = lines[start - 1:end]
        if not any(line.strip() for line in selected):
            raise ToolException(f"指定行范围没有可读内容：{rel_path}")
        body = "\n".join(f"{i}: {line}" for i, line in enumerate(selected, start))
        return f"[{rel_path} 共 {len(lines)} 行，当前显示 {start}~{end} 行]\n{body}"[:4000]

    @tool
    def write_workspace_file(rel_path: str, content: str) -> str:
        """在工作区内创建或覆盖保存文件（例如生成报告、笔记或代码脚本）。"""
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
                if toolset_kind == "documents":
                    destination.replace_file(relative, content.encode("utf-8"), expected=None)
                else:
                    destination.write_text(relative, content)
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
        """返回 Python、TypeScript 或 Markdown 的声明和标题行号。"""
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
        """用唯一的旧文本块 old_block 替换为 new_block。多块按文件顺序。创建传 content，删除须匹配完整原文。"""
        if can_write is not None and not can_write():
            raise ToolException("请先核对工单要求的原文，随后再编辑。")
        if Path(rel_path).is_absolute():
            raise ToolException("补丁只接受工作区相对路径。")
        try:
            relative = workspace.relative_path(rel_path)
            with edit_lock:
                return apply_text_patch(workspace, relative, hunks or [], operation, content)
        except WorkspaceBoundaryError as exc:
            raise ToolException(str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise ToolException(f"无法编辑此文本文件：{rel_path}") from exc

    @tool
    def fetch_webpage_text(url: str) -> str:
        """读取用户在工单里明确提供或由 web_search 返回的公开 HTTP(S) 网页正文。"""
        return read_public_webpage(url, web_urls)

    @tool
    def web_search(query: str, max_results: int = 5) -> str:
        """在公开互联网检索资料，返回标题、链接与摘要，并允许随后用 fetch_webpage_text 精读结果页面。"""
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
        """在断网的只读工作区快照中执行命令，返回退出码与输出。"""
        if can_run_command is not None:
            try:
                allowed = can_run_command(command)
            except ToolException as exc:
                return command_refusal(command, str(exc))
            if allowed is not True:
                message = allowed if isinstance(allowed, str) and allowed else "本工单未授权执行此命令。"
                return command_refusal(command, message)
        if command_sandbox is not None:
            if command_timeout_s is None:
                return command_sandbox.execute(workspace, command)
            return command_sandbox.execute(workspace, command, timeout_s=command_timeout_s)
        return execute_workspace_command(workspace, command, timeout_s=command_timeout_s)

    # A staged task has exactly one output. Return control to the verifier on that tool call.
    write_workspace_file.return_direct = draft is not None
    read_tools = [list_workspace_dir, rg_search, read_file_slice, view_file_outline]
    for workspace_tool in [*read_tools, write_workspace_file, apply_patch, fetch_webpage_text, web_search]:
        workspace_tool.handle_tool_error = True
    if toolset_kind == "peer":
        return [list_workspace_dir, rg_search, read_file_slice]
    if toolset_kind == "engineering":
        return [*read_tools, write_workspace_file, apply_patch, run_workspace_command]
    research_tools = [*read_tools, write_workspace_file, fetch_webpage_text]
    if enable_web_search:
        research_tools.append(web_search)
    return research_tools
