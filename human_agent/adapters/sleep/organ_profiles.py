"""Turn committed execution evidence into organ profiles and reusable combinations."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import replace

from human_agent.adapters.storage.sqlite import SQLiteOrganRecordStore
from human_agent.contracts import (
    CLI_ORGAN_LABELS, COMBO_ORGAN_LABELS, ORGAN_TASK_CUES, Neuron, NeuronType, OrganExecutionRecord, Synapse,
    SynapseStatus, utc_now_iso,
)


class OrganProfileDistiller:
    def __init__(self, records: SQLiteOrganRecordStore, *, distill_private: Callable[[], list[str]] | None = None) -> None:
        self.records = records
        self._distill_private = distill_private

    def run(self) -> list[str]:
        changes = []
        while self.records.list_unprocessed_records(1):
            changes.extend(self.records.apply_pending(self._evolve))
        if self._distill_private is not None:
            changes.extend(self._distill_private())
        return changes

    def _evolve(self, store: SQLiteOrganRecordStore, batch: list[OrganExecutionRecord]) -> list[str]:
        affected: dict[str, set[str]] = {}
        messages = []
        for record in batch:
            tags = set(record.task_tags) & ORGAN_TASK_CUES.keys() or {"coding"}
            if record.organ_id in CLI_ORGAN_LABELS and store.graph.get_neuron(record.organ_id) is not None:
                outcome = record.succeeded
                store.add_outcome(record.organ_id, "_all", outcome)
                for tag in sorted(tags):
                    store.add_outcome(record.organ_id, tag, outcome)
                    affected.setdefault(record.organ_id, set()).add(tag)
            if record.combo_success is not None and len(set(record.combo_sequence)) >= 2:
                combo_tags = sorted(set(record.combo_tags) & ORGAN_TASK_CUES.keys() or tags)
                combo = self._combo(store, record.combo_sequence, record.combo_success, combo_tags)
                if combo:
                    messages.append(combo)
        for organ_id, tags in affected.items():
            message = self._organ(store, organ_id, tags)
            if message:
                messages.append(message)
        return messages

    @staticmethod
    def _organ(store: SQLiteOrganRecordStore, organ_id: str, tags: set[str]) -> str:
        stats = store.organ_stats(organ_id)
        for tag in sorted(tags):
            passed, failed = stats[tag]
            concept_id = store.ensure_concept(tag)
            edge_id = f"cli:{tag}:{organ_id}"
            prior = store.graph.get_synapses([edge_id])
            store.write_edge(Synapse(
                edge_id, concept_id, organ_id,
                weight=round(max(0.18, min(0.95, (passed + 0.55) / (passed + failed + 1))), 4),
                status=SynapseStatus.ACTIVE if passed >= 3 and passed > failed else SynapseStatus.TRIAL,
                valid_from=prior[0].valid_from if prior else utc_now_iso(), last_fired_at=utc_now_iso(),
            ))
        passed, failed = stats["_all"]
        label = CLI_ORGAN_LABELS[organ_id]
        message = f"{label} · 已处理 {passed + failed} 次客观回执，通过 {passed} 次"
        if store.is_organ_profile_locked(organ_id):
            return message + " · 保留手动画像"
        node = store.graph.get_neuron(organ_id)
        if node is None:
            return message
        candidates = [
            (tag, yes, no) for tag, (yes, no) in stats.items() if tag in ORGAN_TASK_CUES and yes > no
        ]
        candidates.sort(key=lambda entry: (-(entry[1] / (entry[1] + entry[2])), -entry[1], entry[0]))
        cues = list(dict.fromkeys([label, *(cue for tag, _, _ in candidates[:3] for cue in ORGAN_TASK_CUES[tag])]))[:12]
        stats_text = "、".join(f"{ORGAN_TASK_CUES[tag][0]} {yes}/{yes + no}" for tag, yes, no in candidates[:3])
        summary = f"在独立工作树内处理代码工单。客观验收通过 {passed}/{passed + failed} 次。"
        if stats_text:
            summary += f"已验证领域 {stats_text}。"
        store.write_neuron(replace(node, core_summary=summary, trigger_cues=cues))
        return message

    @staticmethod
    def _combo(store: SQLiteOrganRecordStore, sequence: list[str], success: bool, tags: list[str]) -> str:
        if any(organ not in COMBO_ORGAN_LABELS or store.graph.get_neuron(organ) is None for organ in sequence):
            return ""
        fingerprint = hashlib.sha256("\0".join(sequence).encode()).hexdigest()[:16]
        combo_id = f"cli_combo_{fingerprint}"
        streak, passed = store.update_combo(combo_id, success)
        habit_id = f"habit_{combo_id}"
        node = store.graph.get_neuron(habit_id)
        if passed == 0 or (node and node.retired_at):
            return ""
        labels = [COMBO_ORGAN_LABELS[organ] for organ in sequence]
        prefix = "已验证的协作顺序" if streak >= 3 else "试用中的协作顺序"
        summary = f"{prefix} {' → '.join(labels)}。连续通过 {streak} 次。"
        cues = list(dict.fromkeys([*(node.trigger_cues if node else []),
                                   *(cue for tag in tags for cue in ORGAN_TASK_CUES[tag])]))[:12]
        if node is None:
            node = Neuron(habit_id, NeuronType.HABIT, "专员协作顺序", cues, summary, topic_key=combo_id)
        store.write_neuron(replace(node, trigger_cues=cues, core_summary=summary))
        members = list(dict.fromkeys(sequence))
        links = {(store.ensure_concept(tag), habit_id) for tag in tags} | {(habit_id, organ) for organ in members}
        links.update((edge.from_id, edge.to_id) for edge in store.graph.get_adjacent_synapses(
            [habit_id], limit_per_direction=24,
        ) if edge.edge_id.startswith(f"cli_combo:{fingerprint}:"))
        for start, end in sorted(links):
            edge_id = f"cli_combo:{fingerprint}:{start}:{end}"
            prior = store.graph.get_synapses([edge_id])
            store.write_edge(Synapse(
                edge_id, start, end, weight=0.88 if streak >= 3 else 0.45 + 0.07 * streak,
                status=SynapseStatus.ACTIVE if streak >= 3 else SynapseStatus.TRIAL, success_streak=streak,
                valid_from=prior[0].valid_from if prior else utc_now_iso(), last_fired_at=utc_now_iso(),
            ))
        return summary
