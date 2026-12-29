"""Pure-core trajectory analysis, procedural SKILL.md distillation, and admission gate logic."""

from __future__ import annotations

import hashlib
import json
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

_FATAL_SUMMARY_CUES = ("无法完成", "执行失败", "任务失败", "致命错误")
_TITLE_PREFIXES = ("用户要求", "请帮我", "请", "帮我", "查看", "执行")
_SUBSTRING_ERROR_CUES = (
    "operation not permitted",
    "command not found",
    "no such file or directory",
)


def _is_safe_skill_id(candidate: str) -> bool:
    return (
        1 <= len(candidate) <= 48
        and candidate[0].isascii()
        and candidate[0].isalnum()
        and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in candidate)
    )


def sanitize_skill_id(raw: str, *, fallback_seed: str = "") -> str:
    """Normalize arbitrary text into a safe directory/skill identifier."""
    chars: list[str] = []
    prev_sep = False
    for ch in raw.casefold():
        if ch.isascii() and (ch.isalnum() or ch in "_-"):
            chars.append(ch)
            prev_sep = False
        elif not prev_sep:
            chars.append("_")
            prev_sep = True
    ascii_only = "".join(chars).strip("_-")
    if ascii_only and ascii_only[0].isalnum():
        candidate = ascii_only[:48].rstrip("_-")
        if _is_safe_skill_id(candidate):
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


def _collapse_paths_to_basename(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "/":
            j = i + 1
            while j < n and not text[j].isspace() and text[j] not in "'\"":
                j += 1
            token = text[i:j]
            last_slash = token.rfind("/")
            if last_slash > 0 and last_slash < len(token) - 1:
                out.append(token[last_slash + 1 :])
            else:
                out.append(token)
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _normalize_line_numbers(text: str) -> str:
    out: list[str] = []
    n = len(text)
    pos = 0
    while True:
        idx = text.find("line ", pos)
        if idx == -1:
            out.append(text[pos:])
            break
        left_ok = idx == 0 or not (text[idx - 1].isalnum() or text[idx - 1] == "_")
        d_start = idx + 5
        d_end = d_start
        while d_end < n and "0" <= text[d_end] <= "9":
            d_end += 1
        right_ok = d_end > d_start and (d_end == n or not (text[d_end].isalnum() or text[d_end] == "_"))
        if left_ok and right_ok:
            out.append(text[pos:idx])
            out.append("line N")
            pos = d_end
        else:
            out.append(text[pos : idx + 5])
            pos = idx + 5
    return "".join(out)


def _normalize_error_sig(raw_sig: str) -> str:
    norm = _collapse_paths_to_basename(raw_sig.strip())
    norm = _normalize_line_numbers(norm)
    return _one_line(norm, 90)


def _is_ident_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalpha() or ch == "_")


def _find_typed_errors(text: str) -> list[str]:
    found: list[str] = []
    for line in text.splitlines():
        n = len(line)
        i = 0
        while i < n:
            if not _is_ident_char(line[i]):
                i += 1
                continue
            j = i + 1
            while j < n and _is_ident_char(line[j]):
                j += 1
            ident = line[i:j]
            left_ok = i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")
            if left_ok and (ident.endswith("Error") or ident.endswith("Exception")):
                k = j
                while k < n and line[k].isspace():
                    k += 1
                if k < n and line[k] == ":":
                    m = k + 1
                    while m < n and line[m].isspace():
                        m += 1
                    if m < n:
                        found.append(line[i : min(n, m + 80)])
                        i = min(n, m + 80)
                        continue
            i = j
    return found


def _extract_error_signatures(text: str, *, exit_code: int | None = None) -> list[str]:
    raw_sigs: list[str] = []
    raw_sigs.extend(_find_typed_errors(text))
    for line in text.splitlines():
        low = line.casefold()
        for cue in _SUBSTRING_ERROR_CUES:
            idx = low.find(cue)
            if idx != -1:
                raw_sigs.append(line[idx : idx + len(cue) + 60])
        tb = "Traceback (most recent call last)"
        if tb in line:
            raw_sigs.append(tb)
    sigs: list[str] = []
    for raw_sig in raw_sigs:
        norm = _normalize_error_sig(raw_sig)
        if norm and norm not in sigs:
            sigs.append(norm)
    if exit_code is not None and exit_code != 0 and not sigs:
        sigs.append(f"exit_code={exit_code}")
    return sigs[:4]


def _has_ran_zero_tests(content: str) -> bool:
    for needle in ("Ran 0 tests", "Ran 0 test"):
        pos = 0
        nlen = len(needle)
        clen = len(content)
        while True:
            idx = content.find(needle, pos)
            if idx == -1:
                break
            end = idx + nlen
            left_ok = idx == 0 or not (content[idx - 1].isalnum() or content[idx - 1] == "_")
            right_ok = end == clen or not (content[end].isalnum() or content[end] == "_")
            if left_ok and right_ok:
                return True
            pos = idx + 1
    return False


def _is_fatal_summary(summary: str) -> bool:
    return summary.lstrip().startswith("[ERROR]") or any(cue in summary for cue in _FATAL_SUMMARY_CUES)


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
            if expected == "tests" and _has_ran_zero_tests(content):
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
    elif not blocked and not trace_data.get("error") and final_summary and not _is_fatal_summary(final_summary):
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
        cleaned = first_line
        for prefix in _TITLE_PREFIXES:
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix) :].lstrip()
                break
        cleaned = cleaned.strip("「」\"'：: ")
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
