"""Port contracts for procedural skill distillation review queue and persistence."""

from __future__ import annotations

from typing import Protocol

from human_agent.contracts import SkillDraftProposal, SkillDraftStatus


class SkillDraftStore(Protocol):
    """Persistent store for distilled SKILL.md drafts and processed-trace receipts."""

    def list_drafts(self, *, status: SkillDraftStatus | None = None) -> list[SkillDraftProposal]: ...

    def get_draft(self, draft_id: str) -> SkillDraftProposal | None: ...

    def upsert_draft(self, draft: SkillDraftProposal) -> None: ...

    def is_trace_processed(self, trace_name: str) -> bool: ...

    def mark_trace_processed(self, trace_name: str, *, outcome: str) -> None: ...

    def is_fingerprint_known(self, fingerprint: str) -> bool: ...

    def list_known_fingerprints(self) -> set[str]: ...

    def record_decision(
        self,
        draft_id: str,
        *,
        status: SkillDraftStatus,
        decided_at: str,
        note: str | None = None,
        applied_path: str | None = None,
    ) -> SkillDraftProposal: ...


class SkillEvolutionPort(Protocol):
    """Dashboard/API-facing review gate for distilled procedural skill proposals."""

    def list_drafts(self, *, status: SkillDraftStatus | None = None) -> list[SkillDraftProposal]: ...

    def get_draft(self, draft_id: str) -> SkillDraftProposal | None: ...

    def approve_draft(self, draft_id: str, *, note: str | None = None) -> SkillDraftProposal: ...

    def reject_draft(self, draft_id: str, *, note: str | None = None) -> SkillDraftProposal: ...
