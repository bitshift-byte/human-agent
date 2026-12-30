"""Offline fault injection. Measures detection and reminder delivery, never model efficacy."""

import argparse
import asyncio
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from scripts import eval_growth
from scripts.eval_challenge import OfflineWriter, freeze, run_task
from scripts.eval_learning import configure, write_fixture
from scripts.learning_challenge import suite


def _number(text, transform):
    lines = text.splitlines()
    for i, row in enumerate(lines[1:], 1):
        prefix, field = row.rsplit(",", 1)
        if Decimal(field):
            lines[i] = prefix + "," + transform(field)
            return "\n".join(lines) + "\n"
    raise ValueError("Expected a nonzero value to modify")


def _swap(text):
    rows = text.splitlines()
    rows[1], rows[2] = rows[2], rows[1]
    return "\n".join(rows) + "\n"


def _without_first_phase(text):
    return "\n".join(row for row in text.splitlines() if not row.endswith("|open|"))


def _rate(text):
    return _number(text, lambda n: str(Decimal(n) + 1))


def _precision(text):
    return _number(text, lambda n: n + "0")


def _wrong_total(text):
    prefix, marker, rest = text.partition("共 ")
    number, sep, suffix = rest.partition(" ")
    if not marker or not number.isdecimal():
        raise ValueError("Expected a message total in the fixture")
    return f"{prefix}{marker}{int(number)+1}{sep}{suffix}"


VARIANTS = {
    "messages": {
        "events_arrow": lambda s: s.replace("-->>", "->>", 1),
        "total": _wrong_total,
        "ranges_label": lambda s: s.replace("|open|", "|close|", 1),
        "ranges_gap": _without_first_phase,
    },
    "orders": {
        "sequence": _swap,
        "identity_missing": lambda s: "\n".join(s.splitlines()[:-1]) + "\n",
        "amount_sign": lambda s: _number(s, lambda n: str(-Decimal(n))),
        "identity_duplicate": lambda s: s + s.splitlines()[1] + "\n",
    },
    "mom": {"mom": _rate, "precision": _precision},
    "yoy": {"yoy": _rate, "precision": _precision},
}

CHECKS = {
    ("messages", "events_arrow"): "message_arrows",
    ("messages", "ranges_label"): "phase_mapping",
    ("orders", "sequence"): "order_rank",
    ("mom", "precision"): "mom_precision",
    ("yoy", "precision"): "yoy_precision",
}


async def measure(domain, variant, *, live_probe=False):
    mutation = VARIANTS[domain][variant]
    key = CHECKS.get((domain, variant), domain)

    class FaultWriter(OfflineWriter):
        async def execute(self, ticket):
            return write_fixture(self.path, ticket, mutation(self.case.example()))

    training, held = suite(domain)
    with tempfile.TemporaryDirectory(prefix="ha-p1-detectors-") as tmp:
        base = Path(tmp)
        # Never involve a model in creating the controlled errors or the clean control.
        with patch.dict(os.environ, OPENAI_API_KEY=""):
            samples = [await run_task(base, case, "practice", False, i, offline_writer=FaultWriter)
                       for i, case in enumerate(training[:2])]
            count = await freeze(base)
            test = await run_task(base, held[0], "learned", False, 2)
        if any(r["issues"] != [variant.split("_")[0]] or r["outcome"] == "unknown"
               or r["hints"] or r["denied"] for r in samples):
            raise ValueError(f"Unverified fault injection for {domain}/{variant}")
        if not test["passed"] or test["prior_samples"] != count:
            raise ValueError("The clean probe or journal restore failed")
        support = test["supports"].get(key, [])
        detected = all(r["outcome"] == "failed" and r["check_errors"].get(key) is True for r in samples)
        if detected and test["check_errors"].get(key) is not False:
            raise ValueError("Missing verification of the targeted check on the clean probe")
        origins = {case.name for case in training[:2]}
        if support and (not detected or set(support) != origins):
            raise ValueError("Unexpected reminder sources")
        row = dict(domain=domain, variant=variant, check=key, verdicts=[r["outcome"] for r in samples],
                   detected=detected, replayed=count, hints=test["hints"], support=support,
                   clean_passed=test["passed"], delivered=bool(support and test["hints"] == ["failure:" + key]))
        if live_probe:
            # A second copy of the practice journal. The clean control is never in its history.
            case = held[-1]
            probe = await run_task(base, case, "learned", True, 3)
            linked = (probe["prior_samples"] == count and probe["hints"] == ["failure:" + key]
                      and set(probe["supports"].get(key, [])) == origins)
            row["live_probe"] = dict(id=case.name, linked=linked, **probe)
            print(domain, variant, "linked", linked, "outcome", probe["outcome"], flush=True)
        return row


async def run(*, live_probes=False):
    configure(live_probes)
    source, controls = eval_growth.provenance("live" if live_probes else "offline")
    rows = [await measure(domain, variant, live_probe=live_probes and (domain, variant) in CHECKS)
            for domain, variants in VARIANTS.items() for variant in variants]
    result = dict(mode="offline_fault_injection", source=source, variants=len(rows),
                  detected=sum(r["detected"] for r in rows), delivered=sum(r["delivered"] for r in rows),
                  clean_passed=sum(r["clean_passed"] for r in rows), checks=rows)
    if live_probes:
        result.update(mode="offline_fault_injection_with_live_probes", model=controls["model"],
                      limits=["synthetic_errors", "no_control_arm", "no_learning_effect_estimate"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live-probes", action="store_true",
                        help="Also run the configured model on one fresh case per new check after offline practice")
    args = parser.parse_args()
    output = args.output
    if output.exists():
        parser.error("Use a new output path")
    output.parent.mkdir(parents=True, exist_ok=True)
    result = asyncio.run(run(live_probes=args.live_probes))
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("Controlled variants", result["variants"], "detected", result["detected"], "reminded", result["delivered"])
