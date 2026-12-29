#!/usr/bin/env python3
"""CLI diagnostic & evaluation summary report over neural_events.jsonl traces."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from human_agent.core.evaluation import build_trace_tree, group_events_into_traces, summarize_traces


def _load_events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                events.append(obj)
    return events


def _print_tree(node: dict[str, Any], indent: str = "", is_last: bool = True) -> None:
    connector = "└─ " if is_last else "├─ "
    prefix = f"{indent}{connector}" if indent else ""
    dur = float(node.get("duration_ms") or 0.0)
    tok = (node.get("tokens") or {}).get("total_tokens")
    tok_str = f" · {tok} tok" if tok else ""
    sid = str(node.get("span_id") or "")[:8]
    print(f"{prefix}[{node.get('status', 'ok')}] {node.get('name', '')} ({dur:.1f}ms{tok_str}) s:{sid}")
    children = node.get("children") or []
    child_indent = indent + ("   " if is_last else "│  ") if indent else "  "
    for i, child in enumerate(children):
        _print_tree(child, child_indent, i == len(children) - 1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze Human Agent neural_events.jsonl traces.")
    parser.add_argument(
        "jsonl", nargs="?", default=str(REPO_ROOT / "data" / "logs" / "neural_events.jsonl"),
        help="Path to neural_events.jsonl",
    )
    parser.add_argument("--session", default="", help="Filter by session_id")
    parser.add_argument("--trace", default="", help="Inspect a single trace_id tree")
    parser.add_argument("--limit", type=int, default=50, help="Max traces to include")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    events = _load_events(Path(args.jsonl))
    if args.trace:
        matched = [ev for ev in events if str(ev.get("trace_id") or "") == args.trace]
        if not matched:
            print(f"Trace not found: {args.trace}", file=sys.stderr)
            return 1
        tree = build_trace_tree(matched)
        if args.json:
            print(json.dumps(tree, ensure_ascii=False, indent=2))
        else:
            s = tree["summary"]
            print(f"Trace: {s['trace_id']} | status={s['status']} | total={s['total_duration_ms']:.1f}ms | spans={s['span_count']}")
            _print_tree(tree["root"])
        return 0

    traces = group_events_into_traces(events, session_id=args.session or None, limit=args.limit)
    stats = summarize_traces(traces)
    if args.json:
        print(json.dumps({"stats": stats, "traces": traces}, ensure_ascii=False, indent=2))
        return 0

    print(
        f"Traces: {stats['trace_count']} (ok={stats['completed_count']} err={stats['failed_count']} "
        f"held={stats['held_count']} run={stats['running_count']})"
    )
    print(
        f"First-pass: {stats['first_pass_rate'] * 100:.1f}% | Error rate: {stats['error_rate'] * 100:.1f}% | "
        f"Approval rate: {stats['approval_rate'] * 100:.1f}%"
    )
    lat = stats["latency_ms"]
    print(f"Latency: avg={lat['avg']:.1f}ms p50={lat['p50']:.1f}ms p95={lat['p95']:.1f}ms max={lat['max']:.1f}ms")
    tok = stats["tokens"]
    print(
        f"Tokens: total={tok['total_tokens']} avg={tok['avg_tokens_per_trace']:.1f}/trace "
        f"cache_hit={tok['cache_hit_ratio'] * 100:.1f}%"
    )
    stage = stats["stage_avg_ms"]
    print(
        "Stage avg: "
        f"activate={stage['activation_ms']:.1f}ms llm={stage['llm_ms']:.1f}ms "
        f"organ={stage['organ_ms']:.1f}ms approval={stage['approval_wait_ms']:.1f}ms review={stage['review_ms']:.1f}ms"
    )
    if stats["organs"]:
        print("Organs:")
        for row in stats["organs"]:
            print(f"  - {row['organ_id']}: runs={row['count']} errors={row['error_count']} avg={row['avg_duration_ms']:.1f}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
