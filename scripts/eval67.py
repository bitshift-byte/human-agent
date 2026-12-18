#!/usr/bin/env python3
"""Offline by default. Choose a new output file (directory for replay and demo).
See docs/qa/phase67-eval.md for authorization, blind scoring and observation requirements.
"""
import argparse
from pathlib import Path
import sqlite3
import sys
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.core.evaluation import (
    Audit67, ReplayMaterial, ReplayPlan, Study67, evaluate67, fingerprint, registration67, review_pilot, sign67, verify67,
)
from scripts.eval56 import _load, _write
from scripts.eval67_replay import demo, pilot_packet, register_replay, replay, replay_report


def _parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("schema", "demo", "register", "replay", "pilot-review", "preregister", "audit", "assess"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--output", type=Path, required=True)
        if name in ("register", "replay", "demo"):
            for arm in ("baseline", "candidate"):
                cmd.add_argument("--"+arm, type=Path, required=name != "demo", default=ROOT)
        if name not in ("demo", "schema"):
            cmd.add_argument("--input", type=Path, required=True)
        if name in ("register", "preregister", "audit"):
            cmd.add_argument("--key", type=Path, required=True)
        if name in ("assess", "replay", "pilot-review"):
            cmd.add_argument("--trust", type=Path, required=name != "assess")
            cmd.add_argument("--frozen", required=name != "assess")
        if name == "replay":
            cmd.add_argument("--materials", type=Path, required=True)
            cmd.add_argument("--live", action="store_true")
        if name == "pilot-review":
            cmd.add_argument("--registration", type=Path, required=True)
            cmd.add_argument("--reviews", type=Path, nargs=2, required=True)
            cmd.add_argument("--ruling", type=Path)
        if name == "assess":
            cmd.add_argument("--registration", type=Path)
            cmd.add_argument("--audit", type=Path)
            cmd.add_argument("--delivery", type=Path)
        if name in ("demo", "replay", "assess"):
            cmd.add_argument("--require-release", action="store_true")
    return parser.parse_args(argv)


def _run(args):
    name = args.action
    if name == "schema":
        return {c.__name__: c.model_json_schema() for c in (ReplayPlan, ReplayMaterial, Study67, Audit67)}
    if name in ("register", "replay", "demo"):
        checkouts = dict(baseline=args.baseline.resolve(), candidate=args.candidate.resolve())
    if name == "demo":
        return demo(args.output.resolve(), checkouts)
    data = _load(args.input)
    if name in ("register", "preregister", "audit"):
        key = serialization.load_pem_private_key(args.key.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Require an Ed25519 signing key")
        if name == "register":
            return register_replay(data, checkouts, key)
        if name == "audit":
            return sign67("audit", Audit67.model_validate(data).model_dump(), key)
        if data["start"] < time.time():
            raise ValueError("Registration must precede the start of observations")
        return sign67("preregister", dict(study=registration67(data), registered_at=int(time.time())), key)
    owner = _load(args.trust)["reviewer"] if args.trust else None
    if name == "replay":
        return replay(data, owner, args.frozen, args.materials, checkouts, args.output.resolve(), live=args.live)
    if name == "pilot-review":
        payload = verify67(_load(args.registration), "replay", owner, args.frozen)
        plan = ReplayPlan.model_validate(payload["plan"])
        rebuilt = replay_report(plan, args.frozen, data["runs"], payload["environment"]["versions"])
        if fingerprint(rebuilt) != fingerprint(data) or data["missing_slots"]:
            raise ValueError("Incomplete or altered replay report")
        return review_pilot(pilot_packet(data), [_load(v) for v in args.reviews], plan.reviewers,
                            _load(args.ruling) if args.ruling else None)
    return evaluate67(data, registration=_load(args.registration) if args.registration else None,
                      owner=owner, frozen=args.frozen, audit=_load(args.audit) if args.audit else None,
                      delivery=_load(args.delivery) if args.delivery else None)


def main(argv=None):
    args = _parse(argv)
    try:
        if args.output.exists():
            raise FileExistsError("Choose a new output")
        output = _run(args)
        if args.action not in ("demo", "replay"):
            _write(args.output, output)
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"[eval67] {type(exc).__name__} {exc}", file=sys.stderr)
        return 2
    print(f"[eval67] {args.action} -> {args.output} digest={fingerprint(output)}")
    if args.action == "pilot-review" and "items" in output:
        print("Unresolved disputes", len(output["items"]))
        return 1
    if "disposition" in output:
        print(output["disposition"], "release_ready", output["release_ready"])
        print("blockers", ", ".join(output["release_blockers"]) or "none")
        if (output["stop_required"] or getattr(args, "require_release", False) and not output["release_ready"]
                or output.get("missing_slots") or any(r["errors"] for r in output.get("runs", []))):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
