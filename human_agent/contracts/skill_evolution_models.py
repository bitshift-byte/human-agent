"""Contracts for procedural skill distillation, admission gating, and sleep-time context pre-compilation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, cast, get_args

SkillDraftKind = Literal["new_skill", "refine_patch"]
SkillDraftStatus = Literal["pending", "approved", "rejected", "disabled"]
SkillVerificationStatus = Literal["unverified", "read_observed", "write_observed", "command_succeeded", "failure_observed", "fixture_passed"]


@dataclass(slots=True)
class TraceEvidence:
    """Objective summary extracted from a single subagent execution trace."""

    trace_file: str
    task_id: str
    organ_id: str
    instruction: str
    step_count: int
    tool_sequence: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    succeeded: bool = False
    error_signatures: list[str] = field(default_factory=list)
    final_summary: str = ""
    verification_status: SkillVerificationStatus = "unverified"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SkillDraftProposal:
    """Pending/reviewed procedural skill proposal awaiting deterministic admission gate."""

    draft_id: str
    fingerprint: str
    kind: SkillDraftKind
    skill_id: str
    name: str
    description: str
    skill_markdown: str
    diff_preview: str = ""
    target_skill_path: str | None = None
    source_traces: list[str] = field(default_factory=list)
    evidence_summary: str = ""
    confidence: float = 0.7
    status: SkillDraftStatus = "pending"
    created_at: str = ""
    decided_at: str | None = None
    decision_note: str | None = None
    applied_path: str | None = None
    project_key: str = ""
    session_id: str = ""
    workflow_key: str = ""
    procedure_digest: str = ""
    content_digest: str = ""
    verification_receipt: str = ""
    usage: dict[str, str] = field(default_factory=dict)
    disabled_reason: str = ""
    disabled_at: str = ""
    verification_status: SkillVerificationStatus = "unverified"

    # Old digests remain readable. A fresh revision distinguishes a recreated session.
    revision: str = ""
    transfer_source: str = ""
    source_digest: str = ""
    transfer_kind: str = ""
    transfer_grant: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SkillDraftProposal:
        kind_val = str(raw.get("kind") or "new_skill")
        kind: SkillDraftKind = "refine_patch" if kind_val == "refine_patch" else "new_skill"
        status_val = str(raw.get("status") or "pending")
        if status_val not in ("pending", "approved", "rejected", "disabled"):
            status_val = "pending"
        status: SkillDraftStatus = status_val  # type: ignore[assignment]
        verification = raw.get("verification_status")
        if verification not in get_args(SkillVerificationStatus):
            verification = "unverified"
        description = str(raw["description"])
        markdown = str(raw["skill_markdown"])
        summary = str(raw.get("evidence_summary") or "")
        if verification == "unverified":
            # Pre-evidence drafts used a fixed success label, including for read-only file tasks.
            summary = summary.replace("客观验收通过", "缺少独立验收记录")
            description = description.replace("从已验证 ", "从历史 ")
            markdown = markdown.replace("从已验证 ", "从历史 ")
        return cls(
            draft_id=str(raw["draft_id"]),
            fingerprint=str(raw["fingerprint"]),
            kind=kind,
            skill_id=str(raw["skill_id"]),
            name=str(raw["name"]),
            description=description,
            skill_markdown=markdown,
            diff_preview=str(raw.get("diff_preview") or ""),
            target_skill_path=str(raw["target_skill_path"]) if raw.get("target_skill_path") else None,
            source_traces=[str(t) for t in (raw.get("source_traces") or []) if str(t).strip()],
            evidence_summary=summary,
            verification_status=cast(SkillVerificationStatus, verification),
            confidence=float(raw.get("confidence", 0.7)),
            status=status,
            created_at=str(raw.get("created_at") or ""),
            decided_at=str(raw["decided_at"]) if raw.get("decided_at") else None,
            decision_note=str(raw["decision_note"]) if raw.get("decision_note") else None,
            revision=str(raw.get("revision") or ""),
            transfer_source=str(raw.get("transfer_source") or ""),
            source_digest=str(raw.get("source_digest") or ""),
            transfer_kind=str(raw.get("transfer_kind") or ""),
            transfer_grant=str(raw.get("transfer_grant") or ""),
            project_key=str(raw.get("project_key") or ""),
            session_id=str(raw.get("session_id") or ""),
            workflow_key=str(raw.get("workflow_key") or ""),
            procedure_digest=str(raw.get("procedure_digest") or ""),
            content_digest=str(raw.get("content_digest") or ""),
            verification_receipt=str(raw.get("verification_receipt") or ""),
            usage=dict(raw.get("usage") or {}),
            disabled_reason=str(raw.get("disabled_reason") or ""),
            disabled_at=str(raw.get("disabled_at") or ""),
            applied_path=str(raw["applied_path"]) if raw.get("applied_path") else None,
        )


@dataclass(slots=True)
class WorkspaceBrief:
    """Sleep-time pre-compiled workspace structure, constraints, decisions, and error index."""

    project_key: str
    workspace_root: str
    top_modules: list[str] = field(default_factory=list)
    entrypoints: list[str] = field(default_factory=list)
    test_commands: list[str] = field(default_factory=list)
    active_constraints: list[str] = field(default_factory=list)
    active_decisions: list[str] = field(default_factory=list)
    recurring_errors: list[str] = field(default_factory=list)
    compiled_at: str = ""
    fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def structure_fact_text(self) -> str:
        mods = "、".join(self.top_modules[:10]) or "无子目录"
        entries = "、".join(self.entrypoints[:8]) or "未检测到标准入口"
        tests = "；".join(self.test_commands[:3]) or "未检测到测试命令"
        return f"工作区预编译结构（{self.project_key}）：核心模块 [{mods}]；入口文件 [{entries}]；测试命令 [{tests}]。"

    def rules_fact_text(self) -> str:
        parts: list[str] = []
        if self.active_constraints:
            parts.append("硬性约束：" + "；".join(self.active_constraints[:5]))
        if self.active_decisions:
            parts.append("近期关键决策：" + "；".join(self.active_decisions[:5]))
        return f"工作区活跃规范（{self.project_key}）：" + (" | ".join(parts) if parts else "暂无新增规范。")

    def pitfalls_fact_text(self) -> str:
        errs = "；".join(self.recurring_errors[:6]) or "无"
        return f"工作区高频失败签名（{self.project_key}）：{errs}。"
