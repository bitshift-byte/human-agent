"""Project scoped nerve events into the workspace's durable chat records."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from human_agent.contracts import (
    ActiveTaskItem, ChatApproval, ChatReply, ChatTurn, EventKind, NeuralEvent,
    compact_task_feedback, display_command_summary, display_tool_path, restore_legacy_plan_feedback,
)
from human_agent.ports import GraphStore


TURN_EVENT_KINDS = {
    EventKind.NEURON_ACTIVATED,
    EventKind.BRAIN_REPLY,
    EventKind.ORGAN_DISPATCH,
    EventKind.ORGAN_PROGRESS,
    EventKind.ORGAN_RESULT,
    EventKind.SPINAL_HOLD,
    EventKind.SPINAL_RELEASED,
}
_TOOL_TYPES = {"action", "command", "read", "search", "status", "verify", "web", "write"}
_CHAT_FEEDBACK_LIMIT = 180
_COMMAND_ACTIVITY = ("执行命令", "执行终端操作", "终端操作结束", "已完成 shell", "已完成 bash")
_PATH_ACTIVITY = (
    "读取文件", "写入文件", "修改文件", "查看目录", "核对原文", "更新工作树文件", "更新文件",
    "已完成 read", "已完成 edit", "已完成 list", "已完成 glob",
)


def _display_path(value: str, workspace: Path | None) -> str:
    return display_tool_path(value, workspace if Path(value).is_absolute() else None)


def display_tool_step(entry: dict[str, Any], workspace: Path | None) -> dict[str, Any]:
    tool = entry.get("tool")
    tool = tool if isinstance(tool, str) and tool in _TOOL_TYPES else "action"
    title = str(entry.get("title", "")).partition(" · ")[0]
    title = title if re.fullmatch(r"[\w -]{1,80}", title) else "使用工具"
    detail = str(entry.get("detail", ""))
    if tool == "command":
        detail = display_command_summary(detail)
    elif tool == "verify" and title != "核对原文":
        detail = detail if re.fullmatch(r"退出码 -?\d{1,10}", detail) else display_command_summary(detail)
    elif tool in {"read", "write", "verify"} or (
        tool == "search" and any(label in title for label in ("查看目录", "查找文件", "glob", "list"))
    ):
        paths = (_display_path(path, workspace) for path in detail.split("、", 7))
        detail = "、".join(path for path in paths if path)
    else:
        detail = ""
    status = entry.get("status")
    return {
        "id": entry["id"], "kind": "tool", "ts": entry.get("ts", ""),
        "tool": tool, "title": title, "detail": detail[:240],
        "status": "error" if status in ("error", "failed") else "running" if status == "running" else "done",
        **{key: entry[key] for key in ("step_id", "organ_name") if key in entry},
    }


def _display_activity(text: str, workspace: Path | None) -> str:
    label, separator, value = text.partition(" · ")
    if not separator:
        return text
    if any(action in label for action in _COMMAND_ACTIVITY):
        detail = display_command_summary(value)
    elif any(action in label for action in _PATH_ACTIVITY):
        detail = _display_path(value, workspace)
    elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", label):
        detail = _display_activity(value, workspace)
    else:
        detail = ""
    return f"{label} · {detail}" if detail else label


def display_task(task: dict[str, Any], workspace: Path | None) -> dict[str, Any]:
    return {
        **task,
        "feed": [display_tool_step(entry, workspace) for entry in task.get("feed", ())],
        "activity": [_display_activity(text, workspace) for text in task.get("activity", ())],
        "one_line_status": _display_activity(task["one_line_status"], workspace)
        if task["status"] in ("running", "held") else task["one_line_status"],
        "step_details": [
            {**step, "detail": _display_activity(step["detail"], workspace)} if step["status"] == "running" else step
            for step in task.get("step_details", ())
        ],
    }


def completion_feedback_preview(task: ActiveTaskItem, text: str) -> str:
    if task.step_details:
        return restore_legacy_plan_feedback(task, text) or text
    return compact_task_feedback(text, _CHAT_FEEDBACK_LIMIT) if len(text) > _CHAT_FEEDBACK_LIMIT else text


def project_turn(turn: ChatTurn, event: NeuralEvent, graph: GraphStore, workspace: Path | None = None) -> None:
    payload = event.payload
    match event.kind:
        case EventKind.NEURON_ACTIVATED:
            traversed = graph.get_synapses(payload["traversed_edges"])
            turn.activation = {
                **{key: payload[key] for key in ("cue_text", "seed_ids", "top_nodes", "traversed_edges", "elapsed_ms")},
                "synapses": [synapse.to_dict() for synapse in traversed],
            }
        case EventKind.BRAIN_REPLY:
            turn.replies.append(ChatReply(
                event.event_id, payload["text"], event.created_at, event.lamp.name.lower(),
                task_id=payload.get("task_id"), approval_id=payload.get("held_task_id"),
            ))
            if turn.status == "pending" and payload.get("reply_to") == turn.request_id:
                turn.status = "failed" if payload.get("failed") else "replied"
        case EventKind.ORGAN_DISPATCH | EventKind.ORGAN_PROGRESS | EventKind.ORGAN_RESULT:
            item = payload if event.kind == EventKind.ORGAN_DISPATCH else payload["task"]
            task = ActiveTaskItem(**display_task(item, workspace))
            for index, previous in enumerate(turn.tasks):
                if previous.task_id == task.task_id:
                    if event.kind == EventKind.ORGAN_PROGRESS and task.activity:
                        task.activity = [*previous.activity, task.activity[-1]]
                    elif event.kind == EventKind.ORGAN_RESULT:
                        task.activity = previous.activity
                    turn.tasks[index] = task
                    break
            else:
                turn.tasks.append(task)
        case EventKind.SPINAL_HOLD:
            turn.approvals.append(ChatApproval(
                payload["task_id"], payload["organ_name"], payload["user_request"], payload["instruction"],
                payload["reason"], event.created_at, parent_task_id=payload.get("parent_task_id"),
            ))
        case EventKind.SPINAL_RELEASED:
            for approval in turn.approvals:
                if approval.task_id == payload["task_id"]:
                    if payload.get("interrupted"):
                        approval.status = "interrupted"
                    else:
                        approval.status = "approved" if payload["approved"] else "rejected"
                    break
