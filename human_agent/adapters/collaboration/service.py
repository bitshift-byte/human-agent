"""Connect public work receipts and approved consultation to the shared space."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import Callable, Collection
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from human_agent.adapters.peer_space import PeerSpaceSettings, build_peer_transport
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.contracts import (
    PEER_CAPABILITIES, EventKind, NeuralEvent, OrganResult, OrganTicket, PeerCandidate, PeerProfile, PeerReply,
    PeerRequest, SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.core.peers import PeerDirectory
from human_agent.ports import GraphStore

from .observations import chart_artifacts, has_verified_chart_artifact

logger = logging.getLogger(__name__)

_PROGRESS = {"queued": "共享请求已提交", "running": "同伴正在处理"}


def _receipt_id(requester_id: str, request_id: str) -> str:
    return "inbound_" + hashlib.sha256(f"{requester_id}:{request_id}".encode()).hexdigest()[:32]


def _room_key(settings: PeerSpaceSettings) -> str:
    if settings.mode != "redis":
        return f"mesh:{settings.room_hash}"
    url = urlsplit(settings.url)
    endpoint = url.path if url.scheme == "unix" else (url.hostname, url.port or 6379)
    database = parse_qs(url.query).get("db", [url.path.lstrip("/") if url.scheme != "unix" else ""])[0] or "0"
    return repr((endpoint, database, settings.space_name))


class _RemoteOrgan:
    """Use the existing task lifecycle for one approved remote destination."""

    skill_doc_path = None
    core_summary = "通过共享空间请同伴协作"

    def __init__(self, profile: PeerProfile, service: WorkspacePeerService, capability: str) -> None:
        self.organ_id = "peer_" + profile.peer_id
        self.display_name = profile.name
        self.trigger_cues = [profile.name]
        self._profile = profile
        self._service = service
        self._capability = capability

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        return await self._service.delegate(self._profile, self._capability, ticket)


class WorkspacePeerService:
    def __init__(
        self, settings: PeerSpaceSettings, *, workspace: Path, graph: GraphStore, bus: NerveBus,
        on_progress: Callable[[str, str, str], None], protected_paths: Collection[Path] = (),
        runtime_dir: Path | None = None,
    ) -> None:
        self._transport = build_peer_transport(
            settings, workspace, state_root=runtime_dir / "peer-spaces" if runtime_dir else None,
        )
        self._instance_id = str(self._transport.status()["instance_id"])
        self._mode = settings.mode
        self._directory = PeerDirectory(graph, room_key=_room_key(settings))
        self._bus = bus
        self._on_progress = on_progress
        self._workspace = workspace.resolve()
        self._observed: asyncio.Queue[tuple[str, str, tuple[str, ...]]] = asyncio.Queue(maxsize=128)
        self._publisher: asyncio.Task[None] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._active_inbound = 0

        share = self._shared_directory(workspace, fallback=runtime_dir / "peer_share" if runtime_dir else None)
        self._receiver = LangGraphSubAgentRuntime(
            share, max_steps=8, protected_paths=protected_paths,
            logs_dir=(runtime_dir or workspace / "data") / "logs" / "peer_consultations",
        )

    @staticmethod
    def _shared_directory(workspace: Path, *, fallback: Path | None = None) -> Path:
        configured = os.getenv("HUMAN_AGENT_PEER_SHARE_DIR", "").strip()
        root = workspace.resolve()
        if not configured:
            base = fallback.parent if fallback else root / "data"
            share = (fallback or base / "peer_share").resolve()
            if not share.is_relative_to(base):
                raise ValueError("默认共享目录必须位于工作区的 data 目录内")
            share.mkdir(parents=True, exist_ok=True)
        else:
            share = (root / Path(configured).expanduser()).resolve(strict=True)
        if (not share.is_dir() or root.is_relative_to(share) or share == root / "data"
                or share.is_relative_to(root / "data" / "logs")):
            raise ValueError("请将 HUMAN_AGENT_PEER_SHARE_DIR 指向单独用于对外协作的资料目录")
        return share

    async def start(self) -> None:
        await self._transport.start(self._answer)
        self._unsubscribe = self._bus.tap(self._receive_local_event)
        self._publisher = asyncio.create_task(self._publish_observations(), name="peer-observations")

    async def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._publisher is not None:
            self._publisher.cancel()
            await asyncio.gather(self._publisher, return_exceptions=True)
            self._publisher = None
        await self._transport.close()

    def candidates(self, query: str) -> list[PeerCandidate]:
        return self._directory.rank(query, self._transport.peers(), self._transport.observations())

    def organ(self, peer_id: str, capability: str) -> _RemoteOrgan | None:
        if capability not in PEER_CAPABILITIES:
            return None
        for profile in self._transport.peers():
            if profile.peer_id == peer_id:
                return _RemoteOrgan(profile, self, capability)
        return None

    def status(self) -> dict[str, Any]:
        online = self._transport.peers()
        recognized = {profile.peer_id: profile for profile in self._directory.discover(online, self._transport.observations())}
        return {
            **self._transport.status(),
            "online_peers": [asdict(recognized.get(profile.peer_id, profile)) for profile in online],
        }

    async def archive(self) -> bool:
        if self._mode == "redis" and not await self._transport.wait_until_connected(4):
            return False
        archived = await asyncio.to_thread(
            self._directory.archive, self._transport.known_peers(), self._transport.observations(),
        )
        self._bus.emit_nowait(NeuralEvent(
            EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "peer_collaboration",
            {"reason": "peers_archived", "archived_peers": archived},
        ))
        return True

    def is_idle(self) -> bool:
        return self._active_inbound == 0

    def _receive_local_event(self, event: NeuralEvent) -> None:
        if event.kind != EventKind.ORGAN_RESULT or event.payload.get("learning_outcome") is not True:
            return
        organ = event.payload.get("organ_id")
        expected = event.payload.get("expected_result")
        if organ == "organ_code_hands":
            capability = "testing" if expected == "tests" else "engineering"
        elif organ == "organ_search_eyes":
            capability = "report" if expected == "file" else "research"
        else:
            return
        if not self._observed.full():
            task = event.payload["task"]
            artifacts = chart_artifacts(task["request"], task["artifact_paths"]) if expected == "file" else ()
            self._observed.put_nowait((event.payload["task_id"], capability, artifacts))

    async def _publish_observations(self) -> None:
        while True:
            observation_id, capability, artifacts = await self._observed.get()
            try:
                if artifacts and await asyncio.to_thread(has_verified_chart_artifact, self._workspace, artifacts):
                    capability = "data_analysis"
                while not await self._transport.publish_observation(observation_id, capability):
                    await asyncio.sleep(3)
            finally:
                self._observed.task_done()

    async def _answer(self, request: PeerRequest) -> PeerReply:
        trace_id = _receipt_id(request.requester_id, request.request_id)
        self._active_inbound += 1
        try:
            result = await self._receiver.run_task(
                task_id=trace_id,
                organ_id="shared_consultation",
                system_skill_md="像同事一样提供具体的事实核对和建议。",
                instruction=request.instruction,
                toolset_kind="peer",
                source_needed=request.source_needed,
            )
        finally:
            self._active_inbound -= 1
        return PeerReply(result.success, result.one_line_summary[:1600], result.learning_outcome, result.needs_input)

    async def delegate(self, peer: PeerProfile, capability: str, ticket: OrganTicket) -> OrganResult:
        def progress(stage: str) -> None:
            if stage in _PROGRESS:
                self._on_progress(ticket.task_id, ticket.organ_id, _PROGRESS[stage])

        reply = await self._transport.delegate(
            peer.peer_id, ticket.task_id, ticket.instruction, capability,
            source_needed=ticket.source_needed, on_progress=progress,
        )
        if reply.verified is not None:
            try:
                await asyncio.to_thread(
                    self._directory.record_outcome, peer.peer_id, capability, reply.verified,
                    outcome_id=_receipt_id(self._instance_id, ticket.task_id),
                )
            except Exception:
                logger.exception("Could not record peer outcome for task %s", ticket.task_id)
        return OrganResult(
            ticket.task_id, ticket.organ_id, reply.success, reply.text,
            lamp=SignalLamp.YELLOW if reply.success or reply.needs_input else SignalLamp.RED,
            needs_input=reply.needs_input, learning_outcome=reply.verified,
        )
