"""Deterministic result-review bounds and safe continuation envelopes."""

from __future__ import annotations

import hashlib
from dataclasses import replace

from human_agent.contracts import (
    BrainReviewAction, BrainReviewDecision, HandoffPacket, OrganReportPacket, OrganResult, OrganTicket, TaskContextPack,
    compact_task_feedback, has_internal_collaboration_path, sanitize_deliverable_text, visible_task_text,
)

from human_agent.core.cognition import ExperienceLedger, PreDispatchIntuitionCompiler

MAX_FOLLOWUP_ROUNDS = 2
Action = BrainReviewAction
_FINAL_ACTIONS = frozenset({Action.DELIVER, Action.ASK_USER})
_ALL_ACTIONS = frozenset(Action)
_WORKFLOW_TERMS = ("CerebellumOrchestrator", "小脑", "编排器官", "交接备忘", "协作备忘", "协作看板", "交接笔记")
_ADVICE_TERMS = ("建议", "推荐", "请", "应当", "应该", "需要", "should", "recommend", "consider", "please")
_NEGATIVE_ADVICE_TERMS = ("无需", "不必", "不用", "不需要", "不建议", "不推荐", "不要", "没有必要", "no need", "should not", "not recommended")
_EPHEMERAL_PREFIXES = ("task_", "plan_", "approval_", "0x")
_HEX_CHARS = frozenset("0123456789abcdef")
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def _strip_code_fences(text: str) -> str:
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "\n".join(out)


def _strip_ephemeral_tokens(text: str) -> str:
    tokens: list[str] = []
    for word in text.split():
        lowered = word.strip(".,;:()[]{}\"'`")
        if lowered.startswith(("task_", "plan_", "approval_")) and len(lowered) > 5 and all(ch in _ID_CHARS for ch in lowered):
            continue
        if lowered.startswith("0x") and len(lowered) > 2 and all(ch in _HEX_CHARS for ch in lowered[2:]):
            continue
        tokens.append(word)
    return " ".join(tokens)


def _is_table_divider(line: str) -> bool:
    return bool(line) and all(ch in " \t|:-" for ch in line)


def _strip_list_prefix(line: str) -> str:
    if len(line) >= 2 and line[0] in "-+*" and line[1] in " \t":
        return line[2:].lstrip()
    idx = 0
    while idx < len(line) and line[idx].isdigit():
        idx += 1
    if idx > 0 and idx + 1 < len(line) and line[idx] in ".)" and line[idx + 1] in " \t":
        return line[idx + 2:].lstrip()
    return line


def _extract_numbers(text: str) -> set[str]:
    result: set[str] = set()
    n = len(text)
    i = 0
    while i < n:
        if text[i].isdigit() or (text[i] in "+-−" and i + 1 < n and text[i + 1].isdigit()):
            start = i
            if text[i] in "+-−":
                i += 1
            while i < n and text[i].isdigit():
                i += 1
            while i + 1 < n and text[i] in ".," and text[i + 1].isdigit():
                i += 1
                while i < n and text[i].isdigit():
                    i += 1
            j = i
            while j < n and text[j] in " \t":
                j += 1
            if j < n and text[j] in "%％":
                i = j + 1
            raw = text[start:i].replace(" ", "").replace("\t", "").replace("−", "-").replace("％", "%")
            result.add(raw)
        else:
            i += 1
    return result


def _find_advice_pos(line: str) -> int:
    lowered = line.casefold()
    best = -1
    for term in _ADVICE_TERMS:
        idx = lowered.find(term)
        if idx < 0:
            continue
        if term.isascii():
            before_ok = idx == 0 or lowered[idx - 1] not in _WORD_CHARS
            after = idx + len(term)
            after_ok = after >= len(lowered) or lowered[after] not in _WORD_CHARS
            if not (before_ok and after_ok):
                continue
        if best < 0 or idx < best:
            best = idx
    return best


def _split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    for ch in text:
        if ch in "。！？!?\n":
            if buf:
                parts.append("".join(buf))
                buf.clear()
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def approval_rejected(result: OrganResult) -> bool:
    return result.approval_denied or False in (result.merge_approved, result.baseline_approved)


def runtime_failure_reply(result: OrganResult, expected_result: str) -> str:
    """Keep execution diagnostics in the review packet and attempt history."""
    if not result.runtime_failure or result.success or result.needs_input:
        return ""
    if approval_rejected(result):
        return "这项操作未获批准，已停止自动续做。"
    if result.spinal_violation:
        return "任务已被安全规则拦截。"
    if result.runtime_failure == "retrieval_loop":
        if expected_result == "file":
            return "我没能核实足够的材料，这次未能交付文件。"
        return "我没能从现有材料中核实结果。"
    return "这次处理未能完成，暂无可交付的结果。"


def _finding(value: str, limit: int) -> str:
    text = _strip_code_fences(visible_task_text(value))
    return compact_task_feedback(sanitize_deliverable_text(text, limit=None), limit)


def _user_facing_terms(text: str, request: str) -> str:
    folded_request = request.casefold()
    result = text
    for term in _WORKFLOW_TERMS:
        if term.casefold() in folded_request:
            continue
        lowered = result.casefold()
        target = term.casefold()
        out: list[str] = []
        pos = 0
        while True:
            idx = lowered.find(target, pos)
            if idx < 0:
                out.append(result[pos:])
                break
            out.append(result[pos:idx])
            out.append("任务调度")
            pos = idx + len(term)
        result = "".join(out)
    return result


def failure_fingerprint(result: OrganResult) -> str:
    code = result.verification_exit_code if result.verification_passed is False and result.verification_exit_code is not None else result.exit_code
    if code in (None, 0):
        return ""
    detail = result.verification_message or result.structured_findings or result.one_line_summary
    normalized = _strip_ephemeral_tokens(" ".join(detail.casefold().split()))
    return hashlib.sha256(f"{code}:{normalized[:1200]}".encode()).hexdigest()


def allowed_review_actions(ticket: OrganTicket, result: OrganResult) -> tuple[frozenset[Action], str]:
    if approval_rejected(result):
        return frozenset({Action.DELIVER}), "审批未批准"
    if result.spinal_violation:
        return frozenset({Action.DELIVER}), "安全规则已拦截"
    if result.needs_input:
        return frozenset({Action.ASK_USER}), ""
    # A runtime abort supplies no evidence that the user owes us materials.
    final = frozenset({Action.DELIVER}) if result.runtime_failure else _FINAL_ACTIONS
    if result.runtime_failure == "tool_loop":
        return final, "工具调用已中止，不能确认重复执行是否安全"
    if ticket.limb_plan is not None and ticket.limb_plan.document_plan:
        # A generic engineering handoff loses the step's approved file and input scopes.
        return final, "文档协作必须保留每一步的材料与交付范围"
    fingerprint = failure_fingerprint(result)
    if fingerprint and fingerprint == ticket.previous_failure_fingerprint:
        return final, "连续两轮出现同一错误"
    if ticket.followup_round >= min(ticket.max_followup_rounds, MAX_FOLLOWUP_ROUNDS):
        return final, "已达到自动续做上限"
    available = _ALL_ACTIONS - {Action.ASK_USER} if result.runtime_failure else _ALL_ACTIONS
    if ticket.limb_plan is not None or ticket.peer_capability is not None:
        return available - {Action.FOLLOWUP_SAME_ORGAN}, ""
    return available, ""


def build_report(
    ticket: OrganTicket, result: OrganResult, name: str, reason: str, *, user_style_hint: str = "",
) -> OrganReportPacket:
    summary = _finding(result.one_line_summary, 240)
    findings = _finding(result.structured_findings, 800)
    if (result.command_summary or ticket.expected_result in {"command", "tests"}) and not (
        result.needs_input or result.runtime_failure
    ):
        summary = result.command_summary or f"执行{'成功' if result.success else '未成功'}，退出码 {result.exit_code}。"
        findings = ""
    elif result.verification_passed is False and not approval_rejected(result) and not result.needs_input:
        summary = "验收未通过。"
    merged = result.success and result.merge_approved is True and not approval_rejected(result)
    if merged:
        # The runner's prose precedes approval and merge. Current state comes from the worktree receipt.
        findings = "人工审批已通过，改动已合并到目标工作区。"
        if result.verification_passed is True:
            findings += f"隔离验收通过，退出码 {result.verification_exit_code if result.verification_exit_code is not None else result.exit_code}。"
    deliverable = ""
    if (
        result.success and not result.needs_input and not approval_rejected(result)
        and not result.spinal_violation and result.verification_passed is not False
        and (not merged or (ticket.limb_plan is not None and result.deliverable_text))
        and not (result.command_summary or ticket.expected_result in {"command", "tests"})
    ):
        raw = result.deliverable_text or (result.one_line_summary if len(result.one_line_summary) > 240 else "")
        deliverable = sanitize_deliverable_text(_user_facing_terms(raw, ticket.user_request))
    # Approval diffs remain available in the UI, outside the specialist's file sandbox.
    artifacts = [path for path in result.artifact_paths
                 if path.rsplit("/", 1)[-1] != f"{result.task_id}_changes.patch"]
    return OrganReportPacket(
        user_request=ticket.user_request[:2400],
        current_goal=(ticket.context_pack.topic_goal if ticket.context_pack else "")[:300],
        organ_id=result.organ_id, organ_name=name, followup_round=ticket.followup_round,
        one_line_summary=summary, structured_findings=findings, success=result.success,
        exit_code=result.exit_code, verification_passed=result.verification_passed,
        merge_approved=result.merge_approved, needs_input=result.needs_input,
        changed_files=tuple(path[:240] for path in result.changed_files[:8]),
        artifact_paths=tuple(path[:240] for path in artifacts[:8]),
        baseline_approved=result.baseline_approved, stop_reason=reason, expected_result=ticket.expected_result,
        followup_instruction=ticket.instruction[:800] if ticket.followup_round else "",
        merge_completed=merged, verification_exit_code=result.verification_exit_code,
        deliverable_text=deliverable, user_style_hint=user_style_hint.strip()[:400],
        runtime_failure=result.runtime_failure,
    )


def ensure_valuable_delivery(reply: str, packet: OrganReportPacket) -> str:
    """Require evidence of report coverage before using a rewritten reply."""
    report = packet.deliverable_text
    if not report:
        return reply
    if packet.merge_completed:
        return f"{packet.structured_findings}\n\n{report}".strip()
    if has_internal_collaboration_path(reply) or _user_facing_terms(reply, packet.user_request) != reply:
        return report
    reply = sanitize_deliverable_text(reply, 4000)
    reply_lower = reply.casefold()
    report_lower = report.casefold()
    added_negation = {
        term for term in _NEGATIVE_ADVICE_TERMS
        if term in reply_lower and term not in report_lower
    }
    return reply if not added_negation and _covers_report(reply, report) else report


def _coverage_terms(text: str) -> set[str]:
    lowered = text.casefold()
    terms: set[str] = set()
    buf: list[str] = []
    for ch in lowered:
        if ("a" <= ch <= "z") or (buf and (ch.isdigit() or ch == "_")):
            buf.append(ch)
        else:
            if buf:
                terms.add("".join(buf))
                buf.clear()
    if buf:
        terms.add("".join(buf))
    for i in range(len(text) - 1):
        a, b = text[i], text[i + 1]
        if "\u3400" <= a <= "\u9fff" and "\u3400" <= b <= "\u9fff":
            terms.add(a + b)
    return terms


def _covers_report(reply: str, report: str) -> bool:
    def normalized(text: str) -> str:
        return "".join(
            ch for ch in text.casefold().replace("−", "-")
            if ch.isalnum() or ch in "_+%.-"
        )

    def row(line: str) -> tuple[str, ...]:
        return tuple(normalized(cell) for cell in line.strip().strip("|").split("|"))

    if report in reply:
        return True
    terms = _coverage_terms(reply)
    numbers = _extract_numbers(reply)
    advice_terms = [_coverage_terms(line) for line in _split_sentences(reply) if _find_advice_pos(line) >= 0]
    lines = [
        line for raw in report.splitlines()
        if (line := raw.strip()) and not line.startswith(("#", "```", "~~~"))
        and not _is_table_divider(line) and not line.endswith((":", "："))
    ]
    if not lines:
        return bool(reply) and normalized(report) in normalized(reply)
    reply_rows = {row(line) for line in reply.splitlines() if "|" in line}
    compact_reply = normalized(reply)
    for line in lines:
        if "|" in line:
            if row(line) not in reply_rows:
                return False
            continue
        line = _strip_list_prefix(line)
        values = _extract_numbers(line)
        if normalized(line) in compact_reply and not values - numbers:
            continue
        # Keep numeric statements together with their labels, as with a table row.
        if values:
            return False
        expected = _coverage_terms(line)
        if not expected or len(terms & expected) * 3 < len(expected):
            return False
        advice_idx = _find_advice_pos(line)
        if advice_idx >= 0:
            expected_advice = _coverage_terms(line[advice_idx:])
            if not any(len(candidate & expected_advice) * 3 >= len(expected_advice) for candidate in advice_terms):
                return False
    return True


def can_fast_deliver(ticket: OrganTicket, result: OrganResult, packet: OrganReportPacket) -> bool:
    """Return True only when deterministic program receipts already suffice for direct delivery."""
    if (
        ticket.goal_step
        or not result.success
        or result.needs_input
        or result.spinal_violation
        or approval_rejected(result)
        or result.verification_passed is False
    ):
        return False
    if ticket.expected_result in {"command", "tests"} and bool(result.command_summary) and not packet.deliverable_text:
        return True
    if packet.merge_completed and result.verification_passed is True and (
        ticket.expected_result == "code_change" or not packet.deliverable_text
    ):
        return True
    if (
        ticket.expected_result == "file"
        and not ticket.limb_plan
        and bool(packet.artifact_paths)
        and result.exit_code == 0
    ):
        return True
    if (
        ticket.limb_plan is not None
        and not ticket.limb_plan.document_plan
        and ticket.expected_result == "inspect"
        and result.exit_code == 0
        and bool(packet.deliverable_text)
        and not result.one_line_summary.startswith("并行检查部分完成")
    ):
        return True
    return False


def fast_delivery_decision(packet: OrganReportPacket) -> BrainReviewDecision:
    parts = [part.strip() for part in (packet.structured_findings, packet.deliverable_text) if part and part.strip()]
    reply = "\n\n".join(parts) if parts else packet.one_line_summary.strip()
    return BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=reply[:4000], review_tokens=0)


def continuation_ticket(
    ticket: OrganTicket, result: OrganResult, packet: OrganReportPacket,
    *, task_id: str, target_organ: str, skill_doc_path: str | None, instruction: str, handoff: bool = False,
) -> OrganTicket:
    if result.task_id != ticket.task_id or result.organ_id != ticket.organ_id:
        raise ValueError("续做回执与原任务不匹配。")
    same = target_organ == ticket.organ_id and not handoff
    # A successfully merged checkout no longer exists. Further edits start at the new main revision.
    worktree = (result.worktree or ticket.worktree) if same and not (result.success and result.merge_approved) else None
    summary = packet.one_line_summary
    if packet.artifact_paths:
        summary += "。产物 " + "、".join(packet.artifact_paths[:3])
    previous = _finding(f"{summary}。补查要求 {instruction[:240]}", 450)
    context_pack = ticket.context_pack or TaskContextPack(user_request=ticket.user_request)
    attempt = ExperienceLedger.attempt(ticket, result)
    routing = {key: val for key, val in ticket.routing.items()
               if key not in {"intuition_item_ids", "intuition_prompt", "intuition_chars"}}
    context_pack = replace(
        context_pack, recent_context=previous,
        intuition_prompt=PreDispatchIntuitionCompiler.corrective_prompt(attempt["failed_checks"]),
        recent_artifacts=list(dict.fromkeys([*packet.artifact_paths, *context_pack.recent_artifacts]))[:5],
    )
    handoff = [] if same else [HandoffPacket(
        f"round_{ticket.followup_round}", ticket.organ_id, None, None, packet.one_line_summary,
        list(packet.changed_files), list(packet.artifact_paths), packet.verification_passed,
    )]
    return replace(
        ticket, task_id=task_id, organ_id=target_organ, skill_doc_path=skill_doc_path,
        instruction=instruction, previous_attempt_summary=previous, context_pack=context_pack,
        root_task_id=ticket.root_task_id or ticket.task_id, followup_round=ticket.followup_round + 1,
        max_followup_rounds=min(ticket.max_followup_rounds, MAX_FOLLOWUP_ROUNDS),
        cli_session_id=result.cli_session_id if same else None, worktree=worktree,
        worktree_key=(ticket.worktree_key or (worktree.worktree_id if worktree else ticket.task_id)) if same else None,
        worktree_base_ref=ticket.worktree_base_ref if worktree else None, worktree_branch=None,
        handoff_packets=handoff, limb_plan=None, peer_capability=None, peer_id=None,
        previous_failure_fingerprint=failure_fingerprint(result),
        prior_attempts=[*ticket.prior_attempts, attempt], routing=routing,
    )
