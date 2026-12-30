"""Scope-limited, evidence-bound semantic review for a confirmed goal step."""

from __future__ import annotations

import logging
from hashlib import sha256

from human_agent.contracts import CriterionVerdict, SemanticReview

from .resources import BudgetStop

logger = logging.getLogger(__name__)


def _unknown(detail: str) -> CriterionVerdict:
    return CriterionVerdict("semantic", "semantic", "unknown", "hard", detail)


def ground_review(proposal: SemanticReview, draft: str, sources: dict[str, str]) -> CriterionVerdict:
    """Verify provenance only. A line reference by itself cannot decide content quality."""
    if proposal.status == "unknown" or not proposal.detail.strip():
        return _unknown(proposal.detail.strip() or "缺少可复核的结论，请人工验收。")
    if not proposal.has_evidence_for({"draft": draft, **sources}):
        return _unknown("草稿或来源缺少可定位的复核依据，请人工验收。")
    evidence = [f"{ref.document}:L{ref.line}" for ref in proposal.references]
    return CriterionVerdict("semantic", "semantic", proposal.status, "hard", proposal.detail.strip(),
                            evidence=", ".join(evidence))


def _snapshot(verifier, path: str, digest: str) -> str | None:
    data = verifier.read_bytes(path)
    if not data or b"\0" in data or sha256(data).hexdigest() != digest:
        return None
    return data.decode("utf-8-sig")


async def inspect_claims(review, planner, ticket, result, goal) -> dict:
    """Read only the frozen inputs. Never send a replacement file to the model."""
    pending = {"key": "semantic", "layer": "semantic", "status": "unknown",
               "detail": "缺少同版本的材料或草稿，请人工验收。"}
    try:
        spec = ticket.requirements
        step = goal.current
        if not step or spec != step.requirements or (ticket.task_id, ticket.organ_id) != (result.task_id, result.organ_id):
            return pending
        target = spec.get("artifact")
        digest = ""
        if target:
            receipt = result.file_readback() if result.file_readback else None
            if not receipt or receipt.path != target or result.artifact_paths != [target]:
                return pending
            digest = receipt.digest
            if ticket.stage_file:
                if not goal.allow_repair or not goal.semantic_review:
                    return pending
                draft = review.publisher.candidate(result.file_readback)
                if sha256(draft.encode()).hexdigest() != digest:
                    return pending
            else:
                draft = _snapshot(review.verifier, target, digest)
        else:
            if result.artifact_paths:
                return pending
            draft = result.deliverable_text
        if not draft or len(draft) > 12000 or len(spec.get("sources", ())) > 8:
            return pending
        sources = {}
        for src in spec.get("sources", ()):
            path = src["path"]
            if path == "draft" or not src.get("digest"):
                return pending
            text = _snapshot(review.verifier, path, src["digest"])
            if text is None:
                return pending
            sources[path] = text
        if sum(map(len, sources.values())) > 24000:
            return {**pending, "detail": "原文超出独立复核范围，请人工验收。"}
        task = f"{step.instruction}\n验收条件：{step.acceptance}"
        if step.contains:
            task += f"\n另需在首两行包含「{step.contains}」。"
        edit_prompt = (
            "若发现有确切原文依据且只需要替换一行的错误，可以在 failed 时附加"
            ' "correction":{"line":正整数,"replacement":"修订后完整单行"}，其余情况省略。'
        )
        proposal = await planner.scrutinize(task + ("\n" + edit_prompt if ticket.stage_file else ""), draft, sources)
        verdict = ground_review(proposal, draft, sources)

        def check(item, version):
            return {**pending, "status": item.status, "detail": item.detail,
                    "evidence": item.evidence, "digest": version}

        first = check(verdict, digest or sha256(draft.encode()).hexdigest())
        if not ticket.stage_file:
            return first
        if verdict.status == "passed":
            return {**first, "candidate": draft}
        change = proposal.correction
        if verdict.status != "failed" or not change or not sources:
            return first
        lines = draft.splitlines(keepends=True)
        if (not 1 <= change.line <= len(lines) or not change.replacement.strip()
                or change.replacement.splitlines(keepends=False) != [change.replacement]
                or not any(r.document == "draft" and r.line == change.line for r in proposal.references)):
            return first
        old_line = lines[change.line - 1]
        suffix = old_line[len(old_line.rstrip("\r\n")):]
        lines[change.line - 1] = change.replacement + suffix
        candidate = "".join(lines)
        if candidate == draft or len(candidate) > 12000:
            return first
        root = ticket.root_task_id or ticket.task_id
        if not review.history.reserve_publication(goal, ticket.acceptance_generation, root, 1, ""):
            return {**pending, "detail": "修订额度已用尽或计划已变化，未发布。"}
        # The second call sees the frozen request and revised draft only.
        second = await planner.scrutinize(task, candidate, sources)
        final = ground_review(second, candidate, sources)
        return {**check(final, sha256(candidate.encode()).hexdigest()),
                "first": first, "candidate": candidate if final.status == "passed" else None}
    except BudgetStop:
        raise
    except Exception as exc:
        logger.warning("Goal semantic review unavailable (%s)", type(exc).__name__)
        return {**pending, "detail": "独立复核未返回可核实的证据，请人工验收。"}


def advisory(check: dict | None, digest: str) -> dict:
    if not check:
        return {"key": "semantic", "layer": "semantic", "status": "unknown",
                "detail": "尚未独立复核内容，请人工验收或启用语义复核后重试。"}
    if check["status"] != "unknown" and (not digest or check.get("digest") != digest):
        return {"key": "semantic", "layer": "semantic", "status": "unknown",
                "detail": "待交付稿与复核版本不一致，请重新验收。"}
    return check
