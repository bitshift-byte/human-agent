"""Tools available to both the registry and the assignment gate."""

from human_agent.contracts import DynamicOrganSpec, OrganCapabilityProfile

Profile = OrganCapabilityProfile
_READ = frozenset({"list_workspace_dir", "rg_search", "read_file_slice", "view_file_outline"})
_AUXILIARY = frozenset({"request_missing_input", "confirm_task_source"})
_ECOSYSTEM_TOOLS = frozenset({
    "mcp_search_tools", "mcp_call_tool", "skill_search", "skill_load", "skill_read_reference",
    "organ_memory_recall",
})
PROFILE_TOOLS = {
    Profile.RESEARCH_READONLY: _READ | _AUXILIARY | _ECOSYSTEM_TOOLS | {"fetch_webpage_text", "web_search"},
    Profile.WORKSPACE_INSPECT: _READ | _AUXILIARY | _ECOSYSTEM_TOOLS,
    Profile.ENGINEERING_SANDBOX: _READ | _AUXILIARY | _ECOSYSTEM_TOOLS | {
        "apply_patch", "write_workspace_file", "run_workspace_command", "save_organ_memory",
    },
    Profile.CLI_DELEGATE: frozenset(),
}


def default_runtime_backend(profile: Profile) -> str:
    return "builtin_code" if profile == Profile.ENGINEERING_SANDBOX else "langgraph"


def effective_tools(spec: DynamicOrganSpec) -> frozenset[str]:
    allowed = PROFILE_TOOLS[spec.capability_profile]
    if not spec.allowed_tools:
        return allowed
    return (allowed & frozenset(spec.allowed_tools)) | {"request_missing_input"}
