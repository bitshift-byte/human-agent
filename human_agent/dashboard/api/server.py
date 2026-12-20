"""Lightweight zero-dependency asyncio HTTP + SSE server tapping NerveBus read-only."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Mapping
from dataclasses import asdict
import hmac
import json
import logging
import mimetypes
import os
import re
import stat
import subprocess
import time
from collections import deque
from http import HTTPStatus
from human_agent.core.cognition import DecisionError
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse
from uuid import uuid4

from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.channels.scheduler import HeartbeatScheduler
from human_agent.contracts import (
    DEFAULT_SESSION_ID, ChatTurn, LongTermGoal, EventKind, FeedbackVerdict, IMChannelConfig, MCPServerConfig, NeuralEvent,
    ObservationEvent, ObservationSourceKind, ProactiveMode, SignalLamp, UserScheduleSpec, utc_now_iso,
)
from human_agent.core.bus import NerveBus
from human_agent.core.dynamic_organs import OrganMemoryConflict
from human_agent.core.goals import GoalConflict
from human_agent.core.proactive import ProspectiveTracker
from human_agent.core.supervisor import SupervisorBrain
from human_agent.ports import (
    ConversationStore, CredentialStoreError, GraphStore, IMGatewayPort, MCPRegistryPort, MemoryMarkdownPort,
    ProactiveStore, ProprioceptionStore, RuntimeSettingsPort, SkillEvolutionPort, SkillRegistryPort, SystemSettingsPort,
    UserSchedulePort,
)

from .evaluation import growth_metrics
from .proactive import workbench
from .skill_growth import skill_growth_request
from .specialist_growth import specialist_growth_request
from .workspace import TURN_EVENT_KINDS, completion_feedback_preview, display_task, display_tool_step, project_turn


logger = logging.getLogger(__name__)
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_PAGE_SIZE = 30
_MAX_REQUEST_BYTES = 768 * 1024
_MAX_ATTACHMENT_REQUEST_BYTES = 10 * 1024 * 1024
_MAX_ATTACHMENT_DECODED_BYTES = 6 * 1024 * 1024
_ALLOWED_ATTACHMENT_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".txt", ".md", ".markdown", ".json", ".csv", ".log", ".yaml", ".yml", ".xml", ".pdf",
    ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".sql", ".sh",
})
_IGNORED_WORKSPACE_DIRS = frozenset({
    ".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    "dist", "build", "target", ".human-agent-worktrees", "data",
})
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
    expected = revision[7:] if revision and revision.startswith("sha256:") else None
    if expected is not None:
        revision = None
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
        if expected is not None:
            import hashlib
            if hashlib.sha256(data).hexdigest() != expected:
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
        proactive_webhook: Callable[[dict[str, Any]], ObservationEvent] | None = None,
        proactive_webhook_token: str = "",
        proactive_store: ProactiveStore | None = None,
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
        self._reply_drafts: dict[tuple[str, str], str] = {}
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
                if (self._brain.goals and turn.request_id.startswith("goal_") and not turn.incomplete
                        and not (event.kind == EventKind.SPINAL_RELEASED and payload.get("approved"))):
                    # Let approval release and any follow-up dispatch finish before reading the final state.
                    asyncio.get_running_loop().call_soon(self._settle_goal, session_id, turn.request_id)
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

    def _environment_summary(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._env_cache is not None and now - self._env_cache[0] < 5.0:
            return dict(self._env_cache[1])
        workspace = self._workspace_dir
        summary: dict[str, Any] = {
            "workspace_name": workspace.name if workspace else "",
            "workspace_path": str(workspace) if workspace else "",
            "git_branch": None,
            "git_dirty_count": 0,
            "sandbox_mode": os.environ.get("HUMAN_AGENT_SANDBOX", "auto"),
        }
        if self._runtime_settings is not None:
            try:
                rt = self._runtime_settings.load()
                if rt.get("sandbox"):
                    summary["sandbox_mode"] = str(rt["sandbox"])
            except Exception:
                pass
        if workspace is not None and (workspace / ".git").exists():
            try:
                branch_proc = subprocess.run(
                    ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                    cwd=str(workspace), capture_output=True, text=True, timeout=1.5, check=False,
                )
                if branch_proc.returncode == 0:
                    summary["git_branch"] = branch_proc.stdout.strip() or None
                status_proc = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=str(workspace), capture_output=True, text=True, timeout=1.5, check=False,
                )
                if status_proc.returncode == 0:
                    summary["git_dirty_count"] = sum(1 for line in status_proc.stdout.splitlines() if line.strip())
            except Exception:
                pass
        self._env_cache = (now, summary)
        return dict(summary)

    def build_full_state(self) -> dict[str, Any]:
        status = self._brain.get_status_snapshot()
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

            if self._auth_token is not None and (path == "/api" or path.startswith("/api/")) and path != "/api/proactive/webhook":
                token = headers.get("x-ha-desktop-token", "").encode()
                if not hmac.compare_digest(token, self._auth_token):
                    await self._send_json(writer, 401, {"error": "桌面会话未授权，请重新打开应用。"})
                    return

            content_length = int(headers.get("content-length", "0"))
            max_bytes = (
                _MAX_ATTACHMENT_REQUEST_BYTES
                if method == "POST" and path.endswith("/attachments")
                else _MAX_REQUEST_BYTES
            )
            if not 0 <= content_length <= max_bytes:
                await self._send_json(writer, 413, {"error": "请求内容太长"})
                return
            body_bytes = await reader.readexactly(content_length) if content_length > 0 else b""
            data: dict[str, Any] = {}
            if method in {"POST", "PATCH", "PUT"}:
                data = json.loads(body_bytes or b"{}")
                if not isinstance(data, dict):
                    await self._send_json(writer, 400, {"error": "请提供 JSON 对象"})
                    return

            if path == "/api/decisions" or path.startswith("/api/decisions/"):
                await self._decision_request(writer, method, path, query, data)
                return

            if path == "/api/proactive/webhook":
                if self._proactive_webhook is None or not self._proactive_webhook_token:
                    await self._send_json(writer, 404, {"error": "观察 Webhook 尚未配置。"})
                elif method != "POST":
                    await self._send_json(writer, 405, {"error": "请用 POST 提交观察。"})
                elif not hmac.compare_digest(
                    headers.get("x-ha-observation-token", "").encode(), self._proactive_webhook_token,
                ):
                    await self._send_json(writer, 403, {"error": "观察 Webhook 凭据无效。"})
                else:
                    try:
                        observation = self._proactive_webhook(data)
                        self._scheduler.publish_observation(observation)
                    except ValueError as exc:
                        await self._send_json(writer, 400, {"error": str(exc)})
                    except asyncio.QueueFull:
                        await self._send_json(writer, 503, {"error": "观察队列繁忙，请稍后重试。"})
                    else:
                        await self._send_json(writer, 202, {"observation_id": observation.observation_id})
                return

            if path == "/api/organs/growth":
                code, result = specialist_growth_request(self._brain, method, data)
                await self._send_json(writer, code, result)
                return

            if path == "/api/skill-growth" and query.get("view")==["methods"]:
                sessions = query.get("session_id",[])
                manager = self._brain.goals
                if (len(sessions)!=1 or not manager or not manager.review or not manager.review.methods
                        or not self._history.get_session(sessions[0])):
                    await self._send_json(writer,404,{"error":"找不到当前对话或方法迁移未开启。"})
                    return
                try:
                    result = await asyncio.to_thread(manager.review.methods.manage,sessions[0],data if method=="POST" else {})
                    await self._send_json(writer,200,result)
                except ValueError as exc:
                    await self._send_json(writer,409,{"error":str(exc)})
                return

            if path == "/api/skill-growth":
                code, result = await asyncio.to_thread(
                    skill_growth_request, self._skill_evolution, self._history, method, query, data,
                )
                await self._send_json(writer, code, result)
                return

            if path in ("/api/evaluation", "/api/goals"):
                sessions = query.get("session_id", [])
                if (len(sessions) != 1 or not _identifier(sessions[0]) or not self._history
                        or not self._history.get_session(sessions[0])):
                    await self._send_json(writer, 404, {"error": "找不到对应对话。"})
                elif path == "/api/goals":
                    await self._goal_request(writer, method, sessions[0], data)
                elif method == "GET":
                    metrics = await asyncio.to_thread(
                        growth_metrics, self._store, self._history, self._proactive_store, sessions[0],
                        self._workspace_dir, self._skill_evolution,
                    )
                    if self._brain.goals and self._brain.goals.decisions:
                        snapshot = await asyncio.to_thread(self._brain.goals.decisions.view, sessions[0])
                        metrics["phase6"] = {k:snapshot[k] for k in ("calibration","enabled","training")}
                        for k in ("facts","previews","nights","candidates"):
                            metrics["phase6"][k] = len(snapshot[k])
                        dev = snapshot.get("development",{})
                        metrics["phase78"] = {
                            "methods":len(dev.get("methods",[])),
                            "lessons":len(dev.get("lessons",[])),
                            "active":sum(t["status"]=="active" for t in dev.get("method_trials",[])),
                            "observed":sum(t["status"]=="observed" for t in dev.get("simulations",[])),
                            "forecasts":sum("forecast" in p for p in snapshot["previews"]),
                            "disposition":"hold",
                        }
                        metrics["phase67"] = {
                            "sources": sum(s["status"]=="active" for s in snapshot["sources"]),
                            "completed": sum(t["status"]=="completed" for t in snapshot["trials"]),
                            "cleanups": sum(t["cleanup"]=="pending" for t in snapshot["trials"]),
                            "checked": sum(i["status"]=="checked" for i in snapshot["inquiries"]),
                            "reviews": sum(p["status"]=="review" for p in snapshot["panels"]),
                            "skills": sum(v["status"]=="active" for v in snapshot.get("skill_versions", [])),
                        }
                    await self._send_json(writer, 200, metrics)
                else:
                    await self._send_json(writer, 405, {"error": "评估结果仅支持查看。"})
                return

            if path == "/api/learning":
                await self._learning_request(writer, method, query, data)
                return

            if path == "/api/proactive" or path.startswith("/api/proactive/"):
                await self._proactive_request(writer, method, path, query, data)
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

            if self._system_settings is not None and path == "/api/settings/system":
                try:
                    if method == "GET":
                        fields = await asyncio.to_thread(self._system_settings.read_public)
                    elif method == "POST":
                        fields = await asyncio.to_thread(self._system_settings.save, data)
                    else:
                        await self._send_json(writer, 405, {"error": "不支持此设置请求。"})
                        return
                except ValueError as exc:
                    await self._send_json(writer, 400, {"error": str(exc)})
                except CredentialStoreError as exc:
                    await self._send_json(writer, 503, {"error": str(exc)})
                except OSError:
                    await self._send_json(writer, 503, {"error": "无法保存工作区系统设置。"})
                else:
                    await self._send_json(writer, 200, fields)
                return

            if self._system_settings is not None and path == "/api/settings/test-connection":
                if method != "POST":
                    await self._send_json(writer, 405, {"error": "不支持此测试请求。"})
                    return
                try:
                    result = await self._system_settings.test_connection(data)
                except ValueError as exc:
                    await self._send_json(writer, 400, {"error": str(exc)})
                else:
                    await self._send_json(writer, 200, result)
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

            if method == "GET" and path == "/api/approval-mode":
                await self._send_json(writer, 200, {"mode": self._brain.approval_mode.value})
                return

            if method == "POST" and path == "/api/approval-mode":
                raw_mode = data.get("mode") if isinstance(data, dict) else None
                try:
                    updated = self._brain.set_approval_mode(raw_mode)
                except ValueError:
                    await self._send_json(writer, 400, {"error": "无效的审批粒度，支持：untrusted、on-request、workspace-auto、never。"})
                    return
                self._broadcast("state", {"approval_mode": updated.value})
                await self._send_json(writer, 200, {"ok": True, "mode": updated.value})
                return

            if method == "GET" and path == "/api/shadow":
                await self._send_json(writer, 200, self._brain.get_shadow_snapshot())
                return

            if method == "POST" and path == "/api/shadow/purge":
                session_id = data.get("session_id") if isinstance(data, dict) else None
                root_task_id = data.get("root_task_id") if isinstance(data, dict) else None
                if session_id is not None and not isinstance(session_id, str):
                    await self._send_json(writer, 400, {"error": "session_id 须为字符串。"})
                    return
                if root_task_id is not None and not isinstance(root_task_id, str):
                    await self._send_json(writer, 400, {"error": "root_task_id 须为字符串。"})
                    return
                removed = self._brain.purge_shadow_observations(
                    session_id=session_id or None,
                    root_task_id=root_task_id or None,
                )
                await self._send_json(
                    writer,
                    200,
                    {"ok": True, "removed": removed, "remaining": self._brain.get_shadow_snapshot()["count"]},
                )
                return

            if path == "/api/organs" or path.startswith("/api/organs/"):
                await self._organ_request(writer, method, path, data)
                return

            if path == "/api/mcp/servers" or path.startswith("/api/mcp/servers/"):
                await self._mcp_request(writer, method, path, data)
                return

            if path == "/api/skills" or path.startswith("/api/skills/"):
                await self._skill_request(writer, method, path, data)
                return

            if path == "/api/skill-drafts" or path.startswith("/api/skill-drafts/"):
                await self._skill_draft_request(writer, method, path, query, data)
                return

            if path == "/api/schedules" or path.startswith("/api/schedules/"):
                await self._schedule_request(writer, method, path, data)
                return

            if path == "/api/memory/markdown" or path == "/api/memory/markdown/export":
                await self._memory_markdown_request(writer, method, path, query, data)
                return

            if path.startswith("/api/im/"):
                await self._im_request(writer, method, path, headers, data)
                return

            if method == "GET" and path == "/api/peers":
                await self._send_json(writer, 200, self._brain.get_status_snapshot()["peer_space"])
                return

            if method == "GET" and path == "/api/collab/plans":
                if self._proprioception is None:
                    await self._send_json(writer, 200, {"plans": []})
                    return
                raw_session = query.get("session_id", [None])[0]
                if raw_session is not None and raw_session != "" and not _identifier(raw_session):
                    await self._send_json(writer, 400, {"error": "无效的会话编号"})
                    return
                raw_limit = query.get("limit", ["20"])[0]
                if not re.fullmatch(r"[0-9]{1,3}", raw_limit):
                    await self._send_json(writer, 400, {"error": "无效的数量限制"})
                    return
                plans = self._proprioception.list_plans(
                    session_id=raw_session or None,
                    limit=int(raw_limit),
                )
                await self._send_json(writer, 200, {"plans": [item.to_dict() for item in plans]})
                return

            if method == "GET" and path.startswith("/api/collab/plans/"):
                plan_id = unquote(path.removeprefix("/api/collab/plans/"))
                if not _identifier(plan_id):
                    await self._send_json(writer, 400, {"error": "无效的编排编号"})
                    return
                if self._proprioception is None:
                    await self._send_json(writer, 404, {"error": "找不到编排看板"})
                    return
                snapshot = self._proprioception.get_board_snapshot(plan_id)
                if snapshot is None:
                    await self._send_json(writer, 404, {"error": "找不到编排看板"})
                else:
                    await self._send_json(writer, 200, {"board": snapshot.to_dict()})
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
                if method == "GET" and path == "/api/sessions/search":
                    q = query.get("q", [""])[0]
                    limit_raw = query.get("limit", ["20"])[0]
                    limit = max(1, min(50, int(limit_raw))) if limit_raw.isdigit() else 20
                    results = self._history.search_sessions(q, limit=limit)
                    await self._send_json(writer, 200, {"results": results})
                    return
                if method == "POST" and path.startswith("/api/sessions/") and path.endswith("/attachments"):
                    session_id = path.removeprefix("/api/sessions/").removesuffix("/attachments")
                    await self._handle_upload_attachment(writer, session_id, data)
                    return
                if method == "PATCH" and path.startswith("/api/sessions/"):
                    session_id = path.removeprefix("/api/sessions/")
                    if not _identifier(session_id):
                        await self._send_json(writer, 400, {"error": "无效的会话编号"})
                        return
                    title = data.get("title") if isinstance(data.get("title"), str) else None
                    pinned = data.get("pinned") if isinstance(data.get("pinned"), bool) else None
                    updated = self._history.update_session(session_id, title=title, pinned=pinned)
                    if updated is None:
                        await self._send_json(writer, 404, {"error": "找不到会话"})
                    else:
                        self._broadcast("session", updated.to_dict())
                        await self._send_json(writer, 200, {"session": updated.to_dict()})
                    return
                if method == "DELETE" and path.startswith("/api/sessions/"):
                    session_id = path.removeprefix("/api/sessions/")
                    if not _identifier(session_id):
                        await self._send_json(writer, 400, {"error": "无效的会话编号"})
                        return
                    await self._brain.wait_for_memory_writes(session_id)
                    # No await between these checks and deletion. A new turn cannot slip in.
                    if self._brain.session_busy(session_id):
                        await self._send_json(writer, 409, {"error": "请先停止正在生成的回复或处理这段对话中的任务。"})
                        return
                    if self._consolidator.running:
                        await self._send_json(writer, 409, {"error": "正在整理记忆，请在复盘结束后重试。"})
                        return
                    if self._skill_evolution is not None and self._history.get_session(session_id):
                        try:
                            self._skill_evolution.close_session(session_id)
                        except OSError:
                            logger.exception("Cannot revoke learned skills for %s", session_id)
                            await self._send_json(writer, 503, {"error": "暂时无法移除该会话的技能，请稍后重试。"})
                            return
                    deleted = self._history.delete_session(session_id)
                    if not deleted:
                        await self._send_json(writer, 404, {"error": "找不到会话"})
                    else:
                        self._brain.discard_session(session_id)
                        if self._im_gateway is not None:
                            self._im_gateway.discard_session(session_id)
                        for events in (self._conversation, self._recent_events):
                            kept = [ev for ev in events if ev["payload"].get("session_id") != session_id]
                            events.clear()
                            events.extend(kept)
                        for drafts in (self._reply_drafts, self._task_drafts):
                            for key in list(drafts):
                                if key[0] == session_id:
                                    drafts.pop(key)
                        if self._proactive_store is not None:
                            self._proactive_store.close_session(session_id)
                            self._brain.refresh_proactive_eligibility()
                        self._broadcast("session_deleted", {"session_id": session_id})
                        await self._send_json(writer, 200, {"ok": True, "session_id": session_id})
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

            if method == "GET" and path == "/api/memory/context":
                session_id = query.get("session_id", [DEFAULT_SESSION_ID])[0] or DEFAULT_SESSION_ID
                if not _identifier(session_id):
                    await self._send_json(writer, 400, {"error": "无效的会话编号"})
                    return
                ctx = self._brain.get_latest_memory_context(session_id)
                await self._send_json(writer, 200, {"memory_context": ctx})
                return

            if method == "PATCH" and path.startswith("/api/memory/topics/") and path.endswith("/state"):
                topic_id = path.removeprefix("/api/memory/topics/").removesuffix("/state")
                engine = self._brain.memory_engine
                if engine is None:
                    await self._send_json(writer, 503, {"error": "记忆引擎未启用"})
                    return
                if not topic_id or len(topic_id) > 80:
                    await self._send_json(writer, 400, {"error": "无效的话题编号"})
                    return
                updated = engine.update_working_state(
                    topic_id,
                    goal=data.get("goal") if isinstance(data.get("goal"), str) else None,
                    constraints=data.get("constraints") if isinstance(data.get("constraints"), list) else None,
                    decisions=data.get("decisions") if isinstance(data.get("decisions"), list) else None,
                    rejected_options=data.get("rejected_options") if isinstance(data.get("rejected_options"), list) else None,
                    key_artifacts=data.get("key_artifacts") if isinstance(data.get("key_artifacts"), list) else None,
                )
                if updated is None:
                    await self._send_json(writer, 404, {"error": "找不到话题记忆卡"})
                else:
                    await self._send_json(writer, 200, {"working_state": updated.to_dict()})
                return

            if method == "GET" and path.startswith("/api/memory/episodes/"):
                episode_id = path.removeprefix("/api/memory/episodes/")
                engine = self._brain.memory_engine
                if engine is None:
                    await self._send_json(writer, 503, {"error": "记忆引擎未启用"})
                    return
                ep = engine.fetch_episode(episode_id)
                if ep is None:
                    await self._send_json(writer, 404, {"error": "找不到对应的历史情景记录"})
                else:
                    await self._send_json(writer, 200, {"episode": ep.to_dict()})
                return

            if method == "POST" and path.startswith("/api/memory/episodes/") and path.endswith("/exclude"):
                episode_id = path.removeprefix("/api/memory/episodes/").removesuffix("/exclude")
                topic_id = str(data.get("topic_id") or "")
                engine = self._brain.memory_engine
                if engine is None or not topic_id:
                    await self._send_json(writer, 400, {"error": "缺少话题编号或记忆引擎未启用"})
                    return
                updated = engine.exclude_episode(topic_id, episode_id)
                if updated is None:
                    await self._send_json(writer, 404, {"error": "找不到话题记忆卡"})
                else:
                    await self._send_json(writer, 200, {"working_state": updated.to_dict()})
                return

            if method == "GET" and path == "/api/memory/facts":
                engine = self._brain.memory_engine
                if engine is None:
                    await self._send_json(writer, 200, {"facts": []})
                    return
                include_hist = query.get("include_historical", ["0"])[0] == "1"
                facts = [f.to_dict() for f in engine.query_facts(include_historical=include_hist, limit=60)]
                await self._send_json(writer, 200, {"facts": facts})
                return

            if method == "GET" and path == "/api/workspace/files":
                q = query.get("q", [""])[0]
                limit_raw = query.get("limit", ["30"])[0]
                limit = max(1, min(100, int(limit_raw))) if limit_raw.isdigit() else 30
                files = await asyncio.to_thread(self._list_workspace_files, q, limit)
                await self._send_json(writer, 200, {"files": files})
                return

            if method == "POST" and path.startswith("/api/tasks/") and path.endswith("/cancel"):
                task_id = path.removeprefix("/api/tasks/").removesuffix("/cancel")
                if not _identifier(task_id):
                    await self._send_json(writer, 400, {"error": "无效的任务编号"})
                    return
                result = self._brain.cancel_task(task_id)
                await self._send_json(writer, 200, result)
                return

            if method == "POST" and path.startswith("/api/turns/") and path.endswith("/cancel"):
                request_id = path.removeprefix("/api/turns/").removesuffix("/cancel")
                if not _identifier(request_id):
                    await self._send_json(writer, 400, {"error": "无效的请求编号"})
                    return
                session_id = data.get("session_id")
                if session_id is not None and not _identifier(session_id):
                    await self._send_json(writer, 400, {"error": "无效的会话编号"})
                    return
                result = self._brain.cancel_turn(request_id, session_id)
                await self._send_json(writer, 200 if result["ok"] else 409, result)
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
                hold = next((item for item in holds if item["task_id"] == task_id
                             and (session_id is None or item.get("session_id") == session_id)), None)
                if task_id in self._pending_approvals or hold is None:
                    await self._send_json(writer, 409, {"error": "任务已处理或不在等待审批"})
                    return
                if hold["matched_rule"] != "proactive_action":
                    self._pending_approvals.add(task_id)
                feedback = data.get("feedback")
                grant_scope = data.get("grant_scope")
                approval_payload: dict[str, Any] = {"task_id": task_id, "approved": approved}
                if isinstance(feedback, str) and feedback.strip():
                    approval_payload["feedback"] = feedback.strip()[:500]
                if grant_scope in ("once", "session_rule"):
                    approval_payload["grant_scope"] = grant_scope
                try:
                    await self._bus.publish(NeuralEvent(
                        kind=EventKind.APPROVAL_RESOLVED,
                        lamp=SignalLamp.RED,
                        source="human_chairman",
                        payload=approval_payload,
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
            elif parts == ["options"] and method == "GET":
                providers = self._system_settings.read_public().get("providers", []) if self._system_settings else []
                result = {
                    "skills": [
                        {"skill_id": item.skill_id, "name": item.name, "description": item.description}
                        for item in self._skill_registry.list_skills()
                    ] if self._skill_registry else [],
                    "mcp_servers": [
                        {
                            "server_id": item.server_id, "display_name": item.display_name, "enabled": item.enabled,
                            "tools": [
                                {"name": tool.name, "description": tool.description, "read_only": tool.read_only}
                                for tool in item.tools
                            ],
                        }
                        for item in self._mcp_registry.list_statuses()
                    ] if self._mcp_registry else [],
                    "model_profiles": [
                        {"id": p["provider_id"], "label": p["label"], "model": p["model"], "available": p["api_key_configured"]}
                        for p in providers
                    ],
                    "profile_tools": manager.tool_options(), "cli_backends": manager.cli_backends,
                }
            elif not parts and method == "POST":
                status, result = 201, manager.create_manual(data).to_dict()
            elif len(parts) == 1 and method == "PATCH":
                result = manager.edit(parts[0], data).to_dict()
            elif len(parts) == 2 and parts[1] == "skill" and method == "GET":
                result = {"skill_markdown": manager.read_skill(parts[0])}
            elif len(parts) == 2 and parts[1] == "skill-frontmatter" and method == "GET":
                result = {"skill_markdown": await asyncio.to_thread(manager.export_skill, parts[0])}
            elif len(parts) == 2 and parts[1] == "memory" and method in {"GET", "PUT"}:
                if method == "PUT":
                    content, revision = data.get("memory_markdown"), data.get("expected_revision")
                    if set(data) - {"memory_markdown", "expected_revision"} or not isinstance(content, str):
                        raise ValueError("请提供专员记忆 Markdown。")
                    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision)):
                        raise ValueError("记忆修订编号无效。")
                    await asyncio.to_thread(manager.write_memory, parts[0], content, expected_revision=revision)
                else:
                    content = await asyncio.to_thread(manager.read_memory, parts[0])
                result = {"memory_markdown": content, "revision": manager.memory_revision(content)}
            elif len(parts) == 2 and parts[1] == "lifecycle" and method == "POST":
                if not isinstance(action := data.get("action"), str):
                    raise ValueError("请提供生命周期操作。")
                result = manager.lifecycle(parts[0], action).to_dict()
            elif not parts or len(parts) == 1 or (
                len(parts) == 2 and parts[1] in {"skill", "skill-frontmatter", "memory", "lifecycle"}
            ):
                status, result = 405, {"error": "此专员接口不支持该请求方法。"}
            else:
                status, result = 404, {"error": "专员接口不存在。"}
        except (KeyError, FileNotFoundError):
            status, result = 404, {"error": "找不到指定专员或操作手册。"}
        except OrganMemoryConflict as exc:
            status, result = 409, {"error": str(exc)}
        except ValueError as exc:
            status, result = 400, {"error": str(exc)}
        except OSError:
            logger.exception("Could not access specialist registry files")
            status, result = 503, {"error": "暂时无法访问专员操作手册。"}
        await self._send_json(writer, status, result)

    async def _mcp_request(
        self, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
    ) -> None:
        registry = self._mcp_registry
        if registry is None:
            await self._send_json(writer, 404, {"error": "MCP 工具服务管理当前不可用。"})
            return
        parts = [unquote(part) for part in path.split("/")[4:] if part]
        try:
            if not parts and method == "GET":
                await self._send_json(writer, 200, {
                    "servers": [cfg.to_dict(mask_secrets=True) for cfg in registry.list_configs()],
                    "statuses": [st.to_dict() for st in registry.list_statuses()],
                })
                return
            if not parts and method == "POST":
                incoming = MCPServerConfig.from_dict(data)
                existing = next((c for c in registry.list_configs() if c.server_id == incoming.server_id), None)
                if existing is not None:
                    for key, val in list(incoming.headers.items()):
                        if val == "******" and key in existing.headers:
                            incoming.headers[key] = existing.headers[key]
                    for key, val in list(incoming.env.items()):
                        if val == "******" and key in existing.env:
                            incoming.env[key] = existing.env[key]
                saved = registry.upsert_server(incoming)
                await self._send_json(writer, 201, {
                    "server": saved.to_dict(mask_secrets=True),
                    "statuses": [st.to_dict() for st in registry.list_statuses()],
                })
                return
            if len(parts) == 1 and method == "DELETE":
                if not registry.delete_server(parts[0]):
                    await self._send_json(writer, 404, {"error": "找不到指定的 MCP 服务。"})
                else:
                    await self._send_json(writer, 200, {"ok": True})
                return
            if len(parts) == 2 and parts[1] == "refresh" and method == "POST":
                status = await registry.refresh_server(parts[0])
                await self._send_json(writer, 200, {"status": status.to_dict()})
                return
            await self._send_json(writer, 405, {"error": "此 MCP 接口不支持该请求方法。"})
        except KeyError:
            await self._send_json(writer, 404, {"error": "找不到指定的 MCP 服务。"})
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})

    async def _skill_request(
        self, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
    ) -> None:
        registry = self._skill_registry
        if registry is None:
            await self._send_json(writer, 404, {"error": "外部技能管理当前不可用。"})
            return
        parts = [unquote(part) for part in path.split("/")[3:] if part]
        try:
            if not parts and method == "GET":
                await self._send_json(writer, 200, {
                    "skills": [item.to_dict() for item in registry.list_skills()],
                })
                return
            if len(parts) == 1 and method == "GET":
                doc = registry.read_skill(parts[0])
                if doc is None:
                    await self._send_json(writer, 404, {"error": "找不到指定的外部技能。"})
                else:
                    await self._send_json(writer, 200, {"skill": doc.to_dict()})
                return
            if len(parts) == 2 and parts[1] == "import" and method == "POST":
                manager = self._brain.dynamic_organs
                if manager is None:
                    await self._send_json(writer, 404, {"error": "专员管理当前不可用。"})
                    return
                profile = str(data.get("capability_profile") or "research_readonly").strip()
                proposal = registry.import_to_organ_proposal(parts[0], capability_profile=profile)
                spec = manager.create_manual(proposal)
                await self._send_json(writer, 201, {"organ": spec.to_dict()})
                return
            await self._send_json(writer, 405, {"error": "此外部技能接口不支持该请求方法。"})
        except KeyError:
            await self._send_json(writer, 404, {"error": "找不到指定的外部技能。"})
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})

    async def _skill_draft_request(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        query: dict[str, list[str]],
        data: dict[str, Any],
    ) -> None:
        evolution = self._skill_evolution
        if evolution is None:
            await self._send_json(writer, 404, {"error": "技能自学习复盘队列当前不可用。"})
            return
        parts = [unquote(part) for part in path.split("/")[3:] if part]
        try:
            if not parts and method == "GET":
                raw_status = (query.get("status", [""])[0] or "").strip()
                if raw_status and raw_status not in ("pending", "approved", "rejected"):
                    await self._send_json(writer, 400, {"error": "无效的草案状态筛选参数。"})
                    return
                status_filter = raw_status or None
                drafts = evolution.list_drafts(status=status_filter)  # type: ignore[arg-type]
                await self._send_json(writer, 200, {"drafts": [d.to_dict() for d in drafts]})
                return
            if len(parts) == 2 and parts[1] == "approve" and method == "POST":
                note = str(data.get("note") or "").strip()[:300] or None
                draft = evolution.approve_draft(parts[0], note=note)
                payload: dict[str, Any] = {"draft": draft.to_dict()}
                if data.get("import_as_organ") is True and self._skill_registry is not None and self._brain.dynamic_organs is not None:
                    profile = str(data.get("capability_profile") or "research_readonly").strip()
                    proposal = self._skill_registry.import_to_organ_proposal(draft.skill_id, capability_profile=profile)
                    spec = self._brain.dynamic_organs.create_manual(proposal)
                    payload["organ"] = spec.to_dict()
                await self._send_json(writer, 200, payload)
                return
            if len(parts) == 2 and parts[1] == "reject" and method == "POST":
                note = str(data.get("note") or "").strip()[:300] or None
                draft = evolution.reject_draft(parts[0], note=note)
                await self._send_json(writer, 200, {"draft": draft.to_dict()})
                return
            await self._send_json(writer, 405, {"error": "此技能草案接口不支持该请求方法。"})
        except KeyError:
            await self._send_json(writer, 404, {"error": "找不到指定的技能草案。"})
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})

    async def _schedule_request(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        data: dict[str, Any],
    ) -> None:
        mgr = self._user_schedules
        if mgr is None:
            await self._send_json(writer, 404, {"error": "用户定时任务当前不可用。"})
            return
        parts = [unquote(part) for part in path.split("/")[3:] if part]
        try:
            if not parts and method == "GET":
                await self._send_json(writer, 200, {
                    "schedules": [item.to_dict() for item in mgr.list_schedules()],
                })
                return
            if not parts and method == "POST":
                spec = UserScheduleSpec.from_dict(data)
                saved = mgr.upsert_schedule(spec)
                await self._send_json(writer, 201, {"schedule": saved.to_dict()})
                return
            if len(parts) == 1 and method == "PATCH":
                if isinstance(data.get("enabled"), bool) and len(data) == 1:
                    saved = mgr.set_enabled(parts[0], data["enabled"])
                else:
                    existing = mgr.get_schedule(parts[0])
                    if existing is None:
                        raise KeyError(parts[0])
                    merged = {**existing.to_dict(), **data, "schedule_id": parts[0]}
                    saved = mgr.upsert_schedule(UserScheduleSpec.from_dict(merged))
                await self._send_json(writer, 200, {"schedule": saved.to_dict()})
                return
            if len(parts) == 1 and method == "DELETE":
                if not mgr.delete_schedule(parts[0]):
                    await self._send_json(writer, 404, {"error": "找不到指定的定时任务。"})
                else:
                    await self._send_json(writer, 200, {"ok": True})
                return
            if len(parts) == 2 and parts[1] == "trigger" and method == "POST":
                ran = await mgr.trigger_now(parts[0])
                await self._send_json(writer, 200, {"schedule": ran.to_dict()})
                return
            await self._send_json(writer, 405, {"error": "此定时任务接口不支持该请求方法。"})
        except KeyError:
            await self._send_json(writer, 404, {"error": "找不到指定的定时任务。"})
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})

    async def _memory_markdown_request(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        query: dict[str, list[str]],
        data: dict[str, Any],
    ) -> None:
        bridge = self._memory_markdown
        if bridge is None:
            await self._send_json(writer, 404, {"error": "记忆 Markdown 视图当前不可用。"})
            return
        try:
            if path == "/api/memory/markdown/export" and method == "POST":
                kind_raw = str(data.get("kind") or "memory").strip().lower()
                if kind_raw not in ("user", "memory"):
                    await self._send_json(writer, 400, {"error": "kind 必须是 user 或 memory。"})
                    return
                res = bridge.export_from_memory(kind_raw)  # type: ignore[arg-type]
                doc = bridge.read_document(kind_raw)  # type: ignore[arg-type]
                await self._send_json(writer, 200, {"result": res.to_dict(), "document": doc.to_dict()})
                return
            if method == "GET":
                kind_raw = str(query.get("kind", ["user"])[0] or "user").strip().lower()
                if kind_raw not in ("user", "memory"):
                    await self._send_json(writer, 400, {"error": "kind 必须是 user 或 memory。"})
                    return
                doc = bridge.read_document(kind_raw)  # type: ignore[arg-type]
                await self._send_json(writer, 200, {"document": doc.to_dict()})
                return
            if method in {"PUT", "POST"}:
                kind_raw = str(data.get("kind") or "user").strip().lower()
                if kind_raw not in ("user", "memory"):
                    await self._send_json(writer, 400, {"error": "kind 必须是 user 或 memory。"})
                    return
                content = data.get("content")
                if not isinstance(content, str):
                    await self._send_json(writer, 400, {"error": "请提供 content 字符串。"})
                    return
                res = bridge.write_and_sync(kind_raw, content)  # type: ignore[arg-type]
                if kind_raw == "memory":
                    self._brain.propagate_invalidation(reason="memory_markdown_updated")
                doc = bridge.read_document(kind_raw)  # type: ignore[arg-type]
                await self._send_json(writer, 200, {"result": res.to_dict(), "document": doc.to_dict()})
                return
            await self._send_json(writer, 405, {"error": "此记忆文件接口不支持该请求方法。"})
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})

    async def _im_request(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        headers: dict[str, str],
        data: dict[str, Any],
    ) -> None:
        gateway = self._im_gateway
        if gateway is None:
            await self._send_json(writer, 404, {"error": "IM 网关当前不可用。"})
            return
        parts = [unquote(part) for part in path.split("/")[3:] if part]
        try:
            if parts and parts[0] == "webhook":
                if len(parts) != 2 or method != "POST":
                    await self._send_json(writer, 404, {"error": "Webhook 路径或方法无效。"})
                    return
                code, resp_payload = await gateway.handle_webhook(parts[1], headers, data)
                await self._send_json(writer, code, resp_payload)
                return

            if parts == ["channels"] and method == "GET":
                await self._send_json(writer, 200, {"channels": gateway.list_channels(mask_secrets=True)})
                return
            if parts == ["channels"] and method == "POST":
                saved = gateway.upsert_channel(IMChannelConfig.from_dict(data))
                await self._send_json(writer, 201, {"channel": saved.to_dict(mask_secrets=True)})
                return
            if len(parts) == 2 and parts[0] == "channels" and method == "DELETE":
                if not gateway.delete_channel(parts[1]):
                    await self._send_json(writer, 404, {"error": "找不到指定的 IM 渠道。"})
                else:
                    await self._send_json(writer, 200, {"ok": True})
                return
            if len(parts) == 3 and parts[0] == "channels" and parts[2] == "test" and method == "POST":
                text = str(data.get("text") or "Human Agent 网关连通性测试消息。").strip()
                ok = await gateway.send_message(parts[1], text)
                await self._send_json(writer, 200, {"ok": ok})
                return
            await self._send_json(writer, 405, {"error": "此 IM 网关接口不支持该请求方法。"})
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})

    async def _learning_request(
        self, writer: asyncio.StreamWriter, method: str, query: dict[str, list[str]], data: dict[str, Any],
    ) -> None:
        session, request, root = (query.get(key, [""])[0] for key in ("session_id", "request_id", "task_id"))
        if not all(_identifier(value) for value in (session, request, root)):
            await self._send_json(writer, 400, {"error": "需要有效的会话、消息和任务编号。"})
            return
        turn = self._history.get_turn(session, request) if self._history else None
        task = next((task for task in turn.tasks if task.task_id == root), None) if turn else None
        if not task:
            await self._send_json(writer, 404, {"error": "当前会话中找不到这项任务。"})
            return
        manager = self._brain.goals
        reports = bool(manager and manager.review and "learning" not in manager.review.disabled and task.acceptance and task.acceptance.get("metric")=="销售额"
                       and task.acceptance.get("artifact_digest") and "月报" in turn.user_text)
        if method=="POST" and "action" in data:
            if not reports or task.status!="completed":
                await self._send_json(writer,409,{"error":"请从已核验的月报中选择原始版本。"})
                return
            try:
                if data["action"]=="compare":
                    data = {**data,**manager.review.compare_edit(task.acceptance)}
                self._history.learn_report(manager.project,session,root,data)
            except ValueError as exc:
                await self._send_json(writer,409,{"error":str(exc)})
                return
        elif method == "POST":
            habit = data.get("habit_id")
            outcome = data.get("outcome")
            if not isinstance(habit, str) or not 0 < len(habit) <= 512 or outcome not in ("accepted", "corrected"):
                await self._send_json(writer, 400, {"error": "请指定实际采用的规则和反馈。"})
                return
            if task.status != "completed" or not self._brain.review_habit(root, habit, outcome):
                await self._send_json(writer, 409, {"error": "该规则已反馈、已失效或不适用于这项任务。"})
                return
        elif method != "GET":
            await self._send_json(writer, 405, {"error": "不支持此请求方法。"})
            return
        habits = self._brain.task_experience(root)
        await self._send_json(writer, 200, {
            "habits": habits, "routing": task.routing,
            "report":self._history.report_experience(manager.project,session) if reports else None,
            "acceptance": task.acceptance, "skill_match": task.skill_match,
        })

    async def _proactive_request(
        self, writer: asyncio.StreamWriter, method: str, path: str, query: dict[str, list[str]], data: dict[str, Any],
    ) -> None:
        store = self._proactive_store
        if store is None:
            await self._send_json(writer, 404, {"error": "自主感知当前不可用。"})
            return
        session = query.get("session_id", [""])[0] or None
        if session is not None and (not _identifier(session) or self._history is None or not self._history.get_session(session)):
            await self._send_json(writer, 404, {"error": "找不到指定会话。"})
            return
        try:
            if method == "GET" and path == "/api/proactive":
                await self._send_json(writer, 200, workbench(
                    store, self._brain, session, details=query.get("detail") != ["0"],
                    zone=query.get("tz", ["Asia/Shanghai"])[0],
                ))
                return
            if method == "POST" and path == "/api/proactive/mode":
                self._brain.set_proactive_mode(ProactiveMode(data.get("mode")))
                result = {"ok": True, "mode": store.mode()}
            elif method == "POST" and path == "/api/proactive/feedback":
                identifier = data.get("observation_id")
                row = store.observation(identifier) if _identifier(identifier) else None
                if row is None or row["session_id"] not in (None, session):
                    await self._send_json(writer, 404, {"error": "找不到这条提醒。"})
                    return
                attention = store.apply_feedback(identifier, FeedbackVerdict(data.get("verdict")), time.time())
                self._brain.refresh_proactive_eligibility()
                result = {"ok": True, "attention": asdict(attention)}
            elif method == "POST" and path == "/api/proactive/unmute":
                source = data.get("source_id")
                if not isinstance(source, str) or not source or len(source) > 120:
                    raise ValueError("请提供有效的信号源。")
                store.unmute(ObservationSourceKind(data.get("source_kind")), source, session_id=session)
                result = {"ok": True}
            elif method == "POST" and path == "/api/proactive/watchlist":
                title, cues, condition = (data.get(key) for key in ("title", "trigger_cues", "condition_summary"))
                hours = data.get("hours", ProspectiveTracker.DEFAULT_HOURS)
                if (not isinstance(title, str) or not isinstance(condition, str) or not isinstance(cues, list)
                        or not all(isinstance(cue, str) for cue in cues) or type(hours) is not int):
                    raise ValueError("请填写挂心事项、触发线索和关注条件。")
                item = ProspectiveTracker().create(
                    title, cues, condition, session_id=None if data.get("workspace") is True else session, hours=hours,
                )
                if not store.add_intention(item, utc_now_iso()):
                    await self._send_json(writer, 409, {"error": "挂心清单已达 30 条，请先移除一条。"})
                    return
                result = {"ok": True}
            elif method == "DELETE" and path.startswith("/api/proactive/watchlist/"):
                identifier = path.rsplit("/", 1)[-1]
                if not any(item.intention_id == identifier for item in store.list_intentions(session)):
                    await self._send_json(writer, 404, {"error": "找不到这条挂心事项。"})
                    return
                result = {"ok": store.delete_intention(identifier)}
            else:
                await self._send_json(writer, 405, {"error": "自主感知接口不支持此请求。"})
                return
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})
            return
        self._broadcast("proactive", {})
        await self._send_json(writer, 200, result)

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
        raw_attachments = data.get("attachments")
        attachments: list[dict[str, Any]] = []
        if isinstance(raw_attachments, list):
            for entry in raw_attachments[:6]:
                if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str) and isinstance(entry.get("name"), str):
                    attachments.append({
                        "attachment_id": str(entry.get("attachment_id") or ""),
                        "name": str(entry["name"])[:120],
                        "rel_path": str(entry["rel_path"])[:260],
                        "mime": str(entry.get("mime") or "application/octet-stream")[:80],
                        "size": int(entry.get("size") or 0),
                    })
        turn, created = self._history.add_turn(ChatTurn(session_id, request_id, text, attachments=attachments))
        if turn.user_text != text:
            await self._send_json(writer, 409, {"error": "这条消息编号已用于另一条消息"})
            return
        if created:
            self._enqueue_turn(turn, "web_dashboard")
        await self._send_json(writer, 200, {"ok": True, "turn": self._display_turn(turn)})

    def _enqueue_turn(self, turn: ChatTurn, source: str) -> None:
        assert self._history is not None
        try:
            self._bus.emit_nowait(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.YELLOW, source, {
                    "text": turn.effective_text, "session_id": turn.session_id, "request_id": turn.request_id,
                    **({"attachments": turn.attachments} if turn.attachments else {}),
                },
            ))
        except asyncio.QueueFull:
            turn.status = "failed"
            turn.error = "消息队列已满，请稍后重发。"
            self._history.save_turn(turn)
        self._broadcast_session(turn.session_id)
        self._broadcast("turn", self._display_turn(turn), session_id=turn.session_id)

    def _dispatch_goal(self, goal: LongTermGoal) -> None:
        manager = self._brain.goals
        assert manager and self._history
        try:
            turn, created = self._history.add_turn(manager.turn(goal))
            if created:
                self._enqueue_turn(turn, "goal_step")
            if not created or turn.status == "failed":
                manager.block(goal, "任务未进入队列，请核对后重试。")
        except Exception:
            manager.block(goal, "无法确认是否已派发，请检查对话后再继续。")
            raise

    def _settle_goal(self, session: str, request: str) -> None:
        manager = self._brain.goals
        if not manager or not self._history or self._stopping or self._workspace_error:
            return
        try:
            turn = self._history.get_turn(session, request)
            if not turn or turn.incomplete:
                return
            latest = self._history.list_turns(session, 1)
            uninterrupted = bool(latest and latest[0].request_id == request and not self._brain.session_busy(session))
            goal = manager.observe(turn, allow_auto=uninterrupted)
            if goal and goal.auto and goal.status == "active":
                self._dispatch_goal(manager.reserve(goal, auto=True))
        except GoalConflict:
            logger.info("Skipping stale goal update for %s", request)
        except Exception:
            logger.exception("Could not update goal for %s", request)

    async def _decision_request(self, writer, method, path, query, data):
        sessions = query.get("session_id", [])
        manager = self._brain.goals
        if self._workspace_error or not manager or not manager.decisions:
            await self._send_json(writer, 503, {"error": "决策预演当前不可用。"})
            return
        if (len(sessions) != 1 or not _identifier(sessions[0])
                or not self._history or not self._history.get_session(sessions[0])):
            await self._send_json(writer, 404, {"error": "找不到当前对话。"})
            return
        session = sessions[0]
        try:
            if method == "GET" and path == "/api/decisions":
                as_of = query.get("as_of", [None])[0]
                valid = query.get("valid_at",[None])[0]
                opts = {"valid_at":int(valid)} if valid is not None else {}
                view = await asyncio.to_thread(manager.decisions.view,session,
                                               as_of=int(as_of) if as_of is not None else None,**opts)
                view["enhanced"] = bool(manager.review and manager.review.verifier.enhanced)
                await self._send_json(writer, 200, view)
            elif method == "POST" and path.startswith("/api/decisions/"):
                action = path.removeprefix("/api/decisions/")
                # Check duplicates before rejecting a retry while its original task runs.
                busy = (action in ("train","train_skills","develop_methods","transfer_method") and not self._brain.is_idle()) or (
                    action in ("confirm","start_trial","consult") and self._brain.session_busy(session)
                )
                result = await asyncio.to_thread(manager.decisions.submit, session, action, data, busy=busy)
                if action == "consult" and not result.get("replayed"):
                    result = await manager.decisions.panel.run(session, data["generation"], result["id"])
                for run_id in result.pop("stop_requests",[]):
                    self._brain.stop_goal_request(session,run_id)
                if goal := result.pop("dispatch", None):
                    self._dispatch_goal(goal)
                await self._send_json(writer, 202 if action in ("confirm","simulate_plan","propose_method_trial") else 200, result)
            else:
                await self._send_json(writer, 405, {"error": "不支持此操作。"})
        except DecisionError as exc:
            await self._send_json(writer, exc.code, {"error": str(exc)})
        except ValueError:
            await self._send_json(writer, 400, {"error": "请核对时间和参数，并刷新当前对话。"})

    async def _goal_request(
        self, writer: asyncio.StreamWriter, method: str, session: str, data: dict[str, Any],
    ) -> None:
        manager = self._brain.goals
        if not manager or self._workspace_error:
            await self._send_json(writer, 503, {"error": self._workspace_error or "目标管理暂时不可用。"})
            return
        try:
            receipt = None
            if method=="POST" and data.get("operation") and data.get("action")!="preview_plan":
                try:
                    receipt=manager.history.claim_goal_change(manager.project,session,data)
                except ValueError as exc:
                    raise GoalConflict(str(exc)) from exc
            if method == "POST" and receipt is None:
                if data.get("action") in ("create", "replan") and any(g.inflight for g in manager.list(session)):
                    raise GoalConflict("本对话有正在执行的步骤，请结束后再规划。")
                if data.get("action") in ("run", "run_all") and self._brain.session_busy(session):
                    raise GoalConflict("当前对话有任务正在进行，请先处理它。")
                if data.get("action") != "preview_plan":
                    goal = await manager.change(session, data)
                    if data.get("operation"):
                        receipt=dict(goal_id=goal.goal_id,revision=goal.revision)
                        manager.history.record_goal_change(manager.project,session,data["operation"],receipt)
                if data.get("action") in ("run", "run_all"):
                    self._dispatch_goal(goal)
            elif method not in ("GET","POST"):
                await self._send_json(writer, 405, {"error": "该操作不受支持。"})
                return
            goals = []
            for g in manager.list(session):
                item = g.model_dump(exclude={"project_key"})
                if manager.review:
                    item["usage"] = manager.history.model_usage(manager.project,session,g.goal_id)
                if ((data.get("action") == "preview_plan" and g.goal_id == data.get("goal_id"))
                        or (g.status=="blocked" and g.current and any(reason in g.current.evidence for reason in ("原文版本已变化","前置依据已变化")))):

                    view = manager.impact(g)
                    view.pop("versions", None)
                    item["impact"] = view
                goals.append(item)
            await self._send_json(writer, 200, {
                "receipt":receipt,"generation":manager.history.session_generation(session),
                "goals": goals, "repair_available": bool(manager.review and manager.review.repairs_enabled),
            })
        except ValueError as exc:
            await self._send_json(writer, 409 if isinstance(exc, GoalConflict) else 400, {"error": str(exc)})

    def _list_workspace_files(self, query: str, limit: int) -> list[dict[str, Any]]:
        if self._workspace_dir is None or not self._workspace_dir.is_dir():
            return []
        needle = query.strip().casefold()
        matches: list[dict[str, Any]] = []
        root = self._workspace_dir
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in _IGNORED_WORKSPACE_DIRS and not d.startswith(".")
            )
            rel_dir = Path(dirpath).relative_to(root)
            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                rel = str(rel_dir / fname) if str(rel_dir) != "." else fname
                if needle and needle not in rel.casefold():
                    continue
                matches.append({"path": rel, "name": fname})
                if len(matches) >= limit:
                    return matches
        return matches

    async def _handle_upload_attachment(
        self, writer: asyncio.StreamWriter, session_id: str, data: dict[str, Any],
    ) -> None:
        if not _identifier(session_id):
            await self._send_json(writer, 400, {"error": "无效的会话编号"})
            return
        if self._workspace_dir is None:
            await self._send_json(writer, 503, {"error": "当前未配置工作区目录"})
            return
        raw_name = str(data.get("name") or "").strip()
        raw_b64 = data.get("content_base64")
        if not raw_name or not isinstance(raw_b64, str) or not raw_b64:
            await self._send_json(writer, 400, {"error": "请提供文件名和内容"})
            return
        safe_name = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fff]+", "_", Path(raw_name).name)[:80] or "attachment"
        ext = Path(safe_name).suffix.lower()
        if ext not in _ALLOWED_ATTACHMENT_EXTS:
            await self._send_json(writer, 400, {"error": f"暂不支持上传 {ext or '无后缀'} 类型文件"})
            return
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            decoded = base64.b64decode(raw_b64, validate=True)
        except Exception:
            await self._send_json(writer, 400, {"error": "附件编码无效"})
            return
        if not 0 < len(decoded) <= _MAX_ATTACHMENT_DECODED_BYTES:
            await self._send_json(writer, 413, {"error": "单个附件不能超过 6 MiB"})
            return
        attachment_id = uuid4().hex[:12]
        target_dir = (self._workspace_dir / "data" / "attachments" / session_id).resolve()
        if not target_dir.is_relative_to(self._workspace_dir):
            await self._send_json(writer, 400, {"error": "无效的存储路径"})
            return
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = (target_dir / f"{attachment_id}_{safe_name}").resolve()
        if not target_file.is_relative_to(target_dir):
            await self._send_json(writer, 400, {"error": "无效的文件名"})
            return
        await asyncio.to_thread(target_file.write_bytes, decoded)
        rel_path = str(target_file.relative_to(self._workspace_dir))
        mime, _ = mimetypes.guess_type(safe_name)
        await self._send_json(writer, 201, {
            "attachment": {
                "attachment_id": attachment_id,
                "name": safe_name,
                "rel_path": rel_path,
                "mime": str(data.get("mime") or mime or "application/octet-stream")[:80],
                "size": len(decoded),
            }
        })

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
