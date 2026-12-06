"""Single wiring assembly point: plugs concrete adapters, auto-discovered organs, and optional dashboard into core."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from human_agent.adapters.collaboration import WorkspacePeerService
from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.adapters.peer_space import PeerSpaceSettings
from human_agent.adapters.sleep import OrganProfileDistiller
from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import (
    SQLiteGraphStore,
    seed_starter_brain,
    wire_default_organ_synapses,
)
from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.adapters.subagent_runtime.cli_runner import (
    ClaudeDriver, CliSubAgentRuntime, CodexDriver, NativeCliSandbox, OpenCodeDriver, save_worktree_patch,
)
from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceFiles, execute_workspace_command
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.adapters.telemetry.file_logger import TelemetryLogger
from human_agent.channels.cli import run_cli_loop
from human_agent.channels.scheduler import HeartbeatScheduler, NightlyScheduler, NightlySettings
from human_agent.contracts import EventKind, NeuralEvent, SignalLamp
from human_agent.core.bus import NerveBus
from human_agent.core.orchestration import CerebellumOrchestrator
from human_agent.core.supervisor import SupervisorBrain
from human_agent.dashboard.api import DashboardServer
from human_agent.organs.registry import discover_organ_plugins

from .env_loader import load_dotenv_if_present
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


def assemble_system(
    workspace_dir: Path,
    db_path: str | Path | None = None,
    enable_dashboard: bool = True,
    echo_logs_to_console: bool = False,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> AssembledSystem:
    load_dotenv_if_present(workspace_dir)
    peer_settings = PeerSpaceSettings.from_env()
    nightly_settings = NightlySettings.from_env()
    resolved_db = db_path if db_path is not None else (workspace_dir / "data" / "brain.db")
    store = SQLiteGraphStore(resolved_db)
    seed_starter_brain(store)
    organ_records = store.open_organ_records()
    conversations = store.open_conversations() if enable_dashboard else None

    bus = NerveBus()
    telemetry = TelemetryLogger(logs_dir=workspace_dir / "data" / "logs", echo_console=echo_logs_to_console)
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

    llm = OpenAICompatClient(on_trace=_on_llm_trace, on_delta=_on_llm_delta)
    telemetry.write_banner(f"大脑模型驱动已就绪：{llm.provider_name}")
    brain = SupervisorBrain(bus=bus, store=store, llm=llm, conversations=conversations, organ_records=organ_records)
    app_root = Path(__file__).resolve().parents[2]
    workspace = workspace_dir.resolve()
    contains_app = workspace.is_relative_to(app_root) or app_root.is_relative_to(workspace)
    database_paths = (Path(resolved_db).resolve(),) if str(resolved_db) != ":memory:" else ()
    protected_paths = (*database_paths, *workspace_run_lock_paths(workspace, resolved_db))
    subagent_runtime = LangGraphSubAgentRuntime(
        workspace_dir=workspace_dir, on_progress=brain.report_task_progress,
        on_tool_action=brain.authorize_tool_action, on_stream=brain.report_task_stream,
        protected_paths=protected_paths,
        write_roots=(app_root / "data" / "artifacts", app_root / "data" / "logs") if contains_app else None,
    )

    logs = workspace / "data" / "logs"
    artifacts = workspace / "data" / "artifacts"
    db_sidecars = tuple(Path(f"{path}{suffix}") for path in database_paths for suffix in ("-wal", "-shm", "-journal"))
    worktrees = WorktreeManager(
        workspace, managed_paths=(logs, artifacts, workspace / ".human-agent", *protected_paths, *db_sidecars),
    )
    native_sandbox = NativeCliSandbox()
    cli_runtimes = {}
    for folder, driver in (
        ("codex_hands", CodexDriver()), ("claude_code_hands", ClaudeDriver()), ("opencode_hands", OpenCodeDriver()),
    ):
        cli = CliSubAgentRuntime(
            workspace, logs, driver, worktrees, sandbox=native_sandbox, protected_paths=protected_paths,
            on_progress=brain.report_task_progress, on_tool_action=brain.authorize_tool_action,
            on_artifacts=brain.report_task_artifacts, on_stream=brain.report_task_stream,
        )
        available, detail = cli.availability()
        if not available:
            telemetry.write_banner(detail)
        cli_runtimes[folder] = cli
    for organ in discover_organ_plugins(workspace_dir, runtime=subagent_runtime, runtime_overrides=cli_runtimes):
        brain.register_organ(organ)
    brain.sync_organ_profiles()
    board = store.open_proprioception(workspace)
    board.interrupt_unfinished()
    plan_organs = {"organ_search_eyes"}
    for organ_id, folder in (
        ("organ_codex", "codex_hands"), ("organ_claude_code", "claude_code_hands"), ("organ_opencode", "opencode_hands"),
    ):
        if cli_runtimes[folder].availability()[0]:
            plan_organs.add(organ_id)
    if len(plan_organs) > 1:
        def verify_commit(commit: str, command: str) -> tuple[int | None, str]:
            with worktrees.snapshot_commit(commit) as checkout:
                output, evidence = execute_workspace_command(WorkspaceFiles(checkout), command)
            return evidence["exit_code"], output

        async def verify_worktree(spec, command: str, commit: str) -> tuple[int | None, str]:
            return await asyncio.to_thread(verify_commit, commit, command)

        async def save_patch(task_id, spec, base_ref, commit):
            return await asyncio.to_thread(save_worktree_patch, worktrees, workspace, logs, task_id, spec, base_ref, commit)

        brain.set_orchestration(CerebellumOrchestrator(
            worktrees, board, execute_step=brain.execute_plan_step,
            authorize=brain.authorize_tool_action, on_step=brain.report_plan_step,
            verify=verify_worktree, save_patch=save_patch, organ_ids=plan_organs, organ_records=organ_records,
            on_artifacts=brain.report_task_artifacts,
        ))

    wire_default_organ_synapses(store)

    peers = None
    if peer_settings is not None:
        peers = WorkspacePeerService(
            peer_settings, workspace=workspace, graph=store, bus=bus,
            on_progress=brain.report_task_progress, protected_paths=protected_paths,
        )
        brain.set_peer_collaboration(peers)

    consolidator = SleepConsolidator(
        store=store, bus=bus, logs_dir=workspace_dir / "data" / "logs", organ_distiller=OrganProfileDistiller(organ_records),
    )

    async def consolidate_at_night() -> bool:
        brain.sync_organ_profiles()
        occurrence = nightly.status()["last_occurrence"]
        report = await consolidator.run_sleep_cycle_async(scheduled_night=occurrence["night"] if occurrence else None)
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

    scheduler = HeartbeatScheduler(bus=bus)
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
            frontend_dir=app_root / "web" / "dist",
            nightly_status=nightly_status,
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


async def _run_system(sys_bundle: AssembledSystem) -> None:
    sys_bundle.bus.start()
    try:
        if sys_bundle.peers is not None:
            await sys_bundle.peers.start()
        sys_bundle.nightly.start()
        if sys_bundle.peer_archive is not None:
            sys_bundle.peer_archive.start()
        if sys_bundle.dashboard is None:
            print(f"📋 后台诊断日志实时写入：{sys_bundle.telemetry.text_log_path}")
            await run_cli_loop(sys_bundle.bus)
        else:
            url = await sys_bundle.dashboard.start()
            print(f"🧠 Human Agent 实时脑电图看板已启动：{url}")
            print(f"对话工作台：{url}/workspace/")
            print(f"📋 可读排查日志：{sys_bundle.telemetry.text_log_path}")
            print(f"📦 全量事件黑匣子：{sys_bundle.telemetry.jsonl_path}")
            print("   （按 Ctrl+C 停止服务）")
            await asyncio.Event().wait()
    finally:
        if sys_bundle.dashboard is not None:
            await sys_bundle.dashboard.stop()
        await sys_bundle.nightly.stop()
        if sys_bundle.peer_archive is not None:
            await sys_bundle.peer_archive.stop()
        await sys_bundle.bus.stop()
        await sys_bundle.brain.stop()
        if sys_bundle.peers is not None:
            await sys_bundle.peers.stop()
        sys_bundle.telemetry.close()
        sys_bundle.store.close()
