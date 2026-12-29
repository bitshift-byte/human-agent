"""Lightweight zero-dependency asyncio HTTP + SSE server tapping NerveBus read-only."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from collections import deque
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceRollbackStore
from human_agent.channels.scheduler import HeartbeatScheduler
from human_agent.contracts import (
    DEFAULT_SESSION_ID,
    ChatTurn,
    EventKind,
    LongTermGoal,
    NeuralEvent,
    ObservationEvent,
)
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain
from human_agent.ports import (
    A2ACollaborationPort,
    ConversationStore,
    GraphStore,
    IMGatewayPort,
    MCPRegistryPort,
    MemoryMarkdownPort,
    ProactiveStore,
    ProprioceptionStore,
    RuntimeSettingsPort,
    SkillEvolutionPort,
    SkillRegistryPort,
    SystemSettingsPort,
    UserSchedulePort,
)

from .http_transport import (
    MAX_ATTACHMENT_REQUEST_BYTES,
    MAX_REQUEST_BYTES,
    accepts_request,
    artifact_revision,
    parse_http_request,
    send_json,
    serve_static,
)
from .routes_a2a import handle_a2a_protocol_routes, is_a2a_protocol_path
from .routes_admin import environment_summary, handle_admin_routes, read_offline_eval_report
from .routes_goals import dispatch_goal, handle_goal_routes, settle_goal
from .routes_sessions import enqueue_turn, handle_session_routes, list_workspace_files
from .workspace import TURN_EVENT_KINDS, completion_feedback_preview, display_task, display_tool_step, project_turn

logger = logging.getLogger(__name__)
_PAGE_SIZE = 30
StreamQueue = asyncio.Queue[tuple[str | None, dict[str, Any]]]
_STORAGE_ERROR = "会话存储发生错误。请重启服务后检查未完成的任务。"


class DashboardServer:
    """EEG Monitor Web Server: observes NerveBus via tap() and dispatches requests to focused route modules."""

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
        proprioception: ProprioceptionStore | None = None,
        frontend_dir: Path | None = None,
        nightly_status: Callable[[], dict[str, Any]] | None = None,
        *,
        runtime_settings: RuntimeSettingsPort | None = None,
        system_settings: SystemSettingsPort | None = None,
        auth_token: str | None = None,
        shutdown: Callable[[], None] | None = None,
        app_file_dirs: Mapping[str, Path] | None = None,
        mcp_registry: MCPRegistryPort | None = None,
        skill_registry: SkillRegistryPort | None = None,
        skill_evolution: SkillEvolutionPort | None = None,
        user_schedules: UserSchedulePort | None = None,
        memory_markdown: MemoryMarkdownPort | None = None,
        im_gateway: IMGatewayPort | None = None,
        peer_collaboration: A2ACollaborationPort | None = None,
        proactive_webhook: Callable[[dict[str, Any]], ObservationEvent] | None = None,
        proactive_webhook_token: str = "",
        proactive_store: ProactiveStore | None = None,
        logs_dir: Path | None = None,
    ) -> None:
        self._bus = bus
        self._store = store
        self._brain = brain
        self._consolidator = consolidator
        self._scheduler = scheduler
        self._nightly_status = nightly_status
        self._runtime_settings = runtime_settings
        self._system_settings = system_settings
        self._mcp_registry = mcp_registry
        self._skill_registry = skill_registry
        self._skill_evolution = skill_evolution
        self._user_schedules = user_schedules
        self._memory_markdown = memory_markdown
        self._im_gateway = im_gateway
        self._peer_collaboration = peer_collaboration
        self._proactive_webhook = proactive_webhook
        self._proactive_webhook_token = proactive_webhook_token.encode()
        self._proactive_store = proactive_store
        self._auth_token = auth_token.encode() if auth_token else None
        self._shutdown = shutdown
        self._app_file_dirs = {name: path.resolve() for name, path in (app_file_dirs or {}).items()}
        self._host = host
        self._port = port
        self._hosts = {"127.0.0.1", "localhost", "[::1]", f"[{host}]" if ":" in host else host.lower()}
        self._workspace_dir = workspace_dir.resolve() if workspace_dir else None
        self._logs_dir = (
            logs_dir.resolve()
            if logs_dir is not None
            else ((self._workspace_dir / "data" / "logs").resolve() if self._workspace_dir else None)
        )
        web_dist = (self._workspace_dir / "web" / "dist").resolve() if self._workspace_dir else None
        self._static_dir = (
            web_dist
            if self._auth_token is None and web_dist is not None and (web_dist / "index.html").is_file()
            else Path(__file__).resolve().parent.parent / "static"
        )
        self._frontend_dir = frontend_dir.resolve() if frontend_dir else None
        self._history = conversations
        self._proprioception = proprioception
        self._workspace_error: str | None = None
        self._instance_id = uuid4().hex
        self._sse_clients: dict[StreamQueue, tuple[asyncio.StreamWriter, str | None]] = {}
        self._client_writers: set[asyncio.StreamWriter] = set()
        self._stopping = False
        self._pending_approvals: set[str] = set()
        self._task_drafts: dict[tuple[str, str], dict[str, str]] = {}
        self._task_thinking: dict[tuple[str, str], dict[str, str]] = {}
        self._reply_drafts: dict[tuple[str, str], str] = {}
        self._reply_thinking: dict[tuple[str, str], str] = {}
        self._chat_requests: dict[str, str] = {}
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=25)
        self._conversation: deque[dict[str, Any]] = deque(maxlen=80)
        self._env_cache: tuple[float, dict[str, Any]] | None = None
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
        if (
            event.kind == EventKind.PROACTIVE_THOUGHT or event.payload.get("proactive_observation_id")
            or (event.kind == EventKind.SLEEP_REPORT and self._proactive_store is not None)
        ):
            self._broadcast("proactive", {})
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
        if payload.get("proactive_observation_id"):
            return  # Proactive notices and approvals have their own durable journal.
        if event.kind == EventKind.BOARD_UPDATED:
            if self._proprioception is not None and (plan_id := payload.get("plan_id")):
                snapshot = self._proprioception.get_board_snapshot(str(plan_id))
                self._broadcast(
                    "board",
                    {
                        "plan_id": str(plan_id),
                        "reason": str(payload.get("reason", "updated")),
                        "step_id": payload.get("step_id"),
                        "board": snapshot.to_dict() if snapshot is not None else None,
                    },
                    session_id=payload.get("session_id"),
                )
            return
        if event.kind in (EventKind.BRAIN_REPLY_DELTA, EventKind.ORGAN_STREAM):
            if (session_id := payload.get("session_id")) and payload.get("request_id"):
                if event.kind == EventKind.ORGAN_STREAM:
                    self._project_task_stream(session_id, serializable["payload"])
                else:
                    key = (session_id, payload["request_id"])
                    if payload.get("reset"):
                        self._reply_drafts.pop(key, None)
                        self._reply_thinking.pop(key, None)
                    else:
                        if text := payload.get("text"):
                            self._reply_drafts[key] = (self._reply_drafts.get(key, "") + text)[:32000]
                        if thinking := payload.get("thinking"):
                            self._reply_thinking[key] = (self._reply_thinking.get(key, "") + thinking)[:16000]
                self._broadcast(event.kind.value, serializable, session_id=session_id)
            return
        if event.kind in TURN_EVENT_KINDS and (session_id := payload.get("session_id")):
            turn = self._history.get_turn(session_id, payload["request_id"])
            if turn is not None:
                previous = turn.pending_approvals
                project_turn(turn, event, self._store, self._workspace_dir)
                if event.kind == EventKind.BRAIN_REPLY:
                    key = (session_id, turn.request_id)
                    if turn.status != "pending":
                        self._reply_drafts.pop(key, None)
                        thought = self._reply_thinking.pop(key, "")
                    else:
                        thought = self._reply_thinking.get(key, "")
                    if thought and not turn.thinking_text:
                        turn.thinking_text = thought[:16000]
                artifacts = ()
                if event.kind in (EventKind.ORGAN_PROGRESS, EventKind.ORGAN_RESULT):
                    task = payload["task"]
                    if task["status"] not in ("running", "held"):
                        self._task_drafts.pop((session_id, task["task_id"]), None)
                        self._task_thinking.pop((session_id, task["task_id"]), None)
                    else:
                        if drafts := self._task_drafts.get((session_id, task["task_id"])):
                            for step in task["step_details"]:
                                if step["status"] != "running":
                                    drafts.pop(step["step_id"], None)
                        if thoughts := self._task_thinking.get((session_id, task["task_id"])):
                            for step in task["step_details"]:
                                if step["status"] != "running":
                                    thoughts.pop(step["step_id"], None)
                    artifacts = tuple(
                        (task["task_id"], index, rel, artifact_revision(self, rel))
                        for index, rel in enumerate(task["artifact_paths"])
                    )
                self._history.save_turn(turn, artifacts)
                if (
                    self._brain.goals and turn.request_id.startswith("goal_") and not turn.incomplete
                    and not (event.kind == EventKind.SPINAL_RELEASED and payload.get("approved"))
                ):
                    asyncio.get_running_loop().call_soon(self._settle_goal, session_id, turn.request_id)
                self._broadcast("turn", self._display_turn(turn), session_id=session_id)
                if previous != turn.pending_approvals:
                    self._broadcast_session(session_id)
        if event.kind == EventKind.SYNAPSE_UPDATED and payload.get("reason") in (
            "a2a_inbound_started", "a2a_inbound_completed", "peer_space_changed", "peers_archived",
        ):
            sid = str(payload.get("session_id") or "")
            rid = str(payload.get("request_id") or "")
            if sid:
                self._broadcast_session(sid)
                if rid and (turn := self._history.get_turn(sid, rid)) is not None:
                    self._broadcast("turn", self._display_turn(turn), session_id=sid)
            self._broadcast("peer_space", self._brain.get_status_snapshot()["peer_space"])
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
        if payload["kind"] in ("tool_start", "tool_end", "note", "thinking"):
            turn = self._history.get_turn(session_id, payload["request_id"])
            if turn is not None:
                task = next((item for item in turn.tasks if item.task_id == task_id), None)
                if task is not None and task.status in ("running", "held"):
                    task.upsert_tool_step(payload["feed_item"])
                    self._history.save_turn(turn)
            return
        step_id = payload.get("step_id", "")
        if payload["kind"] == "thinking_delta":
            thoughts = self._task_thinking.setdefault((session_id, task_id), {})
            prefix = "" if payload.get("reset") else thoughts.get(step_id, "")
            thoughts[step_id] = (prefix + payload["delta"])[:16000]
            return
        drafts = self._task_drafts.setdefault((session_id, task_id), {})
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
        rollback_store = WorkspaceRollbackStore(self._workspace_dir) if self._workspace_dir else None
        tasks = [display_task(task, self._workspace_dir) for task in data["tasks"]]
        if rollback_store is not None:
            for task in tasks:
                try:
                    info = rollback_store.summary(task["task_id"])
                except (OSError, ValueError):
                    info = None
                if info is not None:
                    task["rollback"] = info
        data["tasks"] = tasks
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

    def _environment_summary(self) -> dict[str, Any]:
        return environment_summary(self)

    def _read_offline_eval_report(self) -> dict[str, Any] | None:
        return read_offline_eval_report(self)

    def _list_workspace_files(self, query: str, limit: int) -> list[dict[str, Any]]:
        return list_workspace_files(self._workspace_dir, query, limit)

    def _enqueue_turn(self, turn: ChatTurn, source: str) -> None:
        enqueue_turn(self, turn, source)

    def _dispatch_goal(self, goal: LongTermGoal) -> None:
        dispatch_goal(self, goal)

    def _settle_goal(self, session: str, request: str) -> None:
        settle_goal(self, session, request)

    def build_full_state(self, session_id: str | None = None) -> dict[str, Any]:
        status = self._brain.get_status_snapshot(session_id)
        status["environment"] = self._environment_summary()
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
            "default_workspace": str(self._workspace_dir) if self._workspace_dir is not None else "",
            "task_drafts": {
                task_id: drafts for (owner, task_id), drafts in self._task_drafts.items()
                if owner == session_id and drafts
            },
            "task_thinking": {
                task_id: thoughts for (owner, task_id), thoughts in self._task_thinking.items()
                if owner == session_id and thoughts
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
                if self._brain.goals:
                    self._brain.goals.recover()
                    if self._brain.goals.decisions:
                        await asyncio.to_thread(self._brain.goals.decisions.recover)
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
            parsed = await parse_http_request(reader)
            if parsed is None:
                writer.close()
                return
            method, path, query, headers = parsed

            if is_a2a_protocol_path(path):
                await handle_a2a_protocol_routes(self, reader, writer, method, path, headers)
                return

            if not accepts_request(self, headers):
                await send_json(writer, 403, {"error": "请从同源页面使用看板"})
                return

            if self._auth_token is not None and (path == "/api" or path.startswith("/api/")) and path != "/api/proactive/webhook":
                token = headers.get("x-ha-desktop-token", "").encode()
                if not hmac.compare_digest(token, self._auth_token):
                    await send_json(writer, 401, {"error": "桌面会话未授权，请重新打开应用。"})
                    return

            content_length = int(headers.get("content-length", "0"))
            max_bytes = (
                MAX_ATTACHMENT_REQUEST_BYTES
                if method == "POST" and path.endswith("/attachments")
                else MAX_REQUEST_BYTES
            )
            if not 0 <= content_length <= max_bytes:
                await send_json(writer, 413, {"error": "请求内容太长"})
                return
            body_bytes = await reader.readexactly(content_length) if content_length > 0 else b""
            data: dict[str, Any] = {}
            if method in {"POST", "PATCH", "PUT"}:
                data = json.loads(body_bytes or b"{}")
                if not isinstance(data, dict):
                    await send_json(writer, 400, {"error": "请提供 JSON 对象"})
                    return

            if await handle_goal_routes(self, writer, method, path, query, data):
                return
            if await handle_admin_routes(self, writer, method, path, query, headers, data):
                return
            if await handle_session_routes(self, writer, method, path, query, data):
                return
            if method == "GET":
                await serve_static(self, writer, path)
                return

            await send_json(writer, 404, {"error": "not found"})
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            logger.debug("Dashboard client disconnected during request")
        except (ValueError, UnicodeError):
            await send_json(writer, 400, {"error": "请求格式无效"})
        except Exception:
            logger.exception("Dashboard request failed")
            if not writer.is_closing():
                await send_json(writer, 503, {"error": "服务暂时无法处理请求，请重试"})
        finally:
            self._client_writers.discard(writer)
            writer.close()
