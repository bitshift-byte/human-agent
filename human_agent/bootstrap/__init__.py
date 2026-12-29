"""Public entrypoint for the Bootstrap assembly package."""

from .app import AssembledSystem, assemble_system, run_application, run_desktop_application
from .config import FrozenSubsystemSwitches, RuntimeConfig
from .run_lock import WorkspaceAlreadyRunningError

__all__ = [
    "AssembledSystem",
    "FrozenSubsystemSwitches",
    "RuntimeConfig",
    "WorkspaceAlreadyRunningError",
    "assemble_system",
    "run_application",
    "run_desktop_application",
]
