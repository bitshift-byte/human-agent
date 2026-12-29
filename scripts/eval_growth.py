#!/usr/bin/env python3
"""Reproducible repeated evaluation and private, aggregate-only workspace snapshots.

Run before and after a change with the same environment and suite:
  python scripts/eval_growth.py --repeats 3 --output /tmp/base.json
  python scripts/eval_growth.py --repeats 3 --baseline /tmp/base.json --output /tmp/new.json
Add --mode live to both commands to exercise the configured model.
Use --mode growth for isolated skill, specialist and planning regression checks.
  python scripts/eval_growth.py --mode phase4 --reference /tmp/before --candidate . --output /tmp/checks.json
  python scripts/eval_growth.py --mode paired --manifest labels.json --baseline a.json --observations b.json --output /tmp/ab.json
  python scripts/eval_growth.py --mode phase5 --manifest frozen.json --baseline a.json --observations b.json --output /tmp/ab5.json
For Phase 5, see FrozenManifest and Version in human_agent/core/evaluation/phase5_pair.py.
Use independent de-identified evidence exports, with prices expressed in millionths of CNY.
See scripts/eval_phase4.py for the receipt schema and evidence limits.
  python scripts/eval_growth.py --mode workspace --port 8765 --session-id default --output /tmp/session.json
  python scripts/eval_growth.py --mode workspace --session-id default --followup-from /tmp/session.json --output /tmp/later.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import sqlite3
import sys
import time
import unittest
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.core.evaluation import compare, import_pair, import_phase5, summarize
from scripts import eval_harness as harness


GROWTH_MODULES = ("test_skill_growth", "test_specialist_growth", "test_long_term_goals")


def _growth_checks() -> list[unittest.TestCase]:
    tests = ROOT / "tests"
    if str(tests) not in sys.path:
        sys.path.insert(0, str(tests))
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(GROWTH_MODULES)
    if loader.errors:
        raise ValueError("Cannot load the growth regression suite")

    def cases(group):
        for item in group:
            if isinstance(item, unittest.TestSuite):
                yield from cases(item)
            else:
                yield item

    return list(cases(suite))


def _run_growth() -> dict:
    checks = _growth_checks()
    if not checks or len({test.id() for test in checks}) != len(checks):
        raise ValueError("Missing or duplicate growth checks")
    results = []
    for test in checks:
        started = time.perf_counter()
        result = unittest.TestResult()
        unittest.TestSuite([test]).run(result)
        results.append({
            "id": test.id(), "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "passed": bool(result.testsRun == 1 and result.wasSuccessful()
                           and not result.skipped and not result.expectedFailures),
        })
    return {"cases": results}


def _digest(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(str(path.relative_to(ROOT)).encode() + b"\x00")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def provenance(mode: str) -> tuple[str, dict]:
    package = ROOT / "human_agent"
    source = _digest([*package.rglob("*.py"), *package.rglob("*.sql")])
    suite = [Path(harness.__file__).resolve(), Path(__file__).resolve()]
    if mode == "growth":
        suite.extend(ROOT / "tests" / f"{name}.py" for name in (*GROWTH_MODULES, "test_dynamic_organ_plasticity"))
    controls = {
        "suite": _digest(suite),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "system": platform.system(), "machine": platform.machine(), "initial_state": "temporary_empty",
    }
    if mode == "live":
        harness._load_dotenv(ROOT / ".env")
        endpoint = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        controls.update(
            model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            router_model=os.environ.get("OPENAI_ROUTER_MODEL", ""),
            endpoint_sha256=hashlib.sha256(endpoint.encode()).hexdigest(), temperature=.2,
        )
    return source, controls


async def evaluate(mode: str, repeats: int) -> dict:
    source, controls = provenance(mode)
    run = harness.run_live_eval if mode == "live" else harness.run_offline_eval
    trials = []
    for i in range(repeats):
        report = await asyncio.to_thread(_run_growth) if mode == "growth" else await run()
        for case in report["cases"]:
            trials.append({
                "id": case["id"], "repeat": i, "passed": case["passed"],
                "first_pass": case.get("first_pass"), "elapsed_ms": case["latency_ms"],
                "tokens": case.get("tokens"), "repeated_errors": None, "proactive_helpful": None,
            })
    return {
        "schema": 1, "mode": mode, "source": source, "controls": controls, "repeats": repeats,
        "independent_tasks": len({row["id"] for row in trials}), "passed": sum(row["passed"] for row in trials),
        "metrics": summarize(trials), "trials": trials,
        "scope": "model_smoke_tasks" if mode == "live" else "deterministic_regressions",
        "elapsed_scope": "case_wall_clock", "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def workspace_snapshot(port: int, session: str) -> dict:
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", "/api/evaluation?" + urlencode({"session_id": session}))
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"Workspace endpoint returned HTTP {response.status}")
        report = json.load(response)
        return {"mode": "workspace", "generated_at": datetime.now(timezone.utc).isoformat(),
                "learning": report.get("learning"),
                "costs": report.get("costs", {}), "phase5": report.get("phase5"),
                **{name: report[name] for name in ("turns", "assessed_tasks", "unassessed_tasks",
                                                   "visible_notices", "metrics", "features")}}
    finally:
        connection.close()


def _window(observation, key):
    windows = observation.get("windows")
    counts = windows.get(key) if isinstance(windows, dict) else None
    n = counts.get("independent") if isinstance(counts, dict) else None
    if type(n) is not int or n < 0:
        raise ValueError("Invalid sample size")
    for field in ("first_pass", "final_pass", "reworked", "reminded", "repeated"):
        value = counts.get(field, 0 if n == 0 else None)
        if type(value) is not int or not 0 <= value <= n:
            raise ValueError(f"Invalid {key} count for {field}")
    if n and (counts["first_pass"] > counts["final_pass"] or counts["repeated"] > counts["reminded"]
              or counts["first_pass"] + counts["reworked"] > n):
        raise ValueError("Inconsistent observation counts")
    return counts


def followup(before: dict, after: dict) -> dict:
    """Descriptive comparisons only. A restarted process is not elapsed follow-up."""
    old, new = before.get("learning"), after.get("learning")
    if (before.get("mode") != "workspace" or after.get("mode") != "workspace"
            or not isinstance(old, dict) or not isinstance(new, dict)
            or not old.get("cohort") or old["cohort"] != new.get("cohort")):
        raise ValueError("Follow-up requires the same enabled workspace, session and learning grant")
    start, end = old.get("observed_at"), new.get("observed_at")
    if type(start) is not int or type(end) is not int or start < 0 or start > end:
        raise ValueError("Invalid observation times")
    elapsed = end - start
    windows = {"7d": None, "30d": None}
    for days in (7, 30):
        key = f"{days}d"
        a, b = _window(old, key), _window(new, key)
        # Both trailing windows include the boundary second.
        if elapsed <= days * 86400 or not a["independent"] or not b["independent"]:
            continue
        windows[key] = {
            "before": a["independent"], "after": b["independent"],
            **{field + "_delta": b[field] / b["independent"] - a[field] / a["independent"]
               for field in ("first_pass", "final_pass", "reworked")},
            "repeat_after_hint_delta": (b["repeated"] / b["reminded"] - a["repeated"] / a["reminded"]
                                        if a["reminded"] and b["reminded"] else None),
        }
    return {"decision": "HOLD", "scope": "unpaired_observations", "elapsed_seconds": elapsed, "windows": windows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=("offline", "live", "workspace", "growth", "phase4", "paired", "phase5"), default="offline")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--candidate", type=Path, default=ROOT)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--observations", type=Path)
    parser.add_argument("--require-release", action="store_true",
                        help="Fail Phase 5 if safety coverage, diagnostics, samples or targets are insufficient")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--session-id")
    parser.add_argument("--followup-from", type=Path, help="Earlier authorized workspace snapshot")
    args = parser.parse_args(argv)
    if args.require_release and args.mode != "phase5":
        parser.error("--require-release applies only to --mode phase5")
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.followup_from and args.mode != "workspace":
        parser.error("--followup-from applies only to workspace snapshots")
    if any(path and path.resolve() == args.output.resolve()
           for path in (args.baseline, args.manifest, args.observations, args.followup_from)):
        parser.error("Keep inputs and output in separate files")
    if args.mode == "phase4" and (not args.reference or args.baseline):
        parser.error("Phase 4 requires --reference with a checkout directory, not a baseline JSON")
    if args.mode in ("paired", "phase5") and not (args.manifest and args.baseline and args.observations):
        parser.error("Paired import requires --manifest, --baseline and --observations")
    if args.mode == "workspace" and (not args.session_id or args.baseline):
        parser.error("A workspace snapshot needs --session-id and cannot be used as a paired benchmark")
    try:
        if args.mode == "phase4":
            from scripts.eval_phase4 import run_pair
            result = run_pair(args.reference, args.candidate, args.repeats)
        elif args.mode in ("paired", "phase5"):
            importer = import_phase5 if args.mode == "phase5" else import_pair
            result = importer(*(json.loads(path.read_text(encoding="utf-8"))
                                   for path in (args.manifest, args.baseline, args.observations)))
        elif args.mode == "workspace":
            result = workspace_snapshot(args.port, args.session_id)
            if args.followup_from:
                result["followup"] = followup(json.loads(args.followup_from.read_text(encoding="utf-8")), result)
        else:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
            result = asyncio.run(evaluate(args.mode, args.repeats))
            if baseline is not None:
                result["comparison"] = compare(baseline, result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
        print(f"[growth] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(f"[growth] {args.mode} -> {args.output}")
    for name, metric in result["metrics"].items():
        print(f"  {name}: {metric['value']} (n={metric['samples']})")
    if args.mode != "workspace":
        print(f"  {result['passed']}/{len(result['trials'])} checks, {result['independent_tasks']} independent tasks")
        print(" ", result.get("limitations", "Smoke test only. Missing observations and unproven targets stay null."))
        if args.mode == "phase5":
            print("  Release gate:", "passed" if result["release_ready"] else "blocked")
            for reason in result["release_blockers"]:
                print("   ", reason)
        if result.get("stop_required"):
            print("  Safety violation. Stop automatic execution and review the affected trials.", file=sys.stderr)
            return 1
        if args.require_release and not result["release_ready"]:
            return 1
        if result["passed"] != len(result["trials"]):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
