"""Lightweight stdlib contextvars tracing helpers (zero external dependencies)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

_CURRENT_TRACE: ContextVar[TraceContext | None] = ContextVar("human_agent_trace", default=None)


def new_trace_id() -> str:
    """Return a W3C-compatible 32-char lowercase hex trace ID."""
    return uuid.uuid4().hex


def new_span_id() -> str:
    """Return a W3C-compatible 16-char lowercase hex span ID."""
    return uuid.uuid4().hex[:16]


@dataclass(frozen=True, slots=True)
class TraceContext:
    trace_id: str
    span_id: str
    parent_span_id: str = ""


def current_trace() -> TraceContext | None:
    return _CURRENT_TRACE.get()


@contextmanager
def bind_trace(trace_id: str, span_id: str = "", parent_span_id: str = "") -> Iterator[TraceContext]:
    """Bind an existing trace/span context across async queue or approval boundaries."""
    if not trace_id:
        yield TraceContext("", "", "")
        return
    ctx = TraceContext(trace_id=trace_id, span_id=span_id or new_span_id(), parent_span_id=parent_span_id)
    token = _CURRENT_TRACE.set(ctx)
    try:
        yield ctx
    finally:
        _CURRENT_TRACE.reset(token)


@contextmanager
def trace_span(
    trace_id: str | None = None,
    parent_span_id: str | None = None,
) -> Iterator[TraceContext]:
    """Start a child span, inheriting the active trace and parent span when omitted."""
    current = _CURRENT_TRACE.get()
    resolved_trace = trace_id or (current.trace_id if current and current.trace_id else new_trace_id())
    if parent_span_id is not None:
        resolved_parent = parent_span_id
    elif current is not None and current.trace_id == resolved_trace:
        resolved_parent = current.span_id
    else:
        resolved_parent = ""
    ctx = TraceContext(trace_id=resolved_trace, span_id=new_span_id(), parent_span_id=resolved_parent)
    token = _CURRENT_TRACE.set(ctx)
    try:
        yield ctx
    finally:
        _CURRENT_TRACE.reset(token)


def format_trace_tag(trace_id: str, span_id: str, parent_span_id: str = "") -> str:
    """Format a compact log prefix tag for supervisor.log diagnostics."""
    if not trace_id:
        return ""
    tid = trace_id[:8]
    sid = span_id[:8] if span_id else "-"
    if parent_span_id:
        return f"[t:{tid} s:{sid}<-{parent_span_id[:8]}]"
    return f"[t:{tid} s:{sid}]"
