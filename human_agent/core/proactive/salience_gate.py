"""Deterministic first pass for observations."""

from human_agent.contracts import (
    ObservationAdmission,
    ObservationSourceKind,
    ProactiveMode,
    SalienceVerdict,
    SalienceWeights,
    unit_score,
)

from .budget import ProactiveBudgetTracker


class SalienceGate:
    DUPLICATE_SECONDS = 10
    _HIGH_SEVERITY_SOURCES = frozenset({
        ObservationSourceKind.LOG_ANOMALY, ObservationSourceKind.TASK_WATCHDOG,
        ObservationSourceKind.WEBHOOK, ObservationSourceKind.WORKSPACE_FS,
    })

    def __init__(self, budget: ProactiveBudgetTracker | None = None) -> None:
        self.budget = budget or ProactiveBudgetTracker()

    def blocked(self, state: ObservationAdmission) -> str:
        if state.mode == ProactiveMode.OFF:
            return "off"
        if state.attention.muted:
            return "muted"
        if state.duplicate:
            return "duplicate"
        if state.cooling_down:
            return "cooldown"
        if state.mode == ProactiveMode.ACTIVE and self.budget.exhausted(state.budget):
            return "budget_exhausted"
        return ""

    def evaluate(
        self, state: ObservationAdmission, *, severity: float, source_kind: ObservationSourceKind,
        neuron_energy: float = 0.0, intention_boost: float = 0.0, graph_error: bool = False,
        matched_intentions: list[str] | None = None, lit_neuron_ids: list[str] | None = None,
        weights: SalienceWeights | None = None,
    ) -> SalienceVerdict:
        threshold = state.attention.threshold
        if reason := self.blocked(state):
            return SalienceVerdict(False, 0.0, threshold, reason)
        prior = unit_score(severity)
        intention = unit_score(intention_boost)
        energy = unit_score(neuron_energy)
        if graph_error or source_kind == ObservationSourceKind.REFLECTION:
            # A reflection already has an evidence-based score and needs no graph lookup.
            score = prior
        else:
            w = weights or SalienceWeights()
            score = w.prior * prior + w.intention * intention + w.energy * energy
            if prior >= 0.9 and source_kind in self._HIGH_SEVERITY_SOURCES:
                # A detailed alarm can merit review even before this workspace has relevant graph nodes.
                score = max(score, 0.65 * prior)
        score = round(score, 4)
        return SalienceVerdict(
            score >= threshold, score, threshold, "below_threshold" if score < threshold else "",
            matched_intentions or [], lit_neuron_ids or [],
            features={"prior": prior, "intention": intention, "energy": energy},
        )
