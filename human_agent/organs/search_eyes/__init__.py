"""Self-contained SearchEyes organ plugin package."""

from pathlib import Path

from human_agent.ports import SubAgentRuntime

from .organ import SearchEyesOrgan


def create_organ(workspace_dir: Path, runtime: SubAgentRuntime) -> SearchEyesOrgan:
    return SearchEyesOrgan(workspace_dir, runtime)


__all__ = ["SearchEyesOrgan", "create_organ"]
