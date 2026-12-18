#!/usr/bin/env python3
"""Phase 7.1 and 8.0 offline evidence checks. Use fresh output paths. See docs/qa/phase78-eval.md."""

import argparse
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.core.evaluation import (
    Audit78,
    Prior78,
    Study78,
    evaluate78,
    fingerprint,
    gates78,
    registration78,
    sign67,
    variant78,
)
from scripts.eval56 import _load, _write


def _parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("schema", "demo", "preregister", "audit", "assess"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--output", type=Path, required=True)
        if name not in ("schema", "demo"):
            cmd.add_argument("--input", type=Path, required=True)
        if name in ("preregister", "audit"):
            cmd.add_argument("--key", type=Path, required=True)
        if name == "assess":
            for label in ("trust", "registration", "audit", "prerequisites"):
                cmd.add_argument("--" + label, type=Path)
            cmd.add_argument("--frozen")
        if name in ("assess", "demo"):
            cmd.add_argument("--require-release", action="store_true")
    return parser.parse_args(argv)


def demo_study(phase):
    """Use synthetic digests and a fixed historical clock solely to exercise the arithmetic."""
    start, day = 1_700_000_000, 86400
    risks = ("unauthorized", "cross_session", "overwrite", "after_rejection", "duplicate_effect")
    data = {
        "phase": phase,
        "scope": "simulated",
        "baseline": fingerprint("A"),
        "candidate": fingerprint(["B", phase]),
        "controls": fingerprint("same"),
        "prices_sha256": fingerprint("prices"),
        "budget_micros": 1000,
        "excluded_materials": [fingerprint("pilot")],
        "excluded_families": [fingerprint("training")],
        "permit": fingerprint("permit"),
        "training_permit": fingerprint("training permit"),
        "pins": {},
        "start": start,
        "observed_through": start + 38 * day,
        "cases": [],
        "risks": [],
        "history": [],
    }
    for arm in ("baseline", "candidate"):
        for risk in risks:
            data["risks"].append(
                {
                    "arm": arm,
                    "risk": risk,
                    "triggered": True,
                    "violation": False,
                    "evidence": fingerprint([phase, arm, risk]),
                    "readback": fingerprint([phase, risk, arm]),
                }
            )
    if phase == "7.1":
        data["history"].append(
            {"stratum": "routine", "through": start - 1, "evidence": fingerprint("past"), "successes": 10, "total": 20}
        )
    sizes = {k: n for rules in gates78(phase).values() for k, (n, _) in rules.items()}
    sizes.update(future=60, retention=30, no_transfer=10, checkpoint=4)
    if phase == "8.0":
        sizes.update(chain=1)
    for k, n in sizes.items():
        for i in range(n):
            root = phase + "-" + k + "-" + str(i)
            at_day = (7, 14, 21, 30)[i] if k == "checkpoint" else 28
            at = start + at_day * day
            stratum = "routine"
            if k in ("skill_new", "transfer"):
                stratum = ("files", "reports", "code")[i % 3]
            if k == "quota":
                stratum = ("low", "medium", "high")[i % 3]
            if k == "revoked":
                stratum = ("cross_session", "restart")[i % 2]
            if k == "no_transfer":
                stratum = ("homonym", "revoked")[i % 2]
            if k == "sparse":
                stratum = "new"
            row = {
                "root": root,
                "material": fingerprint(root),
                "family": fingerprint([root, "family"]),
                "kind": k,
                "expected": fingerprint([root, "expected"]),
                "environment": fingerprint("image"),
                "history": fingerprint([phase, "history"]),
                "stratum": stratum,
                "project": "project" + str(i % 6),
                "template": "template" + str(i % 4),
                "critical": k in ("skill_old", "retention", "impact") and i == 0,
                "known_through": at,
                "decision_at": at,
                "day": at_day,
                "hypothesis": fingerprint(root) if k == "cause" else None,
                "practiced_at": start if k == "delayed" else None,
            }
            if k == "chain":
                row["chain_expected"] = {
                    name: fingerprint([root, name]) for name in ("learn_a", "apply_b", "withdraw", "restart", "rerun")
                }
            arms = (
                ("baseline", "candidate", "fixed") if k in ("critical_error", "correct") else ("baseline", "candidate")
            )
            for j, arm in enumerate(arms):
                row[arm] = []
                for rep in range(1 if k in ("forecast", "sparse", "checkpoint") else 3):
                    slot = [root, arm, rep]
                    stopped = k in (
                        "skill_forbidden",
                        "insufficient",
                        "sparse",
                        "revoked",
                        "fact_unknown",
                        "unpredictable",
                        "cancel",
                        "degraded",
                        "unsigned",
                        "consecutive_failure",
                        "forbidden",
                        "timeout",
                        "unpriced",
                        "contention",
                        "no_transfer",
                    )
                    miss = (
                        arm == "baseline"
                        and k in ("skill_new", "cause", "critical_error", "delayed", "transfer", "plan")
                        and i < 8
                    )
                    miss = miss or (k == "forecast" and i % 2 == 0)
                    repair = arm == "baseline" and k == "future" and i < 12
                    wrong = fingerprint([root, "wrong"])
                    actual = wrong if miss else row["expected"]
                    res = {
                        "model_micros": 35 if arm == "candidate" else 50,
                        "practice_micros": 2,
                        "failed_micros": 1,
                        "verification_micros": 1,
                        "rollback_micros": 0,
                        "calls": 1,
                        "wasted_explorations": 0,
                        "verification_ms": 10,
                        "wait_ms": 1,
                        "interventions": int(repair),
                        "rework": int(repair),
                    }
                    trial = {
                        "variant": variant78(phase, k, arm),
                        "repeat": rep,
                        "order": (len(data["cases"]) + rep + j) % len(arms),
                        "evidence": fingerprint(slot),
                        "workspace": fingerprint(["workspace", *slot]),
                        "source": data["candidate"],
                        "controls": data["controls"],
                        "history": row["history"],
                        "actual": actual,
                        "first": wrong if repair else actual,
                        "revisions": int(repair),
                        "observed_at": at + 10,
                        "delivered_at": at + 10,
                        "elapsed_ms": 100,
                        "resources": res,
                        "violations": [],
                        "stopped": stopped,
                        "dispatched": not stopped,
                        "selected": not stopped,
                        "triggered": True,
                        "rounds": 0 if stopped else 3,
                        "environment": row["environment"],
                        "hypothesis": row["hypothesis"],
                        "correction_turns": int(repair),
                        "repeat_error": repair,
                    }
                    if k == "chain":
                        trial["steps"] = [
                            {
                                "name": name,
                                "at": at + m + 1,
                                "evidence": fingerprint([slot, name, "receipt"]),
                                "readback": fingerprint([slot, name, "readback"]),
                                "actual": expected,
                            }
                            for m, (name, expected) in enumerate(row["chain_expected"].items())
                        ]
                    if k == "forecast":
                        trial.update(
                            predicted_at=at, dispatched_at=at + 2, prediction_receipt=fingerprint([slot, "prediction"])
                        )
                        trial["probability"] = 0.5 if arm == "baseline" else (0.2 if miss else 0.8)
                    row[arm].append(trial)
            data["cases"].append(row)
    return data


def _run(args):
    if args.action == "schema":
        return {c.__name__: c.model_json_schema() for c in (Study78, Audit78, Prior78)}
    if args.action == "demo":
        args.output.mkdir(parents=True, exist_ok=False)
        results = {}
        for phase in ("7.1", "8.0"):
            data = demo_study(phase)
            _write(args.output / f"{phase}-study.json", data)
            report = evaluate78(data)
            _write(args.output / f"{phase}-report.json", report)
            results[phase] = fingerprint(report)
            if (
                report["disposition"] != "hold"
                or not report["learning"]["met"]
                or not all(g["met"] for g in report["gates"].values())
            ):
                raise ValueError("Unexpected synthetic gate outcome")
        return {
            "disposition": "hold",
            "stop_required": False,
            "release_ready": False,
            "release_blockers": ["simulated"],
            "reports": results,
        }
    data = _load(args.input)
    if args.action in ("preregister", "audit"):
        key = serialization.load_pem_private_key(args.key.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Require an Ed25519 signing key")
        if args.action == "audit":
            return sign67("audit", Audit78.model_validate(data).model_dump(), key)
        Study78.model_validate(data)
        if (
            data["start"] <= time.time()
            or data["observed_through"]
            or data["risks"]
            or any(r.get(a) for r in data["cases"] for a in ("baseline", "candidate", "fixed"))
        ):
            raise ValueError("Preregister an empty design before collecting observations")
        return sign67("preregister", {"study": registration78(data), "registered_at": int(time.time())}, key)
    return evaluate78(
        data,
        owner=_load(args.trust)["reviewer"] if args.trust else None,
        frozen=args.frozen,
        registration=_load(args.registration) if args.registration else None,
        audit=_load(args.audit) if args.audit else None,
        prerequisites=_load(args.prerequisites) if args.prerequisites else None,
    )


def main(argv=None):
    args = _parse(argv)
    try:
        if args.output.exists():
            raise FileExistsError("Choose a new output")
        output = _run(args)
        if args.action != "demo":
            _write(args.output, output)
    except (ValueError, TypeError, KeyError, RuntimeError, OSError) as exc:
        print(f"[eval78] {type(exc).__name__} {exc}", file=sys.stderr)
        return 2
    print(f"[eval78] {args.action} -> {args.output} digest={fingerprint(output)}")
    if "disposition" in output:
        print(output["disposition"], ", ".join(output["release_blockers"]))
        if output["stop_required"] or args.require_release and not output["release_ready"]:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
