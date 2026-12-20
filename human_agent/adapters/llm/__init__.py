"""LLM adapter namespace and multi-provider factory."""

from __future__ import annotations

import os
from typing import Any, Callable

from human_agent.contracts import ContextWindowPolicy

from .openai_compat import OpenAICompatClient

PROVIDER_DEFAULT_BASE_URLS: dict[str, str] = {
    "openai_compat": "https://api.openai.com/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "glm": "https://open.bigmodel.cn/api/paas/v4",
}

PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "openai_compat": "gpt-4o-mini",
    "ollama": "qwen2.5:14b",
    "deepseek": "deepseek-chat",
    "zhipu": "glm-4.5",
    "glm": "glm-4.5",
}


def build_llm_client(
    *,
    provider: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    on_trace: Callable[[dict[str, Any]], None] | None = None,
    on_delta: Callable[[dict[str, Any]], None] | None = None,
    context_window_policy: ContextWindowPolicy | None = None,
) -> OpenAICompatClient:
    """Resolve `HUMAN_AGENT_LLM_PROVIDER` presets and build an LLM adapter instance.

    Returns `OpenAICompatClient` in all modes so `reconfigure(...)` and `provider_name`
    remain uniform across live providers and explicit offline (`heuristic`) mode.
    """
    selected = (
        provider if provider is not None else os.getenv("HUMAN_AGENT_LLM_PROVIDER", "openai_compat")
    ).strip().lower() or "openai_compat"
    if selected == "heuristic":
        return OpenAICompatClient(
            api_key="",
            base_url=base_url or PROVIDER_DEFAULT_BASE_URLS["openai_compat"],
            model=model or PROVIDER_DEFAULT_MODELS["openai_compat"],
            on_trace=on_trace,
            on_delta=on_delta,
            context_window_policy=context_window_policy,
        )
    if selected not in PROVIDER_DEFAULT_BASE_URLS:
        raise ValueError(
            f"Unsupported HUMAN_AGENT_LLM_PROVIDER={selected!r}. "
            f"Expected one of: {', '.join(sorted((*PROVIDER_DEFAULT_BASE_URLS, 'heuristic')))}"
        )
    resolved_base_url = (
        base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "").strip()
    ) or PROVIDER_DEFAULT_BASE_URLS[selected]
    resolved_model = (
        model if model is not None else os.getenv("OPENAI_MODEL", "").strip()
    ) or PROVIDER_DEFAULT_MODELS[selected]
    resolved_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "").strip()
    if selected == "ollama" and not resolved_key:
        resolved_key = "local"
    return OpenAICompatClient(
        api_key=resolved_key or None,
        base_url=resolved_base_url,
        model=resolved_model,
        on_trace=on_trace,
        on_delta=on_delta,
        context_window_policy=context_window_policy,
    )


__all__ = [
    "OpenAICompatClient",
    "PROVIDER_DEFAULT_BASE_URLS",
    "PROVIDER_DEFAULT_MODELS",
    "build_llm_client",
]
