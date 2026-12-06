"""Self-contained CodeHands organ plugin package."""

from pathlib import Path

from human_agent.ports import SubAgentRuntime

from .organ import CodeHandsOrgan


def create_organ(workspace_dir: Path, runtime: SubAgentRuntime) -> CodeHandsOrgan:
    return CodeHandsOrgan(workspace_dir, runtime)


__all__ = ["CodeHandsOrgan", "create_organ"]
