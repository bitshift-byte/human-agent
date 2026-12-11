"""Apply user feedback using bounded, asymmetric attention adjustments."""

from dataclasses import replace

from human_agent.contracts import AttentionThreshold, FeedbackVerdict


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
