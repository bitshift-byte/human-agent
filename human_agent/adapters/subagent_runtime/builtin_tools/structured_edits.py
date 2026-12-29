"""Bounded, syntax-checked text edits and source outlines."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from langchain_core.tools import ToolException
from pydantic import BaseModel
from tree_sitter import Language, Node, Parser
from tree_sitter_typescript import language_tsx, language_typescript

from ..command_sandbox import WorkspaceFiles

MAX_READ_BYTES = 4 * 1024 * 1024
_TYPESCRIPT = {".ts": Language(language_typescript()), ".tsx": Language(language_tsx())}
_PYTHON = {".py", ".pyi"}
_DECLARATIONS = {
    "class_declaration", "abstract_class_declaration", "function_declaration", "generator_function_declaration",
    "interface_declaration", "type_alias_declaration", "enum_declaration", "method_definition", "variable_declarator",
}


class PatchHunk(BaseModel):
    old_block: str
    new_block: str


def read_text(workspace: WorkspaceFiles, relative: Path) -> str:
    with workspace.open_file(relative) as stream:
        raw = stream.read(MAX_READ_BYTES + 1)
    if len(raw) > MAX_READ_BYTES:
        raise ToolException("该文件超过文本读取上限，请提供较小的文本文件。")
    return raw.decode("utf-8")


def _nodes(root: Node):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _validate_syntax(relative: Path, content: str) -> str:
    suffix = relative.suffix.lower()
    try:
        if suffix in _PYTHON:
            compile(content, str(relative), "exec", dont_inherit=True)
            return "Python 语法通过"
        if suffix == ".json":
            json.loads(content)
            return "JSON 语法通过"
        if suffix in _TYPESCRIPT:
            root = Parser(_TYPESCRIPT[suffix]).parse(content.encode("utf-8")).root_node
            if root.has_error:
                node = next((item for item in _nodes(root) if item.is_error or item.is_missing), root)
                raise SyntaxError(f"第 {node.start_point.row + 1} 行无法解析")
            return "TypeScript 语法通过"
    except (SyntaxError, ValueError, RecursionError) as exc:
        line = getattr(exc, "lineno", None)
        detail = getattr(exc, "msg", str(exc))
        where = f"第 {line} 行 " if line else ""
        raise ToolException(f"语法预检失败。{where}{detail}") from exc
    return "已完成文本校验"


def apply_text_patch(
    workspace: WorkspaceFiles, relative: Path, hunks: list[PatchHunk], operation: str, content: str | None,
) -> str:
    if len(hunks) > 32 or sum(len(item.old_block) + len(item.new_block) for item in hunks) > MAX_READ_BYTES:
        raise ToolException("补丁超出大小或块数限制。")
    if operation == "create":
        if hunks or content is None:
            raise ToolException("创建文件需要提供 content。")
        original = None
        updated = content
    else:
        if content is not None or not hunks:
            raise ToolException("修改或删除文件需要提供基于原文的 hunks。")
        original = read_text(workspace, relative)
        if operation == "delete":
            if len(hunks) != 1 or hunks[0].new_block or hunks[0].old_block != original.replace("\r\n", "\n"):
                raise ToolException("删除文件需要一个与当前文件原文完全一致的块，且 new_block 为空。")
            workspace.replace_file(relative, None, expected=original.encode("utf-8"))
            return f"已删除任务副本里的文件 {relative}。"
        updated = original
        cursor = 0
        for hunk in hunks:
            old, new = hunk.old_block, hunk.new_block
            if "\r\n" in original and "\n" not in original.replace("\r\n", ""):
                old = old.replace("\r\n", "\n").replace("\n", "\r\n")
                new = new.replace("\r\n", "\n").replace("\n", "\r\n")
            position = updated.find(old) if old else -1
            if position < cursor or updated.find(old, position + 1) >= 0:
                line_count = len(updated.splitlines())
                match_count = updated.count(old) if old else 0
                if match_count == 0:
                    detail = f"未找到匹配的 old_block（当前文件共 {line_count} 行）。"
                elif match_count > 1:
                    detail = f"old_block 在文件中匹配了 {match_count} 处（当前文件共 {line_count} 行）。"
                else:
                    detail = f"补丁块顺序与文件不一致（当前文件共 {line_count} 行）。"
                raise ToolException(f"{detail}请读取文件并补充唯一的原文上下文。")
            updated = updated[:position] + new + updated[position + len(old):]
            cursor = position + len(new)
        if updated == original:
            raise ToolException("补丁没有产生文件改动。")
    encoded = updated.encode("utf-8")
    if len(encoded) > MAX_READ_BYTES or "\0" in updated:
        raise ToolException("补丁结果超出文本范围。")
    verdict = _validate_syntax(relative, updated)
    workspace.replace_file(relative, encoded, expected=original.encode("utf-8") if original is not None else None)
    return f"已更新 {relative}。{verdict}。"


def _markdown_fence_marker(stripped: str) -> str:
    if not stripped or stripped[0] not in ("`", "~"):
        return ""
    ch = stripped[0]
    count = len(stripped) - len(stripped.lstrip(ch))
    return ch * count if count >= 3 else ""


def _is_markdown_heading(stripped: str) -> bool:
    if not stripped.startswith("#"):
        return False
    hashes = len(stripped) - len(stripped.lstrip("#"))
    if not (1 <= hashes <= 6):
        return False
    rest = stripped[hashes:]
    tail = rest.lstrip(" ")
    return rest.startswith(" ") and bool(tail) and not tail[0].isspace()


def file_outline(relative: Path, content: str) -> str:
    suffix = relative.suffix.lower()
    rows: list[tuple[int, str]] = []
    if suffix in _PYTHON:
        try:
            parsed = ast.parse(content)
        except (SyntaxError, ValueError) as exc:
            raise ToolException("Python 语法无法解析，请用 read_file_slice 检查。") from exc
        for node in ast.walk(parsed):
            if isinstance(node, ast.ClassDef):
                rows.append((node.lineno, f"class {node.name}"))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                rows.append((node.lineno, f"def {node.name}"))
    elif suffix in _TYPESCRIPT:
        root = Parser(_TYPESCRIPT[suffix]).parse(content.encode("utf-8")).root_node
        for node in _nodes(root):
            if node.type in _DECLARATIONS and (name := node.child_by_field_name("name")) and name.text:
                rows.append((node.start_point.row + 1, name.text.decode("utf-8", errors="replace")[:180]))
    elif suffix in {".md", ".markdown"}:
        fence = ""
        for number, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if marker := _markdown_fence_marker(stripped):
                if not fence:
                    fence = marker
                elif marker.startswith(fence) and stripped == marker:
                    fence = ""
            elif not fence and _is_markdown_heading(stripped):
                rows.append((number, stripped[:180]))
    return "\n".join(f"{number}: {label}" for number, label in sorted(rows)[:100]) or "未找到可列出的声明或标题。"
