"""Typed runtime configuration parser consolidating HUMAN_AGENT_* environment switches."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass

from human_agent.contracts import ContextWindowPolicy

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _parse_csv(raw: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True, slots=True)
class FrozenSubsystemSwitches:
    """Feature switches for frozen or high-stage optional subsystems (see docs/README.md)."""

    im_gateway_enabled: bool = True
    cognition_decisions_enabled: bool = True
    phase67_enabled: bool = True
    phase5_disabled: frozenset[str] = frozenset()
    global_delivery_mode: str = "enforce"

    @property
    def skills_learning_enabled(self) -> bool:
        return self.phase67_enabled and self.cognition_decisions_enabled


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    """Single source of truth for bootstrap environment configuration."""

    # Mainline context & model settings
    context_epoch_mode: str
    window_policy: ContextWindowPolicy
    local_encoder_path: str
    fast_review_skip: bool
    disable_user_skills: bool
    openai_api_key: str | None
    openai_base_url: str
    sleep_model: str
    model_rates: dict[str, object]

    # Delivery, sandbox, worktree & specialist settings
    auto_repair: bool
    max_parallel_steps: int
    verifier_enabled: bool
    verifier_timeout_sec: int
    sandbox_backend: str
    worktree_backend: str
    regression_suite: str
    enable_cli_organs: bool
    auto_spawn_organ: str
    auto_spawn_cli: bool

    # Proactive sensor & scheduler settings
    proactive_logs: tuple[str, ...]
    proactive_test_reports: tuple[str, ...]
    proactive_webhook_token: str
    proactive_interval_sec: int

    # Frozen / optional subsystem switches
    frozen: FrozenSubsystemSwitches

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        is_desktop: bool = False,
    ) -> RuntimeConfig:
        source = os.environ if env is None else env

        raw_epoch = source.get("HUMAN_AGENT_CONTEXT_EPOCH_MODE", "on").strip().lower()
        context_epoch_mode = raw_epoch if raw_epoch in {"on", "shadow", "off"} else "on"

        raw_win = source.get("HUMAN_AGENT_MODEL_CONTEXT_WINDOW", "").strip()
        try:
            model_window = max(4000, int(raw_win)) if raw_win else 32000
        except ValueError:
            model_window = 32000
        window_policy = ContextWindowPolicy(model_window=model_window)

        rates = json.loads(source.get("HUMAN_AGENT_MODEL_RATES") or "{}")
        if not isinstance(rates, dict):
            raise ValueError("请检查 HUMAN_AGENT_MODEL_RATES 的模型单价表。")

        global_delivery_mode = source.get("HUMAN_AGENT_GLOBAL_DELIVERY", "enforce")
        if global_delivery_mode not in {"off", "shadow", "enforce"}:
            raise ValueError("请检查 HUMAN_AGENT_GLOBAL_DELIVERY 配置。")

        sandbox_backend = source.get("HUMAN_AGENT_SANDBOX", "auto")
        desktop_flag = is_desktop or source.get("HUMAN_AGENT_DESKTOP") == "1"
        default_cli = "0" if desktop_flag else "1"
        raw_interval = source.get("HUMAN_AGENT_PROACTIVE_INTERVAL_SEC", "")
        proactive_interval_sec = max(5, int(raw_interval)) if raw_interval.isdecimal() else 60
        raw_parallel = source.get("HUMAN_AGENT_MAX_PARALLEL_STEPS", "").strip()
        try:
            max_parallel_steps = min(6, max(1, int(raw_parallel))) if raw_parallel else 3
        except ValueError:
            max_parallel_steps = 3
        verifier_enabled = source.get("HUMAN_AGENT_VERIFIER_ENABLED", "1").strip().lower() not in _FALSY
        raw_v_timeout = source.get("HUMAN_AGENT_VERIFIER_TIMEOUT_SEC", "").strip()
        try:
            verifier_timeout_sec = min(180, max(10, int(raw_v_timeout))) if raw_v_timeout else 60
        except ValueError:
            verifier_timeout_sec = 60

        frozen = FrozenSubsystemSwitches(
            im_gateway_enabled=source.get("HUMAN_AGENT_ENABLE_IM_GATEWAY", "1").strip().lower() not in _FALSY,
            cognition_decisions_enabled=source.get("HUMAN_AGENT_DECISIONS", "1") != "0",
            phase67_enabled=source.get("HUMAN_AGENT_PHASE67", "1") != "0",
            phase5_disabled=frozenset(
                v.strip() for v in source.get("HUMAN_AGENT_PHASE5_DISABLE", "").split(",")
            ),
            global_delivery_mode=global_delivery_mode,
        )

        return cls(
            context_epoch_mode=context_epoch_mode,
            window_policy=window_policy,
            local_encoder_path=source.get("HUMAN_AGENT_LOCAL_ENCODER", "").strip(),
            fast_review_skip=source.get("HUMAN_AGENT_FAST_REVIEW", "1").strip().lower() in _TRUTHY,
            disable_user_skills=source.get("HUMAN_AGENT_DISABLE_USER_SKILLS", "0") == "1",
            openai_api_key=source.get("OPENAI_API_KEY", "").strip() or None,
            openai_base_url=source.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            sleep_model=source.get("OPENAI_SLEEP_MODEL") or source.get("OPENAI_MODEL", "gpt-4o-mini"),
            model_rates=rates,
            auto_repair=source.get("HUMAN_AGENT_AUTO_REPAIR", "1") != "0",
            max_parallel_steps=max_parallel_steps,
            verifier_enabled=verifier_enabled,
            verifier_timeout_sec=verifier_timeout_sec,
            sandbox_backend=sandbox_backend,
            worktree_backend=source.get("HUMAN_AGENT_WORKTREE_BACKEND", "snapshot" if is_desktop else "auto"),
            regression_suite=(
                source.get("HUMAN_AGENT_REGRESSION_SUITE", "") if sandbox_backend == "docker" else ""
            ),
            enable_cli_organs=source.get("HUMAN_AGENT_ENABLE_CLI_ORGANS", default_cli) == "1",
            auto_spawn_organ=source.get("HUMAN_AGENT_AUTO_SPAWN_ORGAN", "auto").strip().lower(),
            auto_spawn_cli=source.get("HUMAN_AGENT_AUTO_SPAWN_CLI", "0") == "1",
            proactive_logs=_parse_csv(source.get("HUMAN_AGENT_PROACTIVE_LOGS", "logs/application.log")),
            proactive_test_reports=_parse_csv(source.get("HUMAN_AGENT_PROACTIVE_TEST_REPORTS", "test-results.json")),
            proactive_webhook_token=source.get("HUMAN_AGENT_PROACTIVE_WEBHOOK_TOKEN", ""),
            proactive_interval_sec=proactive_interval_sec,
            frozen=frozen,
        )
