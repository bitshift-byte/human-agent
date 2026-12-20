"""Public entrypoint for the Supervisor brain package."""

from .brain_loop import SupervisorBrain
from .context_budget import (
    ContextBudgetArbiter,
    ContextBudgetResult,
    ContextSection,
    enforce_total_window_budget,
)
from .context_epoch import ContextEpochManager
from .desktop_builder import DEFAULT_BASELINE_RULES, DesktopBuilder

__all__ = [
    "ContextBudgetArbiter",
    "ContextBudgetResult",
    "ContextEpochManager",
    "ContextSection",
    "DEFAULT_BASELINE_RULES",
    "DesktopBuilder",
    "SupervisorBrain",
    "enforce_total_window_budget",
]
