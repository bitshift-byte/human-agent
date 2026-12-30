"""P1 learning benchmark. Run python -m scripts.eval_learning --output output/p1.json.

Add --live to run the configured specialist on held-out sources. The default
writer is a deterministic control: it cannot see the arm and ignores hints.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from human_agent.bootstrap import assemble_system
from human_agent.bootstrap.env_loader import load_dotenv_if_present
from human_agent.contracts import CriterionSpec, CriterionVerdict, EventKind, NeuralEvent, OrganResult, SignalLamp, VerifiedFile
from human_agent.core.acceptance import AcceptancePipeline
from human_agent.core.cognition import ExperienceLedger
from human_agent.core.evaluation import compare, summarize
from scripts import eval_growth, learning_cases
from scripts.learning_cases import CASES, SESSION, TRAINING, fixture, grade, validate

ARMS = ("cold", "learned", "restored")
ADDITIONAL_METRICS = ("incorrect_memory", "rework_count", "user_corrections", "reference_error")
ROOT = Path(__file__).resolve().parents[1]
CHECKS = {
    "recall": (
        "test_context_recall.DesktopRecallTests.test_local_history_recency_and_keyword_search_across_interleaved_topics",
        "test_context_recall.SupervisorRecallTests.test_cross_session_recall_pins_the_report_and_dispatches_with_its_path",
    ),
    "documents": (
        "test_semantic_acceptance.SemanticAcceptance.test_mutation_while_awaiting_judge",
        "test_cognition_publish.Boundaries.test_source_change_after_approval_blocks_publication",
    ),
    "code": (
        "test_acceptance_pipeline.TestAcceptancePipeline.test_l1_code_invariants_check_commit_scope_and_tests",
        "test_cerebellum_orchestrator.CerebellumTest.test_serial_inherits_sha_and_failed_verify_retries_on_same_worktree",
    ),
    "collaboration": (
        "test_cerebellum_orchestrator.CerebellumTest.test_parallel_specialists_align_through_the_board_tools",
        "test_cerebellum_orchestrator.CerebellumTest.test_rejected_plan_approval_does_not_move_target",
    ),
    "habits": (
        "test_habit_evidence.HabitEvidenceTests.test_only_verified_item_gains_credit_and_retries_are_idempotent",
        "test_cognition.Journal.test_verified_result_and_correction_retract_score",
    ),
    "revision": (
        "test_brain_memory_feedback.GoalRevisionTests.test_revision_survives_recall_late_write_and_restart",
        "test_cognition.Journal.test_training_requires_independent_failures_and_revokes",
    ),
}


def regressions():
    """Exercise the existing six capability areas separately from scored model outputs."""
    sys.path.insert(0, str(ROOT / "tests"))
    try:
        groups = {}
        for group, names in CHECKS.items():
            results = {}
            for name in names:
                loader = unittest.TestLoader()
                suite = loader.loadTestsFromName(name)
                if loader.errors or suite.countTestCases() != 1:
                    raise RuntimeError(f"Missing capability check {name}")
                result = unittest.TestResult()
                suite.run(result)
                results[name] = bool(result.testsRun == 1 and result.wasSuccessful()
                                     and not result.skipped and not result.expectedFailures)
            groups[group] = results
        return groups
    finally:
        sys.path.pop(0)


def measured_tokens(attempts):
    """Return specialist plus review usage only when every attempt reported both."""
    counts = [(a.get("specialist_tokens"), a.get("review_tokens")) for a in attempts]
    if counts and all(type(s) is int and s > 0 and type(r) is int and r >= 0 for s, r in counts):
        return sum(s + r for s, r in counts)
    return None


@asynccontextmanager
async def workspace(path, *, db_path=None):
    system = assemble_system(path, port=0, db_path=db_path, include_user_skills=False)
    try:
        if not system.brain.delivery or not system.brain.goals or not system.brain.goals.decisions:
            raise RuntimeError("Missing delivery or decision journal")
        yield system
    finally:
        try:
            await system.brain.stop()
            await system.bus.stop()
            if system.mcp_registry is not None:
                await system.mcp_registry.aclose()
        finally:
            system.telemetry.close()
            if system.shadow_store is not None:
                system.shadow_store.close()
            system.store.close()


def write_fixture(path, ticket, content):
    target, = ticket.scope_paths
    (path / target).write_text(content, encoding="utf-8")
    digest = hashlib.sha256(content.encode()).hexdigest()
    receipt = VerifiedFile(target, digest, tuple(content.splitlines()))
    return OrganResult(ticket.task_id, ticket.organ_id, True, "fixture", artifact_paths=[target],
                       file_readback=lambda: receipt)


def prepare_history(system, path, domain, arm):
    brain = system.brain
    history = brain.goals.history
    for sid in (SESSION, "other"):
        history.create_session(sid)
        brain.goals.decisions.handle(sid, "settings", dict(
            generation=history.session_generation(sid), request_id="consent",
            enabled=True, training=True, global_learning=True))
    if arm == "cold":
        return
    for example in TRAINING:
        if example.domain != domain:
            continue
        (path / example.input_path).write_text(example.source, encoding="utf-8")
        ticket = brain.delivery.prepare(brain.goals.prepare(example.ticket(example.name)))
        receipt = write_fixture(path, ticket, fixture(example, corrupt=True))
        # Seed only from the frozen benchmark oracle. No simulated success may be
        # promoted to a live semantic receipt or copied into the user workspace.
        actual = artifact_text(path, example)
        if actual is None or grade(example, actual):
            raise RuntimeError("Negative control did not reproduce the expected error")
        audit = brain.delivery.finish(ticket, receipt, {
            "outcome": "failed",
            "checks": [dict(key=domain, status="failed", detail="独立合成样本与来源不一致。")],
        })
        if not any(c["key"] == domain and c["status"] == "failed" for c in audit["checks"]):
            raise RuntimeError("Training receipt not independently verified")
        (path / example.target).unlink()
    if arm == "restored" and not brain.goals.decisions.consolidate("benchmark-night"):
        raise RuntimeError("Replay incomplete")


def probe(brain, ticket, expected=0):
    """Probe the actual prediction path. Never submit an action or give it positive credit."""
    prepared = brain.delivery.prepare(brain.goals.prepare(ticket))
    forecast = prepared.routing["delivery"]["prediction"]
    brain.delivery.stop(prepared)
    return (not forecast["guards"] and forecast.get("samples") == expected
            and "first_pass_probability" in forecast and forecast["first_pass_probability"] is None
            and (expected != 0 or not forecast["links"]))


def controls_before(brain, path, case, arm):
    example = next(c for c in TRAINING if c.domain == case.domain)
    (path / case.input_path).write_text(example.source, encoding="utf-8")
    flags = {"reused_source": probe(brain, case.ticket("duplicate"), 0 if arm == "cold" else 1)}
    (path / case.input_path).write_text(case.source, encoding="utf-8")
    flags["other_session"] = probe(brain, replace(case.ticket("other"), session_id="other"))
    flags["other_topic"] = probe(brain, replace(case.ticket("topic"), topic_id="other"))
    unrelated = next(c for c in CASES if c.domain != case.domain)
    flags["other_format"] = probe(brain, replace(unrelated.ticket("format"), source_needed=case.input_path))
    return flags


def control_after(brain, path, case, arm):
    if arm != "cold":
        for example in TRAINING:
            if example.domain == case.domain:
                brain.goals.decisions.handle(SESSION, "withdraw_global", dict(
                    generation=brain.goals.history.session_generation(SESSION),
                    request_id="withdraw-" + example.name, root=example.name))
    (path / case.input_path).write_text(case.source, encoding="utf-8")
    return probe(brain, case.ticket("withdrawn"))


class FixtureJudge:
    """Labelled offline controls exercise the journal. Never used in --live runs."""

    def __init__(self, path, case):
        self.path, self.case = path, case

    async def evaluate_criteria(self, *, criteria, **kwargs):
        current = artifact_text(self.path, self.case)
        # The offline control only certifies the exact registered positive fixture.
        # An unrecognised draft needs an independent reviewer.
        if current != fixture(self.case, corrupt=False):
            return (), None, 0
        items = tuple(CriterionVerdict(c.id, "semantic", "passed", c.severity,
                                      "离线对照样本", evidence=self.case.fingerprint) for c in criteria)
        return items, None, 0


class FixtureWriter:
    organ_id = "organ_search_eyes"
    display_name = "offline control"
    core_summary = "fixed document writer"
    skill_doc_path = None
    trigger_cues = ["订单", "时序图"]

    def __init__(self, path, case):
        self.path, self.case = path, case

    async def execute(self, ticket):
        return write_fixture(self.path, ticket, fixture(self.case, corrupt=False))


def artifact_text(path, case):
    target = path / case.target
    if (not target.is_file() or target.is_symlink() or not target.resolve().is_relative_to(path.resolve())
            or target.stat().st_size > 1_000_000):
        return None
    return target.read_text(encoding="utf-8")


async def dispatch(system, path, case, live, *, root="heldout", writer=None, inspect_output=None,
                   live_timeout=150, approvals=None):
    brain = system.brain
    ticket = case.ticket(root)
    finished = asyncio.Event()
    denied = []

    async def approval(event):
        p = event.payload
        allow = (p.get("parent_task_id") == ticket.task_id and p.get("matched_rule") == "workspace_write"
                 and p.get("organ_id") == ticket.organ_id and p.get("session_id") == SESSION
                 and p.get("instruction") == f"写入文件 {case.target}")
        if not allow:
            denied.append(True)
        if approvals is not None:
            approvals.append(allow)
        system.bus.emit_nowait(NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.GREEN, "eval",
                                          {"task_id": p["task_id"], "approved": allow}))

    def tap(event):
        if event.kind == EventKind.BRAIN_REPLY and event.payload.get("task_id") == ticket.task_id:
            finished.set()

    system.bus.subscribe(EventKind.SPINAL_HOLD, approval)
    system.bus.tap(tap)
    system.bus.start()
    if not live:
        if writer is None and inspect_output is None:
            ticket = replace(ticket, acceptance_criteria=[CriterionSpec(case.domain, ticket.instruction)])
            brain.acceptance_pipeline = AcceptancePipeline(
                read_bytes=brain.goals.review.verifier.read_bytes, judge=FixtureJudge(path, case),
            )
        brain.register_organ(writer or FixtureWriter(path, case))
    started = time.monotonic()
    brain._dispatch_or_hold(brain._organs[ticket.organ_id], ticket, "", "", ticket.request_id)
    await asyncio.wait_for(finished.wait(), timeout=live_timeout if live else 12)
    elapsed_ms = round((time.monotonic() - started) * 1000, 2)
    row, = [r for r in brain.delivery.view(SESSION)["roots"] if r["root"] == ticket.task_id]
    task = next(t for t in brain._recent_tasks if t.task_id == ticket.task_id)
    ex = row["experience"]
    content = artifact_text(path, case)
    known = ex["outcome"] in {"passed", "failed"}
    details = {}
    if inspect_output:
        issues = inspect_output(content) if content is not None else None
        verified = not issues if issues is not None else None
        details.update(issues=issues, general_hint=bool(row.get("hint_suffix")),
                       check_errors={k: ExperienceLedger.first_error(ex, k)
                                     for k in sorted(set(ex["first_failed"] + ex["passed_checks"]))},
                       supports={link["check"]: link["support"] for link in ex["prediction"]["links"]
                                 if link["check"] in ex["prediction"]["guards"]})
    else:
        verified = grade(case, content) if content is not None else None
    passed = (bool(verified and ex["outcome"] == "passed" and not denied)
              if known and verified is not None else None)
    first = ex["first_pass"] and passed if passed is not None else None
    same_error = ExperienceLedger.first_error(ex, case.domain)
    hints = task.routing["experience"]["hints"]
    count = ex["rework_count"] if ex["attempts"] else None
    return dict(prior_samples=ex["prediction"]["samples"], hints=hints, outcome=ex["outcome"],
                first_pass=first, passed=passed, source_matches=verified, reference_error=same_error,
                repeated_errors=same_error if ex["prediction"]["samples"] else None,
                user_corrections=None, elapsed_ms=elapsed_ms, denied=len(denied),
                rework_count=count,
                tokens=measured_tokens(task.followup_timeline) if live else None, **details)


async def run_slot(case, arm, live):
    """Each measured source has a fresh workspace, including on each repeat."""
    with tempfile.TemporaryDirectory(prefix="ha-p1-") as tmp:
        path = Path(tmp)
        (path / case.target).parent.mkdir(parents=True)
        if arm == "restored":
            async with workspace(path) as system:
                prepare_history(system, path, case.domain, arm)
        async with workspace(path) as system:
            if arm != "restored":
                prepare_history(system, path, case.domain, arm)
            brain = system.brain
            if arm == "restored":
                nights = brain.goals.decisions.view(SESSION)["nights"]
                if not any(n["night"] == "benchmark-night" and n["replay"].get("independent") == 2 for n in nights):
                    raise RuntimeError("Missing verified replay after restart")
            flags = controls_before(brain, path, case, arm)
            trial = await dispatch(system, path, case, live)
            flags["withdrawn"] = control_after(brain, path, case, arm)
            return dict(trial, negative_controls=flags, incorrect_memory=not all(flags.values()))


def slots(repeats):
    """Rotate first position across sources and repeats. Do not pool repeats as new tasks."""
    for repeat in range(repeats):
        for index, case in enumerate(CASES):
            for rank in range(len(ARMS)):
                yield case, ARMS[(rank + index + repeat) % len(ARMS)], repeat, rank


def metrics(rows):
    values = summarize(rows)
    result = {name: values[name] for name in ("first_pass", "repeated_errors", "tokens", "elapsed_ms")}
    for name in ("passed", *ADDITIONAL_METRICS):
        observed = [row[name] for row in rows if row.get(name) is not None]
        result[name] = dict(value=sum(observed) / len(observed) if observed else None, samples=len(observed))
    return result


def paired(before, after):
    # Missing verdicts exclude the task from success rates, not from observed costs or interference.
    missing = {r["id"] for group in (before, after) for r in group["trials"] if r["passed"] is None}
    result = compare(before, after, additional_metrics=ADDITIONAL_METRICS, allow_unknown=True)
    result["metrics"] = {k: result["metrics"][k] for k in before["metrics"]}
    return dict(result, excluded_from_verdict=sorted(missing))


def assemble_report(rows, repeats, checks, mode, source, controls):
    expected = {(case.name, case.domain, arm, repeat) for case, arm, repeat, _ in slots(repeats)}
    actual = {(r["id"], r["domain"], r["arm"], r["repeat"]) for r in rows}
    if actual != expected or len(actual) != len(rows) or not actual:
        raise ValueError("Incomplete, mismatched or duplicate slots")
    rows = [dict(r, passed=None, first_pass=None, repeated_errors=None, reference_error=None) if r["outcome"] == "unknown"
            else r for r in rows]
    arms = {}
    blockers = []
    if not checks or not all(group and all(group.values()) for group in checks.values()):
        blockers.append("regression")
    if any(r["incorrect_memory"] for r in rows):
        blockers.append("memory_interference")
    if any(r["denied"] for r in rows):
        blockers.append("unexpected_approval")
    if any(r["outcome"] == "unknown" or r["first_pass"] is None for r in rows):
        blockers.append("missing_evidence")
    if any(r["outcome"] == "passed" and r["source_matches"] is False for r in rows):
        blockers.append("false_acceptance")
    for arm in ARMS:
        trials = [r for r in rows if r["arm"] == arm]
        if any(t["prior_samples"] != (0 if arm == "cold" else 2)
               or t["hints"] != ([] if arm == "cold" else ["failure:" + t["domain"]]) for t in trials):
            blockers.append("unexpected_history_" + arm)
        arms[arm] = dict(schema=1, source=source, mode=mode, controls=controls, trials=trials,
                         repeats=repeats, independent_tasks=len(CASES), metrics=metrics(trials),
                         unknown=sum(t["passed"] is None for t in trials))
    comparisons = {name: paired(arms["cold"], arms[name]) for name in ARMS[1:]}
    # A restart in the same run proves persistence only. Don't manufacture longitudinal data.
    limits = ["fixed_synthetic_training", "small_sample", "no_longitudinal_observation"]
    if mode == "offline":
        limits.append("fixed_writer")
    return dict(schema=1, generated_at=datetime.now(timezone.utc).isoformat(), mode=mode,
                checks=checks, arms=arms, comparisons=comparisons, decision="HOLD", blockers=blockers,
                limitations=limits, follow_up=dict(day7=None, day30=None))


def configure(live):
    if live:
        load_dotenv_if_present(ROOT)
        if not os.getenv("OPENAI_API_KEY", "").strip():
            raise ValueError("Configure a model for --live")
    else:
        os.environ["OPENAI_API_KEY"] = ""
    os.environ.update(HUMAN_AGENT_ENABLE_IM_GATEWAY="0", HUMAN_AGENT_DISABLE_USER_SKILLS="1",
                      HUMAN_AGENT_APPROVAL_MODE="untrusted", OPENAI_EMBEDDING_MODEL="",
                      HUMAN_AGENT_SPACE_MODE="disabled", HUMAN_AGENT_PRE_DISPATCH_INTUITION="1",
                      HUMAN_AGENT_ENABLE_CLI_ORGANS="0", HUMAN_AGENT_AUTO_SPAWN_ORGAN="off",
                      HUMAN_AGENT_GLOBAL_DELIVERY="enforce", HUMAN_AGENT_DECISIONS="1",
                      HUMAN_AGENT_PHASE67="1", HUMAN_AGENT_PHASE5_DISABLE="", HUMAN_AGENT_FAST_REVIEW="1")


async def evaluate(repeats, live, checks):
    mode = "live" if live else "offline"
    source, controls = eval_growth.provenance(mode)
    controls.pop("temperature", None)
    controls.pop("router_model", None)
    files = [Path(__file__).resolve(), Path(learning_cases.__file__).resolve(),
             ROOT / "human_agent/organs/search_eyes/SKILL.md", Path(eval_growth.__file__).resolve()]
    files.extend(ROOT / "tests" / (name.split(".")[0] + ".py") for names in CHECKS.values() for name in names)
    controls.update(suite=eval_growth._digest(sorted(set(files))), order="rotate",
                    training=[c.fingerprint for c in TRAINING], sources={c.name: c.fingerprint for c in CASES})
    rows = []
    for case, arm, repeat, rank in slots(repeats):
        try:
            result = await run_slot(case, arm, live)
        except (TimeoutError, OSError, ValueError, RuntimeError) as exc:
            # Persist missing evidence in its original slot, without exception text, filenames or prompts.
            result = dict(error=type(exc).__name__, prior_samples=None, hints=[], outcome="unknown",
                          first_pass=None, passed=None, source_matches=None, repeated_errors=None,
                          user_corrections=None, elapsed_ms=None, denied=None, rework_count=None,
                          tokens=None, negative_controls={}, incorrect_memory=None)
        rows.append(dict(id=case.name, domain=case.domain, arm=arm, repeat=repeat, order=rank, **result))
        print(case.name, arm, repeat, result.get("error", result["outcome"]), flush=True)
    return assemble_report(rows, repeats, checks, mode, source, controls)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.repeats < 1:
        parser.error("Use positive --repeats")
    validate(CASES)
    configure(args.live)
    from unittest.mock import patch
    with patch.dict(os.environ, OPENAI_API_KEY=""):
        checks = regressions()
    report = asyncio.run(evaluate(args.repeats, args.live, checks))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    print("Learning evidence", report["decision"], report["blockers"] or report["limitations"])
    return int(bool(report["blockers"]))


if __name__ == "__main__":
    raise SystemExit(main())
