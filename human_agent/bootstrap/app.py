"""Single wiring assembly point: plugs concrete adapters, auto-discovered organs, and optional dashboard into core."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import signal
from threading import Thread
from contextlib import contextmanager, suppress
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from human_agent.adapters.collaboration import WorkspacePeerService
from human_agent.adapters.credentials import RuntimeSettingsStore, SystemKeyring, WorkspaceSystemSettings
from human_agent.adapters.embedding import LocalEncoder, LocalOnnx
from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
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
from human_agent.contracts import ContextWindowPolicy, EventKind, NeuralEvent, ObservationSourceKind, SignalLamp
from human_agent.ports import (
    CliTicketRuntime, IMGatewayPort, MCPRegistryPort, MemoryMarkdownPort, RuntimeSettingsPort, SkillEvolutionPort,
    SkillRegistryPort, TicketRuntime, UserSchedulePort, WorktreeError,
)
from human_agent.core.bus import NerveBus
from human_agent.core.dynamic_organs import DynamicOrganManager
from human_agent.core.memory import HippocampalMemoryEngine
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

from .env_loader import load_dotenv_if_present
from .paths import DesktopPaths
from .run_lock import workspace_run_lock, workspace_run_lock_paths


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
    peers: WorkspacePeerService | None = None
    peer_archive: NightlyScheduler | None = None
    mcp_registry: MCPRegistryPort | None = None
    skill_registry: SkillRegistryPort | None = None
    skill_evolution: SkillEvolutionPort | None = None
    user_schedules: UserSchedulePort | None = None
    memory_markdown: MemoryMarkdownPort | None = None
    im_gateway: IMGatewayPort | None = None
    shadow_store: SQLiteShadowStore | None = None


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
    peer_settings = PeerSpaceSettings.from_env()
    nightly_settings = NightlySettings.from_env()
    resolved_db = db_path if db_path is not None else (desktop_paths.brain if desktop_paths else workspace_dir / "data" / "brain.db")
    if desktop_paths is not None and Path(resolved_db).is_symlink():
        raise ValueError("桌面版数据库不能是符号链接。")
    workspace = workspace_dir.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    organ_dir = (desktop_paths.root / "organs") if desktop_paths else (workspace / ".human-agent" / "organs")
    logs = desktop_paths.logs if desktop_paths else workspace / "data" / "logs"
    artifacts = desktop_paths.artifacts if desktop_paths else workspace / "data" / "artifacts"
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

    raw_epoch_mode = os.getenv("HUMAN_AGENT_CONTEXT_EPOCH_MODE", "on").strip().lower()
    context_epoch_mode = raw_epoch_mode if raw_epoch_mode in {"on", "shadow", "off"} else "on"
    raw_win = os.getenv("HUMAN_AGENT_MODEL_CONTEXT_WINDOW", "").strip()
    try:
        model_window = max(4000, int(raw_win)) if raw_win else 32000
    except ValueError:
        model_window = 32000
    window_policy = ContextWindowPolicy(model_window=model_window)
    llm = build_llm_client(
        on_trace=_on_llm_trace, on_delta=_on_llm_delta, context_window_policy=window_policy,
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
    embedder = HybridEmbeddingProvider()
    local_encoder = None
    model_path = os.environ.get("HUMAN_AGENT_LOCAL_ENCODER", "").strip()
    if model_path:
        try:
            local_encoder = LocalEncoder(LocalOnnx(Path(model_path).expanduser()))
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Local semantic retrieval unavailable (%s). Check HUMAN_AGENT_LOCAL_ENCODER, tokenizer.json "
                "and the optional semantic dependencies. Continuing with standard retrieval.", type(exc).__name__,
            )
    memory_engine = HippocampalMemoryEngine(
        store=memory_store, embedder=embedder, project_key=workspace.name, semantic_embedder=local_encoder,
    )
    # Desktop workspaces can share one database and have the same basename.
    learning_scope = hashlib.sha256(os.fsencode(workspace)).hexdigest()
    proactive_store = store.open_proactive(project_key=learning_scope)
    shadow_db_path = ":memory:" if str(resolved_db) == ":memory:" else Path(resolved_db).with_name("shadow.db")
    shadow_store = SQLiteShadowStore(shadow_db_path)
    brain = SupervisorBrain(
        bus=bus, store=store, llm=llm, conversations=conversations, organ_records=organ_records,
        memory_engine=memory_engine, project_key=workspace.name, proactive_store=proactive_store, learning_scope=learning_scope,
        fast_review_skip=os.getenv("HUMAN_AGENT_FAST_REVIEW", "1").strip().lower() in {"1", "true", "yes", "on"},
        shadow_store=shadow_store,
        context_epoch_mode=context_epoch_mode,
        context_window_policy=window_policy,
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
        (desktop_paths.root / "mcp_servers.json")
        if desktop_paths is not None
        else (workspace / ".human-agent" / "mcp_servers.json")
    )
    mcp_registry = MCPClientManager(JSONMCPConfigStore(mcp_config_path))
    use_user_skills = (
        include_user_skills
        if include_user_skills is not None
        else (port != 0 and str(resolved_db) != ":memory:" and os.environ.get("HUMAN_AGENT_DISABLE_USER_SKILLS", "0") != "1")
    )
    skill_registry = AgentSkillRegistry.from_workspace(workspace, include_user_home=use_user_skills)
    drafts_path = (desktop_paths.root / "skill_drafts.json") if desktop_paths else (workspace / "data" / "skill_drafts.json")
    skill_evolution = TrajectorySkillDistiller(
        logs_dir=logs,
        draft_store=JSONSkillDraftStore(drafts_path),
        workspace_dir=workspace,
        skill_registry=skill_registry,
        api_key=os.getenv("OPENAI_API_KEY", "").strip() or None,
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        model=(os.getenv("OPENAI_SLEEP_MODEL") or os.getenv("OPENAI_MODEL", "gpt-4o-mini")),
    )
    brain.skill_evolution = skill_evolution
    user_schedules = UserScheduleManager(db_path=resolved_db, bus=bus, conversations=conversations)
    md_dir = desktop_paths.root if desktop_paths is not None else (workspace / ".human-agent")
    dynamic_store = store.open_dynamic_organs(workspace, desktop_root=desktop_paths.root if desktop_paths else None)
    specialist_memory = SpecialistMemory(dynamic_store, memory_engine, md_dir)
    memory_markdown = WorkspaceMemoryMarkdownBridge(
        base_dir=md_dir,
        graph_store=store,
        memory_engine=memory_engine,
        project_key=workspace.name,
    )
    brain.set_user_schedules(user_schedules)
    brain.set_memory_markdown(memory_markdown)
    im_config_path = (desktop_paths.root / "im_channels.json") if desktop_paths is not None else (workspace / ".human-agent" / "im_channels.json")
    im_enabled = os.getenv("HUMAN_AGENT_ENABLE_IM_GATEWAY", "1").strip().lower() not in {"0", "false", "no", "off"}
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
            conversations, learning_scope, AcceptanceVerifier(workspace, protected_paths, artifacts_dir=artifacts if desktop_paths else None,
                enhanced=os.getenv("HUMAN_AGENT_ENHANCED") == "1"),
            StagedDelivery(workspace, protected_paths),
            repairs_enabled=os.environ.get("HUMAN_AGENT_AUTO_REPAIR", "1") != "0",
            skills_enabled=(os.getenv("HUMAN_AGENT_PHASE67", "1") != "0"
                            and os.getenv("HUMAN_AGENT_DECISIONS", "1") != "0"),
            disabled={v.strip() for v in os.getenv("HUMAN_AGENT_PHASE5_DISABLE","").split(",")},
        )
        import json as json_config
        rates = json_config.loads(os.getenv("HUMAN_AGENT_MODEL_RATES") or "{}")
        if not isinstance(rates, dict):
            raise ValueError("请检查 HUMAN_AGENT_MODEL_RATES 的模型单价表。")
        brain.goals = GoalManager(conversations, llm, learning_scope, review, rates=rates)
        mode = os.getenv("HUMAN_AGENT_GLOBAL_DELIVERY", "enforce")
        if mode not in {"off","shadow","enforce"}:
            raise ValueError("请检查 HUMAN_AGENT_GLOBAL_DELIVERY 配置。")
        if mode!="off":
            brain.delivery = GlobalDelivery(conversations,learning_scope,review.verifier,mode=mode,
                learning=review.skills_enabled and "learning" not in review.disabled)
            brain.delivery.recover()
        if os.getenv("HUMAN_AGENT_DECISIONS", "1") != "0":
            brain.goals.decisions = Decisions(
                brain.goals, reader=FileObservationReader(review.verifier),
                trial_runner=DockerTrials(workspace),
                advanced=os.getenv("HUMAN_AGENT_PHASE67", "1") != "0",
            )
    watched_logs = os.environ.get("HUMAN_AGENT_PROACTIVE_LOGS", "logs/application.log").split(",")
    watched_tests = os.environ.get("HUMAN_AGENT_PROACTIVE_TEST_REPORTS", "test-results.json").split(",")
    workspace_probe = WorkspaceProbe(
        workspace, protected_paths, logs=[path.strip() for path in watched_logs],
        test_reports=[path.strip() for path in watched_tests],
    )
    watchdog = TaskWatchdog(brain.proactive_tasks)
    brain.set_proactive_adapters({
        ObservationSourceKind.WORKSPACE_FS: workspace_probe,
        ObservationSourceKind.LOG_ANOMALY: workspace_probe,
        ObservationSourceKind.WEBHOOK: workspace_probe,
        ObservationSourceKind.TASK_WATCHDOG: watchdog,
    }, im_gateway)
    command_sandbox = build_command_sandbox(os.environ.get("HUMAN_AGENT_SANDBOX", "auto"))
    subagent_runtime = LangGraphSubAgentRuntime(
        workspace_dir=workspace_dir, on_progress=brain.report_task_progress,
        on_tool_action=brain.authorize_tool_action, on_stream=brain.report_task_stream,
        protected_paths=protected_paths, command_sandbox=command_sandbox,
        write_roots=(app_root / "data" / "artifacts", app_root / "data" / "logs") if contains_app else None,
        logs_dir=logs, logical_log_prefix=log_prefix, artifacts_dir=artifacts if desktop_paths else None,
        mcp_registry=mcp_registry, skill_registry=skill_registry, specialist_memory=specialist_memory,
        resolve_model_profile=system_settings.resolve_model_profile, skill_roots=skill_registry.source_roots,
    )

    db_sidecars = tuple(Path(f"{path}{suffix}") for path in all_db_paths for suffix in ("-wal", "-shm", "-journal"))
    worktrees = build_worktree_manager(
        workspace, managed_paths=(logs, artifacts, workspace / ".human-agent", *protected_paths, *db_sidecars),
        backend=os.environ.get("HUMAN_AGENT_WORKTREE_BACKEND", "snapshot" if desktop_paths else "auto"),
    )
    async def release_review_checkout(spec) -> None:
        with suppress(OSError, WorktreeError):
            await asyncio.to_thread(worktrees.cleanup_worktree, spec, delete_branch=True)

    brain.set_review_cleanup(release_review_checkout)
    code_runtime = BuiltinCodeRuntime(
        subagent_runtime, worktrees, workspace, logs, authorize=brain.authorize_tool_action,
        on_artifacts=brain.report_task_artifacts, allow_project_writes=not contains_app,
        verify=command_sandbox.execute, logical_log_prefix=log_prefix,
        regression_suite=os.getenv('HUMAN_AGENT_REGRESSION_SUITE','') if os.getenv('HUMAN_AGENT_SANDBOX')=='docker' else '',
        protected_paths=protected_paths, skill_roots=skill_registry.source_roots,
    )
    runtime_overrides: dict[str, TicketRuntime] = {"code_hands": code_runtime}
    cli_runtimes: dict[str, CliTicketRuntime] = {}
    plan_organs = {"organ_search_eyes", "organ_code_hands"}
    default_cli = "0" if desktop_paths or os.environ.get("HUMAN_AGENT_DESKTOP") == "1" else "1"
    if os.environ.get("HUMAN_AGENT_ENABLE_CLI_ORGANS", default_cli) == "1":
        native_sandbox = NativeCliSandbox()
        for organ_id, folder, backend, driver in (
            ("organ_codex", "codex_hands", "codex", CodexDriver()),
            ("organ_claude_code", "claude_code_hands", "claude_code", ClaudeDriver()),
            ("organ_opencode", "opencode_hands", "opencode", OpenCodeDriver()),
        ):
            cli = CliSubAgentRuntime(
                workspace, logs, driver, worktrees, sandbox=native_sandbox,
                protected_paths=(*protected_paths, *skill_registry.source_roots),
                on_progress=brain.report_task_progress, on_tool_action=brain.authorize_tool_action,
                on_artifacts=brain.report_task_artifacts, on_stream=brain.report_task_stream,
                verify=command_sandbox.execute,
                resolve_model_profile=system_settings.resolve_model_profile, specialist_memory=specialist_memory,
                skill_registry=skill_registry,
            )
            available, detail = cli.availability()
            if available:
                plan_organs.add(organ_id)
            else:
                telemetry.write_banner(detail)
            if cli.can_configure():
                cli_runtimes[backend] = cli
            runtime_overrides[folder] = cli
    if acp_runtime is not None and acp_runtime.availability()[0]:
        runtime_overrides["cli_hands"] = acp_runtime
        plan_organs.add("organ_acp")
    for organ in discover_organ_plugins(workspace_dir, runtime=subagent_runtime, runtime_overrides=runtime_overrides):
        brain.register_organ(organ)
    brain.sync_organ_profiles()
    board = store.open_proprioception(desktop_paths.root if desktop_paths else workspace)
    board.interrupt_unfinished()

    def verify_commit(commit: str, command: str) -> tuple[int | None, str]:
        with worktrees.snapshot_commit(commit) as checkout:
            output, evidence = command_sandbox.execute(WorkspaceFiles(checkout), command)
        return evidence["exit_code"], output

    def verify_and_log(spec, command: str, commit: str) -> tuple[int | None, str]:
        code, output = verify_commit(commit, command)
        with (logs / f"{spec.worktree_id}_verification.log").open("a", encoding="utf-8") as stream:
            stream.write(f"revision {commit} · exit {code}\n{output}\n")
        return code, output

    async def verify_worktree(spec, command: str, commit: str) -> tuple[int | None, str]:
        return await asyncio.to_thread(verify_and_log, spec, command, commit)

    async def save_patch(task_id, spec, base_ref, commit):
        return await asyncio.to_thread(
            save_worktree_patch, worktrees, workspace, logs, task_id, spec, base_ref, commit,
            logical_log_prefix=log_prefix,
        )

    brain.set_orchestration(CerebellumOrchestrator(
        worktrees, board, execute_step=brain.execute_plan_step,
        authorize=brain.authorize_tool_action, on_step=brain.report_plan_step,
        verify=verify_worktree, save_patch=save_patch, organ_ids=plan_organs, organ_records=organ_records,
        protected_project=contains_app,
        verifier=brain.delivery.verifier if brain.delivery and brain.delivery.mode=="enforce" else None,
        repairs=os.getenv("HUMAN_AGENT_AUTO_REPAIR","1")!="0",
        on_artifacts=brain.report_task_artifacts,
        on_board=brain.report_board_updated, on_outcomes=brain.record_plan_specialists,
    ))

    wire_default_organ_synapses(store)

    def on_organs_changed() -> None:
        brain.refresh_dynamic_organs()
        bus.emit_nowait(NeuralEvent(EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "dynamic_organs", {
            "reason": "dynamic_organs_changed",
        }))

    dynamic_organs = DynamicOrganManager(
        dynamic_store, cli_backends=cli_runtimes, on_change=on_organs_changed,
        auto_spawn=os.environ.get("HUMAN_AGENT_AUTO_SPAWN_ORGAN", "auto").strip().lower(),
        auto_spawn_cli=os.environ.get("HUMAN_AGENT_AUTO_SPAWN_CLI", "0") == "1",
        provider_profiles=WorkspaceSystemSettings.provider_profile_ids(),
        on_memory_write=specialist_memory.replace_document,
        check_config_secrets=system_settings.validate_specialist_secrets,
    )
    brain.set_dynamic_organs(dynamic_organs, lambda spec: DynamicOrganAdapter(
        spec, dynamic_store, subagent_runtime, code_runtime, cli=cli_runtimes, on_progress=brain.report_task_progress,
    ))

    peers = None
    if peer_settings is not None:
        peers = WorkspacePeerService(
            peer_settings, workspace=workspace, graph=store, bus=bus,
            on_progress=brain.report_task_progress, protected_paths=protected_paths,
            runtime_dir=desktop_paths.root if desktop_paths else None,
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
    )

    async def consolidate_at_night() -> bool:
        brain.sync_organ_profiles()
        occurrence = nightly.status()["last_occurrence"]
        report = await consolidator.run_sleep_cycle_async(scheduled_night=occurrence["night"] if occurrence else None)
        await asyncio.to_thread(memory_engine.consolidate)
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
    ) if peers else None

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
            proactive_webhook=lambda payload: parse_webhook(payload, workspace_probe.reference),
            proactive_webhook_token=os.environ.get("HUMAN_AGENT_PROACTIVE_WEBHOOK_TOKEN", ""),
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
    if not re.fullmatch(r"[a-fA-F0-9]{64}", token):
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
        interval = os.environ.get("HUMAN_AGENT_PROACTIVE_INTERVAL_SEC", "")
        sys_bundle.scheduler.start(
            enabled=sys_bundle.brain.observations_enabled, interval=max(5, int(interval)) if interval.isdecimal() else 60,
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
