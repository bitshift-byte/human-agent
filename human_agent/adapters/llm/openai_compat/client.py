"""Default OpenAI-compatible adapter reusing the official `openai.AsyncOpenAI` SDK."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Callable

import httpx
from openai import APIError, AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from pydantic import ValidationError

from human_agent.adapters.llm.heuristic_brain import HeuristicBrainClient
from human_agent.contracts import (
    ActionType, BrainDecision, BrainReviewAction, BrainReviewDecision, DesktopSnapshot, OrganReportPacket,
    TopicRouteDecision, TopicSummary,
)

from .prompt_codec import (
    build_messages, build_review_messages, build_router_messages, build_tools, parse_response,
    parse_review_response, parse_route_response,
)

logger = logging.getLogger(__name__)

TraceCallback = Callable[[dict[str, Any]], None]
DeltaCallback = Callable[[dict[str, Any]], None]

_DELTA_MIN_CHARS = 16
_DELTA_MAX_WAIT_SEC = 0.05


class _DraftStream:
    """Coalesce token deltas into display-only draft events; the final decision stays authoritative."""

    def __init__(self, sink: DeltaCallback) -> None:
        self._sink = sink
        self._buffer = ""
        self._last_flush = time.monotonic()
        self._emitted = False

    def _send(self, payload: dict[str, Any]) -> None:
        try:
            self._sink(payload)
        except Exception:
            pass  # A display observer must never break the decision.

    def text(self, piece: str) -> None:
        self._buffer += piece
        if len(self._buffer) >= _DELTA_MIN_CHARS or time.monotonic() - self._last_flush >= _DELTA_MAX_WAIT_SEC:
            self.flush()

    def flush(self) -> None:
        if self._buffer:
            self._send({"text": self._buffer})
            self._buffer = ""
            self._emitted = True
        self._last_flush = time.monotonic()

    def reset(self) -> None:
        self._buffer = ""
        if self._emitted:
            self._send({"reset": True})
            self._emitted = False


def _assemble_completion(chunks_text: list[str], calls: dict[int, dict], finish: str | None, refusal: str | None) -> ChatCompletion:
    message: dict[str, Any] = {"role": "assistant", "content": "".join(chunks_text) or None}
    if refusal:
        message["refusal"] = refusal
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return ChatCompletion.model_validate({
        "id": "stream", "object": "chat.completion", "created": 0, "model": "stream",
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
    })


def _paired_calls(message: ChatCompletionMessage) -> bool:
    calls = message.tool_calls or []
    ids = [call.id for call in calls]
    return (
        bool(calls)
        and len(set(ids)) == len(ids)
        and all(call.type == "function" and call.id.strip() and call.function.name.strip() for call in calls)
    )


def _first_choice(response: ChatCompletion) -> Choice:
    # The SDK constructs models without full validation by default.
    if not isinstance(response, ChatCompletion) or not isinstance(response.choices, list) or not response.choices:
        raise ValueError("网关未返回可用的 choices")
    item = response.choices[0]
    try:
        raw = item.model_dump(exclude_unset=True, warnings=False) if isinstance(item, Choice) else item
        return Choice.model_validate(raw)
    except ValidationError as exc:
        path = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
        raise ValueError(f"网关回复字段无效（choices[0].{path}）") from None


def _repair_feedback(message: ChatCompletionMessage | None, reason: str) -> list[dict]:
    feedback = f"本轮操作尚未提交。{reason}。请根据原始请求重新回答，需要操作时重新提交完整的工具调用。"
    if message is None or not _paired_calls(message):
        # A missing or ambiguous call ID cannot be used in a tool-result message.
        return [{"role": "user", "content": feedback}]
    calls = message.tool_calls or []
    return [
        {
            "role": "assistant",
            "content": message.content,
            "tool_calls": [call.model_dump(include={"id", "type", "function"}) for call in calls],
        },
        *[{"role": "tool", "tool_call_id": call.id, "content": feedback} for call in calls],
    ]


class OpenAICompatClient:
    """Reuses `openai.AsyncOpenAI` (connection pooling + retries) with trace telemetry & offline fallback."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        router_model: str | None = None,
        timeout_sec: float = 30.0,
        on_trace: TraceCallback | None = None,
        on_delta: DeltaCallback | None = None,
    ) -> None:
        self._api_key = (api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")).strip()
        self._base_url = (
            base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self._model = (model if model is not None else os.getenv("OPENAI_MODEL", "gpt-4o-mini")).strip()
        self._router_model = (
            router_model if router_model is not None else os.getenv("OPENAI_ROUTER_MODEL", "")
        ).strip() or self._model
        self._timeout = timeout_sec
        self._on_trace = on_trace
        self._on_delta = on_delta
        self._fallback = HeuristicBrainClient()
        self._async_http = httpx.AsyncClient(
            trust_env=False,
            timeout=self._timeout,
            headers={"User-Agent": "HumanAgent/2.0"},
        )
        self._client = (
            AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                http_client=self._async_http,
                max_retries=2,
            )
            if self._api_key
            else None
        )

    @property
    def provider_name(self) -> str:
        if not self._api_key:
            return self._fallback.provider_name
        return f"openai-sdk ({self._model} @ {self._base_url})"

    @property
    def review_enabled(self) -> bool:
        return self._client is not None

    async def review_organ_result(
        self, packet: OrganReportPacket, allowed_actions: frozenset[BrainReviewAction],
        available_organs: list[dict[str, str]],
    ) -> BrainReviewDecision:
        if self._client is None:
            raise RuntimeError("Specialist review requires the configured brain model")
        response = await self._client.with_options(max_retries=0, timeout=max(self._timeout, 110.0)).chat.completions.create(
            model=self._model, messages=build_review_messages(packet, allowed_actions, available_organs),
            temperature=0.1,
        )
        return parse_review_response(_first_choice(response).message.content or "")

    async def route_topic(
        self, current_input: str, topics: list[TopicSummary],
    ) -> TopicRouteDecision | None:
        if self._client is None or not topics:
            return None
        messages = build_router_messages(current_input, topics)
        valid_ids = {item.topic_id for item in topics}
        try:
            response = await self._client.chat.completions.create(
                model=self._router_model,
                messages=messages,
                temperature=0.0,
                max_tokens=512,
            )
            choice = _first_choice(response)
            content = choice.message.content or ""
            return parse_route_response(content, valid_ids)
        except Exception as exc:
            logger.warning("Topic routing failed; falling back to local heuristic: %s", exc)
            return None

    async def _complete(self, messages: list[dict], tools: list[dict], draft: _DraftStream | None) -> ChatCompletion:
        assert self._client is not None
        params = {"model": self._model, "messages": messages, "temperature": 0.2}
        if tools:
            params.update(tools=tools, tool_choice="auto")
        if draft is None:
            return await self._client.chat.completions.create(**params)
        texts: list[str] = []
        calls: dict[int, dict] = {}
        finish: str | None = None
        refusal: str | None = None
        stream = await self._client.chat.completions.create(**params, stream=True)
        async for chunk in stream:
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            if choice.finish_reason:
                finish = choice.finish_reason
            if getattr(delta, "refusal", None):
                refusal = (refusal or "") + delta.refusal
            if delta.tool_calls:
                if not calls:
                    # Text sent beside a tool call is never shown as the reply; drop the draft.
                    texts.clear()
                    draft.reset()
                for part in delta.tool_calls:
                    slot = calls.setdefault(
                        part.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    slot["id"] = part.id or slot["id"]
                    if part.function:
                        slot["function"]["name"] += part.function.name or ""
                        slot["function"]["arguments"] += part.function.arguments or ""
            elif delta.content and not calls:
                texts.append(delta.content)
                draft.text(delta.content)
        draft.flush()
        return _assemble_completion(texts, calls, finish, refusal)

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        scope = (
            {"session_id": desktop.session_id, "request_id": desktop.request_id}
            if desktop.session_id and desktop.request_id else {}
        )
        if self._client is None:
            t0 = time.perf_counter()
            decision = await self._fallback.decide(desktop)
            self._emit_trace(
                status="heuristic_no_key",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                input_text=desktop.current_input,
                decision=decision,
                scope=scope,
            )
            return decision

        messages = build_messages(desktop)
        tools = build_tools(desktop)
        t0 = time.perf_counter()
        repair_reason = ""
        sink = self._on_delta
        draft = _DraftStream(lambda payload: sink({**scope, **payload})) if sink is not None else None
        for attempt in (1, 2):
            message = None
            raw_reply = ""
            call_names = []
            try:
                response = await self._complete(messages, tools, draft)
                choice = _first_choice(response)
                message = choice.message
                raw_reply = message.content or ""
                calls = message.tool_calls or []
                call_names = [call.function.name for call in calls if call.type == "function"]
                if choice.finish_reason == "content_filter" or message.refusal:
                    decision = BrainDecision(ActionType.REPLY_NOW, message.refusal or "模型服务未提供此回复。")
                else:
                    if choice.finish_reason not in ("stop", "tool_calls"):
                        raise ValueError(f"模型未完整返回回复（finish_reason={choice.finish_reason}）")
                    if (calls or choice.finish_reason == "tool_calls") and not _paired_calls(message):
                        raise ValueError("工具调用缺失，或调用类型、标识符、参数格式无效")
                    decision = parse_response(message, desktop)
                if decision.action == ActionType.RECALL_CONVERSATION and draft is not None:
                    draft.reset()
                status, error = "ok", ""
                break
            except APIError as exc:
                status = "request_error"
                error = f"{type(exc).__name__} (HTTP {getattr(exc, 'status_code', None) or 'unavailable'})"
                if draft is not None:
                    draft.reset()
                decision = BrainDecision(ActionType.REPLY_NOW, "模型服务暂时无法完成请求，请稍后重试。")
                break
            except ValueError as exc:
                error = "网关返回的内容不是有效 JSON" if isinstance(exc, json.JSONDecodeError) else str(exc)
                if draft is not None:
                    draft.reset()
                if attempt == 1:
                    repair_reason = error
                    messages = [*messages, *_repair_feedback(message, error)]
                    continue
                status = "response_error"
                decision = BrainDecision(ActionType.REPLY_NOW, "模型未能返回有效的回复或工具调用，本轮操作未提交。")

        self._emit_trace(
            status=status,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            input_text=desktop.current_input,
            decision=decision,
            raw_reply=raw_reply,
            error=error,
            tool_calls=call_names,
            attempts=attempt,
            repair_reason=repair_reason,
            scope=scope,
        )
        return decision

    def _emit_trace(
        self,
        status: str,
        latency_ms: float,
        input_text: str,
        decision: BrainDecision,
        raw_reply: str = "",
        error: str = "",
        tool_calls: list[str] | None = None,
        attempts: int = 0,
        repair_reason: str = "",
        scope: dict[str, str] | None = None,
    ) -> None:
        if self._on_trace is None:
            return
        self._on_trace(
            {
                "status": status,
                "model": self._model if self._api_key else "local-heuristic",
                "base_url": self._base_url if self._api_key else "local",
                "latency_ms": round(latency_ms, 2),
                "input_text": input_text,
                "raw_reply": raw_reply[:600],
                "parsed_action": decision.action.value,
                "target_organ": decision.target_organ,
                "error": error,
                "tool_calls": tool_calls or [],
                "attempts": attempts,
                "repair_reason": repair_reason,
                **(scope or {}),
            }
        )
