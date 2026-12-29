"""Pure trace-tree assembly and evaluation summary statistics (zero I/O)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

_KIND_META: dict[str, tuple[str, str]] = {
    "user_message": ("turn", "用户消息"),
    "neuron_activated": ("activation", "记忆与神经元激活"),
    "desktop_assembled": ("desktop", "上下文桌面组装"),
    "llm_trace": ("llm", "总管模型决策"),
    "organ_dispatch": ("organ", "专员派单"),
    "organ_progress": ("organ", "专员执行进度"),
    "organ_result": ("organ", "专员执行完成"),
    "spinal_hold": ("approval", "脊髓审批挂起"),
    "approval_resolved": ("approval", "审批决定提交"),
    "spinal_released": ("approval", "审批恢复执行"),
    "synapse_updated": ("synapse", "突触权重更新"),
    "brain_reply": ("reply", "总管回复"),
    "board_updated": ("plan_step", "协作看板更新"),
    "sleep_report": ("event", "夜间记忆整理"),
    "cron_tick": ("event", "心跳检查"),
    "observation_received": ("event", "外部观察信号"),
    "proactive_thought": ("event", "主动感知思考"),
}
_TERMINAL_ERROR_STATUSES = frozenset({"failed", "error"})
_STAGE_KEYS = ("activation_ms", "llm_ms", "organ_ms", "approval_wait_ms", "review_ms")


def _parse_ts(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _diff_ms(start: datetime | None, end: datetime | None) -> float:
    if start is None or end is None:
        return 0.0
    return max(0.0, round((end - start).total_seconds() * 1000.0, 2))


def _safe_int(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _safe_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return round(float(value), 2)
    return None


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (len(sorted_vals) - 1) * pct
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(sorted_vals[low], 2)
    weight = rank - low
    return round(sorted_vals[low] * (1.0 - weight) + sorted_vals[high] * weight, 2)


def _extract_tokens(payload: Mapping[str, Any]) -> dict[str, int]:
    usage = payload.get("usage")
    usage_map = usage if isinstance(usage, Mapping) else {}
    aliases = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens"}
    out: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens"):
        raw = usage_map.get(key)
        if raw is None and key in aliases:
            raw = usage_map.get(aliases[key])
        if raw is None:
            raw = payload.get(key)
        val = _safe_int(raw)
        if val is not None:
            out[key] = val
    return out


def _merge_tokens(target: dict[str, int], extra: Mapping[str, int]) -> None:
    for key, val in extra.items():
        if val >= 0:
            target[key] = target.get(key, 0) + val


def _event_identity(ev: Mapping[str, Any]) -> tuple[str, str]:
    payload = ev.get("payload")
    p = payload if isinstance(payload, Mapping) else {}
    session_id = str(p.get("session_id") or "")
    request_id = str(p.get("request_id") or p.get("reply_to") or "")
    return session_id, request_id


def _trace_group_key(ev: Mapping[str, Any]) -> str:
    tid = str(ev.get("trace_id") or "").strip()
    if tid:
        return tid
    sid, rid = _event_identity(ev)
    if sid and rid:
        return f"legacy:{sid}:{rid}"
    if rid:
        return f"legacy::{rid}"
    return f"legacy-ev:{ev.get('event_id', 'unknown')}"


def _event_node_status(kind: str, payload: Mapping[str, Any], lamp: str) -> str:
    if payload.get("error") or payload.get("failed") is True:
        return "error"
    if kind == "spinal_hold":
        return "held"
    if kind == "organ_result":
        if payload.get("success") is False:
            return "error"
        return "ok"
    if kind == "organ_dispatch":
        return "running"
    if kind == "organ_progress":
        task = payload.get("task") if isinstance(payload.get("task"), Mapping) else {}
        st = str(task.get("status") or "")
        if st in _TERMINAL_ERROR_STATUSES:
            return "error"
        if st == "cancelled":
            return "cancelled"
        if st == "held":
            return "held"
        if st == "completed":
            return "ok"
        return "running"
    if kind == "spinal_released":
        if payload.get("interrupted"):
            return "cancelled"
        return "ok" if payload.get("approved") else "error"
    if lamp == "red":
        return "error"
    return "ok"


def _event_name(kind: str, payload: Mapping[str, Any]) -> str:
    _, base = _KIND_META.get(kind, ("event", kind))
    if kind == "user_message":
        text = " ".join(str(payload.get("text") or "").split())
        return f"用户：{text[:36]}" if text else base
    if kind == "llm_trace":
        action = str(payload.get("parsed_action") or "")
        organ = str(payload.get("target_organ") or "")
        if action:
            return f"决策 · {action}" + (f" → {organ}" if organ else "")
        return base
    if kind in ("organ_dispatch", "organ_progress", "organ_result"):
        task = payload.get("task") if isinstance(payload.get("task"), Mapping) else payload
        name = str(task.get("organ_name") or payload.get("organ_name") or payload.get("organ_id") or "专员")
        if kind == "organ_result":
            return f"{name} · 完成" if payload.get("success") is not False else f"{name} · 失败"
        if kind == "organ_progress":
            status = str(task.get("one_line_status") or "执行中")
            return f"{name} · {status[:28]}"
        return f"{name}"
    if kind == "spinal_hold":
        rule = str(payload.get("matched_rule") or "")
        return f"审批挂起 · {rule}" if rule else base
    if kind == "spinal_released":
        if payload.get("interrupted"):
            return "审批中断取消"
        return "审批通过" if payload.get("approved") else "审批拒绝"
    if kind == "brain_reply":
        text = " ".join(str(payload.get("text") or "").split())
        return f"回复：{text[:36]}" if text else base
    if kind == "synapse_updated":
        reason = str(payload.get("reason") or "")
        return f"突触更新 · {reason}" if reason else base
    return base


def _event_attributes(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    for key in (
        "session_id", "request_id", "task_id", "organ_id", "organ_name",
        "model", "status", "parsed_action", "target_organ", "attempts",
        "matched_rule", "approved", "feedback", "grant_scope", "reason",
        "error", "detail_file_path", "recall_outcome", "needs_input",
    ):
        if key in payload and payload[key] not in (None, ""):
            val = payload[key]
            attrs[key] = str(val)[:280] if isinstance(val, str) else val
    if kind == "neuron_activated":
        if "elapsed_ms" in payload:
            attrs["elapsed_ms"] = payload["elapsed_ms"]
        if isinstance(payload.get("seed_ids"), list):
            attrs["seed_count"] = len(payload["seed_ids"])
        if isinstance(payload.get("top_nodes"), list):
            attrs["top_nodes"] = [
                str(n.get("neuron", {}).get("title") or "")
                for n in payload["top_nodes"][:5]
                if isinstance(n, Mapping)
            ]
    if kind == "desktop_assembled" and isinstance(payload.get("memory_funnel"), Mapping):
        attrs["memory_funnel"] = dict(payload["memory_funnel"])
    if kind == "llm_trace" and isinstance(payload.get("tool_calls"), list) and payload["tool_calls"]:
        attrs["tool_calls"] = [str(c) for c in payload["tool_calls"][:8]]
    return attrs


def _status_priority(status: str) -> int:
    return {"error": 4, "held": 3, "running": 2, "cancelled": 1, "ok": 0}.get(status, 0)


def _merge_status(current: str, incoming: str) -> str:
    # A task that started as running/held and finishes ok should transition to ok.
    if current in ("running", "held") and incoming in ("ok", "error", "cancelled"):
        return incoming
    return incoming if _status_priority(incoming) >= _status_priority(current) else current


def _tool_nodes_from_task(task: Mapping[str, Any], parent_span: str, trace_id: str) -> list[dict[str, Any]]:
    feed = task.get("feed")
    if not isinstance(feed, Sequence):
        return []
    nodes: list[dict[str, Any]] = []
    for entry in feed:
        if not isinstance(entry, Mapping):
            continue
        eid = str(entry.get("id") or "")
        kind = "tool" if entry.get("kind") != "note" else "event"
        title = str(entry.get("title") or entry.get("tool") or "工具调用")
        detail = str(entry.get("detail") or "")
        status_raw = str(entry.get("status") or "done")
        status = "error" if status_raw in _TERMINAL_ERROR_STATUSES else "running" if status_raw == "running" else "ok"
        duration = _safe_float(entry.get("duration_ms")) or 0.0
        ts = str(entry.get("ts") or "")
        attrs: dict[str, Any] = {}
        if entry.get("tool"):
            attrs["tool"] = str(entry["tool"])
        if detail:
            attrs["detail"] = detail[:200]
        if entry.get("step_id"):
            attrs["step_id"] = str(entry["step_id"])
        if entry.get("organ_name"):
            attrs["organ_name"] = str(entry["organ_name"])
        if entry.get("input"):
            attrs["input"] = str(entry["input"])[:400]
        if entry.get("output"):
            attrs["output"] = str(entry["output"])[:400]
        nodes.append({
            "span_id": str(entry.get("span_id") or f"tool:{task.get('task_id', '')}:{eid}"),
            "parent_span_id": parent_span,
            "trace_id": trace_id,
            "kind": kind,
            "name": title[:80],
            "source": str(entry.get("organ_name") or task.get("organ_id") or "tool"),
            "status": status,
            "started_at": ts,
            "ended_at": ts,
            "start_offset_ms": 0.0,
            "duration_ms": duration,
            "tokens": {},
            "attributes": attrs,
            "children": [],
            "_event_count": 1,
        })
    return nodes


def _build_turn_fallback(turn: Mapping[str, Any]) -> dict[str, Any]:
    session_id = str(turn.get("session_id") or "")
    request_id = str(turn.get("request_id") or "")
    trace_id = str(turn.get("trace_id") or f"legacy:{session_id}:{request_id}")
    root_span_id = str(turn.get("root_span_id") or f"root:{request_id}")
    created_at = str(turn.get("created_at") or "")
    start_dt = _parse_ts(created_at)
    metrics = turn.get("metrics") if isinstance(turn.get("metrics"), Mapping) else {}
    user_text = " ".join(str(turn.get("user_text") or "").split())
    children: list[dict[str, Any]] = []
    if isinstance(turn.get("activation"), Mapping):
        act = turn["activation"]
        children.append({
            "span_id": f"act:{request_id}", "parent_span_id": root_span_id, "trace_id": trace_id,
            "kind": "activation", "name": "记忆与神经元激活", "source": "activator", "status": "ok",
            "started_at": created_at, "ended_at": created_at, "start_offset_ms": 0.0,
            "duration_ms": _safe_float(act.get("elapsed_ms")) or 0.0,
            "tokens": {}, "attributes": {"seed_count": len(act.get("seed_ids") or [])}, "children": [],
        })
    if metrics.get("model") or metrics.get("elapsed_ms") or metrics.get("total_tokens"):
        tokens = {
            k: int(metrics[k]) for k in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens")
            if _safe_int(metrics.get(k)) is not None
        }
        children.append({
            "span_id": f"llm:{request_id}", "parent_span_id": root_span_id, "trace_id": trace_id,
            "kind": "llm", "name": f"总管模型决策 · {metrics.get('model') or 'llm'}", "source": "llm_adapter",
            "status": "ok", "started_at": created_at, "ended_at": created_at, "start_offset_ms": 0.0,
            "duration_ms": _safe_float(metrics.get("elapsed_ms")) or 0.0, "tokens": tokens,
            "attributes": {"model": str(metrics.get("model") or "")}, "children": [],
        })
    tasks = turn.get("tasks") if isinstance(turn.get("tasks"), Sequence) else []
    for task in tasks:
        if not isinstance(task, Mapping):
            continue
        tid = str(task.get("task_id") or "")
        span_id = str(task.get("span_id") or f"task:{tid}")
        st = str(task.get("status") or "ok")
        status = "error" if st in _TERMINAL_ERROR_STATUSES else "held" if st == "held" else "running" if st == "running" else "cancelled" if st == "cancelled" else "ok"
        t_start = str(task.get("started_at") or created_at)
        t_end = str(task.get("last_progress_at") or t_start)
        tok = _safe_int(task.get("specialist_tokens"))
        tool_children = _tool_nodes_from_task(task, span_id, trace_id)
        children.append({
            "span_id": span_id, "parent_span_id": root_span_id, "trace_id": trace_id,
            "kind": "organ", "name": str(task.get("organ_name") or task.get("organ_id") or "专员"),
            "source": str(task.get("organ_id") or "organ"), "status": status,
            "started_at": t_start, "ended_at": t_end,
            "start_offset_ms": _diff_ms(start_dt, _parse_ts(t_start)),
            "duration_ms": _diff_ms(_parse_ts(t_start), _parse_ts(t_end)),
            "tokens": {"total_tokens": tok} if tok else {},
            "attributes": {"task_id": tid, "organ_id": str(task.get("organ_id") or ""), "status": st},
            "children": tool_children,
        })
    approvals = turn.get("approvals") if isinstance(turn.get("approvals"), Sequence) else []
    for ap in approvals:
        if not isinstance(ap, Mapping):
            continue
        aid = str(ap.get("task_id") or "")
        a_start = str(ap.get("created_at") or created_at)
        a_end = str(ap.get("resolved_at") or a_start)
        ast = str(ap.get("status") or "pending")
        children.append({
            "span_id": str(ap.get("span_id") or f"ap:{aid}"), "parent_span_id": root_span_id,
            "trace_id": trace_id, "kind": "approval",
            "name": f"审批 · {ap.get('matched_rule') or ap.get('approval_kind') or '确认'}",
            "source": "spinal_guard",
            "status": "held" if ast == "pending" else "ok" if ast == "approved" else "cancelled" if ast == "interrupted" else "error",
            "started_at": a_start, "ended_at": a_end,
            "start_offset_ms": _diff_ms(start_dt, _parse_ts(a_start)),
            "duration_ms": _diff_ms(_parse_ts(a_start), _parse_ts(a_end)),
            "tokens": {}, "attributes": {"task_id": aid, "status": ast, "matched_rule": str(ap.get("matched_rule") or "")},
            "children": [],
        })
    replies = turn.get("replies") if isinstance(turn.get("replies"), Sequence) else []
    for rep in replies:
        if not isinstance(rep, Mapping):
            continue
        r_ts = str(rep.get("created_at") or created_at)
        text = " ".join(str(rep.get("text") or "").split())
        children.append({
            "span_id": str(rep.get("span_id") or f"rep:{rep.get('event_id', '')}"),
            "parent_span_id": root_span_id, "trace_id": trace_id, "kind": "reply",
            "name": f"回复：{text[:36]}" if text else "总管回复", "source": "supervisor",
            "status": "error" if rep.get("lamp") == "red" else "ok",
            "started_at": r_ts, "ended_at": r_ts,
            "start_offset_ms": _diff_ms(start_dt, _parse_ts(r_ts)), "duration_ms": 0.0,
            "tokens": {}, "attributes": {}, "children": [],
        })
    root = {
        "span_id": root_span_id, "parent_span_id": "", "trace_id": trace_id, "kind": "turn",
        "name": f"用户：{user_text[:36]}" if user_text else "回合", "source": "workspace",
        "status": "error" if turn.get("status") == "failed" else "running" if turn.get("status") == "pending" else "ok",
        "started_at": created_at, "ended_at": created_at, "start_offset_ms": 0.0,
        "duration_ms": _safe_float(metrics.get("end_to_end_ms")) or _safe_float(metrics.get("elapsed_ms")) or 0.0,
        "tokens": {
            k: int(metrics[k]) for k in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens")
            if _safe_int(metrics.get(k)) is not None
        },
        "attributes": {"session_id": session_id, "request_id": request_id, "fallback": True},
        "children": children,
    }
    summary = _compute_summary(trace_id, session_id, request_id, user_text[:80], root, events_count=0)
    return {"trace_id": trace_id, "summary": summary, "root": root, "spans_count": _count_spans(root), "events_count": 0}


def _count_spans(node: Mapping[str, Any]) -> int:
    return 1 + sum(_count_spans(child) for child in node.get("children", ()))


def _walk_spans(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    result = [node]
    for child in node.get("children", ()):
        result.extend(_walk_spans(child))
    return result


def _compute_summary(
    trace_id: str, session_id: str, request_id: str, user_preview: str,
    root: Mapping[str, Any], *, events_count: int,
) -> dict[str, Any]:
    all_spans = _walk_spans(root)
    stage_ms = {key: 0.0 for key in _STAGE_KEYS}
    tokens: dict[str, int] = {}
    llm_calls = organ_calls = tool_calls = approval_count = error_count = 0
    organs: list[dict[str, Any]] = []
    for sp in all_spans:
        kind = sp.get("kind")
        dur = float(sp.get("duration_ms") or 0.0)
        if sp.get("status") == "error":
            error_count += 1
        if kind == "activation":
            stage_ms["activation_ms"] += dur
        elif kind == "llm":
            llm_calls += 1
            stage_ms["llm_ms"] += dur
            _merge_tokens(tokens, sp.get("tokens") or {})
        elif kind == "organ":
            organ_calls += 1
            stage_ms["organ_ms"] += dur
            oid = str((sp.get("attributes") or {}).get("organ_id") or sp.get("source") or "organ")
            organs.append({
                "organ_id": oid, "status": str(sp.get("status") or "ok"), "duration_ms": round(dur, 2),
            })
            if not llm_calls:
                _merge_tokens(tokens, sp.get("tokens") or {})
        elif kind == "tool":
            tool_calls += 1
        elif kind == "approval":
            approval_count += 1
            stage_ms["approval_wait_ms"] += dur
        elif kind == "review":
            stage_ms["review_ms"] += dur
    if not tokens and isinstance(root.get("tokens"), Mapping):
        _merge_tokens(tokens, root["tokens"])
    return {
        "trace_id": trace_id,
        "session_id": session_id,
        "request_id": request_id,
        "user_preview": user_preview,
        "started_at": str(root.get("started_at") or ""),
        "ended_at": str(root.get("ended_at") or ""),
        "total_duration_ms": round(float(root.get("duration_ms") or 0.0), 2),
        "status": str(root.get("status") or "ok"),
        "span_count": len(all_spans),
        "events_count": events_count,
        "llm_calls": llm_calls,
        "organ_calls": organ_calls,
        "tool_calls": tool_calls,
        "approval_count": approval_count,
        "error_count": error_count,
        "tokens": tokens,
        "stage_breakdown_ms": {k: round(v, 2) for k, v in stage_ms.items()},
        "organs": organs,
    }


def build_trace_tree(
    events: Sequence[Mapping[str, Any]],
    *,
    turn: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a hierarchical call tree and summary from events (plus optional ChatTurn dict)."""
    filtered = [
        ev for ev in events
        if str(ev.get("kind") or "") not in ("brain_reply_delta", "organ_stream")
    ]
    if not filtered:
        if turn is not None:
            return _build_turn_fallback(turn)
        raise ValueError("Cannot build trace tree from empty event sequence")

    trace_id = next((str(ev.get("trace_id") or "") for ev in filtered if ev.get("trace_id")), "")
    if not trace_id:
        trace_id = _trace_group_key(filtered[0])
    session_id = ""
    request_id = ""
    user_preview = ""
    nodes: dict[str, dict[str, Any]] = {}
    node_order: list[str] = []
    task_feed_sources: dict[str, tuple[str, Mapping[str, Any]]] = {}

    for idx, ev in enumerate(filtered):
        kind = str(ev.get("kind") or "event")
        payload = ev.get("payload") if isinstance(ev.get("payload"), Mapping) else {}
        sid, rid = _event_identity(ev)
        session_id = session_id or sid
        request_id = request_id or rid
        if kind == "user_message" and not user_preview:
            user_preview = " ".join(str(payload.get("text") or "").split())[:80]
        span_id = str(ev.get("span_id") or f"ev:{ev.get('event_id', idx)}")
        parent_span_id = str(ev.get("parent_span_id") or "")
        created_at = str(ev.get("created_at") or "")
        lamp = str(ev.get("lamp") or "green").lower()
        node_kind, _ = _KIND_META.get(kind, ("event", kind))
        status = _event_node_status(kind, payload, lamp)
        attrs = _event_attributes(kind, payload)
        tokens = _extract_tokens(payload)
        reported_ms = _safe_float(payload.get("latency_ms")) or _safe_float(payload.get("elapsed_ms"))
        if kind == "organ_result" and isinstance(payload.get("task"), Mapping):
            task_obj = payload["task"]
            tid = str(task_obj.get("task_id") or payload.get("task_id") or "")
            if tid:
                task_feed_sources[tid] = (span_id, task_obj)

        existing = nodes.get(span_id)
        if existing is None:
            node = {
                "span_id": span_id,
                "parent_span_id": parent_span_id if parent_span_id != span_id else "",
                "trace_id": trace_id,
                "kind": node_kind,
                "name": _event_name(kind, payload),
                "source": str(ev.get("source") or ""),
                "status": status,
                "started_at": created_at,
                "ended_at": created_at,
                "start_offset_ms": 0.0,
                "duration_ms": reported_ms or 0.0,
                "tokens": dict(tokens),
                "attributes": attrs,
                "children": [],
                "_event_count": 1,
                "_kinds": {kind},
            }
            nodes[span_id] = node
            node_order.append(span_id)
        else:
            existing["_event_count"] += 1
            existing["_kinds"].add(kind)
            if created_at and (not existing["started_at"] or created_at < existing["started_at"]):
                existing["started_at"] = created_at
            if created_at and (not existing["ended_at"] or created_at > existing["ended_at"]):
                existing["ended_at"] = created_at
            if reported_ms and reported_ms > existing["duration_ms"]:
                existing["duration_ms"] = reported_ms
            if existing["kind"] == "event" and node_kind != "event":
                existing["kind"] = node_kind
            if kind in ("organ_result", "llm_trace", "spinal_released", "user_message"):
                existing["name"] = _event_name(kind, payload)
                existing["kind"] = node_kind
            existing["status"] = _merge_status(existing["status"], status)
            _merge_tokens(existing["tokens"], tokens)
            existing["attributes"].update(attrs)
            if not existing["parent_span_id"] and parent_span_id and parent_span_id != span_id:
                existing["parent_span_id"] = parent_span_id

    if turn is not None:
        session_id = session_id or str(turn.get("session_id") or "")
        request_id = request_id or str(turn.get("request_id") or "")
        if not user_preview:
            user_preview = " ".join(str(turn.get("user_text") or "").split())[:80]
        for task in turn.get("tasks") or ():
            if not isinstance(task, Mapping):
                continue
            tid = str(task.get("task_id") or "")
            if tid and tid not in task_feed_sources and task.get("feed"):
                target_span = str(task.get("span_id") or "")
                if not target_span or target_span not in nodes:
                    target_span = next(
                        (sid for sid, n in nodes.items() if n["attributes"].get("task_id") == tid and n["kind"] == "organ"),
                        "",
                    )
                if target_span:
                    task_feed_sources[tid] = (target_span, task)

    # Pick root node: prefer user_message turn node, else first rootless node.
    root_id = next(
        (sid for sid in node_order if "user_message" in nodes[sid]["_kinds"]),
        next((sid for sid in node_order if not nodes[sid]["parent_span_id"] or nodes[sid]["parent_span_id"] not in nodes), node_order[0]),
    )
    root = nodes[root_id]

    # Attach children while guarding against orphans and cycles.
    def _would_cycle(candidate_parent: str, child_id: str) -> bool:
        cursor = candidate_parent
        seen: set[str] = set()
        while cursor and cursor not in seen:
            if cursor == child_id:
                return True
            seen.add(cursor)
            parent_node = nodes.get(cursor)
            cursor = parent_node["parent_span_id"] if parent_node else ""
        return False

    for sid in node_order:
        if sid == root_id:
            continue
        node = nodes[sid]
        pid = node["parent_span_id"]
        if not pid or pid not in nodes or _would_cycle(pid, sid):
            pid = root_id
            node["parent_span_id"] = root_id
        nodes[pid]["children"].append(node)

    # Mount tool feed items under their corresponding organ span.
    for _tid, (organ_span_id, task_obj) in task_feed_sources.items():
        if organ_span_id in nodes:
            nodes[organ_span_id]["children"].extend(_tool_nodes_from_task(task_obj, organ_span_id, trace_id))

    # Compute timestamps, offsets, and durations recursively.
    all_dts = [dt for n in nodes.values() for dt in (_parse_ts(n["started_at"]), _parse_ts(n["ended_at"])) if dt]
    min_dt = min(all_dts) if all_dts else None
    max_dt = max(all_dts) if all_dts else None

    def _reconcile_terminal_status(node: dict[str, Any]) -> None:
        if not node["children"] or node["status"] not in ("running", "ok"):
            return
        descendants: list[str] = []
        organ_errors = False
        stack = list(node["children"])
        while stack:
            item = stack.pop()
            st = str(item.get("status") or "")
            descendants.append(st)
            if item.get("kind") == "organ" and st == "error":
                organ_errors = True
            stack.extend(item.get("children") or ())
        if not descendants or any(st in ("running", "held") for st in descendants):
            return
        attrs = node.get("attributes") if isinstance(node.get("attributes"), dict) else {}
        attr_status = str(attrs.get("status") or "")
        if node["status"] == "running":
            if "error" in descendants:
                node["status"] = "error"
            elif "cancelled" in descendants:
                node["status"] = "cancelled"
            else:
                node["status"] = "ok"
        elif node["status"] == "ok" and (
            attr_status in _TERMINAL_ERROR_STATUSES
            or (organ_errors and (not node["parent_span_id"] or attr_status == "running"))
        ):
            node["status"] = "error"

    task_statuses: dict[str, str] = {}
    if turn is not None:
        for task in turn.get("tasks") or ():
            if isinstance(task, Mapping) and task.get("task_id") and task.get("status"):
                task_statuses[str(task["task_id"])] = str(task["status"])

    def _finalize(node: dict[str, Any]) -> None:
        node.pop("_event_count", None)
        node.pop("_kinds", None)
        node["children"].sort(key=lambda c: (c.get("started_at") or "", c.get("span_id") or ""))
        for child in node["children"]:
            _finalize(child)
        attrs = node.get("attributes")
        if isinstance(attrs, dict):
            tid = str(attrs.get("task_id") or "")
            if tid and tid in task_statuses:
                attrs["status"] = task_statuses[tid]
        _reconcile_terminal_status(node)
        if isinstance(attrs, dict) and attrs.get("status") == "running" and node["status"] != "running":
            attrs["status"] = {
                "error": "failed",
                "cancelled": "cancelled",
                "ok": "completed",
            }.get(node["status"], node["status"])
        s_dt = _parse_ts(node["started_at"])
        e_dt = _parse_ts(node["ended_at"])
        node["start_offset_ms"] = _diff_ms(min_dt, s_dt)
        span_wall = _diff_ms(s_dt, e_dt)
        if span_wall > node["duration_ms"]:
            node["duration_ms"] = span_wall
        node["duration_ms"] = round(float(node["duration_ms"] or 0.0), 2)

    _finalize(root)
    if max_dt and min_dt:
        wall = _diff_ms(min_dt, max_dt)
        if wall > root["duration_ms"]:
            root["duration_ms"] = wall
    if turn is not None and isinstance(turn.get("metrics"), Mapping):
        e2e = _safe_float(turn["metrics"].get("end_to_end_ms"))
        if e2e and e2e > root["duration_ms"]:
            root["duration_ms"] = e2e

    summary = _compute_summary(trace_id, session_id, request_id, user_preview, root, events_count=len(filtered))
    return {
        "trace_id": trace_id,
        "summary": summary,
        "root": root,
        "spans_count": summary["span_count"],
        "events_count": len(filtered),
    }


def group_events_into_traces(
    events: Sequence[Mapping[str, Any]],
    *,
    turns_by_key: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
    session_id: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Group JSONL events (and optional persisted turns) into recent trace summaries."""
    buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    bucket_keys: dict[str, tuple[str, str]] = {}
    for ev in events:
        if str(ev.get("kind") or "") in ("brain_reply_delta", "organ_stream"):
            continue
        key = _trace_group_key(ev)
        buckets[key].append(ev)
        sid, rid = _event_identity(ev)
        if sid or rid:
            bucket_keys.setdefault(key, (sid, rid))

    results: list[dict[str, Any]] = []
    covered_turns: set[tuple[str, str]] = set()
    for _key, evs in buckets.items():
        sid, rid = bucket_keys.get(_key, ("", ""))
        turn = turns_by_key.get((sid, rid)) if turns_by_key else None
        if turn is not None:
            covered_turns.add((sid, rid))
        if session_id and sid and sid != session_id:
            continue
        if session_id and not sid:
            continue
        tree = build_trace_tree(evs, turn=turn)
        results.append(tree["summary"])

    if turns_by_key:
        for (sid, rid), turn in turns_by_key.items():
            if (sid, rid) in covered_turns:
                continue
            if session_id and sid != session_id:
                continue
            results.append(_build_turn_fallback(turn)["summary"])

    results.sort(key=lambda item: item.get("started_at") or "", reverse=True)
    return results[: max(1, limit)]


def summarize_traces(trace_summaries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute aggregate evaluation and debugging stats over a list of trace summaries."""
    total = len(trace_summaries)
    completed = failed = held = running = with_approval = first_pass_ok = 0
    durations: list[float] = []
    stage_totals = {key: 0.0 for key in _STAGE_KEYS}
    token_totals = {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
    organ_stats: dict[str, dict[str, Any]] = {}

    for item in trace_summaries:
        st = str(item.get("status") or "ok")
        if st == "error":
            failed += 1
        elif st == "held":
            held += 1
        elif st == "running":
            running += 1
        else:
            completed += 1
        if (item.get("approval_count") or 0) > 0:
            with_approval += 1
        if st == "ok" and (item.get("error_count") or 0) == 0:
            first_pass_ok += 1
        durations.append(float(item.get("total_duration_ms") or 0.0))
        breakdown = item.get("stage_breakdown_ms")
        if isinstance(breakdown, Mapping):
            for key in _STAGE_KEYS:
                stage_totals[key] += float(breakdown.get(key) or 0.0)
        toks = item.get("tokens")
        if isinstance(toks, Mapping):
            for key in token_totals:
                token_totals[key] += int(toks.get(key) or 0)
        for org in item.get("organs") or ():
            if not isinstance(org, Mapping):
                continue
            oid = str(org.get("organ_id") or "organ")
            row = organ_stats.setdefault(oid, {"organ_id": oid, "count": 0, "error_count": 0, "total_ms": 0.0})
            row["count"] += 1
            if org.get("status") == "error":
                row["error_count"] += 1
            row["total_ms"] += float(org.get("duration_ms") or 0.0)

    sorted_durs = sorted(durations)
    input_tok = token_totals["input_tokens"]
    cached_tok = token_totals["cached_tokens"]
    return {
        "trace_count": total,
        "completed_count": completed,
        "failed_count": failed,
        "held_count": held,
        "running_count": running,
        "first_pass_rate": round(first_pass_ok / total, 4) if total else 0.0,
        "error_rate": round(failed / total, 4) if total else 0.0,
        "approval_rate": round(with_approval / total, 4) if total else 0.0,
        "latency_ms": {
            "avg": round(sum(durations) / total, 2) if total else 0.0,
            "p50": _percentile(sorted_durs, 0.50),
            "p95": _percentile(sorted_durs, 0.95),
            "max": round(sorted_durs[-1], 2) if sorted_durs else 0.0,
        },
        "stage_avg_ms": {
            key: round(stage_totals[key] / total, 2) if total else 0.0 for key in _STAGE_KEYS
        },
        "tokens": {
            **token_totals,
            "avg_tokens_per_trace": round(token_totals["total_tokens"] / total, 1) if total else 0.0,
            "cache_hit_ratio": round(cached_tok / input_tok, 4) if input_tok > 0 else 0.0,
        },
        "organs": [
            {
                "organ_id": row["organ_id"],
                "count": row["count"],
                "error_count": row["error_count"],
                "avg_duration_ms": round(row["total_ms"] / row["count"], 2) if row["count"] else 0.0,
            }
            for row in sorted(organ_stats.values(), key=lambda r: (-r["count"], r["organ_id"]))
        ],
    }
