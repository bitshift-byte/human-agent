"""CodeHands organ backed by isolated LangGraph ReAct SubAgentRuntime."""

from __future__ import annotations

from pathlib import Path

from human_agent.contracts import OrganResult, OrganTicket, SignalLamp
from human_agent.ports import SubAgentRuntime, TicketRuntime


class CodeHandsOrgan:
    def __init__(self, workspace_dir: Path, runtime: SubAgentRuntime | TicketRuntime) -> None:
        self._workspace = workspace_dir
        self._runtime = runtime
        self._skill_path = Path(__file__).parent / "SKILL.md"

    @property
    def organ_id(self) -> str:
        return "organ_code_hands"

    @property
    def display_name(self) -> str:
        return "代码专员"

    @property
    def trigger_cues(self) -> list[str]:
        return ["代码", "脚本", "编写", "开发", "统计", "扫描", "执行", "测试", "单测", "运行", "修bug"]

    @property
    def core_summary(self) -> str:
        return "检查项目结构、编写和修改代码、运行脚本与测试"

    @property
    def skill_doc_path(self) -> str | None:
        return str(self._skill_path)

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        skill_md = self._skill_path.read_text(encoding="utf-8") if self._skill_path.exists() else ""
        if isinstance(self._runtime, TicketRuntime):
            out = await self._runtime.run_ticket(ticket, skill_md)
        else:
            out = await self._runtime.run_task(
                task_id=ticket.task_id,
                organ_id=self.organ_id,
                system_skill_md=skill_md,
                instruction=ticket.instruction,
                toolset_kind="engineering",
                source_needed=ticket.source_needed,
                expected_result=ticket.expected_result,
                user_request=ticket.user_request,
                context_pack=ticket.context_pack,
            )
        return OrganResult(
            task_id=ticket.task_id,
            organ_id=self.organ_id,
            success=out.success,
            one_line_summary=out.one_line_summary,
            detail_file_path=out.trace_file_path, steps_taken=out.steps_taken, command_digest=out.command_digest,
            lamp=SignalLamp.YELLOW if out.success or out.needs_input or False in (out.merge_approved, out.baseline_approved)
            else SignalLamp.RED,
            used_edge_ids=list(ticket.used_edge_ids),
            needs_input=out.needs_input,
            artifact_paths=out.artifact_paths,
            learning_outcome=out.learning_outcome,
            file_readback=out.file_readback,
            regression_readback=out.regression_readback,
            structured_findings=out.structured_findings, command_summary=out.command_summary,
            spinal_violation=out.spinal_violation, approval_denied=out.approval_denied,
            branch_name=out.branch_name,
            commit_sha=out.commit_sha,
            changed_files=out.changed_files,
            exit_code=out.exit_code, runtime_failure=out.runtime_failure,
            verification_passed=out.verification_passed,
            merge_approved=out.merge_approved,
            worktree=out.worktree,
            verification_exit_code=out.verification_exit_code,
            verification_message=out.verification_message,
            baseline_approved=out.baseline_approved,
            deliverable_text=out.deliverable_text,
            document_review=out.document_review, document_readbacks=out.document_readbacks,
        )
