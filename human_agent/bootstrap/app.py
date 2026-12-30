"""Single wiring assembly point: plugs concrete adapters, auto-discovered organs, and optional dashboard into core."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import signal
from threading import Thread
from contextlib import contextmanager, suppress
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from human_agent.adapters.collaboration import UnifiedPeerCollaboration, WorkspacePeerService
from human_agent.adapters.credentials import RuntimeSettingsStore, SystemKeyring, WorkspaceSystemSettings
from human_agent.adapters.embedding import HybridEmbeddingProvider, LocalEncoder, LocalOnnx
from human_agent.adapters.llm import build_llm_client
from human_agent.adapters.mcp import JSONMCPConfigStore, MCPClientManager
from human_agent.adapters.memory_markdown import SpecialistMemory, WorkspaceMemoryMarkdownBridge
from human_agent.adapters.peer_space import PeerSpaceSettings
from human_agent.adapters.sensors import TaskWatchdog, WatchlistClock, WorkspaceProbe, parse_webhook
from human_agent.adapters.skills import AgentSkillRegistry
from human_agent.adapters.sleep import (
    DynamicOrganSleep,
    JSONSkillDraftStore,
    OrganProfileDistiller,
    SleepContextPrecompiler,
    TrajectorySkillDistiller,
)
from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import (
    SQLiteGraphStore,
    SQLiteShadowStore,
    seed_starter_brain,
    wire_default_organ_synapses,
)
from human_agent.adapters.subagent_runtime import build_worktree_manager, save_worktree_patch
from human_agent.adapters.subagent_runtime.cli_runner import (
    ClaudeDriver, CliSubAgentRuntime, CodexDriver, NativeCliSandbox, OpenCodeDriver,
)
from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceFiles, build_command_sandbox
from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime, LangGraphSubAgentRuntime
from human_agent.adapters.telemetry.file_logger import TelemetryLogger
from human_agent.channels.cli import run_cli_loop
from human_agent.channels.im_gateway import IMChannelGateway, JSONIMChannelStore
from human_agent.channels.scheduler import HeartbeatScheduler, NightlyScheduler, NightlySettings, UserScheduleManager
from human_agent.contracts import EventKind, NeuralEvent, ObservationSourceKind, SignalLamp
from human_agent.ports import (
    CliTicketRuntime, IMGatewayPort, MCPRegistryPort, MemoryMarkdownPort, RuntimeSettingsPort, SkillEvolutionPort,
    SkillRegistryPort, TicketRuntime, UserSchedulePort, WorktreeError,
)
from human_agent.core.bus import NerveBus
from human_agent.core.dynamic_organs import DynamicOrganManager
from human_agent.core.memory import AsyncMemoryEncoder, HippocampalMemoryEngine
from human_agent.core.orchestration import CerebellumOrchestrator
from human_agent.core.cognition import Decisions, GlobalDelivery
from human_agent.core.goals import DeliveryReview, GoalManager
from human_agent.adapters.acceptance import AcceptanceVerifier, FileObservationReader
from human_agent.adapters.experiments import DockerTrials
from human_agent.adapters.verified_delivery import StagedDelivery
from human_agent.core.supervisor import SupervisorBrain
from human_agent.dashboard.api import DashboardServer
from human_agent.organs.dynamic import DynamicOrganAdapter
from human_agent.organs.registry import discover_organ_plugins

from .config import RuntimeConfig
from .env_loader import load_dotenv_if_present
from .paths import DesktopPaths, resolve_agent_home
from .run_lock import workspace_run_lock, workspace_run_lock_paths
from .sandbox_wiring import wire_sandbox_and_organs


@dataclass
class AssembledSystem:
    bus: NerveBus
    store: SQLiteGraphStore
    brain: SupervisorBrain
    consolidator: SleepConsolidator
    scheduler: HeartbeatScheduler
    telemetry: TelemetryLogger
    nightly: NightlyScheduler
    dashboard: DashboardServer | None = None
    peers: UnifiedPeerCollaboration | WorkspacePeerService | None = None
    peer_archive: NightlyScheduler | None = None
    mcp_registry: MCPRegistryPort | None = None
    skill_registry: SkillRegistryPort | None = None
    skill_evolution: SkillEvolutionPort | None = None
    user_schedules: UserSchedulePort | None = None
    memory_markdown: MemoryMarkdownPort | None = None
    im_gateway: IMGatewayPort | None = None
    shadow_store: SQLiteShadowStore | None = None
    config: RuntimeConfig | None = None


def assemble_system(
    workspace_dir: Path,
    db_path: str | Path | None = None,
    enable_dashboard: bool = True,
    echo_logs_to_console: bool = False,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    acp_runtime: CliTicketRuntime | None = None,
    desktop_paths: DesktopPaths | None = None,
    runtime_settings: RuntimeSettingsPort | None = None,
    auth_token: str | None = None,
    shutdown: Callable[[], None] | None = None,
    include_user_skills: bool | None = None,
) -> AssembledSystem:
    if desktop_paths is None:
        load_dotenv_if_present(workspace_dir)
    elif not auth_token or host != "127.0.0.1":
        raise ValueError("桌面服务需要回环地址和访问令牌。")
    cfg = RuntimeConfig.from_env(is_desktop=desktop_paths is not None)
    peer_settings = PeerSpaceSettings.from_env()
    nightly_settings = NightlySettings.from_env()
    agent_home = None if desktop_paths is not None else resolve_agent_home()
    state_root = desktop_paths.root if desktop_paths is not None else agent_home
    resolved_db = (
        db_path if db_path is not None
        else (desktop_paths.brain if desktop_paths else (agent_home / "brain.db" if agent_home else workspace_dir / "data" / "brain.db"))
    )
    if desktop_paths is not None and Path(resolved_db).is_symlink():
        raise ValueError("桌面版数据库不能是符号链接。")
    workspace = workspace_dir.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    organ_dir = (state_root / "organs") if state_root else (workspace / ".human-agent" / "organs")
    logs = (state_root / "logs") if state_root else workspace / "data" / "logs"
    artifacts = (state_root / "artifacts") if state_root else workspace / "data" / "artifacts"
    log_prefix = "app-logs" if desktop_paths else None
    if desktop_paths:
        for folder in (logs, artifacts):
            desktop_paths.private_directory(folder)
    store = SQLiteGraphStore(resolved_db)
    seed_starter_brain(store)
    organ_records = store.open_organ_records()
    # CLI and dashboard can replay the same journal, even if the dashboard is disabled today.
    history = store.open_conversations()
    conversations = history if enable_dashboard else None

    bus = NerveBus()
    telemetry = TelemetryLogger(logs_dir=logs, echo_console=echo_logs_to_console)
    telemetry.attach(bus)

    def _on_llm_trace(trace_payload: dict) -> None:
        lamp = SignalLamp.RED if trace_payload.get("error") else SignalLamp.GREEN
        bus.emit_nowait(
            NeuralEvent(
                kind=EventKind.LLM_TRACE,
                lamp=lamp,
                source="llm_adapter",
                payload=trace_payload,
            )
        )

    def _on_llm_delta(delta_payload: dict) -> None:
        bus.emit_nowait(NeuralEvent(
            kind=EventKind.BRAIN_REPLY_DELTA, lamp=SignalLamp.GREEN, source="llm_adapter", payload=delta_payload,
        ))

    frame_policy = cfg.frame_policy
    llm = build_llm_client(
        on_trace=_on_llm_trace, on_delta=_on_llm_delta, frame_policy=frame_policy,
    )
    telemetry.write_banner(f"大脑模型驱动已就绪：{llm.provider_name}")

    def _reconfigure_llm(api_key: str | None, base_url: str | None, model: str | None) -> None:
        llm.reconfigure(api_key=api_key, base_url=base_url, model=model)
        telemetry.write_banner(f"大脑模型驱动已更新：{llm.provider_name}")

    system_settings = WorkspaceSystemSettings(
        workspace_dir=workspace, on_llm_reconfigured=_reconfigure_llm, desktop_settings=runtime_settings,
        provider_status=lambda: llm.provider_name,
    )
    memory_db_path = store.memory_db_path
    memory_store = store.open_memory()
    embedder = HybridEmbeddingProvider(local_onnx_path=cfg.local_encoder_path or None)
    local_encoder = None
    model_path = cfg.local_encoder_path
    if model_path and not embedder.is_semantic:
        try:
            local_encoder = LocalEncoder(LocalOnnx(Path(model_path).expanduser()))
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Local semantic retrieval unavailable (%s). Check HUMAN_AGENT_LOCAL_ENCODER, tokenizer.json "
                "and the optional semantic dependencies. Continuing with explicit degraded retrieval.", type(exc).__name__,
            )
    memory_engine = HippocampalMemoryEngine(
        store=memory_store, embedder=embedder, project_key=workspace.name, semantic_embedder=local_encoder,
    )
    memory_encoder = AsyncMemoryEncoder(memory_engine, encoder_port=llm)
    # Desktop workspaces can share one database and have the same basename.
    learning_scope = hashlib.sha256(os.fsencode(workspace)).hexdigest()
    proactive_store = store.open_proactive(project_key=learning_scope)
    shadow_db_path = ":memory:" if str(resolved_db) == ":memory:" else Path(resolved_db).with_name("shadow.db")
    shadow_store = SQLiteShadowStore(shadow_db_path)
    brain = SupervisorBrain(
        bus=bus, store=store, llm=llm, conversations=conversations, organ_records=organ_records,
        memory_engine=memory_engine, project_key=workspace.name, proactive_store=proactive_store, learning_scope=learning_scope,
        fast_review_skip=cfg.fast_review_skip,
        shadow_store=shadow_store,
        frame_policy=frame_policy,
        memory_encoder=memory_encoder,
    )

    def _apply_runtime_policy(updates: dict) -> None:
        if "fast_review_skip" in updates:
            brain.set_fast_review_skip(bool(updates["fast_review_skip"]))
        if "pre_dispatch_intuition" in updates:
            brain.set_pre_dispatch_intuition_enabled(bool(updates["pre_dispatch_intuition"]))

    system_settings.set_policy_callback(_apply_runtime_policy)
    app_root = Path(__file__).resolve().parents[2]
    contains_app = workspace.is_relative_to(app_root) or app_root.is_relative_to(workspace)
    database_paths = (Path(resolved_db).resolve(),) if str(resolved_db) != ":memory:" else ()
    identity_paths = (peer_settings.identity_key_path.resolve(),) if peer_settings and peer_settings.identity_key_path else ()
    app_paths = (desktop_paths.root,) if desktop_paths else ()
    mcp_config_path = (
        (state_root / "mcp_servers.json")
        if state_root is not None
        else (workspace / ".human-agent" / "mcp_servers.json")
    )
    mcp_registry = MCPClientManager(JSONMCPConfigStore(mcp_config_path))
    use_user_skills = (
        include_user_skills
        if include_user_skills is not None
        else (port != 0 and str(resolved_db) != ":memory:" and not cfg.disable_user_skills)
    )
    skill_registry = AgentSkillRegistry.from_workspace(workspace, include_user_home=use_user_skills)
    drafts_path = (state_root / "skill_drafts.json") if state_root else (workspace / "data" / "skill_drafts.json")
    skill_evolution = TrajectorySkillDistiller(
        logs_dir=logs,
        draft_store=JSONSkillDraftStore(drafts_path),
        workspace_dir=workspace,
        skill_registry=skill_registry,
        api_key=cfg.openai_api_key,
        base_url=cfg.openai_base_url,
        model=cfg.sleep_model,
    )
    brain.skill_evolution = skill_evolution
    user_schedules = UserScheduleManager(db_path=resolved_db, bus=bus, conversations=conversations)
    md_dir = state_root if state_root is not None else (workspace / ".human-agent")
    dynamic_store = store.open_dynamic_organs(workspace, desktop_root=state_root)
    specialist_memory = SpecialistMemory(dynamic_store, memory_engine, md_dir)
    memory_markdown = WorkspaceMemoryMarkdownBridge(
        base_dir=md_dir,
        graph_store=store,
        memory_engine=memory_engine,
        project_key=workspace.name,
    )
    brain.set_user_schedules(user_schedules)
    brain.set_memory_markdown(memory_markdown)
    im_config_path = (state_root / "im_channels.json") if state_root is not None else (workspace / ".human-agent" / "im_channels.json")
    im_enabled = cfg.frozen.im_gateway_enabled
    im_gateway = (
        IMChannelGateway(
            store=JSONIMChannelStore(im_config_path),
            bus=bus,
            conversations=conversations,
            observe_ambient=brain.observations_enabled,
        )
        if im_enabled
        else None
    )
    context_precompiler = SleepContextPrecompiler(
        workspace_dir=workspace,
        memory_engine=memory_engine,
        logs_dir=logs,
        project_key=workspace.name,
    )
    all_db_paths = tuple(
        p.resolve() for p in (*database_paths, memory_db_path, shadow_db_path)
        if isinstance(p, Path) and str(p) != ":memory:"
    )
    protected_paths = (
        *all_db_paths, *identity_paths, *app_paths, organ_dir, mcp_config_path, drafts_path,
        im_config_path, md_dir / "USER.md", md_dir / "MEMORY.md",
        *workspace_run_lock_paths(workspace, resolved_db),
    )
    if conversations is not None:
        review = DeliveryReview(
            conversations,
            learning_scope,
            AcceptanceVerifier(
                workspace,
                protected_paths,
                artifacts_dir=artifacts if desktop_paths else None,
            ),
            StagedDelivery(workspace, protected_paths),
            repairs_enabled=cfg.auto_repair,
            skills_enabled=cfg.frozen.skills_learning_enabled,
            disabled=set(cfg.frozen.phase5_disabled) | (set() if cfg.verifier_enabled else {"semantic"}),
        )
        brain.goals = GoalManager(conversations, llm, learning_scope, review, rates=cfg.model_rates)
        if cfg.frozen.global_delivery_mode != "off":
            brain.delivery = GlobalDelivery(
                conversations,
                learning_scope,
                review.verifier,
                mode=cfg.frozen.global_delivery_mode,
                learning=review.skills_enabled and "learning" not in review.disabled,
            )
            brain.delivery.recover()
        if cfg.frozen.cognition_decisions_enabled:
            brain.goals.decisions = Decisions(
                brain.goals,
                reader=FileObservationReader(review.verifier),
                trial_runner=DockerTrials(workspace),
                advanced=cfg.frozen.phase67_enabled,
            )
    workspace_probe = WorkspaceProbe(
        workspace,
        protected_paths,
        logs=list(cfg.proactive_logs),
        test_reports=list(cfg.proactive_test_reports),
    )
    watchdog = TaskWatchdog(brain.proactive_tasks)
    brain.set_proactive_adapters({
        ObservationSourceKind.WORKSPACE_FS: workspace_probe,
        ObservationSourceKind.LOG_ANOMALY: workspace_probe,
        ObservationSourceKind.WEBHOOK: workspace_probe,
        ObservationSourceKind.TASK_WATCHDOG: watchdog,
    }, im_gateway)
    command_sandbox = build_command_sandbox(cfg.sandbox_backend)
    subagent_runtime = LangGraphSubAgentRuntime(
        workspace_dir=workspace_dir, on_progress=brain.report_task_progress,
        on_tool_action=brain.authorize_tool_action, on_stream=brain.report_task_stream,
        protected_paths=protected_paths, command_sandbox=command_sandbox,
        write_roots=(app_root / "data" / "artifacts", app_root / "data" / "logs") if contains_app else None,
        logs_dir=logs, logical_log_prefix=log_prefix, artifacts_dir=artifacts if desktop_paths else None,
        mcp_registry=mcp_registry, skill_registry=skill_registry, specialist_memory=specialist_memory,
        resolve_model_profile=system_settings.resolve_model_profile, skill_roots=skill_registry.source_roots,
    )
    from .acceptance_wiring import build_acceptance_pipeline
    verifier = review.verifier if conversations is not None else AcceptanceVerifier(
        workspace, protected_paths, artifacts_dir=artifacts if desktop_paths else None,
    )
    brain.acceptance_pipeline = build_acceptance_pipeline(
        workspace, protected_paths=protected_paths, verifier=verifier, command_sandbox=command_sandbox,
        cfg=cfg, logs_dir=logs, artifacts_dir=artifacts if desktop_paths else None,
        resolve_model_profile=system_settings.resolve_model_profile,
    )
    sb = wire_sandbox_and_organs(
        workspace=workspace, app_root=app_root, contains_app=contains_app, logs=logs, artifacts=artifacts,
        log_prefix=log_prefix, desktop_paths=desktop_paths, protected_paths=protected_paths,
        all_db_paths=all_db_paths, cfg=cfg, brain=brain, store=store, organ_records=organ_records,
        telemetry=telemetry, subagent_runtime=subagent_runtime, command_sandbox=command_sandbox, skill_registry=skill_registry,
        specialist_memory=specialist_memory, resolve_model_profile=system_settings.resolve_model_profile,
        acp_runtime=acp_runtime,
    )
    code_runtime, cli_runtimes = sb.code_runtime, sb.cli_runtimes
    for organ in discover_organ_plugins(workspace_dir, runtime=subagent_runtime, runtime_overrides=sb.runtime_overrides):
        brain.register_organ(organ)
    brain.sync_organ_profiles()
    board = store.open_proprioception(state_root if state_root else workspace)

    wire_default_organ_synapses(store)

    def on_organs_changed() -> None:
        brain.refresh_dynamic_organs()
        bus.emit_nowait(NeuralEvent(EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "dynamic_organs", {
            "reason": "dynamic_organs_changed",
        }))

    dynamic_organs = DynamicOrganManager(
        dynamic_store, cli_backends=cli_runtimes, on_change=on_organs_changed,
        auto_spawn=cfg.auto_spawn_organ,
        auto_spawn_cli=cfg.auto_spawn_cli,
        provider_profiles=WorkspaceSystemSettings.provider_profile_ids(),
        on_memory_write=specialist_memory.replace_document,
        check_config_secrets=system_settings.validate_specialist_secrets,
    )
    brain.set_dynamic_organs(dynamic_organs, lambda spec: DynamicOrganAdapter(
        spec, dynamic_store, subagent_runtime, code_runtime, cli=cli_runtimes, on_progress=brain.report_task_progress,
    ))

    peers = UnifiedPeerCollaboration(
        workspace=workspace,
        graph=store,
        bus=bus,
        on_progress=brain.report_task_progress,
        peer_settings=peer_settings,
        protected_paths=protected_paths,
        runtime_dir=desktop_paths.root if desktop_paths else None,
        conversations=conversations,
        default_server_name=f"Human Agent · {workspace.name}",
        memory_engine=memory_engine,
    )
    brain.set_peer_collaboration(peers)

    consolidator = SleepConsolidator(
        store=store, bus=bus, logs_dir=logs, conversations=history,
        organ_distiller=OrganProfileDistiller(organ_records, distill_private=specialist_memory.distill),
        dynamic_organ_sleep=DynamicOrganSleep(
            dynamic_store, zone=nightly_settings.timezone, on_change=on_organs_changed, busy_organs=brain.busy_organ_ids,
        ),
        skill_distiller=skill_evolution,
        context_precompiler=context_precompiler,
        proactive_store=proactive_store,
        memory_engine=memory_engine,
    )

    async def consolidate_at_night() -> bool:
        brain.sync_organ_profiles()
        occurrence = nightly.status()["last_occurrence"]
        report = await consolidator.run_sleep_cycle_async(scheduled_night=occurrence["night"] if occurrence else None)
        if report.success and occurrence and brain.goals and brain.goals.decisions:
            return brain.goals.decisions.consolidate(occurrence["night"], is_idle)
        return report.success

    def is_idle() -> bool:
        return brain.is_idle() and (peers is None or peers.is_idle())

    nightly = NightlyScheduler(
        nightly_settings, db_path=resolved_db, run=consolidate_at_night,
        is_idle=is_idle,
    )
    peer_archive = NightlyScheduler(
        nightly_settings, db_path=resolved_db, run=peers.archive, is_idle=is_idle, job_name="peer_archive",
    ) if (peer_settings is not None or peers.status().get("enabled")) else None

    def nightly_status() -> dict:
        return {**nightly.status(), "peer_archive": peer_archive.status() if peer_archive else None}

    scheduler = HeartbeatScheduler(bus=bus, enabled=brain.observations_enabled)
    scheduler.register(workspace_probe, watchdog, WatchlistClock(proactive_store, brain.reflect_pending_goals))
    dashboard = (
        DashboardServer(
            bus=bus,
            store=store,
            brain=brain,
            consolidator=consolidator,
            scheduler=scheduler,
            host=host,
            port=port,
            workspace_dir=workspace_dir,
            conversations=conversations,
            proprioception=board,
            frontend_dir=app_root / "web" / "dist",
            nightly_status=nightly_status, runtime_settings=runtime_settings, system_settings=system_settings, auth_token=auth_token,
            shutdown=shutdown, app_file_dirs={"app-logs": logs, "app-artifacts": artifacts} if desktop_paths else None,
            mcp_registry=mcp_registry, skill_registry=skill_registry, skill_evolution=skill_evolution,
            user_schedules=user_schedules, memory_markdown=memory_markdown, im_gateway=im_gateway,
            peer_collaboration=peers,
            proactive_webhook=lambda payload: parse_webhook(payload, workspace_probe.reference),
            proactive_webhook_token=cfg.proactive_webhook_token,
            proactive_store=proactive_store,
            logs_dir=logs,
        )
        if enable_dashboard
        else None
    )

    return AssembledSystem(
        bus=bus,
        store=store,
        brain=brain,
        consolidator=consolidator,
        scheduler=scheduler,
        telemetry=telemetry,
        nightly=nightly,
        dashboard=dashboard,
        peers=peers,
        peer_archive=peer_archive,
        mcp_registry=mcp_registry,
        skill_registry=skill_registry,
        skill_evolution=skill_evolution,
        user_schedules=user_schedules,
        memory_markdown=memory_markdown,
        im_gateway=im_gateway,
        shadow_store=shadow_store,
        config=cfg,
    )


async def run_application(
    workspace_dir: Path, cli_only: bool = False, port: int = 8765, db_path: Path | None = None,
) -> None:
    resolved_db = db_path if db_path is not None else workspace_dir / "data" / "brain.db"
    with workspace_run_lock(workspace_dir, resolved_db):
        sys_bundle = assemble_system(
            workspace_dir=workspace_dir, db_path=resolved_db, enable_dashboard=not cli_only,
            echo_logs_to_console=not cli_only, port=port,
        )
        await _run_system(sys_bundle)


@contextmanager
def _stop_on_signals(shutdown: asyncio.Event) -> Iterator[None]:
    loop = asyncio.get_running_loop()
    callbacks = {}
    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name)
        previous = signal.getsignal(signum)
        try:
            loop.add_signal_handler(signum, shutdown.set)
        except NotImplementedError:
            signal.signal(signum, lambda *_: loop.call_soon_threadsafe(shutdown.set))
        callbacks[signum] = previous
    try:
        yield
    finally:
        for signum, previous in callbacks.items():
            with suppress(NotImplementedError):
                loop.remove_signal_handler(signum)
            signal.signal(signum, previous)


async def run_desktop_application() -> None:
    data = DesktopPaths.open()
    token = os.environ.pop("HUMAN_AGENT_AUTH_TOKEN", "")
    if len(token) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in token):
        raise ValueError("桌面服务需要由桌面壳提供 256 位会话令牌。")
    port = int(os.environ.get("HUMAN_AGENT_SERVER_PORT", "0"))
    if not 0 <= port <= 65535:
        raise ValueError("桌面服务端口无效。")

    app_root = Path(__file__).resolve().parents[2]
    installed = Path(os.environ.pop("HUMAN_AGENT_DESKTOP_INSTALL_DIR", str(app_root))).resolve()
    if not app_root.is_relative_to(installed):
        installed = app_root
    settings = RuntimeSettingsStore(data.configuration, SystemKeyring(data.root), installed_app=installed)
    config, api_key, room = settings.active()
    workspace = settings.configured_workspace(config) or data.workspace_during_setup
    mode = config.peer_mode if config.peer_mode != "relay" or room else "disabled"
    local_model = settings.is_local_model(config)
    os.environ.update(
        OPENAI_BASE_URL=config.base_url, OPENAI_MODEL=config.model, OPENAI_API_KEY=api_key or ("ollama" if local_model else ""),
        OPENAI_ROUTER_MODEL="", OPENAI_EMBEDDING_MODEL="", OPENAI_SLEEP_MODEL=config.model,
        HUMAN_AGENT_SANDBOX=config.sandbox, HUMAN_AGENT_SPACE_MODE=mode,
        HUMAN_AGENT_SPACE_RELAY_URL=config.relay_url, HUMAN_AGENT_SPACE_ROOM_CODE=room or "",
        HUMAN_AGENT_ENABLE_CLI_ORGANS="0",
    )
    os.environ.pop("HUMAN_AGENT_SPACE_IDENTITY_PATH", None)
    bundled_tools = app_root / "human_agent" / "bin"
    os.environ["PATH"] = os.pathsep.join([str(bundled_tools), os.environ.get("PATH", "")])
    shutdown = asyncio.Event()
    with workspace_run_lock(workspace, data.brain), _stop_on_signals(shutdown):
        if os.environ.pop("HUMAN_AGENT_DESKTOP_PARENT_PIPE", "") == "1":
            _stop_when_shell_exits(shutdown)
        bundle = assemble_system(
            workspace, db_path=data.brain, port=port, desktop_paths=data,
            runtime_settings=settings, auth_token=token, shutdown=shutdown.set,
        )
        await _run_system(bundle, shutdown=shutdown)


def _stop_when_shell_exits(shutdown: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()

    def watch() -> None:
        # The desktop shell owns the write end of the engine's stdin pipe.
        # Use the raw descriptor so a blocked daemon thread holds no Python IO lock.
        with suppress(OSError):
            while os.read(0, 1):
                pass
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(shutdown.set)

    Thread(target=watch, name="desktop-shell-pipe", daemon=True).start()


async def _run_system(sys_bundle: AssembledSystem, *, shutdown: asyncio.Event | None = None) -> None:
    sys_bundle.bus.start()
    try:
        sys_bundle.brain.recover_proactive()
        interval_sec = sys_bundle.config.proactive_interval_sec if sys_bundle.config is not None else 60
        sys_bundle.scheduler.start(
            enabled=sys_bundle.brain.observations_enabled, interval=interval_sec,
        )
        if sys_bundle.peers is not None:
            await sys_bundle.peers.start()
        sys_bundle.nightly.start()
        if sys_bundle.peer_archive is not None:
            sys_bundle.peer_archive.start()
        if sys_bundle.user_schedules is not None and hasattr(sys_bundle.user_schedules, "start"):
            sys_bundle.user_schedules.start()
        if sys_bundle.im_gateway is not None and hasattr(sys_bundle.im_gateway, "start"):
            sys_bundle.im_gateway.start()
        if sys_bundle.dashboard is None:
            print(f"📋 后台诊断日志实时写入：{sys_bundle.telemetry.text_log_path}")
            await run_cli_loop(sys_bundle.bus)
        else:
            url = await sys_bundle.dashboard.start()
            if sys_bundle.peers is not None and hasattr(sys_bundle.peers, "set_http_endpoint"):
                await sys_bundle.peers.set_http_endpoint(sys_bundle.dashboard._host, sys_bundle.dashboard.bound_port)
            if shutdown is not None:
                print(f"HA_DESKTOP_READY {sys_bundle.dashboard.bound_port}", flush=True)
            else:
                print(f"🧠 Human Agent 实时脑电图看板已启动：{url}")
                print(f"对话工作台：{url}/workspace/")
                print(f"📋 可读排查日志：{sys_bundle.telemetry.text_log_path}")
                print(f"📦 全量事件黑匣子：{sys_bundle.telemetry.jsonl_path}")
                print("   （按 Ctrl+C 停止服务）")
            await (shutdown or asyncio.Event()).wait()
    finally:
        try:
            sys_bundle.scheduler.stop()
            if sys_bundle.dashboard is not None:
                await sys_bundle.dashboard.stop()
            await sys_bundle.nightly.stop(cancel_running=shutdown is not None)
            if sys_bundle.peer_archive is not None:
                await sys_bundle.peer_archive.stop()
            if sys_bundle.user_schedules is not None and hasattr(sys_bundle.user_schedules, "stop"):
                await sys_bundle.user_schedules.stop()
            if sys_bundle.im_gateway is not None and hasattr(sys_bundle.im_gateway, "stop"):
                await sys_bundle.im_gateway.stop()
            if sys_bundle.mcp_registry is not None and hasattr(sys_bundle.mcp_registry, "aclose"):
                await sys_bundle.mcp_registry.aclose()
            if sys_bundle.peers is not None:
                await sys_bundle.peers.stop()
            await sys_bundle.brain.stop()
            await sys_bundle.bus.stop()
            if shutdown is not None:
                sys_bundle.store.checkpoint_wal()
        finally:
            sys_bundle.telemetry.close()
            if sys_bundle.shadow_store is not None:
                sys_bundle.shadow_store.close()
            sys_bundle.store.close()
