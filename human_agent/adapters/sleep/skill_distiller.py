"""Trajectory -> agentskills.io SKILL.md distiller with deterministic Admission Gate."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from human_agent.contracts import (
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

_SAFE_DIR_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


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


class TrajectorySkillDistiller:
    """Sleep-time distiller that converts verified/failing traces into pending SKILL.md drafts."""

    def __init__(
        self,
        *,
        logs_dir: Path,
        draft_store: SkillDraftStore,
        workspace_dir: Path,
        skill_registry: SkillRegistryPort | None = None,
        max_traces_per_run: int = 50,
    ) -> None:
        self._logs_dir = Path(logs_dir)
        self._draft_store = draft_store
        self._workspace_dir = Path(workspace_dir)
        self._skill_registry = skill_registry
        self._max_traces = max(1, min(max_traces_per_run, 200))

    def run(self) -> list[SkillDraftProposal]:
        if not self._logs_dir.is_dir():
            return []

        trace_files = sorted(self._logs_dir.glob("*_react_trace.json"))
        evidences: list[TraceEvidence] = []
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
            if not isinstance(raw, dict):
                processed_outcomes.append((path.name, "invalid"))
                continue
            ev = extract_trace_evidence(raw, path.name)
            evidences.append(ev)
            processed_outcomes.append((path.name, "succeeded" if ev.succeeded else "failed"))

        if not processed_outcomes:
            return []

        existing_skills: list[AgentSkillMetadata] = (
            self._skill_registry.list_skills() if self._skill_registry is not None else []
        )
        known_fps = self._draft_store.list_known_fingerprints()
        proposals = evaluate_skill_candidates(evidences, existing_skills, known_fps)

        for draft in proposals:
            self._draft_store.upsert_draft(draft)

        for trace_name, outcome in processed_outcomes:
            self._draft_store.mark_trace_processed(trace_name, outcome=outcome)

        return proposals

    def list_drafts(self, *, status: SkillDraftStatus | None = None) -> list[SkillDraftProposal]:
        return self._draft_store.list_drafts(status=status)

    def get_draft(self, draft_id: str) -> SkillDraftProposal | None:
        return self._draft_store.get_draft(draft_id)

    def _safe_managed_skill_path(self, skill_id: str) -> Path:
        safe_id = sanitize_skill_id(skill_id)
        if not _SAFE_DIR_RE.fullmatch(safe_id):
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
        draft = self._draft_store.get_draft(draft_id)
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
        draft = self._draft_store.get_draft(draft_id)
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
