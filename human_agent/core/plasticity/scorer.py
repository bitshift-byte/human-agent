"""Hebbian + Kairos validation-gated synaptic plasticity & Graphiti temporal habit replacement."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import asdict, replace
from typing import Literal

from human_agent.contracts import (
    ActivatedNode,
    DYNAMIC_ORGAN_EDGE_PREFIX,
    HabitContextItem,
    HabitFeedback,
    LearnedHabitSpec,
    OrganResult,
    OrganTicket,
    VerifiedFile,
    Neuron,
    NeuronType,
    PEER_EDGE_ID_PREFIX,
    CLI_PROFILE_EDGE_PREFIXES,
    Synapse,
    SynapseStatus,
    utc_now_iso,
)
from human_agent.ports import GraphStore

from .verifiers import (
    HabitRuleVerifier,
    default_habit_verifiers,
    is_rule_overridden,
    parse_line_literal_rule,
)


_DEFAULT_VERIFIERS: tuple[HabitRuleVerifier, ...] = default_habit_verifiers()


def _assess_item(
    ticket: OrganTicket,
    item: HabitContextItem,
    file: VerifiedFile | None,
    verifiers: Iterable[HabitRuleVerifier] = _DEFAULT_VERIFIERS,
) -> HabitFeedback:
    verdict, kind = "unknown", "unverified"
    for verifier in verifiers:
        outcome = verifier(ticket, item, file)
        if outcome is not None:
            verdict, kind = outcome
            break
    return HabitFeedback(
        ticket.root_task_id or ticket.task_id, ticket.task_id, item.habit_id, verdict, kind,
        file.digest if file else "", utc_now_iso(),
    )


def _requests_saved_preference(text: str) -> bool:
    for line in text.splitlines():
        for verb in ("按", "沿用", "遵循"):
            pos = 0
            while True:
                idx = line.find(verb, pos)
                if idx == -1:
                    break
                window = line[idx + len(verb) : idx + len(verb) + 25]
                for target in ("偏好", "记住的"):
                    t_idx = window.find(target)
                    if 0 <= t_idx <= 22:
                        return True
                pos = idx + 1
    return False


class SynapticPlasticity:
    """Updates synaptic weights deterministically based on objective task outcomes."""

    REWARD_DELTA = 0.08
    PENALTY_DELTA = 0.25
    PROMOTE_STREAK = 2
    PRUNE_THRESHOLD = 0.16

    def __init__(self, verifiers: Iterable[HabitRuleVerifier] | None = None) -> None:
        self._verifiers: list[HabitRuleVerifier] = list(
            verifiers if verifiers is not None else default_habit_verifiers()
        )

    def register_verifier(self, verifier: HabitRuleVerifier) -> None:
        """Append a custom deterministic verifier to this plasticity instance."""
        self._verifiers.append(verifier)

    def _reward(self, syn: Synapse, now: str) -> None:
        syn.weight = round(min(1.0, syn.weight + self.REWARD_DELTA), 4)
        syn.success_streak += 1
        syn.last_fired_at = now
        if syn.status == SynapseStatus.TRIAL and syn.success_streak >= self.PROMOTE_STREAK:
            syn.status = SynapseStatus.ACTIVE

    def _apply_evidence(self, syn: Synapse, evidence: HabitFeedback) -> None:
        if evidence.verdict == "met":
            self._reward(syn, evidence.created_at)
        elif evidence.verdict == "violated":
            syn.success_streak = 0

    @staticmethod
    def requested_header(ticket: OrganTicket) -> str:
        """Resolve only a requested, unambiguous literal from the current task's applied policy."""
        if (not ticket.context_pack or not _requests_saved_preference(ticket.user_request)
                or is_rule_overridden(ticket.user_request, position=0)):
            return ""
        headers = set()
        for item in ticket.context_pack.applied_habits:
            if not item.habit_id:
                continue
            parsed = parse_line_literal_rule(item.summary)
            if parsed is None:
                continue
            label, _, literal, _ = parsed
            if label not in ("首行", "第一行"):
                continue
            if _assess_item(ticket, item, VerifiedFile("", "", (literal,))).verdict == "met":
                headers.add(literal)
        return headers.pop() if len(headers) == 1 else ""

    @staticmethod
    def matches_template(ticket: OrganTicket, readback: VerifiedFile) -> bool:
        """A file receipt alone does not verify that a repeated template was followed."""
        items = ticket.context_pack.applied_habits if ticket.context_pack else []
        checks = [_assess_item(ticket, item, readback).verdict for item in items if item.habit_id]
        return "met" in checks and "violated" not in checks and "not_applicable" not in checks

    @staticmethod
    def template_violated(ticket: OrganTicket, readback: VerifiedFile) -> bool:
        items = ticket.context_pack.applied_habits if ticket.context_pack else []
        return any(_assess_item(ticket, item, readback).verdict == "violated" for item in items if item.habit_id)

    @staticmethod
    def reviewed_habits(acceptance_audit: dict | None) -> dict[str, str]:
        """Only individually grounded criteria may affect preference or skill history."""
        semantic_habits: dict[str, str] = {}
        if isinstance(acceptance_audit, dict):
            for chk in acceptance_audit.get("checks") or ():
                if (isinstance(chk, dict) and chk.get("layer") == "semantic"
                        and isinstance(chk.get("key"), str) and chk["key"].startswith("habit:")
                        and str(chk.get("evidence") or "").strip()):
                    st = str(chk.get("status") or "").lower()
                    if st == "passed":
                        semantic_habits[chk["key"].removeprefix("habit:")] = "met"
                    elif st == "failed":
                        semantic_habits[chk["key"].removeprefix("habit:")] = "violated"
        return semantic_habits

    @staticmethod
    def template_outcome(ticket: OrganTicket, result: OrganResult, file: VerifiedFile) -> str:
        """With a current receipt, an unknown preference stays unknown."""
        if result.reviewed_habits is not None:
            if result.acceptance_outcome != "passed" or not ticket.context_pack:
                return "unknown"
            ids = {item.habit_id for item in ticket.context_pack.applied_habits if item.habit_id}
            findings = {result.reviewed_habits.get(key) for key in ids}
            if "violated" in findings:
                return "failed"
            return "passed" if findings == {"met"} else "unknown"
        if SynapticPlasticity.matches_template(ticket, file):
            return "passed"
        return "failed" if SynapticPlasticity.template_violated(ticket, file) else "unknown"

    def assess_delivery(
        self,
        store: GraphStore,
        ticket: OrganTicket,
        result: OrganResult,
        *,
        project_key: str = "default",
        acceptance_audit: dict | None = None,
    ) -> list[Synapse]:
        """Keep task verification separate from the compliance of each adopted rule."""
        if (not ticket.context_pack or not ticket.used_edge_ids or not project_key.strip()
                or not ticket.task_id.strip() or result.task_id != ticket.task_id
                or result.organ_id != ticket.organ_id or result.needs_input or result.spinal_violation
                or result.approval_denied or result.merge_approved is False or result.baseline_approved is False):
            return []
        code = result.verification_exit_code
        verification = "unknown"
        if result.verification_passed is False and code is not None and code > 0:
            verification = "failed"
        elif (not result.success or result.exit_code != 0 or result.learning_outcome is False
              or result.verification_passed is False or code not in (None, 0)):
            return []
        elif result.verification_passed is True and code == 0:
            verification = "passed"
        edge_ids = [eid for eid in ticket.used_edge_ids
                    if not eid.startswith((PEER_EDGE_ID_PREFIX, DYNAMIC_ORGAN_EDGE_PREFIX, *CLI_PROFILE_EDGE_PREFIXES))]
        file = None
        targets = result.changed_files if result.merge_approved is True else result.artifact_paths
        if (verification != "failed" and ticket.expected_result == "file"
                and result.file_readback and len(targets) == 1):
            candidate = result.file_readback()
            if candidate and candidate.digest and candidate.path == targets[0] and candidate.path in result.artifact_paths:
                file = candidate
        semantic_habits = self.reviewed_habits(acceptance_audit)
        updated = []
        for item in ticket.context_pack.applied_habits:
            if item.habit_id:
                if item.habit_id in semantic_habits:
                    evidence = HabitFeedback(
                        ticket.root_task_id or ticket.task_id, ticket.task_id, item.habit_id,
                        semantic_habits[item.habit_id], "semantic:v1",
                        file.digest if file else "", utc_now_iso(),
                    )
                elif acceptance_audit is not None:
                    # Missing or inapplicable preference evidence cannot earn credit
                    # via a literal match after a semantic review.
                    continue
                else:
                    evidence = _assess_item(ticket, item, file, self._verifiers)
                evidence = replace(evidence, project_key=project_key,
                                   verification="unknown" if evidence.verdict == "not_applicable" else verification)
                updated.extend(store.settle_habit_feedback(evidence, item.summary, edge_ids, self._apply_evidence))
        return updated

    @staticmethod
    def record_habit_outcome(
        store: GraphStore, *, project_key: str, root_task_id: str, habit_id: str,
        outcome: Literal["accepted", "corrected"],
    ) -> bool:
        """Only the direct user review entry point may call this, never a model verdict."""
        if not all((project_key.strip(), root_task_id.strip(), habit_id.strip())) or outcome not in ("accepted", "corrected"):
            return False
        return store.record_habit_review(project_key, root_task_id, habit_id, outcome, utc_now_iso())

    @staticmethod
    def habit_experience(
        store: GraphStore, *, project_key: str, root_task_id: str | None = None,
    ) -> list[dict]:
        if not project_key.strip():
            return []
        return [
            {**asdict(item), "score": item.score, "status": item.status, "reviewable": item.reviewable}
            for item in store.get_habit_experience(project_key, root_task_id=root_task_id)
        ]

    @staticmethod
    def rank_habits(
        store: GraphStore, nodes: list[ActivatedNode], *, project_key: str,
    ) -> list[ActivatedNode]:
        """Rank only recalled habits. Do not promote a new task, capability or specialist."""
        habits = [node for node in nodes if node.neuron.neuron_type == NeuronType.HABIT]
        if not habits:
            return list(nodes)
        ids = [node.neuron.neuron_id for node in habits]
        # Another turn may have forgotten or replaced a rule after activation.
        live = {n.neuron_id: n for n in store.get_neurons(ids)}
        habits = [
            node for node in habits
            if (current := live.get(node.neuron.neuron_id)) is not None
            and current.core_summary == node.neuron.core_summary and current.doc_path == node.neuron.doc_path
        ]
        read = getattr(store, "get_habit_experience", None)
        evidence = {e.habit_id: e for e in read(project_key, habit_ids=ids)} if read and project_key.strip() else {}

        def priority(node: ActivatedNode) -> tuple[bool, float]:
            neuron = node.neuron
            item = evidence.get(neuron.neuron_id)
            score = item.score if item and item.origin == "inferred" else 0
            return neuron.habit_origin == "explicit", node.energy + max(-3, min(3, score)) * 0.08

        ranked = []
        seen = set()
        blocked = {
            (item.summary, live[hid].doc_path) for hid, item in evidence.items()
            if item.status == "disabled" and hid in live
        }
        for node in sorted(habits, key=priority, reverse=True):
            neuron = node.neuron
            key = (neuron.core_summary, neuron.doc_path)
            if neuron.retired_at or (neuron.habit_origin == "inferred" and key in blocked):
                continue
            if key not in seen:
                seen.add(key)
                ranked.append(node)
        selected = iter(ranked)
        result = []
        for node in nodes:
            if node.neuron.neuron_type == NeuronType.HABIT:
                node = next(selected, None)
            if node is not None:
                result.append(node)
        return result

    def apply_outcome(self, store: GraphStore, edge_ids: list[str], success: bool) -> list[Synapse]:
        if not edge_ids:
            return []

        now = utc_now_iso()
        updated: list[Synapse] = []

        for syn in store.get_synapses(edge_ids):
            if syn.edge_id.startswith((PEER_EDGE_ID_PREFIX, DYNAMIC_ORGAN_EDGE_PREFIX, *CLI_PROFILE_EDGE_PREFIXES)):
                continue
            if success:
                self._reward(syn, now)
            else:
                syn.weight = round(max(0.0, syn.weight - self.PENALTY_DELTA), 4)
                syn.success_streak = 0
                syn.last_fired_at = now
                # Trial memories fail fast on first objective error; weak synapses expire immediately.
                if syn.status == SynapseStatus.TRIAL or syn.weight <= self.PRUNE_THRESHOLD:
                    syn.status = SynapseStatus.EXPIRED
                    syn.valid_until = now

            store.upsert_synapse(syn)
            updated.append(syn)

        return updated

    def encode_new_habit(
        self,
        store: GraphStore,
        spec: LearnedHabitSpec,
        anchor_concept_id: str | None = None,
    ) -> tuple[Neuron, list[Synapse], list[Synapse]]:
        """Create a trial habit neuron, expire conflicting old habits on the same topic_key, and wire synapses."""
        now = utc_now_iso()
        neuron, connections = self._prepare_habit(store, spec, anchor_concept_id, now)
        neuron.habit_origin = "explicit"
        return store.replace_habit(neuron, connections, now)

    def insert_distilled_habits(
        self, store: GraphStore, proposals: list[tuple[LearnedHabitSpec, str | None]], batch_key: str,
        *, scheduled_night: str | None = None,
    ) -> set[str]:
        """Save inferred habits while preserving active and historical preferences."""
        now = utc_now_iso()
        prepared = [self._prepare_habit(store, spec, anchor_id, now) for spec, anchor_id in proposals]
        for neuron, links in prepared:
            neuron.habit_origin = "inferred"
            for link in links:
                link.last_decay_night = scheduled_night
        return store.insert_sleep_habits(prepared, batch_key)

    @staticmethod
    def _prepare_habit(
        store: GraphStore, spec: LearnedHabitSpec, anchor_concept_id: str | None, now: str,
    ) -> tuple[Neuron, list[Synapse]]:
        habit_id = f"habit_{spec.topic_key}_{uuid.uuid4().hex[:12]}"
        neuron = Neuron(
            neuron_id=habit_id,
            neuron_type=NeuronType.HABIT,
            title=spec.title,
            trigger_cues=spec.trigger_cues,
            core_summary=spec.core_summary,
            topic_key=spec.topic_key,
            last_activated_at=now,
        )
        connections: list[Synapse] = []
        anchor = store.get_neuron(anchor_concept_id) if anchor_concept_id else None
        if anchor and anchor.retired_at is None and not (
            anchor.neuron_type == NeuronType.HABIT and anchor.topic_key == spec.topic_key
        ):
            s1 = Synapse(
                edge_id=f"syn_{anchor_concept_id}_to_{habit_id}",
                from_id=anchor_concept_id,
                to_id=habit_id,
                weight=Synapse.TRIAL_HABIT_WEIGHT,
                status=SynapseStatus.TRIAL,
                valid_from=now,
            )
            connections.append(s1)

        organ = store.get_neuron(spec.linked_organ_id) if spec.linked_organ_id else None
        if organ and organ.retired_at is None:
            s2 = Synapse(
                edge_id=f"syn_{habit_id}_to_{spec.linked_organ_id}",
                from_id=habit_id,
                to_id=spec.linked_organ_id,
                weight=Synapse.TRIAL_HABIT_WEIGHT,
                status=SynapseStatus.TRIAL,
                valid_from=now,
            )
            connections.append(s2)

        if not connections:
            connections.append(Synapse.habit_feedback(habit_id))
        return neuron, connections
