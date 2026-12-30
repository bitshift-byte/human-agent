"""HTTP and persistence regressions for the conversation workspace."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import AsyncExitStack, closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType, ActiveTaskItem, BrainDecision, ChatReply, ChatTurn, EventKind, NeuralEvent, OrganResult,
    RecalledContextItem, SignalLamp,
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

    async def test_different_sessions_run_concurrently_but_turns_and_cancellation_stay_scoped(self):
        bundle, client = await self.start()
        entered = {key: asyncio.Event() for key in ("a", "b", "next")}
        release = asyncio.Event()

        async def decide(desktop):
            entered[desktop.current_input].set()
            if desktop.current_input != "next":
                await release.wait()
            return BrainDecision(ActionType.REPLY_NOW, "收到 " + desktop.current_input)

        bundle.brain._llm.decide = decide
        try:
            for name in ("alpha", "beta"):
                await self.create(client, name)
            await self.send(client, "alpha", "a")
            await asyncio.wait_for(entered["a"].wait(), 2)
            await self.send(client, "alpha", "next", "second")
            await self.send(client, "beta", "b")
            await asyncio.wait_for(entered["b"].wait(), 2)
            self.assertFalse(entered["next"].is_set())
            url = "/api/turns/same-id/cancel"
            self.assertEqual((await client.post(url)).status_code, 409)
            cancel = await client.post(url, json={"session_id": "alpha"})
            self.assertEqual(cancel.json()["status"], "cancelling")
            await asyncio.wait_for(entered["next"].wait(), 2)
            self.assertFalse(bundle.brain.is_idle())
            release.set()
            await bundle.bus.drain_until_idle()
            self.assertEqual([turn["replies"][-1]["text"] for turn in await self.turns(client, "alpha")],
                             ["已停止本次生成。", "收到 next"])
            self.assertEqual((await self.turns(client, "beta"))[0]["replies"][-1]["text"], "收到 b")
        finally:
            release.set()
            await bundle.bus.drain_until_idle()
            await self.stop(bundle, client)

    async def test_shutdown_while_waiting_for_a_reply_needs_only_one_cancellation(self):
        bundle, client = await self.start()
        started = asyncio.Event()

        async def decide(desktop):
            started.set()
            await asyncio.Event().wait()

        bundle.brain._llm.decide = decide
        try:
            await self.create(client, "waiting")
            await self.send(client, "waiting", "等待")
            await asyncio.wait_for(started.wait(), 2)
            await bundle.brain.stop()
            await asyncio.wait_for(bundle.bus.stop(), 1)
            self.assertFalse((await self.turns(client, "waiting"))[0]["replies"])
        finally:
            await self.stop(bundle, client)

    async def test_store_close_releases_both_databases(self):
        bundle, client = await self.start()
        engine = bundle.brain.memory_engine
        await self.stop(bundle, client)
        with self.assertRaises(sqlite3.ProgrammingError):
            engine.fetch_episode("missing")

    async def test_assembling_context_cannot_recreate_a_deleted_topic(self):
        bundle, client = await self.start()
        try:
            await self.create(client, "erased")
            url = "/api/memory/context?session_id=erased"
            card = (await client.get(url)).json()["memory_context"]["working_state"]
            topic = card["topic_id"]
            self.assertIsNotNone(bundle.brain.memory_engine.update_working_state(topic, goal="editable"))
            self.assertEqual((await client.delete("/api/sessions/erased")).status_code, 200)
            self.assertIsNone((await client.get(url)).json()["memory_context"])
            self.assertIsNone(bundle.store.open_memory().get_topic_state(topic))
        finally:
            await self.stop(bundle, client)

    async def test_queued_stop_does_not_call_model_and_shutdown_does_not_launch_waiters(self):
        bundle, client = await self.start()
        started = []
        full = asyncio.Event()
        release = asyncio.Event()

        async def decide(desktop):
            started.append(desktop.current_input)
            if len(started) == 4:
                full.set()
            await release.wait()
            return BrainDecision(ActionType.REPLY_NOW, "收到")

        bundle.brain._llm.decide = decide
        try:
            for i in range(6):
                await self.create(client, f"parallel{i}")
                await self.send(client, f"parallel{i}", f"turn{i}")
            await asyncio.wait_for(full.wait(), 3)
            response = await client.post("/api/turns/same-id/cancel", json={"session_id": "parallel4"})
            self.assertEqual(response.json()["status"], "cancelling")
            self.assertEqual((await self.turns(client, "parallel4"))[0]["replies"][-1]["text"], "已停止本次生成。")
            await bundle.brain.stop()
            release.set()
            await bundle.bus.drain_until_idle()
            self.assertEqual(len(started), 4)
        finally:
            release.set()
            await self.stop(bundle, client)

    async def test_deleting_source_removes_notes_already_pinned_in_another_session(self):
        bundle, client = await self.start()
        try:
            await self.create(client, "source")
            await self.create(client, "reader")
            await self.send(client, "reader", "普通提问")
            await bundle.bus.drain_until_idle()
            desktop = bundle.brain._context("reader").desktop
            desktop.pin_recalled_note(RecalledContextItem(None, "原文", "GINKGO7436", source_session_id="source"))
            bundle.brain._save_context("reader")
            graph = bundle.store.open_conversations()
            self.assertIn("GINKGO7436", str(graph.get_context("reader")))
            self.assertEqual((await client.delete("/api/sessions/source")).status_code, 200)
            self.assertNotIn("GINKGO7436", str(graph.get_context("reader")))
            self.assertNotIn("GINKGO7436", str(desktop.export_state()))
            self.assertEqual(len(await self.turns(client, "reader")), 1)
        finally:
            await self.stop(bundle, client)

    async def test_episode_keys_separate_ambiguous_request_and_session_pairs(self):
        bundle, client = await self.start()
        try:
            for sid, rid in [("c", "a__b"), ("b__c", "a")]:
                await self.create(client, sid)
                await self.send(client, sid, f"message for {sid}", rid)
                await bundle.bus.drain_until_idle()
                await bundle.brain.wait_for_memory_writes(sid)
            memory = bundle.store.open_memory()
            self.assertEqual({ep.session_id for ep in memory.list_recent_episodes()}, {"c", "b__c"})
            self.assertEqual((await client.delete("/api/sessions/b__c")).status_code, 200)
            self.assertEqual([ep.user_text for ep in memory.list_recent_episodes()], ["message for c"])
        finally:
            await self.stop(bundle, client)

    async def test_unlinked_legacy_web_memory_is_hidden_without_rewriting_old_rows(self):
        sid, rid = str(uuid4()), str(uuid4())
        eid = f"ep_{rid}__{sid}"
        bundle, client = await self.start()
        try:
            await self.create(client, "kept")
            engine = bundle.brain.memory_engine
            for scope in ("global", "organ:reader"):
                engine.ingest_episode(
                    session_id=sid, topic_id=f"{sid}::topic", sequence=1, namespace=scope,
                    user_text="GINKGO7436 shared.py", assistant_text="旧记录", episode_id=eid,
                )
            engine.ingest_episode(session_id="kept", topic_id="kept::topic", sequence=1,
                                  user_text="shared.py", assistant_text="保留", episode_id="other")
            engine.record_fact(src_id=f"workspace:{self.workspace.name}", relation="workspace_digest",
                               dst_id="ws_digest:legacy", fact_text="GINKGO7436")
            desktop = bundle.brain._context("kept").desktop
            desktop.pin_recalled_note(RecalledContextItem(None, "原文", "GINKGO7436", source_session_id=sid))
            bundle.brain._save_context("kept")
        finally:
            await self.stop(bundle, client)
        bundle, client = await self.start()
        try:
            memory = bundle.store.open_memory()
            self.assertEqual((await client.get(f"/api/memory/episodes/{eid}")).status_code, 404)
            self.assertFalse(memory.search_episodes_fts("GINKGO7436"))
            self.assertNotIn(eid, memory.list_episode_embeddings())
            self.assertIsNone(memory.get_topic_state(f"{sid}::topic"))
            self.assertIsNone(memory.get_node(f"ep:{eid}"))
            self.assertIsNone(memory.get_node("ws_digest:legacy"))
            self.assertIsNotNone(memory.get_node("ent:shared.py"))
            self.assertIsNotNone(memory.get_episode(eid, namespace="organ:reader"))
            self.assertEqual([ep.episode_id for ep in memory.list_recent_episodes()], ["other"])
            self.assertNotIn("GINKGO7436", str(memory.list_edges(include_historical=True)))
            self.assertNotIn("GINKGO7436", str(bundle.brain._context("kept").desktop.export_state()))
            self.assertNotIn("GINKGO7436", str(bundle.brain.get_latest_memory_context("kept")))
            with closing(sqlite3.connect(self.workspace / "data/brain.db")) as db:
                saved = db.execute("SELECT user_text FROM memory_episodes WHERE episode_id = ?", (eid,)).fetchone()
                self.assertEqual(saved, ("GINKGO7436 shared.py",))
            fresh = bundle.brain.memory_engine.record_fact(
                src_id=f"workspace:{self.workspace.name}", relation="workspace_digest",
                dst_id="ws_digest:rebuilt", fact_text="新摘要",
            )
            self.assertIsNotNone(memory.get_node(fresh.src_id))
        finally:
            await self.stop(bundle, client)
        bundle, client = await self.start()
        try:
            memory = bundle.store.open_memory()
            self.assertIsNone(memory.get_episode(eid))
            self.assertIsNotNone(memory.get_node(fresh.dst_id))
            self.assertIn(fresh.edge_id, [e.edge_id for e in memory.list_active_edges()])
        finally:
            await self.stop(bundle, client)

    async def test_delete_removes_session_memory_and_indexes_without_touching_other_scopes(self):
        bundle, client = await self.start()
        secret = "GINKGO7436"
        try:
            engine = bundle.brain.memory_engine
            for sid in ("s_1", "sx1"):
                await self.create(client, sid)
            for sid, namespace, text in (
                ("s_1", "global", f"决定采用 PostgreSQL，代号 {secret}，检查 shared.py"),
                ("sx1", "global", "保留 shared.py 中的记录"),
                ("s_1", "organ:reader", "独立专员记录"),
            ):
                engine.ingest_episode(session_id=sid, topic_id=f"{sid}::topic", sequence=1,
                                      user_text=text, assistant_text="已记录", episode_id=f"ep_{sid}", namespace=namespace)
            engine.record_fact(src_id=f"workspace:{self.workspace.name}", relation="workspace_rules",
                               dst_id="ws_rules:derived", fact_text=secret)
            self.assertTrue(bundle.store.open_memory().search_episodes_fts(secret))
            response = await client.delete("/api/sessions/s_1")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual((await client.get("/api/memory/episodes/ep_s_1")).status_code, 404)
            self.assertEqual((await client.delete("/api/sessions/s_1")).status_code, 404)
        finally:
            await self.stop(bundle, client)
        bundle, client = await self.start()
        try:
            memory = bundle.store.open_memory()
            self.assertIsNone(memory.get_topic_state("s_1::topic"))
            self.assertIsNone(memory.get_node("ep:ep_s_1"))
            self.assertIsNone(memory.get_node("ws_rules:derived"))
            self.assertFalse(memory.search_episodes_fts(secret))
            self.assertIsNotNone(memory.get_node("ent:shared.py"))
            self.assertIsNotNone(memory.get_episode("ep_sx1"))
            self.assertIsNotNone(memory.get_episode("ep_s_1", namespace="organ:reader"))
            self.assertFalse(any(e.source_episode_id == "ep_s_1" for e in memory.list_edges(include_historical=True)))
            context = bundle.brain.memory_engine.assemble_context(session_id="sx1", topic_id="sx1::topic", query=secret)
            self.assertNotIn(secret, str(context.to_dict()))
        finally:
            await self.stop(bundle, client)

    async def test_delete_waits_for_background_ingest_and_clears_reused_session(self):
        bundle, client = await self.start()
        gate = threading.Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        engine = bundle.brain.memory_engine
        original = engine.ingest_episode

        def ingest(**values):
            loop.call_soon_threadsafe(started.set)
            gate.wait(3)
            return original(**values)

        async def reply(desktop):
            return BrainDecision(ActionType.REPLY_NOW, "已记录")

        bundle.brain._llm.decide = reply
        try:
            with patch.object(engine, "ingest_episode", side_effect=ingest):
                await self.create(client, "reused")
                await self.send(client, "reused", "银杏项目代号 GINKGO7436", "memo")
                await bundle.bus.drain_until_idle()
                await asyncio.wait_for(started.wait(), 2)
                deleting = asyncio.create_task(client.delete("/api/sessions/reused"))
                done, _ = await asyncio.wait({deleting}, timeout=0.1)
                gate.set()
                self.assertEqual((await deleting).status_code, 200)
                self.assertFalse(done, "DELETE returned before the pending writer finished")
            await self.create(client, "reused")
            self.assertIsNone(engine.fetch_episode("ep_memo__reused"))
            self.assertNotIn("GINKGO7436", str(bundle.brain.get_latest_memory_context("reused")))
            self.assertNotIn("reused", bundle.brain._contexts)
        finally:
            gate.set()
            await self.stop(bundle, client)

    async def test_delete_rejects_inflight_work_until_stopped(self):
        bundle, client = await self.start()
        ready, release = asyncio.Event(), asyncio.Event()

        async def waiting(desktop):
            ready.set()
            await release.wait()
            return BrainDecision(ActionType.REPLY_NOW, "收到")

        bundle.brain._llm.decide = waiting
        try:
            await self.create(client, "keep")
            await self.send(client, "keep", "进行中")
            await asyncio.wait_for(ready.wait(), 2)
            self.assertEqual((await client.delete("/api/sessions/keep")).status_code, 409)
            self.assertEqual(len(await self.turns(client, "keep")), 1)
        finally:
            release.set()
            await bundle.bus.drain_until_idle()
            await self.stop(bundle, client)

    async def test_nightly_replay_ignores_deleted_turns_even_if_session_id_is_reused(self):
        bundle, client = await self.start()
        try:
            await self.create(client, "privacy")
            await self.send(client, "privacy", "银杏项目代号 GINKGO7436", "private")
            await bundle.bus.drain_until_idle()
            self.assertEqual((await client.delete("/api/sessions/privacy")).status_code, 200)
            await self.create(client, "privacy")
            bundle.consolidator._api_key = "offline-test"
            with patch("human_agent.adapters.sleep.consolidator.worker.AsyncOpenAI") as model:
                model.side_effect = AssertionError("deleted prompt would have reached the sleep model")
                await bundle.consolidator._distill_from_episodic_logs()
                model.assert_not_called()
        finally:
            await self.stop(bundle, client)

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
                self.assertEqual(completed["tasks"][0]["acceptance"]["outcome"], "unknown")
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

    async def test_specialist_note_persists_and_replays_in_feed(self) -> None:
        bundle, client = await self.start()
        release = asyncio.Event()

        async def decide(_desktop):
            return BrainDecision(ActionType.DISPATCH_ORGAN, "正在查看", "organ_search_eyes", "读取 sprint.md")

        async def execute(ticket):
            def emit(entry):
                bundle.brain.report_task_stream(ticket.task_id, ticket.organ_id, entry)

            emit({"kind": "note", "id": "note-1", "text": "先核对工作区文件。"})
            emit({"id": "read-1", "tool": "read", "title": "读取文件", "detail": "sprint.md", "kind": "tool_start"})
            await release.wait()
            emit({"id": "read-1", "tool": "read", "title": "读取文件", "detail": "sprint.md", "kind": "tool_end", "status": "done"})
            return OrganResult(ticket.task_id, ticket.organ_id, True, "已核对完成")

        try:
            bundle.brain._llm.decide = decide
            bundle.brain._organs["organ_search_eyes"].execute = execute
            await self.create(client, "notes")
            async with AsyncExitStack() as stack:
                response = await stack.enter_async_context(client.stream("GET", "/api/workspace/events", params={
                    "session_id": "notes",
                }))
                response.raise_for_status()
                lines = response.aiter_lines()
                await next_event(lines, "snapshot")
                await self.send(client, "notes", "读取 sprint.md")
                note_ev = (await next_event(lines, "organ_stream"))["payload"]
                self.assertEqual(note_ev["kind"], "note")
                self.assertEqual(note_ev["feed_item"]["kind"], "note")
                self.assertEqual(note_ev["feed_item"]["title"], "先核对工作区文件。")
                self.assertEqual(note_ev["feed_item"]["text"], "先核对工作区文件。")
                release.set()
                while True:
                    completed = await next_event(lines, "turn")
                    if completed["tasks"] and completed["tasks"][0]["status"] == "completed":
                        break
            turn, = await self.turns(client, "notes")
            feed = turn["tasks"][0]["feed"]
            self.assertEqual([(item["kind"], item.get("text", item["title"])) for item in feed], [
                ("note", "先核对工作区文件。"),
                ("tool", "读取文件"),
            ])
        finally:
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
        with closing(sqlite3.connect(old_db)) as db, db:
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
                running = (await client.get("/api/state?session_id=owner")).json()["status"]["brain_state"]
                self.assertEqual(running["phase"], "running")
                self.assertEqual(running["root"], turn["tasks"][0]["task_id"])
                self.assertEqual(running["pending"][0]["root"], running["root"])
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
                held = (await client.get("/api/state?session_id=owner")).json()["status"]["brain_state"]
                self.assertEqual(held["phase"], "held")
                self.assertEqual(held["pending"][0]["phase"], "held")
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
            refreshed = (await client.get("/api/state?session_id=owner")).json()["status"]["brain_state"]
            self.assertEqual(refreshed["phase"], "completed")
            self.assertEqual(refreshed["outcome"], "unknown")
            self.assertIsNone(refreshed["first_pass"])
            self.assertEqual(refreshed["pending"], [])
            separate = (await client.get("/api/state?session_id=other")).json()["status"]["brain_state"]
            self.assertEqual(separate["phase"], "answered")
            self.assertFalse(separate["root"])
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
