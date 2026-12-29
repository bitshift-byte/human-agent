"""Read-only 30-day longitudinal shadow observation report.

Reads metadata-only delivery observations from ``shadow.db`` (without touching
``brain.db`` or ``memory.db``) and summarizes intuition hit rate, first-pass rate
with vs. without intuition, duration delta, task-kind breakdown, and recurring
failed check keys.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.adapters.storage.sqlite.shadow import SQLiteShadowStore
from human_agent.core.cognition import ShadowDeliveryObserver


def build_shadow_report(db_path: Path, *, limit: int = 500, min_samples: int = 3) -> dict[str, Any]:
    if not db_path.is_file():
        return {
            "db_path": str(db_path),
            "exists": False,
            "count": 0,
            "summary": ShadowDeliveryObserver.summarize_metrics(()),
            "gaps": [],
        }
    store = SQLiteShadowStore(db_path)
    try:
        observer = ShadowDeliveryObserver(enabled=True, max_records=limit, store=store)
        snap = observer.snapshot(limit=limit, min_samples=min_samples)
        return {
            "db_path": str(db_path),
            "exists": True,
            "count": snap["count"],
            "summary": snap["summary"],
            "gaps": snap["gaps"],
        }
    finally:
        store.close()


def format_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"Shadow Report: {report['db_path']}")
    if not report["exists"]:
        lines.append("Status: shadow.db not found yet (0 observations).")
        return "\n".join(lines)
    s = report["summary"]
    lines.append(
        f"Samples: {s['samples']} | Sessions: {s['session_count']} | Span: {s['time_span_days']:.2f}d / 30.0d"
    )
    lines.append(
        f"Overall first-pass: {s['first_pass_rate'] * 100:.1f}% | Avg duration: {s['avg_duration_ms']:.1f}ms"
        f" | Intuition hit rate: {s['intuition_hit_rate'] * 100:.1f}%"
    )
    w = s["with_intuition"]
    wo = s["without_intuition"]
    lines.append(
        f"  With intuition:    n={w['samples']}, first-pass={w['first_pass_rate'] * 100:.1f}%, avg={w['avg_duration_ms']:.1f}ms"
    )
    lines.append(
        f"  Without intuition: n={wo['samples']}, first-pass={wo['first_pass_rate'] * 100:.1f}%, avg={wo['avg_duration_ms']:.1f}ms"
    )
    if s["first_pass_delta"] is not None:
        lines.append(
            f"  Delta (with - without): first-pass={s['first_pass_delta'] * 100:+.1f}pp,"
            f" duration={s['duration_delta_ms']:+.1f}ms"
        )
    else:
        lines.append("  Delta: need samples in both buckets before comparing.")
    if s["by_task_kind"]:
        lines.append("By task kind:")
        for kind, stats in s["by_task_kind"].items():
            lines.append(
                f"  - {kind}: n={stats['samples']}, first-pass={stats['first_pass_rate'] * 100:.1f}%,"
                f" with_intuition={stats['with_intuition_samples']}"
            )
    if report["gaps"]:
        lines.append("Recurring failed check keys:")
        for gap in report["gaps"]:
            lines.append(
                f"  - {gap['check_key']}: {gap['failures']}/{gap['samples']} ({gap['rate'] * 100:.1f}%)"
            )
    else:
        lines.append("Recurring failed check keys: none above threshold.")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize metadata-only shadow delivery observations.")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "shadow.db", help="Path to shadow.db")
    parser.add_argument("--limit", type=int, default=500, help="Maximum recent records to inspect")
    parser.add_argument("--min-samples", type=int, default=3, help="Minimum failures to report a recurring gap")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    report = build_shadow_report(args.db, limit=args.limit, min_samples=args.min_samples)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
