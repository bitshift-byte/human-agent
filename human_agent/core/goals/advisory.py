"""Secondary review can block a release. It cannot provide a positive fact."""

from hashlib import sha256
import logging
import time

from human_agent.core.acceptance import repair_field

from .resources import BudgetStop

logger = logging.getLogger(__name__)


async def inspect_claims(review, planner, ticket, result, goal):
    question = dict(key="semantic", status="unknown", detail="语义复核缺少同版本材料，请核对。")
    ticket.routing["semantic"] = question
    try:
        spec = review._current_spec(ticket)
        readback = result.file_readback
        if not readback or result.artifact_paths != [spec["artifact"]]:
            return
        file = readback()
        staged = review.publisher.candidate(readback) if ticket.stage_file else None
        evidence = review.verifier.evidence_text(spec, file, staged)
        if not evidence:
            return
        draft, sources = evidence
        if staged is not None:
            first = review.verifier.verify_text(spec, staged)
            if any(c["status"] == "failed" for c in first):
                citation = review._citation_patch(ticket, spec, file, staged)
                if not (goal.allow_repair and review.repairs_enabled and (citation or repair_field(spec, staged, first))):
                    return
                root = ticket.root_task_id or ticket.task_id
                if not review.history.reserve_publication(goal, ticket.acceptance_generation, root, 1, ""):
                    question["detail"] = "修订预算不足或计划已变化。"
                    return
                start = time.monotonic()
                draft = citation[0] if citation else review.verifier.repair(spec, file, first, staged_text=staged)
                if not draft or any(c["status"] != "passed" for c in review.verifier.verify_text(spec, draft)):
                    return
                result.prepared_repair = lambda: (file.digest, draft, start)
            else:
                draft = staged
        if any(c["status"] != "passed" for c in review.verifier.verify_text(spec, draft)):
            return
        if not sources or len(sources) > 4 or len(draft) > 4096 or sum(map(len, sources.values())) > 8000:
            question["detail"] = "请指定较短且可定位的原文和报告，或手动复核。"
            return
        issues = await planner.scrutinize(ticket.user_request[:900], draft, sources)
        if not isinstance(issues, list) or len(issues) > 8:
            raise ValueError
        notes = []
        for item in issues:
            path, line, reason = item["source"], item["line"], item["reason"]
            lines = sources[path].splitlines()
            if (
                type(line) is not int
                or not 1 <= line <= len(lines)
                or not lines[line - 1].strip()
                or not isinstance(reason, str)
                or not reason.strip()
            ):
                raise ValueError
            notes.append(f"{path} 第 {line} 行 · {reason[:100]}")
        if notes:
            question["detail"] = "请复核以下疑点。" + "。".join(notes)
        else:
            question.update(
                status="passed",
                detail="独立上下文未提出疑点，事实仍以程序核对结果为准。",
                digest=sha256(draft.encode()).hexdigest(),
            )
    except BudgetStop as exc:
        question["detail"] = str(exc)
    except Exception as exc:
        logger.warning("Advisory review failed (%s)", type(exc).__name__, exc_info=True)
        question["detail"] = "复核模型未能返回可定位的证据，请手动核对。"


def advisory(ticket, text_digest):
    if not ticket.routing.get("semantic"):
        return []
    check = ticket.routing["semantic"]
    if check["status"] == "passed" and check.get("digest") != text_digest:
        return [dict(key="semantic", status="unknown", detail="待交付稿与复核版本不一致。")]
    return [check]
