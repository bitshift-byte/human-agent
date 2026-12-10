"""HTTP and persistence regressions for the conversation workspace."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import AsyncExitStack, closing
from pathlib import Path
from unittest.mock import patch

import httpx

from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType, ActiveTaskItem, BrainDecision, ChatReply, ChatTurn, EventKind, NeuralEvent, OrganResult, SignalLamp,
)


async def next_event(lines, name: str) -> dict:
    async with asyncio.timeout(5):
        event_name = ""
        while True:
            line = await anext(lines)
            if line.startswith("event: "):
                event_name = line.removeprefix("event: ")
            if line.startswith("data: ") and event_name == name:
                return json.loads(line.removeprefix("data: "))


class WorkspaceConversationsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)

    async def start(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            bundle = assemble_system(self.workspace, port=0)
        bundle.bus.start()
        url = await bundle.dashboard.start()
        client = httpx.AsyncClient(base_url=url, trust_env=False, timeout=5)
        return bundle, client

    async def stop(self, bundle, client) -> None:
        await client.aclose()
        await bundle.dashboard.stop()
        await bundle.bus.stop()
        await bundle.brain.stop()
        bundle.telemetry.close()
        bundle.store.close()

    async def create(self, client, session: str) -> None:
        response = await client.post("/api/sessions", json={"session_id": session})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["session"]["session_id"], session)

    async def send(self, client, session: str, text: str, request: str = "same-id"):
        response = await client.post("/api/chat", json={
            "session_id": session, "request_id": request, "text": text,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def turns(self, client, session: str):
        response = await client.get(f"/api/sessions/{session}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["turns"]

    async def test_specialist_stream_is_scoped_and_tools_survive_reconnect(self) -> None:
        bundle, client = await self.start()
        allow_dispatch = asyncio.Event()
        release = asyncio.Event()

        async def decide(desktop):
            await bundle.bus.publish(NeuralEvent(EventKind.BRAIN_REPLY_DELTA, SignalLamp.GREEN, "test", {
                "session_id": "owner", "request_id": "same-id", "text": "收到",
            }))
            await allow_dispatch.wait()
            return BrainDecision(ActionType.DISPATCH_ORGAN, "已派单", "organ_search_eyes", "读取材料")

        async def execute(ticket):
            def emit(entry):
                bundle.brain.report_task_stream(ticket.task_id, ticket.organ_id, entry)

            tool = {"id": "read-1", "tool": "read", "title": "读取文件", "detail": "sprint.md"}
            emit({**tool, "kind": "tool_start"})
            emit({"kind": "text_delta", "delta": "正在核对"})
            await release.wait()
            emit({**tool, "kind": "tool_end", "status": "done"})
            emit({"kind": "message", "text": "已阅读两份材料并核对全部条目。"})
            return OrganResult(ticket.task_id, ticket.organ_id, True, "一句话结论")

        async def listen(stack, session):
            response = await stack.enter_async_context(client.stream("GET", "/api/workspace/events", params={
                "session_id": session,
            }))
            response.raise_for_status()
            lines = response.aiter_lines()
            return lines, await next_event(lines, "snapshot")

        try:
            bundle.brain._llm.decide = decide
            bundle.brain._organs["organ_search_eyes"].execute = execute
            await self.create(client, "owner")
            await self.create(client, "other")
            async with AsyncExitStack() as stack:
                owner, _ = await listen(stack, "owner")
                other, _ = await listen(stack, "other")
                await self.send(client, "owner", "读取 sprint.md")
                brain = await next_event(owner, "brain_reply_delta")
                self.assertEqual(brain["payload"]["text"], "收到")
                _, in_reply = await listen(stack, "owner")
                self.assertEqual(in_reply["reply_drafts"], {"same-id": "收到"})
                allow_dispatch.set()
                tool = (await next_event(owner, "organ_stream"))["payload"]
                draft = (await next_event(owner, "organ_stream"))["payload"]
                self.assertEqual((tool["feed_item"]["status"], draft["delta"]), ("running", "正在核对"))
                task_id = tool["task_id"]
                _, reconnect = await listen(stack, "owner")
                row = reconnect["turns"][0]["tasks"][0]
                self.assertEqual(row["feed"][0]["detail"], "sprint.md")
                self.assertEqual(row["final_text"], "")
                self.assertEqual(reconnect["task_drafts"], {task_id: {"": "正在核对"}})
                release.set()
                tool_end = (await next_event(owner, "organ_stream"))["payload"]
                self.assertEqual(tool_end["feed_item"]["status"], "done")
                message = (await next_event(owner, "organ_stream"))["payload"]
                self.assertEqual(message["kind"], "message")
                while True:
                    completed = await next_event(owner, "turn")
                    if completed["tasks"][0]["status"] == "completed":
                        break
                self.assertEqual(completed["tasks"][0]["final_text"], message["text"])
                await self.create(client, "after-stream")
                pending_names = []
                async with asyncio.timeout(5):
                    async for line in other:
                        if line.startswith("event: "):
                            pending_names.append(line.removeprefix("event: "))
                        if line.startswith("data: ") and '"session_id": "after-stream"' in line:
                            break
                self.assertFalse(set(pending_names) & {"turn", "brain_reply_delta", "organ_stream"})
            async with AsyncExitStack() as stack:
                _, final_owner = await listen(stack, "owner")
            self.assertEqual(final_owner["task_drafts"], {})
            self.assertEqual(final_owner["reply_drafts"], {})
            self.assertEqual(final_owner["turns"][0]["tasks"][0]["feed"][0]["status"], "done")
        finally:
            allow_dispatch.set()
            release.set()
            await self.stop(bundle, client)

    async def test_legacy_specialist_replay_projects_safe_display_values(self) -> None:
        bundle, client = await self.start()
        try:
            await self.create(client, "legacy")
            created_at = "2026-01-01T10:00:00+00:00"
            task = {
                "task_id": "legacy-task", "organ_id": "organ_search_eyes", "organ_name": "检索专员",
                "one_line_status": "已读取材料", "status": "completed", "started_at": created_at,
                "activity": [
                    f"正在读取文件 · {self.workspace / 'sprint.md'}",
                    "正在读取文件 · /outside/project/context.md",
                    "正在执行命令 · python check.py --token synthetic-private-argument",
                ],
            }
            raw = {"session_id": "legacy", "request_id": "legacy-request", "user_text": "旧工单",
                   "created_at": created_at, "status": "replied", "tasks": [task], "approvals": [],
                   "replies": [{"event_id": "legacy-reply", "text": "旧任务正文", "lamp": "yellow",
                                "created_at": created_at, "task_id": "legacy-task"}]}
            with closing(sqlite3.connect(self.workspace / "data" / "brain.db")) as db, db:
                db.execute(
                    "INSERT INTO workspace_turns (session_id, request_id, state_json, incomplete) VALUES (?, ?, ?, 0)",
                    ("legacy", "legacy-request", json.dumps(raw, ensure_ascii=False)),
                )
            turn, = await self.turns(client, "legacy")
            replay, = turn["tasks"]
            self.assertEqual(replay["activity"], ["正在读取文件 · sprint.md", "正在读取文件", "正在执行命令 · python"])
            self.assertEqual((replay["feed"], replay["final_text"], turn["replies"][0]["text"]), ([], "", "旧任务正文"))
        finally:
            await self.stop(bundle, client)

    async def test_legacy_plan_reply_previews_both_steps_without_overwriting_history(self) -> None:
        bundle, client = await self.start()
        try:
            await self.create(client, "legacy-plan")
            history = bundle.store.open_conversations()
            original = "长" * 360
            outcome = ActiveTaskItem("plan-old", "organ_cerebellum", "多专员任务", original, status="completed")
            outcome.step_details = [
                {"step_id": "first", "organ_name": "Claude Code 专员", "status": "completed", "detail": "读取 README"},
                {"step_id": "second", "organ_name": "Codex 专员", "status": "completed", "detail": "整理 AGENTS 验收要点"},
            ]
            turn = ChatTurn("legacy-plan", "old", "多专员接力", status="replied", tasks=[outcome])
            turn.replies.append(ChatReply("done", original, turn.created_at, "yellow", task_id=outcome.task_id))
            turn, _ = history.add_turn(turn)
            history.save_turn(turn)
            desktop = {
                "topic": "handoff", "needs_input_topic": None, "anchors": [],
                "topics": [["handoff", [{"role": "assistant", "content": original, "request_id": "old"}]]],
            }
            history.save_context("legacy-plan", {"desktop": desktop, "last_topic": "handoff", "last_used_edges": []})

            current = "已完成 2 个协作步骤。\n- Claude Code 专员 · 当前回执".ljust(360, "新")
            current_task = ActiveTaskItem(
                "plan-current", "organ_cerebellum", "多专员任务", current,
                status="completed", step_details=outcome.step_details,
            )
            turn = ChatTurn("legacy-plan", "current", "当前编排", status="replied", tasks=[current_task])
            turn.replies.append(ChatReply("current-done", current, turn.created_at, "yellow", task_id=current_task.task_id))
            turn, _ = history.add_turn(turn)
            history.save_turn(turn)

            old_page, current_page = await self.turns(client, "legacy-plan")
            reply, = old_page["replies"]
            self.assertEqual(reply["text"], original)
            self.assertIn("Claude Code 专员 · 读取 README", reply["preview_text"])
            self.assertIn("Codex 专员 · 整理 AGENTS 验收要点", reply["preview_text"])
            self.assertEqual(current_page["replies"][0]["text"], current)
            self.assertNotIn("preview_text", current_page["replies"][0])
            self.assertEqual(history.get_turn("legacy-plan", "old").replies[-1].text, original)
            self.assertEqual(history.get_context("legacy-plan")["desktop"], desktop)

            observed = []

            async def decide(snapshot):
                observed.extend(turn["content"] for turn in snapshot.recent_turns)
                return BrainDecision(ActionType.REPLY_NOW, "已接续。")

            bundle.brain._llm.decide = decide
            await self.send(client, "legacy-plan", "继续", "followup")
            await bundle.bus.drain_until_idle()
            self.assertIn(reply["preview_text"], observed)
            self.assertEqual(history.get_turn("legacy-plan", "old").replies[-1].text, original)
        finally:
            await self.stop(bundle, client)

    async def test_single_specialist_long_reply_is_not_truncated(self) -> None:
        bundle, client = await self.start()
        try:
            await self.create(client, "single-long")
            history = bundle.store.open_conversations()
            long_reply = "\n".join([
                "已完成对你项目的勘察（只读，未修改任何文件）。核心结论：",
                "",
                "## 系统架构",
                "- 总管大脑：负责意图路由、图谱召回与结果验收。",
                "- 专员躯体：在独立工作区中执行代码勘察、改动与测试验证。",
                "",
                "## 详细清单",
                *[f"- 第 {idx} 项核心模块说明与边界职责检查结果，确保信息超过一百八十个字符后依然完整保留。" for idx in range(1, 10)],
            ])
            self.assertGreater(len(long_reply), 450)
            outcome = ActiveTaskItem("task-single-1", "organ_code", "代码专员", long_reply, status="completed")
            turn = ChatTurn("single-long", "req-long", "勘察项目", status="replied", tasks=[outcome])
            turn.replies.append(ChatReply("done-long", long_reply, turn.created_at, "green", task_id=outcome.task_id))
            turn, _ = history.add_turn(turn)
            history.save_turn(turn)

            saved_turn, = await self.turns(client, "single-long")
            reply, = saved_turn["replies"]
            self.assertNotIn("preview_text", reply)
            self.assertEqual(reply["text"], long_reply)
        finally:
            await self.stop(bundle, client)

    async def test_unreadable_legacy_plan_turn_keeps_saved_supervisor_context(self) -> None:
        bundle, client = await self.start()
        try:
            await self.create(client, "legacy-plan")
            history = bundle.store.open_conversations()
            original = "长" * 360
            history.save_context("legacy-plan", {
                "desktop": {
                    "topic": "handoff", "needs_input_topic": None, "anchors": [],
                    "topics": [["handoff", [{"role": "assistant", "content": original, "request_id": "old"}]]],
                },
                "last_topic": "handoff", "last_used_edges": [],
            })
            observed = []

            async def decide(snapshot):
                observed.extend(turn["content"] for turn in snapshot.recent_turns)
                return BrainDecision(ActionType.REPLY_NOW, "已接续。")

            def get_turn(store, session_id, request_id):
                if request_id == "old":
                    raise sqlite3.OperationalError("historical read failed")
                return load_turn(store, session_id, request_id)

            bundle.brain._llm.decide = decide
            load_turn = type(history).get_turn
            with patch.object(type(history), "get_turn", get_turn):
                with self.assertLogs("human_agent.core.supervisor.brain_loop", level="WARNING"):
                    await self.send(client, "legacy-plan", "继续", "followup")
                    await bundle.bus.drain_until_idle()
            self.assertEqual(observed, [original])
            self.assertEqual(history.get_turn("legacy-plan", "followup").replies[-1].text, "已接续。")
        finally:
            await self.stop(bundle, client)

    async def test_same_request_id_in_two_sessions_preserves_turns_and_model_context(self) -> None:
        old_db = self.workspace / "data" / "brain.db"
        old_db.parent.mkdir()
        with sqlite3.connect(old_db) as db:
            db.executescript("""
                CREATE TABLE neurons (
                    neuron_id TEXT PRIMARY KEY, neuron_type TEXT NOT NULL, title TEXT NOT NULL,
                    trigger_cues_json TEXT NOT NULL, core_summary TEXT NOT NULL, doc_path TEXT,
                    topic_key TEXT, activation_count INTEGER NOT NULL DEFAULT 0, last_activated_at TEXT,
                    embedding_blob BLOB
                );
                INSERT INTO neurons (neuron_id, neuron_type, title, trigger_cues_json, core_summary)
                VALUES ('old_weekly', 'concept', '历史周报', '["周报"]', '旧图谱中的节点');
            """)
        observed: list[tuple[str, list[dict[str, str]]]] = []

        async def decide(desktop):
            observed.append((desktop.current_input, desktop.recent_turns))
            return BrainDecision(ActionType.REPLY_NOW, "收到 " + desktop.current_input)

        bundle, client = await self.start()
        try:
            bundle.brain._llm.decide = decide
            await self.create(client, "thread-a")
            await self.create(client, "thread-b")
            await self.send(client, "thread-a", "周报关键字 Atlas")
            await self.send(client, "thread-b", "周报关键字 Boreal")
            await self.send(client, "thread-a", "周报关键字 Atlas")
            await bundle.bus.drain_until_idle()
            self.assertEqual([turn["user_text"] for turn in await self.turns(client, "thread-a")], ["周报关键字 Atlas"])
            self.assertEqual(observed[1][1], [])
            conflict = await client.post("/api/chat", json={
                "session_id": "thread-a", "request_id": "same-id", "text": "不同正文",
            })
            self.assertEqual(conflict.status_code, 409)
        finally:
            await self.stop(bundle, client)

        bundle, client = await self.start()
        try:
            bundle.brain._llm.decide = decide
            self.assertEqual(len((await client.get("/api/sessions")).json()["sessions"]), 2)
            self.assertEqual(len(await self.turns(client, "thread-b")), 1)
            await self.send(client, "thread-a", "继续", "second")
            await bundle.bus.drain_until_idle()
            self.assertEqual([msg["content"] for msg in observed[-1][1]], [
                "周报关键字 Atlas", "收到 周报关键字 Atlas",
            ])
            first, second = await self.turns(client, "thread-a")
            self.assertEqual(first["activation"]["cue_text"], "周报关键字 Atlas")
            self.assertEqual(second["activation"]["cue_text"], "继续")
            self.assertTrue(any(node["neuron"]["neuron_id"] == "old_weekly"
                                for node in first["activation"]["top_nodes"]))
        finally:
            await self.stop(bundle, client)

    async def test_running_tool_approval_and_task_result_stay_in_originating_turn(self) -> None:
        bundle, client = await self.start()
        release = asyncio.Event()
        wrote = self.workspace / "report.md"
        wrote.write_text("验收产物", encoding="utf-8")
        try:
            async def decide(desktop):
                if desktop.current_input == "生成任务报告":
                    return BrainDecision(ActionType.DISPATCH_ORGAN, "已派单", "organ_code_hands", "整理结果")
                self.assertEqual(desktop.task_board, [])
                return BrainDecision(ActionType.REPLY_NOW, "第二个会话的回复")

            async def execute(ticket):
                bundle.brain.report_task_progress(ticket.task_id, ticket.organ_id, "已读取材料")
                await release.wait()
                allowed = await bundle.brain.authorize_tool_action(ticket.task_id, ticket.organ_id, "清空数据库")
                if allowed:
                    return OrganResult(ticket.task_id, ticket.organ_id, False, "这次验收预期拒绝")
                return OrganResult(ticket.task_id, ticket.organ_id, True, "任务结束", artifact_paths=["report.md"])

            bundle.brain._llm.decide = decide
            bundle.brain._organs["organ_code_hands"].execute = execute
            await self.create(client, "owner")
            await self.create(client, "other")
            async with client.stream("GET", "/api/workspace/events?session_id=owner") as stream:
                lines = stream.aiter_lines()
                self.assertEqual((await next_event(lines, "snapshot"))["turns"], [])
                await self.send(client, "owner", "生成任务报告")
                while True:
                    turn = await next_event(lines, "turn")
                    if any("已读取材料" in task["activity"] for task in turn["tasks"]):
                        break
                self.assertEqual(turn["request_id"], "same-id")
            await self.send(client, "other", "你好")
            release.set()
            async with asyncio.timeout(5):
                while not (await self.turns(client, "owner"))[0]["approvals"]:
                    await asyncio.sleep(0.01)
            async with client.stream("GET", "/api/workspace/events?session_id=owner") as stream:
                lines = stream.aiter_lines()
                snapshot = await next_event(lines, "snapshot")
                hold = snapshot["turns"][0]["approvals"][0]
                self.assertEqual(hold["status"], "pending")
                approval = {"task_id": hold["task_id"], "approved": False}
                self.assertEqual((await client.post("/api/approve", json={**approval, "session_id": "other"})).status_code, 409)
                self.assertEqual((await client.post("/api/approve", json={**approval, "session_id": "owner"})).status_code, 200)
                while True:
                    turn = await next_event(lines, "turn")
                    if turn["tasks"][0]["status"] == "completed":
                        break
                self.assertEqual(turn["approvals"][0]["status"], "rejected")
                task_id = turn["tasks"][0]["task_id"]
                self.assertEqual(turn["tasks"][0]["artifact_paths"], ["report.md"])
            await bundle.bus.drain_until_idle()
            other, = await self.turns(client, "other")
            self.assertEqual(other["tasks"], [])
            self.assertEqual(other["approvals"], [])
            self.assertEqual(other["replies"][0]["text"], "第二个会话的回复")
        finally:
            await self.stop(bundle, client)

        bundle, client = await self.start()
        try:
            turn, = await self.turns(client, "owner")
            self.assertEqual(turn["approvals"][0]["status"], "rejected")
            file = await client.get(f"/api/task-files/{task_id}/0")
            self.assertEqual(file.text, "验收产物")
            wrote.write_text("后续任务覆盖的产物", encoding="utf-8")
            changed = await client.get(f"/api/task-files/{task_id}/0")
            self.assertEqual(changed.status_code, 409)
        finally:
            await self.stop(bundle, client)

    async def test_restarting_after_material_followup_keeps_the_new_topic(self) -> None:
        bundle, client = await self.start()
        try:
            async def decide(desktop):
                if desktop.current_input == "请核对合同":
                    return BrainDecision(ActionType.DISPATCH_ORGAN, "已派单", "organ_search_eyes", "读取合同")
                return BrainDecision(ActionType.REPLY_NOW, "收到")

            async def missing(ticket):
                return OrganResult(ticket.task_id, ticket.organ_id, False, "请提供合同原文。", needs_input=True)

            bundle.brain._llm.decide = decide
            bundle.brain._organs["organ_search_eyes"].execute = missing
            await self.create(client, "topic")
            await self.send(client, "topic", "请核对合同", "first")
            async with asyncio.timeout(5):
                while not any(task["status"] == "needs_input" for task in (await self.turns(client, "topic"))[0]["tasks"]):
                    await asyncio.sleep(0.01)
            await self.send(client, "topic", "在附件 contract.txt", "second")
            await self.send(client, "topic", "换个话题，讨论下个月的日程", "third")
            await bundle.bus.drain_until_idle()
        finally:
            await self.stop(bundle, client)

        bundle, client = await self.start()
        try:
            history = []

            async def observe(desktop):
                history.extend(desktop.recent_turns)
                return BrainDecision(ActionType.REPLY_NOW, "收到")

            bundle.brain._llm.decide = observe
            await self.send(client, "topic", "在日程里找下个月的日期", "fourth")
            await bundle.bus.drain_until_idle()
            self.assertTrue(any("下个月的日程" in message["content"] for message in history))
            self.assertFalse(any("合同" in message["content"] for message in history))
        finally:
            await self.stop(bundle, client)

    async def test_service_restart_keeps_pending_approval_as_interrupted(self) -> None:
        bundle, client = await self.start()
        try:
            async def decide(_):
                return BrainDecision(ActionType.DISPATCH_ORGAN, "正在准备", "organ_code_hands", "清空数据库")

            bundle.brain._llm.decide = decide
            await self.create(client, "held")
            await self.send(client, "held", "清空数据库")
            await bundle.bus.drain_until_idle()
            hold, = (await self.turns(client, "held"))[0]["approvals"]
            self.assertEqual(hold["status"], "pending")
        finally:
            await self.stop(bundle, client)

        bundle, client = await self.start()
        try:
            turn, = await self.turns(client, "held")
            self.assertEqual(turn["approvals"][0]["status"], "interrupted")
            response = await client.post("/api/approve", json={
                "session_id": "held", "task_id": hold["task_id"], "approved": True,
            })
            self.assertEqual(response.status_code, 409)
        finally:
            await self.stop(bundle, client)

    async def test_service_restart_marks_a_durable_running_tool_interrupted(self) -> None:
        bundle, client = await self.start()
        started = asyncio.Event()

        async def decide(_):
            return BrainDecision(ActionType.DISPATCH_ORGAN, "已接单", "organ_search_eyes", "读取材料")

        async def execute(ticket):
            bundle.brain.report_task_stream(ticket.task_id, ticket.organ_id, {
                "kind": "tool_start", "id": "read-1", "tool": "read", "title": "读取文件", "detail": "sprint.md",
            })
            started.set()
            await asyncio.Event().wait()

        try:
            bundle.brain._llm.decide = decide
            bundle.brain._organs["organ_search_eyes"].execute = execute
            await self.create(client, "interrupted")
            await self.send(client, "interrupted", "读取 sprint.md")
            await asyncio.wait_for(started.wait(), timeout=5)
            turn, = await self.turns(client, "interrupted")
            self.assertEqual(turn["tasks"][0]["feed"][0]["status"], "running")
        finally:
            await self.stop(bundle, client)

        bundle, client = await self.start()
        try:
            turn, = await self.turns(client, "interrupted")
            task, = turn["tasks"]
            self.assertEqual(task["status"], "interrupted")
            self.assertEqual(task["feed"][0]["status"], "error")
        finally:
            await self.stop(bundle, client)

    async def test_old_pending_approval_is_restored_above_the_history_cursor(self) -> None:
        bundle, client = await self.start()
        executed = []
        try:
            async def decide(desktop):
                if desktop.current_input == "清空数据库":
                    return BrainDecision(ActionType.DISPATCH_ORGAN, "正在准备", "organ_code_hands", "清空数据库")
                return BrainDecision(ActionType.REPLY_NOW, "收到")

            async def execute(ticket):
                executed.append(ticket.task_id)
                return OrganResult(ticket.task_id, ticket.organ_id, True, "仅验证审批回调")

            bundle.brain._llm.decide = decide
            bundle.brain._organs["organ_code_hands"].execute = execute
            await self.create(client, "long")
            await self.send(client, "long", "清空数据库", "held")
            for seq in range(33):
                await self.send(client, "long", f"消息 {seq}", f"message-{seq}")
            await bundle.bus.drain_until_idle()
            async with client.stream("GET", "/api/workspace/events?session_id=long") as stream:
                snapshot = await next_event(stream.aiter_lines(), "snapshot")
                self.assertEqual(len(snapshot["turns"]), 31)
                self.assertEqual(snapshot["turns"][0]["approvals"][0]["status"], "pending")
                self.assertEqual(snapshot["turns"][1]["sequence"], snapshot["before"])
            earlier = (await client.get("/api/sessions/long", params={"before": snapshot["before"]})).json()
            self.assertEqual([turn["request_id"] for turn in earlier["turns"]],
                             ["held", "message-0", "message-1", "message-2"])
            self.assertEqual(executed, [])
            task_id = snapshot["turns"][0]["approvals"][0]["task_id"]
            decision = {"session_id": "long", "task_id": task_id, "approved": True}
            self.assertEqual((await client.post("/api/approve", json=decision)).status_code, 200)
            self.assertEqual((await client.post("/api/approve", json=decision)).status_code, 409)
            self.assertEqual(executed, [task_id])
        finally:
            await self.stop(bundle, client)
