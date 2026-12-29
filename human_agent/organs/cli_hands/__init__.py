"""Common contract mapping for the three independently registered CLI organs."""

from pathlib import Path

from human_agent.contracts import OrganResult, OrganTicket, SignalLamp
from human_agent.ports import CliTicketRuntime


class CliHandsOrgan:
    def __init__(self, organ_id: str, display_name: str, skill_path: Path, runtime: CliTicketRuntime) -> None:
        self.organ_id = organ_id
        self.display_name = display_name
        self.skill_doc_path = str(skill_path)
        self.trigger_cues = [display_name.removesuffix(" 专员")]
        self.core_summary = "在独立工作树内检查和修改代码，执行隔离验收。"
        self._skill_path = skill_path
        self._runtime = runtime

    def availability(self) -> tuple[bool, str]:
        return self._runtime.availability()

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        out = await self._runtime.run_ticket(ticket, self._skill_path.read_text(encoding="utf-8"))
        return OrganResult(
            task_id=ticket.task_id, organ_id=self.organ_id, success=out.success,
            one_line_summary=out.one_line_summary, detail_file_path=out.trace_file_path, steps_taken=out.steps_taken, command_digest=out.command_digest,
            lamp=(
                SignalLamp.YELLOW
                if out.success or out.needs_input or out.merge_approved is False or out.baseline_approved is False
                else SignalLamp.RED
            ),
            used_edge_ids=list(ticket.used_edge_ids), needs_input=out.needs_input, artifact_paths=out.artifact_paths,
            branch_name=out.branch_name, commit_sha=out.commit_sha, changed_files=out.changed_files,
            cli_session_id=out.cli_session_id, exit_code=out.exit_code, verification_passed=out.verification_passed,
            merge_approved=out.merge_approved, worktree=out.worktree, verification_exit_code=out.verification_exit_code,
            duration_ms=out.duration_ms, runtime_failure=out.runtime_failure,
            verification_message=out.verification_message,
            baseline_approved=out.baseline_approved,
            structured_findings=out.structured_findings, spinal_violation=out.spinal_violation,
            approval_denied=out.approval_denied, deliverable_text=out.deliverable_text,
        )


class ACPOrganAdapter(CliHandsOrgan):
    """Register an ACP runtime that already enforces workspace isolation and approval."""

    def __init__(self, runtime: CliTicketRuntime) -> None:
        super().__init__("organ_acp", "ACP 扩展专员", Path(__file__).with_name("ACP_SKILL.md"), runtime)


requires_cli = True


def create_organ(workspace_dir: Path, runtime: CliTicketRuntime) -> ACPOrganAdapter:
    return ACPOrganAdapter(runtime)


__all__ = ["ACPOrganAdapter", "CliHandsOrgan", "create_organ"]
