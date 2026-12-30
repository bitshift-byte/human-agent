"""Admin, subsystem, memory, settings, proactive, peer, shadow, sleep, and patrol HTTP route handlers."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import subprocess
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from human_agent.contracts import (
    DEFAULT_SESSION_ID,
    EventKind,
    FeedbackVerdict,
    IMChannelConfig,
    MCPServerConfig,
    NeuralEvent,
    ObservationSourceKind,
    ProactiveMode,
    SignalLamp,
    UserScheduleSpec,
    utc_now_iso,
)
from human_agent.core.dynamic_organs import OrganMemoryConflict
from human_agent.core.proactive import ProspectiveTracker
from human_agent.ports import CredentialStoreError

from .http_transport import is_identifier, send_json, serve_sse
from .routes_a2a import handle_peer_admin_routes
from .proactive import workbench
from .specialist_growth import specialist_growth_request
from .traces import handle_trace_routes

if TYPE_CHECKING:
    from .server import DashboardServer

logger = logging.getLogger(__name__)


def environment_summary(server: DashboardServer) -> dict[str, Any]:
    now = time.monotonic()
    if server._env_cache is not None and now - server._env_cache[0] < 5.0:
        return dict(server._env_cache[1])
    workspace = server._workspace_dir
    summary: dict[str, Any] = {
        "workspace_name": workspace.name if workspace else "",
        "workspace_path": str(workspace) if workspace else "",
        "git_branch": None,
        "git_dirty_count": 0,
        "sandbox_mode": os.environ.get("HUMAN_AGENT_SANDBOX", "auto"),
    }
    if server._runtime_settings is not None:
        try:
            rt = server._runtime_settings.load()
            if rt.get("sandbox"):
                summary["sandbox_mode"] = str(rt["sandbox"])
        except Exception as exc:
            logger.debug("Runtime sandbox preference probe skipped (%s)", type(exc).__name__)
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
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Git workspace probe skipped (%s)", type(exc).__name__)
    server._env_cache = (now, summary)
    return dict(summary)


def read_offline_eval_report(server: DashboardServer) -> dict[str, Any] | None:
    if server._logs_dir is None:
        return None
    eval_dir = server._logs_dir / "eval"
    latest_path = eval_dir / "latest.json"
    if latest_path.is_symlink() or not latest_path.is_file():
        return None
    try:
        raw_bytes = latest_path.read_bytes()
        if len(raw_bytes) > 512 * 1024:
            return None
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        history_count = sum(
            1 for p in eval_dir.glob("eval_*.json") if p.is_file() and not p.is_symlink()
        )
    except OSError:
        history_count = 0
    cases = payload.get("cases")
    return {
        "mode": str(payload.get("mode") or "offline"),
        "generated_at": str(payload.get("generated_at") or ""),
        "total": int(payload.get("total") or 0),
        "passed": int(payload.get("passed") or 0),
        "pass_rate": float(payload.get("pass_rate") or 0.0),
        "p50_latency_ms": float(payload.get("p50_latency_ms") or 0.0),
        "p95_latency_ms": float(payload.get("p95_latency_ms") or 0.0),
        "max_context_assembly_ms": float(payload.get("max_context_assembly_ms") or 0.0),
        "cases": cases if isinstance(cases, list) else [],
        "history_count": history_count,
    }


async def handle_admin_routes(
    server: DashboardServer,
    writer: asyncio.StreamWriter,
    method: str,
    path: str,
    query: dict[str, list[str]],
    headers: dict[str, str],
    data: dict[str, Any],
) -> bool:
    """Handle admin, subsystem, memory, settings, state, events, shadow, sleep, and patrol routes."""
    if path == "/api/proactive/webhook":
        if server._proactive_webhook is None or not server._proactive_webhook_token:
            await send_json(writer, 404, {"error": "观察 Webhook 尚未配置。"})
        elif method != "POST":
            await send_json(writer, 405, {"error": "请用 POST 提交观察。"})
        elif not hmac.compare_digest(
            headers.get("x-ha-observation-token", "").encode(), server._proactive_webhook_token,
        ):
            await send_json(writer, 403, {"error": "观察 Webhook 凭据无效。"})
        else:
            try:
                observation = server._proactive_webhook(data)
                server._scheduler.publish_observation(observation)
            except ValueError as exc:
                await send_json(writer, 400, {"error": str(exc)})
            except asyncio.QueueFull:
                await send_json(writer, 503, {"error": "观察队列繁忙，请稍后重试。"})
            else:
                await send_json(writer, 202, {"observation_id": observation.observation_id})
        return True

    if await handle_trace_routes(server, writer, method, path, query):
        return True

    if path == "/api/organs/growth":
        code, result = specialist_growth_request(server._brain, method, data)
        await send_json(writer, code, result)
        return True

    if path == "/api/learning":
        await _learning_request(server, writer, method, query, data)
        return True

    if path == "/api/feedback":
        await _feedback_request(server, writer, method, data)
        return True

    if path == "/api/proactive" or path.startswith("/api/proactive/"):
        await _proactive_request(server, writer, method, path, query, data)
        return True

    if server._runtime_settings is not None and path == "/api/settings/runtime":
        await _settings_request(writer, method, data, server._runtime_settings, "无法保存本机应用设置。")
        return True

    if server._system_settings is not None and path == "/api/settings/system":
        await _settings_request(writer, method, data, server._system_settings, "无法保存工作区系统设置。")
        return True

    if server._system_settings is not None and path == "/api/settings/test-connection":
        if method != "POST":
            await send_json(writer, 405, {"error": "不支持此测试请求。"})
            return True
        try:
            result = await server._system_settings.test_connection(data)
        except ValueError as exc:
            await send_json(writer, 400, {"error": str(exc)})
        else:
            await send_json(writer, 200, result)
        return True

    if server._auth_token is not None and method == "GET" and path == "/api/system/notifications":
        holds = server._brain.get_status_snapshot()["held_approvals"]
        await send_json(writer, 200, {"approvals": [
            {field: hold.get(field) for field in ("task_id", "session_id", "organ_name")}
            for hold in holds
        ]})
        return True

    if server._shutdown is not None and method == "POST" and path == "/api/system/shutdown":
        await send_json(writer, 200, {"ok": True})
        server._shutdown()
        return True

    if method == "GET" and path == "/api/events":
        await serve_sse(server, writer)
        return True

    if method == "GET" and path == "/api/state":
        raw_sid = query.get("session_id", [None])[0]
        if raw_sid is not None and raw_sid != "" and not is_identifier(raw_sid):
            await send_json(writer, 400, {"error": "无效的会话编号"})
            return True
        await send_json(writer, 200, server.build_full_state(raw_sid or None))
        return True

    if method == "GET" and path == "/api/approval-mode":
        await send_json(writer, 200, {"mode": server._brain.approval_mode.value})
        return True

    if method == "POST" and path == "/api/approval-mode":
        raw_mode = data.get("mode") if isinstance(data, dict) else None
        try:
            updated = server._brain.set_approval_mode(raw_mode)
        except ValueError:
            await send_json(writer, 400, {"error": "无效的审批粒度，支持：untrusted、on-request、workspace-auto、never。"})
            return True
        server._broadcast("state", {"approval_mode": updated.value})
        await send_json(writer, 200, {"ok": True, "mode": updated.value})
        return True

    if method == "GET" and path == "/api/shadow":
        await send_json(writer, 200, server._brain.get_shadow_snapshot())
        return True

    if method == "POST" and path == "/api/shadow/purge":
        session_id = data.get("session_id") if isinstance(data, dict) else None
        root_task_id = data.get("root_task_id") if isinstance(data, dict) else None
        if session_id is not None and not isinstance(session_id, str):
            await send_json(writer, 400, {"error": "session_id 须为字符串。"})
            return True
        if root_task_id is not None and not isinstance(root_task_id, str):
            await send_json(writer, 400, {"error": "root_task_id 须为字符串。"})
            return True
        removed = server._brain.purge_shadow_observations(
            session_id=session_id or None,
            root_task_id=root_task_id or None,
        )
        await send_json(
            writer, 200,
            {"ok": True, "removed": removed, "remaining": server._brain.get_shadow_snapshot()["count"]},
        )
        return True

    if path == "/api/organs" or path.startswith("/api/organs/"):
        await _organ_request(server, writer, method, path, data)
        return True

    if path == "/api/mcp/servers" or path.startswith("/api/mcp/servers/"):
        await _mcp_request(server, writer, method, path, data)
        return True

    if path == "/api/skills" or path.startswith("/api/skills/"):
        await _skill_request(server, writer, method, path, data)
        return True

    if path == "/api/skill-drafts" or path.startswith("/api/skill-drafts/"):
        await _skill_draft_request(server, writer, method, path, query, data)
        return True

    if path == "/api/schedules" or path.startswith("/api/schedules/"):
        await _schedule_request(server, writer, method, path, data)
        return True

    if path == "/api/memory/markdown" or path == "/api/memory/markdown/export":
        await _memory_markdown_request(server, writer, method, path, query, data)
        return True

    if path.startswith("/api/im/"):
        await _im_request(server, writer, method, path, headers, data)
        return True

    if await handle_peer_admin_routes(server, writer, method, path, query, data):
        return True

    if path == "/api/collab/plans" or path.startswith("/api/collab/plans/"):
        await _collab_request(server, writer, method, path, query)
        return True

    if path.startswith("/api/memory/"):
        return await _memory_api_request(server, writer, method, path, query, data)

    if method == "POST" and path == "/api/sleep":
        try:
            report = await server._consolidator.run_sleep_cycle_async()
        except OSError:
            logger.exception("Could not persist the sleep checkpoint")
            await send_json(writer, 503, {"error": "这次未能保存复盘进度。请稍后重试。"})
            return True
        await send_json(writer, 200, {"ok": True, "report": report.to_dict()})
        return True

    if method == "POST" and path == "/api/dnd":
        enabled = bool(data.get("enabled", False))
        flushed = server._brain.set_focus_dnd_mode(enabled)
        await send_json(writer, 200, {"ok": True, "focus_dnd_mode": enabled, "flushed": flushed})
        return True

    if method == "POST" and path == "/api/patrol":
        if data.get("anomaly"):
            server._scheduler.trigger_webhook_alarm("线上接口门铃监控", "支付网关延迟飙升至 4800ms！")
        else:
            server._scheduler.trigger_routine_patrol("每小时静默健康巡检")
        server._broadcast("proactive", {})
        await send_json(writer, 200, {"ok": True})
        return True

    return False


async def _settings_request(
    writer: asyncio.StreamWriter, method: str, data: dict[str, Any], store: Any, os_error_msg: str,
) -> None:
    try:
        if method == "GET":
            fields = await asyncio.to_thread(store.read_public)
        elif method == "POST":
            fields = await asyncio.to_thread(store.save, data)
        else:
            await send_json(writer, 405, {"error": "不支持此设置请求。"})
            return
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})
    except CredentialStoreError as exc:
        await send_json(writer, 503, {"error": str(exc)})
    except OSError:
        await send_json(writer, 503, {"error": os_error_msg})
    else:
        await send_json(writer, 200, fields)


async def _collab_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str, query: dict[str, list[str]],
) -> None:
    if method == "GET" and path == "/api/collab/plans":
        if server._proprioception is None:
            await send_json(writer, 200, {"plans": []})
            return
        raw_session = query.get("session_id", [None])[0]
        if raw_session is not None and raw_session != "" and not is_identifier(raw_session):
            await send_json(writer, 400, {"error": "无效的会话编号"})
            return
        raw_limit = query.get("limit", ["20"])[0]
        if not (1 <= len(raw_limit) <= 3 and raw_limit.isascii() and raw_limit.isdecimal()):
            await send_json(writer, 400, {"error": "无效的数量限制"})
            return
        plans = server._proprioception.list_plans(session_id=raw_session or None, limit=int(raw_limit))
        await send_json(writer, 200, {"plans": [item.to_dict() for item in plans]})
        return
    if method == "GET" and path.startswith("/api/collab/plans/"):
        plan_id = unquote(path.removeprefix("/api/collab/plans/"))
        if not is_identifier(plan_id):
            await send_json(writer, 400, {"error": "无效的编排编号"})
            return
        if server._proprioception is None:
            await send_json(writer, 404, {"error": "找不到编排看板"})
            return
        snapshot = server._proprioception.get_board_snapshot(plan_id)
        if snapshot is None:
            await send_json(writer, 404, {"error": "找不到编排看板"})
        else:
            await send_json(writer, 200, {"board": snapshot.to_dict()})
        return
    await send_json(writer, 404, {"error": "not found"})


async def _memory_api_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> bool:
    if method == "GET" and path == "/api/memory/context":
        session_id = query.get("session_id", [DEFAULT_SESSION_ID])[0] or DEFAULT_SESSION_ID
        if not is_identifier(session_id):
            await send_json(writer, 400, {"error": "无效的会话编号"})
            return True
        ctx = server._brain.get_latest_memory_context(session_id)
        await send_json(writer, 200, {"memory_context": ctx})
        return True
    if method == "PATCH" and path.startswith("/api/memory/topics/") and path.endswith("/state"):
        topic_id = path.removeprefix("/api/memory/topics/").removesuffix("/state")
        engine = server._brain.memory_engine
        if engine is None:
            await send_json(writer, 503, {"error": "记忆引擎未启用"})
            return True
        if not topic_id or len(topic_id) > 80:
            await send_json(writer, 400, {"error": "无效的话题编号"})
            return True
        updated = engine.update_working_state(
            topic_id,
            goal=data.get("goal") if isinstance(data.get("goal"), str) else None,
            constraints=data.get("constraints") if isinstance(data.get("constraints"), list) else None,
            decisions=data.get("decisions") if isinstance(data.get("decisions"), list) else None,
            rejected_options=data.get("rejected_options") if isinstance(data.get("rejected_options"), list) else None,
            key_artifacts=data.get("key_artifacts") if isinstance(data.get("key_artifacts"), list) else None,
        )
        if updated is None:
            await send_json(writer, 404, {"error": "找不到话题记忆卡"})
        else:
            await send_json(writer, 200, {"working_state": updated.to_dict()})
        return True
    if method == "GET" and path.startswith("/api/memory/episodes/"):
        episode_id = path.removeprefix("/api/memory/episodes/")
        engine = server._brain.memory_engine
        if engine is None:
            await send_json(writer, 503, {"error": "记忆引擎未启用"})
            return True
        ep = engine.fetch_episode(episode_id)
        if ep is None:
            await send_json(writer, 404, {"error": "找不到对应的历史情景记录"})
        else:
            await send_json(writer, 200, {"episode": ep.to_dict()})
        return True
    if method == "POST" and path.startswith("/api/memory/episodes/") and path.endswith("/exclude"):
        episode_id = path.removeprefix("/api/memory/episodes/").removesuffix("/exclude")
        topic_id = str(data.get("topic_id") or "")
        engine = server._brain.memory_engine
        if engine is None or not topic_id:
            await send_json(writer, 400, {"error": "缺少话题编号或记忆引擎未启用"})
            return True
        updated = engine.exclude_episode(topic_id, episode_id)
        if updated is None:
            await send_json(writer, 404, {"error": "找不到话题记忆卡"})
        else:
            await send_json(writer, 200, {"working_state": updated.to_dict()})
        return True
    if method == "GET" and path == "/api/memory/facts":
        engine = server._brain.memory_engine
        if engine is None:
            await send_json(writer, 200, {"facts": []})
            return True
        include_hist = query.get("include_historical", ["0"])[0] == "1"
        facts = [f.to_dict() for f in engine.query_facts(include_historical=include_hist, limit=60)]
        await send_json(writer, 200, {"facts": facts})
        return True
    if method == "GET" and path == "/api/memory/graph":
        engine = server._brain.memory_engine
        if engine is None:
            await send_json(writer, 200, {"stats": {}, "nodes": [], "edges": []})
            return True
        include_expired = query.get("include_expired", ["0"])[0] == "1"
        nodes = [n.to_dict() for n in engine.store.list_unified_nodes(include_expired=include_expired, limit=160)]
        edges = [e.to_dict() for e in engine.store.list_unified_edges(include_expired=include_expired, limit=240)]
        await send_json(writer, 200, {
            "stats": engine.unified_graph_stats(),
            "nodes": nodes,
            "edges": edges,
        })
        return True
    return False


async def _organ_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
) -> None:
    manager = server._brain.dynamic_organs
    if manager is None:
        await send_json(writer, 404, {"error": "专员管理当前不可用。"})
        return
    parts = path.split("/")[3:]
    status = 200
    try:
        if not parts and method == "GET":
            result = {"organs": server._brain.list_managed_organs()}
        elif parts == ["options"] and method == "GET":
            providers = server._system_settings.read_public().get("providers", []) if server._system_settings else []
            result = {
                "skills": [
                    {"skill_id": item.skill_id, "name": item.name, "description": item.description}
                    for item in server._skill_registry.list_skills()
                ] if server._skill_registry else [],
                "mcp_servers": [
                    {
                        "server_id": item.server_id, "display_name": item.display_name, "enabled": item.enabled,
                        "tools": [
                            {"name": tool.name, "description": tool.description, "read_only": tool.read_only}
                            for tool in item.tools
                        ],
                    }
                    for item in server._mcp_registry.list_statuses()
                ] if server._mcp_registry else [],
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
                if revision is not None and (
                    not isinstance(revision, str)
                    or len(revision) != 64
                    or any(ch not in "0123456789abcdef" for ch in revision)
                ):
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
    await send_json(writer, status, result)


async def _mcp_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
) -> None:
    registry = server._mcp_registry
    if registry is None:
        await send_json(writer, 404, {"error": "MCP 工具服务管理当前不可用。"})
        return
    parts = [unquote(part) for part in path.split("/")[4:] if part]
    try:
        if not parts and method == "GET":
            await send_json(writer, 200, {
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
            await send_json(writer, 201, {
                "server": saved.to_dict(mask_secrets=True),
                "statuses": [st.to_dict() for st in registry.list_statuses()],
            })
            return
        if len(parts) == 1 and method == "DELETE":
            if not registry.delete_server(parts[0]):
                await send_json(writer, 404, {"error": "找不到指定的 MCP 服务。"})
            else:
                await send_json(writer, 200, {"ok": True})
            return
        if len(parts) == 2 and parts[1] == "refresh" and method == "POST":
            status = await registry.refresh_server(parts[0])
            await send_json(writer, 200, {"status": status.to_dict()})
            return
        await send_json(writer, 405, {"error": "此 MCP 接口不支持该请求方法。"})
    except KeyError:
        await send_json(writer, 404, {"error": "找不到指定的 MCP 服务。"})
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})


async def _skill_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
) -> None:
    registry = server._skill_registry
    if registry is None:
        await send_json(writer, 404, {"error": "外部技能管理当前不可用。"})
        return
    parts = [unquote(part) for part in path.split("/")[3:] if part]
    try:
        if not parts and method == "GET":
            await send_json(writer, 200, {"skills": [item.to_dict() for item in registry.list_skills()]})
            return
        if len(parts) == 1 and method == "GET":
            doc = registry.read_skill(parts[0])
            if doc is None:
                await send_json(writer, 404, {"error": "找不到指定的外部技能。"})
            else:
                await send_json(writer, 200, {"skill": doc.to_dict()})
            return
        if len(parts) == 2 and parts[1] == "import" and method == "POST":
            manager = server._brain.dynamic_organs
            if manager is None:
                await send_json(writer, 404, {"error": "专员管理当前不可用。"})
                return
            profile = str(data.get("capability_profile") or "research_readonly").strip()
            proposal = registry.import_to_organ_proposal(parts[0], capability_profile=profile)
            spec = manager.create_manual(proposal)
            await send_json(writer, 201, {"organ": spec.to_dict()})
            return
        await send_json(writer, 405, {"error": "此外部技能接口不支持该请求方法。"})
    except KeyError:
        await send_json(writer, 404, {"error": "找不到指定的外部技能。"})
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})


async def _skill_draft_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> None:
    evolution = server._skill_evolution
    if evolution is None:
        await send_json(writer, 404, {"error": "技能自学习复盘队列当前不可用。"})
        return
    parts = [unquote(part) for part in path.split("/")[3:] if part]
    try:
        if not parts and method == "GET":
            raw_status = (query.get("status", [""])[0] or "").strip()
            if raw_status and raw_status not in ("pending", "approved", "rejected"):
                await send_json(writer, 400, {"error": "无效的草案状态筛选参数。"})
                return
            drafts = evolution.list_drafts(status=raw_status or None)  # type: ignore[arg-type]
            await send_json(writer, 200, {"drafts": [d.to_dict() for d in drafts]})
            return
        if len(parts) == 2 and parts[1] == "approve" and method == "POST":
            note = str(data.get("note") or "").strip()[:300] or None
            draft = evolution.approve_draft(parts[0], note=note)
            payload: dict[str, Any] = {"draft": draft.to_dict()}
            if data.get("import_as_organ") is True and server._skill_registry is not None and server._brain.dynamic_organs is not None:
                profile = str(data.get("capability_profile") or "research_readonly").strip()
                proposal = server._skill_registry.import_to_organ_proposal(draft.skill_id, capability_profile=profile)
                spec = server._brain.dynamic_organs.create_manual(proposal)
                payload["organ"] = spec.to_dict()
            await send_json(writer, 200, payload)
            return
        if len(parts) == 2 and parts[1] == "reject" and method == "POST":
            note = str(data.get("note") or "").strip()[:300] or None
            draft = evolution.reject_draft(parts[0], note=note)
            await send_json(writer, 200, {"draft": draft.to_dict()})
            return
        await send_json(writer, 405, {"error": "此技能草案接口不支持该请求方法。"})
    except KeyError:
        await send_json(writer, 404, {"error": "找不到指定的技能草案。"})
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})


async def _schedule_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str, data: dict[str, Any],
) -> None:
    mgr = server._user_schedules
    if mgr is None:
        await send_json(writer, 404, {"error": "用户定时任务当前不可用。"})
        return
    parts = [unquote(part) for part in path.split("/")[3:] if part]
    try:
        if not parts and method == "GET":
            await send_json(writer, 200, {"schedules": [item.to_dict() for item in mgr.list_schedules()]})
            return
        if not parts and method == "POST":
            saved = mgr.upsert_schedule(UserScheduleSpec.from_dict(data))
            await send_json(writer, 201, {"schedule": saved.to_dict()})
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
            await send_json(writer, 200, {"schedule": saved.to_dict()})
            return
        if len(parts) == 1 and method == "DELETE":
            if not mgr.delete_schedule(parts[0]):
                await send_json(writer, 404, {"error": "找不到指定的定时任务。"})
            else:
                await send_json(writer, 200, {"ok": True})
            return
        if len(parts) == 2 and parts[1] == "trigger" and method == "POST":
            ran = await mgr.trigger_now(parts[0])
            await send_json(writer, 200, {"schedule": ran.to_dict()})
            return
        await send_json(writer, 405, {"error": "此定时任务接口不支持该请求方法。"})
    except KeyError:
        await send_json(writer, 404, {"error": "找不到指定的定时任务。"})
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})


async def _memory_markdown_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> None:
    bridge = server._memory_markdown
    if bridge is None:
        await send_json(writer, 404, {"error": "记忆 Markdown 视图当前不可用。"})
        return
    try:
        if path == "/api/memory/markdown/export" and method == "POST":
            kind_raw = str(data.get("kind") or "memory").strip().lower()
            if kind_raw not in ("user", "memory"):
                await send_json(writer, 400, {"error": "kind 必须是 user 或 memory。"})
                return
            res = bridge.export_from_memory(kind_raw)  # type: ignore[arg-type]
            doc = bridge.read_document(kind_raw)  # type: ignore[arg-type]
            await send_json(writer, 200, {"result": res.to_dict(), "document": doc.to_dict()})
            return
        if method == "GET":
            kind_raw = str(query.get("kind", ["user"])[0] or "user").strip().lower()
            if kind_raw not in ("user", "memory"):
                await send_json(writer, 400, {"error": "kind 必须是 user 或 memory。"})
                return
            doc = bridge.read_document(kind_raw)  # type: ignore[arg-type]
            await send_json(writer, 200, {"document": doc.to_dict()})
            return
        if method in {"PUT", "POST"}:
            kind_raw = str(data.get("kind") or "user").strip().lower()
            if kind_raw not in ("user", "memory"):
                await send_json(writer, 400, {"error": "kind 必须是 user 或 memory。"})
                return
            content = data.get("content")
            if not isinstance(content, str):
                await send_json(writer, 400, {"error": "请提供 content 字符串。"})
                return
            res = bridge.write_and_sync(kind_raw, content)  # type: ignore[arg-type]
            if kind_raw == "memory":
                server._brain.propagate_invalidation(reason="memory_markdown_updated")
            doc = bridge.read_document(kind_raw)  # type: ignore[arg-type]
            await send_json(writer, 200, {"result": res.to_dict(), "document": doc.to_dict()})
            return
        await send_json(writer, 405, {"error": "此记忆文件接口不支持该请求方法。"})
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})


async def _im_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str,
    headers: dict[str, str], data: dict[str, Any],
) -> None:
    gateway = server._im_gateway
    if gateway is None:
        await send_json(writer, 404, {"error": "IM 网关当前不可用。"})
        return
    parts = [unquote(part) for part in path.split("/")[3:] if part]
    try:
        if parts and parts[0] == "webhook":
            if len(parts) != 2 or method != "POST":
                await send_json(writer, 404, {"error": "Webhook 路径或方法无效。"})
                return
            code, resp_payload = await gateway.handle_webhook(parts[1], headers, data)
            await send_json(writer, code, resp_payload)
            return
        if parts == ["channels"] and method == "GET":
            await send_json(writer, 200, {"channels": gateway.list_channels(mask_secrets=True)})
            return
        if parts == ["channels"] and method == "POST":
            saved = gateway.upsert_channel(IMChannelConfig.from_dict(data))
            await send_json(writer, 201, {"channel": saved.to_dict(mask_secrets=True)})
            return
        if len(parts) == 2 and parts[0] == "channels" and method == "DELETE":
            if not gateway.delete_channel(parts[1]):
                await send_json(writer, 404, {"error": "找不到指定的 IM 渠道。"})
            else:
                await send_json(writer, 200, {"ok": True})
            return
        if len(parts) == 3 and parts[0] == "channels" and parts[2] == "test" and method == "POST":
            text = str(data.get("text") or "Human Agent 网关连通性测试消息。").strip()
            ok = await gateway.send_message(parts[1], text)
            await send_json(writer, 200, {"ok": ok})
            return
        await send_json(writer, 405, {"error": "此 IM 网关接口不支持该请求方法。"})
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})


async def _learning_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> None:
    session, request, root = (query.get(key, [""])[0] for key in ("session_id", "request_id", "task_id"))
    if not all(is_identifier(value) for value in (session, request, root)):
        await send_json(writer, 400, {"error": "需要有效的会话、消息和任务编号。"})
        return
    turn = server._history.get_turn(session, request) if server._history else None
    task = next((task for task in turn.tasks if task.task_id == root), None) if turn else None
    if not task:
        await send_json(writer, 404, {"error": "当前会话中找不到这项任务。"})
        return
    manager = server._brain.goals
    reports = bool(
        manager and manager.review and "learning" not in manager.review.disabled
        and task.acceptance and task.acceptance.get("metric") == "销售额"
        and task.acceptance.get("artifact_digest") and "月报" in turn.user_text
    )
    if method == "POST" and "action" in data:
        if not reports or task.status != "completed":
            await send_json(writer, 409, {"error": "请从已核验的月报中选择原始版本。"})
            return
        try:
            if data["action"] == "compare":
                data = {**data, **manager.review.compare_edit(task.acceptance)}
            server._history.learn_report(manager.project, session, root, data)
        except ValueError as exc:
            await send_json(writer, 409, {"error": str(exc)})
            return
    elif method == "POST":
        habit = data.get("habit_id")
        outcome = data.get("outcome")
        if not isinstance(habit, str) or not 0 < len(habit) <= 512 or outcome not in ("accepted", "corrected"):
            await send_json(writer, 400, {"error": "请指定实际采用的规则和反馈。"})
            return
        if task.status != "completed" or not server._brain.review_habit(root, habit, outcome):
            await send_json(writer, 409, {"error": "该规则已反馈、已失效或不适用于这项任务。"})
            return
    elif method != "GET":
        await send_json(writer, 405, {"error": "不支持此请求方法。"})
        return
    habits = server._brain.task_experience(root)
    await send_json(writer, 200, {
        "habits": habits, "routing": task.routing,
        "report": server._history.report_experience(manager.project, session) if reports else None,
        "acceptance": task.acceptance, "skill_match": task.skill_match,
    })


async def _feedback_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, data: dict[str, Any],
) -> None:
    if method != "POST":
        await send_json(writer, 405, {"error": "请用 POST 提交反馈。"})
        return
    session_id = data.get("session_id")
    request_id = data.get("request_id")
    task_id = data.get("task_id")
    polarity = data.get("polarity")
    habit_id = data.get("habit_id")
    note = data.get("note")
    if not is_identifier(session_id) or not is_identifier(request_id):
        await send_json(writer, 400, {"error": "需要有效的会话和消息编号。"})
        return
    if task_id is not None and not is_identifier(task_id):
        await send_json(writer, 400, {"error": "无效的任务编号。"})
        return
    if polarity not in ("positive", "negative"):
        await send_json(writer, 400, {"error": "polarity 必须是 positive 或 negative。"})
        return
    if habit_id is not None and (not isinstance(habit_id, str) or not 0 < len(habit_id) <= 512):
        await send_json(writer, 400, {"error": "无效的规则编号。"})
        return
    if note is not None and not isinstance(note, str):
        await send_json(writer, 400, {"error": "note 须为字符串。"})
        return
    turn = server._history.get_turn(session_id, request_id) if server._history else None
    if turn is None:
        await send_json(writer, 404, {"error": "找不到对应的对话轮次。"})
        return
    if task_id is not None:
        targets = [task for task in turn.tasks if task.task_id == task_id]
        if not targets:
            await send_json(writer, 404, {"error": "当前轮次中找不到这项任务。"})
            return
    else:
        targets = [task for task in turn.tasks if task.status == "completed"]
    outcome = "accepted" if polarity == "positive" else "corrected"
    updated_habits: list[dict[str, str]] = []
    skipped_habits: list[dict[str, str]] = []
    for task in targets:
        if task.status != "completed":
            skipped_habits.append({"task_id": task.task_id, "reason": "task_not_completed"})
            continue
        for row in server._brain.task_experience(task.task_id):
            hid = str(row.get("habit_id") or "")
            if not hid or (habit_id is not None and hid != habit_id):
                continue
            if not row.get("reviewable"):
                skipped_habits.append({"task_id": task.task_id, "habit_id": hid, "reason": "not_reviewable"})
                continue
            if server._brain.review_habit(task.task_id, hid, outcome):
                updated_habits.append({"task_id": task.task_id, "habit_id": hid})
            else:
                skipped_habits.append({"task_id": task.task_id, "habit_id": hid, "reason": "conflict"})
    has_note = bool(note and note.strip())
    server._bus.emit_nowait(NeuralEvent(
        EventKind.SYNAPSE_UPDATED,
        SignalLamp.GREEN if polarity == "positive" else SignalLamp.YELLOW,
        "user_feedback",
        {
            "reason": "user_feedback",
            "session_id": session_id,
            "request_id": request_id,
            "task_id": task_id or "",
            "polarity": polarity,
            "outcome": outcome,
            "updated_count": len(updated_habits),
            "has_note": has_note,
        },
    ))
    await send_json(writer, 200, {
        "ok": True,
        "polarity": polarity,
        "outcome": outcome,
        "task_ids": [t.task_id for t in targets],
        "updated_habits": updated_habits,
        "skipped_habits": skipped_habits,
    })


async def _proactive_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> None:
    store = server._proactive_store
    if store is None:
        await send_json(writer, 404, {"error": "自主感知当前不可用。"})
        return
    session = query.get("session_id", [""])[0] or None
    if session is not None and (not is_identifier(session) or server._history is None or not server._history.get_session(session)):
        await send_json(writer, 404, {"error": "找不到指定会话。"})
        return
    try:
        if method == "GET" and path == "/api/proactive":
            await send_json(writer, 200, workbench(
                store, server._brain, session, details=query.get("detail") != ["0"],
                zone=query.get("tz", ["Asia/Shanghai"])[0],
                sensors=server._scheduler.status(),
                webhook={
                    "endpoint": "/api/proactive/webhook",
                    "token_configured": bool(server._proactive_webhook_token),
                },
            ))
            return
        if method == "POST" and path == "/api/proactive/mode":
            server._brain.set_proactive_mode(ProactiveMode(data.get("mode")))
            result = {"ok": True, "mode": store.mode()}
        elif method == "POST" and path == "/api/proactive/feedback":
            identifier = data.get("observation_id")
            row = store.observation(identifier) if is_identifier(identifier) else None
            if row is None or row["session_id"] not in (None, session):
                await send_json(writer, 404, {"error": "找不到这条提醒。"})
                return
            attention = store.apply_feedback(identifier, FeedbackVerdict(data.get("verdict")), time.time())
            server._brain.refresh_proactive_eligibility()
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
            if (
                not isinstance(title, str) or not isinstance(condition, str) or not isinstance(cues, list)
                or not all(isinstance(cue, str) for cue in cues) or type(hours) is not int
            ):
                raise ValueError("请填写挂心事项、触发线索和关注条件。")
            item = ProspectiveTracker().create(
                title, cues, condition, session_id=None if data.get("workspace") is True else session, hours=hours,
            )
            if not store.add_intention(item, utc_now_iso()):
                await send_json(writer, 409, {"error": "挂心清单已达 30 条，请先移除一条。"})
                return
            result = {"ok": True}
        elif method == "DELETE" and path.startswith("/api/proactive/watchlist/"):
            identifier = path.rsplit("/", 1)[-1]
            if not any(item.intention_id == identifier for item in store.list_intentions(session)):
                await send_json(writer, 404, {"error": "找不到这条挂心事项。"})
                return
            result = {"ok": store.delete_intention(identifier)}
        else:
            await send_json(writer, 405, {"error": "自主感知接口不支持此请求。"})
            return
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})
        return
    server._broadcast("proactive", {})
    await send_json(writer, 200, result)
