"""Goal, decision preview, skill-growth, and evaluation HTTP route handlers."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from human_agent.contracts import LongTermGoal
from human_agent.core.cognition import DecisionError
from human_agent.core.goals import GoalConflict

from .evaluation import growth_metrics
from .http_transport import is_identifier, send_json
from .skill_growth import skill_growth_request

if TYPE_CHECKING:
    from .server import DashboardServer

logger = logging.getLogger(__name__)


def dispatch_goal(server: DashboardServer, goal: LongTermGoal) -> None:
    manager = server._brain.goals
    assert manager and server._history
    try:
        turn, created = server._history.add_turn(manager.turn(goal))
        if created:
            server._enqueue_turn(turn, "goal_step")
        if not created or turn.status == "failed":
            manager.block(goal, "任务未进入队列，请核对后重试。")
    except Exception:
        manager.block(goal, "无法确认是否已派发，请检查对话后再继续。")
        raise


def settle_goal(server: DashboardServer, session: str, request: str) -> None:
    manager = server._brain.goals
    if not manager or not server._history or server._stopping or server._workspace_error:
        return
    try:
        turn = server._history.get_turn(session, request)
        if not turn or turn.incomplete:
            return
        latest = server._history.list_turns(session, 1)
        uninterrupted = bool(latest and latest[0].request_id == request and not server._brain.session_busy(session))
        goal = manager.observe(turn, allow_auto=uninterrupted)
        if goal and goal.auto and goal.status == "active":
            dispatch_goal(server, manager.reserve(goal, auto=True))
    except GoalConflict:
        logger.info("Skipping stale goal update for %s", request)
    except Exception:
        logger.exception("Could not update goal for %s", request)


async def handle_goal_routes(
    server: DashboardServer,
    writer: asyncio.StreamWriter,
    method: str,
    path: str,
    query: dict[str, list[str]],
    data: dict[str, Any],
) -> bool:
    """Handle `/api/decisions*`, `/api/skill-growth*`, `/api/evaluation`, and `/api/goals`. Return True if handled."""
    if path == "/api/decisions" or path.startswith("/api/decisions/"):
        await _decision_request(server, writer, method, path, query, data)
        return True

    if path == "/api/skill-growth" and query.get("view") == ["methods"]:
        sessions = query.get("session_id", [])
        manager = server._brain.goals
        if (
            len(sessions) != 1 or not manager or not manager.review or not manager.review.methods
            or not server._history.get_session(sessions[0])
        ):
            await send_json(writer, 404, {"error": "找不到当前对话或方法迁移未开启。"})
            return True
        try:
            result = await asyncio.to_thread(manager.review.methods.manage, sessions[0], data if method == "POST" else {})
            await send_json(writer, 200, result)
        except ValueError as exc:
            await send_json(writer, 409, {"error": str(exc)})
        return True

    if path == "/api/skill-growth":
        code, result = await asyncio.to_thread(
            skill_growth_request, server._skill_evolution, server._history, method, query, data,
        )
        await send_json(writer, code, result)
        return True

    if path in ("/api/evaluation", "/api/goals"):
        sessions = query.get("session_id", [])
        if (
            len(sessions) != 1 or not is_identifier(sessions[0]) or not server._history
            or not server._history.get_session(sessions[0])
        ):
            await send_json(writer, 404, {"error": "找不到对应对话。"})
        elif path == "/api/goals":
            await _goal_request(server, writer, method, sessions[0], data)
        elif method == "GET":
            metrics = await asyncio.to_thread(
                growth_metrics, server._store, server._history, server._proactive_store, sessions[0],
                server._workspace_dir, server._skill_evolution,
            )
            if server._brain.goals and server._brain.goals.decisions:
                snapshot = await asyncio.to_thread(server._brain.goals.decisions.view, sessions[0])
                growth = snapshot.get("global_growth") or {}
                if growth.get("enabled") and growth.get("cohort"):
                    metrics["learning"] = {
                        "cohort": growth["cohort"],
                        "observed_at": growth["observed_at"],
                        "windows": growth["experience"]["windows"],
                    }
                metrics["phase6"] = {k: snapshot[k] for k in ("calibration", "enabled", "training")}
                for k in ("facts", "previews", "nights", "candidates"):
                    metrics["phase6"][k] = len(snapshot[k])
                dev = snapshot.get("development", {})
                metrics["phase78"] = {
                    "methods": len(dev.get("methods", [])),
                    "lessons": len(dev.get("lessons", [])),
                    "active": sum(t["status"] == "active" for t in dev.get("method_trials", [])),
                    "observed": sum(t["status"] == "observed" for t in dev.get("simulations", [])),
                    "forecasts": sum("forecast" in p for p in snapshot["previews"]),
                    "disposition": "hold",
                }
                metrics["phase67"] = {
                    "sources": sum(s["status"] == "active" for s in snapshot["sources"]),
                    "completed": sum(t["status"] == "completed" for t in snapshot["trials"]),
                    "cleanups": sum(t["cleanup"] == "pending" for t in snapshot["trials"]),
                    "checked": sum(i["status"] == "checked" for i in snapshot["inquiries"]),
                    "reviews": sum(p["status"] == "review" for p in snapshot["panels"]),
                    "skills": sum(v["status"] == "active" for v in snapshot.get("skill_versions", [])),
                }
            metrics["offline_report"] = await asyncio.to_thread(server._read_offline_eval_report)
            await send_json(writer, 200, metrics)
        else:
            await send_json(writer, 405, {"error": "评估结果仅支持查看。"})
        return True

    return False


async def _decision_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, path: str,
    query: dict[str, list[str]], data: dict[str, Any],
) -> None:
    sessions = query.get("session_id", [])
    manager = server._brain.goals
    if server._workspace_error or not manager or not manager.decisions:
        await send_json(writer, 503, {"error": "决策预演当前不可用。"})
        return
    if (
        len(sessions) != 1 or not is_identifier(sessions[0])
        or not server._history or not server._history.get_session(sessions[0])
    ):
        await send_json(writer, 404, {"error": "找不到当前对话。"})
        return
    session = sessions[0]
    try:
        if method == "GET" and path == "/api/decisions":
            as_of = query.get("as_of", [None])[0]
            valid = query.get("valid_at", [None])[0]
            opts = {"valid_at": int(valid)} if valid is not None else {}
            view = await asyncio.to_thread(
                manager.decisions.view, session,
                as_of=int(as_of) if as_of is not None else None, **opts,
            )
            await send_json(writer, 200, view)
        elif method == "POST" and path.startswith("/api/decisions/"):
            action = path.removeprefix("/api/decisions/")
            busy = (action in ("train", "train_skills", "develop_methods", "transfer_method") and not server._brain.is_idle()) or (
                action in ("confirm", "start_trial", "consult") and server._brain.session_busy(session)
            )
            result = await asyncio.to_thread(manager.decisions.submit, session, action, data, busy=busy)
            if action == "consult" and not result.get("replayed"):
                result = await manager.decisions.panel.run(session, data["generation"], result["id"])
            for run_id in result.pop("stop_requests", []):
                server._brain.stop_goal_request(session, run_id)
            if goal := result.pop("dispatch", None):
                dispatch_goal(server, goal)
            await send_json(
                writer,
                202 if action in ("confirm", "simulate_plan", "propose_method_trial") else 200,
                result,
            )
        else:
            await send_json(writer, 405, {"error": "不支持此操作。"})
    except DecisionError as exc:
        await send_json(writer, exc.code, {"error": str(exc)})
    except ValueError:
        await send_json(writer, 400, {"error": "请核对时间和参数，并刷新当前对话。"})


async def _goal_request(
    server: DashboardServer, writer: asyncio.StreamWriter, method: str, session: str, data: dict[str, Any],
) -> None:
    manager = server._brain.goals
    if not manager or server._workspace_error:
        await send_json(writer, 503, {"error": server._workspace_error or "目标管理暂时不可用。"})
        return
    try:
        receipt = None
        if method == "POST" and data.get("operation") and data.get("action") != "preview_plan":
            try:
                receipt = manager.history.claim_goal_change(manager.project, session, data)
            except ValueError as exc:
                raise GoalConflict(str(exc)) from exc
        if method == "POST" and receipt is None:
            if data.get("action") in ("create", "replan") and any(g.inflight for g in manager.list(session)):
                raise GoalConflict("本对话有正在执行的步骤，请结束后再规划。")
            if data.get("action") in ("run", "run_all") and server._brain.session_busy(session):
                raise GoalConflict("当前对话有任务正在进行，请先处理它。")
            if data.get("action") != "preview_plan":
                goal = await manager.change(session, data)
                if data.get("operation"):
                    receipt = dict(goal_id=goal.goal_id, revision=goal.revision)
                    manager.history.record_goal_change(manager.project, session, data["operation"], receipt)
            if data.get("action") in ("run", "run_all"):
                dispatch_goal(server, goal)
        elif method not in ("GET", "POST"):
            await send_json(writer, 405, {"error": "该操作不受支持。"})
            return
        goals = []
        for g in manager.list(session):
            item = g.model_dump(exclude={"project_key"})
            if manager.review:
                item["usage"] = manager.history.model_usage(manager.project, session, g.goal_id)
            if (
                (data.get("action") == "preview_plan" and g.goal_id == data.get("goal_id"))
                or (
                    g.status == "blocked" and g.current
                    and any(reason in g.current.evidence for reason in ("原文版本已变化", "前置依据已变化"))
                )
            ):
                view = manager.impact(g)
                view.pop("versions", None)
                item["impact"] = view
            goals.append(item)
        await send_json(writer, 200, {
            "receipt": receipt,
            "generation": manager.history.session_generation(session),
            "goals": goals,
            "repair_available": bool(manager.review and manager.review.repairs_enabled),
        })
    except ValueError as exc:
        await send_json(writer, 409 if isinstance(exc, GoalConflict) else 400, {"error": str(exc)})
