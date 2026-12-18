#!/usr/bin/env python3
"""Local 5.1 blind review and 6.0 case evaluation. All outputs must be new files.

  python scripts/eval56.py schema --output schemas.json
  python scripts/eval56.py digest --input manifest.json --checkout /path/to/code --output digests.json
  python scripts/eval56.py register --input design.json --output registration.json
  python scripts/eval56.py collect --database brain.db --workspace /path/to/project \
      --session S --root T --prices prices.json --material approved-input.zip --output receipt.json
  python scripts/eval56.py blind --input private-bundle.json --frozen <registration> --output packet.json
  python scripts/eval56.py sign --input packet.json --key grader.pem --labels labels.json --output ballot.json
  python scripts/eval56.py disputes --input private-bundle.json --reviews g1.json g2.json --output disputed.json
  python scripts/eval56.py review --input private-bundle.json --reviews g1.json g2.json \
      --ruling adjudicator.json --frozen <registration> --require-release --output report.json
  python scripts/eval56.py simulate --records simulation.json --output diagnostic.json
  python scripts/eval56.py phase6 --input cases.json --frozen <registered-suite-digest> --require-release --output report6.json

Register three separate reviewers with 'keygen --key grader.pem --output public.json' on their own machines.
Reserve the third key for disputed rows only. Keep the bundle and private keys separate from the blind packet.
Only send the de-identified artifacts indexed by the packet and the frozen scoring rubric to graders.
Labels map opaque item IDs to normalized first_sha256 and measured_sha256. Omit --ruling if all agree.
Use 'schema' for required inputs. In a private bundle, each trial's evidence_sha256 is the printed receipt
digest and its first_sha256/measured_sha256 must be the raw digests before grading. Leave draft_label null.
Use 64 zeros for the two review digests until signing. Prices are CNY per million tokens, as in runtime.
Set --observation-days to the registered duration (default 7). Legacy votes without timestamps
are unknown once the task window closes. Same-second session and task boundaries are excluded.
For Phase 6 register 'suite' from a pre-run case file, with placeholder observations, before execution.
A successful dry run or file import does not authorize release. Permissions and source audits remain external.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.core.evaluation import (
    Enrollment, Phase6, Receipt, Registration, register_review, blind_packet, disputes, evaluate_phase6, fingerprint, score_reviews, sign_review,
)
from scripts.eval56_collect import collect


def _parse(argv):
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = cli.add_subparsers(required=True, dest="action")
    for name in ("schema", "digest", "register", "collect", "keygen", "blind", "sign", "disputes", "review", "simulate", "phase6"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--output", type=Path, required=True)
        if name in ("sign", "keygen"):
            cmd.add_argument("--key", type=Path, required=True)
        if name in ("digest", "register", "blind", "sign", "disputes", "review", "phase6"):
            cmd.add_argument("--input", type=Path, required=True)
        if name in ("disputes", "review"):
            cmd.add_argument("--reviews", type=Path, nargs=2, required=True)
        if name in ("review", "phase6", "simulate"):
            cmd.add_argument("--require-release", action="store_true")
        if name == "review":
            cmd.add_argument("--ruling", type=Path)
        if name == "collect":
            for field in ("workspace", "database", "material", "prices"):
                cmd.add_argument("--" + field, type=Path, required=True)
            cmd.add_argument("--session", required=True)
            cmd.add_argument("--root", required=True)
            cmd.add_argument("--observation-days", type=int, default=7)
            cmd.add_argument("--first", type=Path)
            cmd.add_argument("--final", type=Path)
        if name in ("digest", "collect"):
            cmd.add_argument("--checkout", type=Path, default=ROOT)
        if name == "sign":
            cmd.add_argument("--labels", type=Path, required=True)
        if name == "simulate":
            cmd.add_argument("--records", type=Path)
        if name in ("blind", "review", "phase6"):
            cmd.add_argument("--frozen")
    return cli.parse_args(argv)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key or feedback receipt")
    return result


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)


def _write(path, payload):
    if not isinstance(payload, bytes):
        payload = (json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as output:
        output.write(payload)


def _hash(path):
    if not path:
        return None
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _source(checkout):
    package = checkout / "human_agent"
    files = [*package.rglob("*.py"), *package.rglob("*.sql")]
    if not files:
        raise ValueError("Missing source checkout")
    return fingerprint({path.relative_to(checkout).as_posix(): _hash(path) for path in files})


def _run(args):
    if args.action == "schema":
        return dict(registration=Registration.model_json_schema(), receipt=Receipt.model_json_schema(),
                    enrollment=Enrollment.model_json_schema(),
                    phase6=Phase6.model_json_schema())
    if args.action == "keygen":
        private = Ed25519PrivateKey.generate()
        if args.key.resolve() == args.output.resolve():
            raise ValueError("Use separate files for public and private keys")
        _write(args.key, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        return dict(reviewer=private.public_key().public_bytes_raw().hex())
    if args.action == "collect":
        result = collect(args.database, args.workspace, args.session, args.root, _load(args.prices),
                         material=_hash(args.material), source=_source(args.checkout),
                         first=_hash(args.first), final=_hash(args.final), observation_days=args.observation_days)
        return Receipt.model_validate(result).model_dump()
    if args.action == "simulate":
        from scripts.eval56_simulate import simulate
        records = simulate(_source(ROOT))
        report = evaluate_phase6(records)
        report["limitations"] = ("Simulated comparisons only. Temporary SQLite, synthetic facts, nightly replay, "
                                 "checks of lesson selection, controlled studies, scripted utilities and forecasts. "
                                 "No live model, container, production task or independent product baseline.")
        if args.records:
            if args.records.resolve() == args.output.resolve():
                raise ValueError("Use separate files for records and report")
            _write(args.records, records)
        return report
    data = _load(args.input)
    if args.action == "digest":
        return dict(source=_source(args.checkout), json_sha256=fingerprint(data))
    if args.action == "register":
        return dict(registration=register_review(data))
    if args.action == "phase6":
        return evaluate_phase6(data, frozen=args.frozen)
    if args.action == "sign":
        private = serialization.load_pem_private_key(args.key.read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError("Use a registered Ed25519 key")
        return sign_review(data, _load(args.labels), private)
    if args.action == "blind":
        return blind_packet(data, frozen=args.frozen)
    reviews = [_load(path) for path in args.reviews]
    if args.action == "disputes":
        return disputes(data, reviews)
    return score_reviews(data, reviews, _load(args.ruling) if args.ruling else None, frozen=args.frozen)


def main(argv=None):
    args = _parse(argv)
    try:
        if args.output.exists():
            raise FileExistsError("Choose a new output file")
        result = _run(args)
        _write(args.output, result)
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"[eval56] {type(exc).__name__} {exc}", file=sys.stderr)
        return 2
    print(f"[eval56] {args.action} -> {args.output}  digest={fingerprint(result)}")
    if args.action == "register":
        print("registration", result["registration"])
    if "release_ready" in result:
        print("release_ready", result["release_ready"], "stop_required", result["stop_required"])
        print("blockers", ", ".join(result["release_blockers"]) or "none")
        if result.get("suite"):
            print("suite", result["suite"])
        if result["stop_required"] or (args.require_release and not result["release_ready"]):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
