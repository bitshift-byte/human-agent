"""Lightweight native A2A HTTP/JSON-RPC + SSE client built on httpx."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from human_agent.contracts import A2APeerConfig, PeerReply
from human_agent.ports import ProgressCallback

from .protocol import (
    ParsedAgentCard,
    build_send_params,
    extract_task_outcome,
    is_terminal_task_state,
    parse_agent_card,
)

logger = logging.getLogger(__name__)

_MAX_CARD_BYTES = 256 * 1024
_MAX_SSE_EVENTS = 2000


def _auth_headers(config: A2APeerConfig) -> dict[str, str]:
    headers = {"User-Agent": "HumanAgent-A2A/2.0", "Accept": "application/json"}
    if config.auth_type == "bearer" and config.auth_secret:
        headers["Authorization"] = f"Bearer {config.auth_secret}"
    elif config.auth_type == "api_key" and config.auth_secret:
        headers[config.auth_header or "X-API-Key"] = config.auth_secret
    return headers


def _candidate_card_urls(config: A2APeerConfig) -> list[str]:
    urls: list[str] = []
    if config.card_url:
        urls.append(config.card_url)
    base = config.url.rstrip("/")
    parsed = urlsplit(base)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if base.endswith(".json"):
        urls.append(base)
    else:
        urls.append(f"{base}/.well-known/agent-card.json")
        urls.append(f"{origin}/.well-known/agent-card.json")
        urls.append(f"{base}/.well-known/agent.json")
        urls.append(f"{origin}/.well-known/agent.json")
    return list(dict.fromkeys(urls))


def _resolve_rpc_url(config: A2APeerConfig) -> tuple[str, bool]:
    if isinstance(config.cached_card, dict):
        try:
            parsed = parse_agent_card(config.cached_card, fallback_url=config.url)
            return parsed.rpc_url, parsed.streaming
        except ValueError:
            pass
    base = config.url.rstrip("/")
    if base.endswith("/.well-known/agent-card.json"):
        return base.removesuffix("/.well-known/agent-card.json") + "/a2a", False
    if base.endswith("/.well-known/agent.json"):
        return base.removesuffix("/.well-known/agent.json") + "/a2a", False
    return base, False


async def _emit_progress(callback: ProgressCallback | None, stage: str) -> None:
    if callback is None:
        return
    try:
        res = callback(stage)
        if inspect.isawaitable(res):
            await res
    except Exception:
        logger.exception("A2A progress callback failed")


def _reply_from_state(state: str, text: str) -> PeerReply:
    cleaned = text.strip()[:4000]
    if state == "completed":
        return PeerReply(True, cleaned or "外部 A2A 智能体已完成处理。", verified=True, needs_input=False)
    if state == "input-required":
        return PeerReply(False, cleaned or "外部 A2A 智能体需要你补充更多信息。", verified=None, needs_input=True)
    if state == "canceled":
        return PeerReply(False, cleaned or "外部 A2A 任务已取消。", verified=False, needs_input=False)
    return PeerReply(False, cleaned or f"外部 A2A 智能体未能完成任务（状态：{state}）。", verified=False, needs_input=False)


class A2AClientAdapter:
    """Discover remote A2A AgentCards and delegate approved tasks over JSON-RPC / SSE."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
        )

    async def discover(self, config: A2APeerConfig) -> tuple[dict[str, Any], ParsedAgentCard]:
        headers = _auth_headers(config)
        errors: list[str] = []
        async with self._client(min(15.0, config.timeout_sec)) as client:
            for url in _candidate_card_urls(config):
                try:
                    response = await client.get(url, headers=headers)
                except httpx.HTTPError as exc:
                    errors.append(f"{url}: {type(exc).__name__}")
                    continue
                if response.status_code != 200:
                    errors.append(f"{url}: HTTP {response.status_code}")
                    continue
                if len(response.content) > _MAX_CARD_BYTES:
                    errors.append(f"{url}: AgentCard 超出大小限制")
                    continue
                try:
                    raw = response.json()
                    parsed = parse_agent_card(raw, fallback_url=config.url)
                    return raw, parsed
                except (ValueError, TypeError) as exc:
                    errors.append(f"{url}: {exc}")
        detail = "; ".join(errors[:3]) if errors else "未找到可访问的 AgentCard"
        raise ValueError(f"无法读取远端 A2A AgentCard（{detail}）。")

    async def delegate(
        self,
        config: A2APeerConfig,
        request_id: str,
        instruction: str,
        capability: str,
        *,
        source_needed: str | None = None,
        context_id: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> PeerReply:
        rpc_url, streaming = _resolve_rpc_url(config)
        params = build_send_params(
            instruction,
            message_id=f"msg_{request_id}",
            context_id=(context_id or "").strip() or f"ctx_{request_id}",
            capability=capability,
            source_needed=source_needed,
        )
        headers = _auth_headers(config)
        headers["Content-Type"] = "application/json"
        await _emit_progress(on_progress, "queued")

        try:
            async with self._client(config.timeout_sec) as client:
                if streaming:
                    streamed = await self._delegate_stream(client, rpc_url, headers, params, on_progress)
                    if streamed is not None:
                        return streamed
                return await self._delegate_send(client, rpc_url, headers, params, config.timeout_sec, on_progress)
        except httpx.TimeoutException:
            return PeerReply(False, "外部 A2A 智能体响应超时。", verified=False)
        except httpx.HTTPError as exc:
            return PeerReply(False, f"无法连接外部 A2A 智能体（{type(exc).__name__}）。", verified=False)

    async def _delegate_stream(
        self,
        client: httpx.AsyncClient,
        rpc_url: str,
        headers: dict[str, str],
        params: dict[str, Any],
        on_progress: ProgressCallback | None,
    ) -> PeerReply | None:
        rpc_payload = {"jsonrpc": "2.0", "id": uuid4().hex, "method": "message/stream", "params": params}
        stream_headers = {**headers, "Accept": "text/event-stream, application/json"}
        async with client.stream("POST", rpc_url, headers=stream_headers, json=rpc_payload) as response:
            if response.status_code != 200:
                return None
            content_type = response.headers.get("content-type", "").lower()
            if "text/event-stream" not in content_type:
                body = await response.aread()
                try:
                    data = json.loads(body)
                except ValueError:
                    return None
                if isinstance(data, dict) and "error" in data:
                    return None
                if isinstance(data, dict) and isinstance(data.get("result"), dict):
                    _, state, text = extract_task_outcome(data["result"])
                    if is_terminal_task_state(state):
                        return _reply_from_state(state, text)
                return None

            last_state = "working"
            collected: list[str] = []
            notified_running = False
            event_count = 0
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                raw_data = line[5:].strip()
                if not raw_data or raw_data == "[DONE]":
                    continue
                event_count += 1
                if event_count > _MAX_SSE_EVENTS:
                    break
                try:
                    frame = json.loads(raw_data)
                except ValueError:
                    continue
                if not isinstance(frame, dict):
                    continue
                if "error" in frame:
                    err = frame["error"]
                    msg = err.get("message", "A2A 流式执行出错") if isinstance(err, dict) else "A2A 流式执行出错"
                    return PeerReply(False, str(msg), verified=False)
                result = frame.get("result")
                if not isinstance(result, dict):
                    continue
                _, state, text = extract_task_outcome(result)
                if not notified_running:
                    await _emit_progress(on_progress, "running")
                    notified_running = True
                if text and (not collected or collected[-1] != text):
                    collected.append(text)
                if state:
                    last_state = state
                if result.get("final") is True or is_terminal_task_state(state):
                    break
            return _reply_from_state(last_state, "\n".join(collected))

    async def _delegate_send(
        self,
        client: httpx.AsyncClient,
        rpc_url: str,
        headers: dict[str, str],
        params: dict[str, Any],
        timeout_sec: float,
        on_progress: ProgressCallback | None,
    ) -> PeerReply:
        rpc_payload = {"jsonrpc": "2.0", "id": uuid4().hex, "method": "message/send", "params": params}
        response = await client.post(rpc_url, headers=headers, json=rpc_payload)
        if response.status_code in {401, 403}:
            return PeerReply(False, f"外部 A2A 智能体鉴权失败（HTTP {response.status_code}）。", verified=False)
        if response.status_code != 200:
            return PeerReply(False, f"外部 A2A 智能体返回异常状态（HTTP {response.status_code}）。", verified=False)
        try:
            body = response.json()
        except ValueError:
            return PeerReply(False, "外部 A2A 智能体返回了无法解析的 JSON。", verified=False)
        if not isinstance(body, dict):
            return PeerReply(False, "外部 A2A 响应格式无效。", verified=False)
        if "error" in body and body["error"] is not None:
            err = body["error"]
            msg = err.get("message", "外部 A2A 返回错误") if isinstance(err, dict) else str(err)
            return PeerReply(False, f"外部 A2A 返回错误：{msg}", verified=False)

        result = body.get("result")
        if not isinstance(result, dict):
            return PeerReply(False, "外部 A2A 响应缺少 result 字段。", verified=False)

        task_id, state, text = extract_task_outcome(result)
        if is_terminal_task_state(state) or not task_id:
            return _reply_from_state(state, text)

        await _emit_progress(on_progress, "running")
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            poll = await client.post(
                rpc_url,
                headers=headers,
                json={"jsonrpc": "2.0", "id": uuid4().hex, "method": "tasks/get", "params": {"id": task_id}},
            )
            if poll.status_code != 200:
                continue
            try:
                poll_body = poll.json()
            except ValueError:
                continue
            poll_result = poll_body.get("result") if isinstance(poll_body, dict) else None
            if not isinstance(poll_result, dict):
                continue
            _, state, text = extract_task_outcome(poll_result)
            if is_terminal_task_state(state):
                return _reply_from_state(state, text)

        try:
            await client.post(
                rpc_url,
                headers=headers,
                json={"jsonrpc": "2.0", "id": uuid4().hex, "method": "tasks/cancel", "params": {"id": task_id}},
            )
        except httpx.HTTPError:
            logger.debug("Best-effort A2A tasks/cancel failed for %s", task_id)
        return PeerReply(False, "外部 A2A 任务执行超时。", verified=False)
