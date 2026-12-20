"""Public workbench projection for private observation records."""

from dataclasses import asdict
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from human_agent.core.supervisor import SupervisorBrain
from human_agent.ports import ProactiveStore


def _today(zone: str) -> float:
    try:
        timezone = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        timezone = ZoneInfo("UTC")
    return datetime.now(timezone).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _notice(row: dict[str, Any]) -> dict[str, Any]:
    decision = row["decision"]
    return {
        "observation_id": row["observation_id"], "title": row["title"], "source_id": row["source_id"],
        "notice": decision.get("user_notice", ""), "created_at": row["created_at"], "stage": row["stage"],
        "feedback": row["feedback"], "approval_state": row["approval_state"],
        "action_result": decision.get("action_result", ""),
    }


def _journal(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: row[key] for key in (
            "observation_id", "title", "summary", "source_kind", "source_id", "stage", "created_at", "drop_reason",
            "salience_score", "threshold", "evidence", "action", "investigated",
        )},
        "rationale": row["decision"].get("rationale", ""),
        "gate": row["gate"],
    }


def workbench(
    store: ProactiveStore, brain: SupervisorBrain, session_id: str | None, *, details: bool, zone: str,
    sensors: dict[str, Any] | None = None,
    webhook: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "mode": store.mode(),
        "budget": {**asdict(store.budget(datetime.now().timestamp())), **asdict(brain.proactive_budget_policy)},
        "notices": [_notice(row) for row in store.workspace_observations(session_id, notices=True)],
        "approvals": brain.proactive_approvals(session_id),
    }
    if details:
        payload.update(
            counts=store.workspace_counts(session_id, _today(zone)),
            journal=[_journal(row) for row in store.workspace_observations(session_id)],
            intentions=[asdict(item) for item in store.list_intentions(session_id)],
            thresholds=store.attention_overrides(session_id),
            **({"sensors": sensors} if sensors is not None else {}),
            **({"webhook": webhook} if webhook is not None else {}),
        )
    return payload
