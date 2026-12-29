"""Inbound A2A JSON-RPC + SSE server handler reusing the read-only peer boundary."""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from typing import Any
from uuid import uuid4

from human_agent.contracts import A2ATaskRecord, PeerReply, PeerRequest, utc_now_iso
from human_agent.ports import RequestHandler

from .protocol import (
    build_agent_card,
    extract_instruction_from_params,
    jsonrpc_error,
    jsonrpc_result,
    normalize_rpc_method,
)
from .store import A2AConfigStore

logger = logging.getLogger(__name__)

_MAX_TASKS = 200
_MAX_ACTIVE = 4
_DEFAULT_DEADLINE_SEC = 90.0


class A2AServerHandler:
    """Handle inbound A2A AgentCard, JSON-RPC 2.0, and SSE streaming requests."""

    def __init__(self, store: A2AConfigStore, handler: RequestHandler) -> None:
        self._store = store
        self._handler = handler
        self._tasks: OrderedDict[str, A2ATaskRecord] = OrderedDict()
        self._running: dict[str, asyncio.Task[PeerReply]] = {}

    def is_enabled(self) -> bool:
        return self._store.get_server_config().enabled

    def is_idle(self) -> bool:
        return not self._running

    def build_card(self, base_url: str) -> dict[str, Any] | None:
        config = self._store.get_server_config()
        if not config.enabled:
            return None
        return build_agent_card(config, base_url)

    def verify_auth(self, headers: Mapping[str, str]) -> bool:
        config = self._store.get_server_config()
        if not config.enabled:
            return False
        if not config.require_auth:
            return True
        valid_tokens = [tok.encode("utf-8") for tok in (config.auth_token, *config.paired_tokens.values()) if tok]
        if not valid_tokens:
            return False
        auth_header = headers.get("authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip().encode("utf-8")
            if any(hmac.compare_digest(provided, expected) for expected in valid_tokens):
                return True
        api_key = headers.get("x-api-key", "").strip().encode("utf-8")
        return bool(api_key) and any(hmac.compare_digest(api_key, expected) for expected in valid_tokens)

    def resolve_caller(self, headers: Mapping[str, str] | None) -> tuple[str, str]:
        """Identify which paired peer presented its token, if any."""
        if not headers:
            return "a2a_remote", "外部 A2A 智能体"
        config = self._store.get_server_config()
        presented = ""
        auth_header = headers.get("authorization", "").strip()
        if auth_header.lower().startswith("bearer "):
            presented = auth_header[7:].strip()
        if not presented:
            presented = headers.get("x-api-key", "").strip()
        if presented:
            provided_bytes = presented.encode("utf-8")
            for agent_id, expected in config.paired_tokens.items():
                if expected and hmac.compare_digest(provided_bytes, expected.encode("utf-8")):
                    agent = self._store.get_agent(agent_id)
                    label = (agent.display_name if agent and agent.display_name else agent_id)
                    return agent_id, label
        return "a2a_remote", "外部 A2A 智能体"

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        record = self._tasks.get(task_id)
        return record.to_a2a_task() if record is not None else None

    def _remember(self, record: A2ATaskRecord) -> None:
        self._tasks[record.task_id] = record
        self._tasks.move_to_end(record.task_id)
        while len(self._tasks) > _MAX_TASKS:
            oldest_id, _ = next(iter(self._tasks.items()))
            if oldest_id in self._running:
                break
            self._tasks.pop(oldest_id, None)

    async def handle_rpc(
        self,
        payload: dict[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | AsyncIterator[dict[str, Any]]:
        if not isinstance(payload, dict):
            return jsonrpc_error(None, -32600, "Invalid JSON-RPC request")
        rpc_id = payload.get("id")
        if payload.get("jsonrpc") != "2.0":
            return jsonrpc_error(rpc_id, -32600, "jsonrpc must be '2.0'")
        method = normalize_rpc_method(payload.get("method"))
        if method is None:
            return jsonrpc_error(rpc_id, -32601, f"Unsupported A2A method: {payload.get('method')!r}")
        params = payload.get("params")
        if not isinstance(params, dict):
            return jsonrpc_error(rpc_id, -32602, "params must be a JSON object")

        if method == "tasks/get":
            task_id = str(params.get("id") or "").strip()
            task = self.get_task(task_id)
            if task is None:
                return jsonrpc_error(rpc_id, -32001, "Task not found")
            return jsonrpc_result(rpc_id, task)

        if method == "tasks/cancel":
            task_id = str(params.get("id") or "").strip()
            record = self._tasks.get(task_id)
            if record is None:
                return jsonrpc_error(rpc_id, -32001, "Task not found")
            running = self._running.get(task_id)
            if running is not None and not running.done():
                running.cancel()
            if record.state in {"submitted", "working"}:
                record.state = "canceled"
                record.updated_at = utc_now_iso()
            return jsonrpc_result(rpc_id, record.to_a2a_task())

        try:
            instruction, context_id, capability, source_needed = extract_instruction_from_params(params)
        except ValueError as exc:
            return jsonrpc_error(rpc_id, -32602, str(exc))

        if len(self._running) >= _MAX_ACTIVE:
            return jsonrpc_error(rpc_id, -32004, "A2A server is busy; please retry shortly")

        task_id = f"a2a_{uuid4().hex[:16]}"
        ctx = context_id or f"ctx_{uuid4().hex[:12]}"
        now = utc_now_iso()
        record = A2ATaskRecord(
            task_id=task_id,
            context_id=ctx,
            state="submitted",
            instruction=instruction,
            created_at=now,
            updated_at=now,
        )
        self._remember(record)

        caller_id, caller_name = self.resolve_caller(headers)

        if method == "message/stream":
            return self._stream_task(rpc_id, record, capability, source_needed, caller_id=caller_id, caller_name=caller_name)

        await self._execute_record(record, capability, source_needed, caller_id=caller_id, caller_name=caller_name)
        return jsonrpc_result(rpc_id, record.to_a2a_task())

    async def _execute_record(
        self,
        record: A2ATaskRecord,
        capability: str,
        source_needed: str | None,
        *,
        caller_id: str = "a2a_remote",
        caller_name: str = "外部 A2A 智能体",
    ) -> None:
        record.state = "working"
        record.updated_at = utc_now_iso()
        request = PeerRequest(
            request_id=record.task_id,
            requester_id=caller_id,
            peer_id=caller_name or "local_a2a_server",
            instruction=record.instruction,
            capability=capability,
            deadline=time.time() + _DEFAULT_DEADLINE_SEC,
            source_needed=source_needed,
            context_id=record.context_id,
        )
        runner = asyncio.create_task(self._handler(request), name=f"a2a-server-{record.task_id}")
        self._running[record.task_id] = runner
        try:
            async with asyncio.timeout(_DEFAULT_DEADLINE_SEC):
                reply = await runner
        except asyncio.CancelledError:
            record.state = "canceled"
            record.error_message = "任务已取消。"
            record.updated_at = utc_now_iso()
            return
        except TimeoutError:
            runner.cancel()
            record.state = "failed"
            record.error_message = "协作请求执行超时。"
            record.updated_at = utc_now_iso()
            return
        except Exception:
            logger.exception("A2A inbound consultation failed for task %s", record.task_id)
            record.state = "failed"
            record.error_message = "执行协作请求时遇到内部错误。"
            record.updated_at = utc_now_iso()
            return
        finally:
            self._running.pop(record.task_id, None)

        if reply.needs_input:
            record.state = "input-required"
            record.result_text = reply.text
        elif reply.success:
            record.state = "completed"
            record.result_text = reply.text
        else:
            record.state = "failed"
            record.error_message = reply.text
        record.updated_at = utc_now_iso()

    async def _stream_task(
        self,
        rpc_id: Any,
        record: A2ATaskRecord,
        capability: str,
        source_needed: str | None,
        *,
        caller_id: str = "a2a_remote",
        caller_name: str = "外部 A2A 智能体",
    ) -> AsyncIterator[dict[str, Any]]:
        yield jsonrpc_result(
            rpc_id,
            {
                "kind": "status-update",
                "taskId": record.task_id,
                "contextId": record.context_id,
                "status": {"state": "working", "timestamp": utc_now_iso()},
                "final": False,
            },
        )
        await self._execute_record(record, capability, source_needed, caller_id=caller_id, caller_name=caller_name)
        if record.state == "completed" and record.result_text:
            yield jsonrpc_result(
                rpc_id,
                {
                    "kind": "artifact-update",
                    "taskId": record.task_id,
                    "contextId": record.context_id,
                    "artifact": {
                        "artifactId": f"art_{record.task_id}",
                        "name": "response",
                        "parts": [{"kind": "text", "text": record.result_text}],
                    },
                },
            )
        final_status: dict[str, Any] = {
            "state": record.state,
            "timestamp": record.updated_at,
        }
        message_text = record.result_text or record.error_message
        if message_text:
            final_status["message"] = {
                "role": "agent",
                "messageId": f"msg_{record.task_id}",
                "parts": [{"kind": "text", "text": message_text}],
            }
        yield jsonrpc_result(
            rpc_id,
            {
                "kind": "status-update",
                "taskId": record.task_id,
                "contextId": record.context_id,
                "status": final_status,
                "final": True,
            },
        )
