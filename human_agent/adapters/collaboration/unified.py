"""Unified peer collaboration combining LAN/Relay mesh with bidirectional A2A + LAN mDNS."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Collection, Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from uuid import uuid4

from human_agent.adapters.a2a import (
    A2AClientAdapter,
    A2AConfigStore,
    A2AMdnsDiscovery,
    A2APairingManager,
    A2AServerHandler,
    DiscoveredA2APeer,
    OutboundPairingSession,
    is_allowed_lan_target,
    local_ipv4_interfaces,
    parse_agent_card,
    validate_http_url,
)
from human_agent.adapters.peer_space import PeerSpaceSettings
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.contracts import (
    A2APeerConfig,
    ChatReply,
    ChatTurn,
    EventKind,
    NeuralEvent,
    OrganResult,
    OrganTicket,
    PeerCandidate,
    PeerProfile,
    PeerReply,
    PeerRequest,
    SignalLamp,
    is_valid_peer_capability,
    utc_now_iso,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.peers import PeerDirectory
from human_agent.ports import ConversationStore, GraphStore, OrganPlugin

from .service import WorkspacePeerService

logger = logging.getLogger(__name__)

_PROGRESS = {"queued": "A2A 协作请求已提交", "running": "外部 A2A 智能体正在处理"}
PEER_COLLAB_SESSION_ID = "peer_collab"
PEER_COLLAB_SESSION_TITLE = "同伴协作"
_MAX_EXCHANGES = 60
_MAX_CONTEXTS = 60
_MAX_CONTEXT_TURNS = 5
_MAX_SHARED_FILE_BYTES = 2 * 1024 * 1024
_SAFE_SHARE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._- ")
_INBOUND_APPROVAL_TIMEOUT_SEC = 75.0


def _sanitize_share_filename(raw_name: str) -> str:
    cleaned = Path(raw_name.strip()).name
    if not cleaned or cleaned in {".", ".."} or "/" in raw_name or "\\" in raw_name:
        raise ValueError("共享文件名只能是单个文件名，不能包含路径分隔符。")
    out: list[str] = []
    for ch in cleaned:
        if ch in _SAFE_SHARE_CHARS or ("\u4e00" <= ch <= "\u9fff"):
            out.append(ch)
        else:
            out.append("_")
    result = "".join(out).strip(". ")[:120]
    if not result or result in {".", ".."}:
        raise ValueError("共享文件名无效。")
    return result


def _outcome_id(agent_id: str, task_id: str) -> str:
    return "a2a_" + hashlib.sha256(f"{agent_id}:{task_id}".encode("utf-8")).hexdigest()[:32]


def _profile_from_a2a(config: A2APeerConfig) -> PeerProfile:
    skills = ()
    title = ""
    name = config.display_name or config.agent_id
    endpoint = config.url
    if isinstance(config.cached_card, dict):
        try:
            parsed = parse_agent_card(config.cached_card, fallback_url=config.url)
            skills = parsed.skills
            title = parsed.description[:120]
            if not config.display_name and parsed.name:
                name = parsed.name
            endpoint = parsed.rpc_url
        except ValueError:
            pass
    capabilities = tuple(skill.id for skill in skills if is_valid_peer_capability(skill.id)) or ("research",)
    return PeerProfile(
        peer_id=config.agent_id,
        name=name,
        title=title or "外部 A2A 智能体",
        capabilities=capabilities,
        protocol="a2a",
        endpoint_url=endpoint,
        skills=skills,
    )


def _config_from_discovered(peer: DiscoveredA2APeer) -> A2APeerConfig:
    return A2APeerConfig(
        agent_id=peer.agent_id,
        url=peer.url,
        card_url=peer.card_url,
        display_name=peer.name,
        enabled=True,
        auth_type="none",
        cached_card=peer.cached_card,
        last_synced_at=peer.discovered_at,
    )


class _A2ARemoteOrgan:
    """Use the existing task and Spinal Guard lifecycle for one approved A2A destination."""

    skill_doc_path = None
    core_summary = "通过 A2A 协议请外部智能体协作"

    def __init__(
        self,
        profile: PeerProfile,
        config: A2APeerConfig,
        service: UnifiedPeerCollaboration,
        capability: str,
    ) -> None:
        self.organ_id = "peer_a2a_" + profile.peer_id
        self.display_name = profile.name
        self.trigger_cues = [profile.name]
        self._profile = profile
        self._config = config
        self._service = service
        self._capability = capability

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        return await self._service.delegate_a2a(self._config, self._profile, self._capability, ticket)


class UnifiedPeerCollaboration:
    """Coexist LAN/Relay mesh peers with bidirectional A2A + LAN mDNS discovery."""

    def __init__(
        self,
        *,
        workspace: Path,
        graph: GraphStore,
        bus: NerveBus,
        on_progress: Callable[[str, str, str], None],
        peer_settings: PeerSpaceSettings | None = None,
        protected_paths: Collection[Path] = (),
        runtime_dir: Path | None = None,
        a2a_client: A2AClientAdapter | None = None,
        inbound_handler: Callable[[PeerRequest], Any] | None = None,
        a2a_mdns_enabled: bool | None = None,
        conversations: ConversationStore | None = None,
        default_server_name: str = "Human Agent",
        memory_engine: HippocampalMemoryEngine | None = None,
    ) -> None:
        self._workspace = workspace.resolve()
        self._runtime_dir = runtime_dir
        self._protected_paths = protected_paths
        self._bus = bus
        self._on_progress = on_progress
        self._conversations = conversations
        self._memory_engine = memory_engine
        store_dir = runtime_dir if runtime_dir is not None else (self._workspace / ".human-agent")
        self._exchanges_path = store_dir / "a2a_exchanges.json"
        self._exchanges: deque[dict[str, Any]] = deque(self._load_exchanges(), maxlen=_MAX_EXCHANGES)
        self._topic_context_ids: dict[tuple[str, str], str] = {}
        self._inbound_contexts: OrderedDict[str, list[tuple[str, str]]] = OrderedDict()
        self._pending_consultations: dict[str, dict[str, Any]] = {}
        self._mesh = (
            WorkspacePeerService(
                peer_settings,
                workspace=self._workspace,
                graph=graph,
                bus=bus,
                on_progress=on_progress,
                protected_paths=protected_paths,
                runtime_dir=runtime_dir,
            )
            if peer_settings is not None
            else None
        )
        store_path = store_dir / "a2a.json"
        self._a2a_store = A2AConfigStore(store_path, default_server_name=default_server_name)
        self._a2a_client = a2a_client or A2AClientAdapter()
        self._a2a_directory = PeerDirectory(graph, room_key="a2a:federation")
        self._custom_inbound = inbound_handler
        self._a2a_receiver: LangGraphSubAgentRuntime | None = None
        self._a2a_server = A2AServerHandler(self._a2a_store, self._answer_a2a)

        space_name = (
            peer_settings.space_name
            if peer_settings is not None
            else (os.getenv("HUMAN_AGENT_SPACE_NAME", "").strip() or "office")
        )
        self._a2a_mdns = A2AMdnsDiscovery(
            workspace_key=str(self._workspace),
            client=self._a2a_client,
            space_name=space_name,
            enabled=a2a_mdns_enabled,
        )
        self._http_host = "127.0.0.1"
        self._http_port = 0
        self._ad_tasks: set[asyncio.Task[None]] = set()
        self._pairing = A2APairingManager()
        self._pair_watchers: dict[str, asyncio.Task[None]] = {}

    async def start(self, *, http_host: str | None = None, http_port: int | None = None) -> None:
        if http_host is not None:
            self._http_host = http_host
        if http_port is not None:
            self._http_port = http_port
        if self._mesh is not None:
            await self._mesh.start()
        await self._a2a_mdns.start()
        await self.sync_a2a_advertisement()

    async def set_http_endpoint(self, host: str, port: int) -> None:
        self._http_host = host
        self._http_port = port
        await self.sync_a2a_advertisement()

    async def sync_a2a_advertisement(self) -> None:
        cfg = self._a2a_store.get_server_config()
        await self._a2a_mdns.update_advertisement(
            enabled=cfg.enabled and self._http_port > 0,
            port=self._http_port,
            host=self._http_host,
            name=cfg.name,
            require_auth=cfg.require_auth,
        )

    def _schedule_ad_sync(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.sync_a2a_advertisement(), name="a2a-mdns-sync")
        self._ad_tasks.add(task)
        task.add_done_callback(self._ad_tasks.discard)

    async def stop(self) -> None:
        pending = [*self._ad_tasks, *self._pair_watchers.values()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._pair_watchers.clear()
        await self._a2a_mdns.stop()
        if self._mesh is not None:
            await self._mesh.stop()

    def is_idle(self) -> bool:
        mesh_idle = self._mesh is None or self._mesh.is_idle()
        return mesh_idle and self._a2a_server.is_idle()

    def _effective_a2a_configs(self) -> list[A2APeerConfig]:
        """Combine saved A2A configs with zero-config LAN-discovered A2A peers."""
        saved = {item.agent_id: item for item in self._a2a_store.list_agents()}
        discovered = {peer.agent_id: peer for peer in self._a2a_mdns.discovered_peers()}
        effective: dict[str, A2APeerConfig] = {}

        for agent_id, cfg in saved.items():
            if not cfg.enabled:
                continue
            live = discovered.get(agent_id)
            if live is not None:
                # Keep paired credentials while self-healing IP/port drift from live LAN mDNS.
                effective[agent_id] = A2APeerConfig(
                    agent_id=cfg.agent_id,
                    url=live.url,
                    card_url=live.card_url,
                    display_name=cfg.display_name or live.name,
                    enabled=True,
                    auth_type=cfg.auth_type,
                    auth_header=cfg.auth_header,
                    auth_secret=cfg.auth_secret,
                    timeout_sec=cfg.timeout_sec,
                    cached_card=live.cached_card,
                    last_synced_at=live.discovered_at,
                    created_at=cfg.created_at,
                    updated_at=cfg.updated_at,
                )
            else:
                effective[agent_id] = cfg

        for agent_id, peer in discovered.items():
            if agent_id in saved:
                continue
            if not peer.requires_auth:
                effective[agent_id] = _config_from_discovered(peer)

        return sorted(effective.values(), key=lambda item: item.agent_id)

    def _a2a_profiles(self) -> list[PeerProfile]:
        return [_profile_from_a2a(item) for item in self._effective_a2a_configs()]

    def sync_peers_to_unified_graph(self) -> int:
        """Project online/paired A2A & LAN peers as Actor nodes with capabilities, shared files, and reputation."""
        if self._memory_engine is None:
            return 0
        configs = self._effective_a2a_configs()
        profiles = [_profile_from_a2a(item) for item in configs]
        reputations = self._a2a_directory.reputation_snapshot(profiles)
        cfg_map = {item.agent_id: item for item in configs}
        synced = 0
        for profile in profiles:
            cfg = cfg_map.get(profile.peer_id)
            reps = reputations.get(profile.peer_id, ())
            best_weight = max((r.weight for r in reps), default=0.62)
            verified_total = sum(r.verified_count for r in reps)
            shared_files: list[str] = []
            if cfg and isinstance(cfg.cached_card, dict):
                raw_files = cfg.cached_card.get("sharedFiles") or cfg.cached_card.get("shared_files") or []
                if isinstance(raw_files, list):
                    shared_files = [str(f).strip() for f in raw_files if str(f).strip()][:16]
            cues = [
                profile.name,
                profile.title,
                *profile.capabilities,
                *(skill.name for skill in profile.skills),
                *(tag for skill in profile.skills for tag in skill.tags),
                *shared_files,
            ]
            summary = f"{profile.title or '外部 A2A 同伴'} · 专长:{','.join(profile.capabilities[:3])}"
            if shared_files:
                summary = f"{summary} · 资料:{','.join(shared_files[:2])}"
            self._memory_engine.register_actor_node(
                actor_id=f"actor:peer:{profile.peer_id}",
                actor_role="peer",
                peer_id=profile.peer_id,
                title=profile.name,
                summary=summary[:80],
                capabilities=list(profile.capabilities),
                shared_files=shared_files,
                trigger_cues=cues,
                credit_weight=best_weight,
                verified_count=verified_total,
                pointer_uri=profile.endpoint_url or "",
            )
            synced += 1
        return synced

    def candidates(self, query: str) -> list[PeerCandidate]:
        self.sync_peers_to_unified_graph()
        mesh_items = self._mesh.candidates(query) if self._mesh is not None else []
        a2a_profiles = self._a2a_profiles()
        a2a_items = self._a2a_directory.rank(query, a2a_profiles)
        combined = [*mesh_items, *a2a_items]
        combined.sort(key=lambda item: (-item.score, item.peer_id, item.capability))
        # Always keep every online peer visible to the supervisor brain without regex intent guessing.
        seen_peers = {item.peer_id for item in combined}
        roster: list[PeerCandidate] = []
        if self._mesh is not None:
            roster.extend(self._mesh._directory.directory_roster(
                self._mesh._transport.peers(), self._mesh._transport.observations(),
            ))
        roster.extend(self._a2a_directory.directory_roster(a2a_profiles))
        for item in roster:
            if item.peer_id not in seen_peers:
                combined.append(item)
                seen_peers.add(item.peer_id)
        return combined[:10]

    def organ(self, peer_id: str, capability: str) -> OrganPlugin | None:
        if self._mesh is not None:
            found = self._mesh.organ(peer_id, capability)
            if found is not None:
                return found
        if not is_valid_peer_capability(capability):
            return None
        for cfg in self._effective_a2a_configs():
            if cfg.agent_id == peer_id:
                return _A2ARemoteOrgan(_profile_from_a2a(cfg), cfg, self, capability)
        return None

    async def delegate_a2a(
        self,
        config: A2APeerConfig,
        profile: PeerProfile,
        capability: str,
        ticket: OrganTicket,
    ) -> OrganResult:
        def progress(stage: str) -> None:
            if stage in _PROGRESS:
                self._on_progress(ticket.task_id, ticket.organ_id, _PROGRESS[stage])

        now = utc_now_iso()
        session_key = (profile.peer_id, ticket.session_id or "default")
        context_id = self._topic_context_ids.get(session_key)
        if not context_id:
            context_id = f"ctx_{uuid4().hex[:16]}"
            self._topic_context_ids[session_key] = context_id
        exchange: dict[str, Any] = {
            "exchange_id": ticket.task_id,
            "direction": "outbound",
            "peer_id": profile.peer_id,
            "peer_name": profile.name,
            "capability": capability,
            "instruction": ticket.instruction,
            "reply_text": "",
            "status": "working",
            "session_id": ticket.session_id or "",
            "context_id": context_id,
            "created_at": now,
            "updated_at": now,
        }
        self._exchanges.append(exchange)
        self._save_exchanges()
        self._emit_peer_space_changed()
        reply = await self._a2a_client.delegate(
            config,
            ticket.task_id,
            ticket.instruction,
            capability,
            source_needed=ticket.source_needed,
            context_id=context_id,
            on_progress=progress,
        )
        exchange["reply_text"] = reply.text
        exchange["status"] = "input-required" if reply.needs_input else ("completed" if reply.success else "failed")
        exchange["updated_at"] = utc_now_iso()
        self._save_exchanges()
        self._emit_peer_space_changed()
        if reply.verified is not None:
            try:
                await asyncio.to_thread(
                    self._a2a_directory.record_outcome,
                    profile.peer_id,
                    capability,
                    reply.verified,
                    outcome_id=_outcome_id(profile.peer_id, ticket.task_id),
                )
                if self._memory_engine is not None:
                    await asyncio.to_thread(
                        self._memory_engine.record_objective_outcome,
                        actor_node_id=f"actor:peer:{profile.peer_id}",
                        success=bool(reply.verified),
                        label=f"a2a:{capability}",
                    )
                    await asyncio.to_thread(self.sync_peers_to_unified_graph)
            except Exception:
                logger.exception("Could not record A2A peer outcome for task %s", ticket.task_id)
        return OrganResult(
            ticket.task_id,
            ticket.organ_id,
            reply.success,
            reply.text,
            lamp=SignalLamp.YELLOW if reply.success or reply.needs_input else SignalLamp.RED,
            needs_input=reply.needs_input,
            learning_outcome=reply.verified,
        )

    def _load_exchanges(self) -> list[dict[str, Any]]:
        if self._exchanges_path.is_symlink() or not self._exchanges_path.is_file():
            return []
        try:
            raw = json.loads(self._exchanges_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, dict)][-_MAX_EXCHANGES:]

    def _save_exchanges(self) -> None:
        if self._exchanges_path.is_symlink():
            return
        try:
            self._exchanges_path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=self._exchanges_path.parent, encoding="utf-8", delete=False) as stream:
                tmp = Path(stream.name)
                try:
                    json.dump(list(self._exchanges), stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                    stream.close()
                    os.replace(tmp, self._exchanges_path)
                finally:
                    tmp.unlink(missing_ok=True)
        except OSError:
            logger.debug("Could not persist A2A exchanges log", exc_info=True)

    def _emit_peer_space_changed(self) -> None:
        self._bus.emit_nowait(
            NeuralEvent(
                EventKind.SYNAPSE_UPDATED,
                SignalLamp.GREEN,
                "peer_collaboration",
                {"reason": "peer_space_changed"},
            )
        )

    def _share_dir(self) -> Path:
        return WorkspacePeerService._shared_directory(
            self._workspace,
            fallback=self._runtime_dir / "peer_share" if self._runtime_dir else None,
        )

    def list_shared_files(self) -> dict[str, Any]:
        share = self._share_dir()
        files: list[dict[str, Any]] = []
        try:
            for entry in sorted(share.iterdir(), key=lambda p: p.name.casefold()):
                if entry.is_symlink() or not entry.is_file() or entry.name.startswith("."):
                    continue
                stat = entry.stat()
                files.append({
                    "name": entry.name,
                    "size_bytes": stat.st_size,
                    "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                })
        except OSError:
            logger.debug("Could not scan shared directory %s", share, exc_info=True)
        try:
            rel = str(share.relative_to(self._workspace))
        except ValueError:
            rel = str(share)
        return {"share_dir": rel, "files": files}

    def upload_shared_file(self, filename: str, content_b64: str) -> dict[str, Any]:
        safe_name = _sanitize_share_filename(filename)
        try:
            raw_bytes = base64.b64decode(content_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError("上传文件内容编码无效。") from exc
        if len(raw_bytes) > _MAX_SHARED_FILE_BYTES:
            raise ValueError("单个共享文件不能超过 2 MB。")
        share = self._share_dir()
        target = (share / safe_name).resolve()
        if not target.is_relative_to(share) or target.is_symlink():
            raise ValueError("共享文件路径越界或为符号链接。")
        with NamedTemporaryFile(mode="wb", dir=share, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(raw_bytes)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
        stat = target.stat()
        self._emit_peer_space_changed()
        return {
            "name": target.name,
            "size_bytes": stat.st_size,
            "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        }

    def delete_shared_file(self, filename: str) -> bool:
        safe_name = _sanitize_share_filename(filename)
        share = self._share_dir()
        target = (share / safe_name).resolve()
        if not target.is_relative_to(share) or target.is_symlink() or not target.is_file():
            return False
        target.unlink()
        self._emit_peer_space_changed()
        return True

    def resolve_inbound_consultation(self, task_id: str, *, approved: bool) -> dict[str, Any]:
        entry = self._pending_consultations.get(task_id)
        if entry is None:
            raise KeyError("未找到待审批的入站协作请求。")
        entry["decision"] = "approved" if approved else "rejected"
        event: asyncio.Event = entry["event"]
        event.set()
        self._emit_peer_space_changed()
        return {
            "task_id": entry["task_id"],
            "peer_name": entry["peer_name"],
            "capability": entry["capability"],
            "instruction": entry["instruction"],
            "decision": entry["decision"],
            "created_at": entry["created_at"],
        }

    def _list_pending_consultations(self) -> list[dict[str, Any]]:
        return [
            {
                "task_id": item["task_id"],
                "peer_id": item["peer_id"],
                "peer_name": item["peer_name"],
                "capability": item["capability"],
                "instruction": item["instruction"],
                "source_needed": item["source_needed"],
                "created_at": item["created_at"],
            }
            for item in self._pending_consultations.values()
            if item.get("decision") is None
        ]

    def _get_a2a_receiver(self) -> LangGraphSubAgentRuntime:
        if self._a2a_receiver is None:
            share = self._share_dir()
            self._a2a_receiver = LangGraphSubAgentRuntime(
                share,
                max_steps=8,
                protected_paths=self._protected_paths,
                logs_dir=(self._runtime_dir or self._workspace / "data") / "logs" / "a2a_consultations",
            )
        return self._a2a_receiver

    def _record_inbound_start(self, request: PeerRequest, peer_label: str) -> ChatTurn | None:
        if self._conversations is None:
            return None
        try:
            _, created = self._conversations.create_session(PEER_COLLAB_SESSION_ID, title=PEER_COLLAB_SESSION_TITLE)
            if created:
                self._conversations.update_session(PEER_COLLAB_SESSION_ID, pinned=True)
            header = f"【来自同伴 {peer_label} 的 A2A 协作请求】"
            if request.source_needed:
                header += f"\n资料：{request.source_needed}"
            turn = ChatTurn(
                session_id=PEER_COLLAB_SESSION_ID,
                request_id=request.request_id,
                user_text=f"{header}\n{request.instruction}",
                status="pending",
            )
            saved, _ = self._conversations.add_turn(turn)
            self._bus.emit_nowait(NeuralEvent(
                EventKind.SYNAPSE_UPDATED,
                SignalLamp.GREEN,
                "peer_collaboration",
                {
                    "reason": "a2a_inbound_started",
                    "session_id": PEER_COLLAB_SESSION_ID,
                    "request_id": saved.request_id,
                },
            ))
            return saved
        except Exception:
            logger.exception("Failed to record inbound A2A request %s in workspace session", request.request_id)
            return None

    def _record_inbound_finish(self, turn: ChatTurn | None, reply: PeerReply) -> None:
        if self._conversations is None or turn is None:
            return
        try:
            current = self._conversations.get_turn(PEER_COLLAB_SESSION_ID, turn.request_id) or turn
            now = utc_now_iso()
            current.replies.append(ChatReply(
                event_id=f"a2a_reply_{uuid4().hex[:12]}",
                text=reply.text or ("已完成协作请求。" if reply.success else "协作请求处理失败。"),
                created_at=now,
                lamp=SignalLamp.YELLOW.value if (reply.success or reply.needs_input) else SignalLamp.RED.value,
            ))
            current.status = "replied" if (reply.success or reply.needs_input) else "failed"
            if not reply.success and not reply.needs_input:
                current.error = reply.text or "协作请求处理失败。"
            self._conversations.save_turn(current)
            self._bus.emit_nowait(NeuralEvent(
                EventKind.SYNAPSE_UPDATED,
                SignalLamp.GREEN,
                "peer_collaboration",
                {
                    "reason": "a2a_inbound_completed",
                    "session_id": PEER_COLLAB_SESSION_ID,
                    "request_id": current.request_id,
                },
            ))
        except Exception:
            logger.exception("Failed to record inbound A2A reply %s in workspace session", turn.request_id)

    def _build_contextual_instruction(self, request: PeerRequest) -> str:
        ctx_id = (request.context_id or "").strip()
        if not ctx_id:
            return request.instruction
        history = self._inbound_contexts.get(ctx_id)
        if not history:
            return request.instruction
        lines = ["【同一协作会话的此前轮次】"]
        for idx, (prev_q, prev_a) in enumerate(history[-_MAX_CONTEXT_TURNS:], 1):
            lines.append(f"第 {idx} 轮对方请求：{prev_q[:300]}")
            lines.append(f"第 {idx} 轮本机回复：{prev_a[:400]}")
        lines.append(f"\n【本轮新请求】\n{request.instruction}")
        return "\n".join(lines)

    def _remember_context_turn(self, context_id: str, instruction: str, reply_text: str) -> None:
        ctx_id = context_id.strip()
        if not ctx_id or not reply_text.strip():
            return
        turns = self._inbound_contexts.setdefault(ctx_id, [])
        turns.append((instruction[:500], reply_text[:800]))
        if len(turns) > _MAX_CONTEXT_TURNS:
            del turns[:-_MAX_CONTEXT_TURNS]
        self._inbound_contexts.move_to_end(ctx_id)
        while len(self._inbound_contexts) > _MAX_CONTEXTS:
            self._inbound_contexts.popitem(last=False)

    async def _answer_a2a(self, request: PeerRequest) -> PeerReply:
        peer_label = request.peer_id if request.peer_id and request.peer_id != "local_a2a_server" else "外部 A2A 智能体"
        now = utc_now_iso()
        exchange: dict[str, Any] = {
            "exchange_id": request.request_id,
            "direction": "inbound",
            "peer_id": request.requester_id,
            "peer_name": peer_label,
            "capability": request.capability,
            "instruction": request.instruction,
            "reply_text": "",
            "status": "working",
            "session_id": PEER_COLLAB_SESSION_ID,
            "context_id": request.context_id,
            "created_at": now,
            "updated_at": now,
        }
        self._exchanges.append(exchange)
        self._save_exchanges()
        turn = self._record_inbound_start(request, peer_label)

        if self._a2a_store.get_server_config().inbound_mode == "approve":
            event = asyncio.Event()
            entry: dict[str, Any] = {
                "task_id": request.request_id,
                "peer_id": request.requester_id,
                "peer_name": peer_label,
                "capability": request.capability,
                "instruction": request.instruction,
                "source_needed": request.source_needed,
                "created_at": now,
                "event": event,
                "decision": None,
            }
            self._pending_consultations[request.request_id] = entry
            exchange["status"] = "pending_approval"
            self._save_exchanges()
            self._emit_peer_space_changed()
            try:
                async with asyncio.timeout(_INBOUND_APPROVAL_TIMEOUT_SEC):
                    await event.wait()
            except TimeoutError:
                entry["decision"] = "timeout"
            finally:
                self._pending_consultations.pop(request.request_id, None)
            if entry["decision"] != "approved":
                reason = "本机已拒绝本次外部协作请求。" if entry["decision"] == "rejected" else "本机入站审批超时，未执行协作请求。"
                denied = PeerReply(False, reason)
                exchange["reply_text"] = denied.text
                exchange["status"] = "failed"
                exchange["updated_at"] = utc_now_iso()
                self._save_exchanges()
                self._record_inbound_finish(turn, denied)
                return denied
            exchange["status"] = "working"
            self._emit_peer_space_changed()

        contextual_instruction = self._build_contextual_instruction(request)
        effective_request = (
            request
            if contextual_instruction == request.instruction
            else PeerRequest(
                request_id=request.request_id,
                requester_id=request.requester_id,
                peer_id=request.peer_id,
                instruction=contextual_instruction,
                capability=request.capability,
                deadline=request.deadline,
                source_needed=request.source_needed,
                context_id=request.context_id,
            )
        )
        try:
            if self._custom_inbound is not None:
                reply = await self._custom_inbound(effective_request)
            elif self._mesh is not None:
                reply = await self._mesh._answer(effective_request)
            else:
                receiver = self._get_a2a_receiver()
                result = await receiver.run_task(
                    task_id=effective_request.request_id,
                    organ_id="a2a_consultation",
                    system_skill_md="像同事一样基于共享目录中的只读资料提供事实核对与建议。",
                    instruction=effective_request.instruction,
                    toolset_kind="peer",
                    source_needed=effective_request.source_needed,
                )
                reply = PeerReply(result.success, result.one_line_summary[:1600], result.learning_outcome, result.needs_input)
        except Exception:
            fail_reply = PeerReply(False, "执行协作请求时遇到内部错误。")
            exchange["reply_text"] = fail_reply.text
            exchange["status"] = "failed"
            exchange["updated_at"] = utc_now_iso()
            self._save_exchanges()
            self._record_inbound_finish(turn, fail_reply)
            raise
        if reply.success or reply.needs_input:
            self._remember_context_turn(request.context_id, request.instruction, reply.text)
        exchange["reply_text"] = reply.text
        exchange["status"] = "input-required" if reply.needs_input else ("completed" if reply.success else "failed")
        exchange["updated_at"] = utc_now_iso()
        self._save_exchanges()
        self._record_inbound_finish(turn, reply)
        return reply

    def list_a2a_agents(self) -> list[dict[str, Any]]:
        configs = self._a2a_store.list_agents()
        profiles = [_profile_from_a2a(item) for item in configs]
        reputations = self._a2a_directory.reputation_snapshot(profiles)
        profile_map = {p.peer_id: p for p in profiles}
        items: list[dict[str, Any]] = []
        for cfg in configs:
            prof = profile_map[cfg.agent_id]
            entry = cfg.to_dict(mask_secrets=True)
            entry["resolved_name"] = prof.name
            entry["resolved_title"] = prof.title
            entry["endpoint_url"] = prof.endpoint_url
            entry["capabilities"] = list(prof.capabilities)
            entry["skills"] = [skill.to_dict() for skill in prof.skills]
            entry["reputation"] = [rep.to_dict() for rep in reputations.get(cfg.agent_id, ())]
            items.append(entry)
        return items

    def list_discovered_a2a(self) -> list[dict[str, Any]]:
        saved_ids = {item.agent_id: item for item in self._a2a_store.list_agents()}
        discovered = self._a2a_mdns.discovered_peers()
        profiles = [_profile_from_a2a(_config_from_discovered(peer)) for peer in discovered]
        reputations = self._a2a_directory.reputation_snapshot(profiles)
        results: list[dict[str, Any]] = []
        for peer in discovered:
            saved = saved_ids.get(peer.agent_id)
            paired = saved is not None and saved.enabled
            ready = paired or not peer.requires_auth
            results.append({
                "agent_id": peer.agent_id,
                "name": peer.name,
                "description": peer.description,
                "url": peer.url,
                "card_url": peer.card_url,
                "rpc_url": peer.rpc_url,
                "streaming": peer.streaming,
                "requires_auth": peer.requires_auth,
                "paired": paired,
                "ready": ready,
                "space": peer.space,
                "discovered_at": peer.discovered_at,
                "skills": [skill.to_dict() for skill in peer.skills],
                "reputation": [rep.to_dict() for rep in reputations.get(peer.agent_id, ())],
            })
        return results

    async def upsert_a2a_agent(self, payload: dict[str, Any]) -> dict[str, Any]:
        discover_now = bool(payload.get("discover", True))
        stored = self._a2a_store.upsert_agent(payload)
        if discover_now:
            try:
                raw_card, parsed = await self._a2a_client.discover(stored)
                self._a2a_store.save_sync_result(
                    stored.agent_id,
                    cached_card=raw_card,
                    display_name=parsed.name,
                    error="",
                )
            except ValueError as exc:
                self._a2a_store.save_sync_result(stored.agent_id, cached_card=None, error=str(exc))
        self.sync_peers_to_unified_graph()
        return next(item for item in self.list_a2a_agents() if item["agent_id"] == stored.agent_id)

    async def refresh_a2a_agent(self, agent_id: str) -> dict[str, Any]:
        config = self._a2a_store.get_agent(agent_id)
        if config is None:
            raise KeyError("未找到指定的外部 A2A 同伴。")
        try:
            raw_card, parsed = await self._a2a_client.discover(config)
            self._a2a_store.save_sync_result(
                agent_id,
                cached_card=raw_card,
                display_name=parsed.name,
                error="",
            )
        except ValueError as exc:
            self._a2a_store.save_sync_result(agent_id, cached_card=None, error=str(exc))
            raise
        return next(item for item in self.list_a2a_agents() if item["agent_id"] == agent_id)

    def rename_a2a_agent(self, agent_id: str, display_name: str) -> dict[str, Any]:
        self._a2a_store.rename_agent(agent_id, display_name)
        self._emit_peer_space_changed()
        return next(item for item in self.list_a2a_agents() if item["agent_id"] == agent_id)

    def delete_a2a_agent(self, agent_id: str) -> bool:
        deleted = self._a2a_store.delete_agent(agent_id)
        if deleted:
            self._emit_peer_space_changed()
        return deleted

    def get_a2a_server_config(self, *, include_token: bool = False) -> dict[str, Any]:
        cfg = self._a2a_store.get_server_config()
        data = cfg.to_dict(mask_secrets=not include_token)
        data["agent_card_path"] = "/.well-known/agent-card.json"
        data["legacy_card_path"] = "/.well-known/agent.json"
        data["rpc_path"] = "/a2a"
        data["bind_host"] = self._http_host
        data["bind_port"] = self._http_port
        return data

    def update_a2a_server_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self._a2a_store.update_server_config(payload)
        self._schedule_ad_sync()
        reveal = bool(payload.get("regenerate_token")) or ("auth_token" in payload and bool(payload["auth_token"]))
        data = cfg.to_dict(mask_secrets=not reveal)
        data["agent_card_path"] = "/.well-known/agent-card.json"
        data["legacy_card_path"] = "/.well-known/agent.json"
        data["rpc_path"] = "/a2a"
        data["bind_host"] = self._http_host
        data["bind_port"] = self._http_port
        return data

    def build_agent_card(self, base_url: str) -> dict[str, Any] | None:
        card = self._a2a_server.build_card(base_url)
        if card is not None:
            shared = self.list_shared_files().get("files") or []
            card["sharedFiles"] = [item["name"] for item in shared if item.get("name")][:24]
        return card

    def is_a2a_server_enabled(self) -> bool:
        return self._a2a_server.is_enabled()

    def verify_inbound_auth(self, headers: Mapping[str, str]) -> bool:
        return self._a2a_server.verify_auth(headers)

    async def handle_a2a_rpc(
        self, payload: dict[str, Any], *, headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | AsyncIterator[dict[str, Any]]:
        return await self._a2a_server.handle_rpc(payload, headers=headers)

    def get_a2a_task(self, task_id: str) -> dict[str, Any] | None:
        return self._a2a_server.get_task(task_id)

    def _local_reachable_url(self) -> str:
        cfg = self._a2a_store.get_server_config()
        if cfg.public_url:
            return cfg.public_url.rstrip("/")
        if self._http_port <= 0:
            return ""
        host = self._http_host
        if host in {"", "0.0.0.0", "::"}:
            private = [str(i.ip) for i in local_ipv4_interfaces() if not i.ip.is_loopback]
            host = private[0] if private else "127.0.0.1"
        return f"http://{host}:{self._http_port}"

    async def initiate_a2a_pairing(self, agent_id: str = "", *, url: str = "") -> dict[str, Any]:
        discovered = self._a2a_mdns.get_discovered(agent_id) if agent_id else None
        if discovered is not None:
            target_url = discovered.url.rstrip("/")
            target_card_url = discovered.card_url
            target_name = discovered.name
            target_agent_id = discovered.agent_id
        elif url.strip():
            target_url = validate_http_url(url, field_name="目标 A2A 地址")
            target_card_url = ""
            target_name = agent_id or target_url
            target_agent_id = agent_id or ""
        else:
            raise ValueError("请先选择一位局域网发现的同伴，或提供目标地址。")

        local_cfg = self._a2a_store.get_server_config()
        req_body = {
            "requester_agent_id": self._a2a_mdns.agent_id,
            "requester_name": local_cfg.name or "Human Agent",
            "requester_url": self._local_reachable_url(),
        }
        try:
            async with self._a2a_client._client(8.0) as client:
                resp = await client.post(f"{target_url}/a2a/pair/request", json=req_body)
        except Exception as exc:
            raise ValueError(f"无法联系对方发起配对（{type(exc).__name__}）。") from exc
        if resp.status_code != 200:
            detail = ""
            try:
                detail = str(resp.json().get("error") or "")
            except ValueError:
                pass
            raise ValueError(detail or f"对方拒绝了配对请求（HTTP {resp.status_code}）。")
        data = resp.json()
        pair_id = str(data.get("pair_id") or "").strip()
        code = str(data.get("code") or "").strip()
        poll_secret = str(data.get("poll_secret") or "").strip()
        if not pair_id or not code or not poll_secret:
            raise ValueError("对方返回的配对会话信息不完整。")
        resolved_target_id = str(data.get("target_agent_id") or target_agent_id or pair_id).strip()
        resolved_target_name = str(data.get("target_name") or target_name).strip()
        session = self._pairing.register_outbound(
            pair_id=pair_id,
            code=code,
            poll_secret=poll_secret,
            target_agent_id=resolved_target_id,
            target_name=resolved_target_name,
            target_url=target_url,
            target_card_url=target_card_url,
            expires_in_sec=float(data.get("expires_in_sec") or 120.0),
        )
        self._start_pair_watcher(session.pair_id)
        return session.to_public_dict()

    def _start_pair_watcher(self, pair_id: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        existing = self._pair_watchers.pop(pair_id, None)
        if existing is not None and not existing.done():
            existing.cancel()
        task = loop.create_task(self._watch_outbound_pairing(pair_id), name=f"a2a-pair-{pair_id}")
        self._pair_watchers[pair_id] = task
        task.add_done_callback(lambda _t, pid=pair_id: self._pair_watchers.pop(pid, None))

    async def _watch_outbound_pairing(self, pair_id: str) -> None:
        while True:
            session = self._pairing.get_outbound(pair_id)
            if session is None or session.completed or session.remote_state in {"rejected", "expired", "canceled"}:
                return
            try:
                done = await self._advance_outbound_session(session)
                if done:
                    return
            except Exception:
                logger.debug("Outbound pairing poll retry for %s", pair_id)
            await asyncio.sleep(1.0)

    async def _advance_outbound_session(self, session: OutboundPairingSession) -> bool:
        async with self._a2a_client._client(6.0) as client:
            poll_resp = await client.post(
                f"{session.target_url}/a2a/pair/poll",
                json={"pair_id": session.pair_id, "poll_secret": session.poll_secret},
            )
            if poll_resp.status_code == 404:
                session.remote_state = "expired"
                session.error = "配对请求已过期或被取消。"
                return True
            if poll_resp.status_code != 200:
                return False
            state = str(poll_resp.json().get("state") or "pending")
            session.remote_state = state  # type: ignore[assignment]
            if state == "rejected":
                session.error = "对方已拒绝本次配对请求。"
                return True
            if state != "approved" or not session.local_confirmed:
                return False

            # Both sides confirmed the 6-digit code! Claim the one-time Bearer token.
            claim_payload: dict[str, Any] = {
                "pair_id": session.pair_id,
                "poll_secret": session.poll_secret,
            }
            # If this node also exposes an A2A Server, issue a return token for instant two-way pairing.
            local_server = self._a2a_store.get_server_config()
            local_url = self._local_reachable_url()
            if local_server.enabled and local_url:
                claim_payload["requester_token"] = self._a2a_store.issue_paired_token(session.target_agent_id)
                claim_payload["requester_url"] = local_url
                claim_payload["requester_name"] = local_server.name
                claim_payload["requester_agent_id"] = self._a2a_mdns.agent_id

            claim_resp = await client.post(f"{session.target_url}/a2a/pair/claim", json=claim_payload)
            if claim_resp.status_code != 200:
                session.error = "领取配对凭据失败，请重新发起配对。"
                return True
            claimed = claim_resp.json()
            token = str(claimed.get("auth_token") or "").strip()
            if not token:
                session.error = "对方未返回有效配对令牌。"
                return True

        await self.upsert_a2a_agent({
            "agent_id": session.target_agent_id,
            "display_name": session.target_name,
            "url": session.target_url,
            "card_url": session.target_card_url,
            "auth_type": "bearer",
            "auth_secret": token,
            "enabled": True,
            "discover": True,
        })
        session.completed = True
        self._pairing.remove_outbound(session.pair_id)
        return True

    async def confirm_outbound_pairing(self, pair_id: str) -> dict[str, Any]:
        session = self._pairing.confirm_outbound(pair_id)
        try:
            await self._advance_outbound_session(session)
        except Exception:
            logger.debug("Immediate advance after confirm deferred to watcher for %s", pair_id)
        return session.to_public_dict()

    async def cancel_outbound_pairing(self, pair_id: str) -> bool:
        session = self._pairing.remove_outbound(pair_id)
        watcher = self._pair_watchers.pop(pair_id, None)
        if watcher is not None and not watcher.done():
            watcher.cancel()
        if session is None:
            return False
        try:
            async with self._a2a_client._client(4.0) as client:
                await client.post(
                    f"{session.target_url}/a2a/pair/cancel",
                    json={"pair_id": session.pair_id, "poll_secret": session.poll_secret},
                )
        except Exception:
            logger.debug("Best-effort remote pairing cancel failed for %s", pair_id)
        return True

    def approve_inbound_pairing(self, pair_id: str) -> dict[str, Any]:
        with self._pairing._lock:
            existing = self._pairing._inbound.get(pair_id)
            if existing is None:
                raise KeyError("配对请求不存在或已过期。")
            requester_id = existing.requester_agent_id
        token = self._a2a_store.issue_paired_token(requester_id)
        session = self._pairing.approve_inbound(pair_id, token)
        self._emit_peer_space_changed()
        return session.to_public_dict()

    def reject_inbound_pairing(self, pair_id: str) -> dict[str, Any]:
        session = self._pairing.reject_inbound(pair_id)
        self._emit_peer_space_changed()
        return session.to_public_dict()

    def handle_inbound_pair_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self._a2a_store.get_server_config()
        if not cfg.enabled:
            raise ValueError("本机 A2A 服务未开启。")
        requester_id = str(payload.get("requester_agent_id") or "").strip()
        if not requester_id:
            raise ValueError("缺少发起方标识 requester_agent_id。")
        requester_name = str(payload.get("requester_name") or requester_id).strip()
        requester_url = str(payload.get("requester_url") or "").strip()
        session = self._pairing.create_inbound(
            requester_agent_id=requester_id,
            requester_name=requester_name,
            requester_url=requester_url,
        )
        self._emit_peer_space_changed()
        return {
            "pair_id": session.pair_id,
            "code": session.code,
            "poll_secret": session.poll_secret,
            "expires_in_sec": max(1, int(session.expires_monotonic - asyncio.get_running_loop().time()))
            if False else 120,
            "target_name": cfg.name or "Human Agent",
            "target_agent_id": self._a2a_mdns.agent_id,
        }

    def handle_inbound_pair_poll(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        pair_id = str(payload.get("pair_id") or "").strip()
        poll_secret = str(payload.get("poll_secret") or "").strip()
        return self._pairing.poll_inbound(pair_id, poll_secret)

    async def handle_inbound_pair_claim(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        pair_id = str(payload.get("pair_id") or "").strip()
        poll_secret = str(payload.get("poll_secret") or "").strip()
        claimed = self._pairing.claim_inbound(pair_id, poll_secret)
        if claimed is None:
            return None
        session, token = claimed
        # Optional two-way mutual pairing when requester also exposes an A2A Server on LAN.
        return_token = str(payload.get("requester_token") or "").strip()
        return_url = str(payload.get("requester_url") or session.requester_url or "").strip()
        return_id = str(payload.get("requester_agent_id") or session.requester_agent_id).strip()
        return_name = str(payload.get("requester_name") or session.requester_name).strip()
        if return_token and return_url:
            try:
                from urllib.parse import urlsplit
                parsed = urlsplit(validate_http_url(return_url, field_name="回向地址"))
                if parsed.hostname and is_allowed_lan_target(parsed.hostname, local_ipv4_interfaces()):
                    await self.upsert_a2a_agent({
                        "agent_id": return_id,
                        "display_name": return_name,
                        "url": return_url,
                        "auth_type": "bearer",
                        "auth_secret": return_token,
                        "enabled": True,
                        "discover": True,
                    })
            except ValueError:
                logger.debug("Skipping invalid mutual pairing return URL")
        return {
            "auth_token": token,
            "target_agent_id": self._a2a_mdns.agent_id,
            "target_name": self._a2a_store.get_server_config().name or "Human Agent",
        }

    def handle_inbound_pair_cancel(self, payload: dict[str, Any]) -> bool:
        pair_id = str(payload.get("pair_id") or "").strip()
        poll_secret = str(payload.get("poll_secret") or "").strip()
        return self._pairing.cancel_inbound(pair_id, poll_secret)

    def status(self) -> dict[str, Any]:
        mesh_status: dict[str, Any] = (
            self._mesh.status()
            if self._mesh is not None
            else {
                "enabled": False,
                "connected": False,
                "state": "disabled",
                "mode": "disabled",
                "online_peers": [],
                "peer_count": 0,
                "observation_count": 0,
            }
        )
        a2a_agents = self.list_a2a_agents()
        a2a_discovered = self.list_discovered_a2a()
        a2a_server = self.get_a2a_server_config(include_token=False)
        a2a_lan_discovery = self._a2a_mdns.status()
        enabled_a2a_profiles = self._a2a_profiles()
        a2a_reputations = self._a2a_directory.reputation_snapshot(enabled_a2a_profiles)

        a2a_online_peers = []
        for profile in enabled_a2a_profiles:
            item = asdict(profile)
            item["skills"] = [skill.to_dict() for skill in profile.skills]
            item["reputation"] = [rep.to_dict() for rep in a2a_reputations.get(profile.peer_id, ())]
            a2a_online_peers.append(item)

        mesh_peers = list(mesh_status.get("online_peers") or [])
        all_online = [*mesh_peers, *a2a_online_peers]
        mesh_enabled = bool(mesh_status.get("enabled"))
        a2a_active = bool(a2a_server["enabled"] or enabled_a2a_profiles or a2a_discovered)
        any_enabled = mesh_enabled or a2a_active

        shared_info = self.list_shared_files()
        return {
            **mesh_status,
            "enabled": any_enabled,
            "mesh_enabled": mesh_enabled,
            "connected": bool(mesh_status.get("connected")) or a2a_active,
            "peer_count": len(all_online),
            "online_peers": all_online,
            "a2a_server": a2a_server,
            "a2a_agents": a2a_agents,
            "a2a_discovered": a2a_discovered,
            "a2a_lan_discovery": a2a_lan_discovery,
            "a2a_pairings": {
                "incoming": self._pairing.list_inbound(),
                "outgoing": self._pairing.list_outbound(),
            },
            "a2a_pending_consultations": self._list_pending_consultations(),
            "a2a_exchanges": list(reversed(self._exchanges)),
            "collab_session_id": PEER_COLLAB_SESSION_ID,
            "shared_dir": shared_info["share_dir"],
            "shared_files": shared_info["files"],
        }

    async def archive(self) -> bool:
        if self._mesh is not None:
            await self._mesh.archive()
        all_by_id = {item.agent_id: item for item in self._a2a_store.list_agents()}
        for cfg in self._effective_a2a_configs():
            all_by_id.setdefault(cfg.agent_id, cfg)
        all_a2a_profiles = [_profile_from_a2a(item) for item in all_by_id.values()]
        archived_a2a = await asyncio.to_thread(self._a2a_directory.archive, all_a2a_profiles, ())
        await asyncio.to_thread(self.sync_peers_to_unified_graph)
        if archived_a2a > 0 or self._mesh is None:
            self._bus.emit_nowait(
                NeuralEvent(
                    EventKind.SYNAPSE_UPDATED,
                    SignalLamp.GREEN,
                    "peer_collaboration",
                    {"reason": "peers_archived", "archived_a2a_peers": archived_a2a},
                )
            )
        return True
