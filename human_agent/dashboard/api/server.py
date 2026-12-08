"""Lightweight zero-dependency asyncio HTTP + SSE server tapping NerveBus read-only."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import hmac
import json
import logging
import mimetypes
import os
import re
import stat
from collections import deque
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse
from uuid import uuid4

from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.channels.scheduler import HeartbeatScheduler
from human_agent.contracts import DEFAULT_SESSION_ID, ChatTurn, EventKind, NeuralEvent, SignalLamp
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain
from human_agent.ports import ConversationStore, CredentialStoreError, GraphStore, RuntimeSettingsPort

from .workspace import TURN_EVENT_KINDS, completion_feedback_preview, display_task, display_tool_step, project_turn


logger = logging.getLogger(__name__)
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_PAGE_SIZE = 30
_MAX_REQUEST_BYTES = 768 * 1024
StreamQueue = asyncio.Queue[tuple[str | None, dict[str, Any]]]
_STORAGE_ERROR = "会话存储发生错误。请重启服务后检查未完成的任务。"
_DESKTOP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; frame-src 'self' blob:; worker-src 'self' blob:; "
    "connect-src 'self' ipc: http://ipc.localhost https://ipc.localhost; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _revision(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


class _ArtifactChanged(Exception):
    pass


class _ArtifactTooLarge(Exception):
    pass


def _read_artifact(path: Path, revision: str | None, limit: int | None) -> bytes:
    with path.open("rb") as file:
        info = os.fstat(file.fileno())
        if revision is not None and _revision(info) != revision:
            raise _ArtifactChanged
        if limit is not None and info.st_size > limit:
            raise _ArtifactTooLarge
        data = file.read() if limit is None else file.read(limit + 1)
        if limit is not None and len(data) > limit:
            raise _ArtifactTooLarge
        if revision is not None and _revision(os.fstat(file.fileno())) != revision:
            raise _ArtifactChanged
        return data


class DashboardServer:
    """EEG Monitor Web Server: observes NerveBus via tap() and posts standard user/approval events."""

    def __init__(
        self,
        bus: NerveBus,
        store: GraphStore,
        brain: SupervisorBrain,
        consolidator: SleepConsolidator,
        scheduler: HeartbeatScheduler,
        host: str = "127.0.0.1",
        port: int = 8765,
        workspace_dir: Path | None = None,
        conversations: ConversationStore | None = None,
        frontend_dir: Path | None = None,
        nightly_status: Callable[[], dict[str, Any]] | None = None,
        *,
        runtime_settings: RuntimeSettingsPort | None = None,
        auth_token: str | None = None,
        shutdown: Callable[[], None] | None = None,
        app_file_dirs: Mapping[str, Path] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store
        self._brain = brain
        self._consolidator = consolidator
        self._scheduler = scheduler
        self._nightly_status = nightly_status
        self._runtime_settings = runtime_settings
        self._auth_token = auth_token.encode() if auth_token else None
        self._shutdown = shutdown
        self._app_file_dirs = {name: path.resolve() for name, path in (app_file_dirs or {}).items()}
        self._host = host
        self._port = port
        self._hosts = {"127.0.0.1", "localhost", "[::1]", f"[{host}]" if ":" in host else host.lower()}
        self._workspace_dir = workspace_dir.resolve() if workspace_dir else None
        web_dist = (self._workspace_dir / "web" / "dist").resolve() if self._workspace_dir else None
        self._static_dir = (
            web_dist
            if self._auth_token is None and web_dist is not None and (web_dist / "index.html").is_file()
            else Path(__file__).resolve().parent.parent / "static"
        )
        self._frontend_dir = frontend_dir.resolve() if frontend_dir else None
        self._history = conversations
        self._workspace_error: str | None = None
        self._instance_id = uuid4().hex
        self._sse_clients: dict[StreamQueue, tuple[asyncio.StreamWriter, str | None]] = {}
        self._client_writers: set[asyncio.StreamWriter] = set()
        self._stopping = False
        self._pending_approvals: set[str] = set()
        self._task_drafts: dict[tuple[str, str], dict[str, str]] = {}
        self._reply_drafts: dict[tuple[str, str], str] = {}
        self._chat_requests: dict[str, str] = {}
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=25)
        self._conversation: deque[dict[str, Any]] = deque(maxlen=80)
        self._server: asyncio.AbstractServer | None = None
        self._unsub_tap = self._bus.tap(self._on_bus_event)

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    def _on_bus_event(self, event: NeuralEvent) -> None:
        if event.kind in (EventKind.ORGAN_DISPATCH, EventKind.SPINAL_RELEASED):
            self._pending_approvals.discard(event.payload["task_id"])
        elif event.kind == EventKind.ORGAN_PROGRESS and event.payload["task"]["status"] == "cancelled":
            self._pending_approvals.discard(event.payload["task"]["task_id"])
        serializable = self._sanitize_event(event)
        if event.payload.get("session_id") in (None, DEFAULT_SESSION_ID):
            if event.kind not in (EventKind.BRAIN_REPLY_DELTA, EventKind.ORGAN_STREAM):
                self._recent_events.append(serializable)
            if event.kind in (EventKind.USER_MESSAGE, EventKind.BRAIN_REPLY):
                self._conversation.append(serializable)
            self._broadcast(None, serializable)
        if self._history is not None and self._workspace_error is None:
            try:
                self._project_workspace(event, serializable)
            except Exception:
                logger.exception("Failed to record workspace event %s", event.event_id)
                self._workspace_error = _STORAGE_ERROR
                self._broadcast("storage", {"error": self._workspace_error})

    def _broadcast(self, name: str | None, data: dict[str, Any], *, session_id: str | None = None) -> None:
        for queue, (writer, selected) in self._sse_clients.items():
            if (name is None) != (selected is None) or (session_id is not None and selected != session_id):
                continue
            if queue.full():
                # On reconnect the snapshot includes the latest task state.
                writer.close()
            else:
                queue.put_nowait((name, data))

    def _project_workspace(self, event: NeuralEvent, serializable: dict[str, Any]) -> None:
        assert self._history is not None
        payload = event.payload
        if event.kind in (EventKind.BRAIN_REPLY_DELTA, EventKind.ORGAN_STREAM):
            if (session_id := payload.get("session_id")) and payload.get("request_id"):
                if event.kind == EventKind.ORGAN_STREAM:
                    self._project_task_stream(session_id, serializable["payload"])
                else:
                    key = (session_id, payload["request_id"])
                    if payload.get("reset"):
                        self._reply_drafts.pop(key, None)
                    elif text := payload.get("text"):
                        self._reply_drafts[key] = (self._reply_drafts.get(key, "") + text)[:32000]
                self._broadcast(event.kind.value, serializable, session_id=session_id)
            return
        if event.kind in TURN_EVENT_KINDS and (session_id := payload.get("session_id")):
            turn = self._history.get_turn(session_id, payload["request_id"])
            if turn is not None:
                previous = turn.pending_approvals
                project_turn(turn, event, self._store, self._workspace_dir)
                if event.kind == EventKind.BRAIN_REPLY and turn.status != "pending":
                    self._reply_drafts.pop((session_id, turn.request_id), None)
                artifacts = ()
                if event.kind in (EventKind.ORGAN_PROGRESS, EventKind.ORGAN_RESULT):
                    task = payload["task"]
                    if task["status"] not in ("running", "held"):
                        self._task_drafts.pop((session_id, task["task_id"]), None)
                    elif drafts := self._task_drafts.get((session_id, task["task_id"])):
                        for step in task["step_details"]:
                            if step["status"] != "running":
                                drafts.pop(step["step_id"], None)
                    artifacts = tuple(
                        (task["task_id"], index, rel, self._artifact_revision(rel))
                        for index, rel in enumerate(task["artifact_paths"])
                    )
                self._history.save_turn(turn, artifacts)
                self._broadcast("turn", self._display_turn(turn), session_id=session_id)
                if previous != turn.pending_approvals:
                    self._broadcast_session(session_id)
        if not any(selected is not None for _, selected in self._sse_clients.values()):
            return
        if event.kind in (EventKind.SYNAPSE_UPDATED, EventKind.SLEEP_REPORT):
            self._broadcast("graph", self._graph_state())
        elif event.kind == EventKind.NEURON_ACTIVATED and payload["top_nodes"]:
            nodes = self._store.get_neurons([node["neuron"]["neuron_id"] for node in payload["top_nodes"]])
            self._broadcast("neurons", {"neurons": [neuron.to_dict() for neuron in nodes]})

    def _project_task_stream(self, session_id: str, payload: dict[str, Any]) -> None:
        assert self._history is not None
        task_id = payload["task_id"]
        if payload["kind"] in ("tool_start", "tool_end"):
            turn = self._history.get_turn(session_id, payload["request_id"])
            if turn is not None:
                task = next((item for item in turn.tasks if item.task_id == task_id), None)
                if task is not None and task.status in ("running", "held"):
                    task.upsert_tool_step(payload["feed_item"])
                    self._history.save_turn(turn)
            return
        drafts = self._task_drafts.setdefault((session_id, task_id), {})
        step_id = payload.get("step_id", "")
        if payload["kind"] == "message":
            drafts[step_id] = payload["text"][:32000]
        else:
            prefix = "" if payload.get("reset") else drafts.get(step_id, "")
            drafts[step_id] = (prefix + payload["delta"])[:32000]

    def _broadcast_session(self, session_id: str) -> None:
        assert self._history is not None
        session = self._history.get_session(session_id)
        if session is not None:
            self._broadcast("session", session.to_dict())

    def _sanitize_event(self, event: NeuralEvent) -> dict[str, Any]:
        raw = event.to_dict()
        payload = dict(raw.get("payload", {}))
        payload.pop("result", None)
        if event.kind == EventKind.ORGAN_DISPATCH:
            payload = display_task(payload, self._workspace_dir)
        elif event.kind in (EventKind.ORGAN_PROGRESS, EventKind.ORGAN_RESULT):
            payload["task"] = display_task(payload["task"], self._workspace_dir)
        elif event.kind == EventKind.ORGAN_STREAM and "feed_item" in payload:
            payload["feed_item"] = display_tool_step(payload["feed_item"], self._workspace_dir)
        raw["payload"] = payload
        return raw

    def _display_turn(self, turn: ChatTurn) -> dict[str, Any]:
        data = turn.to_dict()
        data["tasks"] = [display_task(task, self._workspace_dir) for task in data["tasks"]]
        completed = {task.task_id: task for task in turn.tasks if task.status == "completed"}
        for reply in data["replies"]:
            task = completed.get(reply["task_id"])
            if task and reply["lamp"] != "red" and not reply["approval_id"]:
                preview = completion_feedback_preview(task, reply["text"])
                if preview and preview != reply["text"]:
                    reply["preview_text"] = preview
        return data

    def _graph_state(self) -> dict[str, Any]:
        return {
            "neurons": [n.to_dict() for n in self._store.list_neurons()],
            "synapses": [s.to_dict() for s in self._store.list_synapses(include_expired=True)],
        }

    def build_full_state(self) -> dict[str, Any]:
        status = self._brain.get_status_snapshot()
        if self._nightly_status:
            status["nightly_sleep"] = self._nightly_status()
        for key in ("active_tasks", "recent_tasks", "held_approvals"):
            status[key] = [entry for entry in status[key] if entry.get("session_id") in (None, DEFAULT_SESSION_ID)]
        for key in ("active_tasks", "recent_tasks"):
            status[key] = [display_task(entry, self._workspace_dir) for entry in status[key]]
        return {
            "instance_id": self._instance_id,
            **self._graph_state(),
            "status": status,
            "recent_events": list(self._recent_events),
            "conversation": list(self._conversation),
        }

    def _session_page(self, session_id: str, before: int | None = None) -> dict[str, Any]:
        assert self._history is not None
        session = self._history.get_session(session_id) if session_id else None
        turns = self._history.list_turns(session_id, _PAGE_SIZE + 1, before) if session else []
        more = len(turns) > _PAGE_SIZE
        if more:
            turns = turns[1:]
        cursor = turns[0].sequence if more else None
        if cursor is not None and before is None:
            turns = [*self._history.unfinished_turns(session_id, cursor), *turns]
        return {
            "session": session.to_dict() if session else None,
            "turns": [self._display_turn(turn) for turn in turns],
            "before": cursor,
        }

    def _workspace_snapshot(self, session_id: str) -> dict[str, Any]:
        assert self._history is not None
        return {
            **self._graph_state(),
            **self._session_page(session_id),
            "sessions": [session.to_dict() for session in self._history.list_sessions()],
            "task_drafts": {
                task_id: drafts for (owner, task_id), drafts in self._task_drafts.items()
                if owner == session_id and drafts
            },
            "reply_drafts": {request_id: text for (owner, request_id), text in self._reply_drafts.items() if owner == session_id},
            "storage_error": self._workspace_error,
        }

    async def start(self) -> str:
        server = await asyncio.start_server(self._handle_client, self._host, self._port, start_serving=False)
        self._server = server
        self._stopping = False
        try:
            if self._history is not None:
                self._history.interrupt_unfinished()
            await server.start_serving()
        except BaseException:
            server.close()
            await server.wait_closed()
            self._server = None
            raise
        return f"http://{self._host}:{self.bound_port}"

    async def stop(self) -> None:
        self._stopping = True
        self._unsub_tap()
        server, self._server = self._server, None
        if server is not None:
            server.close()
            for writer in tuple(self._client_writers):
                writer.transport.abort()
            await server.wait_closed()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._stopping:
            writer.close()
            return
        self._client_writers.add(writer)
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not request_line:
                writer.close()
                return
            parts = request_line.decode("utf-8", errors="replace").strip().split(" ")
            if len(parts) < 2:
                writer.close()
                return
            method, raw_target = parts[0].upper(), parts[1]
            target = urlparse(raw_target)
            path = unquote(target.path)
            query = parse_qs(target.query)

            headers: dict[str, str] = {}
            while True:
                hline = await reader.readline()
                if not hline or hline in (b"\r\n", b"\n"):
                    break
                decoded = hline.decode("utf-8", errors="replace").strip()
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if not self._accepts_request(headers):
                await self._send_json(writer, 403, {"error": "请从同源页面使用看板"})
                return

            if self._auth_token is not None and (path == "/api" or path.startswith("/api/")):
                token = headers.get("x-ha-desktop-token", "").encode()
                if not hmac.compare_digest(token, self._auth_token):
                    await self._send_json(writer, 401, {"error": "桌面会话未授权，请重新打开应用。"})
                    return

            content_length = int(headers.get("content-length", "0"))
            if not 0 <= content_length <= _MAX_REQUEST_BYTES:
                await self._send_json(writer, 413, {"error": "请求内容太长"})
                return
            body_bytes = await reader.readexactly(content_length) if content_length > 0 else b""
            data: dict[str, Any] = {}
            if method in {"POST", "PATCH"}:
                data = json.loads(body_bytes or b"{}")
                if not isinstance(data, dict):
                    await self._send_json(writer, 400, {"error": "请提供 JSON 对象"})
                    return

            if self._runtime_settings is not None and path == "/api/settings/runtime":
                try:
                    if method == "GET":
                        fields = await asyncio.to_thread(self._runtime_settings.read_public)
                    elif method == "POST":
                        fields = await asyncio.to_thread(self._runtime_settings.save, data)
                    else:
                        await self._send_json(writer, 405, {"error": "不支持此设置请求。"})
                        return
                except ValueError as exc:
                    await self._send_json(writer, 400, {"error": str(exc)})
                except CredentialStoreError as exc:
                    await self._send_json(writer, 503, {"error": str(exc)})
                except OSError:
                    await self._send_json(writer, 503, {"error": "无法保存本机应用设置。"})
                else:
                    await self._send_json(writer, 200, fields)
                return

            if self._auth_token is not None and method == "GET" and path == "/api/system/notifications":
                holds = self._brain.get_status_snapshot()["held_approvals"]
                await self._send_json(writer, 200, {"approvals": [
                    {field: hold.get(field) for field in ("task_id", "session_id", "organ_name")}
                    for hold in holds
                ]})
                return

            if self._shutdown is not None and method == "POST" and path == "/api/system/shutdown":
                await self._send_json(writer, 200, {"ok": True})
                self._shutdown()
                return

            if method == "GET" and path == "/api/events":
                await self._serve_sse(writer)
                return

            if method == "GET" and path == "/api/state":
                await self._send_json(writer, 200, self.build_full_state())
                return

            if path == "/api/organs" or path.startswith("/api/organs/"):
                await self._organ_request(writer, method, path, data)
                return

            if method == "GET" and path == "/api/peers":
                await self._send_json(writer, 200, self._brain.get_status_snapshot()["peer_space"])
                return

            if self._history is not None:
                if method == "GET" and path == "/api/workspace/events":
                    session_id = query.get("session_id", [""])[0]
                    if session_id and not _identifier(session_id):
                        await self._send_json(writer, 400, {"error": "无效的会话编号"})
                        return
                    await self._serve_sse(writer, session_id)
                    return
                if method == "GET" and path == "/api/sessions":
                    await self._send_json(writer, 200, {
                        "sessions": [session.to_dict() for session in self._history.list_sessions()],
                    })
                    return
                if method == "POST" and path == "/api/sessions":
                    if self._workspace_error is not None:
                        await self._send_json(writer, 503, {"error": self._workspace_error})
                        return
                    session_id = data.get("session_id", uuid4().hex)
                    if not _identifier(session_id) or session_id == DEFAULT_SESSION_ID:
                        await self._send_json(writer, 400, {"error": "无效的会话编号"})
                        return
                    session, created = self._history.create_session(session_id)
                    if created:
                        self._broadcast("session", session.to_dict())
                    await self._send_json(writer, 201 if created else 200, {"session": session.to_dict()})
                    return
                if method == "GET" and path.startswith("/api/sessions/"):
                    session_id = path.removeprefix("/api/sessions/")
                    before = query.get("before", [None])[0]
                    if before is not None and (not re.fullmatch(r"[0-9]{1,18}", before) or int(before) == 0):
                        await self._send_json(writer, 400, {"error": "无效的分页位置"})
                        return
                    page = self._session_page(session_id, int(before) if before is not None else None)
                    if page["session"] is None:
                        await self._send_json(writer, 404, {"error": "找不到会话"})
                    else:
                        await self._send_json(writer, 200, page)
                    return

            if method == "GET" and path.startswith("/api/task-files/"):
                await self._serve_task_file(writer, path, inline=(query.get("inline") == ["1"]))
                return

            if method == "POST" and path == "/api/chat":
                if self._history is not None:
                    await self._submit_chat(writer, data)
                    return
                text = str(data.get("text", "")).strip()
                if text:
                    request_id = data.get("request_id", "")
                    payload = {"text": text}
                    if isinstance(request_id, str) and 0 < len(request_id) <= 64:
                        if request_id in self._chat_requests:
                            if self._chat_requests[request_id] != text:
                                await self._send_json(writer, 409, {"error": "这条请求编号已用于另一条消息"})
                            else:
                                await self._send_json(writer, 200, {"ok": True})
                            return
                        payload["request_id"] = request_id
                    await self._bus.publish(
                        NeuralEvent(
                            kind=EventKind.USER_MESSAGE,
                            lamp=SignalLamp.YELLOW,
                            source="web_dashboard",
                            payload=payload,
                        )
                    )
                    if "request_id" in payload:
                        self._chat_requests[request_id] = text
                        if len(self._chat_requests) > 512:
                            self._chat_requests.pop(next(iter(self._chat_requests)))
                await self._send_json(writer, 200, {"ok": True})
                return

            if method == "POST" and path == "/api/approve":
                approved = data.get("approved")
                task_id = data.get("task_id")
                session_id = data.get("session_id")
                if session_id is not None and self._workspace_error is not None:
                    await self._send_json(writer, 503, {"error": self._workspace_error})
                    return
                if type(approved) is not bool or not isinstance(task_id, str) or not task_id:
                    await self._send_json(writer, 400, {"error": "请提供任务号和审批决定"})
                    return
                holds = self._brain.get_status_snapshot()["held_approvals"]
                if task_id in self._pending_approvals or not any(
                    hold["task_id"] == task_id and (session_id is None or hold.get("session_id") == session_id)
                    for hold in holds
                ):
                    await self._send_json(writer, 409, {"error": "任务已处理或不在等待审批"})
                    return
                self._pending_approvals.add(task_id)
                try:
                    await self._bus.publish(NeuralEvent(
                        kind=EventKind.APPROVAL_RESOLVED,
                        lamp=SignalLamp.RED,
                        source="human_chairman",
                        payload={"task_id": task_id, "approved": approved},
                    ))
                except Exception:
                    self._pending_approvals.discard(task_id)
                    raise
                await self._send_json(writer, 200, {"ok": True})
                return

            if method == "POST" and path == "/api/sleep":
                try:
                    report = await self._consolidator.run_sleep_cycle_async()
                except OSError:
                    logger.exception("Could not persist the sleep checkpoint")
                    await self._send_json(writer, 503, {"error": "这次未能保存复盘进度。请稍后重试。"})
                    return
                await self._send_json(writer, 200, {"ok": True, "report": report.to_dict()})
                return

            if method == "POST" and path == "/api/dnd":
                enabled = bool(data.get("enabled", False))
                flushed = self._brain.set_focus_dnd_mode(enabled)
                await self._send_json(writer, 200, {"ok": True, "focus_dnd_mode": enabled, "flushed": flushed})
                return

            if method == "POST" and path == "/api/patrol":
                if data.get("anomaly"):
                    self._scheduler.trigger_webhook_alarm("线上接口门铃监控", "支付网关延迟飙升至 4800ms！")
                else:
                    self._scheduler.trigger_routine_patrol("每小时静默健康巡检")
                await self._send_json(writer, 200, {"ok": True})
                return

            if method == "GET":
                await self._serve_static(writer, path)
                return

            await self._send_json(writer, 404, {"error": "not found"})
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            pass
        except (ValueError, UnicodeError):
            await self._send_json(writer, 400, {"error": "请求格式无效"})
        except Exception:
            logger.exception("Dashboard request failed")
            if not writer.is_closing():
                await self._send_json(writer, 503, {"error": "服务暂时无法处理请求，请重试"})
        finally:
            self._client_writers.discard(writer)
            writer.close()

    async def _organ_request(
        self, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
    ) -> None:
        manager = self._brain.dynamic_organs
        if manager is None:
            await self._send_json(writer, 404, {"error": "专员管理当前不可用。"})
            return
        parts = path.split("/")[3:]
        status = 200
        try:
            if not parts and method == "GET":
                result = {"organs": self._brain.list_managed_organs()}
            elif not parts and method == "POST":
                status, result = 201, manager.create_manual(data).to_dict()
            elif len(parts) == 1 and method == "PATCH":
                result = manager.edit(parts[0], data).to_dict()
            elif len(parts) == 2 and parts[1] == "skill" and method == "GET":
                result = {"skill_markdown": manager.read_skill(parts[0])}
            elif len(parts) == 2 and parts[1] == "lifecycle" and method == "POST":
                if not isinstance(action := data.get("action"), str):
                    raise ValueError("请提供生命周期操作。")
                result = manager.lifecycle(parts[0], action).to_dict()
            elif not parts or len(parts) == 1 or (len(parts) == 2 and parts[1] in {"skill", "lifecycle"}):
                status, result = 405, {"error": "此专员接口不支持该请求方法。"}
            else:
                status, result = 404, {"error": "专员接口不存在。"}
        except (KeyError, FileNotFoundError):
            status, result = 404, {"error": "找不到指定专员或操作手册。"}
        except ValueError as exc:
            status, result = 400, {"error": str(exc)}
        except OSError:
            logger.exception("Could not access specialist registry files")
            status, result = 503, {"error": "暂时无法访问专员操作手册。"}
        await self._send_json(writer, status, result)

    async def _submit_chat(self, writer: asyncio.StreamWriter, data: dict[str, Any]) -> None:
        assert self._history is not None
        if self._workspace_error is not None:
            await self._send_json(writer, 503, {"error": self._workspace_error})
            return
        requested_session = data.get("session_id")
        text = data.get("text")
        request_id = data.get("request_id")
        if requested_session is None:
            session_id = DEFAULT_SESSION_ID
            if not isinstance(request_id, str) or not 0 < len(request_id) <= 64:
                request_id = uuid4().hex
            if not isinstance(text, str) or not text.strip():
                await self._send_json(writer, 200, {"ok": True})
                return
        else:
            if not (_identifier(requested_session) and _identifier(request_id)):
                await self._send_json(writer, 400, {"error": "请提供有效的会话编号和消息编号"})
                return
            session_id = requested_session
        if not isinstance(text, str) or not text.strip() or len(text) > 120_000:
            await self._send_json(writer, 400, {"error": "请输入 1 至 120000 个字符的消息"})
            return
        if requested_session is None:
            self._history.create_session(session_id, "原看板对话")
        elif self._history.get_session(session_id) is None:
            await self._send_json(writer, 404, {"error": "找不到会话"})
            return
        text = text.strip()
        turn, created = self._history.add_turn(ChatTurn(session_id, request_id, text))
        if turn.user_text != text:
            await self._send_json(writer, 409, {"error": "这条消息编号已用于另一条消息"})
            return
        if created:
            try:
                await self._bus.publish(NeuralEvent(
                    EventKind.USER_MESSAGE, SignalLamp.YELLOW, "web_dashboard",
                    {"text": text, "session_id": session_id, "request_id": request_id},
                ))
            except asyncio.QueueFull:
                turn.status = "failed"
                turn.error = "消息队列已满，请稍后重发。"
                self._history.save_turn(turn)
            self._broadcast_session(session_id)
            self._broadcast("turn", self._display_turn(turn), session_id=session_id)
        await self._send_json(writer, 200, {"ok": True, "turn": self._display_turn(turn)})

    def _accepts_request(self, headers: dict[str, str]) -> bool:
        host = headers.get("host", "").lower()
        allowed_hosts = self._hosts | {f"{name}:{self.bound_port}" for name in self._hosts}
        origin = headers.get("origin")
        return (
            host in allowed_hosts
            and (origin is None or origin.lower() == f"http://{host}")
            and headers.get("sec-fetch-site") in (None, "same-origin", "none")
        )

    async def _serve_static(self, writer: asyncio.StreamWriter, path: str) -> None:
        directory = self._static_dir
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        if path == "/workspace":
            writer.write(b"HTTP/1.1 308 Permanent Redirect\r\nLocation: /workspace/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        if path.startswith("/workspace/"):
            if self._frontend_dir is None or not (self._frontend_dir / "index.html").is_file():
                await self._send_json(writer, 404, {"error": "请先在项目根目录运行 npm --prefix web run build"})
                return
            directory = self._frontend_dir
            rel = path.removeprefix("/workspace/") or "index.html"
        candidate = (directory / rel).resolve()
        if not candidate.is_relative_to(directory) or not candidate.is_file():
            await self._send_json(writer, 404, {"error": "static asset not found"})
            return

        mime, _ = mimetypes.guess_type(str(candidate))
        content_type = mime or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"

        policy = _DESKTOP_CSP if self._auth_token is not None and candidate.suffix.lower() == ".html" else None
        await self._send_file(writer, candidate.read_bytes(), content_type, csp=policy)

    def _artifact_path(self, rel: str) -> Path | None:
        relative = Path(rel)
        if relative.is_absolute() or any(part.startswith(".") for part in relative.parts):
            return None
        prefix, _, tail = rel.partition("/")
        root = self._app_file_dirs.get(prefix, self._workspace_dir)
        if root is None:
            return None
        path = (root / (tail if prefix in self._app_file_dirs else rel)).resolve()
        if path.is_relative_to(root) and not any(part.startswith(".") for part in path.relative_to(root).parts):
            return path
        return None

    def _artifact_revision(self, rel: str) -> str:
        try:
            path = self._artifact_path(rel)
            if path is not None:
                info = path.stat()
                if stat.S_ISREG(info.st_mode):
                    return _revision(info)
        except (OSError, RuntimeError, ValueError):
            pass
        return "unavailable"

    @staticmethod
    def _inline_mime_and_csp(filename: str) -> tuple[str, str | None, bool]:
        ext = Path(filename).suffix.lower()
        image_mimes = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".bmp": "image/bmp",
            ".ico": "image/x-icon",
        }
        if ext in image_mimes:
            return image_mimes[ext], None, True
        if ext == ".svg":
            return "image/svg+xml", "sandbox", True
        if ext in (".html", ".htm"):
            return "text/html; charset=utf-8", "sandbox allow-scripts", True
        if ext == ".json":
            return "application/json; charset=utf-8", None, True
        if ext in (".md", ".markdown", ".txt", ".log", ".csv", ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".yaml", ".yml", ".xml", ".patch"):
            return "text/plain; charset=utf-8", None, True
        return "application/octet-stream", None, False

    async def _serve_task_file(self, writer: asyncio.StreamWriter, url_path: str, *, inline: bool = False) -> None:
        task_id, _, index = url_path.removeprefix("/api/task-files/").partition("/")
        if _identifier(task_id) and index.isascii() and index.isdecimal() and len(index) < 4:
            saved = self._history.get_artifact(task_id, int(index)) if self._history is not None else None
            rel, revision = saved or (self._brain.get_task_artifact(task_id, int(index)), None)
            path = self._artifact_path(rel) if rel else None
            if path is not None and path.is_file():
                try:
                    limit = 64 * 1024 * 1024 if self._auth_token is not None else None
                    raw = await asyncio.to_thread(_read_artifact, path, revision, limit)
                except _ArtifactChanged:
                    await self._send_json(writer, 409, {"error": "这份任务文件已被修改，原版本不可用。"})
                    return
                except _ArtifactTooLarge:
                    await self._send_json(writer, 413, {"error": "任务文件超过 64 MiB 的桌面读取上限。"})
                    return
                except FileNotFoundError:
                    pass
                else:
                    if inline:
                        mime, csp, allow_inline = self._inline_mime_and_csp(path.name)
                        await self._send_file(writer, raw, mime, filename=path.name, inline=allow_inline, csp=csp)
                    else:
                        await self._send_file(writer, raw, "application/octet-stream", filename=path.name)
                    return
        await self._send_json(writer, 404, {"error": "找不到任务文件"})

    @staticmethod
    async def _send_file(
        writer: asyncio.StreamWriter,
        raw: bytes,
        mime: str,
        filename: str | None = None,
        *,
        inline: bool = False,
        csp: str | None = None,
    ) -> None:
        mode = "inline" if inline else "attachment"
        disposition = f"Content-Disposition: {mode}; filename*=UTF-8''{quote(filename)}\r\n" if filename else ""
        csp_header = f"Content-Security-Policy: {csp}\r\n" if csp else ""
        header = (
            f"HTTP/1.1 200 OK\r\n"
            f"Content-Type: {mime}\r\n"
            f"Content-Length: {len(raw)}\r\n"
            f"{disposition}"
            f"{csp_header}"
            f"X-Content-Type-Options: nosniff\r\n"
            f"Cache-Control: no-cache\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("utf-8")
        writer.write(header + raw)
        await writer.drain()
        writer.close()

    async def _serve_sse(self, writer: asyncio.StreamWriter, session_id: str | None = None) -> None:
        header = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/event-stream; charset=utf-8\r\n"
            "Cache-Control: no-cache\r\n"
            "Connection: keep-alive\r\n\r\n"
        ).encode("utf-8")
        q: StreamQueue = asyncio.Queue(maxsize=128)
        self._sse_clients[q] = (writer, session_id)
        try:
            state = self.build_full_state() if session_id is None else self._workspace_snapshot(session_id)
            snapshot = json.dumps(state, ensure_ascii=False)
            writer.write(header + f"event: snapshot\ndata: {snapshot}\n\n".encode("utf-8"))
            await writer.drain()
            while not writer.is_closing():
                try:
                    name, ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    prefix = f"event: {name}\n" if name else ""
                    chunk = f"{prefix}data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                except asyncio.TimeoutError:
                    chunk = b": keepalive\n\n"
                writer.write(chunk)
                await writer.drain()
        except Exception:
            pass
        finally:
            self._sse_clients.pop(q, None)
            try:
                writer.close()
            except Exception:
                pass

    @staticmethod
    async def _send_json(writer: asyncio.StreamWriter, status: int, data: dict[str, Any]) -> None:
        reason = HTTPStatus(status).phrase
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        header = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(raw)}\r\n"
            "Cache-Control: no-store\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("utf-8")
        writer.write(header + raw)
        await writer.drain()
        writer.close()
