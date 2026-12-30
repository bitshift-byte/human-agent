"""Letta + Reflexion + A-MEM inspired sleep consolidator: LLM episodic distillation + graph pruning."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

import httpx
from openai import APIError, AsyncOpenAI
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from human_agent.adapters.sleep import (
    DynamicOrganSleep,
    OrganProfileDistiller,
    SleepContextPrecompiler,
    TrajectorySkillDistiller,
)
from human_agent.contracts import (
    CLI_PROFILE_EDGE_PREFIXES,
    DYNAMIC_ORGAN_EDGE_PREFIX,
    EventKind,
    LearnedHabitSpec,
    NeuralEvent,
    NeuronType,
    PEER_EDGE_ID_PREFIX,
    SignalLamp,
    SleepReport,
    SynapseStatus,
    utc_now_iso,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.plasticity import SynapticPlasticity
from human_agent.ports import ConversationStore, GraphStore, ProactiveStore


NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DistilledHabitItem(BaseModel):
    topic_key: NonBlank = Field(description="英文简短主题标识，如 code_style 或 report_tone")
    title: NonBlank = Field(description="10字以内的神经元标题")
    trigger_cues: list[NonBlank] = Field(min_length=1, description="5~8个丰富的同义触发词与场景短语（A-MEM语义扩展）")
    core_summary: NonBlank = Field(description="一句话精炼偏好或防坑经验规则")
    anchor_concept_id: NonBlank | None = Field(default=None, description="关联的已有概念节点ID（若有）")
    linked_organ_id: NonBlank | None = Field(default=None, description="关联的手脚专员ID（若有）")


class SleepDistillationBatch(BaseModel):
    habits: list[DistilledHabitItem]


SLEEP_SYSTEM_PROMPT = """你是类脑智能体的「夜间睡眠复盘器（Reflexion & Sleep-Time Consolidator）」。
请阅读白天发生的对话、专员执行反馈与用户纠正记录，提炼出值得跨天记住的【用户隐含偏好、高频习惯或踩坑教训】。
要求：
1. 如果记录里只是普通寒暄或没有任何新偏好/新教训，返回 `{"habits": []}`，绝不强行编造噪音！
2. 每条新经验必须补充 5~8 个丰富的中文同义触发词（`trigger_cues`），方便日后不同说法都能点亮。
3. 严格只输出一个符合以下结构的 JSON 对象：
{"habits": [{"topic_key": "...", "title": "...", "trigger_cues": ["..."], "core_summary": "...", "anchor_concept_id": null, "linked_organ_id": null}]}
"""


_SOURCE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:/-"
)


def _is_valid_source(source: str) -> bool:
    return 2 <= len(source) <= 120 and all(ch in _SOURCE_CHARS for ch in source)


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


def _save_cursor(path: Path, line_number: int) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(str(line_number))
        tmp.close()
        os.replace(tmp.name, path)


class SleepConsolidator:
    """Runs during idle/night windows: distills episodic logs via LLM + merges & prunes synapses."""

    DECAY_FACTOR = 0.85
    PRUNE_WEIGHT_CUTOFF = 0.48

    def __init__(
        self,
        store: GraphStore,
        bus: NerveBus | None = None,
        logs_dir: Path | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        sleep_model: str | None = None,
        organ_distiller: OrganProfileDistiller | None = None,
        dynamic_organ_sleep: DynamicOrganSleep | None = None,
        skill_distiller: TrajectorySkillDistiller | None = None,
        context_precompiler: SleepContextPrecompiler | None = None,
        proactive_store: ProactiveStore | None = None,
        conversations: ConversationStore | None = None,
        memory_engine: HippocampalMemoryEngine | None = None,
    ) -> None:
        self._sleep_lock = asyncio.Lock()
        self._conversations = conversations
        self._memory_engine = memory_engine
        self._store = store
        self._bus = bus
        self._logs_dir = logs_dir
        self._plasticity = SynapticPlasticity()
        self._organ_distiller = organ_distiller
        self._dynamic_organ_sleep = dynamic_organ_sleep
        self._skill_distiller = skill_distiller
        self._context_precompiler = context_precompiler
        self._proactive_store = proactive_store
        self._api_key = (api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")).strip()
        self._base_url = (
            base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self._model = (
            sleep_model
            if sleep_model is not None
            else (os.getenv("OPENAI_SLEEP_MODEL") or os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
        ).strip()

    @property
    def running(self) -> bool:
        return self._sleep_lock.locked()

    async def run_sleep_cycle_async(self, *, scheduled_night: str | None = None) -> SleepReport:
        """Full async sleep cycle: LLM Reflexion episodic distillation + structural graph pruning."""
        async with self._sleep_lock:
            changes: list[str] = []
            proactive_summary, proactive_habits = "", set()
            if self._proactive_store is not None:
                work = asyncio.create_task(asyncio.to_thread(self._consolidate_observations, scheduled_night))
                try:
                    proactive_summary, proactive_habits = await asyncio.shield(work)
                except asyncio.CancelledError:
                    await work
                    raise
            if self._organ_distiller:
                work = asyncio.create_task(asyncio.to_thread(self._organ_distiller.run))
                try:
                    changes = await asyncio.shield(work)
                except asyncio.CancelledError:
                    # The worker uses this process's SQLite connection.
                    await work
                    raise
            try:
                new_habit_ids = await self._distill_from_episodic_logs(scheduled_night=scheduled_night)
            except (APIError, ValidationError, IndexError) as exc:
                report = SleepReport(
                    merged_count=0,
                    decayed_count=0,
                    pruned_count=0,
                    summary=f"模型复盘失败（{type(exc).__name__}），本批对话记录将在下次睡眠时重试。{proactive_summary}",
                    success=False,
                    organ_profile_changes=changes,
                    organ_lifecycle_changes=(self._dynamic_organ_sleep.run(scheduled_night) if self._dynamic_organ_sleep else []),
                )
                return self._publish_report(report, SignalLamp.YELLOW)

            skill_drafts_created = 0
            if self._skill_distiller is not None:
                drafts = await asyncio.to_thread(self._skill_distiller.run)
                skill_drafts_created = len(drafts)

            precompiled_facts = 0
            if self._context_precompiler is not None:
                _, precompiled_facts = await asyncio.to_thread(self._context_precompiler.run)

            umg_stats: dict[str, int] = {}
            if self._memory_engine is not None:
                umg_stats = await asyncio.to_thread(self._memory_engine.consolidate)

            return self._run_structural_hygiene(
                new_habit_ids | proactive_habits,
                scheduled_night=scheduled_night,
                organ_changes=changes,
                skill_drafts_created=skill_drafts_created,
                precompiled_facts=precompiled_facts,
                proactive_summary=proactive_summary,
                umg_stats=umg_stats,
            )

    def run_sleep_cycle(self) -> SleepReport:
        """Synchronous structural graph hygiene (deterministic unit-test & offline entry)."""
        changes = self._organ_distiller.run() if self._organ_distiller else []
        skill_drafts_created = len(self._skill_distiller.run()) if self._skill_distiller else 0
        precompiled_facts = self._context_precompiler.run()[1] if self._context_precompiler else 0
        proactive_summary, proactive_habits = self._consolidate_observations(None)
        umg_stats = self._memory_engine.consolidate() if self._memory_engine is not None else {}
        return self._run_structural_hygiene(
            proactive_habits,
            organ_changes=changes,
            skill_drafts_created=skill_drafts_created,
            precompiled_facts=precompiled_facts,
            proactive_summary=proactive_summary,
            umg_stats=umg_stats,
        )

    def _consolidate_observations(self, night: str | None) -> tuple[str, set[str]]:
        if self._proactive_store is None:
            return "", set()
        expired, removed, sources = self._proactive_store.prune(time.time())
        proposals = []
        for kind, source in sources:
            if not _is_valid_source(source):
                continue
            digest = hashlib.sha256(f"{kind}:{source}".encode()).hexdigest()[:16]
            proposals.append((
                LearnedHabitSpec(
                    f"proactive_attention_{digest}", f"关注 {source}"[:80], [source],
                    "这类提醒已被多次标记有用。持续关注可核实的影响，按现有预算和审批规则处理。",
                ),
                None,
            ))
        habits: set[str] = set()
        if proposals:
            digest = hashlib.sha256(",".join(sorted(spec.topic_key for spec, _ in proposals)).encode()).hexdigest()
            batch_key = f"proactive_attention:{digest}"
            if self._store.get_sleep_checkpoint(batch_key) is None:
                habits = self._plasticity.insert_distilled_habits(
                    self._store, proposals, batch_key, scheduled_night=night,
                )
        summary = f"挂心事项到期 {expired} 条，清理旧观察 {removed} 条，归并有效关注点 {len(habits)} 项。"
        return summary if expired or removed or habits else "", habits

    async def _distill_from_episodic_logs(self, *, scheduled_night: str | None = None) -> set[str]:
        if not self._api_key or self._logs_dir is None:
            return set()

        jsonl_path = self._logs_dir / "neural_events.jsonl"
        cursor_path = self._logs_dir / ".sleep_cursor"
        if not jsonl_path.is_file():
            return set()

        all_lines = jsonl_path.read_text(encoding="utf-8").splitlines()
        try:
            start_idx = int(cursor_path.read_bytes())
        except (FileNotFoundError, ValueError):
            start_idx = 0
        if not 0 <= start_idx <= len(all_lines):
            start_idx = 0
        if start_idx == len(all_lines):
            return set()

        # Process the oldest pending episodes first so a busy day spans multiple cycles.
        digest_lines: list[str] = []
        end_idx = start_idx
        for end_idx, raw in enumerate(all_lines[start_idx:], start=start_idx + 1):
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = ev.get("kind")
            p = ev.get("payload", {})
            if p.get("proactive_observation_id"):
                continue
            if kind not in {"user_message", "organ_result", "spinal_hold"}:
                continue
            if self._conversations is not None and (session_id := p.get("session_id")):
                turn = self._conversations.get_turn(session_id, p.get("request_id", ""))
                if turn is None:
                    continue
                # Recreating a deleted session may reuse a request ID. Match the original evidence too.
                if kind == "user_message" and turn.effective_text != p.get("text"):
                    continue
                if kind == "organ_result" and not any(t.task_id == p.get("task_id") for t in turn.tasks):
                    continue
                if kind == "spinal_hold" and not any(a.task_id == p.get("task_id") for a in turn.approvals):
                    continue
            if kind == "user_message":
                digest_lines.append(f"用户说：{p.get('text', '')}")
            elif (kind == "organ_result" and isinstance(p.get("learning_outcome"), bool)
                  and not str(p.get("organ_id", "")).startswith(("peer_", "dyn_"))):
                outcome = "已验证通过" if p["learning_outcome"] else "已验证失败"
                digest_lines.append(f"专员({p.get('organ_id')})结果[{outcome}]：{p.get('one_line_summary')}")
            elif kind == "spinal_hold":
                digest_lines.append(f"脊髓安全拦截：{p.get('instruction')} ({p.get('reason')})")

            if len(digest_lines) == 80:
                break

        if not digest_lines:
            _save_cursor(cursor_path, end_idx)
            return set()

        digest = hashlib.sha256("\n".join(all_lines[start_idx:end_idx]).encode("utf-8")).hexdigest()
        batch_key = f"{start_idx}:{end_idx}:{digest}"
        checkpoint = self._store.get_sleep_checkpoint(batch_key)
        if checkpoint is not None:
            _save_cursor(cursor_path, end_idx)
            return checkpoint

        neurons = self._store.list_neurons()
        existing_concepts = [
            f"{n.neuron_id}({n.title})"
            for n in neurons
            if n.neuron_type in (NeuronType.CONCEPT, NeuronType.ORGAN)
        ]
        habits = [n for n in neurons if n.neuron_type == NeuronType.HABIT]
        known_summaries = {n.core_summary for n in habits}

        prompt_body = (
            f"已有概念与专员节点：{', '.join(existing_concepts)}\n"
            f"已记录的偏好（含历史条目，不要复建或覆盖）：{sorted(known_summaries)[:15]}\n\n"
            f"本次待复盘的白天情景记录：\n" + "\n".join(digest_lines)
        )

        async with httpx.AsyncClient(
            trust_env=False, timeout=30.0, headers={"User-Agent": "HumanAgent/2.0"}
        ) as http_cli:
            client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url, http_client=http_cli)
            resp = await client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": SLEEP_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt_body},
                ],
                temperature=0.1,
            )
            raw_text = str(resp.choices[0].message.content or "")
            cleaned = _strip_think_tags(raw_text)
            first_brace = cleaned.find("{")
            last_brace = cleaned.rfind("}")
            payload = cleaned[first_brace : last_brace + 1] if 0 <= first_brace < last_brace else cleaned
            parsed = SleepDistillationBatch.model_validate_json(payload)

        proposals = [
            (
                LearnedHabitSpec(
                    topic_key=item.topic_key,
                    title=item.title,
                    trigger_cues=item.trigger_cues,
                    core_summary=item.core_summary,
                    linked_organ_id=item.linked_organ_id,
                ),
                item.anchor_concept_id,
            )
            for item in parsed.habits[:3]
        ]
        new_habit_ids = self._plasticity.insert_distilled_habits(
            self._store, proposals, batch_key, scheduled_night=scheduled_night,
        )
        _save_cursor(cursor_path, end_idx)
        return new_habit_ids

    def _run_structural_hygiene(
        self, new_habit_ids: set[str], *, scheduled_night: str | None = None,
        organ_changes: list[str] | None = None,
        skill_drafts_created: int = 0,
        precompiled_facts: int = 0,
        proactive_summary: str = "",
        umg_stats: dict[str, int] | None = None,
    ) -> SleepReport:
        umg = umg_stats or {}
        distilled_count = len(new_habit_ids) + int(umg.get("distilled_habits", 0))
        now = utc_now_iso()
        merged_count = 0
        decayed_count = int(umg.get("decayed_edges", 0))
        pruned_count = int(umg.get("pruned_edges", 0))

        # A quiet night says nothing about an explicit preference or an unclassified legacy rule.
        neurons = self._store.list_neurons()
        protected = {
            n.neuron_id for n in neurons
            if n.neuron_type == NeuronType.HABIT and n.habit_origin not in {"inferred", "demo"}
        }
        # A project with explicit feedback owns the inference's lifecycle.
        protected.update(self._store.experienced_habit_ids())
        for syn in self._store.list_synapses(include_expired=False):
            if syn.edge_id.startswith((PEER_EDGE_ID_PREFIX, DYNAMIC_ORGAN_EDGE_PREFIX, *CLI_PROFILE_EDGE_PREFIXES)):
                continue
            if syn.from_id in protected or syn.to_id in protected:
                continue
            if scheduled_night is not None and syn.last_decay_night is not None and scheduled_night <= syn.last_decay_night:
                continue
            if syn.status == SynapseStatus.TRIAL and syn.success_streak == 0:
                if syn.from_id in new_habit_ids or syn.to_id in new_habit_ids:
                    continue
                syn.weight = round(syn.weight * self.DECAY_FACTOR, 4)
                if scheduled_night is not None:
                    syn.last_decay_night = scheduled_night
                decayed_count += 1
                if syn.weight < self.PRUNE_WEIGHT_CUTOFF:
                    syn.status = SynapseStatus.EXPIRED
                    syn.valid_until = now
                    pruned_count += 1
                self._store.upsert_synapse(syn)

        # 2. Consolidate duplicate LIVE HABIT neurons sharing the same topic_key
        live_synapses = self._store.list_synapses(include_expired=False)
        live_connected_ids = {s.from_id for s in live_synapses} | {s.to_id for s in live_synapses}

        by_topic: dict[str, list] = defaultdict(list)
        for n in neurons:
            if n.neuron_type == NeuronType.HABIT and n.retired_at is None and n.topic_key and n.neuron_id in live_connected_ids:
                by_topic[n.topic_key].append(n)

        for topic_key, group in by_topic.items():
            if len(group) <= 1 or any(n.neuron_id in protected for n in group):
                continue
            group.sort(key=lambda item: (item.activation_count, item.last_activated_at or ""), reverse=True)
            winner = group[0]
            merged_cues = list(winner.trigger_cues)
            for loser in group[1:]:
                for cue in loser.trigger_cues:
                    if cue not in merged_cues:
                        merged_cues.append(cue)
                merged_count += 1
            winner.trigger_cues = merged_cues
            self._store.upsert_neuron(winner)
            expired = self._store.expire_topic_habits(topic_key, except_neuron_id=winner.neuron_id, expired_at=now)
            pruned_count += len(expired)

        summary = (
            f"夜间深度睡眠整理完成：提炼新试用期经验 {distilled_count} 条，"
            f"合并同类习惯 {merged_count} 项，衰减未验证弱突触 {decayed_count} 根，剪除废线 {pruned_count} 根。"
        )
        if umg.get("bridge_edges_created"):
            summary += f"补齐跨天桥接边 {umg['bridge_edges_created']} 条。"
        if umg.get("reinforced_episodes"):
            summary += f"加固高频记忆 {umg['reinforced_episodes']} 条。"
        if organ_changes:
            summary += f"已整理 {len(organ_changes)} 项专员战绩与协作记录。"
        lifecycle = self._dynamic_organ_sleep.run(scheduled_night) if self._dynamic_organ_sleep else []
        if lifecycle:
            summary += f"动态专员状态与信用调整 {len(lifecycle)} 项。"
        if skill_drafts_created > 0:
            summary += f"新增待审阅技能草案 {skill_drafts_created} 份。"
        if precompiled_facts > 0:
            summary += f"已预编译 {precompiled_facts} 条工作区上下文摘要。"
        summary += proactive_summary
        report = SleepReport(
            merged_count=merged_count,
            decayed_count=decayed_count,
            pruned_count=pruned_count,
            summary=summary,
            distilled_count=distilled_count,
            organ_profile_changes=list(organ_changes or []),
            organ_lifecycle_changes=lifecycle,
            skill_drafts_created=skill_drafts_created,
            precompiled_facts=precompiled_facts,
        )
        return self._publish_report(report, SignalLamp.GREEN)

    def _publish_report(self, report: SleepReport, lamp: SignalLamp) -> SleepReport:
        if self._bus is not None:
            self._bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.SLEEP_REPORT,
                    lamp=lamp,
                    source="sleep_consolidator",
                    payload=report.to_dict(),
                )
            )
        return report
