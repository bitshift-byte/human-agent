"""Validate user and model specialist proposals before registry writes."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from uuid import uuid4

from human_agent.contracts import (
    MAX_SKILL_CHARS, ROUTABLE_ORGAN_STATUSES, DynamicOrganSpec, OrganCapabilityProfile, OrganLifecycleStatus,
    OrganOrigin, OrganOutcome,
    SpecialistProposal, utc_now_iso,
)
from human_agent.ports import DynamicOrganStore

from .plasticity import WRITE_RESULTS, OrganPlasticityEngine

Profile = OrganCapabilityProfile
Status = OrganLifecycleStatus
_READ = frozenset({"list_workspace_dir", "rg_search", "read_file_slice", "view_file_outline"})
_AUXILIARY = frozenset({"request_missing_input", "confirm_task_source"})
_ECOSYSTEM_TOOLS = frozenset({
    "mcp_search_tools", "mcp_call_tool", "skill_search", "skill_load", "skill_read_reference",
})
PROFILE_TOOLS = {
    Profile.RESEARCH_READONLY: _READ | _AUXILIARY | _ECOSYSTEM_TOOLS | {"fetch_webpage_text", "web_search"},
    Profile.WORKSPACE_INSPECT: _READ | _AUXILIARY | _ECOSYSTEM_TOOLS,
    Profile.ENGINEERING_SANDBOX: _READ | _AUXILIARY | _ECOSYSTEM_TOOLS | {
        "apply_patch", "write_workspace_file", "run_workspace_command",
    },
    Profile.CLI_DELEGATE: frozenset(),
}
CLI_BACKENDS = frozenset({"codex", "claude_code", "opencode"})
MAX_TRIAL_ORGANS = 5
MAX_LIVE_DYNAMIC_ORGANS = 20
COOLDOWN = timedelta(hours=24)
_CODE_RESULTS = WRITE_RESULTS | {"command", "tests", "verify"}


class SpawnRejected(ValueError):
    """A proposed trial failed a program gate."""

_MANUAL_FIELDS = frozenset({
    "topic_key", "display_name", "capability_profile", "trigger_cues", "core_summary", "skill_markdown",
    "pinned", "allowed_tools", "runtime_backend",
})
_EDIT_FIELDS = frozenset({"display_name", "trigger_cues", "core_summary", "skill_markdown", "pinned"})
_CREATE_INTENT = re.compile(
    r"^(?:请|麻烦|帮我|能否|能不能|可否|可以|[，,\s])*"
    r"(?:创建|新建|建|添加|新增|生成|注册)[^。！？?\n]{0,80}专员"
    r"|^(?:please\s+|can you\s+)?(?:create|add|register)\s+[^.!?\n]{0,80}\bspecialist\b", re.I,
)

_WAKE_INTENT = re.compile(
    r"^(?:请|麻烦|帮我|[，,\s])*(?P<verb>唤醒|复活|恢复|调用|使用|用|交给|让)[ \t「『“]*"
)


def explicit_specialist_creation(text: str) -> bool:
    return _CREATE_INTENT.search(text.strip()) is not None


def _text(value: object, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit or "\0" in value:
        raise ValueError(f"{label}必须为 1 至 {limit} 字符。")
    return value.strip()


def _cues(value: object) -> list[str]:
    if not isinstance(value, list) or not 5 <= len(value) <= 10:
        raise ValueError("请填写 5 至 10 个触发词。")
    cues = [_text(word, "触发词", 48) for word in value]
    if len({word.casefold() for word in cues}) != len(cues):
        raise ValueError("触发词不能重复。")
    return cues


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("锁定状态须为布尔值。")
    return value


def validate_proposal(raw: Mapping) -> SpecialistProposal:
    topic = _text(raw.get("topic_key"), "领域标识", 48).lower()
    topic = re.sub(r"[ -]+", "_", topic)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", topic):
        raise ValueError("领域标识须以英文字母开头，可包含字母、数字和下划线。")
    try:
        profile = Profile(raw.get("capability_profile"))
    except (TypeError, ValueError):
        raise ValueError("请选择受支持的能力模板。") from None
    return SpecialistProposal(
        topic, _text(raw.get("display_name"), "名称", 64), profile, _cues(raw.get("trigger_cues")),
        _text(raw.get("core_summary"), "一句话定位", 80),
        _text(raw.get("skill_markdown"), "操作手册", MAX_SKILL_CHARS),
        anchor_concept_id=raw.get("anchor_concept_id") if isinstance(raw.get("anchor_concept_id"), str) else None,
        rationale=raw.get("rationale", "")[:240] if isinstance(raw.get("rationale", ""), str) else "",
    )


def effective_tools(spec: DynamicOrganSpec) -> frozenset[str]:
    allowed = PROFILE_TOOLS[spec.capability_profile]
    if not spec.allowed_tools:
        return allowed
    return (allowed & frozenset(spec.allowed_tools)) | {"request_missing_input"}


class DynamicOrganManager:
    def __init__(
        self, store: DynamicOrganStore, *, cli_backends: Collection[str] = (),
        on_change: Callable[[], None] | None = None, auto_spawn: str = "auto",
        auto_spawn_cli: bool = False,
    ) -> None:
        if auto_spawn not in {"auto", "confirm", "off"}:
            raise ValueError("HUMAN_AGENT_AUTO_SPAWN_ORGAN 请选择 auto、confirm 或 off。")
        self.store = store
        self.auto_spawn = auto_spawn
        self.auto_spawn_cli = auto_spawn_cli
        self.plasticity = OrganPlasticityEngine()
        self._cli_backends = frozenset(cli_backends) & CLI_BACKENDS
        self._on_change = on_change

    def get_spec(self, organ_id: str) -> DynamicOrganSpec | None:
        return self.store.get_spec(organ_id)

    def read_skill(self, organ_id: str) -> str:
        return self.store.read_skill_md(self._require_spec(organ_id))

    def _require_spec(self, organ_id: str) -> DynamicOrganSpec:
        spec = self.get_spec(organ_id)
        if spec is None:
            raise KeyError(organ_id)
        return spec

    def changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def create_manual(self, raw: Mapping) -> DynamicOrganSpec:
        if raw.keys() - _MANUAL_FIELDS:
            raise ValueError("包含未知或不可编辑的专员字段。")
        topic = raw.get("topic_key")
        values = raw if topic is not None else {**raw, "topic_key": f"manual_{uuid4().hex[:12]}"}
        proposal = validate_proposal(values)
        pinned = _flag(raw.get("pinned", True))
        profile = proposal.capability_profile
        backend = raw.get(
            "runtime_backend", "builtin_code" if profile == Profile.ENGINEERING_SANDBOX else "langgraph",
        )
        if not isinstance(backend, str) or (
            (profile == Profile.CLI_DELEGATE and backend not in self._cli_backends)
            or (profile != Profile.CLI_DELEGATE
                and backend != ("builtin_code" if profile == Profile.ENGINEERING_SANDBOX else "langgraph"))
        ):
            raise ValueError("能力模板与可用执行器不匹配。")
        allowed = raw.get("allowed_tools", [])
        if not isinstance(allowed, list) or any(
            not isinstance(tool, str) or tool not in PROFILE_TOOLS[profile] for tool in allowed
        ):
            raise ValueError("工具须在能力模板的白名单内。")
        with self.store.transaction():
            self._check_capacity(trial=False)
            spec = self._create(
                proposal, origin=OrganOrigin.MANUAL, status=Status.ACTIVE, weight=0.78, pinned=pinned,
                backend=backend, tools=list(dict.fromkeys(allowed)),
            )
        self.changed()
        return spec

    def _check_capacity(self, *, trial: bool) -> None:
        live = self.store.list_specs(statuses=set(ROUTABLE_ORGAN_STATUSES))
        if len(live) >= MAX_LIVE_DYNAMIC_ORGANS:
            raise SpawnRejected("已达到动态专员上限。")
        if trial:
            self._check_trial_slots(live)

    @staticmethod
    def _check_trial_slots(live: list[DynamicOrganSpec]) -> None:
        if sum(spec.status == Status.TRIAL for spec in live) >= MAX_TRIAL_ORGANS:
            raise SpawnRejected("已达到试用专员上限。")

    def check_trial(
        self, proposal: SpecialistProposal, *, expected_result: str, read_only: bool = False,
    ) -> tuple[SpecialistProposal, str]:
        if self.auto_spawn == "off":
            raise SpawnRejected("自动生成专员已关闭。")
        try:
            proposal = validate_proposal(asdict(proposal))
        except (TypeError, ValueError) as exc:
            raise SpawnRejected(str(exc)) from exc
        profile = proposal.capability_profile
        needs_engineering = expected_result in _CODE_RESULTS and not read_only
        if profile == Profile.CLI_DELEGATE:
            if not self.auto_spawn_cli or not self._cli_backends or not needs_engineering:
                raise SpawnRejected("本次工单不允许自动绑定 CLI。")
            backend = sorted(self._cli_backends)[0]
        elif profile == Profile.ENGINEERING_SANDBOX:
            if not needs_engineering:
                raise SpawnRejected("本次工单只需要只读能力。")
            backend = "builtin_code"
        else:
            if needs_engineering:
                raise SpawnRejected("只读专员无法处理这项执行工单。")
            backend = "langgraph"
        self._check_capacity(trial=True)
        cutoff = datetime.fromisoformat(utc_now_iso()) - COOLDOWN
        for spec in self.store.find_by_topic_key(proposal.topic_key, include_retired=True):
            if spec.status in ROUTABLE_ORGAN_STATUSES:
                raise SpawnRejected("相同领域已有可用专员。")
            if spec.retired_at and datetime.fromisoformat(spec.retired_at) > cutoff:
                raise SpawnRejected("这个领域的试用专员正在冷却。")
        return proposal, backend

    def create_trial(
        self, proposal: SpecialistProposal, *, expected_result: str, read_only: bool = False,
        approved: bool = False,
    ) -> DynamicOrganSpec:
        if self.auto_spawn == "confirm" and not approved:
            raise SpawnRejected("需要人工批准生成试用专员。")
        with self.store.transaction():
            proposal, backend = self.check_trial(proposal, expected_result=expected_result, read_only=read_only)
            spec = self._create(
                proposal, origin=OrganOrigin.BRAIN_GENERATED, status=Status.TRIAL, weight=0.62,
                pinned=False, backend=backend, tools=[],
            )
        self.changed()
        return spec

    def mark_used(self, organ_id: str) -> None:
        with self.store.transaction():
            spec = self.get_spec(organ_id)
            if spec and spec.status in ROUTABLE_ORGAN_STATUSES:
                now = utc_now_iso()
                self.store.upsert_spec(replace(spec, last_used_at=now))

    def record_outcome(self, outcome: OrganOutcome) -> DynamicOrganSpec | None:
        with self.store.transaction():
            spec = self.get_spec(outcome.organ_id)
            if not spec or spec.status not in ROUTABLE_ORGAN_STATUSES:
                return None
            if self.store.get_outcome(outcome.organ_id, outcome.root_task_id):
                return None
            updated = self.plasticity.apply_organ_outcome(
                spec, outcome.success, followup_round=outcome.followup_round,
                spinal_violation=outcome.spinal_violation, at=outcome.observed_at,
            )
            credit = round(max(0.0, updated.weight - spec.weight), 4)
            self.store.save_outcome(replace(outcome, credited_weight=credit))
            self.store.upsert_spec(updated)
        self.changed()
        return updated

    def correct_outcome(self, organ_id: str, root_task_id: str) -> None:
        with self.store.transaction():
            spec = self.get_spec(organ_id)
            receipt = self.store.get_outcome(organ_id, root_task_id)
            if not spec or spec.status not in ROUTABLE_ORGAN_STATUSES or not receipt or not receipt.success:
                return
            updated = self.plasticity.apply_organ_outcome(spec, False, correction_credit=receipt.credited_weight)
            self.store.save_outcome(replace(receipt, success=False, credited_weight=0))
            self.store.upsert_spec(updated)
        self.changed()

    def _create(
        self, proposal: SpecialistProposal, *, origin: OrganOrigin, status: Status, weight: float,
        pinned: bool, backend: str, tools: list[str],
    ) -> DynamicOrganSpec:
        organ_id = f"dyn_{proposal.topic_key[:40]}_{uuid4().hex[:12]}"
        spec = DynamicOrganSpec(
            organ_id, proposal.topic_key, proposal.display_name, origin, proposal.capability_profile,
            list(proposal.trigger_cues), proposal.core_summary, self.store.skill_path(organ_id),
            allowed_tools=tools, runtime_backend=backend, status=status, weight=weight, pinned=pinned,
        )
        self.store.upsert_spec(
            spec, skill_markdown=proposal.skill_markdown, anchor_concept_id=proposal.anchor_concept_id,
        )
        return spec

    def edit(self, organ_id: str, patch: Mapping) -> DynamicOrganSpec:
        if not patch or patch.keys() - _EDIT_FIELDS:
            raise ValueError("请提供可编辑的专员字段。")
        updates = {**patch, "updated_at": utc_now_iso()}
        skill = _text(updates.pop("skill_markdown"), "操作手册", MAX_SKILL_CHARS) if "skill_markdown" in patch else None
        for key, label, limit in (("display_name", "名称", 64), ("core_summary", "一句话定位", 80)):
            if key in updates:
                updates[key] = _text(patch[key], label, limit)
        if "trigger_cues" in updates:
            updates["trigger_cues"] = _cues(patch["trigger_cues"])
        if "pinned" in updates:
            updates["pinned"] = _flag(patch["pinned"])
        with self.store.transaction():
            spec = replace(self._require_spec(organ_id), **updates)
            self.store.upsert_spec(spec, skill_markdown=skill)
        self.changed()
        return spec

    def wake_named(self, text: str) -> tuple[DynamicOrganSpec, bool] | None:
        match = _WAKE_INTENT.match(text.strip())
        if not match:
            return None
        explicit = match.group("verb") in {"唤醒", "复活", "恢复"}
        statuses = {Status.DORMANT, Status.RETIRED} if explicit else {Status.DORMANT}
        tail = text.strip()[match.end():]
        matches = [
            (spec, alias) for spec in self.store.list_specs(statuses=statuses)
            for alias in (spec.organ_id, spec.display_name) if tail.casefold().startswith(alias.casefold())
        ]
        if not matches:
            return None
        matches.sort(key=lambda item: len(item[1]), reverse=True)
        spec, alias = matches[0]
        if len(matches) > 1 and matches[1][0].organ_id != spec.organ_id and len(matches[1][1]) == len(alias):
            raise ValueError("有多个同名专员，请指定完整专员编号。")
        remainder = tail[len(alias):].strip(" 」』”。！.!，,")
        revived = self.lifecycle(spec.organ_id, "revive")
        return revived, explicit or not remainder

    def lifecycle(self, organ_id: str, action: str) -> DynamicOrganSpec:
        now = utc_now_iso()
        with self.store.transaction():
            spec = self._require_spec(organ_id)
            updates: dict = {"updated_at": now}
            if action == "promote" and spec.status == Status.TRIAL:
                updates["status"] = Status.ACTIVE
            elif action == "retire" and spec.status != Status.RETIRED:
                updates.update(status=Status.RETIRED, retired_at=now, retired_reason="manual", dormant_at=None)
            elif action == "revive" and spec.status in (Status.DORMANT, Status.RETIRED):
                self._check_capacity(trial=False)
                updates.update(
                    status=Status.ACTIVE, weight=0.65, retired_at=None, retired_reason=None,
                    dormant_at=None, success_streak=0, consecutive_failures=0, last_used_at=now,
                )
            elif action == "demote" and spec.status == Status.ACTIVE:
                self._check_trial_slots(self.store.list_specs(statuses={Status.TRIAL}))
                updates.update(status=Status.TRIAL, weight=0.62, success_streak=0, consecutive_failures=0)
            elif (action, spec.status) in {("promote", Status.ACTIVE), ("revive", Status.ACTIVE),
                                          ("retire", Status.RETIRED), ("demote", Status.TRIAL)}:
                return spec
            else:
                raise ValueError("当前状态不支持这项操作。")
            spec = replace(spec, **updates)
            self.store.upsert_spec(spec)
        self.changed()
        return spec
