"""Run built-in coding tickets against pinned worktrees and submit reviewed diffs."""

from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Awaitable, Callable, Collection
from dataclasses import replace
from pathlib import Path

from human_agent.contracts import OrganTicket, SubAgentRunOutput, WorktreeSpec
from human_agent.ports import SubAgentRuntime, WorktreeError, WorktreeManagerPort

from ..command_sandbox import CommandArtifact, WorkspaceBoundaryError, WorkspaceFiles, execute_workspace_command
from ..worktree_artifacts import save_worktree_patch
from .targets import output_paths

_KEY = re.compile(r"[A-Za-z0-9_-]{1,96}")


class BuiltinCodeRuntime:
    def __init__(
        self, runtime: SubAgentRuntime, worktrees: WorktreeManagerPort, workspace: Path, logs: Path, *,
        authorize: Callable[..., Awaitable[bool]],
        on_artifacts: Callable[[str, list[str]], None],
        allow_project_writes: bool = True,
        logical_log_prefix: str | None = None,
        verify: Callable[..., tuple[str, CommandArtifact]] = execute_workspace_command,
        protected_paths: Collection[Path] = (),
        skill_roots: Collection[Path] = (),
    ) -> None:
        self._runtime = runtime
        self._worktrees = worktrees
        self._workspace = workspace
        self._logs = logs
        self._authorize = authorize
        self._on_artifacts = on_artifacts
        self._verify = verify
        self._verify_accepts_timeout = "timeout_s" in inspect.signature(verify).parameters
        self._protected_paths = tuple(protected_paths)
        self._skill_roots = tuple(skill_roots)
        self._allow_project_writes = allow_project_writes
        self._logical_log_prefix = logical_log_prefix
        self._running: set[str] = set()

    async def run_ticket(self, ticket: OrganTicket, system_skill_md: str = "") -> SubAgentRunOutput:
        key = ticket.worktree_key or ticket.task_id
        if not _KEY.fullmatch(ticket.task_id) or not _KEY.fullmatch(key) or key in self._running:
            return SubAgentRunOutput(False, "任务标识无效，或该工作树仍有执行中的任务。", exit_code=-1)
        self._running.add(key)
        try:
            return await self._run(ticket, system_skill_md, key)
        except (OSError, ValueError, WorktreeError, WorkspaceBoundaryError) as exc:
            return SubAgentRunOutput(False, f"代码任务未完成。{str(exc)[:260]}", exit_code=-1)
        finally:
            self._running.remove(key)

    async def _run(self, ticket: OrganTicket, skill: str, key: str) -> SubAgentRunOutput:
        spec = ticket.worktree
        requested_outputs = output_paths(ticket.user_request) if not spec else set()
        if ticket.expected_result == "inspect" and requested_outputs and not ticket.defer_merge_approval:
            ticket = replace(ticket, expected_result="file")
        writes = ticket.expected_result in {"file", "code_change"} and not ticket.read_only
        if (
            writes and not ticket.require_isolated_write and ticket.expected_result == "file" and not spec
            and requested_outputs and all(path.startswith(("data/artifacts/", "data/logs/")) for path in requested_outputs)
        ):
            scoped = replace(ticket, scope_paths=sorted(requested_outputs))
            return await self._run_model(scoped, skill, None, writable=True)
        if writes and not self._allow_project_writes:
            if ticket.expected_result == "file" and spec is None and not ticket.require_isolated_write:
                return await self._run_model(ticket, skill, None, writable=True)
            return SubAgentRunOutput(False, "当前工作区包含正在运行的 Human Agent，请在独立项目目录执行代码修改。", exit_code=-1)
        if writes and spec is None:
            if not await asyncio.to_thread(self._worktrees.has_baseline):
                proposal = await asyncio.to_thread(self._worktrees.inspect_baseline_bootstrap)
                if proposal is not None and not await self._authorize(
                    ticket.task_id, ticket.organ_id, proposal, rule="init_git_baseline",
                ):
                    return SubAgentRunOutput(False, "未批准初始化 Git 基线。", baseline_approved=False, exit_code=-1)
                await asyncio.to_thread(self._worktrees.bootstrap_baseline)
            spec = await asyncio.to_thread(
                self._worktrees.create_worktree, key, f"ha/{key}/task", ticket.worktree_base_ref,
            )
        try:
            return await self._run_in_checkout(ticket, skill, spec, writes=writes)
        except (OSError, ValueError, WorktreeError, WorkspaceBoundaryError) as exc:
            return SubAgentRunOutput(
                False, f"代码任务未完成。{str(exc)[:260]}", exit_code=-1,
                worktree=spec, branch_name=spec.branch_name if spec else None,
            )

    async def _run_in_checkout(
        self, ticket: OrganTicket, skill: str, spec: WorktreeSpec | None, *, writes: bool,
    ) -> SubAgentRunOutput:
        if ticket.expected_result == "verify":
            outcome = SubAgentRunOutput(False, "", worktree=spec, branch_name=spec.branch_name if spec else None)
            if not spec or not ticket.verify_command:
                outcome.one_line_summary = "验收步骤需要指定隔离版本和实际命令。"
                outcome.exit_code = -1
                return outcome
            await self._verify_revision(ticket, outcome, spec.base_ref)
            outcome.success = outcome.verification_passed is True
            return outcome
        if spec and spec.read_only:
            writes = False
        outcome = await self._run_model(ticket, skill, spec, writable=writes)
        outcome.worktree = spec
        outcome.branch_name = spec.branch_name if spec else None
        if not (outcome.success and writes and spec):
            if spec and writes:
                outcome.artifact_paths = []
            return outcome
        outcome.exit_code = -1
        outcome.artifact_paths = []
        outcome.learning_outcome = None
        outcome.commit_sha, outcome.changed_files, _ = await asyncio.to_thread(
            self._worktrees.inspect_changes, spec, scope_paths=ticket.scope_paths,
        )
        if not outcome.changed_files or not outcome.commit_sha:
            outcome.success = False
            outcome.one_line_summary = "未检测到可验收的文件改动。"
            return outcome
        if ticket.verify_command:
            await self._verify_revision(ticket, outcome, outcome.commit_sha)
            if outcome.verification_passed is not True:
                outcome.success = False
                return outcome
        outcome.exit_code = 0
        if ticket.defer_merge_approval:
            return outcome
        return await self._submit_for_merge(ticket, spec, outcome)

    async def _run_model(
        self, ticket: OrganTicket, skill: str, spec: WorktreeSpec | None, *, writable: bool,
    ) -> SubAgentRunOutput:
        instruction = ticket.instruction
        if ticket.handoff_packets:
            notes = "\n".join(
                f"{packet.from_step_id}：{packet.one_line_summary[:240]} {packet.failure_summary[:200]}"
                for packet in ticket.handoff_packets[:12]
            )
            instruction += f"\n\n协作步骤回执（供检查当前工作树时参考）\n{notes}"
        return await self._runtime.run_task(
            task_id=ticket.task_id, organ_id=ticket.organ_id, system_skill_md=skill,
            instruction=instruction, toolset_kind="engineering",
            source_needed=ticket.source_needed, expected_result=ticket.expected_result,
            user_request=ticket.instruction if ticket.defer_merge_approval else ticket.user_request,
            workspace_override=spec.worktree_path if spec else None,
            force_read_only=ticket.read_only or (spec is not None and spec.read_only),
            context_pack=ticket.context_pack, writable=writable, scope_paths=ticket.scope_paths,
            **({"allowed_tools": ticket.restricted_tools} if ticket.restricted_tools is not None else {}),
            **({"organ_config": ticket.organ_config} if ticket.organ_config is not None else {}),
            **({"approved_command": ticket.approved_command} if ticket.approved_command is not None else {}),
            **({"board_path": ticket.collab_board_path} if ticket.collab_board_path else {}),
            **({"notes_path": ticket.notes_path} if ticket.notes_path else {}),
        )

    async def _verify_revision(self, ticket: OrganTicket, outcome: SubAgentRunOutput, commit: str) -> None:
        command = ticket.verify_command
        assert command is not None
        if ticket.restricted_tools is not None and "run_workspace_command" not in ticket.restricted_tools:
            outcome.one_line_summary = "本专员没有执行验收命令的权限。"
            outcome.verification_passed, outcome.exit_code = False, -1
            return
        execution = ticket.organ_config.execution if ticket.organ_config else None
        approval = (
            {"rule": "organ_extra_tool_approval"} if execution and "run_workspace_command" in execution.extra_approval_tools else {}
        )
        if not await self._authorize(ticket.task_id, ticket.organ_id, command, **approval):
            outcome.one_line_summary = "验收命令未获批准。"
            outcome.approval_denied = True
            outcome.verification_passed, outcome.exit_code = False, -1
            return

        def execute() -> tuple[str, CommandArtifact]:
            with self._worktrees.snapshot_commit(commit) as verified:
                roots = self._protected_paths
                if ticket.organ_config and ticket.organ_config.skills.mode != "inherit_all":
                    roots = (*roots, Path(".agents/skills"), *self._skill_roots)
                origin = self._workspace.resolve()
                protected = [
                    path.relative_to(origin) if path.is_absolute() else path
                    for path in roots if not path.is_absolute() or path.is_relative_to(origin)
                ]
                timeout = (
                    {"timeout_s": min(15, max(1, int(execution.timeout_sec)))}
                    if execution and execution.timeout_sec is not None and self._verify_accepts_timeout else {}
                )
                return self._verify(WorkspaceFiles(verified, protected), command, **timeout)

        output, evidence = await asyncio.to_thread(execute)
        self._logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        verification_log = self._logs / f"{ticket.task_id}_verification.log"
        verification_log.write_text(output, encoding="utf-8")
        outcome.verification_exit_code = evidence["exit_code"]
        outcome.verification_passed = evidence["executed"] and outcome.verification_exit_code == 0
        outcome.exit_code = outcome.verification_exit_code if outcome.verification_exit_code is not None else -1
        outcome.verification_message = output[:320]
        outcome.one_line_summary = (
            "验收通过（退出码 0）。" if outcome.verification_passed
            else f"验收未通过（退出码 {outcome.exit_code}）。运行详情保留验收日志。"
        )
        if not outcome.verification_passed:
            if self._logical_log_prefix:
                outcome.artifact_paths.append(f"{self._logical_log_prefix}/{verification_log.name}")
            elif verification_log.is_relative_to(self._workspace):
                outcome.artifact_paths.append(verification_log.relative_to(self._workspace).as_posix())

    async def _submit_for_merge(
        self, ticket: OrganTicket, spec: WorktreeSpec, outcome: SubAgentRunOutput,
    ) -> SubAgentRunOutput:
        tip, changed, summary = await asyncio.to_thread(
            self._worktrees.summarize, spec, spec.target_commit, head_ref=outcome.commit_sha or "HEAD",
        )
        outcome.commit_sha, outcome.changed_files = tip, changed
        self._logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        patch = await asyncio.to_thread(
            save_worktree_patch, self._worktrees, self._workspace, self._logs, ticket.task_id,
            spec, spec.target_commit, tip, logical_log_prefix=self._logical_log_prefix,
        )
        if patch:
            outcome.artifact_paths.append(patch)
            self._on_artifacts(ticket.task_id, outcome.artifact_paths)
        verification = f"退出码 {outcome.verification_exit_code}" if ticket.verify_command else "未指定验收命令"
        outcome.merge_approved = await self._authorize(
            ticket.task_id, ticket.organ_id,
            f"合并 代码专员 的改动\n分支 {spec.branch_name}\n提交 {tip}\n文件 {'、'.join(changed)[:800]}\n{summary}\n验收 {verification}",
            rule="merge_worktree_changes",
        )
        outcome.success = False
        if not outcome.merge_approved:
            outcome.one_line_summary = "合并未获批准。工作区文件保持原样。"
            await self._cleanup(spec)
            return outcome
        outcome.success = await asyncio.to_thread(
            self._worktrees.merge_to_main, spec.branch_name, f"Human Agent: {ticket.task_id}",
            expected_commit=tip, expected_target=(spec.target_ref, spec.target_commit),
        )
        if outcome.success:
            reported_files = changed if ticket.expected_result == "file" else []
            outcome.artifact_paths.extend(path for path in reported_files if (self._workspace / path).is_file())
            outcome.learning_outcome = True if ticket.expected_result == "file" or outcome.verification_passed else None
            outcome.one_line_summary = f"已合并 {len(changed)} 个文件的改动。"
            await self._cleanup(spec)
        else:
            outcome.one_line_summary = "目标文件或工作区版本有变化，合并未执行。"
        return outcome

    async def _cleanup(self, spec: WorktreeSpec) -> None:
        try:
            await asyncio.to_thread(self._worktrees.cleanup_worktree, spec, delete_branch=True)
        except (OSError, WorktreeError):
            # The operator can still inspect the retained diff and task state.
            pass
