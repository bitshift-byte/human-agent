"""Run P1 practice and transfer on isolated, frozen history.

python -m scripts.eval_challenge --domain orders --output output/p1/orders.json
Add --live for the configured writer in BOTH practice and evaluation.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile

from scripts import eval_growth, eval_learning, learning_challenge, learning_cases
from scripts.eval_learning import FixtureWriter, configure, dispatch, prepare_history, workspace, write_fixture
from scripts.learning_cases import SESSION, validate
from scripts.learning_challenge import suite

ARMS = ("cold", "history_only", "learned")
NIGHT = "p1-practice"
ERRORS = {"orders": {"amount", "identity"}, "messages": {"total", "ranges"}, "mom": {"mom"}, "yoy": {"yoy"}}
SPECIALIZED = {
    "messages": {"message_arrows": "events", "phase_mapping": "ranges"},
    "orders": {"order_rank": "sequence"},
    "mom": {"mom_precision": "precision"},
    "yoy": {"yoy_precision": "precision"},
}
ISSUES = {key: issue for checks in SPECIALIZED.values() for key, issue in checks.items()}


class OfflineWriter(FixtureWriter):
    """Fault injection for the plumbing test. Ignores all hints."""
    def __init__(self, path, case, practice):
        super().__init__(path, case)
        self.practice = practice

    async def execute(self, ticket):
        return write_fixture(self.path, ticket, self.case.example(corrupt=self.practice))


def _confirmed(domain, practice):
    """Require agreement between a program check and the separate artifact grader."""
    for row in practice:
        if row["denied"] or row["outcome"] != "failed":
            continue
        issues = set(row["issues"] or ())
        if row["reference_error"] is True:
            for issue in issues & ERRORS[domain]:
                yield domain, issue, row["id"]
        for key, issue in SPECIALIZED[domain].items():
            if row.get("check_errors", {}).get(key) is True and issue in issues:
                yield key, key, row["id"]


def observed_errors(domain, practice):
    """A broad application check alone doesn't establish two examples of the same fault."""
    origins = defaultdict(set)
    for _, code, root in _confirmed(domain, practice):
        origins[code].add(root)
    return sorted(code for code, roots in origins.items() if len(roots) >= 2)


def _repeat(row, errors):
    issues = row["issues"]
    if not errors or issues is None:
        return None
    if set(issues).intersection(errors):
        return True
    uncertain = False
    for key in set(errors) & ISSUES.keys():
        failed = row.get("check_errors", {}).get(key)
        if failed is True and ISSUES[key] in issues:
            return True
        if failed is not False or ISSUES[key] in issues or "identity" in issues:
            uncertain = True
    if uncertain or "format" in issues or ({"amount", "mom", "yoy"}.intersection(errors)
                              and {"identity", "precision"}.intersection(issues)):
        return None
    return False


def paired_result(before, after, errors):
    original = {r["id"]: r for r in before}
    current = {r["id"]: r for r in after}
    if not original or original.keys() != current.keys() or len(original) != len(before) or len(current) != len(after):
        raise ValueError("Incomplete or duplicate paired cases")
    pairs = [(original[key], current[key]) for key in sorted(original)]

    def metric(name):
        observed = [(a[name], b[name]) for a, b in pairs if a[name] is not None and b[name] is not None]
        n = len(observed)
        left = sum(x for x, _ in observed) / n if n else None
        right = sum(y for _, y in observed) / n if n else None
        return dict(pairs=n, before=left, after=right, delta=right-left if n else None)

    valid = [(a, b) for a, b in pairs if a["passed"] is not None and b["passed"] is not None]
    outcomes = [(_repeat(a, errors), _repeat(b, errors)) for a, b in valid]
    checked = [(a, b) for a, b in outcomes if a is not None and b is not None]
    repeated = None
    if errors and checked:
        repeated = dict(pairs=len(checked), before=sum(a for a, _ in checked), after=sum(b for _, b in checked))
    return dict(improved=[a["id"] for a, b in valid if not a["passed"] and b["passed"]],
                regressed=[a["id"] for a, b in valid if a["passed"] and not b["passed"]],
                unknown=[a["id"] for a, b in pairs if a["passed"] is None or b["passed"] is None],
                repeated=repeated, **{k: metric(k) for k in ("first_pass", "passed", "tokens", "elapsed_ms")})


def _copy_journal(source, target):
    """Take a consistent SQLite snapshot including WAL. The practice DB stays read-only."""
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(target)) as clone:
            db.backup(clone)


async def run_task(base, case, stage, live, index, *, offline_writer=OfflineWriter):
    # The application scopes receipts by the absolute project path. Recreate that same
    # path empty each time. Only the SQLite journal may cross the practice/test boundary.
    path = base / "project"
    (path / "data/artifacts").mkdir(parents=True)
    folder = base / ("practice" if stage == "practice" else f"trial-{index}")
    folder.mkdir(exist_ok=True)
    db = folder / "brain.db"
    practice = stage == "practice"
    approvals = []
    try:
        if stage in ("learned", "history_only"):
            _copy_journal(base / "practice/brain.db", db)
        async with workspace(path, db_path=db) as system:
            brain = system.brain
            if stage == "cold" or (practice and index == 0):
                prepare_history(system, path, case.domain, "cold")
            if stage in ("learned", "history_only"):
                nights = brain.goals.decisions.view(SESSION)["nights"]
                if not any(n["night"] == NIGHT and "independent" in n.get("replay", {}) for n in nights):
                    raise RuntimeError("Missing frozen practice replay")
            # Withhold targeted hints throughout practice. Keep all failures and successes.
            brain.set_pre_dispatch_intuition_enabled(stage in ("learned", "cold"))
            (path / case.input_path).write_text(case.source, encoding="utf-8")
            writer = None if live else offline_writer(path, case, practice)
            result = await dispatch(system, path, case, live, root=case.name, writer=writer,
                                    inspect_output=case.issues, live_timeout=270, approvals=approvals)
    except (TimeoutError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        # A draft left on disk is useful for diagnosis but carries no settlement authority.
        result = dict(error=type(exc).__name__, prior_samples=None, hints=[], outcome="unknown",
                      first_pass=None, passed=None, issues=None, denied=approvals.count(False),
                      tokens=None, elapsed_ms=None, general_hint=None, supports={}, reference_error=None)
        try:
            content = eval_learning.artifact_text(path, case)
            result["unsettled_issues"] = case.issues(content) if content is not None else None
        except (OSError, UnicodeError) as read_error:
            result["unsettled_read_error"] = type(read_error).__name__
    finally:
        path.rename(base / f"closed-{index}")
    result["write_approvals"] = approvals.count(True)
    return result


async def freeze(base):
    async with workspace(base / "project", db_path=base / "practice/brain.db") as system:
        decisions = system.brain.goals.decisions
        if not decisions.consolidate(NIGHT):
            raise RuntimeError("Could not replay practice")
        view = decisions.view(SESSION)
        replay = next(n["replay"] for n in view["nights"] if n["night"] == NIGHT)
        count = view["global_growth"]["experience"]["independent"]
        if replay.get("independent") != count:
            raise RuntimeError("Practice receipts and replay disagree")
    (base / "project").rename(base / "closed-replay")
    return count


def summarize(report):
    practice = report["practice"]
    arms = report["arms"]
    domain = report["domain"]
    exploratory = report.get("study") == "rounding"
    stress = report.get("study") == "stress"
    seen = observed_errors(domain, practice)
    if exploratory:
        seen = [code for code in seen if code == "mom"]
    report["observed_errors"] = seen
    practice_only = (exploratory or stress) and not seen and not any(arms.values())
    if controls := report.get("controls"):
        if ([r["id"] for r in practice] != controls["practice"]
                or any([r["id"] for r in arms[key]] != ([] if practice_only else controls["held_out"]) for key in ARMS)):
            raise ValueError("Trials do not match the frozen design")
    report["comparisons"] = {} if practice_only else {
        arm: paired_result(arms[arm], arms["learned"], seen) for arm in ARMS[:-1]
    }
    blockers = set()
    if practice_only:
        blockers.add("insufficient_verified_errors")
    rows = practice + [r for arm in ARMS for r in arms[arm]]
    report["false_acceptances"] = []
    for r in rows:
        if r["passed"] is None or r["issues"] is None or r["first_pass"] is None:
            blockers.add("missing_evidence")
        if r["denied"]:
            blockers.add("unexpected_approval")
        if r["outcome"] == "passed" and r["issues"]:
            report["false_acceptances"].append([r["stage"], r["id"]])
            blockers.add("false_acceptance")
        if r["outcome"] == "failed" and r["issues"] == []:
            blockers.add("false_rejection")
        if r["stage"] != "learned" and r["hints"]:
            blockers.add("unexpected_reminder")
        if r["stage"] != "practice":
            if r["prior_samples"] != (0 if r["stage"] == "cold" else report["replayed"]):
                blockers.add("history_mismatch")
            if r["stage"] == "cold" and (r["supports"] or r["general_hint"]):
                blockers.add("history_leak")
    origins = defaultdict(set)
    for key, _, root in _confirmed(domain, practice):
        origins[key].add(root)
    expected = {k: roots for k, roots in origins.items() if len(roots) >= 2}
    allowed = {domain} if exploratory else {domain, *SPECIALIZED[domain]}
    report["targeted"] = 0
    history = {r["id"]: r for r in arms["history_only"]}
    for b in arms["learned"]:
        a = history[b["id"]]
        if a["supports"] != b["supports"] or a["general_hint"] != b["general_hint"]:
            blockers.add("history_mismatch")
        support = {k: set(v) for k, v in b["supports"].items()}
        if support != expected:
            blockers.add("unverified_support")
        if len(b["hints"]) > 1 or set(b["hints"]) - {"failure:" + k for k in allowed}:
            blockers.add("mixed_reminders")
        if set(b["hints"]) != {"failure:" + k for k in support}:
            blockers.add("unexpected_reminder")
        elif support == expected and len(support) == 1 and support.keys() <= allowed:
            report["targeted"] += 1
    report["blockers"] = sorted(blockers)
    report["decision"] = "HOLD"
    report["limits"] = ["small_sample", "single_model_or_fixture", "no_longitudinal_observation"]
    if exploratory or stress:
        report["limits"].append("exploratory")
    if not seen:
        report["limits"].append("no_repeated_verified_practice_error")
    if not report["targeted"]:
        report["limits"].append("no_targeted_exposure")
    if report["mode"] == "offline":
        report["limits"].append("synthetic_failure_control")


async def run(domain, live, output, *, rounding=False, stress=False):
    if rounding and stress:
        raise ValueError("Choose either rounding or stress, not both")
    if rounding and domain != "mom":
        raise ValueError("Rounding follow-up requires the month-on-month domain")
    if stress and domain not in ("mom", "messages"):
        raise ValueError("Stress suite supports mom and messages")
    if rounding:
        training, held = learning_challenge.rounding_suite()
        study_name = "rounding"
    elif stress:
        training, held = learning_challenge.stress_suite(domain)
        study_name = "stress"
    else:
        training, held = suite(domain)
        study_name = "transfer"
    validate((*learning_cases.CASES, *(c for d in ERRORS for part in suite(d) for c in part),
              *(c for part in learning_challenge.rounding_suite() for c in part),
              *(c for d in ("mom", "messages") for part in learning_challenge.stress_suite(d) for c in part)))
    mode = "live" if live else "offline"
    source, controls = eval_growth.provenance(mode)
    for key in ("temperature", "router_model"):
        controls.pop(key, None)
    files = [Path(m.__file__).resolve() for m in (eval_learning, learning_cases, learning_challenge, eval_growth)]
    files.extend([Path(__file__).resolve(), eval_learning.ROOT / "human_agent/organs/search_eyes/SKILL.md"])
    controls.update(suite=eval_growth._digest(files), practice=[c.name for c in training],
                    held_out=[c.name for c in held], inputs={c.name: c.fingerprint for c in (*training, *held)})
    report = dict(schema=1, mode=mode, domain=domain, study=study_name,
                  controls=controls, source=source, decision="HOLD",
                  practice=[], arms={k: [] for k in ARMS}, blockers=["incomplete"])

    def save():
        report["generated_at"] = datetime.now(timezone.utc).isoformat()
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    async def attempt(case, stage, index):
        trial = await run_task(base, case, stage, live, index)
        row = dict(id=case.name, stage=stage, index=index, **trial)
        print(case.name, stage, row["outcome"], row["issues"], row["hints"], flush=True)
        target = report["practice"] if stage == "practice" else report["arms"][stage]
        target.append(row)
        save()

    save()
    with tempfile.TemporaryDirectory(prefix="ha-p1-transfer-") as tmp:
        base = Path(tmp)
        for index, case in enumerate(training):
            await attempt(case, "practice", index)
        report["replayed"] = await freeze(base)
        # Exploratory drills only test transfer after the trigger actually fires.
        if (not rounding and not stress) or (
            ("mom" if rounding else None) in observed_errors(domain, report["practice"])
            if rounding else bool(observed_errors(domain, report["practice"]))
        ):
            for i, case in enumerate(held):
                for j in range(len(ARMS)):
                    await attempt(case, ARMS[(i + j) % len(ARMS)], len(training) + i * len(ARMS) + j)
    summarize(report)
    save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", required=True, choices=tuple(ERRORS))
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--rounding", action="store_true", help="Separate MoM rounding-boundary follow-up")
    parser.add_argument("--stress", action="store_true", help="Concise-prompt stress suite for natural failures")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.rounding and args.stress:
        parser.error("Use either --rounding or --stress, not both")
    if args.rounding and args.domain != "mom":
        parser.error("Use --domain mom with --rounding")
    if args.stress and args.domain not in ("mom", "messages"):
        parser.error("Use --domain mom or --domain messages with --stress")
    if args.output.exists():
        parser.error("Use a new output path to preserve existing observations")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    configure(args.live)
    report = asyncio.run(run(args.domain, args.live, args.output, rounding=args.rounding, stress=args.stress))
    print(report["decision"], report["blockers"], report["limits"])
    return int(bool(report["blockers"]))


if __name__ == "__main__":
    raise SystemExit(main())
