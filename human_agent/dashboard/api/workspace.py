"""Project scoped nerve events into the workspace's durable chat records."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from human_agent.contracts import (
    ActiveTaskItem, ChatApproval, ChatReply, ChatTurn, EventKind, NeuralEvent,
    display_command_summary, display_tool_path, restore_legacy_plan_feedback, sanitize_tool_preview,
)
from human_agent.ports import GraphStore


TURN_EVENT_KINDS = {
    EventKind.NEURON_ACTIVATED,
    EventKind.LLM_TRACE,
    EventKind.BRAIN_REPLY,
    EventKind.ORGAN_DISPATCH,
    EventKind.ORGAN_PROGRESS,
    EventKind.ORGAN_RESULT,
    EventKind.SPINAL_HOLD,
    EventKind.SPINAL_RELEASED,
}
_TOOL_TYPES = {"action", "command", "read", "search", "status", "verify", "web", "write"}
_COMMAND_ACTIVITY = ("执行命令", "执行终端操作", "终端操作结束", "已完成 shell", "已完成 bash")
_PATH_ACTIVITY = (
    "读取文件", "写入文件", "修改文件", "查看目录", "核对原文", "更新工作树文件", "更新文件",
    "已完成 read", "已完成 edit", "已完成 list", "已完成 glob",
)
_STEP_LABEL_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_STEP_LABEL_REST = _STEP_LABEL_FIRST | frozenset("0123456789_-")


def _is_valid_tool_title(value: str) -> bool:
    return 1 <= len(value) <= 80 and all(ch.isalnum() or ch in {"_", " ", "-"} for ch in value)


def _is_exit_code_detail(value: str) -> bool:
    if not value.startswith("退出码 "):
        return False
    num = value[4:]
    if num.startswith("-"):
        num = num[1:]
    return 1 <= len(num) <= 10 and num.isdecimal()


def _is_step_label(value: str) -> bool:
    return 1 <= len(value) <= 40 and value[0] in _STEP_LABEL_FIRST and all(ch in _STEP_LABEL_REST for ch in value[1:])


def _display_path(value: str, workspace: Path | None) -> str:
    return display_tool_path(value, workspace if Path(value).is_absolute() else None)


def display_tool_step(entry: dict[str, Any], workspace: Path | None) -> dict[str, Any]:
    if entry.get("kind") == "note":
        note_text = sanitize_tool_preview(str(entry.get("text") or ""), limit=1200)
        note_title = " ".join(note_text.split())[:120]
        return {
            "id": entry["id"],
            "kind": "note",
            "ts": entry.get("ts", ""),
            "tool": "note",
            "title": note_title,
            "detail": "",
            "text": note_text,
            "status": "done",
            **{key: entry[key] for key in ("step_id", "organ_name", "span_id") if key in entry},
        }
    if entry.get("kind") == "thinking":
        think_text = sanitize_tool_preview(str(entry.get("text") or ""), limit=16000)
        is_running = entry.get("status") == "running"
        return {
            "id": entry["id"],
            "kind": "thinking",
            "ts": entry.get("ts", ""),
            "tool": "thinking",
            "title": "正在思考…" if is_running else "已思考",
            "detail": "",
            "text": think_text,
            "status": "running" if is_running else "done",
            **{key: entry[key] for key in ("step_id", "organ_name", "span_id") if key in entry},
        }
    tool = entry.get("tool")
    tool = tool if isinstance(tool, str) and tool in _TOOL_TYPES else "action"
    title = str(entry.get("title", "")).partition(" · ")[0]
    title = title if _is_valid_tool_title(title) else "使用工具"
    detail = str(entry.get("detail", ""))
    if tool == "command":
        detail = display_command_summary(detail)
    elif tool == "verify" and title != "核对原文":
        detail = detail if _is_exit_code_detail(detail) else display_command_summary(detail)
    elif tool in {"read", "write", "verify"} or (
        tool == "search" and any(label in title for label in ("查看目录", "查找文件", "glob", "list"))
    ):
        paths = (_display_path(path, workspace) for path in detail.split("、", 7))
        detail = "、".join(path for path in paths if path)
    else:
        detail = ""
    status = entry.get("status")
    projected: dict[str, Any] = {
        "id": entry["id"], "kind": "tool", "ts": entry.get("ts", ""),
        "tool": tool, "title": title, "detail": detail[:240],
        "status": "error" if status in ("error", "failed") else "running" if status == "running" else "done",
        **{key: entry[key] for key in ("step_id", "organ_name", "span_id") if key in entry},
    }
    if isinstance(entry.get("input"), str) and entry["input"].strip():
        projected["input"] = sanitize_tool_preview(entry["input"], limit=1500)
    if isinstance(entry.get("output"), str) and entry["output"].strip():
        projected["output"] = sanitize_tool_preview(entry["output"], limit=3000)
    duration = entry.get("duration_ms")
    if isinstance(duration, int) and not isinstance(duration, bool) and duration >= 0:
        projected["duration_ms"] = duration
    return projected


def _display_activity(text: str, workspace: Path | None) -> str:
    label, separator, value = text.partition(" · ")
    if not separator:
        return text
    if any(action in label for action in _COMMAND_ACTIVITY):
        detail = display_command_summary(value)
    elif any(action in label for action in _PATH_ACTIVITY):
        detail = _display_path(value, workspace)
    elif _is_step_label(label):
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
    return text


def _project_costs(turn: ChatTurn, event: NeuralEvent) -> None:
    # Acknowledgements can precede the actual task. Recompute on the final terminal event.
    metrics = turn.metrics
    for name in ("specialist_tokens", "review_tokens", "user_wait_ms", "end_to_end_ms"):
        metrics.pop(name, None)
    if turn.incomplete:
        return
    if turn.tasks and all(t.followup_timeline for t in turn.tasks):
        for name in ("specialist_tokens", "review_tokens"):
            tokens = [row.get(name) for task in turn.tasks for row in task.followup_timeline]
            if all(type(n) is int and n > 0 for n in tokens):
                metrics[name] = sum(tokens)
    try:
        start, end = datetime.fromisoformat(turn.created_at), datetime.fromisoformat(event.created_at)
        if end > start:
            metrics["end_to_end_ms"] = round((end - start).total_seconds() * 1000)
        if not turn.approvals or any(not a.resolved_at or a.status == "interrupted" for a in turn.approvals):
            return
        periods = sorted((datetime.fromisoformat(a.created_at), datetime.fromisoformat(a.resolved_at))
                         for a in turn.approvals)
        cursor, elapsed = start, 0.0
        for left, right in periods:
            if not start <= left <= right <= end:
                return
            elapsed += max(0.0, (right - max(cursor, left)).total_seconds())
            cursor = max(cursor, right)
        metrics["user_wait_ms"] = round(elapsed * 1000)
    except (TypeError, ValueError, OverflowError):
        # Malformed legacy timestamps cannot supply a usable duration.
        return


def project_turn(turn: ChatTurn, event: NeuralEvent, graph: GraphStore, workspace: Path | None = None) -> None:
    payload = event.payload
    if not turn.trace_id and event.trace_id:
        turn.trace_id = event.trace_id
    if event.kind == EventKind.USER_MESSAGE and not turn.root_span_id and event.span_id:
        turn.root_span_id = event.span_id
    match event.kind:
        case EventKind.NEURON_ACTIVATED:
            traversed = graph.get_synapses(payload["traversed_edges"])
            turn.activation = {
                **{key: payload[key] for key in ("cue_text", "seed_ids", "top_nodes", "traversed_edges", "elapsed_ms")},
                "synapses": [synapse.to_dict() for synapse in traversed],
            }
        case EventKind.LLM_TRACE:
            metrics = dict(turn.metrics)
            usage = payload.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            aliases = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens"}
            for key in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens"):
                val = usage.get(aliases.get(key, key), payload.get(key))
                if type(val) is int and val >= 0:
                    metrics[key] = metrics.get(key, 0) + val
                elif key == "total_tokens":
                    metrics["usage_incomplete"] = True
            # The compatibility client only reports usage for the final repair attempt.
            if payload.get("attempts", 1) != 1:
                metrics["usage_incomplete"] = True
            elapsed = payload.get("elapsed_ms") or payload.get("latency_ms")
            if isinstance(elapsed, (int, float)) and elapsed >= 0:
                metrics["elapsed_ms"] = round(float(metrics.get("elapsed_ms", 0)) + float(elapsed), 1)
            if model := payload.get("model"):
                metrics["model"] = str(model)
            turn.metrics = metrics
        case EventKind.BRAIN_REPLY:
            turn.replies.append(ChatReply(
                event.event_id, payload["text"], event.created_at, event.lamp.name.lower(),
                task_id=payload.get("task_id"), approval_id=payload.get("held_task_id"),
                dispatched_task_id=payload.get("dispatched_task_id"),
                trace_id=event.trace_id, span_id=event.span_id,
            ))
            if turn.status == "pending" and payload.get("reply_to") == turn.request_id:
                if payload.get("interrupted"):
                    turn.status = "interrupted"
                else:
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
            kind = payload.get("approval_kind")
            if kind not in ("generic", "merge", "git_baseline", "peer", "command"):
                kind = "generic"
            turn.approvals.append(ChatApproval(
                payload["task_id"], payload["organ_name"], payload["user_request"], payload["instruction"],
                payload["reason"], event.created_at, parent_task_id=payload.get("parent_task_id"),
                matched_rule=str(payload.get("matched_rule") or ""),
                approval_kind=kind,
                allow_session_grant=bool(payload.get("allow_session_grant", False)),
                trace_id=event.trace_id, span_id=event.span_id,
            ))
        case EventKind.SPINAL_RELEASED:
            for approval in turn.approvals:
                if approval.task_id == payload["task_id"]:
                    approval.resolved_at = approval.resolved_at or event.created_at
                    if payload.get("interrupted"):
                        approval.status = "interrupted"
                    else:
                        approval.status = "approved" if payload["approved"] else "rejected"
                    if feedback := payload.get("feedback"):
                        approval.decision_feedback = str(feedback)
                    if (scope := payload.get("grant_scope")) in ("once", "session_rule"):
                        approval.grant_scope = scope
                    break
    if event.kind in (EventKind.BRAIN_REPLY, EventKind.SPINAL_RELEASED, EventKind.SPINAL_HOLD,
                      EventKind.ORGAN_DISPATCH, EventKind.ORGAN_RESULT, EventKind.ORGAN_PROGRESS):
        _project_costs(turn, event)
