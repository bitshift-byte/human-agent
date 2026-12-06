"""Factory for the Claude Code organ."""

from pathlib import Path

from human_agent.organs.cli_hands import CliHandsOrgan
from human_agent.ports import CliTicketRuntime


def create_organ(workspace_dir: Path, runtime: CliTicketRuntime) -> CliHandsOrgan:
    return CliHandsOrgan("organ_claude_code", "Claude Code 专员", Path(__file__).with_name("SKILL.md"), runtime)
