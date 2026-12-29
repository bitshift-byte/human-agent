"""Run built-in coding tickets against pinned worktrees and submit reviewed diffs."""

from __future__ import annotations

import asyncio
import inspect
import json
import string
from collections.abc import Awaitable, Callable, Collection
from dataclasses import replace
from pathlib import Path

from human_agent.core.acceptance import empty_test_run, test_evidence
from human_agent.contracts import ExecutionScope, OrganTicket, SubAgentRunOutput, WorktreeSpec
from human_agent.ports import SubAgentRuntime, WorktreeError, WorktreeManagerPort, WorktreeRegistryPort

from ..builtin_tools import bind_file_readback
from ..command_sandbox import (
    CommandArtifact, WorkspaceBoundaryError, WorkspaceFiles, execute_workspace_command, resolve_external_read_target,
)
from ..worktree_artifacts import save_worktree_patch
from .targets import file_references, output_paths
from .regression import RegressionSuite
from human_agent.core.acceptance import regression_checks

_KEY_CHARS = frozenset(string.ascii_letters + string.digits + "_-")


def _is_valid_key(value: str) -> bool:
    return 1 <= len(value) <= 96 and all(ch in _KEY_CHARS for ch in value)


_EXECUTABLE_SOURCE_EXTS = frozenset({
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".rb", ".php", ".sh", ".bash", ".zsh", ".swift", ".kt", ".cs",
    ".scala", ".lua",
})


def _is_pytest_repo(root: Path) -> bool:
    if any(
        (root / marker).is_file()
        for marker in ("pytest.ini", "conftest.py", "tests/conftest.py", "testing/conftest.py")
    ):
        return True
    for cfg_name, needle in (("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[pytest]"), ("tox.ini", "[pytest]")):
        cfg = root / cfg_name
        if cfg.is_file():
            try:
                text = cfg.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if needle in text or (cfg_name in ("setup.cfg", "tox.ini") and "[tool:pytest]" in text):
                return True
    return False


def _discover_test_command(worktree_path: str, changed_files: list[str]) -> str | None:
    """Deterministically discover a matching unit test command for changed Python files."""
    root = Path(worktree_path).resolve()
    py_changed = [Path(f) for f in changed_files if f.endswith(".py") and not Path(f).name.startswith(".")]
    if not py_changed:
        return None
    use_pytest = _is_pytest_repo(root)
    py_prefix = "PYTHONPATH=src:. " if (root / "src").is_dir() else ""
    seen_paths: list[Path] = []
    for rel in py_changed:
        parent = rel.parent
        stem = rel.stem
        pkg_sub = Path(*rel.parts[2:-1]) if rel.parts[:1] == ("src",) and len(rel.parts) >= 3 else Path()
        candidates = (
            parent / f"{stem}_test.py",
            parent / f"test_{stem}.py",
            Path("tests") / f"test_{stem}.py",
            Path("tests") / f"{stem}_test.py",
            Path("tests") / pkg_sub / f"test_{stem}.py",
            Path("testing") / f"test_{stem}.py",
            Path("testing") / f"{stem}_test.py",
            Path("testing") / pkg_sub / f"test_{stem}.py",
        )
        for cand in candidates:
            if (root / cand).is_file() and cand not in seen_paths:
                seen_paths.append(cand)
    if not seen_paths:
        # Check same directory for test files when a single file/package directory was edited.
        dirs = sorted({rel.parent for rel in py_changed})
        for directory in dirs:
            target_dir = root / directory
            if not target_dir.is_dir():
                continue
            matches = sorted(
                p for p in target_dir.iterdir()
                if p.is_file() and (p.name.endswith("_test.py") or p.name.startswith("test_")) and p.suffix == ".py"
            )
            for match in matches[:3]:
                rel_match = match.relative_to(root)
                if rel_match not in seen_paths:
                    seen_paths.append(rel_match)
    if seen_paths:
        if use_pytest:
            return f"{py_prefix}python3 -m pytest -q " + " ".join(p.as_posix() for p in seen_paths)
        mods = [p.with_suffix("").as_posix().replace("/", ".") for p in seen_paths]
        return f"{py_prefix}python3 -m unittest " + " ".join(mods)
    return None


class BuiltinCodeRuntime:
    def __init__(
        self, runtime: SubAgentRuntime, worktrees: WorktreeManagerPort, workspace: Path, logs: Path, *,
        authorize: Callable[..., Awaitable[bool]],
        on_artifacts: Callable[[str, list[str]], None],
        allow_project_writes: bool = True,
        regression_suite: str = "",
        logical_log_prefix: str | None = None,
        verify: Callable[..., tuple[str, CommandArtifact]] = execute_workspace_command,
        protected_paths: Collection[Path] = (),
        skill_roots: Collection[Path] = (),
        worktree_registry: WorktreeRegistryPort | None = None,
        app_root: Path | None = None,
    ) -> None:
        self._runtime = runtime
        self._worktrees = worktrees
        self._worktree_registry = worktree_registry
        self._workspace = workspace
        self._app_root = app_root.resolve(strict=False) if app_root is not None else None
        self._logs = logs
        self._authorize = authorize
        self._on_artifacts = on_artifacts
        self._verify = verify
        self._regression_suite = regression_suite
        self._verify_accepts_timeout = "timeout_s" in inspect.signature(verify).parameters
        self._protected_paths = tuple(protected_paths)
        self._skill_roots = tuple(skill_roots)
        self._allow_project_writes = allow_project_writes
        self._logical_log_prefix = logical_log_prefix
        self._running: set[str] = set()

    async def run_ticket(self, ticket: OrganTicket, system_skill_md: str = "") -> SubAgentRunOutput:
        key = ticket.worktree_key or ticket.task_id
        if not _is_valid_key(ticket.task_id) or not _is_valid_key(key) or key in self._running:
            return SubAgentRunOutput(False, "任务标识无效，或该工作树仍有执行中的任务。", exit_code=-1)
        self._running.add(key)
        try:
            return await self._run(ticket, system_skill_md, key)
        except (OSError, ValueError, WorktreeError, WorkspaceBoundaryError) as exc:
            return SubAgentRunOutput(False, f"代码任务未完成。{str(exc)[:260]}", exit_code=-1)
        finally:
            self._running.remove(key)

    def _target_for_ticket(self, ticket: OrganTicket) -> tuple[Path, WorktreeManagerPort, bool]:
        scope: ExecutionScope | None = ticket.execution_scope
        if scope is not None and scope.workspace_root:
            ws = Path(scope.workspace_root).resolve(strict=False)
            trees = self._worktree_registry.for_workspace(ws) if self._worktree_registry is not None else self._worktrees
            if self._app_root is not None:
                is_app = ws.is_relative_to(self._app_root) or self._app_root.is_relative_to(ws)
                allow_writes = scope.allow_workspace_writes and not is_app
            else:
                allow_writes = scope.allow_workspace_writes
            return ws, trees, allow_writes
        return self._workspace, self._worktrees, self._allow_project_writes

    async def _run(self, ticket: OrganTicket, skill: str, key: str) -> SubAgentRunOutput:
        spec = ticket.worktree
        target_ws, target_trees, allow_target_writes = self._target_for_ticket(ticket)
        if ticket.document_step:
            if (not ticket.plan_id or spec or ticket.require_isolated_write or ticket.stage_file
                    or ticket.expected_result not in {"inspect", "file"} or ticket.verify_command):
                raise ValueError("文档步骤的执行范围无效。")
            return await self._run_model(ticket, skill, None, writable=ticket.expected_result == "file")
        if ticket.requirements.get("regression_required") and not ticket.requirements.get("scope"):
            raise ValueError("请明确授权一个要修复的 Python 文件。")
        if ticket.stage_file:
            from human_agent.adapters.verified_delivery import active_draft
            draft = active_draft.get()
            target = ticket.requirements.get("artifact")
            if (not draft or draft.spec != ticket.requirements or not target or spec or ticket.read_only
                    or ticket.expected_result != "file" or ticket.require_isolated_write
                    or ticket.scope_paths and target not in ticket.scope_paths):
                raise ValueError("暂存授权与当前任务不匹配。")
            return await self._run_model(replace(ticket,scope_paths=[target]),skill,None,writable=True)
        requested_outputs = output_paths(ticket.user_request) if not spec else set()
        if ticket.expected_result == "inspect" and requested_outputs and not ticket.defer_merge_approval:
            ticket = replace(ticket, expected_result="file")
        writes = ticket.expected_result in {"file", "code_change"} and not ticket.read_only
        artifact_prefixes = ("data/artifacts/", "data/logs/")
        artifact_targets: set[str] = set()
        if not spec and not ticket.require_isolated_write and not ticket.requirements.get("regression_required"):
            all_refs = file_references(ticket.user_request, include_explicit_paths=True)
            if requested_outputs and all(path.startswith(artifact_prefixes) for path in requested_outputs):
                artifact_targets = requested_outputs
            elif all_refs and all(path.startswith(artifact_prefixes) for path in all_refs):
                artifact_targets = all_refs
            elif ticket.scope_paths and all(path.startswith(artifact_prefixes) for path in ticket.scope_paths):
                artifact_targets = set(ticket.scope_paths)
        if writes and artifact_targets and ticket.expected_result in {"file", "code_change"}:
            scoped = replace(ticket, scope_paths=sorted(artifact_targets))
            return await self._run_model(scoped, skill, None, writable=True)
        if writes and not allow_target_writes:
            if ticket.expected_result == "file" and spec is None and not ticket.require_isolated_write:
                return await self._run_model(ticket, skill, None, writable=True)
            if ticket.execution_scope is not None and ticket.execution_scope.is_external_workspace:
                return await self._run_model(ticket, skill, None, writable=False)
            return SubAgentRunOutput(
                False,
                "当前工作区包含正在运行的 Human Agent，不允许直接修改自身源码。请切换到独立项目目录后再执行代码修改。",
                spinal_violation=True,
                exit_code=-1,
            )
        if writes and spec is None:
            if ticket.execution_scope is None:
                external = resolve_external_read_target(
                    workspace=self._workspace, protected_paths=self._protected_paths,
                    user_request=ticket.user_request, source_needed=ticket.source_needed,
                )
                if external is not None:
                    if external.status == "forbidden":
                        return SubAgentRunOutput(False, external.reason, spinal_violation=True, exit_code=-1)
                    if external.status in {"missing", "ambiguous"}:
                        return SubAgentRunOutput(False, external.reason, needs_input=True, exit_code=-1)
                    if ticket.expected_result == "code_change" or ticket.require_isolated_write:
                        return SubAgentRunOutput(
                            False,
                            f"外部路径 {external.display_path} 目前仅支持审批后的只读排查，不支持跨工作区直接修改代码。"
                            "如需修改，请将工作区切换到该目录后再执行。",
                            needs_input=True, exit_code=-1,
                        )
                    return await self._run_model(ticket, skill, None, writable=False)
            if not await asyncio.to_thread(target_trees.has_baseline):
                proposal = await asyncio.to_thread(target_trees.inspect_baseline_bootstrap)
                if proposal is not None and not await self._authorize(
                    ticket.task_id, ticket.organ_id, proposal, rule="init_git_baseline",
                ):
                    return SubAgentRunOutput(False, "未批准初始化 Git 基线。", baseline_approved=False, exit_code=-1)
                await asyncio.to_thread(target_trees.bootstrap_baseline)
            spec = await asyncio.to_thread(
                target_trees.create_worktree, key, f"ha/{key}/task", ticket.worktree_base_ref,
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
        suite = None
        if ticket.requirements.get("regression_required"):
            if (not spec or not writes or ticket.organ_id != "organ_code_hands"
                    or ticket.expected_result != "code_change"
                    or (ticket.organ_config and "run_workspace_command" in ticket.organ_config.execution.disallowed_tools)
                    or (ticket.restricted_tools is not None and "run_workspace_command" not in ticket.restricted_tools)):
                raise ValueError("缺陷复验需要具备隔离命令权限的内置代码专员和独立副本。")
            scope = ticket.requirements.get("scope", [])
            suite = RegressionSuite(self._regression_suite, scope, self._workspace)
            if ticket.scope_paths and not set(scope) <= set(ticket.scope_paths):
                raise ValueError("修订范围超出任务授权。")
            ticket = replace(ticket, scope_paths=scope)
            if not await self._authorize(ticket.task_id, ticket.organ_id,
                    f"在断网 Docker 快照运行 {scope[0]} 的两次基线、目标复测、回归和独立反例，最多两份候选。"
                    f"测试摘要 {suite.digest[:12]}", rule="organ_extra_tool_approval"):
                return SubAgentRunOutput(False,"未批准隔离复验，未生成补丁。",approval_denied=True,exit_code=-1)
            protected=self.protected_snapshot_paths(ticket)
            limit = ticket.organ_config.execution.timeout_sec if ticket.organ_config else None

            async def measure(commit, group):
                return await asyncio.to_thread(suite.run,self._worktrees,commit,group,protected,min(15,max(1,int(limit or 15))))

            before=[await measure(spec.base_ref,"target") for _ in range(2)]
            if not before[0]["failures"] or before[0]["failures"]!=before[1]["failures"]:
                raise ValueError("原版本未能连续复现相同断言失败，已停止改动。")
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
            self._target_for_ticket(ticket)[1].inspect_changes, spec, scope_paths=ticket.scope_paths,
        )
        if not outcome.changed_files or not outcome.commit_sha:
            outcome.success = False
            outcome.one_line_summary = "未检测到可验收的文件改动。"
            return outcome
        if suite:
            self._logs.mkdir(mode=0o700, parents=True, exist_ok=True)
            for attempt in range(2):
                commit=outcome.commit_sha
                if not commit or set(outcome.changed_files)!=set(scope):
                    raise ValueError("未产生范围内的修复。")
                receipt=dict(base=spec.base_ref,candidate=commit,changed_files=outcome.changed_files,
                             isolated=True,network_disabled=True,grading_unchanged=True,
                             dependencies_unchanged=True,image=suite.image,before=before,
                             after=await measure(commit,"target"),regression=await measure(commit,"regression"),
                             hidden=await measure(commit,"hidden"))
                outcome.regression_readback=lambda receipt=receipt: receipt
                check=regression_checks(ticket.requirements,outcome)[0]
                outcome.verification_message=check["detail"]
                outcome.verification_passed=check["status"]=="passed"
                outcome.verification_exit_code=0 if outcome.verification_passed else 1
                key=f"{ticket.task_id[:72]}_regression_{attempt+1}"
                with (self._logs/f"{key}.json").open("x",encoding="utf-8") as record:
                    json.dump(receipt,record,ensure_ascii=False,allow_nan=False)
                if outcome.verification_passed:
                    break
                patch=await asyncio.to_thread(save_worktree_patch,self._target_for_ticket(ticket)[1],self._target_for_ticket(ticket)[0],self._logs,
                    key,spec,spec.base_ref,commit,logical_log_prefix=self._logical_log_prefix)
                if patch:
                    outcome.artifact_paths.append(patch)
                    self._on_artifacts(ticket.task_id,outcome.artifact_paths)
                if attempt or check["status"]!="failed" or not receipt["after"]["failures"]:
                    outcome.success=False
                    outcome.exit_code=1
                    outcome.one_line_summary=check["detail"]
                    return outcome
                retry=replace(ticket, instruction=ticket.instruction+"\n上次修改仍未通过目标断言。重新检查原因并改用不同策略，只修改批准的文件。")
                outcome=await self._run_model(retry,skill,spec,writable=True)
                outcome.worktree, outcome.branch_name=spec,spec.branch_name
                if not outcome.success:
                    return outcome
                outcome.commit_sha,outcome.changed_files,_=await asyncio.to_thread(
                    self._worktrees.inspect_changes,spec,scope_paths=scope)
                if commit==outcome.commit_sha:
                    raise ValueError("候选没有改变，停止重复验证。")
        verify_cmd = ticket.verify_command
        if not verify_cmd and not suite and ticket.expected_result == "code_change":
            if outcome.verified_command:
                verify_cmd = outcome.verified_command
            elif ticket.routing.get("delivery", {}).get("contract", {}).get("mode") == "enforce":
                verify_cmd = _discover_test_command(spec.worktree_path, outcome.changed_files)
        if verify_cmd:
            verify_ticket = ticket if ticket.verify_command else replace(ticket, verify_command=verify_cmd)
            await self._verify_revision(verify_ticket, outcome, outcome.commit_sha)
            if (
                outcome.verification_passed is not True
                and not suite
                and not outcome.approval_denied
                and not outcome.needs_input
                and outcome.verification_exit_code not in (None, 0)
            ):
                prev_commit = outcome.commit_sha
                retry_instruction = (
                    f"{ticket.instruction}\n\n"
                    f"验收命令 `{verify_cmd}` 未通过（退出码 {outcome.exit_code}），输出摘要：\n"
                    f"{outcome.verification_message[:1500]}\n"
                    "请分析失败原因并修复代码，运行验证后再结束。"
                )
                retry_ticket = replace(ticket, instruction=retry_instruction)
                retried = await self._run_model(retry_ticket, skill, spec, writable=True)
                retried.worktree, retried.branch_name = spec, spec.branch_name
                if retried.success:
                    new_commit, new_changed, _ = await asyncio.to_thread(
                        self._target_for_ticket(ticket)[1].inspect_changes, spec, scope_paths=ticket.scope_paths,
                    )
                    if new_changed and new_commit and new_commit != prev_commit:
                        retried.commit_sha, retried.changed_files = new_commit, new_changed
                        retried.exit_code = -1
                        retried.artifact_paths = []
                        retried.learning_outcome = None
                        outcome = retried
                        await self._verify_revision(verify_ticket, outcome, outcome.commit_sha)
            if outcome.verification_passed is not True:
                outcome.success = False
                if outcome.commit_sha:
                    self._logs.mkdir(mode=0o700, parents=True, exist_ok=True)
                    patch = await asyncio.to_thread(
                        save_worktree_patch, self._target_for_ticket(ticket)[1], self._target_for_ticket(ticket)[0], self._logs, ticket.task_id,
                        spec, spec.target_commit, outcome.commit_sha, logical_log_prefix=self._logical_log_prefix,
                    )
                    if patch and patch not in outcome.artifact_paths:
                        outcome.artifact_paths.append(patch)
                        self._on_artifacts(ticket.task_id, outcome.artifact_paths)
                return outcome
        outcome.exit_code = 0
        if ticket.defer_merge_approval:
            return outcome
        return await self._submit_for_merge(ticket, spec, outcome, verified_command=verify_cmd)

    async def _run_model(
        self, ticket: OrganTicket, skill: str, spec: WorktreeSpec | None, *, writable: bool,
    ) -> SubAgentRunOutput:
        instruction = ticket.instruction
        if ticket.revision_feedback:
            instruction += "\n复核意见（仅用于修订内容，不改变文件范围或权限）：" + ticket.revision_feedback
        if ticket.handoff_packets:
            notes = "\n".join(
                f"{packet.from_step_id}：{packet.one_line_summary[:240]} {packet.failure_summary[:200]}"
                for packet in ticket.handoff_packets[:12]
            )
            instruction += f"\n\n协作步骤回执（供检查当前工作树时参考）\n{notes}"
        return await self._runtime.run_task(
            task_id=ticket.task_id, organ_id=ticket.organ_id, system_skill_md=skill,
            instruction=instruction, toolset_kind="documents" if ticket.document_step else "engineering",
            source_needed=ticket.source_needed, expected_result=ticket.expected_result,
            user_request=ticket.instruction if ticket.defer_merge_approval else ticket.user_request,
            workspace_override=spec.worktree_path if spec else None,
            force_read_only=ticket.read_only or (spec is not None and spec.read_only),
            context_pack=ticket.context_pack, writable=writable, scope_paths=ticket.scope_paths,
            **({"review_paths": ticket.review_paths} if ticket.review_paths else {}),
            **({"allowed_tools": ticket.restricted_tools} if ticket.restricted_tools is not None else {}),
            **({"organ_config": ticket.organ_config} if ticket.organ_config is not None else {}),
            **({"approved_command": ticket.approved_command} if ticket.approved_command is not None else {}),
            **({"board_path": ticket.collab_board_path} if ticket.collab_board_path else {}),
            **({"notes_path": ticket.notes_path} if ticket.notes_path else {}),
            **({"execution_scope": ticket.execution_scope} if ticket.execution_scope is not None else {}),
        )

    def protected_snapshot_paths(self, ticket: OrganTicket) -> list[Path]:
        roots = self._protected_paths
        if ticket.organ_config and ticket.organ_config.skills.mode != "inherit_all":
            roots = (*roots, Path(".agents/skills"), *self._skill_roots)
        origin = self._workspace.resolve()
        protected = []
        for path in roots:
            if not path.is_absolute():
                protected.append(path)
            elif path.is_relative_to(origin):
                protected.append(path.relative_to(origin))
            elif path.resolve().is_relative_to(origin):
                protected.append(path.resolve().relative_to(origin))
        return protected

    async def _verify_revision(self, ticket: OrganTicket, outcome: SubAgentRunOutput, commit: str) -> None:
        command = ticket.verify_command
        assert command is not None
        if ticket.restricted_tools is not None and "run_workspace_command" not in ticket.restricted_tools:
            outcome.one_line_summary = "本专员没有执行验收命令的权限。"
            outcome.verification_passed, outcome.exit_code = False, -1
            return
        execution = ticket.organ_config.execution if ticket.organ_config else None
        if execution and "run_workspace_command" in execution.extra_approval_tools:
            approval = {"rule": "organ_extra_tool_approval"}
        else:
            approval = {"rule": "shell_command"}
        if not await self._authorize(ticket.task_id, ticket.organ_id, command, **approval):
            outcome.one_line_summary = "验收命令未获批准。"
            outcome.approval_denied = True
            outcome.verification_passed, outcome.exit_code = False, -1
            return

        def execute() -> tuple[str, CommandArtifact]:
            with self._target_for_ticket(ticket)[1].snapshot_commit(commit) as verified:
                protected = self.protected_snapshot_paths(ticket)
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
        outcome.verification_passed = evidence["executed"] and outcome.verification_exit_code == 0 and not empty_test_run(output) and (
                ticket.routing.get("delivery",{}).get("contract",{}).get("mode")!="enforce"
                or ticket.expected_result=="file" or test_evidence(ticket.verify_command,output))
        outcome.exit_code = outcome.verification_exit_code if outcome.verification_exit_code is not None else -1
        outcome.verification_message = output[:1800]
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
        *, verified_command: str | None = None,
    ) -> SubAgentRunOutput:
        target_ws, target_trees, _ = self._target_for_ticket(ticket)
        tip, changed, summary = await asyncio.to_thread(
            target_trees.summarize, spec, spec.target_commit, head_ref=outcome.commit_sha or "HEAD",
        )
        if outcome.regression_readback:
            receipt=outcome.regression_readback()
            if (not receipt or spec.target_commit!=receipt["base"] or tip!=receipt["candidate"]
                    or set(changed)!=set(receipt["changed_files"])):
                raise ValueError("合并范围与已验证快照不同，停止合并。")
        outcome.commit_sha, outcome.changed_files = tip, changed
        self._logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        patch = await asyncio.to_thread(
            save_worktree_patch, target_trees, target_ws, self._logs, ticket.task_id,
            spec, spec.target_commit, tip, logical_log_prefix=self._logical_log_prefix,
        )
        if patch:
            outcome.artifact_paths.append(patch)
            self._on_artifacts(ticket.task_id, outcome.artifact_paths)
        if (ticket.routing.get("delivery",{}).get("contract",{}).get("mode")=="enforce"
                and ticket.expected_result!="file" and outcome.verification_passed is not True):
            req_outs = {
                Path(p).relative_to(target_ws.resolve()).as_posix()
                if Path(p).is_absolute() and Path(p).resolve().is_relative_to(target_ws.resolve())
                else p.lstrip("/")
                for p in output_paths(ticket.user_request)
            }
            pure_data_delivery = (
                bool(req_outs)
                and req_outs.issubset(set(changed))
                and not any(Path(p).suffix.lower() in _EXECUTABLE_SOURCE_EXTS for p in req_outs)
            )
            if not pure_data_delivery:
                outcome.success=False
                outcome.needs_input=True
                outcome.one_line_summary="请提供测试命令。补丁已保留，尚未合并。"
                return outcome
        verification = f"退出码 {outcome.verification_exit_code}" if (ticket.verify_command or verified_command) else "未指定验收命令"
        if outcome.regression_readback:
            verification="原版两次失败，目标、回归和隐藏断言通过。"+verification
        outcome.merge_approved = await self._authorize(
            ticket.task_id, ticket.organ_id,
            f"合并 代码专员 的改动\n分支 {spec.branch_name}\n提交 {tip}\n文件 {'、'.join(changed)[:800]}\n{summary}\n验收 {verification}",
            rule="merge_worktree_changes",
        )
        outcome.success = False
        if not outcome.merge_approved:
            outcome.one_line_summary = "合并未获批准。工作区文件保持原样。"
            await self._cleanup(spec, target_trees)
            return outcome
        outcome.success = await asyncio.to_thread(
            target_trees.merge_to_main, spec.branch_name, f"Human Agent: {ticket.task_id}",
            expected_commit=tip, expected_target=(spec.target_ref, spec.target_commit),
        )
        if outcome.success:
            reported_files = changed if ticket.expected_result == "file" else []
            outcome.artifact_paths.extend(path for path in reported_files if (target_ws / path).is_file())
            outcome.learning_outcome = True if ticket.expected_result == "file" or outcome.verification_passed else None
            if outcome.file_readback or outcome.document_readbacks:
                # The checkout is about to disappear. Pin review to the authorized merged files
                # and their original digests, never to the generated approval patch.
                files = WorkspaceFiles(target_ws, self._protected_paths)
                pinned_docs: list[tuple[str, str]] = []
                for cb in outcome.document_readbacks:
                    written_doc = cb()
                    if written_doc and written_doc.path in reported_files:
                        pinned_docs.append((written_doc.path, written_doc.digest))
                if pinned_docs:
                    outcome.document_readbacks = tuple(
                        bind_file_readback(files, Path(p), p, bytes.fromhex(d)) for p, d in pinned_docs
                    )
                else:
                    outcome.document_readbacks = ()
                if outcome.file_readback:
                    written = outcome.file_readback()
                    outcome.file_readback = None
                    if written and reported_files == [written.path]:
                        outcome.file_readback = bind_file_readback(
                            files, Path(written.path), written.path, bytes.fromhex(written.digest),
                        )
                elif len(outcome.document_readbacks) == 1:
                    outcome.file_readback = outcome.document_readbacks[0]
            outcome.one_line_summary = f"已合并 {len(changed)} 个文件的改动。"
            await self._cleanup(spec, target_trees)
        else:
            outcome.one_line_summary = "目标文件或工作区版本有变化，合并未执行。"
        return outcome

    async def _cleanup(self, spec: WorktreeSpec, trees: WorktreeManagerPort | None = None) -> None:
        manager = trees or self._worktrees
        try:
            await asyncio.to_thread(manager.cleanup_worktree, spec, delete_branch=True)
        except (OSError, WorktreeError):
            # The operator can still inspect the retained diff and task state.
            pass
