"""Derive project-local coaching and reviewable registry changes from settled receipts."""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING

from human_agent.contracts import (
    ROUTABLE_ORGAN_STATUSES, DynamicOrganSpec, OrganCapabilityProfile, OrganLifecycleStatus, OrganOrigin,
    OrganRoutingStats, OrganTicket, SpecialistProposal, TaskContextPack, utc_now_iso,
)

from .domains import DOMAIN_CUES, DOMAINS
from .nightly import duplicate_specialists, retire_specialist, specialist_rank
from .routing import assignment_type

if TYPE_CHECKING:
    from .manager import DynamicOrganManager

logger = logging.getLogger(__name__)
_KIND = {
    "inspect": "检查", "tests": "测试", "verify": "验收", "command": "命令执行",
    "file": "文件生成", "code_change": "代码修改", "engineering": "工程实现",
}
_LESSON = {
    "corrected": "用户曾纠正交付，先逐条核对本次要求和交付物。",
    "boundary": "曾触发安全限制，先核对授权范围，遇到限制就停止。",
    "verification_failed": "曾验收失败，先复现失败项，再按本次验收条件复测。",
    "execution_failed": "曾执行失败，先检查输入、依赖和工作目录，再做最小验证。",
    "verified": "曾验收通过，保留本次验证结果和可复现步骤。",
    "readback": "曾有文件回读记录，写入前核对路径与格式即可。",
    "merged": "曾获批准合并，先核对变更清单，再按本次流程申请批准。",
    "completed": "曾取得执行回执，交付时附上本次可核对的依据。",
}
_ACTIONABLE_EVIDENCE = frozenset({"corrected", "boundary", "verification_failed", "execution_failed"})
_PREFIX = "同类任务经验（仅供参考）"


def _needs_coaching(row: OrganRoutingStats) -> bool:
    return bool(row.failures or row.reworks or _ACTIONABLE_EVIDENCE.intersection(row.evidence_codes))


def _merge_scope(spec: DynamicOrganSpec) -> dict:
    # A new use or nightly weight adjustment must not undo a user's dismissal.
    return {key: value for key, value in asdict(spec).items() if key in {
        "organ_id", "topic_key", "display_name", "capability_profile", "runtime_backend",
        "allowed_tools", "config", "status", "trigger_cues", "pinned",
    }}


def _lessons(row: OrganRoutingStats) -> list[str]:
    lessons = [message for code, message in _LESSON.items() if code in row.evidence_codes]
    if row.reworks:
        lessons.append("曾有返工，先核对中间结果再继续。")
    domain = row.task_type.partition(":")[2]
    if lessons and domain in DOMAINS:
        lessons.insert(0, DOMAINS[domain][1])
    return lessons


def _label(task_type: str) -> str:
    kind, _, tag = task_type.partition(":")
    return (DOMAINS[tag][0] if tag in DOMAINS else "通用") + _KIND.get(kind, "任务")


@dataclass(frozen=True)
class _Proposal:
    proposal_id: str
    title: str
    description: str
    cues: list[str]
    trial: SpecialistProposal | None = None
    expected_result: str = ""
    winner: DynamicOrganSpec | None = None
    loser: DynamicOrganSpec | None = None

    @property
    def kind(self) -> str:
        return "trial" if self.trial else "merge"

    def public(self) -> dict:
        return {
            "proposal_id": self.proposal_id, "kind": self.kind, "title": self.title,
            "description": self.description, "cues": self.cues,
        }


class SpecialistGrowth:
    def __init__(self, manager: DynamicOrganManager) -> None:
        self._manager = manager
        self._store = manager.store

    def prepare(self, ticket: OrganTicket) -> OrganTicket:
        """Replace previous coaching on handoff. Never copy a prompt, tool argument or artifact."""
        pack = ticket.context_pack or TaskContextPack()
        context = pack.recent_context
        if context.startswith(_PREFIX):
            context = context.partition("\n")[2]
            pack = replace(pack, recent_context=context)
            ticket = replace(ticket, context_pack=None if pack.is_empty() else pack)
        if ticket.peer_id or ticket.peer_capability or ticket.proactive or ticket.plan_id or ticket.limb_plan:
            return ticket
        try:
            if ticket.organ_id.startswith("dyn_"):
                spec = self._store.get_spec(ticket.organ_id)
                if not spec or not spec.config.memory.private_memory:
                    return ticket
            rows = self._manager.routing.for_assignment(ticket)
        except Exception:
            logger.warning("Specialist coaching unavailable for %s", ticket.task_id, exc_info=True)
            return ticket
        if not rows or not _needs_coaching(rows[0]) or not (lessons := _lessons(rows[0])):
            return ticket
        coaching = _PREFIX + " " + "".join(lessons[:3])
        return replace(ticket, context_pack=replace(pack, recent_context=coaching + "\n" + context))

    def snapshot(self, *, names: Mapping[str, str] | None = None, busy: Collection[str] = ()) -> dict:
        specs = {s.organ_id: s for s in self._store.list_specs()}
        profiles = {}
        for row in self._manager.routing.stats():
            key = row.organ_id
            spec = specs.get(key)
            profile = profiles.setdefault(key, {
                "organ_id": key, "display_name": spec.display_name if spec else (names or {}).get(key, key),
                "status": spec.status.value if spec else "active",
                "weight": spec.weight if spec else None, "capabilities": [],
            })
            profile["capabilities"].append({
                **row.to_dict(), "label": _label(row.task_type), "lessons": _lessons(row),
            })
        for spec in specs.values():
            if spec.status == OrganLifecycleStatus.RETIRED:
                continue
            profiles.setdefault(spec.organ_id, {
                "organ_id": spec.organ_id, "display_name": spec.display_name, "status": spec.status.value,
                "weight": spec.weight, "capabilities": [],
            })
        return {
            "profiles": list(profiles.values()),
            "proposals": [p.public() for p in self._pending(list(specs.values()), busy)],
        }

    def _identity(self, *values: object) -> str:
        return self._store.growth_proposal_id(json.dumps(values, sort_keys=True, ensure_ascii=False))

    def _trial(self, task_type: str, sequence: int) -> _Proposal | None:
        kind, _, tag = task_type.partition(":")
        if tag not in DOMAIN_CUES or tag not in DOMAINS or kind not in _KIND:
            return None
        name = _label(task_type)
        domain, method = DOMAINS[tag]
        cues = list(dict.fromkeys([domain, name, *DOMAIN_CUES[tag], f"检查{domain}", f"核对{domain}", f"{domain}验收"]))
        readonly = kind == "inspect"
        profile = (OrganCapabilityProfile.WORKSPACE_INSPECT if readonly
                   else OrganCapabilityProfile.ENGINEERING_SANDBOX)
        scope = "只读检查工作区" if readonly else "在隔离环境中执行命令或修改文件，合并仍需审批"
        trial = SpecialistProposal(
            f"growth_{task_type.replace(':', '_')}", name + "专员", profile, cues[:10],
            f"专注{name}，先复现问题，再逐项核对交付依据。",
            f"# {name}\n确认输入和验收条件。{method}"
            f"仅在本次授权范围内{scope}。逐项记录复核结果，未能验证的内容单独说明。",
        )
        try:
            trial, _ = self._manager.check_trial(trial, expected_result=kind, read_only=readonly)
        except ValueError:
            return None
        return _Proposal(
            self._identity("trial", asdict(trial), sequence), f"试用「{trial.display_name}」",
            f"最近两项{name}任务均未通过。新专员可{scope}，不接入外部技能或 MCP。确认后只创建专员。",
            trial.trigger_cues, trial=trial, expected_result=kind,
        )

    def _pending(self, specs: list[DynamicOrganSpec], busy: Collection[str]) -> list[_Proposal]:
        live = sorted(
            (s for s in specs if s.origin != OrganOrigin.BUILTIN and s.status in ROUTABLE_ORGAN_STATUSES),
            key=specialist_rank, reverse=True,
        )
        proposals = []
        if self._manager.auto_spawn != "off":
            for task_type, seq in self._store.unmet_specialist_needs():
                trial = self._trial(task_type, seq)
                if trial and trial.trial and not any(
                    s.topic_key == trial.trial.topic_key or (
                        s.capability_profile == trial.trial.capability_profile
                        and len(set(s.trigger_cues) & set(trial.cues)) >= 3
                    ) for s in specs if s.status != OrganLifecycleStatus.RETIRED
                ):
                    proposals.append(trial)
        suggested = set()
        for i, winner in enumerate(live):
            if winner.organ_id in busy or winner.organ_id in suggested:
                continue
            for loser in live[i + 1:]:
                if (loser.pinned or loser.organ_id in busy or loser.organ_id in suggested
                        or not duplicate_specialists(winner, loser)):
                    continue
                by_key = {cue.casefold(): cue for cue in winner.trigger_cues}
                for cue in loser.trigger_cues:
                    by_key.setdefault(cue.casefold(), cue)
                if len(by_key) > 10:
                    continue
                cues = list(by_key.values())
                suggested.add(loser.organ_id)
                proposals.append(_Proposal(
                    self._identity("merge", _merge_scope(winner), _merge_scope(loser)),
                    f"将「{loser.display_name}」合并到「{winner.display_name}」",
                    f"编号末六位 {loser.organ_id[-6:]} → {winner.organ_id[-6:]}。"
                    "领域或触发词重叠，执行配置一致。确认后合并触发词，归档前者。"
                    "保留各自手册和私有记忆，工具权限不变。",
                    cues, winner=winner, loser=loser,
                ))
        reviewed = self._store.reviewed_growth_ids([p.proposal_id for p in proposals])
        return [p for p in proposals if p.proposal_id not in reviewed]

    def decide(self, proposal_id: str, *, approved: bool, busy: Collection[str] = ()) -> None:
        if type(approved) is not bool:
            raise ValueError("请明确确认或拒绝。")
        with self._store.transaction():
            pending = self._pending(self._store.list_specs(), busy)
            item = next((p for p in pending if p.proposal_id == proposal_id), None)
            if not item:
                raise ValueError("建议已处理、专员正忙或依据已变化，请刷新后重试。")
            now = utc_now_iso()
            organ_id = None
            if approved and item.trial:
                spec = self._manager._create_checked_trial(item.trial, expected_result=item.expected_result)
                organ_id = spec.organ_id
            elif approved:
                assert item.winner and item.loser
                organ_id = item.winner.organ_id
                self._store.upsert_spec(replace(item.winner, trigger_cues=item.cues, updated_at=now))
                self._store.upsert_spec(retire_specialist(item.loser, now, f"merged_into:{organ_id}"))
            self._store.save_growth_decision(item.proposal_id, item.kind, approved, organ_id, now)
        self._manager.changed()
