"""Trajectory -> agentskills.io SKILL.md distiller with deterministic Admission Gate."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import httpx
from openai import OpenAI

from human_agent.adapters.skills import parse_skill_frontmatter
from human_agent.contracts import (
    MAX_SKILL_CHARS,
    AgentSkillMetadata,
    SkillDraftProposal,
    SkillDraftStatus,
    TraceEvidence,
    utc_now_iso,
)
from human_agent.core.skill_evolution import (
    evaluate_skill_candidates,
    extract_trace_evidence,
    sanitize_skill_id,
)
from human_agent.ports import SkillDraftStore, SkillRegistryPort

from .skill_growth import VerifiedSkillGrowth, is_growth

_LOG = logging.getLogger(__name__)
_SAFE_DIR_START = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_SAFE_DIR_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_TRACE_DIGEST_LIMIT = 3500


def _is_safe_dir_id(value: str) -> bool:
    return (
        1 <= len(value) <= 48
        and value[0] in _SAFE_DIR_START
        and all(ch in _SAFE_DIR_CHARS for ch in value[1:])
    )


def _strip_think_tags(text: str) -> str:
    out: list[str] = []
    pos = 0
    while True:
        start = text.find("<think>", pos)
        if start == -1:
            out.append(text[pos:])
            break
        end = text.find("</think>", start + 7)
        if end == -1:
            out.append(text[pos:])
            break
        out.append(text[pos:start])
        pos = end + 8
    return "".join(out).strip()


def _strip_markdown_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        rest = cleaned[3:]
        low = rest.lower()
        if low.startswith("markdown"):
            rest = rest[8:]
        elif low.startswith("md"):
            rest = rest[2:]
        cleaned = rest.lstrip()
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3].rstrip()
    return cleaned
_DISTILL_SYSTEM_PROMPT = (
    "你是 Human Agent 的程序性技能提炼器。请把给定的真实执行轨迹精炼为一份可直接复用的 "
    "agentskills.io 标准 SKILL.md 文档。\n"
    "要求：\n"
    "1. 若原草案是新技能（new_skill），必须包含有效 YAML frontmatter（至少含 `name`、`description`、"
    "可选 `allowed-tools`），随后按以下清晰的 Markdown 分节输出正文：\n"
    "   - `## 适用边界`：明确触发条件、前置输入与不适用场景。\n"
    "   - `## 执行步骤`：可复用的有序步骤与关键工具调用策略（并行读取、先读后改等）。\n"
    "   - `## 已验证参数与命令`：仅保留轨迹里真实跑通的参数、路径模式或验证命令。\n"
    "   - `## 常见坑与验证要点`：轨迹暴露的报错根因、隔离边界、缺材处理与验收标准。\n"
    "   禁止输出空洞套话，仅保留轨迹里有证据支撑的具体细节。\n"
    "2. 若原草案是防坑补丁（refine_patch），直接输出一个以 `## ` 开头的 Markdown 防错章节，写清失败现象、根因与规避动作。\n"
    "3. 只输出最终 Markdown 内容本身，不要额外寒暄。"
)


def _build_trace_digest(raw_trace: dict[str, Any]) -> str:
    lines: list[str] = [
        f"task_id={raw_trace.get('task_id', '')}, organ={raw_trace.get('organ_id', '')}, steps={raw_trace.get('step_count', 0)}",
        f"instruction={str(raw_trace.get('instruction', ''))[:600]}",
    ]
    for msg in raw_trace.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        mtype = msg.get("type")
        if mtype == "ai":
            for tc in msg.get("tool_calls") or []:
                if isinstance(tc, dict):
                    lines.append(f"CALL {tc.get('name')}: {json.dumps(tc.get('args', {}), ensure_ascii=False)[:220]}")
            if msg.get("content"):
                lines.append(f"AI: {str(msg.get('content'))[:300]}")
        elif mtype == "tool":
            cmd = msg.get("command_result")
            cmd_info = f" cmd_exit={cmd.get('exit_code')}" if isinstance(cmd, dict) and "exit_code" in cmd else ""
            lines.append(f"TOOL({msg.get('name', '')}{cmd_info}): {str(msg.get('content', ''))[:260]}")
    return "\n".join(lines)[:_TRACE_DIGEST_LIMIT]


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete_on_close=False,
    ) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.replace(tmp.name, path)


class TrajectorySkillDistiller(VerifiedSkillGrowth):
    """Sleep-time distiller that converts verified/failing traces into pending SKILL.md drafts."""

    def __init__(
        self,
        *,
        logs_dir: Path,
        draft_store: SkillDraftStore,
        workspace_dir: Path,
        skill_registry: SkillRegistryPort | None = None,
        max_traces_per_run: int = 50,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        semantic_refiner: Callable[[SkillDraftProposal, dict[str, Any]], str | None] | None = None,
    ) -> None:
        super().__init__(workspace_dir, draft_store)
        self._logs_dir = Path(logs_dir)
        self._draft_store = draft_store
        self._workspace_dir = Path(workspace_dir)
        self._skill_registry = skill_registry
        self._max_traces = max(1, min(max_traces_per_run, 200))
        self._api_key = (api_key or "").strip()
        self._base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self._model = (model or "gpt-4o-mini").strip()
        self._semantic_refiner = semantic_refiner

    def _llm_refine(self, draft: SkillDraftProposal, raw_trace: dict[str, Any]) -> str | None:
        if not self._api_key:
            return None
        user_msg = (
            f"草案类型：{draft.kind}\n"
            f"当前骨架：\n{draft.skill_markdown}\n\n"
            f"参考轨迹摘要：\n{_build_trace_digest(raw_trace)}"
        )
        with httpx.Client(trust_env=False, timeout=25.0, headers={"User-Agent": "HumanAgent/2.0"}) as http_cli:
            client = OpenAI(api_key=self._api_key, base_url=self._base_url, http_client=http_cli)
            resp = client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": _DISTILL_SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
                temperature=0.1,
                max_tokens=1600,
            )
            content = str(resp.choices[0].message.content or "")
        cleaned = _strip_markdown_fence(_strip_think_tags(content))
        return cleaned or None

    def _apply_semantic_refinement(
        self, draft: SkillDraftProposal, raw_traces: dict[str, dict[str, Any]],
    ) -> SkillDraftProposal:
        if not draft.source_traces:
            return draft
        raw_trace = raw_traces.get(draft.source_traces[0])
        if raw_trace is None:
            return draft
        refiner = self._semantic_refiner or (self._llm_refine if self._api_key else None)
        if refiner is None:
            return draft
        try:
            refined = refiner(draft, raw_trace)
        except Exception as exc:
            _LOG.warning("Semantic refinement failed for %s; keeping deterministic draft: %s", draft.draft_id, exc)
            return draft
        if not isinstance(refined, str):
            return draft
        candidate = refined.strip()
        if not candidate or len(candidate) > MAX_SKILL_CHARS:
            return draft

        if draft.kind == "new_skill":
            fm, body = parse_skill_frontmatter(candidate)
            name = str(fm.get("name") or "").strip()
            desc = str(fm.get("description") or "").strip()
            if not name or not desc or len(body) < 40:
                return draft
            draft.skill_markdown = candidate + "\n"
            draft.name = name[:64]
            draft.description = desc[:240]
            draft.evidence_summary = f"{draft.evidence_summary}（已通过 LLM 语义精炼）"
            return draft

        if not candidate.startswith("## ") or len(candidate) < 30:
            return draft
        draft.skill_markdown = candidate + "\n"
        draft.diff_preview = "\n".join(f"+ {line}" for line in candidate.splitlines())
        draft.evidence_summary = f"{draft.evidence_summary}（已通过 LLM 语义精炼）"
        return draft

    def run(self) -> list[SkillDraftProposal]:
        if not self._logs_dir.is_dir():
            return []

        trace_files = sorted(self._logs_dir.glob("*_react_trace.json"))
        evidences: list[TraceEvidence] = []
        raw_traces: dict[str, dict[str, Any]] = {}
        processed_outcomes: list[tuple[str, str]] = []

        for path in trace_files:
            if len(processed_outcomes) >= self._max_traces:
                break
            if path.is_symlink() or not path.is_file():
                continue
            if self._draft_store.is_trace_processed(path.name):
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                processed_outcomes.append((path.name, "invalid"))
                continue
            if not isinstance(raw, dict) or str(raw.get("organ_id", "")).startswith("dyn_"):
                processed_outcomes.append((path.name, "invalid"))
                continue
            raw_traces[path.name] = raw
            ev = extract_trace_evidence(raw, path.name)
            evidences.append(ev)
            processed_outcomes.append((path.name, ev.verification_status))

        if not processed_outcomes:
            return []

        existing_skills: list[AgentSkillMetadata] = (
            self._skill_registry.list_skills() if self._skill_registry is not None else []
        )
        known_fps = self._draft_store.list_known_fingerprints()
        proposals = evaluate_skill_candidates(evidences, existing_skills, known_fps)

        refined_proposals: list[SkillDraftProposal] = []
        for draft in proposals:
            refined = self._apply_semantic_refinement(draft, raw_traces)
            self._draft_store.upsert_draft(refined)
            refined_proposals.append(refined)

        for trace_name, outcome in processed_outcomes:
            self._draft_store.mark_trace_processed(trace_name, outcome=outcome)

        return refined_proposals

    def list_drafts(self, *, status: SkillDraftStatus | None = None) -> list[SkillDraftProposal]:
        return [d for d in self._draft_store.list_drafts(status=status) if not is_growth(d)]

    def get_draft(self, draft_id: str) -> SkillDraftProposal | None:
        draft = self._draft_store.get_draft(draft_id)
        return None if draft and is_growth(draft) else draft

    def _safe_managed_skill_path(self, skill_id: str) -> Path:
        safe_id = sanitize_skill_id(skill_id)
        if not _is_safe_dir_id(safe_id):
            raise ValueError(f"非法的技能目录标识：{skill_id}")
        skills_root = self._workspace_dir / ".human-agent" / "skills"
        if skills_root.is_symlink():
            raise ValueError("拒绝写入符号链接形式的技能目录。")
        skills_root.mkdir(parents=True, exist_ok=True)
        resolved_root = skills_root.resolve()
        skill_dir = skills_root / safe_id
        if skill_dir.is_symlink():
            raise ValueError("拒绝写入符号链接形式的技能子目录。")
        skill_dir.mkdir(parents=True, exist_ok=True)
        resolved_dir = skill_dir.resolve()
        if not resolved_dir.is_relative_to(resolved_root):
            raise ValueError("技能路径越界，已拦截写入。")
        target = skill_dir / "SKILL.md"
        if target.is_symlink():
            raise ValueError("拒绝覆写符号链接形式的 SKILL.md。")
        return target

    def _safe_workspace_patch_path(self, target_skill_path: str) -> Path | None:
        candidate = Path(target_skill_path)
        if candidate.is_symlink() or not candidate.is_file():
            return None
        resolved = candidate.resolve()
        for base in (self._workspace_dir / ".agents" / "skills", self._workspace_dir / ".human-agent" / "skills"):
            if base.is_dir() and not base.is_symlink():
                if resolved.is_relative_to(base.resolve()):
                    return candidate
        return None

    def approve_draft(self, draft_id: str, *, note: str | None = None) -> SkillDraftProposal:
        draft = self.get_draft(draft_id)
        if draft is None:
            raise KeyError(f"找不到技能草案：{draft_id}")
        if draft.status != "pending":
            raise ValueError(f"技能草案 {draft_id} 已审阅完成（当前状态：{draft.status}）。")

        if draft.kind == "new_skill":
            target = self._safe_managed_skill_path(draft.skill_id)
            if target.exists():
                raise ValueError(f"工作区已存在同名技能文件：{target.name}，拒绝静默覆盖。")
            _atomic_write_text(target, draft.skill_markdown.rstrip() + "\n")
        else:
            workspace_target = (
                self._safe_workspace_patch_path(draft.target_skill_path)
                if draft.target_skill_path
                else None
            )
            target = workspace_target or self._safe_managed_skill_path(draft.skill_id)
            patch_body = draft.skill_markdown.strip()
            if target.is_file():
                existing_text = target.read_text(encoding="utf-8", errors="replace")
                if patch_body not in existing_text:
                    merged = existing_text.rstrip() + "\n\n" + patch_body + "\n"
                    _atomic_write_text(target, merged)
            else:
                frontmatter = (
                    "---\n"
                    f"name: {json.dumps(draft.name, ensure_ascii=False)}\n"
                    f"description: {json.dumps(draft.description, ensure_ascii=False)}\n"
                    "---\n\n"
                )
                _atomic_write_text(target, frontmatter + patch_body + "\n")

        return self._draft_store.record_decision(
            draft_id,
            status="approved",
            decided_at=utc_now_iso(),
            note=note,
            applied_path=str(target),
        )

    def reject_draft(self, draft_id: str, *, note: str | None = None) -> SkillDraftProposal:
        draft = self.get_draft(draft_id)
        if draft is None:
            raise KeyError(f"找不到技能草案：{draft_id}")
        if draft.status != "pending":
            raise ValueError(f"技能草案 {draft_id} 已审阅完成（当前状态：{draft.status}）。")
        return self._draft_store.record_decision(
            draft_id,
            status="rejected",
            decided_at=utc_now_iso(),
            note=note,
        )
