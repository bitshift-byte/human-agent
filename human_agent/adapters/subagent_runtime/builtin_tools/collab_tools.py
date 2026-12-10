"""Two bounded tools that give built-in specialists the plan's shared blackboard.

The board and the step note live outside the isolated worktree. These tools are bound to exactly
those two files, so they grant no wider workspace access.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from langchain_core.tools import ToolException, tool

_MAX_BOARD_BYTES = 12 * 1024
_MAX_NOTE_CHARS = 600
_NOTE_FILE_LIMIT = 3 * 1024
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _regular_fd(path: Path, flags: int) -> int:
    fd = os.open(path, flags | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("not a regular single-link file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def build_collab_tools(board_path: str | None, notes_path: str | None) -> list[Any]:
    tools: list[Any] = []
    if board_path:
        board = Path(board_path)

        @tool
        def read_collab_board() -> str:
            """读取本次编排的协作看板：各步骤的专员、负责范围、状态，以及同伴已发布的共享契约与交接备忘。"""
            try:
                fd = _regular_fd(board, os.O_RDONLY)
            except OSError as exc:
                raise ToolException("协作看板暂时无法读取。") from exc
            with os.fdopen(fd, "rb") as source:
                return source.read(_MAX_BOARD_BYTES).decode("utf-8", "replace")

        tools.append(read_collab_board)
    if notes_path:
        notes = Path(notes_path)

        @tool
        def post_collab_note(note: str) -> str:
            """向协作看板发布一条备忘。确定跨模块接口（路由、字段名、类型、文件约定）或完成里程碑后立即发布，同伴会读到。每条不超过 600 字。"""
            text = " ".join(part.strip() for part in note.splitlines() if part.strip())[:_MAX_NOTE_CHARS]
            if not text or any(ord(ch) < 32 and ch not in "\t" for ch in text):
                raise ToolException("备忘需要是可读的文字。")
            try:
                fd = _regular_fd(notes, os.O_WRONLY | os.O_APPEND)
            except OSError as exc:
                raise ToolException("备忘文件暂时无法写入。") from exc
            with os.fdopen(fd, "ab") as target:
                if os.fstat(target.fileno()).st_size >= _NOTE_FILE_LIMIT:
                    raise ToolException("本步骤的备忘已满，请合并要点后在最终结论里说明。")
                target.write(text.encode("utf-8") + b"\n")
            return "已发布到协作看板。"

        tools.append(post_collab_note)
    for collab_tool in tools:
        collab_tool.handle_tool_error = True
    return tools
