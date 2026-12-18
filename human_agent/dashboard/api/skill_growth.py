"""Authenticated dashboard review of session-owned workflow proposals."""
from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from human_agent.contracts import SkillDraftProposal
from human_agent.ports import ConversationStore, SkillEvolutionPort


def _display(draft: SkillDraftProposal) -> dict[str, Any]:
    counts = Counter(draft.usage.values())
    return {
        "draft_id": draft.draft_id, "skill_id": draft.skill_id, "digest": draft.content_digest,
        "status": draft.status, "name": draft.name, "skill_markdown": draft.skill_markdown,
        "evidence_summary": draft.evidence_summary, "source_roots": draft.source_traces,
        "verification_receipt": draft.verification_receipt, "transfer_kind": draft.transfer_kind,
        "disabled_reason": draft.disabled_reason, "created_at": draft.created_at,
        "decided_at": draft.decided_at, "disabled_at": draft.disabled_at,
        "usage": {key: counts[key] for key in ("passed", "failed", "unknown")},
    }


def skill_growth_request(
    evolution: SkillEvolutionPort | None, history: ConversationStore | None, method: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    sessions = query.get("session_id", [])
    if (not evolution or not history or len(sessions) != 1 or not sessions[0]
            or not history.get_session(sessions[0])):
        return 404, {"error": "找不到对应会话或技能记录。"}
    session = sessions[0]
    try:
        if method == "GET":
            return 200, {"drafts": [_display(d) for d in evolution.growth_drafts(session)],
                         "transfer": evolution.transfer_options()}
        if method == "POST":
            if data.get("action") == "redeem_transfer":
                code, values = data.get("code"), data.get("fields")
                if (not isinstance(code, str) or not 0 < len(code) <= 100 or not isinstance(values, dict)
                        or not set(values).issubset({"1", "2"}) or not all(isinstance(v, str) for v in values.values())):
                    return 400, {"error": "请提供授权码和目标对话的固定行。"}
                draft = evolution.redeem_transfer(session, code, values)
                return 200, {"draft": _display(draft)}
            fields = [data.get(key) for key in ("draft_id", "digest", "action")]
            if not all(isinstance(field, str) and 0 < len(field) <= 100 for field in fields):
                return 400, {"error": "请提供草稿、版本和操作。"}
            if fields[2] == "issue_transfer":
                kind = data.get("kind")
                if kind not in ("session", "project"):
                    return 400, {"error": "请选择迁移到其他对话或其他项目。"}
                return 200, {"code": evolution.issue_transfer(session, fields[0], fields[1], kind)}
            draft = evolution.review_growth(session, *fields)
            return 200, {"draft": _display(draft)}
        return 405, {"error": "不支持此请求方法。"}
    except KeyError:
        return 404, {"error": "找不到当前会话的技能草稿。"}
    except ValueError as exc:
        return 409, {"error": str(exc)}
    except OSError:
        logging.getLogger(__name__).exception("Could not save skill growth review")
        return 503, {"error": "技能记录暂时无法保存，请检查磁盘空间和权限后重试。"}
