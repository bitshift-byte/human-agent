"""Read-only HTTP routes exposing trace call trees and evaluation summary statistics."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from human_agent.core.evaluation import build_trace_tree, group_events_into_traces, summarize_traces

from .http_transport import is_identifier, send_json

if TYPE_CHECKING:
    from .server import DashboardServer

logger = logging.getLogger(__name__)
_MAX_TAIL_BYTES = 16 * 1024 * 1024
_MAX_LINES = 20_000
_TRACE_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:_-")


def _is_valid_trace_id(value: str) -> bool:
    return 1 <= len(value) <= 128 and all(ch in _TRACE_ID_CHARS for ch in value)


def read_tail_events(jsonl_path: Path | None, *, max_bytes: int = _MAX_TAIL_BYTES, max_lines: int = _MAX_LINES) -> list[dict[str, Any]]:
    """Bounded tail reader over neural_events.jsonl; skips truncated or corrupt lines safely."""
    if jsonl_path is None or jsonl_path.is_symlink() or not jsonl_path.is_file():
        return []
    try:
        size = jsonl_path.stat().st_size
        with jsonl_path.open("rb") as fh:
            truncated = size > max_bytes
            if truncated:
                fh.seek(size - max_bytes)
            raw = fh.read()
    except OSError:
        logger.debug("Could not read trace log %s", jsonl_path)
        return []
    lines = raw.splitlines()
    if truncated and lines:
        lines = lines[1:]
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    events: list[dict[str, Any]] = []
    for line in lines:
        if not line:
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def _collect_turns_map(server: DashboardServer, session_id: str | None) -> dict[tuple[str, str], dict[str, Any]]:
    if server._history is None:
        return {}
    result: dict[tuple[str, str], dict[str, Any]] = {}
    session_ids = [session_id] if session_id else [s.session_id for s in server._history.list_sessions()[:12]]
    for sid in session_ids:
        for turn in server._history.list_turns(sid, 100):
            result[(turn.session_id, turn.request_id)] = server._display_turn(turn)
    return result


def _event_matches_trace(ev: dict[str, Any], trace_id: str) -> bool:
    if str(ev.get("trace_id") or "") == trace_id:
        return True
    if trace_id.startswith("legacy:"):
        _, _, rest = trace_id.partition("legacy:")
        sid, _, rid = rest.partition(":")
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        return str(payload.get("session_id") or "") == sid and str(payload.get("request_id") or payload.get("reply_to") or "") == rid
    return False


async def handle_trace_routes(
    server: DashboardServer,
    writer: asyncio.StreamWriter,
    method: str,
    path: str,
    query: dict[str, list[str]],
) -> bool:
    if path != "/api/traces" and not path.startswith("/api/traces/"):
        return False
    if method != "GET":
        await send_json(writer, 405, {"error": "追踪接口仅支持 GET 查询。"})
        return True
    jsonl_path = server._logs_dir / "neural_events.jsonl" if server._logs_dir is not None else None

    if path == "/api/traces":
        raw_sid = query.get("session_id", [""])[0]
        if raw_sid and not is_identifier(raw_sid):
            await send_json(writer, 400, {"error": "无效的会话编号"})
            return True
        try:
            limit = min(200, max(1, int(query.get("limit", ["30"])[0])))
        except ValueError:
            await send_json(writer, 400, {"error": "无效的 limit 参数"})
            return True
        events = await asyncio.to_thread(read_tail_events, jsonl_path)
        turns_map = _collect_turns_map(server, raw_sid or None)
        traces = group_events_into_traces(events, turns_by_key=turns_map, session_id=raw_sid or None, limit=limit)
        stats = summarize_traces(traces)
        await send_json(writer, 200, {"traces": traces, "stats": stats})
        return True

    if path == "/api/traces/by-turn":
        session_id = query.get("session_id", [""])[0]
        request_id = query.get("request_id", [""])[0]
        if not (is_identifier(session_id) and is_identifier(request_id)):
            await send_json(writer, 400, {"error": "请提供有效的会话编号和消息编号"})
            return True
        turn_obj = server._history.get_turn(session_id, request_id) if server._history else None
        turn_dict = server._display_turn(turn_obj) if turn_obj is not None else None
        events = await asyncio.to_thread(read_tail_events, jsonl_path)
        target_tid = turn_obj.trace_id if turn_obj and turn_obj.trace_id else ""
        matched = [
            ev for ev in events
            if (target_tid and str(ev.get("trace_id") or "") == target_tid)
            or (
                isinstance(ev.get("payload"), dict)
                and str(ev["payload"].get("session_id") or "") == session_id
                and str(ev["payload"].get("request_id") or ev["payload"].get("reply_to") or "") == request_id
            )
        ]
        if not matched and turn_dict is None:
            await send_json(writer, 404, {"error": "未找到该回合的调用链记录"})
            return True
        tree = build_trace_tree(matched, turn=turn_dict)
        await send_json(writer, 200, tree)
        return True

    trace_id = path.removeprefix("/api/traces/")
    if not _is_valid_trace_id(trace_id):
        await send_json(writer, 400, {"error": "无效的 trace_id"})
        return True
    events = await asyncio.to_thread(read_tail_events, jsonl_path)
    matched = [ev for ev in events if _event_matches_trace(ev, trace_id)]
    turn_dict: dict[str, Any] | None = None
    if server._history is not None:
        if matched:
            for ev in matched:
                payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                sid, rid = str(payload.get("session_id") or ""), str(payload.get("request_id") or payload.get("reply_to") or "")
                if sid and rid:
                    found = server._history.get_turn(sid, rid)
                    if found is not None:
                        turn_dict = server._display_turn(found)
                        break
        elif trace_id.startswith("legacy:"):
            _, _, rest = trace_id.partition("legacy:")
            sid, _, rid = rest.partition(":")
            if is_identifier(sid) and is_identifier(rid):
                found = server._history.get_turn(sid, rid)
                if found is not None:
                    turn_dict = server._display_turn(found)
    if not matched and turn_dict is None:
        await send_json(writer, 404, {"error": "未找到对应的调用链记录"})
        return True
    tree = build_trace_tree(matched, turn=turn_dict)
    await send_json(writer, 200, tree)
    return True
