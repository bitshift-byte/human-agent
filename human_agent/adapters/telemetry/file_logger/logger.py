"""Black-box runtime logger tapping NerveBus read-only -> supervisor.log + neural_events.jsonl."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from human_agent.contracts import EventKind, NeuralEvent, format_trace_tag
from human_agent.core.bus import NerveBus


class TelemetryLogger:
    """Zero-coupling observer writing human-readable diagnostic logs and structured JSONL traces."""

    def __init__(self, logs_dir: Path, echo_console: bool = True) -> None:
        self._logs_dir = logs_dir
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._text_log_path = self._logs_dir / "supervisor.log"
        self._jsonl_path = self._logs_dir / "neural_events.jsonl"
        self._echo_console = echo_console
        self._lock = threading.RLock()
        self._unsub = lambda: None

    @property
    def text_log_path(self) -> Path:
        return self._text_log_path

    @property
    def jsonl_path(self) -> Path:
        return self._jsonl_path

    def attach(self, bus: NerveBus) -> None:
        self._unsub = bus.tap(self._on_event)
        self.write_banner("Supervisor 神经黑匣子日志已挂载")

    def close(self) -> None:
        self._unsub()

    def write_banner(self, message: str) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        line = f"{ts} | BOOT  | {message}"
        self._append_text(line)

    def _on_event(self, event: NeuralEvent) -> None:
        if event.kind in (EventKind.BRAIN_REPLY_DELTA, EventKind.ORGAN_STREAM):
            return  # Display-only live stream slices; final events carry durable state.
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        sanitized = self._sanitize_dict(event.to_dict())

        # 1. Append structured full event to neural_events.jsonl
        with self._lock:
            with self._jsonl_path.open("a", encoding="utf-8") as jf:
                jf.write(json.dumps(sanitized, ensure_ascii=False) + "\n")

        # 2. Format concise human-readable diagnostic line for supervisor.log + terminal
        level, summary = self._format_human_line(event.kind, event.lamp.name, sanitized.get("payload", {}))
        tag = format_trace_tag(event.trace_id, event.span_id, event.parent_span_id)
        prefix = f"{tag} " if tag else ""
        line = f"{ts} | {level:<5} | {prefix}{summary}"
        self._append_text(line)

    def _append_text(self, line: str) -> None:
        with self._lock:
            with self._text_log_path.open("a", encoding="utf-8") as tf:
                tf.write(line + "\n")
            if self._echo_console:
                print(line, flush=True)

    @staticmethod
    def _sanitize_dict(raw: dict[str, Any]) -> dict[str, Any]:
        payload = dict(raw.get("payload", {}))
        payload.pop("result", None)
        raw["payload"] = payload
        return raw

    @staticmethod
    def _format_human_line(kind: EventKind, lamp_name: str, p: dict[str, Any]) -> tuple[str, str]:
        if kind == EventKind.USER_MESSAGE:
            return "INFO", f"[USER] {p.get('text', '')}"

        if kind == EventKind.NEURON_ACTIVATED:
            nodes = [
                f"{n['neuron']['title']}({n['energy']:.2f})"
                for n in p.get("top_nodes", [])
            ]
            return (
                "INFO",
                f"[ACTIVATE] {p.get('elapsed_ms', 0)}ms | seeds={p.get('seed_ids', [])} | top={nodes}",
            )

        if kind == EventKind.DESKTOP_ASSEMBLED:
            tasks_cnt = len(p.get("task_board", []))
            lit_cnt = len(p.get("lit_neurons", []))
            turns_cnt = len(p.get("recent_turns", []))
            directory_cnt = len(p.get("other_topics", []))
            notes_cnt = len(p.get("recalled_notes", []))
            recall = f" | 回查={p['recall_outcome']}" if p.get("recall_outcome") else ""
            funnel_str = ""
            if funnel := p.get("memory_funnel"):
                funnel_str = (
                    f" | 漏斗=cand:{funnel.get('candidate_pool', 0)}->sel:{funnel.get('selected_episodes', 0)}"
                    f",graph:+{funnel.get('graph_added', 0)},hub_damp:{funnel.get('hub_edges_dampened', 0)}"
                )
            return (
                "DEBUG",
                f"[DESKTOP] 后台任务={tasks_cnt} | 点亮便签={lit_cnt} | 近期对话={turns_cnt}"
                f" | 话题目录={directory_cnt} | 挂载笔记={notes_cnt}{recall}{funnel_str}",
            )

        if kind == EventKind.LLM_TRACE:
            status = p.get("status", "")
            lat = p.get("latency_ms", 0)
            model = p.get("model", "")
            act = p.get("parsed_action", "")
            organ = p.get("target_organ")
            if p.get("error"):
                return (
                    "ERROR",
                    f"[LLM_ERR] {lat}ms | model={model} | err={p.get('error')} | raw={p.get('raw_reply', '')!r}",
                )
            budget_str = ""
            if (cb := p.get("context_budget")) and (cb.get("dropped") or cb.get("truncated")):
                budget_str = (
                    f" | budget={cb.get('used_tokens')}/{cb.get('max_tokens')}"
                    f",drop={cb.get('dropped')},trunc={cb.get('truncated')}"
                )
            raw_preview = str(p.get("raw_reply", "")).replace("\n", " ")[:180]
            return (
                "INFO",
                f"[LLM_OK] {lat}ms | status={status} | model={model} | decision={act}(organ={organ})"
                f" | tools={p.get('tool_calls', [])} | attempts={p.get('attempts')}{budget_str} | raw={raw_preview}",
            )

        if kind == EventKind.ORGAN_DISPATCH:
            return (
                "INFO",
                f"[DISPATCH] {p.get('task_id')} -> {p.get('organ_name')} ({p.get('organ_id')}) | {p.get('one_line_status')}",
            )

        if kind == EventKind.ORGAN_PROGRESS:
            task = p["task"]
            return "INFO", f"[PROGRESS] {task['task_id']} | {task['one_line_status']}"

        if kind == EventKind.ORGAN_RESULT:
            if p.get("needs_input"):
                return "INFO", f"[NEEDS_INPUT] {p.get('task_id')} | {p.get('one_line_summary')}"
            ok = p.get("success", False)
            lvl = "INFO" if ok else "ERROR"
            tag = "ORGAN_OK" if ok else "ORGAN_FAIL"
            return (
                lvl,
                f"[{tag}] {p.get('task_id')} ({p.get('organ_id')}) | {p.get('one_line_summary')} | file={p.get('detail_file_path')}",
            )

        if kind == EventKind.SPINAL_HOLD:
            return (
                "WARN",
                f"[SPINAL_BRAKE] ({lamp_name}) 任务 {p.get('task_id')} 被脊髓硬规则挂起 | rule={p.get('matched_rule')} | cmd={p.get('instruction')!r}",
            )

        if kind == EventKind.APPROVAL_RESOLVED:
            return (
                "INFO",
                f"[APPROVAL] 任务 {p.get('task_id')} 人工审批结果：approved={p.get('approved')}",
            )

        if kind == EventKind.SYNAPSE_UPDATED:
            syns = [
                f"{s['edge_id']}={s['weight']}({s['status']})"
                for s in p.get("updated_synapses", p.get("new_synapses", []))
            ]
            return "INFO", f"[SYNAPSE] reason={p.get('reason')} | {syns}"

        if kind == EventKind.BRAIN_REPLY:
            reply_preview = str(p.get("text", "")).replace("\n", " ")
            lvl = "WARN" if lamp_name == "RED" else "INFO"
            return lvl, f"[REPLY] ({lamp_name}) {reply_preview}"

        if kind == EventKind.SLEEP_REPORT:
            return "INFO", f"[SLEEP] {p.get('summary', '')}"

        return "INFO", f"[{kind.value.upper()}] ({lamp_name}) {json.dumps(p, ensure_ascii=False)[:180]}"
