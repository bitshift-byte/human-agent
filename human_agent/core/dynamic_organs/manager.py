"""Validate user and model specialist proposals before registry writes."""

from __future__ import annotations

from hashlib import sha256
from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from uuid import uuid4

from human_agent.contracts import (
    MAX_SKILL_CHARS, ROUTABLE_ORGAN_STATUSES, DynamicOrganSpec, OrganCapabilityProfile, OrganLifecycleStatus,
    McpBindingConfig, OrganOrigin, OrganOutcome, OrganRuntimeConfig, SkillBindingConfig,
    SpecialistProposal, utc_now_iso,
)
from human_agent.ports import DynamicOrganStore

from .capabilities import PROFILE_TOOLS, default_runtime_backend
from .cli_policy import validate_cli_runtime_config
from .config import merge_runtime_config, require_secret_free
from .growth import SpecialistGrowth
from .plasticity import WRITE_RESULTS, OrganPlasticityEngine
from .routing import AdaptiveOrganRouter

Profile = OrganCapabilityProfile
Status = OrganLifecycleStatus
CLI_BACKENDS = frozenset({"codex", "claude_code", "opencode"})
MAX_TRIAL_ORGANS = 5
MAX_LIVE_DYNAMIC_ORGANS = 20
COOLDOWN = timedelta(hours=24)
_CODE_RESULTS = WRITE_RESULTS | {"command", "tests", "verify"}


class SpawnRejected(ValueError):
    """A proposed trial failed a program gate."""


class OrganMemoryConflict(ValueError):
    """The private memory changed after the editor opened it."""

_MANUAL_FIELDS = frozenset({
    "topic_key", "display_name", "capability_profile", "trigger_cues", "core_summary", "skill_markdown",
    "pinned", "allowed_tools", "runtime_backend", "config",
})
_EDIT_FIELDS = frozenset({"display_name", "trigger_cues", "core_summary", "skill_markdown", "pinned", "config"})
_YAML_FIELDS = {
    "name": "display_name", "description": "core_summary", "topic_key": "topic_key", "trigger_cues": "trigger_cues",
    "capability_profile": "capability_profile", "runtime_backend": "runtime_backend", "allowed_tools": "allowed_tools",
    "pinned": "pinned",
}
_YAML_CONFIG_FIELDS = {
    "schema_version": "schema_version", "skills": "skills", "mcp_servers": "mcp", "memory": "memory", "model": "model",
    "execution": "execution", "extra": "extra",
}
_FIXED_FIELDS = frozenset({"topic_key", "capability_profile", "runtime_backend", "allowed_tools"})
_CREATE_CN_PREFIXES = ("请", "麻烦", "帮我", "能否", "能不能", "可否", "可以")
_CREATE_CN_VERBS = ("创建", "新建", "建", "添加", "新增", "生成", "注册")
_CREATE_EN_VERBS = ("create", "add", "register")
_WAKE_PREFIXES = ("请", "麻烦", "帮我")
_WAKE_VERBS = ("唤醒", "复活", "恢复", "调用", "使用", "用", "交给", "让")
_TOPIC_FIRST = frozenset("abcdefghijklmnopqrstuvwxyz")
_TOPIC_REST = _TOPIC_FIRST | frozenset("0123456789_")


def _strip_leading_phrases(text: str, phrases: tuple[str, ...]) -> str:
    pos = 0
    length = len(text)
    while pos < length:
        if text[pos].isspace() or text[pos] in "，,":
            pos += 1
            continue
        matched = False
        for phrase in phrases:
            if text.startswith(phrase, pos):
                pos += len(phrase)
                matched = True
                break
        if not matched:
            break
    return text[pos:]


def _has_word_within(segment: str, word: str, max_offset: int) -> bool:
    start = 0
    wlen = len(word)
    slen = len(segment)
    while True:
        idx = segment.find(word, start)
        if idx == -1 or idx > max_offset:
            return False
        before_ok = idx == 0 or not (segment[idx - 1].isalnum() or segment[idx - 1] == "_")
        end = idx + wlen
        after_ok = end == slen or not (segment[end].isalnum() or segment[end] == "_")
        if before_ok and after_ok:
            return True
        start = idx + 1


def explicit_specialist_creation(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    cn_body = _strip_leading_phrases(cleaned, _CREATE_CN_PREFIXES)
    for verb in _CREATE_CN_VERBS:
        if cn_body.startswith(verb):
            rest = cn_body[len(verb) :]
            end = len(rest)
            for stop in "。！？?\n":
                pos = rest.find(stop)
                if pos != -1 and pos < end:
                    end = pos
            pos = rest[:end].find("专员")
            if pos != -1 and pos <= 80:
                return True
            break
    lower = cleaned.casefold()
    for intro in ("please", "can you"):
        if lower.startswith(intro) and len(lower) > len(intro) and lower[len(intro)].isspace():
            lower = lower[len(intro) :].lstrip()
            break
    for verb in _CREATE_EN_VERBS:
        if lower.startswith(verb) and len(lower) > len(verb) and lower[len(verb)].isspace():
            rest = lower[len(verb) :].lstrip()
            end = len(rest)
            for stop in ".!?\n":
                pos = rest.find(stop)
                if pos != -1 and pos < end:
                    end = pos
            if _has_word_within(rest[:end], "specialist", 80):
                return True
            break
    return False


def _match_wake_intent(text: str) -> tuple[str, str] | None:
    body = _strip_leading_phrases(text.strip(), _WAKE_PREFIXES)
    for verb in _WAKE_VERBS:
        if body.startswith(verb):
            return verb, body[len(verb) :].lstrip(" \t「『“")
    return None


def _normalize_topic_key(raw_topic: str) -> str:
    parts: list[str] = []
    in_sep = False
    for ch in raw_topic.lower():
        if ch in " -":
            if not in_sep:
                parts.append("_")
                in_sep = True
        else:
            parts.append(ch)
            in_sep = False
    return "".join(parts)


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


def _editable_metadata(raw: Mapping) -> dict:
    updates = {}
    for key, label, limit in (("display_name", "名称", 64), ("core_summary", "一句话定位", 80)):
        if key in raw:
            updates[key] = _text(raw[key], label, limit)
    if "trigger_cues" in raw:
        updates["trigger_cues"] = _cues(raw["trigger_cues"])
    if "pinned" in raw:
        updates["pinned"] = _flag(raw["pinned"])
    return updates


def _allowed_tools(value: object, profile: Profile) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(tool, str) or tool not in PROFILE_TOOLS[profile] for tool in value
    ):
        raise ValueError("工具须在能力模板的白名单内。")
    return list(dict.fromkeys(value))


def validate_proposal(raw: Mapping) -> SpecialistProposal:
    topic = _normalize_topic_key(_text(raw.get("topic_key"), "领域标识", 48))
    if not (1 <= len(topic) <= 48 and topic[0] in _TOPIC_FIRST and all(ch in _TOPIC_REST for ch in topic[1:])):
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


class DynamicOrganManager:
    def __init__(
        self, store: DynamicOrganStore, *, cli_backends: Collection[str] = (),
        on_change: Callable[[], None] | None = None, auto_spawn: str = "auto",
        auto_spawn_cli: bool = False, provider_profiles: Collection[str] = (),
        on_memory_write: Callable[[str, str], None] | None = None,
        check_config_secrets: Callable[[Mapping], None] | None = None,
    ) -> None:
        if auto_spawn not in {"auto", "confirm", "off"}:
            raise ValueError("HUMAN_AGENT_AUTO_SPAWN_ORGAN 请选择 auto、confirm 或 off。")
        self.store = store
        self.routing = AdaptiveOrganRouter(store)
        self.growth = SpecialistGrowth(self)
        self.auto_spawn = auto_spawn
        self.auto_spawn_cli = auto_spawn_cli
        self.plasticity = OrganPlasticityEngine()
        self._cli_backends = frozenset(cli_backends) & CLI_BACKENDS
        self._provider_profiles = frozenset(provider_profiles)
        self._on_memory_write = on_memory_write or store.write_memory_md
        self._check_config_secrets = check_config_secrets
        self._on_change = on_change

    def get_spec(self, organ_id: str) -> DynamicOrganSpec | None:
        return self.store.get_spec(organ_id)

    def read_skill(self, organ_id: str) -> str:
        return self.store.read_skill_md(self._require_spec(organ_id))

    def export_skill(self, organ_id: str) -> str:
        return self.store.export_skill_md(organ_id)

    def read_memory(self, organ_id: str) -> str:
        return self.store.read_memory_md(organ_id)

    @staticmethod
    def memory_revision(content: str) -> str:
        return sha256(content.encode("utf-8")).hexdigest()

    def write_memory(self, organ_id: str, content: str, *, expected_revision: str | None = None) -> None:
        with self.store.transaction():
            if expected_revision is not None and self.memory_revision(self.read_memory(organ_id)) != expected_revision:
                raise OrganMemoryConflict("专员记忆已更新。请重新加载最新内容，再保存你的修改。")
            self._on_memory_write(organ_id, content)

    def _require_spec(self, organ_id: str) -> DynamicOrganSpec:
        spec = self.get_spec(organ_id)
        if spec is None:
            raise KeyError(organ_id)
        return spec

    def changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def tool_options(self) -> dict[str, list[str]]:
        return {profile.value: sorted(tools) for profile, tools in PROFILE_TOOLS.items()}

    @staticmethod
    def _check_runtime_backend(profile: Profile, backend: str, config: OrganRuntimeConfig) -> None:
        if profile == Profile.CLI_DELEGATE:
            validate_cli_runtime_config(backend, config)
        elif config.execution.cli_model is not None or config.execution.cli_extra_args:
            raise ValueError("CLI 模型和附加参数适用于 CLI 委派能力模板。")

    @property
    def cli_backends(self) -> list[str]:
        return sorted(self._cli_backends)

    def _runtime_backend(self, value: object, profile: Profile) -> str:
        if not isinstance(value, str) or (
            (profile == Profile.CLI_DELEGATE and value not in self._cli_backends)
            or (profile != Profile.CLI_DELEGATE
                and value != default_runtime_backend(profile))
        ):
            raise ValueError("能力模板与可用执行器不匹配。")
        return value

    def _split_skill_input(self, markdown: object) -> tuple[str, dict | None, dict]:
        if not isinstance(markdown, str):
            raise ValueError("请提供专员操作手册 Markdown。")
        header, body = self.store.parse_skill_md(markdown.strip())
        body = _text(body, "操作手册", MAX_SKILL_CHARS)
        if header is None:
            return body, None, {}
        require_secret_free(header)
        if self._check_config_secrets:
            self._check_config_secrets(header)
        if header.keys() - (_YAML_FIELDS.keys() | _YAML_CONFIG_FIELDS.keys() | {"max_steps"}):
            raise ValueError("操作手册 YAML 包含未知字段。")
        metadata = {field: header[key] for key, field in _YAML_FIELDS.items() if key in header}
        config = {field: header[key] for key, field in _YAML_CONFIG_FIELDS.items() if key in header}
        for section, field in (("skills", "allowed_skills"), ("mcp", "allowed_servers")):
            if isinstance(items := config.get(section), list):
                config[section] = {"mode": "scoped", field: items}
        if isinstance(model := config.get("model"), str):
            config["model"] = {"model": model}
        if "max_steps" in header:
            execution = config.get("execution", {})
            if not isinstance(execution, dict) or "max_steps" in execution:
                raise ValueError("操作手册 YAML 的 max_steps 与 execution 冲突。")
            config["execution"] = {**execution, "max_steps": header["max_steps"]}
        return body, metadata, config

    def create_manual(self, raw: Mapping) -> DynamicOrganSpec:
        if raw.keys() - _MANUAL_FIELDS:
            raise ValueError("包含未知或不可编辑的专员字段。")
        require_secret_free({key: value for key, value in raw.items() if key not in {"config", "skill_markdown"}})
        body, imported, yaml_config = self._split_skill_input(raw.get("skill_markdown"))
        values = {**(imported or {}), **raw, "skill_markdown": body}
        if values.get("topic_key") is None:
            values["topic_key"] = f"manual_{uuid4().hex[:12]}"
        proposal = validate_proposal(values)
        pinned = _flag(values.get("pinned", True))
        profile = proposal.capability_profile
        default_backend = default_runtime_backend(profile)
        backend = self._runtime_backend(values.get("runtime_backend", default_backend), profile)
        allowed = _allowed_tools(values.get("allowed_tools", []), profile)
        config = None
        if imported is not None:
            yaml_profile = validate_proposal({**values, **imported}).capability_profile
            if "runtime_backend" in imported:
                self._runtime_backend(imported["runtime_backend"], yaml_profile)
            if "allowed_tools" in imported:
                _allowed_tools(imported["allowed_tools"], yaml_profile)
            if "pinned" in imported:
                _flag(imported["pinned"])
            config = merge_runtime_config(yaml_config, profile=yaml_profile, provider_profiles=self._provider_profiles)
            self._check_runtime_backend(yaml_profile, imported.get("runtime_backend", backend), config)
        config = merge_runtime_config(
            raw.get("config", {}), current=config, profile=profile, provider_profiles=self._provider_profiles,
        )
        self._check_runtime_backend(profile, backend, config)
        if self._check_config_secrets:
            self._check_config_secrets({
                **{key: value for key, value in values.items() if key not in {"config", "skill_markdown"}},
                "config": asdict(config),
            })
        with self.store.transaction():
            self._check_capacity(trial=False)
            spec = self._create(
                proposal, origin=OrganOrigin.MANUAL, status=Status.ACTIVE, weight=0.78, pinned=pinned,
                backend=backend, tools=allowed, config=config, skill_frontmatter=imported is not None,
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
            spec = self._create_checked_trial(proposal, expected_result=expected_result, read_only=read_only)
        self.changed()
        return spec

    def _create_checked_trial(
        self, proposal: SpecialistProposal, *, expected_result: str, read_only: bool = False,
    ) -> DynamicOrganSpec:
        """Called only after authorization, inside the registry transaction."""
        proposal, backend = self.check_trial(proposal, expected_result=expected_result, read_only=read_only)
        if self._check_config_secrets:
            self._check_config_secrets({
                "display_name": proposal.display_name, "topic_key": proposal.topic_key,
                "trigger_cues": proposal.trigger_cues, "core_summary": proposal.core_summary,
            })
        return self._create(
            proposal, origin=OrganOrigin.BRAIN_GENERATED, status=Status.TRIAL, weight=0.62,
            pinned=False, backend=backend, tools=[],
            config=OrganRuntimeConfig(skills=SkillBindingConfig(mode="none"), mcp=McpBindingConfig(mode="none")),
        )

    def mark_used(self, organ_id: str) -> None:
        with self.store.transaction():
            spec = self.get_spec(organ_id)
            if spec and spec.status in ROUTABLE_ORGAN_STATUSES:
                now = utc_now_iso()
                self.store.upsert_spec(replace(spec, last_used_at=now))

    def record_outcome(self, outcome: OrganOutcome, *, memory_lesson: str | None = None) -> DynamicOrganSpec | None:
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
            memory = spec.config.memory
            lesson = memory_lesson if memory.private_memory and memory.write_policy == "nightly_distill" else None
            self.store.save_outcome(replace(outcome, credited_weight=credit), memory_lesson=lesson)
            self.store.upsert_spec(updated)
        self.changed()
        return updated

    def correct_outcome(self, organ_id: str, root_task_id: str) -> None:
        with self.store.transaction():
            self.routing.correct(organ_id, root_task_id)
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
        pinned: bool, backend: str, tools: list[str], config: OrganRuntimeConfig | None = None,
        skill_frontmatter: bool = False,
    ) -> DynamicOrganSpec:
        organ_id = f"dyn_{proposal.topic_key[:40]}_{uuid4().hex[:12]}"
        spec = DynamicOrganSpec(
            organ_id, proposal.topic_key, proposal.display_name, origin, proposal.capability_profile,
            list(proposal.trigger_cues), proposal.core_summary, self.store.skill_path(organ_id),
            allowed_tools=tools, runtime_backend=backend, status=status, weight=weight, pinned=pinned,
            config=config if config is not None else OrganRuntimeConfig(),
        )
        self.store.upsert_spec(
            spec, skill_markdown=proposal.skill_markdown, anchor_concept_id=proposal.anchor_concept_id,
            skill_frontmatter=skill_frontmatter,
        )
        return spec

    def edit(self, organ_id: str, patch: Mapping) -> DynamicOrganSpec:
        if not patch or patch.keys() - _EDIT_FIELDS:
            raise ValueError("请提供可编辑的专员字段。")
        require_secret_free({key: value for key, value in patch.items() if key not in {"config", "skill_markdown"}})
        skill, imported, yaml_config = self._split_skill_input(patch["skill_markdown"]) if "skill_markdown" in patch else (None, None, {})
        updates = {**_editable_metadata(imported or {}), **_editable_metadata(patch), "updated_at": utc_now_iso()}
        with self.store.transaction():
            current = self._require_spec(organ_id)
            config = current.config
            if imported is not None:
                if any(imported[key] != getattr(current, key) for key in _FIXED_FIELDS & imported.keys()):
                    raise ValueError("操作手册 YAML 不能更改领域标识、能力模板、执行器或内置工具范围。")
                config = merge_runtime_config(
                    yaml_config, current=config, profile=current.capability_profile, provider_profiles=self._provider_profiles,
                )
                self._check_runtime_backend(current.capability_profile, current.runtime_backend, config)
            if "config" in patch:
                config = merge_runtime_config(
                    patch["config"], current=config, profile=current.capability_profile,
                    provider_profiles=self._provider_profiles,
                )
            self._check_runtime_backend(current.capability_profile, current.runtime_backend, config)
            if self._check_config_secrets:
                self._check_config_secrets({**updates, "config": asdict(config)})
            spec = replace(current, config=config, **updates)
            self.store.upsert_spec(spec, skill_markdown=skill, skill_frontmatter=imported is not None)
        self.changed()
        return spec

    def wake_named(self, text: str) -> tuple[DynamicOrganSpec, bool] | None:
        matched = _match_wake_intent(text)
        if matched is None:
            return None
        verb, tail = matched
        explicit = verb in {"唤醒", "复活", "恢复"}
        statuses = {Status.DORMANT, Status.RETIRED} if explicit else {Status.DORMANT}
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
