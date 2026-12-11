"""Turn a proposal into a narrowly scoped ticket shown to the human approver."""

from pathlib import PurePosixPath

from human_agent.contracts import (
    AppraisalDecision, ExecutionPolicyConfig, McpBindingConfig, MemoryBindingConfig, OrganRuntimeConfig,
    OrganTicket, SkillBindingConfig,
)


def proactive_runtime(
    *, max_steps: int | None = None, timeout_sec: float | None = None, output_style_hint: str = "",
) -> OrganRuntimeConfig:
    return OrganRuntimeConfig(
        mcp=McpBindingConfig(mode="none"),
        skills=SkillBindingConfig(mode="none"),
        memory=MemoryBindingConfig(
            inherit_user_profile=False, inherit_project_context=False, private_memory=False, write_policy="none",
        ),
        execution=ExecutionPolicyConfig(
            max_steps=max_steps, timeout_sec=timeout_sec, allow_web_search=False, output_style_hint=output_style_hint,
        ),
    )


def proposal_ticket(
    observation_id: str, session_id: str | None, title: str, decision: AppraisalDecision,
) -> OrganTicket:
    instruction = decision.proposed_action_instruction
    ticket = OrganTicket(
        f"proactive_{observation_id}", "proactive_manual", instruction,
        user_request=title, session_id=session_id, proactive=True, proactive_observation_id=observation_id,
    )
    if decision.proposed_action_kind == "workspace_change":
        paths = decision.proposed_scope_paths
        if paths and all(_relative_scope(path) for path in paths):
            ticket.organ_id = "organ_code_hands"
            ticket.scope_paths = list(dict.fromkeys(paths))
            ticket.instruction += "\n允许修改的路径 " + "、".join(ticket.scope_paths)
            ticket.expected_result = "code_change"
            ticket.require_isolated_write = True
            ticket.restricted_tools = ["list_workspace_dir", "read_file_slice", "rg_search", "apply_patch"]
            ticket.organ_config = proactive_runtime(output_style_hint=(
                "本工单批准的交付仅为指定路径的文件改动。工具确认补丁已应用后立即总结实际改动并结束。"
                "提案中的备份、验证建议和后续操作由操作者另行安排。"
            ))
    elif decision.proposed_action_kind == "workspace_command":
        command = decision.proposed_command
        if command and len(command) <= 600 and all(ord(ch) >= 32 and ch != chr(96) for ch in command):
            ticket.organ_id = "organ_code_hands"
            ticket.instruction += f"\n批准后只运行命令 {command}"
            ticket.user_request = f"请原样运行命令 {chr(96)}{command}{chr(96)}"
            ticket.expected_result = "command"
            ticket.approved_command = command
            ticket.restricted_tools = ["run_workspace_command"]
            ticket.organ_config = proactive_runtime()
    elif decision.proposed_action_kind == "im_message" and decision.delivery_revision and decision.proposed_message:
        ticket.organ_id = "proactive_im"
        ticket.instruction += f"\n收件渠道 {decision.delivery_label}\n消息正文 {decision.proposed_message}"
    return ticket


def _relative_scope(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        bool(path.parts) and not path.is_absolute() and ".." not in path.parts
        and len(value) <= 250 and all(ord(ch) >= 32 and ch not in "\\:" for ch in value)
    )
