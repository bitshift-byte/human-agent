"""Stream one isolated CLI turn and evaluate its results with Git and Docker."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import socket
import stat
import string
import time
from collections.abc import Awaitable, Callable, Collection
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import TextIO
from uuid import uuid4

from human_agent.core.acceptance import empty_test_run, test_evidence
from human_agent.adapters.memory_markdown import SpecialistMemory, fit_memory_context, render_ticket_context
from human_agent.adapters.skills import preload_skill_markdown
from human_agent.contracts import (
    ModelProfileCredentials, OrganRuntimeConfig, OrganTicket, SubAgentRunOutput, TaskContextPack, TaskTextFilter, WorktreeSpec,
    display_command_summary, display_tool_path, sanitize_deliverable_text, select_specialist_prose, visible_task_text,
)
from human_agent.core.dynamic_organs import CliExecutionPolicy, validate_cli_runtime_config
from human_agent.ports import SkillRegistryPort, WorktreeError, WorktreeManagerPort, WorktreeRegistryPort

from ..builtin_tools import render_pinned_references
from ..worktree_artifacts import save_worktree_patch
from ..command_sandbox import (
    CommandArtifact, ExternalReadTarget, WorkspaceBoundaryError, WorkspaceFiles, execute_workspace_command,
    resolve_external_read_target,
)
from .driver import SESSION_ID, CliDriver, CliInvocation, CliSettings, ConfiguredDriver, StreamEvent
from .sandbox import NativeCliSandbox, checkout_protected_paths, normalize_scope_paths

_KEY_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
_HEX_LOWER = frozenset("0123456789abcdef")
_MAX_LOG_BYTES = 24 * 1024 * 1024


def _is_valid_key(value: str) -> bool:
    return 1 <= len(value) <= 96 and all(ch in _KEY_CHARS for ch in value)


def _is_session_directory_name(name: str) -> bool:
    return len(name) == 32 and name.startswith("session-") and all(ch in _HEX_LOWER for ch in name[8:])


def _extract_needs_input_question(text: str) -> str | None:
    prefix = "HA_NEEDS_INPUT:"
    lines = text.split("\n")
    for idx, line in enumerate(lines):
        if line.startswith(prefix):
            rest = line[len(prefix):]
            if rest:
                return rest.lstrip()
            for next_line in lines[idx + 1:]:
                stripped = next_line.lstrip()
                if stripped:
                    return stripped
    return None
_MAX_DRAFT_CHARS = 32_000
_MERGE = "merge_worktree_changes"
_INIT_BASELINE = "init_git_baseline"
_EXTRA_VERIFY = "organ_extra_tool_approval"
_ISOLATION_UNAVAILABLE = "本机 CLI 隔离不可用。请在支持 macOS sandbox-exec 的环境运行。"
_TOOL_TITLES = {
    "action": "使用工具", "command": "执行命令", "read": "读取文件", "search": "搜索内容",
    "web": "读取网页", "write": "更新文件",
}


@dataclass(frozen=True, slots=True)
class _RunPolicy:
    settings: CliSettings
    execution: CliExecutionPolicy
    timeout: float


def _clean_line(text: str, limit: int = 280) -> str:
    return " ".join("".join(ch for ch in text if ch.isprintable() or ch.isspace()).split())[:limit]


def _open_log(path: Path) -> TextIO:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace")


def _note_stamp(path: Path | None) -> tuple[int, int, int, int] | None:
    if path is not None:
        with suppress(OSError):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0:
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    return None


def _resume_directory(root: Path, fingerprint: str, session_id: str | None) -> Path | None:
    if not session_id:
        return None
    try:
        fd = os.open(root / "resume.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            receipt = json.loads(stream.read(2048))
    except (OSError, ValueError):
        return None
    if not isinstance(receipt, dict) or (receipt.get("fingerprint"), receipt.get("session_id")) != (fingerprint, session_id):
        return None
    name = receipt.get("state")
    if not isinstance(name, str) or not _is_session_directory_name(name):
        return None
    state = root / name
    return state if state.is_dir() and not state.is_symlink() else None


def _session_fingerprint(
    ticket: OrganTicket, settings: CliSettings, skill: str, seed: Collection[str], read_only: bool,
) -> str:
    assert ticket.organ_config is not None
    metadata = [
        ticket.organ_id, ticket.session_id, settings.base_url, settings.model, read_only,
        ticket.scope_paths, ticket.collab_board_path, ticket.notes_path, asdict(ticket.organ_config), skill, list(seed),
    ]
    return sha256(json.dumps(metadata, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _display_detail(event: StreamEvent, cwd: Path) -> str:
    if event.tool == "command" and isinstance(event.detail, str):
        return display_command_summary(event.detail)
    if event.tool not in {"read", "write"}:
        return ""
    targets = (event.detail,) if isinstance(event.detail, str) else event.detail
    paths: list[str] = []
    for target in targets:
        if (path := display_tool_path(target, cwd)) and path not in paths:
            if len("、".join([*paths, path])) > 120:
                break
            paths.append(path)
    return "、".join(paths)


async def _stop_group(process: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=0.5)
    except TimeoutError:
        pass
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        async def discard(stream: asyncio.StreamReader | None) -> None:
            if stream is not None:
                while await stream.read(65536):
                    pass

        try:
            async with asyncio.timeout(0.5):
                await asyncio.gather(process.wait(), discard(process.stdout), discard(process.stderr))
        except TimeoutError:
            # asyncio exposes no public close for process-owned pipe transports.
            process._transport.close()


class CliSubAgentRuntime:
    def __init__(
        self, workspace: Path, logs_dir: Path, driver: CliDriver, worktrees: WorktreeManagerPort, *,
        sandbox: NativeCliSandbox,
        on_progress: Callable[[str, str, str], None] | None = None,
        on_tool_action: Callable[..., Awaitable[bool]] | None = None,
        on_artifacts: Callable[[str, list[str]], None] | None = None,
        on_stream: Callable[[str, str, dict], None] | None = None,
        verify: Callable[[WorkspaceFiles, str], tuple[str, CommandArtifact]] = execute_workspace_command,
        protected_paths: Collection[Path] = (),
        timeout: float = 600,
        resolve_model_profile: Callable[[str], ModelProfileCredentials] | None = None,
        specialist_memory: SpecialistMemory | None = None,
        skill_registry: SkillRegistryPort | None = None,
        worktree_registry: WorktreeRegistryPort | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.logs_dir = logs_dir.resolve()
        self.driver = driver
        self.worktrees = worktrees
        self.sandbox = sandbox
        self.on_progress = on_progress
        self.on_tool_action = on_tool_action
        self.on_artifacts = on_artifacts
        self.on_stream = on_stream
        self.verify = verify
        self.protected_paths = tuple(protected_paths)
        self.timeout = timeout
        self.resolve_model_profile = resolve_model_profile
        self.specialist_memory = specialist_memory
        self.skill_registry = skill_registry
        self.worktree_registry = worktree_registry
        self._running: set[str] = set()

    def availability(self) -> tuple[bool, str]:
        if not self.sandbox.is_available():
            return False, _ISOLATION_UNAVAILABLE
        return self.driver.is_available()

    def can_configure(self) -> bool:
        if isinstance(self.driver, ConfiguredDriver):
            return self.sandbox.is_available() and self.driver.can_launch()
        return self.availability()[0]

    def configured_availability(self, config: OrganRuntimeConfig) -> tuple[bool, str]:
        if not self.sandbox.is_available():
            return False, _ISOLATION_UNAVAILABLE
        try:
            return self._settings_availability(self._policy(config).settings)
        except ValueError as exc:
            return False, str(exc)

    def _settings_availability(self, settings: CliSettings) -> tuple[bool, str]:
        if isinstance(self.driver, ConfiguredDriver):
            return self.driver.is_available(settings)
        return self.driver.is_available()

    def _policy(self, config: OrganRuntimeConfig | None) -> _RunPolicy:
        settings = self.driver.settings
        if config is None:
            return _RunPolicy(settings, CliExecutionPolicy(), self.timeout)
        execution = validate_cli_runtime_config(self.driver.cli_name, config)
        if config.model.provider_profile:
            if not self.resolve_model_profile:
                raise ValueError("请在系统设置中为专员配置可用的模型档位。")
            try:
                profile = self.resolve_model_profile(config.model.provider_profile)
            except (KeyError, OSError, ValueError):
                raise ValueError("无法读取该专员的模型档位，请检查系统模型设置。") from None
            settings = replace(settings, model=profile.model, base_url=profile.base_url.rstrip("/"), token=profile.api_key)
            settings.gateway_port
        if model := config.execution.cli_model or config.model.model:
            settings = replace(settings, model=model)
        timeout = config.execution.timeout_sec
        if config.skills.mode != "none" and config.skills.preload_skills and self.skill_registry is None:
            raise ValueError("未配置专员技能库，无法预装指定技能。")
        return _RunPolicy(settings, execution, self.timeout if timeout is None else timeout)

    def _progress(self, ticket: OrganTicket, text: str) -> None:
        if self.on_progress:
            self.on_progress(ticket.task_id, ticket.organ_id, text)

    def _stream_entry(self, ticket: OrganTicket, entry: dict) -> None:
        if self.on_stream:
            self.on_stream(ticket.task_id, ticket.organ_id, entry)

    async def run_task(
        self, *, task_id: str, organ_id: str, system_skill_md: str, instruction: str,
        toolset_kind: str = "engineering", source_needed: str | None = None,
        expected_result: str = "inspect", user_request: str = "",
        workspace_override: str | None = None, force_read_only: bool = False,
        context_pack: TaskContextPack | None = None,
        organ_config: OrganRuntimeConfig | None = None,
    ) -> SubAgentRunOutput:
        ticket = OrganTicket(
            task_id, organ_id, instruction, expected_result=expected_result,
            user_request=user_request, source_needed=source_needed, read_only=force_read_only,
            context_pack=context_pack, organ_config=organ_config,
        )
        return await self.run_ticket(ticket, system_skill_md)

    async def run_ticket(self, ticket: OrganTicket, system_skill_md: str = "") -> SubAgentRunOutput:
        start = time.monotonic()
        result = SubAgentRunOutput(False, "", exit_code=-1)
        if not self.sandbox.is_available():
            result.one_line_summary = _ISOLATION_UNAVAILABLE
            return result
        key = ticket.worktree_key or ticket.task_id
        if not _is_valid_key(ticket.task_id) or not _is_valid_key(key) or key in self._running:
            result.one_line_summary = "任务标识无效，或该工作树仍有执行中的任务。"
            return result
        if ticket.cli_session_id and not SESSION_ID.fullmatch(ticket.cli_session_id):
            result.one_line_summary = "CLI 会话标识无效，无法继续该任务。"
            return result
        self._running.add(key)
        try:
            policy = self._policy(ticket.organ_config)
            if ticket.verify_command and policy.execution.verify_denied:
                result.one_line_summary = "本专员没有执行验收命令的权限。"
                result.verification_passed = False
                return result
            available, reason = self._settings_availability(policy.settings)
            if not available:
                result.one_line_summary = reason
                return result
            ticket = replace(ticket, scope_paths=list(normalize_scope_paths(ticket.scope_paths)))
            await self._run(ticket, system_skill_md, key, policy, result)
        except (OSError, ValueError, WorktreeError, WorkspaceBoundaryError) as exc:
            result.one_line_summary = f"{self.driver.cli_name}执行未完成。{_clean_line(str(exc))}"
        finally:
            self._running.remove(key)
            result.duration_ms = int((time.monotonic() - start) * 1000)
        return result

    async def _run(self, ticket: OrganTicket, skill: str, key: str, policy: _RunPolicy, result: SubAgentRunOutput) -> None:
        spec = ticket.worktree
        read_only = (ticket.read_only or (spec is not None and spec.read_only)
                     or ticket.expected_result not in ("code_change", "file", "engineering"))
        target_ws = Path(ticket.execution_scope.workspace_root).resolve(strict=False) if ticket.execution_scope else self.workspace
        target_trees = (
            self.worktree_registry.for_workspace(target_ws)
            if self.worktree_registry is not None and ticket.execution_scope is not None
            else self.worktrees
        )
        external: ExternalReadTarget | None = None
        if spec is None and ticket.execution_scope is None:
            external = resolve_external_read_target(
                workspace=self.workspace, protected_paths=self.protected_paths,
                user_request=ticket.user_request, source_needed=ticket.source_needed,
            )
            if external is not None:
                if external.status == "forbidden":
                    result.spinal_violation = True
                    result.one_line_summary = external.reason
                    return
                if external.status in {"missing", "ambiguous"}:
                    result.needs_input = True
                    result.one_line_summary = external.reason
                    return
                if not read_only:
                    result.needs_input = True
                    result.one_line_summary = (
                        f"外部路径 {external.display_path} 目前仅支持审批后的只读排查，不支持跨工作区直接修改。"
                        "如需修改，请将工作区切换到该目录后再执行。"
                    )
                    return
                if self.on_tool_action is None or not await self.on_tool_action(
                    ticket.task_id, ticket.organ_id, f"只读访问工作区外路径 {external.display_path}",
                    rule="external_directory_read",
                ):
                    result.approval_denied = True
                    result.one_line_summary = f"未批准只读访问外部路径 {external.display_path}。"
                    return
        scoped_ro_external = (
            ticket.execution_scope is not None
            and ticket.execution_scope.is_external_workspace
            and not ticket.execution_scope.allow_workspace_writes
        )
        external_read = (external is not None and external.status == "ok") or scoped_ro_external
        if spec is None and not external_read:
            has_baseline = await asyncio.to_thread(target_trees.has_baseline)
            if not has_baseline and not read_only:
                proposal = await asyncio.to_thread(target_trees.inspect_baseline_bootstrap)
                if proposal is not None:
                    if self.on_tool_action is None:
                        result.one_line_summary = "写任务需要 Git 仓库根目录。请指定已有提交的仓库，或先初始化并提交基线。"
                        return
                    if not await self.on_tool_action(
                        ticket.task_id, ticket.organ_id, proposal, rule=_INIT_BASELINE,
                    ):
                        result.baseline_approved = False
                        result.one_line_summary = "未批准初始化 Git 基线，任务未修改当前目录。"
                        return
                    await asyncio.to_thread(target_trees.bootstrap_baseline)
                    self._progress(ticket, "已建立 Git 初始基线，正在创建隔离工作树")
                has_baseline = True
            if has_baseline:
                spec = await asyncio.to_thread(
                    target_trees.create_worktree, key, ticket.worktree_branch or f"ha/{key}/task",
                    ticket.worktree_base_ref, read_only,
                )
        result.worktree = spec
        result.branch_name = spec.branch_name if spec else None
        self.logs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        state = self.logs_dir / ".cli-state" / self.driver.cli_name / key
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not state.resolve().is_relative_to(self.logs_dir):
            raise ValueError("任务会话目录无效。")
        log_path = self.logs_dir / f"{ticket.task_id}_cli.jsonl"
        ext_display: str | None = None
        if external_read:
            if external is not None and external.root is not None:
                snapshot = WorkspaceFiles(
                    external.root, self.protected_paths, allowed_files=external.allowed_files,
                ).snapshot()
                ext_display = external.display_path
            else:
                assert ticket.execution_scope is not None
                allowed = tuple(Path(p) for p in ticket.execution_scope.allowed_files) if ticket.execution_scope.allowed_files else None
                snapshot = WorkspaceFiles(target_ws, self.protected_paths, allowed_files=allowed).snapshot()
                ext_display = ticket.execution_scope.source_display_path or ticket.execution_scope.workspace_root
        else:
            snapshot = nullcontext(Path(spec.worktree_path)) if spec else WorkspaceFiles(
                target_ws, checkout_protected_paths(target_ws, target_ws, self.protected_paths),
            ).snapshot()
        try:
            with snapshot as cwd, _open_log(log_path) as log:
                result.trace_file_path = str(log_path)
                await self._run_in_checkout(
                    ticket, skill, spec, cwd, state, log, result, read_only, policy,
                    external_display_path=ext_display,
                )
        finally:
            if (spec and spec.read_only and not ticket.defer_merge_approval
                    and not (ticket.root_task_id or result.needs_input)):
                await self._cleanup(spec)

    async def _run_in_checkout(
        self, ticket: OrganTicket, skill: str, spec: WorktreeSpec | None, cwd: Path,
        state: Path, log: TextIO, result: SubAgentRunOutput, read_only: bool, policy: _RunPolicy,
        *, external_display_path: str | None = None,
    ) -> None:
        cwd = cwd.resolve()
        protected = checkout_protected_paths(self.workspace, cwd, self.protected_paths)
        config = ticket.organ_config
        resume_root = state
        fingerprint = None
        prompt_context = None
        if config is not None:
            seed = await asyncio.to_thread(
                self._configured_prompt_context, replace(ticket, context_pack=None), cwd, protected,
            )
            fingerprint = _session_fingerprint(ticket, policy.settings, skill, seed, read_only)
            resumed = _resume_directory(resume_root, fingerprint, ticket.cli_session_id)
            if resumed is None:
                state = ConfiguredDriver.state_directory(resume_root, f"session-{secrets.token_hex(12)}")
                ticket = replace(ticket, cli_session_id=None, previous_attempt_summary="")
            else:
                state = resumed
            prompt_context = seed
            if ticket.context_pack is not None and not ticket.cli_session_id:
                prompt_context = await asyncio.to_thread(self._configured_prompt_context, ticket, cwd, protected)
        (state / "hook_denials.jsonl").unlink(missing_ok=True)
        prompt_transport = getattr(self.driver, "prompt_transport", None) if config is not None else None
        prompt_file = state / "request.txt" if prompt_transport == "file" else None
        invocation = CliInvocation(
            cwd, state, self._prompt(
                ticket, skill, read_only, prompt_context=prompt_context,
                external_display_path=external_display_path,
            ), read_only, ticket.cli_session_id,
            Path(ticket.collab_board_path).resolve() if ticket.collab_board_path else None,
            notes_path=Path(ticket.notes_path) if ticket.notes_path else None,
            settings=policy.settings, max_steps=config.execution.max_steps if config else None,
            reasoning_effort=config.model.reasoning_effort if config else None,
            temperature=config.model.temperature if config else None,
            extra_args=policy.execution.extra_args, denied_actions=policy.execution.denied_actions,
            scope_paths=tuple(ticket.scope_paths), protected_paths=protected,
            prompt_on_stdin=prompt_transport == "stdin", prompt_file=prompt_file,
        )
        try:
            if prompt_file is not None:
                ConfiguredDriver.save_private_file(prompt_file, invocation.prompt)
            async with asyncio.timeout(policy.timeout):
                async with self._launch(invocation, log) as (command, env):
                    finished, cli_failed, text = await self._stream(
                        command, env, cwd, ticket, log, result, invocation.max_steps,
                        stdin_text=invocation.prompt if invocation.prompt_on_stdin else None,
                    )
        except TimeoutError:
            result.runtime_failure = "runtime_error"
            result.one_line_summary = "CLI 执行超时，已终止。"
            return
        finally:
            if prompt_file is not None:
                prompt_file.unlink(missing_ok=True)
        if (state / "hook_denials.jsonl").exists():
            self._progress(ticket, "已拦截高危工具操作")
            result.spinal_violation = True
            result.one_line_summary = "脊髓规则已拦截高危工具操作。请调整工单后重试。"
            return
        if not finished or cli_failed or result.exit_code:
            result.runtime_failure = "runtime_error"
            if not result.one_line_summary:
                result.one_line_summary = f"{self.driver.cli_name}未完成本次工单。请检查模型网关、CLI 凭证和运行日志。"
            return
        if fingerprint is not None and result.cli_session_id:
            ConfiguredDriver.save_settings(resume_root / "resume.json", {
                "fingerprint": fingerprint, "session_id": result.cli_session_id, "state": state.name,
            })
        if (question := _extract_needs_input_question(text)) is not None:
            result.needs_input = True
            result.one_line_summary = _clean_line(question) or "请提供完成任务所需的材料。"
            return
        if spec and not read_only:
            result.commit_sha, result.changed_files, diff_summary = await asyncio.to_thread(
                self.worktrees.inspect_changes, spec, scope_paths=ticket.scope_paths,
            )
        else:
            diff_summary = ""
        if ticket.verify_command:
            gate = {"rule": _EXTRA_VERIFY} if policy.execution.verify_requires_approval else {}
            approved = not policy.execution.verify_requires_approval
            if self.on_tool_action:
                approved = await self.on_tool_action(ticket.task_id, ticket.organ_id, ticket.verify_command, **gate)
            if not approved:
                result.approval_denied = True
                result.verification_passed = False
                result.one_line_summary = "验收命令未获批准，任务改动已保留。"
                return
            self._progress(ticket, "正在隔离容器中执行验收")
            verify_id = f"verify_{ticket.task_id}"
            self._stream_entry(ticket, {
                "kind": "tool_start", "id": verify_id, "tool": "verify",
                "title": "隔离验收", "detail": display_command_summary(ticket.verify_command), "status": "running",
            })
            output, evidence = await asyncio.to_thread(
                self._verify_snapshot, cwd, (result.commit_sha or spec.base_ref) if spec else None, ticket.verify_command,
            )
            self._log(log, "verification", output)
            result.verification_exit_code = evidence["exit_code"]
            result.verification_passed = evidence["executed"] and evidence["exit_code"] == 0 and not empty_test_run(output) and (
                ticket.routing.get("delivery",{}).get("contract",{}).get("mode")!="enforce"
                or ticket.expected_result=="file" or test_evidence(ticket.verify_command,output))
            self._stream_entry(ticket, {
                "kind": "tool_end", "id": verify_id, "tool": "verify",
                "title": "隔离验收", "detail": f"退出码 {evidence['exit_code']}",
                "status": "done" if result.verification_passed else "error",
            })
            result.verification_message = _clean_line(output, 320)
            if not result.verification_passed:
                message = _clean_line(output, 180) if not evidence["executed"] else f"验收未通过（退出码 {evidence['exit_code']}）。"
                result.one_line_summary = message
                return
        if not spec or read_only:
            result.success = result.verification_passed is True or bool(text)
            result.one_line_summary = (
                "验收通过（退出码 0）。" if result.verification_passed else
                _clean_line(text) or "CLI 未返回检查结果。"
            )
        elif result.changed_files:
            await self._complete_write(ticket, spec, diff_summary, result)
        else:
            result.one_line_summary = "未检测到可验收的文件变更。"
        if result.success and text and ticket.expected_result not in {"command", "tests", "verify"}:
            result.deliverable_text = sanitize_deliverable_text(text)
            result.structured_findings = result.deliverable_text[:800]

    def _verify_snapshot(self, cwd: Path, commit: str | None, command: str) -> tuple[str, CommandArtifact]:
        snapshot = self.worktrees.snapshot_commit(commit) if commit else nullcontext(cwd)
        with snapshot as verified:
            protected = checkout_protected_paths(self.workspace, verified, self.protected_paths)
            return self.verify(WorkspaceFiles(verified, protected), command)

    async def _complete_write(
        self, ticket: OrganTicket, spec: WorktreeSpec, diff_summary: str, result: SubAgentRunOutput,
    ) -> None:
        result.one_line_summary = f"已修改 {len(result.changed_files)} 个文件。"
        if ticket.defer_merge_approval:
            result.success = True
            return
        result.commit_sha, result.changed_files, diff_summary = await asyncio.to_thread(
            self.worktrees.summarize, spec, spec.target_commit, head_ref=result.commit_sha,
        )
        artifact = await asyncio.to_thread(
            save_worktree_patch, self.worktrees, self.workspace, self.logs_dir, ticket.task_id, spec, spec.target_commit,
            result.commit_sha,
        )
        if artifact:
            result.artifact_paths.append(artifact)
            if self.on_artifacts:
                self.on_artifacts(ticket.task_id, result.artifact_paths)
        if (ticket.routing.get("delivery",{}).get("contract",{}).get("mode")=="enforce"
                and ticket.expected_result!="file" and result.verification_passed is not True):
            result.success=False
            result.needs_input=True
            result.one_line_summary="请提供测试命令。补丁已保留，尚未合并。"
            return
        test_status = f"退出码 {result.verification_exit_code}" if ticket.verify_command else "未指定验收命令"
        summary = (
            f"合并 {ticket.organ_id} 的改动\n分支 {spec.branch_name}\n提交 {result.commit_sha}\n"
            f"文件 {'、'.join(result.changed_files)[:800]}\n{diff_summary}\n验收 {test_status}"
        )
        result.merge_approved = bool(self.on_tool_action and await self.on_tool_action(
            ticket.task_id, ticket.organ_id, summary, rule=_MERGE,
        ))
        if not result.merge_approved:
            result.success = False
            result.one_line_summary = f"合并未获批准。改动保留在 {spec.branch_name}。"
            return
        result.success = await asyncio.to_thread(
            self.worktrees.merge_to_main, spec.branch_name, f"Human Agent: {ticket.task_id}",
            expected_commit=result.commit_sha, expected_target=(spec.target_ref, spec.target_commit),
        )
        if result.success:
            result.one_line_summary = f"已合并 {len(result.changed_files)} 个文件的改动。"
            await self._cleanup(spec)
        else:
            result.one_line_summary = f"目标分支或工作区有变动，合并未执行。改动保留在 {spec.branch_name}。"

    async def _cleanup(self, spec: WorktreeSpec) -> None:
        try:
            await asyncio.to_thread(self.worktrees.cleanup_worktree, spec, delete_branch=True)
        except (OSError, WorktreeError):
            # Local inspection can keep a worktree busy. Its branch is still recoverable.
            return

    @asynccontextmanager
    async def _launch(self, invocation: CliInvocation, log: TextIO):
        settings = invocation.settings or self.driver.settings
        env = self.driver.prepare(invocation)
        build_service = getattr(self.driver, "build_service", None)
        if build_service is None:
            yield self.sandbox.build_launch(self.driver.build_command(invocation), invocation, settings, env)
            return
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        invocation = replace(invocation, service_port=port)
        env["OPENCODE_SERVER_PASSWORD"] = secrets.token_urlsafe(24)
        command, service_env = self.sandbox.build_launch(build_service(port), invocation, settings, env)
        service = await asyncio.create_subprocess_exec(
            *command, cwd=invocation.cwd, env=service_env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
        assert service.stdout is not None
        reader = None
        try:
            try:
                async with asyncio.timeout(20):
                    while line := await service.stdout.readline():
                        decoded = line.decode("utf-8", "replace").rstrip()
                        self._log(log, "service", decoded)
                        if decoded == f"server listening on http://127.0.0.1:{port}":
                            break
                    else:
                        raise ValueError("OpenCode 隔离服务无法启动。请检查运行日志。")
            except TimeoutError as exc:
                raise ValueError("OpenCode 隔离服务启动超时。") from exc

            async def read_service() -> None:
                while line := await service.stdout.readline():
                    self._log(log, "service", line.decode("utf-8", "replace").rstrip())

            reader = asyncio.create_task(read_service())
            yield self.sandbox.build_launch(self.driver.build_command(invocation), invocation, settings, env)
        finally:
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            await _stop_group(service)

    async def _stream(
        self, args: list[str], env: dict[str, str], cwd: Path,
        ticket: OrganTicket, log: TextIO, result: SubAgentRunOutput, max_steps: int | None,
        *, stdin_text: str | None = None,
    ) -> tuple[bool, bool, str]:
        notes = Path(ticket.notes_path) if ticket.notes_path else None
        observed_note = _note_stamp(notes)
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=2 * 1024 * 1024,
        )
        finished, failed, output_size = False, False, 0
        active_tools: dict[tuple[bool, str], dict[str, str]] = {}
        seen_tool_ids: set[str] = set()
        tool_calls = model_steps = 0
        tool_seq = 0
        text_filter = TaskTextFilter()
        draft_length = 0
        completed_text = ""
        narration_parts: list[str] = []
        last_noted_text = ""
        note_paths = (str(notes), os.path.relpath(notes, cwd)) if notes else ()
        note_tools: dict[tuple[bool, str], str] = {}
        before_handoff = ""

        def targets_note(event: StreamEvent) -> bool:
            if not note_paths or event.tool not in {"command", "write"}:
                return False
            details = (event.detail,) if isinstance(event.detail, str) else event.detail
            return any(path in detail.replace("\\ ", " ") for detail in details for path in note_paths)

        def reset_draft() -> None:
            nonlocal draft_length
            text_filter.reset()
            if draft_length:
                self._stream_entry(ticket, {"kind": "text_delta", "delta": "", "reset": True})
                draft_length = 0

        def emit_tool(event: StreamEvent) -> None:
            nonlocal tool_seq, before_handoff, observed_note
            kind = event.tool if event.tool in _TOOL_TITLES else "action"
            key = (event.tool_id is not None, event.tool_id or kind)
            current = active_tools.pop(key, None) if event.tool_done else active_tools.get(key)
            if current and not event.tool_done:
                return
            if event.tool_done:
                handoff_text = note_tools.pop(key, None)
                if handoff_text is not None or targets_note(event):
                    current_note = _note_stamp(notes)
                    if not event.tool_error and current_note is not None and current_note != observed_note:
                        before_handoff = completed_text if handoff_text is None else handoff_text
                    observed_note = current_note
            elif targets_note(event):
                note_tools[key] = completed_text
            detail = _display_detail(event, cwd)
            if current is None:
                tool_seq += 1
                current = {"id": f"{ticket.task_id}_cli_tool_{tool_seq}", "tool": kind,
                           "title": _TOOL_TITLES[kind], "detail": detail}
            elif detail:
                current["detail"] = detail
            if not event.tool_done:
                active_tools[key] = current
            status = "running" if not event.tool_done else "error" if event.tool_error else "done"
            self._stream_entry(ticket, {
                **current, "kind": "tool_end" if event.tool_done else "tool_start", "status": status,
            })
            title = current["title"]
            progress = f"正在{title}" if status == "running" else f"{title}{'失败' if status == 'error' else '完成'}"
            self._progress(ticket, progress + (f" · {current['detail']}" if current["detail"] else ""))

        def check_budget(event: StreamEvent) -> None:
            nonlocal model_steps, tool_calls
            if event.step_limit_reached:
                raise ValueError("CLI 执行达到配置的步数上限，已终止。")
            if max_steps is None:
                return
            if event.step:
                model_steps += 1
            if event.tool:
                if event.tool_id is not None:
                    tool_calls += event.tool_id not in seen_tool_ids
                    seen_tool_ids.add(event.tool_id)
                else:
                    kind = event.tool if event.tool in _TOOL_TITLES else "action"
                    tool_calls += (False, kind) not in active_tools
            if max(tool_calls, model_steps) > max_steps:
                raise ValueError("CLI 执行超过配置的步数上限，已终止。")

        def handle(event: StreamEvent) -> None:
            nonlocal finished, failed, draft_length, completed_text, last_noted_text
            check_budget(event)
            finished |= event.finished
            failed |= event.failed
            if event.session_id and SESSION_ID.fullmatch(event.session_id):
                result.cli_session_id = event.session_id
            if event.text_reset:
                narration_parts.clear()
                reset_draft()
            if event.text_delta:
                delta = text_filter.feed(event.text_delta)[:_MAX_DRAFT_CHARS - draft_length]
                if delta:
                    narration_parts.append(delta)
                    self._stream_entry(ticket, {"kind": "text_delta", "delta": delta})
                    draft_length += len(delta)
            if event.text and not event.failed and (visible := visible_task_text(event.text)):
                if visible != completed_text or not draft_length:
                    draft = visible[:_MAX_DRAFT_CHARS]
                    self._stream_entry(ticket, {"kind": "text_delta", "delta": draft, "reset": True})
                    draft_length = len(draft)
                completed_text = visible
                text_filter.reset()
            if event.tool:
                if not event.tool_done:
                    candidate = "".join(narration_parts).strip() or (
                        completed_text if completed_text and completed_text != last_noted_text else ""
                    )
                    narration_parts.clear()
                    if candidate:
                        clean = sanitize_deliverable_text(candidate, limit=1200)
                        if clean and clean != last_noted_text:
                            last_noted_text = clean
                            self._stream_entry(ticket, {
                                "kind": "note",
                                "id": f"note_{uuid4().hex[:12]}",
                                "text": clean,
                            })
                result.steps_taken += 1
                emit_tool(event)
            elif event.progress:
                result.steps_taken += 1
                self._progress(ticket, event.progress)

        async def drain(stream: asyncio.StreamReader, label: str) -> None:
            nonlocal output_size
            while raw := await stream.readline():
                output_size += len(raw)
                if output_size > _MAX_LOG_BYTES:
                    raise ValueError("CLI 输出达到看门狗上限，已终止执行。")
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                self._log(log, label, line)
                if label != "stdout":
                    continue
                events = self.driver.parse_stream_line(line)
                if isinstance(events, StreamEvent):
                    handle(events)
                elif events:
                    for event in events:
                        handle(event)

        assert proc.stdout is not None and proc.stderr is not None
        self._progress(ticket, f"已启动 {self.driver.cli_name} 隔离进程")
        readers = [asyncio.create_task(drain(proc.stdout, "stdout")), asyncio.create_task(drain(proc.stderr, "stderr"))]
        async def write_prompt() -> None:
            assert proc.stdin is not None and stdin_text is not None
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                proc.stdin.close()

        if stdin_text is not None:
            readers.append(asyncio.create_task(write_prompt()))
        try:
            await asyncio.gather(*readers)
            await proc.wait()
        except asyncio.CancelledError:
            reset_draft()
            raise
        except ValueError as exc:
            result.one_line_summary = _clean_line(str(exc))
        finally:
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            await _stop_group(proc)
            result.exit_code = proc.returncode if proc.returncode is not None else -1
            for tool in active_tools.values():
                self._stream_entry(ticket, {**tool, "kind": "tool_end", "status": "error"})
        final_prose = sanitize_deliverable_text(select_specialist_prose(
            completed_text, before_handoff=before_handoff,
        ), limit=None)
        if finished and not failed and not result.one_line_summary and result.exit_code == 0 and final_prose:
            self._stream_entry(ticket, {"kind": "message", "text": final_prose})
        else:
            reset_draft()
        return finished, failed or bool(result.one_line_summary), final_prose

    @staticmethod
    def _log(log: TextIO, stream: str, line: str) -> None:
        log.write(json.dumps({"stream": stream, "line": line}, ensure_ascii=False) + "\n")
        log.flush()

    def _configured_prompt_context(
        self, ticket: OrganTicket, cwd: Path, protected_paths: Collection[Path],
    ) -> list[str]:
        config = ticket.organ_config
        assert config is not None
        context_pack = None if ticket.cli_session_id else ticket.context_pack
        if self.specialist_memory:
            memory = self.specialist_memory.prepare(ticket.organ_id, ticket.instruction, config.memory, context_pack)
        else:
            memory = fit_memory_context(
                [render_ticket_context(context_pack, ticket.instruction, config.memory)], config.memory.context_token_budget,
            )
        sections = [memory]
        binding = config.skills
        if self.skill_registry and binding.mode != "none" and binding.preload_skills:
            sections.append(preload_skill_markdown(
                self.skill_registry, binding.preload_skills,
                allowed_skill_ids=binding.allowed_skills if binding.mode == "scoped" else None,
                char_budget=binding.preload_char_budget,
            ))
        policy = config.execution
        sections.append(render_pinned_references(cwd, policy.pinned_reference_files, protected_paths))
        if policy.output_style_hint:
            sections.append(f"输出格式要求\n{policy.output_style_hint[:4096]}")
        return sections

    @staticmethod
    def _prompt(
        ticket: OrganTicket, skill: str, read_only: bool, *, prompt_context: Collection[str] | None = None,
        external_display_path: str | None = None,
    ) -> str:
        opening = (
            f"当前目录（.）是已获批只读挂载的外部路径快照：{external_display_path}。请直接用相对路径检查，不要修改任何文件。"
            if external_display_path
            else "在当前目录的隔离工作树内完成工单。使用工具实际执行。Git 提交和合并由调度器处理，请直接编辑文件后结束。"
        )
        boundary_lines = [
            f"- {opening}",
            "- 禁止推送、切换分支、修改 Git 设置或向外部发送资料。",
            "- 缺少必需材料时，最后一条回复以 `HA_NEEDS_INPUT:` 开头，紧接具体需要的材料。",
            "- 只读检查，严禁写入或修改文件。" if read_only else "- 仅修改工单需要的文件，不改动无关代码，结束时给出简洁结果。",
        ]
        sections = [
            "## 执行边界\n" + "\n".join(boundary_lines),
            skill[:3000],
            f"## 工单\n{ticket.instruction}",
        ]
        if ticket.cli_session_id and ticket.previous_attempt_summary:
            sections.append(f"## 上次执行回执\n{ticket.previous_attempt_summary}")
        if prompt_context is not None:
            sections.extend(prompt_context)
        elif ticket.context_pack is not None and not ticket.cli_session_id:
            sections.append(ticket.context_pack.render(ticket.instruction))

        constraints: list[str] = []
        if ticket.source_needed:
            constraints.append(f"需要核对的资料：{ticket.source_needed}")
        if ticket.scope_paths:
            constraints.append(f"负责范围：{'、'.join(ticket.scope_paths)}")
        if any(packet.failure_summary for packet in ticket.handoff_packets):
            constraints.append("这是验收失败后的修复步骤：先按失败提示定位根因，再修正此前的改动。")
        if ticket.verify_command:
            constraints.append("验收命令由调度器放到隔离容器运行。请完成本步骤的工作与本地自检后直接汇报。")
        if constraints:
            sections.append("## 本次工单约束\n" + "\n".join(f"- {item}" for item in constraints))

        if ticket.collab_board_path and ticket.notes_path:
            sections.append(f"## 协作看板（只读）\n{ticket.collab_board_path}")
            sections.append(
                f"## 交接备忘\n可在此文件留下简短交接备忘：{ticket.notes_path}\n"
                "如需留下交接备忘，请先写完备忘，再在最后一条回复中给出完整的最终结果，"
                "不要只回复‘见上文’或‘已写入备忘’；不要向用户提及内部协作路径或 notes/*.txt。"
            )
        elif ticket.collab_board_path:
            sections.append(f"## 协作看板（只读）\n{ticket.collab_board_path}")
            sections.append(
                "你是本次编排的最终步骤：读取协作看板整合前序结果后，直接输出完整、可交付的最终结论，"
                "无需写交接备忘，也不要向用户提及内部协作路径。"
            )
        elif ticket.notes_path:
            sections.append(f"## 交接备忘\n可在此文件留下简短交接备忘：{ticket.notes_path}")
        for handoff in ticket.handoff_packets:
            sections.append(
                f"## 步骤 {handoff.from_step_id} 交接\n{handoff.one_line_summary[:260]}\n"
                f"文件 {'、'.join(handoff.changed_files)[:500]}\n"
                f"产物位置 {'、'.join(handoff.artifact_paths)[:440]}\n"
                f"失败提示 {handoff.failure_summary[:260]}"
            )
        return "\n\n".join(section for section in sections if section)
