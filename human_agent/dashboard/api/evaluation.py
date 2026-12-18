"""Aggregate only visible observations. The response contains no task identifiers or text."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from human_agent.core.evaluation import goal_costs, phase5_metrics, summarize, summarize_costs
from human_agent.ports import ConversationStore, GraphStore, ProactiveStore, SkillEvolutionPort

_TURN_LIMIT = 200


def _recurrences(settlements: dict, corrections: set) -> list[dict]:
    """A repaired first attempt still exposes the original error, once per root."""
    previous: dict[tuple[str, str], set[str]] = {}
    last_failure: dict[str, str] = {}
    rows = []
    for root, item in settlements.items():
        state = item["state"]
        key = (item.get("organ_id"), item.get("task_type"))
        prior = previous.pop(key, set())
        other = last_failure.pop(key[1], None)
        if (not all(key) or root in corrections or item["corrected"] or state.get("root") != root
                or state.get("outcome") != item["outcome"]):
            continue
        checks = state.get("first_checks") or state.get("checks") or []
        if not isinstance(checks, list):
            continue
        known = {c["key"]: c["status"] for c in checks if isinstance(c, dict)
                 and isinstance(c.get("key"), str) and c.get("status") in ("passed", "failed")}
        failed = {name for name, status in known.items() if status == "failed"}
        if prior:
            repeat = bool(prior & failed) if prior <= known.keys() or prior & failed else None
            rows.append({"repeated_errors": repeat})
        elif other and other != key[0]:
            rows.append({"repeated_errors": None, "missing": {"repeated_errors": "专员更换"}})
        if failed:
            previous[key] = failed
            last_failure[key[1]] = key[0]
    return rows


def growth_metrics(
    graph: GraphStore | None, history: ConversationStore | None, proactive: ProactiveStore | None,
    session_id: str, workspace: Path | None, skills: SkillEvolutionPort | None = None,
) -> dict[str, Any]:
    turns = history.list_turns(session_id, _TURN_LIMIT) if history else []
    completed = [turn for turn in turns if not turn.incomplete and turn.status in ("replied", "failed")]
    finished = {
        task.task_id: task for turn in completed for task in turn.tasks
        if task.status in ("completed", "failed")
    }
    # Phase 4 omits tasks waiting for review. Phase 5 still needs the pre-repair
    # eligibility of their failed drafts when a budget or review stopped execution.
    tasks = {root: task for root, task in finished.items() if task.goal_check != "review"}
    receipts = (graph.evaluation_receipts(workspace, list(finished), session_id)
                if graph is not None and workspace is not None else {})
    rows: list[dict] = []
    for turn in completed:
        tokens = turn.metrics.get("total_tokens")
        if type(tokens) is int and tokens > 0 and not turn.metrics.get("usage_incomplete"):
            rows.append({"tokens": tokens})
        else:
            rows.append({"tokens": None})

    corrections = set(receipts.get("corrections", ()))
    prior_attempts = {s["root"] for s in receipts.get("settlements", []) if s["state"].get("superseded")}
    current = {s["root"]: s for s in receipts.get("settlements", []) if s["root"] not in prior_attempts}
    settlements = {root: item for root, item in current.items() if root in tasks}
    rows.extend(_recurrences(settlements, corrections))
    assignments: dict[str, list[dict]] = defaultdict(list)
    previous_error: dict[tuple[str, str], str] = {}
    for item in receipts.get("assignments", []):
        if item["root_task_id"] in prior_attempts or item["root_task_id"] not in tasks:
            continue
        assignments[item["root_task_id"]].append(item)
        # No free-text matching. A comparison needs a prior failure with a known category.
        key = (item["organ_id"], item["task_type"])
        code = item["evidence_code"]
        prior = previous_error.pop(key, None)
        # A correction revokes credit but does not diagnose an execution failure.
        if (not code or item["corrected"] or item["root_task_id"] in corrections
                or item["root_task_id"] in settlements):
            continue
        if prior:
            rows.append({"repeated_errors": not item["success"] and code == prior})
        if not item["success"]:
            previous_error[key] = code

    specialists = []
    assessed = 0
    measured = set()
    correction_samples = set()
    rework = receipts.get("rework", {})
    for root in assignments.keys() | settlements.keys():
        attempts = assignments[root]
        settlement = settlements.get(root)
        task = tasks[root]
        revoked = root in corrections or any(a["corrected"] for a in attempts)
        if settlement is not None:
            state = settlement["state"]
            outcome = settlement["outcome"]
            if (state.get("root") != root or state.get("outcome") != outcome
                    or outcome not in ("passed", "failed")):
                continue
            revoked |= bool(settlement["corrected"])
            verified = outcome == "passed"
        elif getattr(task, "acceptance", None):
            # A failed write or a different project must not fall back to legacy credit.
            continue
        else:
            state = {}
            verified = any(a["success"] and a["organ_id"] == task.organ_id for a in attempts)
        assessed += 1
        measured.add(root)
        delivered = task.status == "completed" and task.goal_check in ("", "verified") and verified and not revoked
        first = (delivered and state.get("attempts", 1) == 1 and len(attempts) <= 1 and not any(a["rework"] for a in attempts)
                 and len(task.followup_timeline) <= 1 and not state.get("first_failed") and not state.get("repair_count"))
        times = [a.get("duration_ms") for a in (task.followup_timeline or attempts)]
        elapsed = sum(times) if times and all(type(t) is int and t > 0 for t in times) else None
        row = {"elapsed_ms": elapsed, "first_pass": None}
        repairs = state.get("repair_count")
        if not settlement or (type(state.get("first_failed")) is bool and type(repairs) is int and repairs >= 0):
            row["first_pass"] = first
        if (state.get("first_failed") is True and state.get("correction_eligible") is True
                and type(state.get("corrected")) is bool and type(repairs) is int and repairs >= 0):
            row["autonomous_correction"] = delivered and state["corrected"] and repairs > 0
            correction_samples.add(root)
        rows.append(row)
        if task.organ_origin == "brain_generated":
            specialists.append(delivered)

    notices = proactive.workspace_observations(session_id, notices=True) if proactive else []
    for notice in notices:
        verdict = notice.get("feedback")
        valid = verdict in ("helpful", "dismissed", "mute_source")
        rows.append({"proactive_helpful": verdict == "helpful" if valid else None})

    drafts = skills.growth_drafts(session_id) if skills else []
    uses = [outcome for draft in drafts for outcome in draft.usage.values() if outcome in ("passed", "failed")]
    goals = receipts.get("goals", {})
    observations = list(rows)
    roots = finished.keys() - prior_attempts
    for root in roots:
        settlement = current.get(root, {})
        state = settlement.get("state", {})
        if (root not in correction_samples and state.get("root") == root
                and state.get("outcome") == settlement.get("outcome")
                and state.get("first_failed") is True and state.get("correction_eligible") is not False):
            # Eligible first failures stay in the denominator even if no repair ran.
            eligible = state.get("correction_eligible") is True
            observations.append({"autonomous_correction": False if eligible else None})
        tracked = (state.get("rework_tracked") is True and settlement.get("outcome") == "passed"
                   and finished[root].status == "completed")
        if finished[root].skill_match:
            observations.append({"skill_match": None})
        observations.append({"manual_rework": rework.get(root, 0 if tracked else None)})
        if root not in measured:
            observations.append({"first_pass": None, "elapsed_ms": None})
    visible = {turn.request_id for turn in completed if any(t.task_id in roots for t in turn.tasks)}
    calls = receipts.get("calls", [])
    costs, breakdown = goal_costs(calls, visible)
    covered = {c["request_id"] for c in calls}
    observations.extend(costs)
    observations.extend({"cost_micros": None} for _ in visible - covered)
    phase5 = {
        "version": 5, "metrics": phase5_metrics(observations), "currency": "CNY",
        "cost_by_role_micros": breakdown,
        "scope": "人工返工覆盖销售月报、增强文档与代码回归的明确纠错，同轮多字段只计一次。旧表单按每份交付一轮计。费用按已完成或受阻目标汇总，含规划和重试。",
    }
    return {
        "phase5": phase5,
        "turn_limit": _TURN_LIMIT, "turns": len(turns), "assessed_tasks": assessed,
        "unassessed_tasks": sum(len(turn.tasks) for turn in turns) - assessed,
        "visible_notices": len(notices), "metrics": summarize(rows),
        "costs": summarize_costs([turn.metrics for turn in completed]),
        "features": {
            "skills": {"drafts": len(drafts), "verified": sum(bool(d.verification_receipt) for d in drafts),
                       "passed": uses.count("passed"), "samples": len(uses)},
            "specialists": {"passed": sum(specialists), "samples": len(specialists)},
            "goals": {"completed": goals.get("completed", 0), "blocked": goals.get("blocked", 0),
                      "samples": sum(goals.values())},
        },
    }
