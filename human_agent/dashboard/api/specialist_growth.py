"""Authenticated dashboard resource. Proposal contents always come from current server state."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from human_agent.core.supervisor import SupervisorBrain


def specialist_growth_request(brain: SupervisorBrain, method: str, data: dict) -> tuple[int, dict]:
    manager = brain.dynamic_organs
    if manager is None:
        return 404, {"error": "当前未启用专员管理。"}
    if method not in {"GET", "POST"}:
        return 405, {"error": "该接口仅支持查看或确认建议。"}
    if method == "POST":
        proposal_id = data.get("proposal_id")
        if (set(data) != {"proposal_id", "approved"} or not isinstance(proposal_id, str)
                or len(proposal_id) != 64 or any(ch not in "0123456789abcdef" for ch in proposal_id)
                or type(data.get("approved")) is not bool):
            return 400, {"error": "请提供建议编号和明确的确认结果。"}
        try:
            manager.growth.decide(proposal_id, approved=data["approved"], busy=brain.busy_organ_ids())
        except ValueError as exc:
            return 409, {"error": str(exc)}
    names = {row["organ_id"]: row["display_name"] for row in brain.list_managed_organs()}
    return 200, manager.growth.snapshot(names=names, busy=brain.busy_organ_ids())
