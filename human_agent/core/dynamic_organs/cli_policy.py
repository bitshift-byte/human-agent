"""Allow only CLI flags that leave the application's execution boundary intact."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from human_agent.contracts import OrganRuntimeConfig

_OPTIONS = {
    "codex": {"--strict-config": False},
    "claude_code": {"--max-budget-usd": True},
    "opencode": {"--archived": False, "--title": True},
}
_MODEL_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_MODEL_REST = _MODEL_FIRST | frozenset("_.:/@-")


def _is_valid_model_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 192
        and value[0] in _MODEL_FIRST
        and all(ch in _MODEL_REST for ch in value[1:])
    )


def _is_valid_budget_usd(value: str) -> bool:
    whole, dot, frac = value.partition(".")
    if not (1 <= len(whole) <= 8 and whole.isascii() and whole.isdigit()):
        return False
    if dot and not (1 <= len(frac) <= 8 and frac.isascii() and frac.isdigit()):
        return False
    return Decimal(value) > 0
_TOOL_ACTIONS = {
    **dict.fromkeys(("bash", "shell", "command", "exec_command", "run_workspace_command"), "shell"),
    **dict.fromkeys(("read", "read_file", "read_file_slice", "view_file_outline"), "read"),
    **dict.fromkeys(("list", "glob", "list_workspace_dir"), "list"),
    **dict.fromkeys(("grep", "search", "rg_search"), "search"),
    **dict.fromkeys(("write", "edit", "apply_patch", "write_workspace_file"), "write"),
}
_UNEXPOSED = frozenset({
    "web_search", "websearch", "webfetch", "fetch_webpage_text", "mcp_search_tools", "mcp_call_tool",
    "skill_search", "skill_load", "skill_read_reference", "organ_memory_recall", "save_organ_memory",
    "request_missing_input", "confirm_task_source",
})


@dataclass(frozen=True, slots=True)
class CliExecutionPolicy:
    extra_args: tuple[str, ...] = ()
    denied_actions: frozenset[str] = frozenset()
    verify_requires_approval: bool = False
    verify_denied: bool = False


def validate_cli_extra_args(backend: str, args: Sequence[str]) -> tuple[str, ...]:
    """Validate complete option tokens and return the exact argv suffix to append."""
    if isinstance(args, (str, bytes)) or not isinstance(args, Sequence):
        raise ValueError("CLI 附加参数须为参数列表。")
    if backend == "claude":
        backend = "claude_code"
    allowed = _OPTIONS.get(backend, {})
    remaining = iter(args)
    seen: set[str] = set()
    for option in remaining:
        if not isinstance(option, str) or option not in allowed or option in seen:
            raise ValueError("CLI 附加参数包含未获准或重复的选项。")
        seen.add(option)
        if allowed[option]:
            value = next(remaining, None)
            if not isinstance(value, str):
                raise ValueError(f"CLI 参数 {option} 缺少有效值。")
            if option == "--max-budget-usd" and not _is_valid_budget_usd(value):
                raise ValueError("CLI 金额上限须为正数，最多保留八位小数。")
            if option == "--title" and (
                not 1 <= len(value) <= 80 or value != value.strip() or value.startswith("-") or not value.isprintable()
            ):
                raise ValueError("CLI 会话标题须为 1 至 80 个可见字符，且不能以连字符开头。")
    return tuple(args)


def validate_cli_runtime_config(backend: str, config: OrganRuntimeConfig) -> CliExecutionPolicy:
    """Compile supported CLI-only options and fail before launch for unsupported policies."""
    if backend == "claude":
        backend = "claude_code"
    execution, model = config.execution, config.model
    if model.temperature is not None:
        if backend != "opencode":
            raise ValueError("此 CLI 不支持专员级模型温度，请清空温度或使用内置执行器。")
        if type(model.temperature) not in (int, float) or not 0 <= model.temperature <= 2:
            raise ValueError("模型温度须在 0 到 2 之间。")
    if model.reasoning_effort is not None and (
        backend not in _OPTIONS or model.reasoning_effort not in ("low", "medium", "high")
    ):
        raise ValueError("此 CLI 不支持指定的推理强度。")
    if any(not _is_valid_model_name(name)
           for name in (model.model, execution.cli_model) if name is not None):
        raise ValueError("CLI 模型标识无效。")
    timeout = execution.timeout_sec
    if timeout is not None and (type(timeout) not in (int, float) or not 0 < timeout <= 3600):
        raise ValueError("CLI 执行超时预算无效。")
    steps = execution.max_steps
    if steps is not None and (type(steps) is not int or not 1 <= steps <= 300):
        raise ValueError("CLI 最大步数须在 1 到 300 之间。")
    if execution.allow_web_search is True:
        raise ValueError("隔离 CLI 仅可访问本机模型网关。请关闭联网搜索或使用内置执行器。")
    if config.mcp.mode == "scoped" and config.mcp.allowed_servers:
        raise ValueError("此 CLI 不支持调用 Human Agent 的 MCP 绑定。请选择内置执行器。")
    if config.memory.recall_mode == "on_demand_tool":
        raise ValueError("此 CLI 不支持交互式记忆召回。请选择预注入记忆或内置执行器。")

    requested_denials = {tool.casefold() for tool in execution.disallowed_tools}
    if requested_denials.difference(_TOOL_ACTIONS, _UNEXPOSED):
        raise ValueError("此 CLI 无法禁用指定工具。请选择受支持的工具或内置执行器。")
    denied = {_TOOL_ACTIONS[tool] for tool in requested_denials if tool in _TOOL_ACTIONS}
    verify_denied = "shell" in denied
    if denied and (backend not in _OPTIONS or (backend == "codex" and denied != {"shell"})):
        raise ValueError("此 CLI 无法可靠禁用指定工具。请选择内置执行器。")
    extra_approval = set(execution.extra_approval_tools)
    if extra_approval - {"run_workspace_command", "merge_worktree_changes"}:
        raise ValueError("此 CLI 无法为原生工具请求额外审批。请选择内置执行器。")
    if denied or "run_workspace_command" in extra_approval:
        # Other CLI tools cannot use the shell to route around a stricter policy.
        denied.add("shell")
    return CliExecutionPolicy(
        extra_args=validate_cli_extra_args(backend, execution.cli_extra_args), denied_actions=frozenset(denied),
        verify_requires_approval="run_workspace_command" in extra_approval, verify_denied=verify_denied,
    )
