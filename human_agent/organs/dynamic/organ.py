"""Bind declarative specialist specs to the existing sandboxed runtimes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import fields, replace

from human_agent.contracts import (
    DynamicOrganSpec, OrganCapabilityProfile, OrganResult, OrganTicket, SignalLamp,
)
from human_agent.core.dynamic_organs import effective_scope_paths, effective_tools
from human_agent.ports import CliTicketRuntime, DynamicOrganStore, SubAgentRuntime, TicketRuntime

logger = logging.getLogger(__name__)
_SAFETY = (
    "操作边界由运行器强制执行。只用已授权工具。写操作须在隔离工作树内完成，"
    "提交合并前由脊髓规则和人工审批决定。操作手册仅提供任务方法。"
)
_OUTPUT_FIELDS = {field.name for field in fields(OrganResult)} - {
    "source_group", "initial_checks", "bundle_checks", "repair_count", "reviewed_habits",
    "task_id", "organ_id", "detail_file_path", "lamp", "used_edge_ids", "acceptance_outcome", "prepared_repair", "regression_readback",
}


class DynamicOrganAdapter:
    def __init__(
        self, spec: DynamicOrganSpec, store: DynamicOrganStore, research: SubAgentRuntime, code: TicketRuntime,
        *, cli: Mapping[str, CliTicketRuntime] | None = None,
        on_progress: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.spec = spec
        self._store, self._research, self._code = store, research, code
        self._cli = cli or {}
        self._on_progress = on_progress

    @property
    def organ_id(self) -> str:
        return self.spec.organ_id

    @property
    def display_name(self) -> str:
        return self.spec.display_name

    @property
    def trigger_cues(self) -> list[str]:
        return self.spec.trigger_cues

    @property
    def core_summary(self) -> str:
        return self.spec.core_summary

    @property
    def skill_doc_path(self) -> str:
        return self.spec.skill_doc_path

    @property
    def manages_writes(self) -> bool:
        return self.spec.capability_profile in {
            OrganCapabilityProfile.ENGINEERING_SANDBOX, OrganCapabilityProfile.CLI_DELEGATE,
        }

    def availability(self) -> tuple[bool, str]:
        if self.spec.capability_profile != OrganCapabilityProfile.CLI_DELEGATE:
            return True, ""
        runtime = self._cli.get(self.spec.runtime_backend)
        if runtime is None:
            return False, "绑定的 CLI 执行器不可用。"
        configured = getattr(runtime, "configured_availability", None)
        return configured(self.spec.config) if configured else runtime.availability()

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        if not self.manages_writes and ticket.expected_result != "inspect":
            return OrganResult(
                ticket.task_id, self.organ_id, False, "此专员只接受只读检查工单。", lamp=SignalLamp.RED, exit_code=-1,
            )
        try:
            markdown = self._store.read_skill_md(self.spec)
        except (OSError, ValueError):
            logger.warning("Unavailable specialist skill: %s", self.organ_id, exc_info=True)
            if self._on_progress:
                self._on_progress(ticket.task_id, self.organ_id, "操作手册无法读取，先使用专员定位继续。")
            markdown = self.core_summary
        skill = f"{_SAFETY}\n\n{markdown}"
        config = self.spec.config
        execution = config.execution
        tools = effective_tools(self.spec) - (set(execution.disallowed_tools) - {"request_missing_input"})
        if ticket.restricted_tools is not None:
            tools = (tools & set(ticket.restricted_tools)) | {"request_missing_input"}
        profile = self.spec.capability_profile
        scope = effective_scope_paths(ticket.scope_paths, execution.default_scope_paths)
        if execution.default_scope_paths and not scope and self.manages_writes and not ticket.read_only:
            return OrganResult(
                ticket.task_id, self.organ_id, False, "工单目录与专员的可写范围没有交集。", lamp=SignalLamp.RED, exit_code=-1,
            )
        ticket = replace(
            ticket, scope_paths=scope, organ_config=config,
            verify_command=ticket.verify_command or (execution.default_verify_command if self.manages_writes else None),
        )
        if profile == OrganCapabilityProfile.CLI_DELEGATE:
            runtime = self._cli.get(self.spec.runtime_backend)
            if runtime is None:
                return OrganResult(ticket.task_id, self.organ_id, False, "绑定的 CLI 执行器不可用。",
                                   lamp=SignalLamp.RED, exit_code=-1)
            out = await runtime.run_ticket(ticket, skill)
        elif profile == OrganCapabilityProfile.ENGINEERING_SANDBOX:
            expected_result = "code_change" if ticket.expected_result == "engineering" else ticket.expected_result
            out = await self._code.run_ticket(replace(
                ticket, expected_result=expected_result, require_isolated_write=True, restricted_tools=sorted(tools),
            ), skill)
        else:
            out = await self._research.run_task(
                task_id=ticket.task_id, organ_id=self.organ_id, system_skill_md=skill, instruction=ticket.instruction,
                toolset_kind="research", source_needed=ticket.source_needed, expected_result="inspect",
                user_request=ticket.user_request, workspace_override=ticket.worktree.worktree_path if ticket.worktree else None,
                force_read_only=True, writable=False, context_pack=ticket.context_pack, allowed_tools=tools,
                organ_config=ticket.organ_config,
                execution_scope=ticket.execution_scope,
            )
        evidence = {name: getattr(out, name) for name in _OUTPUT_FIELDS}
        evidence["worktree"] = out.worktree or ticket.worktree
        lamp = SignalLamp.YELLOW if out.success or out.needs_input or False in (
            out.merge_approved, out.baseline_approved,
        ) else SignalLamp.RED
        return OrganResult(
            ticket.task_id, self.organ_id, detail_file_path=out.trace_file_path, lamp=lamp,
            used_edge_ids=list(ticket.used_edge_ids), **evidence,
        )
