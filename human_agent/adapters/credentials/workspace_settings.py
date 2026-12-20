"""Workspace-level system settings adapter (.env + live hot-reload + connectivity checks)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any
from urllib.parse import urlsplit

import httpx

from human_agent.contracts import ModelProfileCredentials
from human_agent.ports import RuntimeSettingsPort

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SANDBOX_CHOICES = frozenset({"auto", "native", "docker", "microvm"})
_WORKTREE_CHOICES = frozenset({"auto", "git", "snapshot"})
_AUTO_SPAWN_CHOICES = frozenset({"auto", "off"})


@dataclass(frozen=True, slots=True)
class _ProviderEnvSpec:
    provider_id: str
    label: str
    description: str
    model_env: str
    base_url_env: str
    api_key_env: str
    default_model: str
    default_base_url: str


_PROVIDER_SPECS: tuple[_ProviderEnvSpec, ...] = (
    _ProviderEnvSpec(
        provider_id="primary",
        label="主模型网关（Supervisor 大脑 / 内置专员）",
        description="驱动总管大脑、代码专员、检索专员与睡眠记忆整理的默认 OpenAI 兼容网关。",
        model_env="OPENAI_MODEL",
        base_url_env="OPENAI_BASE_URL",
        api_key_env="OPENAI_API_KEY",
        default_model="gpt-4o-mini",
        default_base_url="https://api.openai.com/v1",
    ),
    _ProviderEnvSpec(
        provider_id="claude",
        label="Claude Code 专员",
        description="独立工作树代码专员，留空密钥或地址时自动回退至主模型网关配置。",
        model_env="HUMAN_AGENT_CLAUDE_MODEL",
        base_url_env="HUMAN_AGENT_CLAUDE_BASE_URL",
        api_key_env="HUMAN_AGENT_CLAUDE_API_KEY",
        default_model="",
        default_base_url="",
    ),
    _ProviderEnvSpec(
        provider_id="codex",
        label="Codex 专员",
        description="异步测试与重构专员，留空密钥或地址时自动回退至主模型网关配置。",
        model_env="HUMAN_AGENT_CODEX_MODEL",
        base_url_env="HUMAN_AGENT_CODEX_BASE_URL",
        api_key_env="HUMAN_AGENT_CODEX_API_KEY",
        default_model="",
        default_base_url="",
    ),
    _ProviderEnvSpec(
        provider_id="opencode",
        label="OpenCode 专员",
        description="轻量级多模型代码专员，留空密钥或地址时自动回退至主模型网关配置。",
        model_env="HUMAN_AGENT_OPENCODE_MODEL",
        base_url_env="HUMAN_AGENT_OPENCODE_BASE_URL",
        api_key_env="HUMAN_AGENT_OPENCODE_API_KEY",
        default_model="",
        default_base_url="",
    ),
)

_PROVIDER_BY_ID: dict[str, _ProviderEnvSpec] = {spec.provider_id: spec for spec in _PROVIDER_SPECS}


def _validate_url(value: str, *, allow_empty: bool = False) -> str:
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("网关地址不能为空。")
    if len(cleaned) > 4096 or any(ord(char) < 32 for char in cleaned):
        raise ValueError("网关地址包含无效字符。")
    parsed = urlsplit(cleaned)
    if (
        (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS))
        or not parsed.hostname
        or parsed.port == 0
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("模型网关需要 https:// 安全地址；明文 http:// 仅支持本机回环地址。")
    return cleaned.rstrip("/")


def _validate_text(value: Any, *, field_name: str, max_len: int = 512) -> str:
    if not isinstance(value, str) or len(value) > max_len or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{field_name}包含无效文本或长度超限。")
    return value.strip()


def _validate_secret(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 8192 or any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        raise ValueError("API Key 包含非法空白或控制字符。")
    return value


def _mask_secret(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "••••••••"
    return f"{value[:4]}••••{value[-4:]}"


def _format_env_value(value: str) -> str:
    if any(ch in value for ch in (" ", "#", "'", '"', "$")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _update_dotenv(env_path: Path, updates: dict[str, str | None]) -> None:
    """Atomically update keys in `.env`, preserving comments and unrelated variables."""
    if env_path.is_symlink():
        raise ValueError(".env 文件不能是符号链接。")
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    pending = dict(updates)
    out_lines: list[str] = []

    for raw in existing_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out_lines.append(raw)
            continue
        key, _ = stripped.split("=", 1)
        k = key.strip()
        if k in pending:
            val = pending.pop(k)
            if val is not None:
                out_lines.append(f"{k}={_format_env_value(val)}")
        else:
            out_lines.append(raw)

    for k, val in pending.items():
        if val is not None:
            out_lines.append(f"{k}={_format_env_value(val)}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=env_path.parent, encoding="utf-8", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write("\n".join(out_lines) + ("\n" if out_lines else ""))
            stream.flush()
            os.fsync(stream.fileno())
            os.chmod(temp, 0o600)
            stream.close()
            os.replace(temp, env_path)
        finally:
            temp.unlink(missing_ok=True)


class WorkspaceSystemSettings:
    """Manages workspace LLM gateway, specialist isolation, and skill root settings."""

    @staticmethod
    def provider_profile_ids() -> tuple[str, ...]:
        return tuple(_PROVIDER_BY_ID)

    def __init__(
        self,
        workspace_dir: Path,
        *,
        on_llm_reconfigured: Callable[[str | None, str | None, str | None], None] | None = None,
        on_policy_updated: Callable[[dict[str, Any]], None] | None = None,
        desktop_settings: RuntimeSettingsPort | None = None,
        provider_status: Callable[[], str] | None = None,
    ) -> None:
        self._workspace_dir = workspace_dir.resolve()
        self._env_path = self._workspace_dir / ".env"
        self._on_llm_reconfigured = on_llm_reconfigured
        self._on_policy_updated = on_policy_updated
        self._desktop_settings = desktop_settings
        self._provider_status = provider_status
        self._lock = RLock()

    def set_policy_callback(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        with self._lock:
            self._on_policy_updated = callback

    def _read_provider(self, spec: _ProviderEnvSpec) -> dict[str, Any]:
        if spec.provider_id == "primary" and self._desktop_settings is not None:
            pub = self._desktop_settings.read_public()
            return {
                "provider_id": spec.provider_id,
                "label": spec.label,
                "description": spec.description,
                "model": str(pub.get("model") or spec.default_model),
                "base_url": str(pub.get("base_url") or spec.default_base_url),
                "api_key_configured": bool(pub.get("api_key_configured")),
                "api_key_masked": str(pub.get("api_key_masked") or ""),
                "supports_empty_fallback": False,
            }

        raw_key = os.getenv(spec.api_key_env, "").strip()
        raw_url = os.getenv(spec.base_url_env, "").strip() or spec.default_base_url
        raw_model = os.getenv(spec.model_env, "").strip() or spec.default_model
        return {
            "provider_id": spec.provider_id,
            "label": spec.label,
            "description": spec.description,
            "model": raw_model,
            "base_url": raw_url,
            "api_key_configured": bool(raw_key),
            "api_key_masked": _mask_secret(raw_key),
            "supports_empty_fallback": spec.provider_id != "primary",
        }

    def resolve_model_profile(self, profile_id: str) -> ModelProfileCredentials:
        spec = _PROVIDER_BY_ID.get(profile_id)
        if spec is None:
            raise ValueError("模型档位不存在，请在系统设置中重新选择。")
        with self._lock:
            if profile_id == "primary" and self._desktop_settings is not None:
                config, key, _ = self._desktop_settings.active()
                url, model = config.base_url, config.model
            else:
                key = os.getenv(spec.api_key_env, "").strip()
                url = os.getenv(spec.base_url_env, "").strip() or spec.default_base_url
                model = os.getenv(spec.model_env, "").strip() or spec.default_model
        if not url:
            raise ValueError("所选模型档位缺少网关地址，请在系统设置中补全配置。")
        # Keep the workspace's existing .env gateway compatible with the supervisor.
        url = url.rstrip("/") if profile_id == "primary" and self._desktop_settings is None else _validate_url(url)
        if not key and profile_id == "primary" and self._desktop_settings is not None and urlsplit(url).hostname in _LOCAL_HOSTS:
            key = "local"
        if not key:
            raise ValueError("所选模型档位缺少 API Key，请在系统设置中补全凭证。")
        return ModelProfileCredentials(key, url, model)

    def validate_specialist_secrets(self, payload: Mapping) -> None:
        """Reject configured credentials even when pasted into an ordinary metadata field."""
        with self._lock:
            keys = {os.getenv(spec.api_key_env, "").strip() for spec in _PROVIDER_SPECS}
            if self._desktop_settings is not None:
                _, key, _ = self._desktop_settings.active()
                keys.add(key or "")
        keys.discard("")
        if not keys:
            return
        pending = [payload]
        while pending:
            item = pending.pop()
            if isinstance(item, Mapping):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
            elif isinstance(item, str) and any(key == item or (len(key) >= 8 and key in item) for key in keys):
                raise ValueError("专员配置中含有系统模型凭证。请改用模型档位。")

    def read_public(self) -> dict[str, Any]:
        with self._lock:
            sandbox = os.getenv("HUMAN_AGENT_SANDBOX", "auto").strip().lower()
            if sandbox not in _SANDBOX_CHOICES:
                sandbox = "auto"
            worktree_backend = os.getenv("HUMAN_AGENT_WORKTREE_BACKEND", "auto").strip().lower()
            if worktree_backend not in _WORKTREE_CHOICES:
                worktree_backend = "auto"
            auto_spawn = os.getenv("HUMAN_AGENT_AUTO_SPAWN_ORGAN", "auto").strip().lower()
            if auto_spawn not in _AUTO_SPAWN_CHOICES:
                auto_spawn = "auto"
            skills_dirs = os.getenv("HUMAN_AGENT_SKILLS_DIRS", "").strip()
            fast_review_skip = os.getenv("HUMAN_AGENT_FAST_REVIEW", "").strip().lower() in {"1", "true", "yes", "on"}
            pre_dispatch_intuition = (
                os.getenv("HUMAN_AGENT_PRE_DISPATCH_INTUITION", "1").strip().lower()
                not in {"0", "false", "no", "off"}
            )
            active_provider = self._provider_status() if self._provider_status else ""

            return {
                "desktop_mode": self._desktop_settings is not None,
                "active_provider": active_provider,
                "providers": [self._read_provider(spec) for spec in _PROVIDER_SPECS],
                "agent_policy": {
                    "sandbox": sandbox,
                    "worktree_backend": worktree_backend,
                    "auto_spawn": auto_spawn,
                    "spinal_guard_enforced": True,
                    "trial_promotion_threshold": 2,
                    "skills_dirs": skills_dirs,
                    "fast_review_skip": fast_review_skip,
                    "pre_dispatch_intuition": pre_dispatch_intuition,
                },
            }

    def save(self, changes: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(changes, dict):
            raise ValueError("设置数据必须是 JSON 对象。")
        allowed_top = {"providers", "agent_policy"}
        unknown_top = set(changes) - allowed_top
        if unknown_top:
            raise ValueError(f"包含未识别的设置分组：{', '.join(sorted(unknown_top))}")

        with self._lock:
            env_updates: dict[str, str | None] = {}
            restart_required = False
            primary_reconfig: dict[str, str | None] = {}

            providers_in = changes.get("providers")
            if providers_in is not None:
                if not isinstance(providers_in, list):
                    raise ValueError("providers 字段必须是数组。")
                for item in providers_in:
                    if not isinstance(item, dict):
                        raise ValueError("provider 配置项必须是对象。")
                    pid = str(item.get("provider_id") or "").strip()
                    spec = _PROVIDER_BY_ID.get(pid)
                    if spec is None:
                        raise ValueError(f"不支持的模型提供方：{pid}")

                    if pid == "primary" and self._desktop_settings is not None:
                        desktop_patch: dict[str, Any] = {}
                        if "base_url" in item:
                            desktop_patch["base_url"] = _validate_url(str(item["base_url"]), allow_empty=False)
                        if "model" in item:
                            model_val = _validate_text(item["model"], field_name="模型名称", max_len=192)
                            if not model_val:
                                raise ValueError("主模型名称不能为空。")
                            desktop_patch["model"] = model_val
                        if item.get("clear_api_key") is True:
                            desktop_patch["clear_api_key"] = True
                        elif isinstance(item.get("api_key"), str) and item["api_key"].strip():
                            desktop_patch["api_key"] = _validate_secret(item["api_key"].strip())
                        if desktop_patch:
                            res = self._desktop_settings.save(desktop_patch)
                            restart_required = restart_required or bool(res.get("restart_required"))
                        continue

                    allow_empty = pid != "primary"
                    if "model" in item:
                        model_val = _validate_text(item["model"], field_name="模型名称", max_len=192)
                        if not allow_empty and not model_val:
                            raise ValueError("主模型名称不能为空。")
                        env_updates[spec.model_env] = model_val or None
                        if pid == "primary":
                            primary_reconfig["model"] = model_val

                    if "base_url" in item:
                        url_val = _validate_url(str(item["base_url"]), allow_empty=allow_empty)
                        env_updates[spec.base_url_env] = url_val or None
                        if pid == "primary":
                            primary_reconfig["base_url"] = url_val

                    if item.get("clear_api_key") is True:
                        env_updates[spec.api_key_env] = None
                        if pid == "primary":
                            primary_reconfig["api_key"] = ""
                    elif "api_key" in item and isinstance(item["api_key"], str) and item["api_key"].strip():
                        secret_val = _validate_secret(item["api_key"].strip())
                        env_updates[spec.api_key_env] = secret_val
                        if pid == "primary":
                            primary_reconfig["api_key"] = secret_val

            policy_updates: dict[str, Any] = {}
            policy_in = changes.get("agent_policy")
            if policy_in is not None:
                if not isinstance(policy_in, dict):
                    raise ValueError("agent_policy 字段必须是对象。")
                if "sandbox" in policy_in:
                    sb = _validate_text(policy_in["sandbox"], field_name="沙箱模式", max_len=32).lower()
                    if sb not in _SANDBOX_CHOICES:
                        raise ValueError("请选择有效的沙箱模式（auto / native / microvm / docker）。")
                    if self._desktop_settings is not None:
                        res = self._desktop_settings.save({"sandbox": sb})
                        restart_required = restart_required or bool(res.get("restart_required"))
                    else:
                        env_updates["HUMAN_AGENT_SANDBOX"] = sb

                if "worktree_backend" in policy_in:
                    wb = _validate_text(policy_in["worktree_backend"], field_name="隔离后端", max_len=32).lower()
                    if wb not in _WORKTREE_CHOICES:
                        raise ValueError("请选择有效的工作区隔离后端（auto / git / snapshot）。")
                    env_updates["HUMAN_AGENT_WORKTREE_BACKEND"] = wb

                if "auto_spawn" in policy_in:
                    sp = _validate_text(policy_in["auto_spawn"], field_name="自动孵化策略", max_len=32).lower()
                    if sp not in _AUTO_SPAWN_CHOICES:
                        raise ValueError("自动孵化策略必须是 auto 或 off。")
                    env_updates["HUMAN_AGENT_AUTO_SPAWN_ORGAN"] = sp

                if "skills_dirs" in policy_in:
                    dirs_val = _validate_text(policy_in["skills_dirs"], field_name="技能扫描目录", max_len=2048)
                    env_updates["HUMAN_AGENT_SKILLS_DIRS"] = dirs_val or None

                if "fast_review_skip" in policy_in:
                    if not isinstance(policy_in["fast_review_skip"], bool):
                        raise ValueError("快通道免复核开关必须是布尔值。")
                    env_updates["HUMAN_AGENT_FAST_REVIEW"] = "1" if policy_in["fast_review_skip"] else "0"
                    policy_updates["fast_review_skip"] = policy_in["fast_review_skip"]

                if "pre_dispatch_intuition" in policy_in:
                    if not isinstance(policy_in["pre_dispatch_intuition"], bool):
                        raise ValueError("事前直觉开关必须是布尔值。")
                    env_updates["HUMAN_AGENT_PRE_DISPATCH_INTUITION"] = (
                        "1" if policy_in["pre_dispatch_intuition"] else "0"
                    )
                    policy_updates["pre_dispatch_intuition"] = policy_in["pre_dispatch_intuition"]

            if env_updates:
                for key, val in env_updates.items():
                    if val is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = val
                if self._desktop_settings is None:
                    _update_dotenv(self._env_path, env_updates)

            if policy_updates and self._on_policy_updated is not None:
                self._on_policy_updated(policy_updates)

            if primary_reconfig and self._on_llm_reconfigured is not None:
                self._on_llm_reconfigured(
                    primary_reconfig.get("api_key"),
                    primary_reconfig.get("base_url"),
                    primary_reconfig.get("model"),
                )

            snapshot = self.read_public()
            snapshot["restart_required"] = restart_required
            return snapshot

    async def test_connection(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象。")
        provider_id = str(payload.get("provider_id") or "primary").strip()
        spec = _PROVIDER_BY_ID.get(provider_id)
        if spec is None:
            raise ValueError(f"不支持的模型提供方：{provider_id}")

        raw_url = payload.get("base_url")
        if isinstance(raw_url, str) and raw_url.strip():
            target_url = _validate_url(raw_url, allow_empty=False)
        else:
            fallback_url = self._read_provider(spec)["base_url"] or os.getenv("OPENAI_BASE_URL", "").strip()
            target_url = _validate_url(str(fallback_url), allow_empty=False)

        raw_key = payload.get("api_key")
        if isinstance(raw_key, str) and raw_key.strip():
            api_key = _validate_secret(raw_key.strip())
        else:
            api_key = os.getenv(spec.api_key_env, "").strip() or os.getenv("OPENAI_API_KEY", "").strip()

        headers: dict[str, str] = {"User-Agent": "HumanAgent/2.0"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
            if "anthropic" in target_url.lower():
                headers["x-api-key"] = api_key
                headers["anthropic-version"] = "2023-06-01"

        probe_url = f"{target_url}/models"
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=8.0) as client:
                response = await client.get(probe_url, headers=headers)
            latency_ms = int((time.monotonic() - started) * 1000)
            if 200 <= response.status_code < 300:
                return {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "status_code": response.status_code,
                    "detail": f"已连通 · {latency_ms}ms",
                }
            if response.status_code in (401, 403):
                return {
                    "ok": False,
                    "latency_ms": latency_ms,
                    "status_code": response.status_code,
                    "detail": f"鉴权失败 (HTTP {response.status_code})",
                }
            return {
                "ok": False,
                "latency_ms": latency_ms,
                "status_code": response.status_code,
                "detail": f"网关响应异常 (HTTP {response.status_code})",
            }
        except httpx.TimeoutException:
            latency_ms = int((time.monotonic() - started) * 1000)
            return {
                "ok": False,
                "latency_ms": latency_ms,
                "status_code": None,
                "detail": "连接超时（8s）",
            }
        except httpx.HTTPError as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            return {
                "ok": False,
                "latency_ms": latency_ms,
                "status_code": None,
                "detail": f"网络不可达：{exc.__class__.__name__}",
            }
