"""Apply user feedback using bounded, asymmetric attention adjustments."""

from dataclasses import replace

from human_agent.contracts import AttentionThreshold, FeedbackVerdict, SalienceWeights


class ThresholdCalibrator:
    def apply(self, attention: AttentionThreshold, verdict: FeedbackVerdict) -> AttentionThreshold:
        if verdict == FeedbackVerdict.DISMISSED:
            return replace(
                attention, threshold=round(min(.95, attention.threshold + .08), 2),
                cooldown_sec=min(24 * 3600, attention.cooldown_sec * 2),
                dismissed_count=attention.dismissed_count + 1,
            )
        if verdict in (FeedbackVerdict.HELPFUL, FeedbackVerdict.HANDLED):
            return replace(
                attention, threshold=round(max(.25, attention.threshold - .04), 2),
                cooldown_sec=max(300, attention.cooldown_sec // 2),
                helpful_count=attention.helpful_count + int(verdict == FeedbackVerdict.HELPFUL),
            )
        return replace(attention, muted=True)

    @staticmethod
    def calibrate_weights(
        weights: SalienceWeights,
        verdict: FeedbackVerdict,
        *,
        prior: float,
        intention: float,
        energy: float,
    ) -> SalienceWeights:
        """Boundedly adjust the dominant feature weight based on user feedback."""
        if verdict == FeedbackVerdict.MUTE_SOURCE:
            return weights
        contributions = {
            "prior": weights.prior * prior,
            "intention": weights.intention * intention,
            "energy": weights.energy * energy,
        }
        dominant = max(contributions, key=lambda key: contributions[key])
        delta = 0.03 if verdict in (FeedbackVerdict.HELPFUL, FeedbackVerdict.HANDLED) else -0.04
        updated = {
            "prior": weights.prior,
            "intention": weights.intention,
            "energy": weights.energy,
        }
        updated[dominant] += delta
        return SalienceWeights.normalized(updated["prior"], updated["intention"], updated["energy"])
