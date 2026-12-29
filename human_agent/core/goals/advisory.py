"""Secondary advisory review for confirmed goal steps."""

from __future__ import annotations

from hashlib import sha256
import logging

from .resources import BudgetStop

logger = logging.getLogger(__name__)


def _read_utf8(verifier, path: str) -> str | None:
    data = verifier.read_bytes(path)
    if data is None or b"\0" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        return None


async def inspect_claims(review, planner, ticket, result, goal):
    question = dict(key="semantic", status="unknown", detail="语义复核缺少同版本材料，请核对。")
    ticket.routing["semantic"] = question
    try:
        spec = review._current_spec(ticket)
        readback = result.file_readback
        if not readback or result.artifact_paths != [spec["artifact"]]:
            return
        file = readback()
        if not file or not file.digest or not review.verifier.matches(file.path, file.digest):
            return
        draft = _read_utf8(review.verifier, file.path)
        if draft is None:
            return
        sources: dict[str, str] = {}
        for src in spec.get("sources", ()):
            path = src.get("path", "")
            digest = src.get("digest", "")
            if not path or not digest or not review.verifier.matches(path, digest):
                return
            text = _read_utf8(review.verifier, path)
            if text is None:
                return
            sources[path] = text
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
