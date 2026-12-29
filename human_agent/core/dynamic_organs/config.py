"""Deterministic validation and merge rules for specialist configuration."""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping
from dataclasses import asdict
from pathlib import PurePosixPath

from human_agent.contracts import OrganCapabilityProfile, OrganRuntimeConfig, scope_contains

_SECTIONS = ("skills", "mcp", "memory", "model", "execution")
_ASCII_ALNUM = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_ASCII_ALNUM_LOWER = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_ASCII_ALNUM_UNDER = _ASCII_ALNUM_LOWER | frozenset("_")
_LOGICAL_REST = _ASCII_ALNUM | frozenset("_.-")
_MODEL_REST = _ASCII_ALNUM | frozenset("_.:/@-")
_TOKEN_DASH_CHARS = _ASCII_ALNUM_LOWER | frozenset("_-")
_BEARER_CHARS = _ASCII_ALNUM_LOWER | frozenset("_.-")
_ASSIGN_VAL_CHARS = _ASCII_ALNUM_LOWER | frozenset("_./+@-")
_SECRET_KEY_SUBSTRINGS = (
    "apikey", "api_key", "api-key",
    "accesskey", "access_key", "access-key",
    "privatekey", "private_key", "private-key",
    "accesstoken", "access_token", "access-token",
    "refreshtoken", "refresh_token", "refresh-token",
    "bearertoken", "bearer_token", "bearer-token",
    "clientsecret", "client_secret", "client-secret",
    "passphrase",
)
_SECRET_KEY_SUFFIXES = ("secret", "password", "authorization", "credential", "credentials", "token")
_GH_TOKEN_PREFIXES = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_")
_API_KEY_SUFFIXES = ("api_key", "api-key", "apikey")
_EXACT_SECRET_KEYS = ("password", "client_secret", "client-secret", "clientsecret")


def _is_logical_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 96
        and value[0] in _ASCII_ALNUM
        and all(ch in _LOGICAL_REST for ch in value[1:])
    )


def _is_model_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 192
        and value[0] in _ASCII_ALNUM
        and all(ch in _MODEL_REST for ch in value[1:])
    )


def _is_secret_key(key: str) -> bool:
    lower = key.casefold()
    if any(sub in lower for sub in _SECRET_KEY_SUBSTRINGS):
        return True
    for suffix in _SECRET_KEY_SUFFIXES:
        if lower == suffix or lower.endswith("_" + suffix) or lower.endswith("-" + suffix):
            return True
    return False


def _is_word_boundary_before(text: str, idx: int) -> bool:
    return idx == 0 or not (text[idx - 1].isalnum() or text[idx - 1] == "_")


def _count_matching(text: str, start: int, allowed: frozenset[str]) -> int:
    pos = start
    end = len(text)
    while pos < end and text[pos] in allowed:
        pos += 1
    return pos - start


def _has_pem_private_key(lower: str) -> bool:
    start = 0
    marker = "-----begin "
    tail = "private key-----"
    while True:
        idx = lower.find(marker, start)
        if idx == -1:
            return False
        after = idx + len(marker)
        end = lower.find(tail, after)
        if end != -1 and all(("a" <= ch <= "z") or ch == " " for ch in lower[after:end]):
            return True
        start = idx + 1


def _has_prefixed_token(lower: str, prefix: str, allowed: frozenset[str], min_len: int) -> bool:
    start = 0
    plen = len(prefix)
    while True:
        idx = lower.find(prefix, start)
        if idx == -1:
            return False
        if _is_word_boundary_before(lower, idx) and _count_matching(lower, idx + plen, allowed) >= min_len:
            return True
        start = idx + 1


def _has_bearer_token(lower: str) -> bool:
    start = 0
    while True:
        idx = lower.find("bearer", start)
        if idx == -1:
            return False
        if _is_word_boundary_before(lower, idx):
            pos = idx + 6
            while pos < len(lower) and lower[pos].isspace():
                pos += 1
            if pos > idx + 6 and _count_matching(lower, pos, _BEARER_CHARS) >= 12:
                return True
        start = idx + 1


def _has_secret_assignment(lower: str) -> bool:
    length = len(lower)
    for sep_idx, ch in enumerate(lower):
        if ch not in ":=":
            continue
        key_end = sep_idx
        while key_end > 0 and lower[key_end - 1].isspace():
            key_end -= 1
        prefix_slice = lower[:key_end]
        matched_key = False
        for suffix in _API_KEY_SUFFIXES:
            if prefix_slice.endswith(suffix):
                kstart = key_end - len(suffix)
                while kstart > 0 and lower[kstart - 1] in _ASCII_ALNUM_UNDER:
                    kstart -= 1
                if _is_word_boundary_before(lower, kstart):
                    matched_key = True
                    break
        if not matched_key:
            for exact in _EXACT_SECRET_KEYS:
                if prefix_slice.endswith(exact) and _is_word_boundary_before(lower, key_end - len(exact)):
                    matched_key = True
                    break
        if not matched_key:
            continue
        val_start = sep_idx + 1
        while val_start < length and lower[val_start].isspace():
            val_start += 1
        if val_start < length and lower[val_start] in "'\"":
            val_start += 1
        if _count_matching(lower, val_start, _ASSIGN_VAL_CHARS) >= 4:
            return True
    return False


def _contains_secret_value(text: str) -> bool:
    lower = text.casefold()
    if _has_pem_private_key(lower):
        return True
    if _has_prefixed_token(lower, "sk-", _TOKEN_DASH_CHARS, 16):
        return True
    if _has_prefixed_token(lower, "aiza", _TOKEN_DASH_CHARS, 35):
        return True
    if any(_has_prefixed_token(lower, pref, _ASCII_ALNUM_LOWER, 20) for pref in _GH_TOKEN_PREFIXES):
        return True
    if _has_bearer_token(lower):
        return True
    return _has_secret_assignment(lower)


def require_secret_free(value: object, *, depth: int = 0) -> None:
    """Bound extension data and reject credential fields and recognizable secrets."""
    if depth > 8:
        raise ValueError("专员配置嵌套过深。")
    if isinstance(value, Mapping):
        if len(value) > 128:
            raise ValueError("专员配置对象条目过多。")
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 200:
                raise ValueError("专员配置字段名无效。")
            if _is_secret_key(key):
                raise ValueError("密钥请在系统设置中配置，专员只引用模型档位。")
            require_secret_free(item, depth=depth + 1)
    elif isinstance(value, list):
        if len(value) > 128:
            raise ValueError("专员配置列表条目过多。")
        for item in value:
            require_secret_free(item, depth=depth + 1)
    elif isinstance(value, str):
        if len(value) > 4096 or "\0" in value:
            raise ValueError("专员配置包含超长或无效文本。")
        if _contains_secret_value(value):
            raise ValueError("密钥请在系统设置中配置，专员只引用模型档位。")
    elif value is not None and (
        type(value) not in {bool, int, float} or (type(value) is float and not math.isfinite(value))
    ):
        raise ValueError("专员配置只能使用 JSON 值。")


def _object(value: object, label: str) -> dict:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label}必须为对象。")
    return dict(value)


def _strings(value: object, label: str, *, limit: int = 160, unique: bool = True) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() or len(item) > limit or any(ord(c) < 32 for c in item)
        for item in value
    ):
        raise ValueError(f"{label}必须为有效文本列表。")
    stripped = [item.strip() for item in value]
    return list(dict.fromkeys(stripped)) if unique else stripped


def _choice(value: object, options: tuple[str, ...], label: str) -> None:
    if value not in options:
        raise ValueError(f"{label}无效。")


def _number(value: object, low: float, high: float, label: str, *, integer: bool = False) -> None:
    if type(value) not in ({int} if integer else {int, float}) or not low <= value <= high:
        raise ValueError(f"{label}须在 {low:g} 到 {high:g} 之间。")


def _flag(value: object, label: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{label}必须为布尔值。")


def _workspace_paths(value: object, label: str, *, scope: bool = False) -> list[str]:
    paths = _strings(value, label, limit=512)
    for path in paths:
        candidate = path.removesuffix("/**") if scope else path
        parsed = PurePosixPath(candidate)
        if (not candidate or parsed.is_absolute() or ".." in parsed.parts or any(c in candidate for c in "\\:*?[]")
                or (not scope and parsed == PurePosixPath("."))):
            raise ValueError(f"{label}须为工作区相对路径。可写范围支持目录及其 /** 子树。")
    return paths


def effective_scope_paths(requested: Collection[str], defaults: Collection[str]) -> list[str]:
    """Restrict a ticket to the intersection of relative paths and directory subtrees."""
    if not defaults:
        return list(requested)
    permitted = [PurePosixPath(path.removesuffix("/**")).as_posix() for path in defaults]
    if not requested:
        return permitted
    intersection = []
    for raw_path in requested:
        path = PurePosixPath(raw_path.removesuffix("/**")).as_posix()
        for configured in permitted:
            if scope_contains(configured, path):
                intersection.append(path)
            elif scope_contains(path, configured):
                intersection.append(configured)
    return list(dict.fromkeys(intersection))


def merge_runtime_config(
    raw: object, *, current: OrganRuntimeConfig | None = None, profile: OrganCapabilityProfile,
    provider_profiles: Collection[str] = (),
) -> OrganRuntimeConfig:
    patch = _object(raw, "专员配置")
    require_secret_free(patch)
    merged = asdict(current or OrganRuntimeConfig())
    if patch.keys() - merged.keys():
        raise ValueError("包含未知的专员配置字段。")
    for key, value in patch.items():
        if key in _SECTIONS:
            section = _object(value, key)
            if section.keys() - merged[key].keys():
                raise ValueError(f"{key} 包含未知配置字段。")
            merged[key].update(section)
        else:
            merged[key] = value
    _number(merged["schema_version"], 1, 1, "专员配置版本", integer=True)
    _object(merged["extra"], "扩展配置")
    if len(json.dumps(merged, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 32768:
        raise ValueError("专员配置超过 32 KiB。请缩短扩展配置或白名单。")
    config = OrganRuntimeConfig.from_dict(merged)

    skills, mcp, memory, model, execution = config.skills, config.mcp, config.memory, config.model, config.execution
    modes = ("inherit_all", "scoped", "none")
    _choice(skills.mode, modes, "Skill 作用域")
    _choice(mcp.mode, modes, "MCP 作用域")
    skills.allowed_skills = _strings(skills.allowed_skills, "Skill 白名单")
    skills.preload_skills = _strings(skills.preload_skills, "预装 Skill")
    _number(skills.preload_char_budget, 0, 8000, "Skill 预装字符预算", integer=True)
    mcp.allowed_servers = _strings(mcp.allowed_servers, "MCP 服务白名单")
    tool_map = _object(mcp.allowed_tools, "MCP 工具白名单")
    mcp.allowed_tools = {server: _strings(tools, "MCP 工具白名单") for server, tools in tool_map.items()}
    if any(not _is_logical_name(server) for server in (*mcp.allowed_servers, *mcp.allowed_tools)):
        raise ValueError("MCP 服务标识无效。")
    _flag(mcp.read_only_only, "MCP 强制只读")

    for key in ("inherit_user_profile", "inherit_project_context", "private_memory"):
        _flag(getattr(memory, key), key)
    memory.shared_namespaces = _strings(memory.shared_namespaces, "共享记忆名称")
    if any(not _is_logical_name(name.removeprefix("shared:")) for name in memory.shared_namespaces):
        raise ValueError("共享记忆只能绑定有效的小组名称。")
    _choice(memory.recall_mode, ("inject_only", "on_demand_tool"), "记忆召回模式")
    _choice(memory.write_policy, ("none", "nightly_distill", "private_direct"), "记忆写入策略")
    if memory.write_policy == "private_direct" and (
        not memory.private_memory or profile != OrganCapabilityProfile.ENGINEERING_SANDBOX
    ):
        raise ValueError("直接写记忆需要沙箱工程模板并开启专员私有记忆。")
    _number(memory.context_token_budget, 0, 8000, "记忆上下文预算", integer=True)

    if model.provider_profile is not None and (
        not isinstance(model.provider_profile, str) or model.provider_profile not in provider_profiles
    ):
        raise ValueError("模型档位不存在，请从系统设置的档位中选择。")
    if model.temperature is not None:
        _number(model.temperature, 0, 2, "模型温度")
    if model.reasoning_effort is not None:
        _choice(model.reasoning_effort, ("low", "medium", "high"), "推理强度")
    for name in (model.model, execution.cli_model):
        if name is not None and not _is_model_name(name):
            raise ValueError("模型标识无效。")
    if execution.max_steps is not None:
        _number(execution.max_steps, 1, 300, "最大步数", integer=True)
    if execution.timeout_sec is not None:
        _number(execution.timeout_sec, 10, 3600, "执行超时")
    if execution.allow_web_search is not None:
        _flag(execution.allow_web_search, "联网搜索")
    execution.disallowed_tools = _strings(execution.disallowed_tools, "禁用工具")
    execution.extra_approval_tools = _strings(execution.extra_approval_tools, "额外审批工具")
    execution.default_scope_paths = _workspace_paths(execution.default_scope_paths, "默认可写范围", scope=True)
    execution.pinned_reference_files = _workspace_paths(execution.pinned_reference_files, "固定参考文件")
    if execution.default_verify_command is not None and (
        not isinstance(execution.default_verify_command, str) or not execution.default_verify_command.strip()
    ):
        raise ValueError("默认验收命令须为非空文本。")
    if not isinstance(execution.output_style_hint, str):
        raise ValueError("输出格式提示须为文本。")
    execution.cli_extra_args = _strings(execution.cli_extra_args, "CLI 附加参数", unique=False)
    return config
