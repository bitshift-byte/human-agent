"""Session, workspace, chat, attachment, approval, task cancellation, and task-file HTTP route handlers."""

from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from human_agent.adapters.subagent_runtime.command_sandbox import RollbackConflictError, WorkspaceRollbackStore
from human_agent.contracts import (
    DEFAULT_SESSION_ID, ChatTurn, EventKind, NeuralEvent, SignalLamp, new_span_id, new_trace_id,
)

from .http_transport import is_identifier, send_json, serve_sse, serve_task_file

if TYPE_CHECKING:
    from .server import DashboardServer

logger = logging.getLogger(__name__)
MAX_ATTACHMENT_DECODED_BYTES = 6 * 1024 * 1024
ALLOWED_ATTACHMENT_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".txt", ".md", ".markdown", ".json", ".csv", ".log", ".yaml", ".yml", ".xml", ".pdf",
    ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".sql", ".sh",
})
IGNORED_WORKSPACE_DIRS = frozenset({
    ".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    "dist", "build", "target", ".human-agent-worktrees", "data",
})
_SAFE_FILENAME_ASCII = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def _sanitize_attachment_name(raw_name: str) -> str:
    out: list[str] = []
    prev_replaced = False
    for ch in Path(raw_name).name:
        if ch in _SAFE_FILENAME_ASCII or ("\u4e00" <= ch <= "\u9fff"):
            out.append(ch)
            prev_replaced = False
        elif not prev_replaced:
            out.append("_")
            prev_replaced = True
    return "".join(out)[:80] or "attachment"


def list_workspace_files(workspace_dir: Path | None, query: str, limit: int) -> list[dict[str, Any]]:
    if workspace_dir is None or not workspace_dir.is_dir():
        return []
    needle = query.strip().casefold()
    matches: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(workspace_dir):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in IGNORED_WORKSPACE_DIRS and not d.startswith(".")
        )
        rel_dir = Path(dirpath).relative_to(workspace_dir)
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            rel = str(rel_dir / fname) if str(rel_dir) != "." else fname
            if needle and needle not in rel.casefold():
                continue
            matches.append({"path": rel, "name": fname})
            if len(matches) >= limit:
                return matches
    return matches


def enqueue_turn(server: DashboardServer, turn: ChatTurn, source: str) -> None:
    assert server._history is not None
    if not turn.trace_id:
        turn.trace_id = new_trace_id()
    if not turn.root_span_id:
        turn.root_span_id = new_span_id()
    try:
        server._bus.emit_nowait(NeuralEvent(
            EventKind.USER_MESSAGE, SignalLamp.YELLOW, source, {
                "text": turn.effective_text, "session_id": turn.session_id, "request_id": turn.request_id,
                **({"attachments": turn.attachments} if turn.attachments else {}),
            },
            trace_id=turn.trace_id, span_id=turn.root_span_id,
        ))
    except asyncio.QueueFull:
        turn.status = "failed"
        turn.error = "消息队列已满，请稍后重发。"
        server._history.save_turn(turn)
    server._broadcast_session(turn.session_id)
    server._broadcast("turn", server._display_turn(turn), session_id=turn.session_id)


async def handle_session_routes(
    server: DashboardServer,
    writer: asyncio.StreamWriter,
    method: str,
    path: str,
    query: dict[str, list[str]],
    data: dict[str, Any],
) -> bool:
    """Handle sessions, workspace files/events, chat, approvals, task cancel, and task files."""
    if server._history is not None:
        if method == "GET" and path == "/api/workspace/events":
            session_id = query.get("session_id", [""])[0]
            if session_id and not is_identifier(session_id):
                await send_json(writer, 400, {"error": "无效的会话编号"})
                return True
            await serve_sse(server, writer, session_id)
            return True
        if method == "GET" and path == "/api/sessions":
            await send_json(writer, 200, {
                "sessions": [session.to_dict() for session in server._history.list_sessions()],
                "default_workspace": str(server._workspace_dir) if server._workspace_dir is not None else "",
            })
            return True
        if method == "POST" and path == "/api/sessions":
            if server._workspace_error is not None:
                await send_json(writer, 503, {"error": server._workspace_error})
                return True
            session_id = data.get("session_id", uuid4().hex)
            if not is_identifier(session_id) or session_id == DEFAULT_SESSION_ID:
                await send_json(writer, 400, {"error": "无效的会话编号"})
                return True
            session, created = server._history.create_session(session_id)
            if created:
                server._broadcast("session", session.to_dict())
            await send_json(writer, 201 if created else 200, {"session": session.to_dict()})
            return True
        if method == "GET" and path == "/api/sessions/search":
            q = query.get("q", [""])[0]
            limit_raw = query.get("limit", ["20"])[0]
            limit = max(1, min(50, int(limit_raw))) if limit_raw.isdigit() else 20
            results = server._history.search_sessions(q, limit=limit)
            await send_json(writer, 200, {"results": results})
            return True
        if method == "POST" and path.startswith("/api/sessions/") and path.endswith("/attachments"):
            session_id = path.removeprefix("/api/sessions/").removesuffix("/attachments")
            await _handle_upload_attachment(server, writer, session_id, data)
            return True
        if method == "PATCH" and path.startswith("/api/sessions/"):
            session_id = path.removeprefix("/api/sessions/")
            if not is_identifier(session_id):
                await send_json(writer, 400, {"error": "无效的会话编号"})
                return True
            title = data.get("title") if isinstance(data.get("title"), str) else None
            pinned = data.get("pinned") if isinstance(data.get("pinned"), bool) else None
            workspace_root: str | None = None
            if "workspace_root" in data:
                raw_ws = data.get("workspace_root")
                if not isinstance(raw_ws, str):
                    await send_json(writer, 400, {"error": "无效的工作区路径"})
                    return True
                resolver = getattr(getattr(server._brain, "_organ_state", None), "scope_resolver", None)
                if resolver is not None:
                    validated, error = resolver.validate_session_workspace(raw_ws)
                    if validated is None:
                        await send_json(writer, 400, {"error": error})
                        return True
                    workspace_root = validated
                else:
                    workspace_root = raw_ws.strip()
            updated = server._history.update_session(
                session_id, title=title, pinned=pinned, workspace_root=workspace_root,
            )
            if updated is None:
                await send_json(writer, 404, {"error": "找不到会话"})
            else:
                server._broadcast("session", updated.to_dict())
                await send_json(writer, 200, {"session": updated.to_dict()})
            return True
        if method == "DELETE" and path.startswith("/api/sessions/"):
            await _delete_session(server, writer, path.removeprefix("/api/sessions/"))
            return True
        if method == "GET" and path.startswith("/api/sessions/"):
            session_id = path.removeprefix("/api/sessions/")
            before = query.get("before", [None])[0]
            if before is not None and (
                not (1 <= len(before) <= 18 and before.isascii() and before.isdecimal()) or int(before) == 0
            ):
                await send_json(writer, 400, {"error": "无效的分页位置"})
                return True
            page = server._session_page(session_id, int(before) if before is not None else None)
            if page["session"] is None:
                await send_json(writer, 404, {"error": "找不到会话"})
            else:
                await send_json(writer, 200, page)
            return True

    if method == "GET" and path == "/api/workspace/files":
        q = query.get("q", [""])[0]
        limit_raw = query.get("limit", ["30"])[0]
        limit = max(1, min(100, int(limit_raw))) if limit_raw.isdigit() else 30
        sid = query.get("session_id", [""])[0]
        target_ws = server._workspace_dir
        if sid and server._history is not None and is_identifier(sid):
            session = server._history.get_session(sid)
            if session is not None and session.workspace_root:
                target_ws = Path(session.workspace_root)
        files = await asyncio.to_thread(list_workspace_files, target_ws, q, limit)
        await send_json(writer, 200, {"files": files})
        return True

    if method == "POST" and path.startswith("/api/tasks/") and path.endswith("/cancel"):
        task_id = path.removeprefix("/api/tasks/").removesuffix("/cancel")
        if not is_identifier(task_id):
            await send_json(writer, 400, {"error": "无效的任务编号"})
            return True
        result = server._brain.cancel_task(task_id)
        await send_json(writer, 200, result)
        return True

    if method == "POST" and path.startswith("/api/tasks/") and path.endswith("/rollback"):
        task_id = path.removeprefix("/api/tasks/").removesuffix("/rollback")
        if not is_identifier(task_id):
            await send_json(writer, 400, {"error": "无效的任务编号"})
            return True
        if server._workspace_dir is None:
            await send_json(writer, 400, {"error": "当前服务未挂载工作区目录。"})
            return True
        try:
            result = await asyncio.to_thread(
                WorkspaceRollbackStore(server._workspace_dir).rollback_task,
                task_id,
                force=bool(data.get("force")),
            )
        except FileNotFoundError as exc:
            await send_json(writer, 404, {"error": str(exc)})
            return True
        except RollbackConflictError as exc:
            await send_json(writer, 409, {"error": str(exc), "conflicts": exc.conflicts})
            return True
        except (OSError, ValueError) as exc:
            await send_json(writer, 400, {"error": str(exc)})
            return True
        await send_json(writer, 200, result)
        return True

    if method == "POST" and path.startswith("/api/turns/") and path.endswith("/cancel"):
        request_id = path.removeprefix("/api/turns/").removesuffix("/cancel")
        if not is_identifier(request_id):
            await send_json(writer, 400, {"error": "无效的请求编号"})
            return True
        session_id = data.get("session_id")
        if session_id is not None and not is_identifier(session_id):
            await send_json(writer, 400, {"error": "无效的会话编号"})
            return True
        result = server._brain.cancel_turn(request_id, session_id)
        await send_json(writer, 200 if result["ok"] else 409, result)
        return True

    if method == "GET" and path.startswith("/api/task-files/"):
        await serve_task_file(server, writer, path, inline=(query.get("inline") == ["1"]))
        return True

    if method == "POST" and path == "/api/chat":
        await _handle_chat(server, writer, data)
        return True

    if method == "POST" and path == "/api/approve":
        await _handle_approve(server, writer, data)
        return True

    return False


async def _delete_session(server: DashboardServer, writer: asyncio.StreamWriter, session_id: str) -> None:
    assert server._history is not None
    if not is_identifier(session_id):
        await send_json(writer, 400, {"error": "无效的会话编号"})
        return
    await server._brain.wait_for_memory_writes(session_id)
    if server._brain.session_busy(session_id):
        await send_json(writer, 409, {"error": "请先停止正在生成的回复或处理这段对话中的任务。"})
        return
    if server._consolidator.running:
        await send_json(writer, 409, {"error": "正在整理记忆，请在复盘结束后重试。"})
        return
    if server._skill_evolution is not None and server._history.get_session(session_id):
        try:
            server._skill_evolution.close_session(session_id)
        except OSError:
            logger.exception("Cannot revoke learned skills for %s", session_id)
            await send_json(writer, 503, {"error": "暂时无法移除该会话的技能，请稍后重试。"})
            return
    deleted = server._history.delete_session(session_id)
    if not deleted:
        await send_json(writer, 404, {"error": "找不到会话"})
    else:
        server._brain.discard_session(session_id)
        if server._im_gateway is not None:
            server._im_gateway.discard_session(session_id)
        for events in (server._conversation, server._recent_events):
            kept = [ev for ev in events if ev["payload"].get("session_id") != session_id]
            events.clear()
            events.extend(kept)
        for drafts in (server._reply_drafts, server._reply_thinking, server._task_drafts, server._task_thinking):
            for key in list(drafts):
                if key[0] == session_id:
                    drafts.pop(key)
        if server._proactive_store is not None:
            server._proactive_store.close_session(session_id)
            server._brain.refresh_proactive_eligibility()
        server._broadcast("session_deleted", {"session_id": session_id})
        await send_json(writer, 200, {"ok": True, "session_id": session_id})


async def _handle_chat(server: DashboardServer, writer: asyncio.StreamWriter, data: dict[str, Any]) -> None:
    if server._history is not None:
        await _submit_chat(server, writer, data)
        return
    text = str(data.get("text", "")).strip()
    if text:
        request_id = data.get("request_id", "")
        payload = {"text": text}
        if isinstance(request_id, str) and 0 < len(request_id) <= 64:
            if request_id in server._chat_requests:
                if server._chat_requests[request_id] != text:
                    await send_json(writer, 409, {"error": "这条请求编号已用于另一条消息"})
                else:
                    await send_json(writer, 200, {"ok": True})
                return
            payload["request_id"] = request_id
        await server._bus.publish(
            NeuralEvent(
                kind=EventKind.USER_MESSAGE,
                lamp=SignalLamp.YELLOW,
                source="web_dashboard",
                payload=payload,
            )
        )
        if "request_id" in payload:
            server._chat_requests[request_id] = text
            if len(server._chat_requests) > 512:
                server._chat_requests.pop(next(iter(server._chat_requests)))
    await send_json(writer, 200, {"ok": True})


async def _submit_chat(server: DashboardServer, writer: asyncio.StreamWriter, data: dict[str, Any]) -> None:
    assert server._history is not None
    if server._workspace_error is not None:
        await send_json(writer, 503, {"error": server._workspace_error})
        return
    requested_session = data.get("session_id")
    text = data.get("text")
    request_id = data.get("request_id")
    if requested_session is None:
        session_id = DEFAULT_SESSION_ID
        if not isinstance(request_id, str) or not 0 < len(request_id) <= 64:
            request_id = uuid4().hex
        if not isinstance(text, str) or not text.strip():
            await send_json(writer, 200, {"ok": True})
            return
    else:
        if not (is_identifier(requested_session) and is_identifier(request_id)):
            await send_json(writer, 400, {"error": "请提供有效的会话编号和消息编号"})
            return
        session_id = requested_session
    if not isinstance(text, str) or not text.strip() or len(text) > 120_000:
        await send_json(writer, 400, {"error": "请输入 1 至 120000 个字符的消息"})
        return
    if requested_session is None:
        server._history.create_session(session_id, "原看板对话")
    elif server._history.get_session(session_id) is None:
        await send_json(writer, 404, {"error": "找不到会话"})
        return
    text = text.strip()
    raw_attachments = data.get("attachments")
    attachments: list[dict[str, Any]] = []
    if isinstance(raw_attachments, list):
        for entry in raw_attachments[:6]:
            if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str) and isinstance(entry.get("name"), str):
                attachments.append({
                    "attachment_id": str(entry.get("attachment_id") or ""),
                    "name": str(entry["name"])[:120],
                    "rel_path": str(entry["rel_path"])[:260],
                    "mime": str(entry.get("mime") or "application/octet-stream")[:80],
                    "size": int(entry.get("size") or 0),
                })
    turn, created = server._history.add_turn(ChatTurn(
        session_id, request_id, text, attachments=attachments,
        trace_id=new_trace_id(), root_span_id=new_span_id(),
    ))
    if turn.user_text != text:
        await send_json(writer, 409, {"error": "这条消息编号已用于另一条消息"})
        return
    if created:
        enqueue_turn(server, turn, "web_dashboard")
    await send_json(writer, 200, {"ok": True, "turn": server._display_turn(turn)})


async def _handle_approve(server: DashboardServer, writer: asyncio.StreamWriter, data: dict[str, Any]) -> None:
    approved = data.get("approved")
    task_id = data.get("task_id")
    session_id = data.get("session_id")
    if session_id is not None and server._workspace_error is not None:
        await send_json(writer, 503, {"error": server._workspace_error})
        return
    if type(approved) is not bool or not isinstance(task_id, str) or not task_id:
        await send_json(writer, 400, {"error": "请提供任务号和审批决定"})
        return
    holds = server._brain.get_status_snapshot()["held_approvals"]
    hold = next(
        (item for item in holds if item["task_id"] == task_id
         and (session_id is None or item.get("session_id") == session_id)),
        None,
    )
    if task_id in server._pending_approvals or hold is None:
        await send_json(writer, 409, {"error": "任务已处理或不在等待审批"})
        return
    if hold["matched_rule"] != "proactive_action":
        server._pending_approvals.add(task_id)
    feedback = data.get("feedback")
    grant_scope = data.get("grant_scope")
    approval_payload: dict[str, Any] = {"task_id": task_id, "approved": approved}
    if isinstance(feedback, str) and feedback.strip():
        approval_payload["feedback"] = feedback.strip()[:500]
    if grant_scope in ("once", "session_rule"):
        approval_payload["grant_scope"] = grant_scope
    trace_kwargs: dict[str, str] = {}
    if server._history is not None and isinstance(hold.get("session_id"), str) and isinstance(hold.get("request_id"), str):
        turn = server._history.get_turn(hold["session_id"], hold["request_id"])
        if turn is not None:
            matched = next((a for a in turn.approvals if a.task_id == task_id), None)
            trace_id = (matched.trace_id if matched else "") or turn.trace_id
            parent_span = (matched.span_id if matched else "") or turn.root_span_id
            if trace_id:
                trace_kwargs = {"trace_id": trace_id, "parent_span_id": parent_span, "span_id": new_span_id()}
    try:
        await server._bus.publish(NeuralEvent(
            kind=EventKind.APPROVAL_RESOLVED,
            lamp=SignalLamp.RED,
            source="human_chairman",
            payload=approval_payload,
            **trace_kwargs,
        ))
    except Exception:
        server._pending_approvals.discard(task_id)
        raise
    await send_json(writer, 200, {"ok": True})


async def _handle_upload_attachment(
    server: DashboardServer, writer: asyncio.StreamWriter, session_id: str, data: dict[str, Any],
) -> None:
    if not is_identifier(session_id):
        await send_json(writer, 400, {"error": "无效的会话编号"})
        return
    if server._workspace_dir is None:
        await send_json(writer, 503, {"error": "当前未配置工作区目录"})
        return
    raw_name = str(data.get("name") or "").strip()
    raw_b64 = data.get("content_base64")
    if not raw_name or not isinstance(raw_b64, str) or not raw_b64:
        await send_json(writer, 400, {"error": "请提供文件名和内容"})
        return
    safe_name = _sanitize_attachment_name(raw_name)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_ATTACHMENT_EXTS:
        await send_json(writer, 400, {"error": f"暂不支持上传 {ext or '无后缀'} 类型文件"})
        return
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except Exception:
        await send_json(writer, 400, {"error": "附件编码无效"})
        return
    if not 0 < len(decoded) <= MAX_ATTACHMENT_DECODED_BYTES:
        await send_json(writer, 413, {"error": "单个附件不能超过 6 MiB"})
        return
    attachment_id = uuid4().hex[:12]
    target_dir = (server._workspace_dir / "data" / "attachments" / session_id).resolve()
    if not target_dir.is_relative_to(server._workspace_dir):
        await send_json(writer, 400, {"error": "无效的存储路径"})
        return
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = (target_dir / f"{attachment_id}_{safe_name}").resolve()
    if not target_file.is_relative_to(target_dir):
        await send_json(writer, 400, {"error": "无效的文件名"})
        return
    await asyncio.to_thread(target_file.write_bytes, decoded)
    rel_path = str(target_file.relative_to(server._workspace_dir))
    mime, _ = mimetypes.guess_type(safe_name)
    await send_json(writer, 201, {
        "attachment": {
            "attachment_id": attachment_id,
            "name": safe_name,
            "rel_path": rel_path,
            "mime": str(data.get("mime") or mime or "application/octet-stream")[:80],
            "size": len(decoded),
        }
    })
