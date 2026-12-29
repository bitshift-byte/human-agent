"""SearchEyes organ backed by isolated LangGraph ReAct SubAgentRuntime."""

from __future__ import annotations

from pathlib import Path

from human_agent.contracts import OrganResult, OrganTicket, SignalLamp
from human_agent.ports import SubAgentRuntime


class SearchEyesOrgan:
    def __init__(self, workspace_dir: Path, runtime: SubAgentRuntime) -> None:
        self._workspace = workspace_dir
        self._runtime = runtime
        self._skill_path = Path(__file__).parent / "SKILL.md"

    @property
    def organ_id(self) -> str:
        return "organ_search_eyes"

    @property
    def display_name(self) -> str:
        return "检索专员"

    @property
    def trigger_cues(self) -> list[str]:
        return ["检索", "查找", "周报", "总结", "复盘", "汇报", "整理", "调研", "网页", "文档"]

    @property
    def core_summary(self) -> str:
        return "在工作区查找和阅读资料，整理报告与摘要"

    @property
    def skill_doc_path(self) -> str | None:
        return str(self._skill_path)

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        skill_md = self._skill_path.read_text(encoding="utf-8") if self._skill_path.exists() else ""
        instruction = ticket.instruction
        if ticket.revision_feedback:
            instruction += "\n复核意见（仅用于修订内容，不改变文件范围或权限）：" + ticket.revision_feedback
        if ticket.handoff_packets:
            notes = "\n".join(
                f"{packet.from_step_id}：{packet.one_line_summary[:240]} {packet.failure_summary[:200]}"
                for packet in ticket.handoff_packets[:12]
            )
            instruction += f"\n\n协作步骤回执（供检查当前工作树时参考）\n{notes}"
        options = {}
        if ticket.collab_board_path:
            options["board_path"] = ticket.collab_board_path
        if ticket.notes_path:
            options["notes_path"] = ticket.notes_path
        if ticket.document_step:
            options.update(force_read_only=ticket.read_only or ticket.expected_result != "file",
                           scope_paths=ticket.scope_paths, review_paths=ticket.review_paths)
        elif ticket.defer_merge_approval or ticket.read_only:
            options.update(force_read_only=True, workspace_override=ticket.worktree.worktree_path if ticket.worktree else None)
        elif ticket.expected_result == "file" and ticket.scope_paths:
            options["scope_paths"] = ticket.scope_paths
        if ticket.proactive:
            options.update(allowed_tools=(), organ_config=ticket.organ_config, writable=False, quiet=True)
        out = await self._runtime.run_task(
            task_id=ticket.task_id,
            organ_id=self.organ_id,
            system_skill_md=skill_md,
            instruction=instruction,
            toolset_kind="documents" if ticket.document_step else "research",
            source_needed=ticket.source_needed,
            expected_result=ticket.expected_result,
            user_request=ticket.instruction if ticket.plan_id else ticket.user_request,
            context_pack=ticket.context_pack,
            execution_scope=ticket.execution_scope,
            **options,
        )
        return OrganResult(
            task_id=ticket.task_id,
            organ_id=self.organ_id,
            success=out.success,
            one_line_summary=out.one_line_summary,
            detail_file_path=out.trace_file_path, steps_taken=out.steps_taken, command_digest=out.command_digest,
            lamp=SignalLamp.YELLOW if out.success or out.needs_input else SignalLamp.RED,
            used_edge_ids=list(ticket.used_edge_ids),
            needs_input=out.needs_input,
            artifact_paths=out.artifact_paths,
            exit_code=out.exit_code, runtime_failure=out.runtime_failure,
            learning_outcome=out.learning_outcome,
            file_readback=out.file_readback,
            structured_findings=out.structured_findings, command_summary=out.command_summary,
            spinal_violation=out.spinal_violation, approval_denied=out.approval_denied,
            deliverable_text=out.deliverable_text,
            document_review=out.document_review, document_readbacks=out.document_readbacks,
        )
