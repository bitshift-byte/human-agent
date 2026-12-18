"""Pure-core trajectory analysis, procedural SKILL.md distillation, and admission gate logic."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any

from human_agent.contracts import (
    MAX_SKILL_CHARS,
    AgentSkillMetadata,
    SkillDraftProposal,
    TraceEvidence,
    conversation_keywords,
    is_test_command,
    utc_now_iso,
)

_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b([A-Za-z_]*(?:Error|Exception))\s*:\s*([^\n]{1,80})"),
    re.compile(r"(Operation not permitted[^\n]{0,60})", re.IGNORECASE),
    re.compile(r"(command not found[^\n]{0,60}|No such file or directory[^\n]{0,60})", re.IGNORECASE),
    re.compile(r"(Traceback \(most recent call last\))"),
)
_FATAL_SUMMARY_RE = re.compile(r"(?:^\s*\[ERROR\]|无法完成|执行失败|任务失败|致命错误)")
_SAFE_SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def sanitize_skill_id(raw: str, *, fallback_seed: str = "") -> str:
    """Normalize arbitrary text into a safe directory/skill identifier."""
    ascii_only = re.sub(r"[^a-z0-9_-]+", "_", raw.casefold()).strip("_-")
    if ascii_only and ascii_only[0].isalnum():
        candidate = ascii_only[:48].rstrip("_-")
        if _SAFE_SKILL_ID_RE.fullmatch(candidate):
            return candidate
    seed = fallback_seed or raw or "workflow"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
    return f"skill_{digest}"


def _one_line(text: str, limit: int = 120) -> str:
    return " ".join(text.split())[:limit]


def _jaccard(left: str, right: str) -> float:
    a = {tok for tok in conversation_keywords(left.casefold()) if len(tok) >= 2}
    b = {tok for tok in conversation_keywords(right.casefold()) if len(tok) >= 2}
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _extract_error_signatures(text: str, *, exit_code: int | None = None) -> list[str]:
    sigs: list[str] = []
    for pattern in _ERROR_PATTERNS:
        for match in pattern.finditer(text):
            raw_sig = match.group(0).strip()
            # Normalize volatile numbers/paths inside error detail so identical causes cluster reliably.
            norm = re.sub(r"/[^\s'\"]+/([^/\s'\"]+)", r"\1", raw_sig)
            norm = re.sub(r"\bline \d+\b", "line N", norm)
            norm = _one_line(norm, 90)
            if norm and norm not in sigs:
                sigs.append(norm)
    if exit_code is not None and exit_code != 0 and not sigs:
        sigs.append(f"exit_code={exit_code}")
    return sigs[:4]


def _yaml_scalar(value: str) -> str:
    """JSON-quoted single-line string (always valid YAML 1.2 scalar)."""
    return json.dumps(_one_line(value, 240), ensure_ascii=False)


_READ_TOOLS = {"list_workspace_dir", "read_file_slice", "view_file_outline", "rg_search", "fetch_webpage_text", "web_search"}
_COMMAND_TOOLS = {"run_workspace_command", "run_shell_command"}
_EVIDENCE_LABELS = {
    "read_observed": "读取工具返回了内容",
    "write_observed": "写入工具报告成功，未独立核对目标产物",
    "command_succeeded": "执行回执显示命令退出码为 0",
}


def extract_trace_evidence(trace_data: dict[str, Any], trace_name: str) -> TraceEvidence:
    """Record only observed tool outcomes. The trace precedes the runtime's final task verdict."""
    messages = trace_data.get("messages")
    if not isinstance(messages, list):
        messages = []
    expected = str(trace_data.get("expected_result") or "")
    last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
    final_summary = ""
    if last.get("type") == "ai" and not last.get("tool_calls") and isinstance(last.get("content"), str):
        final_summary = last["content"].strip()

    tool_sequence: list[str] = []
    command_results: dict[str, int] = {}
    error_signatures: list[str] = []
    blocked = False
    failed = False
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("type") != "tool":
            continue
        name = str(msg.get("name") or "")
        content = str(msg.get("content") or "").strip()
        status = msg.get("status")
        if name == "request_missing_input":
            blocked = True
            continue
        if status == "error":
            failed = True
            error_signatures.extend(_extract_error_signatures(content))
            continue
        if name in _COMMAND_TOOLS:
            receipt = msg.get("command_result")
            # Older traces omitted tool status, but still carried structured execution receipts.
            if status not in (None, "success") or not isinstance(receipt, dict) or receipt.get("executed") is not True:
                blocked = True
                continue
            command, code = receipt.get("command"), receipt.get("exit_code")
            if not isinstance(command, str) or not command.strip() or type(code) is not int:
                blocked = True
                continue
            if expected == "tests" and not is_test_command(command):
                continue
            command_results[command] = code
            if code != 0:
                error_signatures.extend(_extract_error_signatures(content, exit_code=code))
                continue
            if expected == "tests" and re.search(r"\bRan 0 tests?\b", content):
                blocked = True
                continue
        elif status != "success" or not name or not content:
            continue
        tool_sequence.append(name)

    raw_steps = trace_data.get("step_count")
    ev = TraceEvidence(
        trace_file=trace_name,
        task_id=str(trace_data.get("task_id") or trace_name.removesuffix("_react_trace.json")),
        organ_id=str(trace_data.get("organ_id") or "organ_unknown"),
        instruction=str(trace_data.get("instruction") or "").strip(),
        step_count=raw_steps if type(raw_steps) is int and raw_steps >= 0 else len(tool_sequence),
        tool_sequence=tool_sequence,
        commands=[_one_line(command, 160) for command, code in command_results.items() if code == 0],
        error_signatures=list(dict.fromkeys(error_signatures)),
        final_summary=_one_line(final_summary, 280),
    )
    # A successful retry supersedes only that same command's failure.
    if failed or any(command_results.values()):
        ev.verification_status = "failure_observed"
    elif not blocked and not trace_data.get("error") and final_summary and not _FATAL_SUMMARY_RE.search(final_summary):
        if expected == "inspect" and _READ_TOOLS.intersection(tool_sequence):
            ev.verification_status = "read_observed"
        elif (expected == "file" and "write_workspace_file" in tool_sequence
              or expected == "code_change" and "apply_patch" in tool_sequence):
            ev.verification_status = "write_observed"
        elif expected in ("", "command", "tests", "inspect") and ev.commands:
            ev.verification_status = "command_succeeded"
    ev.succeeded = ev.verification_status in _EVIDENCE_LABELS
    return ev


def _derive_skill_title(instruction: str, tool_sequence: list[str]) -> str:
    first_line = _one_line(instruction.splitlines()[0] if instruction else "", 52)
    if first_line:
        cleaned = re.sub(r"^(?:用户要求|请帮我|请|帮我|查看|执行)\s*", "", first_line).strip("「」\"'：: ")
        if cleaned:
            return cleaned[:48]
    if tool_sequence:
        uniq = list(dict.fromkeys(tool_sequence))[:3]
        return f"多步流程（{' + '.join(uniq)}）"[:48]
    return "复盘沉淀流程"


def _render_new_skill_markdown(ev: TraceEvidence, name: str, description: str) -> str:
    unique_tools = list(dict.fromkeys(ev.tool_sequence))
    steps = [f"{idx}. 调用 `{tool}` 推进对应子步骤。" for idx, tool in enumerate(unique_tools[:8], start=1)]
    if not steps:
        steps = ["1. 按任务指令分阶段核对工作区状态并完成交付。"]
    cmd_lines = [f"- 验证命令：`{cmd}`" for cmd in ev.commands[:4]]
    if not cmd_lines:
        cmd_lines = ["- 确认工具调用均无未解决异常，并汇总客观输出结果。"]

    allowed_line = f"allowed-tools: {_yaml_scalar(' '.join(unique_tools[:8]))}\n" if unique_tools else ""
    body = (
        f"---\n"
        f"name: {_yaml_scalar(name)}\n"
        f"description: {_yaml_scalar(description)}\n"
        f"{allowed_line}"
        f"---\n\n"
        f"# {name}\n\n"
        f"## 适用场景\n\n"
        f"- 原始指令线索：{_one_line(ev.instruction, 180) or name}\n"
        f"- 来源专员：`{ev.organ_id}`\n\n"
        f"## 推荐执行步骤\n\n"
        + "\n".join(steps)
        + "\n\n## 客观验收检查\n\n"
        + "\n".join(cmd_lines)
        + "\n"
    )
    return body[:MAX_SKILL_CHARS]


def _match_existing_skill(
    ev: TraceEvidence,
    existing_skills: list[AgentSkillMetadata],
) -> AgentSkillMetadata | None:
    best: tuple[float, AgentSkillMetadata] | None = None
    low_instr = ev.instruction.casefold()
    for skill in existing_skills:
        if skill.skill_id.casefold() in low_instr:
            return skill
        score = _jaccard(ev.instruction, f"{skill.name} {skill.description}")
        if score >= 0.28 and (best is None or score > best[0]):
            best = (score, skill)
    return best[1] if best is not None else None


def evaluate_skill_candidates(
    evidences: list[TraceEvidence],
    existing_skills: list[AgentSkillMetadata],
    known_fingerprints: set[str],
    *,
    now_iso: str | None = None,
) -> list[SkillDraftProposal]:
    """Apply deterministic Admission Gate rules to propose new skills or failure refinement patches."""
    ts = now_iso or utc_now_iso()
    proposals: list[SkillDraftProposal] = []
    seen_fps = set(known_fingerprints)
    existing_ids = {s.skill_id.casefold() for s in existing_skills}

    # 1. Multi-step trajectories with observed results can be submitted for review.
    for ev in evidences:
        if not ev.succeeded or ev.verification_status not in _EVIDENCE_LABELS:
            continue
        unique_tools = list(dict.fromkeys(ev.tool_sequence))
        if ev.step_count < 3 and len(unique_tools) < 2:
            continue

        kw_anchor = "|".join(sorted(conversation_keywords(ev.instruction.casefold())[:6]))
        tool_anchor = ",".join(sorted(unique_tools))
        fp_src = f"new:{ev.organ_id}:{tool_anchor}:{kw_anchor}"
        fingerprint = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:16]
        if fingerprint in seen_fps:
            continue

        title = _derive_skill_title(ev.instruction, unique_tools)
        desc = f"参考 {ev.step_count} 步操作记录生成的待审流程。{title}（工具：{'、'.join(unique_tools[:4]) or '标准工具'}）。"[:240]
        if any(
            _jaccard(f"{title} {ev.instruction[:120]}", f"{s.name} {s.description}") >= 0.72
            for s in existing_skills
        ):
            continue

        raw_id = sanitize_skill_id(ev.instruction, fallback_seed=f"{ev.organ_id}_{fingerprint}")
        if raw_id.casefold() in existing_ids:
            continue

        skill_md = _render_new_skill_markdown(ev, title, desc)
        evidence_summary = (
            f"基于轨迹 {ev.trace_file}（{ev.organ_id}，共 {ev.step_count} 步，"
            f"工具序列：{' -> '.join(unique_tools[:6]) or '无'}，{_EVIDENCE_LABELS[ev.verification_status]}）。尚未验证复用效果。"
        )
        seen_fps.add(fingerprint)
        existing_ids.add(raw_id.casefold())
        proposals.append(
            SkillDraftProposal(
                draft_id=f"draft_{fingerprint[:12]}",
                fingerprint=fingerprint,
                kind="new_skill",
                skill_id=raw_id,
                name=title,
                description=desc,
                skill_markdown=skill_md,
                diff_preview="",
                target_skill_path=None,
                source_traces=[ev.trace_file],
                evidence_summary=evidence_summary,
                verification_status=ev.verification_status,
                confidence=0.82 if ev.commands else 0.72,
                status="pending",
                created_at=ts,
            )
        )

    # 2. Recurring failures -> refine_patch anti-pattern drafts
    failure_groups: dict[tuple[str, str], list[tuple[TraceEvidence, AgentSkillMetadata | None]]] = defaultdict(list)
    for ev in evidences:
        if ev.succeeded or not ev.error_signatures:
            continue
        matched = _match_existing_skill(ev, existing_skills)
        target_key = matched.skill_id if matched is not None else ev.organ_id
        primary_sig = ev.error_signatures[0]
        failure_groups[(target_key, primary_sig)].append((ev, matched))

    for (target_key, primary_sig), items in sorted(failure_groups.items()):
        if len(items) < 2:
            continue
        fp_src = f"patch:{target_key}:{primary_sig}"
        fingerprint = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:16]
        if fingerprint in seen_fps:
            continue

        matched_skill = next((m for _, m in items if m is not None), None)
        skill_id = matched_skill.skill_id if matched_skill else sanitize_skill_id(f"{target_key}_guardrails", fallback_seed=fp_src)
        target_path = matched_skill.skill_md_path if matched_skill else None
        name = f"{matched_skill.name if matched_skill else target_key} 防坑补丁"[:64]
        desc = f"针对连续 {len(items)} 次复现错误「{primary_sig[:80]}」补充规避约束。"[:240]

        patch_section = (
            f"## 踩坑与防错清单（睡眠复盘 {fingerprint[:6]}）\n\n"
            f"- 复现异常：`{primary_sig}`（命中 {len(items)} 份失败轨迹）\n"
            f"- 触发上下文：{_one_line(items[0][0].instruction, 140)}\n"
            f"- 规避要求：执行前先校验依赖环境、路径权限与前置条件；若命令行非零退出，需先修正根因后再重试验收。\n"
        )
        diff_preview = "\n".join(f"+ {line}" for line in patch_section.splitlines())
        traces = [ev.trace_file for ev, _ in items]
        evidence_summary = (
            f"在 {len(items)} 份失败轨迹（{', '.join(traces[:4])}）中均检测到错误签名 `{primary_sig}`。"
        )
        seen_fps.add(fingerprint)
        proposals.append(
            SkillDraftProposal(
                draft_id=f"patch_{fingerprint[:12]}",
                fingerprint=fingerprint,
                kind="refine_patch",
                skill_id=skill_id,
                name=name,
                description=desc,
                skill_markdown=patch_section,
                diff_preview=diff_preview,
                target_skill_path=target_path,
                source_traces=traces,
                evidence_summary=evidence_summary,
                verification_status="failure_observed",
                confidence=0.85,
                status="pending",
                created_at=ts,
            )
        )

    return proposals
