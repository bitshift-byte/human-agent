"""Programmatic limits for model appraisals, including follow-up calls."""

from human_agent.contracts import BudgetUsage, ProactiveBudgetPolicy


class ProactiveBudgetTracker:
    HOUR = 60 * 60
    DAY = 24 * HOUR

    def __init__(self, policy: ProactiveBudgetPolicy | None = None) -> None:
        self.policy = policy or ProactiveBudgetPolicy()

    def exhausted(self, usage: BudgetUsage) -> bool:
        return usage.hourly >= self.policy.hourly_limit or usage.daily >= self.policy.daily_limit
