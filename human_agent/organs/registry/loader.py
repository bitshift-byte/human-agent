"""Zero-coupling dynamic organ loader: discovers sibling organ folders and injects SubAgentRuntime."""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Mapping
from pathlib import Path

from human_agent.ports import CliTicketRuntime, OrganPlugin, SubAgentRuntime

RESERVED_DIRS = {"registry", "__pycache__"}


def discover_organ_plugins(
    workspace_dir: Path,
    runtime: SubAgentRuntime | None = None,
    organs_root: Path | None = None,
    *,
    runtime_overrides: Mapping[str, CliTicketRuntime] | None = None,
) -> list[OrganPlugin]:
    """Scan all sibling subdirectories under `organs/` and instantiate plugins via `create_organ`."""
    root = organs_root or Path(__file__).resolve().parent.parent
    discovered: list[OrganPlugin] = []

    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in RESERVED_DIRS or child.name.startswith("."):
            continue
        init_file = child / "__init__.py"
        if not init_file.exists():
            continue

        module_name = f"human_agent.organs.{child.name}"
        mod = importlib.import_module(module_name)
        if getattr(mod, "requires_cli", False) and child.name not in (runtime_overrides or {}):
            continue
        factory = getattr(mod, "create_organ", None)
        if callable(factory):
            params = inspect.signature(factory).parameters
            if len(params) >= 2:
                organ = factory(workspace_dir, (runtime_overrides or {}).get(child.name, runtime))
            else:
                organ = factory(workspace_dir)
            if isinstance(organ, OrganPlugin):
                discovered.append(organ)

    return discovered
