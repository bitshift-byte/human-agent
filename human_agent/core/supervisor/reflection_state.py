"""Keep a small, session-owned window of evidence. Never replay a prompt as an instruction."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from typing import Any

from human_agent.contracts import (
    OrganResult, OrganTicket, ReflectionEvidence, ReflectionKind, observation_text,
)
from human_agent.core.memory import stated_choices
from human_agent.core.plasticity import SynapticPlasticity
from human_agent.core.proactive import ReflectionEngine

from .organ_review import approval_rejected, failure_fingerprint

Kind = ReflectionKind
_LABELS = {
    "file": "生成文件", "tests": "运行测试", "command": "执行命令", "verify": "验证结果",
    "inspect": "核对材料", "code_change": "修改代码", "engineering": "工程验证",
}


@dataclass(slots=True)
class ReflectionState:
    facts: list[ReflectionEvidence] = field(default_factory=list)
    checked_goals: set[str] = field(default_factory=set)

    @property
    def pending(self) -> bool:
        return any(f.kind == Kind.OPEN_GOAL and f.evidence_id not in self.checked_goals for f in self.facts)

    def export(self) -> dict[str, Any]:
        return {"reflection_facts": [asdict(f) for f in self.facts], "reflection_pending": self.pending,
                "checked_goals": sorted(self.checked_goals)}

    @classmethod
    def restore(cls, saved: dict[str, Any], project: str, session: str) -> ReflectionState:
        state = cls()
        for row in saved.get("reflection_facts", [])[-64:]:
            if row.get("session_id") == session and row.get("project_key") == project:
                state.facts.append(ReflectionEvidence(**{**row, "kind": Kind(row["kind"])}))
        state.checked_goals.update(saved.get("checked_goals", ()))
        return state

    def expire(self, now: float) -> None:
        self.facts = [f for f in self.facts if now - f.occurred_at <= ReflectionEngine.MAX_AGE_SECONDS][-64:]
        self.checked_goals.intersection_update(f.evidence_id for f in self.facts if f.kind == Kind.OPEN_GOAL)

    def choices(
        self, project: str, session: str, topic: str, request: str, text: str, now: float, *, revised: bool,
    ) -> bool:
        options = stated_choices(text)
        before = len(self.facts)
        self.facts = [
            f for f in self.facts
            if not (f.kind == Kind.DECISION_CONFLICT and f.group_key == topic and (revised or f.subject in options))
            and not (revised and f.kind == Kind.OPEN_GOAL and f.group_key == topic)
        ]
        changed = len(self.facts) != before
        for slot, values in options.items():
            if len(values) > 1:
                changed = True
                self.facts.extend(ReflectionEvidence(
                    Kind.DECISION_CONFLICT, project, session, f"{request}:{index}", slot, value,
                    occurred_at=now, group_key=topic,
                ) for index, value in enumerate(values))
        return changed

    def result(self, project: str, ticket: OrganTicket, result: OrganResult, ask: bool, now: float) -> bool:
        session = ticket.session_id
        if (not session or ticket.peer_id or ticket.proactive or ticket.limb_plan or ticket.plan_id
                or ticket.task_id != result.task_id or ticket.organ_id != result.organ_id
                or result.spinal_violation or approval_rejected(result)):
            return False
        root = ticket.root_task_id or ticket.task_id
        pending = [f for f in self.facts if f.kind == Kind.OPEN_GOAL and f.group_key == ticket.topic_id]
        if any(f.evidence_id == root and (ask or f.kind != Kind.OPEN_GOAL) for f in self.facts):
            return False
        closed = [f for f in pending if ask or f.evidence_id == root]
        if closed:
            self.facts = [f for f in self.facts if f not in closed]
        label = _LABELS.get(ticket.expected_result, "处理任务")
        if ask:
            self.facts.append(ReflectionEvidence(
                Kind.OPEN_GOAL, project, session, root, label, observation_text(result.one_line_summary, 140),
                occurred_at=now, group_key=ticket.topic_id,
            ))
            return True
        if result.needs_input:
            return False
        rules = ticket.context_pack.applied_habits if ticket.context_pack else []
        scope = "|".join(sorted(h.habit_id for h in rules if h.habit_id))
        procedure = result.command_digest or ticket.verify_command or scope
        # A generic tag such as "python" identifies neither a procedure nor a recovery.
        identity = procedure or ticket.user_request or ticket.instruction
        paths = sorted(ticket.scope_paths)
        if ticket.expected_result == "file" and scope and not ticket.verify_command:
            # A template should match a new document in the same directory and format.
            targets = result.changed_files if result.merge_approved is True else result.artifact_paths
            if len(targets) == 1:
                target = PurePosixPath(targets[0])
                paths = [str(target.parent), target.suffix.casefold()]
        workflow = hashlib.sha256(
            repr((ticket.organ_id, ticket.expected_result, identity, paths)).encode(),
        ).hexdigest()
        error = failure_fingerprint(result)
        if error and (result.exit_code > 0 or (result.verification_exit_code or 0) > 0):
            self.facts.append(ReflectionEvidence(
                Kind.RECURRING_PROBLEM, project, session, root, label + "时出现相同错误",
                occurred_at=now, group_key=workflow + error,
            ))
            return True
        if (not result.success or result.exit_code != 0 or result.learning_outcome is False
                or result.verification_passed is False or result.verification_exit_code not in (None, 0)):
            return False
        verified = result.verification_passed is True or (
            ticket.expected_result in {"tests", "command"} and result.learning_outcome is True
        )
        if ticket.expected_result == "file" and result.file_readback and not ticket.verify_command:
            readback = result.file_readback()
            targets = result.changed_files if result.merge_approved is True else result.artifact_paths
            verified = bool(readback and readback.digest and targets == [readback.path]
                            and readback.path in result.artifact_paths
                            and (not scope or SynapticPlasticity.template_outcome(ticket, result, readback) == "passed"))
        if not verified:
            return bool(closed)
        before = len(self.facts)
        self.facts = [f for f in self.facts if not (
            f.kind == Kind.RECURRING_PROBLEM and f.group_key.startswith(workflow)
        )]
        if not procedure:
            return bool(closed) or len(self.facts) != before
        if rules:
            label += " · " + observation_text(rules[0].title, 48)
        self.facts.append(ReflectionEvidence(
            Kind.SKILL_OPPORTUNITY, project, session, root, label, verified=True, occurred_at=now, group_key=workflow,
        ))
        return True
