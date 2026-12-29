"""Spinal reflex middleware: holds risky tickets and resumes only upon human approval."""

from __future__ import annotations

from human_agent.contracts import ApprovalMode, OrganTicket, SafetyVerdict
from human_agent.ports import SpinalPolicy

from .rules import DefaultSpinalPolicy

WORKSPACE_AUTO_RULES = frozenset({
    "workspace_write",
    "shell_command",
    "tool_shell",
    "network_fetch",
    "package_install",
    "init_git_baseline",
    "merge_worktree_changes",
    "spawn_dynamic_organ",
    "organ_extra_tool_approval",
})


class SpinalGuard:
    def __init__(
        self,
        policy: SpinalPolicy | None = None,
        *,
        approval_mode: ApprovalMode = ApprovalMode.ON_REQUEST,
    ) -> None:
        self._policy: SpinalPolicy = policy or DefaultSpinalPolicy()
        self._approval_mode: ApprovalMode = ApprovalMode(approval_mode)
        self._held_tickets: dict[str, tuple[OrganTicket, SafetyVerdict]] = {}

    @property
    def approval_mode(self) -> ApprovalMode:
        return self._approval_mode

    @approval_mode.setter
    def approval_mode(self, value: ApprovalMode | str) -> None:
        self._approval_mode = ApprovalMode(value)

    @staticmethod
    def should_auto_approve(matched_rule: str, mode: ApprovalMode) -> bool:
        resolved = ApprovalMode(mode)
        if resolved == ApprovalMode.NEVER:
            return True
        if resolved == ApprovalMode.WORKSPACE_AUTO:
            return matched_rule in WORKSPACE_AUTO_RULES
        return False

    def check_or_hold(self, ticket: OrganTicket, *, rule: str | None = None) -> SafetyVerdict:
        verdict = self._policy.inspect(ticket)
        if rule == "proactive_action" or (ticket.proactive and not ticket.read_only):
            verdict = SafetyVerdict(False, "这是主动提出的操作。批准后才会执行。", "proactive_action")
        elif rule == "merge_worktree_changes":
            verdict = SafetyVerdict(False, "批准后会把已验收的改动合并到工单的目标分支。", rule)
        elif rule == "init_git_baseline":
            verdict = SafetyVerdict(
                False,
                "批准后会在当前工作区初始化 Git 仓库并建立初始基线提交，随后在独立工作树继续执行任务。",
                rule,
            )
        elif rule == "spawn_dynamic_organ":
            verdict = SafetyVerdict(False, "批准后将创建试用专员并派发当前工单。", rule)
        elif rule == "mcp_external_action":
            verdict = SafetyVerdict(False, "批准后会调用已配置的外部 MCP 工具执行操作。", rule)
        elif rule == "organ_extra_tool_approval":
            verdict = SafetyVerdict(False, "这个专员的配置要求在使用该工具前进行人工审批。", rule)
        elif rule == "external_directory_read":
            verdict = SafetyVerdict(False, "批准后仅本次任务可只读访问该工作区外路径，不会修改其中文件。", rule)
        elif rule == "external_directory_write":
            verdict = SafetyVerdict(False, "批准后本会话可在隔离工作树中修改该工作区外项目，合并前仍需审批 Diff。", rule)
        elif verdict.allowed and ticket.peer_capability is not None:
            verdict = SafetyVerdict(False, "批准后会把下方工单发送给共享空间里的同伴。", "peer_consultation")
        elif verdict.allowed and self._approval_mode == ApprovalMode.UNTRUSTED and rule in {"workspace_write", "shell_command"}:
            verdict = SafetyVerdict(False, "严格审批模式要求批准工作区写入或命令执行。", rule)
        if not verdict.allowed:
            self._held_tickets[ticket.task_id] = (ticket, verdict)
        return verdict

    def pop_held_ticket(self, task_id: str) -> tuple[OrganTicket, SafetyVerdict] | None:
        return self._held_tickets.pop(task_id, None)

    def get_held_ticket(self, task_id: str) -> tuple[OrganTicket, SafetyVerdict] | None:
        return self._held_tickets.get(task_id)

    def list_held(self) -> list[dict[str, str]]:
        return [
            {
                "task_id": tid,
                "organ_id": ticket.organ_id,
                "user_request": ticket.user_request,
                "instruction": ticket.approval_instruction,
                "reason": verdict.reason,
                "matched_rule": verdict.matched_rule,
                **({"session_id": ticket.session_id} if ticket.session_id else {}),
                **({"proactive_observation_id": ticket.proactive_observation_id}
                   if ticket.proactive_observation_id else {}),
            }
            for tid, (ticket, verdict) in self._held_tickets.items()
        ]
