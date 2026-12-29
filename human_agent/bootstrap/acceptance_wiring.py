"""Bootstrap wiring for the 3-layer AcceptancePipeline."""

from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from human_agent.adapters.acceptance import AcceptanceVerifier, ToolUsingJudgeAdapter
from human_agent.contracts import ModelProfileCredentials
from human_agent.core.acceptance import AcceptancePipeline
from human_agent.ports import CommandSandboxPort

from .config import RuntimeConfig


def build_acceptance_pipeline(
    workspace: Path,
    *,
    protected_paths: Collection[Path],
    verifier: AcceptanceVerifier,
    command_sandbox: CommandSandboxPort | None,
    cfg: RuntimeConfig,
    logs_dir: Path,
    artifacts_dir: Path | None,
    resolve_model_profile: Callable[[str], ModelProfileCredentials] | None,
) -> AcceptancePipeline:
    """Assemble L1 invariants + L2 explicit contracts + L3 independent read-only judge."""
    judge: Any = None
    if cfg.verifier_enabled:
        judge = ToolUsingJudgeAdapter(
            workspace,
            protected_paths=protected_paths,
            command_sandbox=command_sandbox,
            logs_dir=logs_dir,
            artifacts_dir=artifacts_dir,
            resolve_model_profile=resolve_model_profile,
        )
    return AcceptancePipeline(
        read_bytes=verifier.read_bytes,
        judge=judge,
        judge_enabled=cfg.verifier_enabled,
        judge_timeout_s=cfg.verifier_timeout_sec,
    )
