"""Cohesive bootstrap assembly for command sandbox, scope resolver, worktree registry, and coding runtimes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from human_agent.adapters.subagent_runtime import WorktreeRegistry, build_worktree_manager, save_worktree_patch
from human_agent.adapters.subagent_runtime.cli_runner import (
    ClaudeDriver, CliSubAgentRuntime, CodexDriver, NativeCliSandbox, OpenCodeDriver,
)
from human_agent.adapters.subagent_runtime.command_sandbox import (
    WorkspaceFiles, WorkspaceScopeResolver, build_command_sandbox,
)
from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime, LangGraphSubAgentRuntime
from human_agent.contracts import ModelProfileCredentials
from human_agent.core.orchestration import CerebellumOrchestrator
from human_agent.ports import (
    CliTicketRuntime, CommandSandboxPort, TicketRuntime, WorktreeError, WorktreeManagerPort,
)

from .config import RuntimeConfig


@dataclass(slots=True)
class SandboxRuntimeBundle:
    command_sandbox: CommandSandboxPort
    scope_resolver: WorkspaceScopeResolver
    worktrees: WorktreeManagerPort
    worktree_registry: WorktreeRegistry
    code_runtime: BuiltinCodeRuntime
    runtime_overrides: dict[str, TicketRuntime]
    cli_runtimes: dict[str, CliTicketRuntime]
    plan_organs: set[str]
    verify_worktree: Callable


def wire_sandbox_and_organs(
    *,
    workspace: Path,
    app_root: Path,
    contains_app: bool,
    logs: Path,
    artifacts: Path,
    log_prefix: str | None,
    desktop_paths,
    protected_paths: Collection[Path],
    all_db_paths: Collection[Path],
    cfg: RuntimeConfig,
    brain,
    store,
    organ_records,
    telemetry,
    subagent_runtime: LangGraphSubAgentRuntime,
    command_sandbox: CommandSandboxPort,
    skill_registry,
    specialist_memory,
    resolve_model_profile: Callable[[str], ModelProfileCredentials] | None,
    acp_runtime: CliTicketRuntime | None,
) -> SandboxRuntimeBundle:
    scope_resolver = WorkspaceScopeResolver(
        workspace,
        protected_paths=protected_paths,
        app_root=app_root,
        artifacts_root=artifacts if desktop_paths else (workspace / "data" / "artifacts"),
    )
    brain.set_workspace_scope_resolver(scope_resolver)

    db_sidecars = tuple(Path(f"{path}{suffix}") for path in all_db_paths for suffix in ("-wal", "-shm", "-journal"))
    managed = (logs, artifacts, workspace / ".human-agent", *protected_paths, *db_sidecars)
    worktrees = build_worktree_manager(workspace, managed_paths=managed, backend=cfg.worktree_backend)
    worktree_registry = WorktreeRegistry(
        workspace, worktrees, managed_paths=managed, backend=cfg.worktree_backend,
    )

    async def release_review_checkout(spec) -> None:
        with suppress(OSError, WorktreeError):
            await asyncio.to_thread(worktrees.cleanup_worktree, spec, delete_branch=True)

    brain.set_review_cleanup(release_review_checkout)

    code_runtime = BuiltinCodeRuntime(
        subagent_runtime, worktrees, workspace, logs, authorize=brain.authorize_tool_action,
        on_artifacts=brain.report_task_artifacts, allow_project_writes=not contains_app,
        verify=command_sandbox.execute, logical_log_prefix=log_prefix,
        regression_suite=cfg.regression_suite,
        protected_paths=protected_paths, skill_roots=skill_registry.source_roots,
        worktree_registry=worktree_registry, app_root=app_root,
    )
    runtime_overrides: dict[str, TicketRuntime] = {"code_hands": code_runtime}
    cli_runtimes: dict[str, CliTicketRuntime] = {}
    plan_organs = {"organ_search_eyes", "organ_code_hands"}
    if cfg.enable_cli_organs:
        native_sandbox = NativeCliSandbox()
        for organ_id, folder, backend, driver in (
            ("organ_codex", "codex_hands", "codex", CodexDriver()),
            ("organ_claude_code", "claude_code_hands", "claude_code", ClaudeDriver()),
            ("organ_opencode", "opencode_hands", "opencode", OpenCodeDriver()),
        ):
            cli = CliSubAgentRuntime(
                workspace, logs, driver, worktrees, sandbox=native_sandbox,
                protected_paths=(*protected_paths, *skill_registry.source_roots),
                on_progress=brain.report_task_progress, on_tool_action=brain.authorize_tool_action,
                on_artifacts=brain.report_task_artifacts, on_stream=brain.report_task_stream,
                verify=command_sandbox.execute,
                resolve_model_profile=resolve_model_profile, specialist_memory=specialist_memory,
                skill_registry=skill_registry, worktree_registry=worktree_registry,
            )
            available, detail = cli.availability()
            if available:
                plan_organs.add(organ_id)
            else:
                telemetry.write_banner(detail)
            if cli.can_configure():
                cli_runtimes[backend] = cli
            runtime_overrides[folder] = cli
    if acp_runtime is not None and acp_runtime.availability()[0]:
        runtime_overrides["cli_hands"] = acp_runtime
        plan_organs.add("organ_acp")

    def verify_commit(commit: str, command: str) -> tuple[int | None, str]:
        with worktrees.snapshot_commit(commit) as checkout:
            output, evidence = command_sandbox.execute(WorkspaceFiles(checkout), command)
        return evidence["exit_code"], output

    def verify_and_log(spec, command: str, commit: str) -> tuple[int | None, str]:
        code, output = verify_commit(commit, command)
        with (logs / f"{spec.worktree_id}_verification.log").open("a", encoding="utf-8") as stream:
            stream.write(f"revision {commit} · exit {code}\n{output}\n")
        return code, output

    async def verify_worktree(spec, command: str, commit: str) -> tuple[int | None, str]:
        return await asyncio.to_thread(verify_and_log, spec, command, commit)

    async def save_patch(task_id, spec, base_ref, commit):
        return await asyncio.to_thread(
            save_worktree_patch, worktrees, workspace, logs, task_id, spec, base_ref, commit,
            logical_log_prefix=log_prefix,
        )

    board = store.open_proprioception(desktop_paths.root if desktop_paths else workspace)
    board.interrupt_unfinished()
    brain.set_orchestration(CerebellumOrchestrator(
        worktrees, board, execute_step=brain.execute_plan_step,
        authorize=brain.authorize_tool_action, on_step=brain.report_plan_step,
        verify=verify_worktree, save_patch=save_patch, organ_ids=plan_organs, organ_records=organ_records,
        protected_project=contains_app,
        verifier=brain.delivery.verifier if brain.delivery and brain.delivery.mode == "enforce" else None,
        repairs=cfg.auto_repair,
        max_parallel_steps=cfg.max_parallel_steps,
        on_artifacts=brain.report_task_artifacts,
        on_board=brain.report_board_updated, on_outcomes=brain.record_plan_specialists,
    ))
    return SandboxRuntimeBundle(
        command_sandbox=command_sandbox,
        scope_resolver=scope_resolver,
        worktrees=worktrees,
        worktree_registry=worktree_registry,
        code_runtime=code_runtime,
        runtime_overrides=runtime_overrides,
        cli_runtimes=cli_runtimes,
        plan_organs=plan_organs,
        verify_worktree=verify_worktree,
    )
