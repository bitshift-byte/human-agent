"""Conversation recall across topics, sessions, and restarts."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from openai.types.chat import ChatCompletionMessage

from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages, build_tools, parse_response
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    ActionType, ActivatedNode, ActiveTaskItem, BrainDecision, ChatReply, ChatTurn, DesktopSnapshot, EventKind,
    NeuralEvent, Neuron, NeuronType, OrganResult, RecallRequest, RecalledContextItem, SessionSummary, SignalLamp,
    TopicRouteDecision,
)
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import DesktopBuilder, SupervisorBrain


OVERVIEW = "# Human Agent 项目概览\n总管负责理解意图，小脑负责组织依赖，脊髓负责拦截高风险操作。"
FOLLOW_UP = "解释详细一点，能画 html 图来讲解吗？"
THIRD = "把刚才提到的核心模块再细化一下"


def build(builder: DesktopBuilder, text: str, route: TopicRouteDecision | None = None) -> DesktopSnapshot:
    return builder.build(text, [], [], {}, route=route)


def reply(text: str = "收到。") -> BrainDecision:
    return BrainDecision(ActionType.REPLY_NOW, text)


def recall(**kwargs) -> BrainDecision:
    return BrainDecision(ActionType.RECALL_CONVERSATION, "", recall_request=RecallRequest(**kwargs))


def completion(*calls: tuple[str, dict], text: str | None = None) -> ChatCompletionMessage:
    return ChatCompletionMessage.model_validate({
        "role": "assistant", "content": text,
        "tool_calls": [{
            "id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)},
        } for i, (name, args) in enumerate(calls)],
    })


class RecallContractTests(unittest.TestCase):
    def test_session_directory_and_recall_source_are_serialized(self):
        from human_agent.contracts import cjk_fts_tokens

        snapshot = build(DesktopBuilder(), "继续")
        snapshot.recent_sessions = [SessionSummary("old", "优化检查", "2026-12-06T08:00:00Z", "检查完成")]
        snapshot.recalled_notes = [RecalledContextItem(None, "优化检查", "结论", source_session_id="old",
                                                       artifact_paths=["data/logs/report.md"])]
        payload = snapshot.to_dict()
        self.assertEqual(payload["recent_sessions"][0]["session_id"], "old")
        self.assertEqual(payload["recalled_notes"][0]["source_session_id"], "old")
        self.assertEqual(payload["recalled_notes"][0]["artifact_paths"], ["data/logs/report.md"])
        self.assertEqual((RecallRequest().session_id, RecallRequest().scope), (None, "auto"))
        self.assertEqual(cjk_fts_tokens("项目优化 V19"), ["项目", "目优", "优化", "v19"])


class DesktopRecallTests(unittest.TestCase):
    def test_implicit_followups_keep_recent_specialist_result_even_with_a_new_concept(self):
        builder = DesktopBuilder()
        topic = build(builder, "请检索项目的架构概览").topic_id
        builder.append_turn("user", "请检索项目的架构概览", topic_id=topic)
        builder.append_turn("assistant", OVERVIEW, topic_id=topic)

        diagram = ActivatedNode(Neuron("diagram", NeuronType.CONCEPT, "HTML 图", [], "制图"), 1.0)
        for text in (FOLLOW_UP, "嗯？刚刚的话题你忘记了吗？"):
            with self.subTest(text=text):
                desktop = builder.build(text, [], [diagram], {})
                self.assertEqual(desktop.topic_id, topic)
                self.assertIn(OVERVIEW, [turn["content"] for turn in desktop.recent_turns])
                self.assertEqual(desktop.topic_title, "Human Agent 项目概览")

    def test_directory_contains_only_five_lru_labels_and_short_single_line_summaries(self):
        builder = DesktopBuilder()
        ids = []
        for index in range(7):
            topic = build(builder, "换个话题").topic_id
            ids.append(topic)
            builder.append_turn("user", f"主题 {index}")
            builder.append_turn("assistant", f"# 主题 {index}\n" + "内容较长\n" * 25)
        builder.switch_to_topic(ids[0])
        snapshot = build(builder, "再解释一下")

        self.assertEqual([item.topic_id for item in snapshot.other_topics], list(reversed(ids[-5:])))
        for item in snapshot.other_topics:
            self.assertTrue(item.topic.startswith("主题 "))
            self.assertLessEqual(len(item.last_assistant), 40)
            self.assertNotIn("\n", item.last_assistant)
        messages = build_messages(snapshot)
        prompt = "\n".join(message["content"] for message in messages)
        self.assertIn("【本会话其他近期话题目录（如需细节请调用 recall_conversation）】", prompt)
        self.assertIn(f"{ids[-1]} | 主题 6 | ", prompt)

    def test_local_history_recency_and_keyword_search_across_interleaved_topics(self):
        builder = DesktopBuilder()
        a = build(builder, "第一个事项").topic_id
        builder.append_turn("user", "先讨论第一份资料")
        builder.append_turn("assistant", "第一份包含红色签章")
        b = build(builder, "换个话题，讨论另一份资料").topic_id
        builder.append_turn("user", "第二份资料在哪里")
        builder.append_turn("assistant", "第二份在附件里")
        builder.append_turn("user", "第一份还有什么内容", topic_id=a)
        builder.append_turn("assistant", "第一份另有保险条款", topic_id=a)
        build(builder, "换个话题，进入新的检查")

        source, recent, _ = builder.recall_local(RecallRequest(recent_n=2))
        self.assertIsNone(source)
        self.assertEqual([row["assistant_reply_summary"] for row in recent], ["第一份另有保险条款", "第二份在附件里"])
        source, found, _ = builder.recall_local(RecallRequest(query="红色签章"))
        self.assertEqual((source, found[0]["user_text"]), (a, "先讨论第一份资料"))
        source, found, _ = builder.recall_local(RecallRequest(query="第一份，红色签章"))
        self.assertEqual((source, found[0]["user_text"]), (a, "先讨论第一份资料"))
        self.assertEqual(builder.recall_local(RecallRequest(topic_id=b))[0], b)
        self.assertEqual(builder.recall_local(RecallRequest(topic_id=b, query="红色签章"))[:2], (None, []))

    def test_late_specialist_result_remains_retrievable_after_an_interleaved_greeting(self):
        builder = DesktopBuilder()
        topic = build(builder, "检索概览").topic_id
        builder.append_turn("user", "检索概览", request_id="work")
        builder.append_turn("assistant", "已接单", request_id="work")
        builder.append_turn("user", "你好！", request_id="greeting")
        builder.append_turn("assistant", "你好", request_id="greeting")
        builder.append_turn("assistant", OVERVIEW, topic_id=topic, request_id="work")
        build(builder, "换个话题，检查依赖")

        source, rows, _ = builder.recall_local(RecallRequest(query="小脑"))
        self.assertEqual(source, topic)
        self.assertEqual(rows[0]["user_text"], "检索概览")
        self.assertIn(OVERVIEW, rows[0]["assistant_reply_summary"])

    def test_local_keywords_keep_numbered_references_literal(self):
        builder = DesktopBuilder()
        build(builder, "请定位条款")
        builder.append_turn("assistant", "补充条款写在第20页。")
        self.assertEqual(builder.recall_local(RecallRequest(query="第2页"))[:2], (None, []))

    def test_unnamed_recall_excludes_visible_window_but_named_lookup_can_see_it(self):
        builder = DesktopBuilder()
        topic = build(builder, "定位审计记录").topic_id
        builder.append_turn("user", "审计记录在哪里", request_id="audit")
        builder.append_turn("assistant", "审计编号是 AUD-7。", request_id="audit")
        self.assertEqual(builder.recall_local(RecallRequest(query="AUD-7"))[:2], (None, []))
        source, rows, _ = builder.recall_local(RecallRequest(topic_id=topic, query="AUD-7"))
        self.assertEqual(source, topic)
        self.assertIn("AUD-7", rows[0]["assistant_reply_summary"])

    def test_pins_distinguish_sessions_and_restore_artifacts_and_legacy_defaults(self):
        builder = DesktopBuilder()
        topic = build(builder, "跟进报告").topic_id
        builder.pin_recalled_note(RecalledContextItem(None, "旧笔记", "旧结论"))
        for source in ("older", "old"):
            builder.pin_recalled_note(RecalledContextItem(
                None, "同名会话", "检查完成", source_session_id=source,
                artifact_paths=[f"artifacts/{source}-{n}.md" for n in range(6)],
            ))
        state = builder.export_state()
        old_pin = state["recalled_notes"][topic][0]
        old_pin.pop("source_session_id")
        old_pin.pop("artifact_paths")
        restored = DesktopBuilder()
        restored.restore_state(state)
        pins = build(restored, "继续").recalled_notes
        self.assertEqual([note.source_session_id for note in pins], [None, "older", "old"])
        self.assertEqual([len(note.artifact_paths) for note in pins], [0, 5, 5])

    def test_pins_are_bounded_deduplicated_and_cleared_on_eviction(self):
        builder = DesktopBuilder()
        topic = build(builder, "项目背景").topic_id
        builder.append_turn("user", "项目背景")
        for label in "甲乙丙丁":
            builder.pin_recalled_note(RecalledContextItem("source", label, "内容" * 500))
        builder.pin_recalled_note(RecalledContextItem("source", "乙", "更新的原始结论"))
        notes = build(builder, "继续").recalled_notes
        self.assertEqual([note.label for note in notes], ["丙", "丁", "乙"])
        self.assertEqual([len(note.summary) for note in notes[:2]], [600, 600])
        self.assertEqual(notes[-1].summary, "更新的原始结论")
        for count in range(12):
            build(builder, f"换个话题，第 {count} 个无关题目")
            builder.append_turn("user", "新主题")
        self.assertFalse(builder.switch_to_topic(topic))
        self.assertNotIn(topic, builder.export_state()["recalled_notes"])

    def test_old_state_without_pins_restores_blank_legacy_topic(self):
        builder = DesktopBuilder()
        builder.restore_state(json.loads('''{
            "topic": "", "needs_input_topic": null, "anchors": [],
            "topics": [["", [{"role": "assistant", "content": "旧答复"}]]]
        }'''))
        snapshot = build(builder, "继续")
        self.assertEqual(snapshot.topic_id, "topic_legacy")
        self.assertEqual(snapshot.recalled_notes, [])
        self.assertEqual(snapshot.recent_turns, [{"role": "assistant", "content": "旧答复"}])


class RecallToolTests(unittest.TestCase):
    def setUp(self):
        self.desktop = build(DesktopBuilder(), FOLLOW_UP)

    def test_native_recall_is_a_single_validated_read(self):
        tools = {tool["function"]["name"] for tool in build_tools(self.desktop)}
        self.assertIn("recall_conversation", tools)
        decision = parse_response(completion(("recall_conversation", {
            "topic_id": " overview ", "query": "小脑", "recent_n": 6, "mode": "pin_note",
        })), self.desktop)
        self.assertEqual(decision.action, ActionType.RECALL_CONVERSATION)
        self.assertEqual(decision.reply_text, "")
        self.assertEqual(decision.recall_request, RecallRequest("overview", "小脑", 6, "pin_note"))
        for args in ({"query": "  "}, {"recent_n": 0}, {"recent_n": 7}, {"recent_n": "3"},
                     {"mode": "write"}, {"session_id": " "}, {"scope": "global"}):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "recall_conversation"):
                parse_response(completion(("recall_conversation", args)), self.desktop)
        with self.assertRaisesRegex(ValueError, "recall_conversation"):
            parse_response(completion(("recall_conversation", {}), ("dispatch_organ", {})), self.desktop)

    def test_cross_session_tool_args_and_prompt_expose_provenance_on_demand(self):
        decision = parse_response(completion(("recall_conversation", {
            "session_id": " other ", "scope": "workspace", "query": "优化",
        })), self.desktop)
        self.assertEqual(decision.recall_request, RecallRequest(query="优化", session_id="other", scope="workspace"))
        path = "data/logs/task_1f51ed3ebbb44bd5_report.md"
        self.desktop.recent_sessions = [SessionSummary("other", "检查项目", "2026-12-06T08:00:00Z", "完成检查", [path])]
        prompt = "\n".join(message["content"] for message in build_messages(self.desktop))
        self.assertIn("【工作区近期其他会话目录】", prompt)
        self.assertIn("独立新问题请忽略", prompt)
        self.assertIn("other | 检查项目", prompt)
        self.assertNotIn(path, prompt)
        self.desktop.recalled_notes = [RecalledContextItem(None, "检查项目", "首项结论", artifact_paths=[path])]
        prompt = "\n".join(message["content"] for message in build_messages(self.desktop))
        self.assertIn(f'"关联文件": ["{path}"]', prompt)
        self.desktop.current_input = "你好！"
        prompt = "\n".join(message["content"] for message in build_messages(self.desktop))
        self.assertNotIn("近期其他会话目录", prompt)
        self.assertNotIn(path, prompt)

    def test_missing_history_claim_triggers_lookup_before_becoming_a_reply(self):
        for text in ("我没有看到你之前想了解的内容。", "抱歉，我好像没看到刚才那段对话。"):
            with self.subTest(text=text):
                decision = parse_response(completion(text=text), self.desktop)
                self.assertEqual(decision.action, ActionType.RECALL_CONVERSATION)
                self.assertEqual(decision.recall_request, RecallRequest())

    def test_requested_literal_output_does_not_trigger_recall(self):
        text = "我没有看到之前的对话"
        for request in (f"请原样输出这句话：{text}", '请把 “I did not see the previous conversation” 翻译成中文，只输出译文。'):
            with self.subTest(request=request):
                self.desktop.current_input = request
                decision = parse_response(completion(text=text), self.desktop)
                self.assertEqual((decision.action, decision.reply_text), (ActionType.REPLY_NOW, text))

    def test_user_quoting_a_history_denial_and_requesting_lookup_still_triggers_recall(self):
        text = "我没有看到之前的对话。"
        self.desktop.current_input = f"你刚才说‘{text}’，能重新查一下吗？"
        decision = parse_response(completion(text=text), self.desktop)
        self.assertEqual(decision.action, ActionType.RECALL_CONVERSATION)

    def test_after_recall_is_disabled_the_schema_and_decoder_disallow_it(self):
        self.desktop.recall_available = False
        self.assertNotIn("recall_conversation", [tool["function"]["name"] for tool in build_tools(self.desktop)])
        with self.assertRaisesRegex(ValueError, "recall_conversation"):
            parse_response(completion(("recall_conversation", {})), self.desktop)


class Model:
    provider_name = "scripted"

    def __init__(self, decide, route=None):
        self._decide = decide
        self._route = route
        self.desktops: list[DesktopSnapshot] = []

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        self.desktops.append(desktop)
        return self._decide(desktop)

    async def route_topic(self, text, topics):
        return self._route(text, topics) if self._route else None


class OverviewSpecialist:
    organ_id = "overview"
    display_name = "检索专员"
    core_summary = "整理项目概览"
    skill_doc_path = None
    trigger_cues = ["项目概览"]

    async def execute(self, ticket):
        return OrganResult(ticket.task_id, self.organ_id, True, OVERVIEW)


class SearchSpecialist(OverviewSpecialist):
    organ_id = "organ_search_eyes"

    def __init__(self):
        self.tickets = []
        self.finished = asyncio.Event()

    async def execute(self, ticket):
        self.tickets.append(ticket)
        self.finished.set()
        return await super().execute(ticket)


class SupervisorRecallTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "brain.db"
        self.events = []
        self.graph = None
        self.addAsyncCleanup(self.stop)

    async def start(self, model):
        self.graph = SQLiteGraphStore(self.db_path)
        self.history = self.graph.open_conversations()
        self.bus = NerveBus()
        self.bus.tap(self.events.append)
        self.brain = SupervisorBrain(self.bus, self.graph, model, conversations=self.history)
        self.bus.start()
    async def stop(self):
        if self.graph is not None:
            await self.brain.stop()
            await self.bus.stop()
            self.graph.close()
            self.graph = None

    async def send(self, text, request_id, session="main"):
        self.history.create_session(session)
        self.history.add_turn(ChatTurn(session, request_id, text))
        await self.bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
            "session_id": session, "request_id": request_id, "text": text,
        }))
        await self.bus.drain_until_idle()
        return [event.payload["text"] for event in self.events
                if event.kind == EventKind.BRAIN_REPLY and event.payload.get("reply_to") == request_id]

    def saved_turn(self, session, request, user, answer, *, artifacts=()):
        self.history.create_session(session)
        turn, _ = self.history.add_turn(ChatTurn(session, request, user))
        turn.status = "replied"
        turn.replies = [ChatReply(request, answer, turn.created_at, "yellow")]
        if artifacts:
            turn.tasks = [ActiveTaskItem("report", "overview", "检索专员", "检查完成", status="completed",
                                         artifact_paths=list(artifacts))]
        self.history.save_turn(turn)
        return turn

    async def test_forced_new_bucket_recalls_switches_and_writes_both_turns_to_original_topic(self):
        def decide(desktop):
            if desktop.current_input == "请检索项目概览":
                return BrainDecision(ActionType.DISPATCH_ORGAN, "稍等。", target_organ="overview")
            if desktop.current_input == FOLLOW_UP and not desktop.recent_turns:
                return recall(topic_id=model.desktops[0].topic_id)
            return reply("小脑负责依赖编排。")

        def route(text, topics):
            if text == FOLLOW_UP:
                return TopicRouteDecision("new")
            return TopicRouteDecision("continue", next(item.topic_id for item in topics if item.is_current))

        model = Model(decide, route)
        await self.start(model)
        self.brain.register_organ(OverviewSpecialist())
        finished = asyncio.Event()
        unsubscribe = self.bus.tap(lambda event: finished.set() if event.kind == EventKind.ORGAN_RESULT else None)
        await self.send("请检索项目概览", "first")
        await asyncio.wait_for(finished.wait(), 3)
        await self.bus.drain_until_idle()
        unsubscribe()
        await self.send(FOLLOW_UP, "second")
        original, empty, restored = model.desktops
        self.assertEqual(empty.recent_turns, [])
        self.assertNotEqual(empty.topic_id, original.topic_id)
        self.assertEqual([item.topic_id for item in empty.other_topics], [original.topic_id])
        self.assertEqual(restored.topic_id, original.topic_id)
        self.assertIn(OVERVIEW, [message["content"] for message in restored.recent_turns])
        saved = self.history.get_context("main")["desktop"]
        self.assertEqual(saved["topic"], original.topic_id)
        self.assertEqual([item[0] for item in saved["topics"]], [original.topic_id])

        await self.stop()
        restarted = Model(decide, route)
        await self.start(restarted)
        await self.send(THIRD, "third")
        only, = restarted.desktops
        self.assertEqual(only.topic_id, original.topic_id)
        self.assertTrue({OVERVIEW, FOLLOW_UP}.issubset(message["content"] for message in only.recent_turns))

    async def test_known_topic_switch_recovers_original_history_after_keyword_miss(self):
        def decide(desktop):
            if desktop.other_topics and not desktop.recent_turns and not desktop.recall_notice:
                return recall(topic_id=desktop.other_topics[0].topic_id, query="尚未生成的 HTML", mode="switch_topic")
            return reply(OVERVIEW)

        model = Model(decide, lambda _text, _topics: TopicRouteDecision("new"))
        await self.start(model)
        await self.send("请解释项目架构", "original")
        await self.send(FOLLOW_UP, "misrouted")
        original, empty, restored = model.desktops
        self.assertNotEqual(original.topic_id, empty.topic_id)
        self.assertEqual(restored.topic_id, original.topic_id)
        self.assertIn(OVERVIEW, [turn["content"] for turn in restored.recent_turns])
        self.assertIn("未命中关键词", restored.recall_notice)

    async def test_named_topic_switch_with_archived_detail_pins_it_in_the_original_topic(self):
        def decide(desktop):
            if desktop.other_topics and not desktop.recent_turns and not desktop.recall_notice:
                return recall(topic_id=desktop.other_topics[0].topic_id, query="BK-404", mode="switch_topic")
            return reply(OVERVIEW)

        model = Model(decide, lambda _text, _topics: TopicRouteDecision("new"))
        await self.start(model)
        self.saved_turn("main", "archived", "项目审批", "原项目的审批号是 BK-404。")
        await self.send("请解释项目架构", "original")
        await self.send(FOLLOW_UP, "misrouted")
        original, empty, restored = model.desktops
        self.assertNotEqual(original.topic_id, empty.topic_id)
        self.assertEqual(restored.topic_id, original.topic_id)
        self.assertIn(OVERVIEW, [turn["content"] for turn in restored.recent_turns])
        pin, = restored.recalled_notes
        self.assertIsNone(pin.source_topic_id)
        self.assertIn("BK-404", pin.summary)
        self.assertEqual(self.history.get_context("main")["desktop"]["topic"], original.topic_id)

    async def test_cross_topic_pin_survives_sqlite_restart_and_disappears_in_new_topic(self):
        def decide(desktop):
            if desktop.current_input == "先讨论采购配置":
                return reply("项目采用三段验收，最终阈值是 CB-719。")
            if desktop.current_input == "训练材料也要按之前的验收阈值调整" and not desktop.recalled_notes:
                return recall(query="CB-719", mode="pin_note")
            return reply("继续处理训练材料。")

        await self.start(Model(decide))
        await self.send("先讨论采购配置", "a")
        await self.send("换个话题，设计训练材料", "b")
        await self.send("训练材料也要按之前的验收阈值调整", "cite")
        saved = self.history.get_context("main")["desktop"]
        pinned_topic = saved["topic"]
        notes, = saved["recalled_notes"][pinned_topic]
        self.assertIn("CB-719", notes["summary"])

        await self.stop()
        restarted = Model(decide)
        await self.start(restarted)
        await self.send("再说说怎么调整", "after")
        await self.send("换个话题，规划下个月的日程", "new")
        await self.send("再说说怎么调整", "separate", "other-session")
        same, new, other = restarted.desktops
        self.assertEqual(same.topic_id, pinned_topic)
        self.assertIn("CB-719", same.recalled_notes[0].summary)
        prompt = "\n".join(item["content"] for item in build_messages(same))
        self.assertLess(prompt.index("【已回查挂载的背景上下文】"), prompt.index('"recent_turns"'))
        self.assertNotEqual(new.topic_id, pinned_topic)
        self.assertEqual(new.recalled_notes, [])
        self.assertEqual((other.recalled_notes, other.other_topics), ([], []))

    async def test_sqlite_keyword_search_ranks_matches_and_excludes_pending_and_other_sessions(self):
        await self.start(Model(lambda _: reply()))
        self.saved_turn("main", "old", "查找 Atlas_% 记录", "Atlas_% 记录已确认")
        self.saved_turn("main", "later", "文档内容是什么", "包含 atlas_% 标记")
        self.saved_turn("main", "unrelated", "这里是什么", "不含该标记")
        self.saved_turn("other", "private", "atlas_% 隔壁会话", "与本会话无关")
        self.history.add_turn(ChatTurn("main", "pending", "继续搜索 Atlas_%"))

        self.assertEqual([row["user_text"] for row in self.history.search_session_turns("main", "atlas_%")],
                         ["查找 Atlas_% 记录", "文档内容是什么"])
        self.assertEqual([row["user_text"] for row in self.history.search_session_turns("main", "Atlas_%，确认")],
                         ["查找 Atlas_% 记录"])
        self.assertEqual(self.history.search_session_turns("main", "Atlas_% DAN-404"), [])
        self.assertEqual(self.history.search_session_turns("main", "不存在"), [])
        self.assertEqual([row["user_text"] for row in self.history.search_session_turns("main", limit=2)],
                         ["这里是什么", "文档内容是什么"])

    async def test_sqlite_fallback_pins_deep_reply_match_without_a_live_topic(self):
        model = Model(lambda desk: reply("旧版本是 V19。") if desk.recalled_notes else recall(query="V19 规格"))
        await self.start(model)
        self.saved_turn("main", "old", "最早的规格文档是什么？", "详细前言" * 180 + "版本 V19 已验收。")
        self.saved_turn("private", "old", "隔壁会话", "V19 与私密码 X00")
        answers = await self.send("上次说的 V19 版本是什么？", "from-sqlite")

        self.assertEqual(answers, ["旧版本是 V19。"])
        pin, = model.desktops[-1].recalled_notes
        self.assertIsNone(pin.source_topic_id)
        self.assertIn("V19 已验收", pin.summary)
        self.assertNotIn("X00", pin.summary)
        self.assertLessEqual(len(pin.summary), 600)

    async def test_sqlite_search_keeps_numbered_references_and_unicode_words_literal(self):
        await self.start(Model(lambda _: reply()))
        self.saved_turn("main", "page", "附件条款在哪里", "补充条款在第20页。")
        self.saved_turn("main", "name", "路名是什么", "名字是 Straße。")
        self.assertEqual(self.history.search_session_turns("main", "第2页"), [])
        for keyword in ("Straße", "STRASSE"):
            with self.subTest(keyword=keyword):
                rows = self.history.search_session_turns("main", keyword)
                self.assertEqual([row["user_text"] for row in rows], ["路名是什么"])

    async def test_workspace_bigrams_and_directory_retrieve_only_substantive_replies(self):
        await self.start(Model(lambda _: reply()))
        report = "data/logs/task_1f51ed3ebbb44bd5_report.md"
        self.saved_turn("old", "report", "这个项目有哪些地方可以优化？",
                        f"优先减少重复查询。见 `{report}` 和 [指标](artifacts/metrics.csv)。", artifacts=[report])
        self.saved_turn("echo", "miss", "优化任务在哪？", "抱歉，我这边没有查到刚才的优化任务记录。")
        self.saved_turn("echo", "clarify", "你找一下？", "你指的是哪项内容？给我一个标题或关键词，我可以接着查。")
        self.saved_turn("echo", "english", "What did we do before?", "Sorry, I cannot see our previous conversation.")
        self.saved_turn("hello", "hello", "你好！", "你好，有什么可以帮你？")
        self.history.create_session("pending")
        self.history.add_turn(ChatTurn("pending", "queued", "项目优化建议"))

        rows = self.history.search_workspace_turns(exclude_session_id="echo", query="项目优化建议")
        hit, = rows
        self.assertEqual(hit["session_id"], "old")
        self.assertEqual(hit["artifact_paths"], [report, "artifacts/metrics.csv"])
        self.assertIn("重复查询", hit["assistant_reply_summary"])
        self.assertTrue(hit["created_at"])
        self.assertEqual(self.history.search_session_turns("old", "优化任务")[0]["artifact_paths"], hit["artifact_paths"])
        self.assertEqual(self.history.search_workspace_turns(query="metrics.csv")[0]["session_id"], "old")
        self.assertEqual([row["session_id"] for row in self.history.search_workspace_turns()], ["old"])
        self.assertEqual(self.history.search_workspace_turns(exclude_session_id="old"), [])
        self.assertEqual(self.history.search_workspace_turns(target_session_id="echo", query="优化"), [])
        self.assertEqual(self.history.search_workspace_turns(query="previous conversation"), [])
        summary, = self.history.list_recent_session_summaries()
        self.assertEqual((summary.session_id, summary.title), ("old", hit["session_title"]))
        self.assertLessEqual(len(summary.title), 24)
        self.assertLessEqual(len(summary.last_summary), 48)

    async def test_workspace_fts_keeps_literal_references_in_mixed_queries(self):
        await self.start(Model(lambda _: reply()))
        self.saved_turn("older", "ok", "条款与名字", "检查PDF第2页内容，包含 Straße、scan() 和 Atlas_% 标记。")
        self.saved_turn("newer", "other", "条款与名字", "第20页包含 Straßen、scan 和 Atlas_X 标记。")
        for query in ("第2页 条款", "第 2 页 条款", "STRASSE 名字", "Atlas_% 条款", "scan() 条款"):
            with self.subTest(query=query):
                rows = self.history.search_workspace_turns(query=query)
                self.assertEqual([row["session_id"] for row in rows], ["older"])
        self.saved_turn("older", "date", "架构讨论", "2026-12-05架构讨论记录。")
        self.saved_turn("newer", "date", "架构讨论", "2026-11-05架构讨论记录。")
        self.assertEqual([row["session_id"] for row in self.history.search_workspace_turns(query="2026-12-05架构")],
                         ["older"])

    async def test_weak_local_task_keyword_does_not_block_the_matching_workspace_report(self):
        model = Model(lambda desk: reply() if desk.recall_notice else recall(query="优化任务"))
        await self.start(model)
        self.saved_turn("local", "other", "远程任务失败", "需要重试调度。")
        self.saved_turn("old", "report", "项目优化任务", "应减少重复查询。")
        await self.send("刚才优化的是什么？", "recall", "local")
        note, = model.desktops[-1].recalled_notes
        self.assertEqual(note.source_session_id, "old")
        self.assertIn("应减少重复查询", note.summary)

    async def test_replied_ack_is_hidden_until_its_task_finishes(self):
        await self.start(Model(lambda _: reply()))
        turn = self.saved_turn("busy", "work", "审计项目", "我去查。")
        task = ActiveTaskItem("in_progress", "overview", "检索专员", "等待审批", status="held")
        turn.tasks = [task]
        self.history.save_turn(turn)
        self.assertEqual(self.history.search_workspace_turns(query="审计"), [])
        self.assertEqual(self.history.list_recent_session_summaries(), [])
        task.status = "completed"
        task.artifact_paths = ["data/logs/audit.md"]
        task.final_text = "审计完成，验收号是 KJ-5087。"
        self.history.save_turn(turn)
        self.assertEqual(self.history.search_workspace_turns(query="KJ-5087")[0]["artifact_paths"], ["data/logs/audit.md"])
        self.assertIn("KJ-5087", self.history.list_recent_session_summaries()[0].last_summary)

    async def test_free_form_dispatch_line_is_not_recalled_as_an_answer(self):
        await self.start(Model(lambda _: reply()))
        turn = self.saved_turn("worded", "work", "审计项目", "我先翻一遍依赖清单，再核对许可证。")
        turn.replies[0].dispatched_task_id = "audit"
        turn.tasks = [ActiveTaskItem("audit", "overview", "检索专员", "检查完成", status="completed", final_text="验收号是 KJ-5087。")]
        self.history.save_turn(turn)
        hit = self.history.search_workspace_turns(query="审计")[0]
        self.assertEqual(hit["assistant_reply_summary"], "验收号是 KJ-5087。")
        self.assertEqual(self.history.search_workspace_turns(query="许可证"), [])

    async def test_interrupted_task_ack_is_not_indexed_after_restart(self):
        await self.start(Model(lambda _: reply()))
        turn = self.saved_turn("unfinished", "work", "扫描项目", "交给检索专员处理。")
        turn.tasks = [ActiveTaskItem("interrupted", "overview", "检索专员", "正在检查", status="running")]
        self.history.save_turn(turn)
        self.history.interrupt_unfinished()
        self.assertEqual(self.history.search_workspace_turns(query="扫描"), [])
        self.assertEqual(self.history.list_recent_session_summaries(), [])

    async def test_workspace_ranks_an_optimization_report_ahead_of_a_short_followup(self):
        await self.start(Model(lambda _: reply()))
        delivered = self.saved_turn("old", "report", "这个项目有哪些地方可以优化？",
                                    "无 ruff/mypy 配置，建议拆分 brain_loop.py。见 **data/logs/report.md**（约 4KB）。",
                                    artifacts=["data/logs/report.md"])
        self.saved_turn("old", "followup", "好的，开始优化吧。", "编排未完成，需要指定 Git 仓库。")
        self.saved_turn("crashed", "crash", "帮我整理周报", "专员运行失败。你可以让我再试一次。")
        self.saved_turn("echo", "certain", "我刚才要你优化的东西你还记得吗？", "抱歉，我这边确实查不到刚才的记录了。")
        self.saved_turn("intro", "abilities", "你能做什么？", "我可以写代码、查资料，你有什么具体任务直接说。")

        self.assertEqual(self.history.search_workspace_turns(query="优化")[0]["sequence"], delivered.sequence)
        for query in ("ruff lint 优化", "brain_loop refactor 优化"):
            with self.subTest(query=query):
                hit = self.history.search_workspace_turns(query=query)[0]
                self.assertEqual(hit["sequence"], delivered.sequence)
                self.assertEqual(hit["artifact_paths"], ["data/logs/report.md"])
        self.assertEqual(self.history.search_workspace_turns(target_session_id="crashed"), [])
        self.assertEqual(self.history.search_workspace_turns(target_session_id="echo"), [])
        summary = next(item for item in self.history.list_recent_session_summaries() if item.session_id == "old")
        self.assertIn("brain_loop.py", summary.last_summary)
        self.assertEqual(summary.artifact_paths, ["data/logs/report.md"])
        self.assertNotIn("crashed", [item.session_id for item in self.history.list_recent_session_summaries()])

        code_task = self.saved_turn("work", "code", "检查代码目录结构", "已完成代码目录梳理。", artifacts=["data/logs/code.md"])
        self.assertEqual(self.history.search_workspace_turns(query="代码任务", limit=1)[0]["sequence"], code_task.sequence)

    async def test_workspace_matches_plain_words_from_session_title_with_turn_topic(self):
        await self.start(Model(lambda _: reply()))
        self.saved_turn("titled", "first", "让 Claude Code 实现改动", "已完成第一轮检查。")
        report = self.saved_turn("titled", "second", "你看下这个项目还有哪些地方可以优化？",
                                 "高优先级优化项见报告。", artifacts=["data/logs/opt.md"])
        hit = self.history.search_workspace_turns(query="Claude Code 优化")[0]
        self.assertEqual(hit["sequence"], report.sequence)

    async def test_legacy_index_backfill_is_idempotent_and_follows_turn_updates(self):
        await self.start(Model(lambda _: reply()))
        saved = self.saved_turn("main", "done", "检查测试材料", "报告在 data/logs/old.md。")
        self.saved_turn("main", "empty", "刚才是什么？", "我没有看到之前的对话。")
        self.history.add_turn(ChatTurn("main", "pending", "检查仍在运行"))
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("DROP TABLE IF EXISTS workspace_turns_fts")
        for _ in range(2):
            store = self.graph.open_conversations()
            hit, = store.search_workspace_turns()
            self.assertEqual(hit["artifact_paths"], ["data/logs/old.md"])
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO workspace_turns_fts (rowid, user_tokens, reply_tokens, artifact_tokens) VALUES (2, '脏', '回声', '')"
            )
        store = self.graph.open_conversations()
        self.assertEqual([row["sequence"] for row in store.search_workspace_turns()], [saved.sequence])
        saved.replies[0].text = "更新后的报告在 data/logs/new.md。"
        self.history.save_turn(saved)
        self.assertEqual(store.search_workspace_turns(query="old.md"), [])
        self.assertEqual(store.search_workspace_turns(query="new.md")[0]["artifact_paths"], ["data/logs/new.md"])
        saved.replies[0].text = "第三份报告在 data/logs/third.md。"
        with self.assertRaises(sqlite3.IntegrityError):
            self.history.save_turn(saved, artifacts=(("task", 0, None, "revision"),))
        self.assertEqual(store.search_workspace_turns(query="third.md"), [])
        self.assertEqual(store.search_workspace_turns(query="new.md")[0]["artifact_paths"], ["data/logs/new.md"])
        saved.status = "failed"
        self.history.save_turn(saved)
        self.assertEqual(store.search_workspace_turns(), [])
        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM workspace_turns").fetchone()[0], 3)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    async def test_cross_session_recall_pins_the_report_and_dispatches_with_its_path(self):
        question = "我刚才要你优化的东西你还记得吗？"
        analyze = "把刚才报告里提到的第一项再详细分析一下"
        report = "data/logs/task_1f51ed3ebbb44bd5_report.md"

        def decide(desk):
            if desk.current_input == question:
                return reply("第一项是减少重复查询。") if desk.recalled_notes else recall(query="优化任务")
            if desk.current_input == analyze:
                return BrainDecision(ActionType.DISPATCH_ORGAN, "去检查。", target_organ="organ_search_eyes",
                                     organ_instruction="详细分析报告的第一项。")
            return reply("二分查找每次排除一半候选。")

        model = Model(decide)
        await self.start(model)
        search = SearchSpecialist()
        self.brain.register_organ(search)
        self.saved_turn("old", "report", "这个项目有哪些地方可以优化？", "第一项是减少重复查询。", artifacts=[report])
        self.assertEqual(await self.send(question, "recall", "new"), ["第一项是减少重复查询。"])
        before, after = model.desktops
        self.assertEqual([item.session_id for item in before.recent_sessions], ["old"])
        self.assertEqual(before.recalled_notes, [])
        pin, = after.recalled_notes
        self.assertEqual((pin.source_session_id, pin.artifact_paths), ("old", [report]))
        self.assertIn("减少重复查询", pin.summary)
        self.assertEqual(before.topic_id, after.topic_id)
        saved = self.history.get_context("new")["desktop"]
        self.assertEqual(saved["recalled_notes"][after.topic_id][0]["source_session_id"], "old")
        self.assertIsNone(self.history.get_context("old"))

        await self.stop()
        restarted = Model(decide)
        await self.start(restarted)
        self.brain.register_organ(search)
        await self.send(analyze, "analyze", "new")
        await asyncio.wait_for(search.finished.wait(), 3)
        ticket, = search.tickets
        self.assertEqual(ticket.context_pack.recent_artifacts, [report])
        self.assertNotIn(report, ticket.instruction)
        self.assertEqual(ticket.session_id, "new")
        await self.send("用一句话解释什么是二分查找", "separate", "clean")
        self.assertEqual(restarted.desktops[-1].recalled_notes, [])

    async def test_explicit_workspace_scope_pins_even_in_switch_mode(self):
        model = Model(lambda desk: reply() if desk.recall_notice else recall(
            scope="workspace", session_id="target", query="V19", mode="switch_topic",
        ))
        await self.start(model)
        self.saved_turn("current", "one", "本会话版本", "本会话用的是 V19 M01。")
        self.saved_turn("target", "two", "目标会话版本", "目标会话用的是 V19 X02。")
        self.saved_turn("other", "three", "第三个会话版本", "第三个会话用的是 V19 X03。")
        await self.send("查另一段会话的版本", "read", "current")
        before, after = model.desktops
        self.assertEqual(before.topic_id, after.topic_id)
        note, = after.recalled_notes
        self.assertEqual(note.source_session_id, "target")
        self.assertIn("X02", note.summary)
        self.assertNotIn("X03", note.summary)
        self.assertNotIn("M01", note.summary)

    async def test_two_recalls_from_the_same_session_keep_both_reports(self):
        queries = iter(["ReportA", "ReportB"])

        def decide(desk):
            if desk.recall_available:
                return recall(query=next(queries), scope="workspace", session_id="old", recent_n=1)
            return reply("两份报告已找到。")

        model = Model(decide)
        await self.start(model)
        self.saved_turn("old", "a", "ReportA", "报告 A 已完成。", artifacts=["data/logs/a.md"])
        self.saved_turn("old", "b", "ReportB", "报告 B 已完成。", artifacts=["data/logs/b.md"])
        await self.send("请对照之前两份报告", "compare", "current")
        self.assertEqual([note.artifact_paths for note in model.desktops[-1].recalled_notes],
                         [["data/logs/a.md"], ["data/logs/b.md"]])

    async def test_session_scope_miss_does_not_recall_other_sessions(self):
        model = Model(lambda desk: reply() if desk.recall_notice else recall(query="T-701", scope="session"))
        await self.start(model)
        self.saved_turn("other", "one", "之前的单据号", "单据是 T-701。")
        await self.send("刚才的单据号是什么？", "read", "current")
        self.assertEqual(model.desktops[-1].recalled_notes, [])
        self.assertIn("未找到", model.desktops[-1].recall_notice)

    async def test_cold_vague_recall_offers_recent_candidate_after_a_keyword_miss(self):
        model = Model(lambda desk: reply() if desk.recall_notice else recall(query="执行方向"))
        await self.start(model)
        self.saved_turn("old", "one", "检查进度", "优先减少重复查询。")
        self.saved_turn("echo", "one", "刚才的执行方向是什么？", "抱歉，没有查到刚才的记录。")
        self.saved_turn("echo", "two", "还是没想起来吗？", "抱歉，我在当前会话中没查到执行方向的记录。")
        self.saved_turn("echo", "three", "你再找一下？", "我暂时无法找到此前的记录。")
        await self.send("刚才讨论的方向还记得吗？", "read", "cold")
        desk = model.desktops[-1]
        self.assertIn("核对", desk.recall_notice)
        self.assertEqual([note.source_session_id for note in desk.recalled_notes], ["old"])
        self.assertEqual(self.history.get_context("cold")["desktop"]["recalled_notes"], {})

    async def test_cold_fallback_preserves_numbered_references_and_cannot_authorize_changes(self):
        query = None

        def decide(desk):
            if not desk.recall_notice:
                return recall(query=query)
            return BrainDecision(ActionType.DISPATCH_ORGAN, "我去改。", target_organ="organ_search_eyes",
                                 expected_result="code_change")

        model = Model(decide)
        await self.start(model)
        self.brain.register_organ(SearchSpecialist())
        self.saved_turn("old", "one", "附件条款在哪里", "第20页的条款方案已核对。")
        for index, query in enumerate((None, "方案", "第2页")):
            with self.subTest(query=query):
                await self.send("刚才第 2 页的方案是什么？", "literal", f"cold-{index}")
                self.assertIn("未找到", model.desktops[-1].recall_notice)
                self.assertEqual(model.desktops[-1].recalled_notes, [])
        query = "执行方向"
        await self.send("刚才讨论的方向还记得吗？", "vague", "another-cold")
        self.assertIn("核对", model.desktops[-1].recall_notice)
        self.assertFalse(any(event.kind == EventKind.ORGAN_DISPATCH for event in self.events))

    async def test_generic_recall_does_not_pin_already_visible_durable_turn(self):
        def decide(desk):
            if desk.current_input == "定位旧审计编号":
                return reply("本会话编号 V19-L01。")
            return reply() if desk.recall_notice else recall(query="V19")

        model = Model(decide)
        await self.start(model)
        await self.send("定位旧审计编号", "visible")
        self.saved_turn("main", "visible", "定位旧审计编号", "本会话编号 V19-L01。")
        self.saved_turn("other", "one", "隔壁的编号", "隔壁会话编号 V19-X00。")
        await self.send("继续找一下刚才的编号", "read")
        self.assertEqual(model.desktops[-1].recalled_notes, [])
        self.assertIn("已在", model.desktops[-1].recall_notice)

    async def test_recall_can_recover_detail_beyond_the_visible_reply_excerpt(self):
        full_result = "详细前言" * 800 + "最终验收号是 QX-618。"

        def decide(desk):
            if desk.current_input == "先说明验收情况":
                return reply(full_result)
            return reply() if desk.recall_notice else recall(query="QX-618")

        model = Model(decide)
        await self.start(model)
        await self.send("先说明验收情况", "visible")
        self.saved_turn("main", "visible", "先说明验收情况", full_result)
        await self.send("刚才的验收号是什么？", "read")
        before, after = model.desktops[-2:]
        self.assertFalse(any("QX-618" in message["content"] for message in before.recent_turns))
        self.assertIn("最终验收号是 QX-618", after.recalled_notes[0].summary)

    async def test_miss_allows_explicit_lookup_to_dispatch_read_only_search(self):
        def decide(desk):
            return recall() if desk.recall_available else BrainDecision(
                ActionType.DISPATCH_ORGAN, "我去查。", target_organ="organ_search_eyes", expected_result="inspect",
            )

        await self.start(Model(decide))
        search = SearchSpecialist()
        self.brain.register_organ(search)
        await self.send("你去日志里查一下？", "lookup")
        await asyncio.wait_for(search.finished.wait(), 1)
        ticket, = search.tickets
        self.assertTrue(ticket.read_only)
        self.assertEqual(ticket.expected_result, "inspect")

    async def test_miss_blocks_mixed_lookup_and_execution(self):
        def decide(desk):
            return recall() if desk.recall_available else BrainDecision(
                ActionType.DISPATCH_ORGAN, "去改。", target_organ="organ_search_eyes", expected_result="inspect",
            )

        await self.start(Model(decide))
        search = SearchSpecialist()
        self.brain.register_organ(search)
        answers = await self.send("你去日志里找一下，然后修改代码", "blocked")
        self.assertFalse(any(event.kind == EventKind.ORGAN_DISPATCH for event in self.events))
        self.assertIn("哪项内容", answers[0])

    async def test_keyword_missing_from_named_topic_window_falls_back_to_sqlite(self):
        def decide(desktop):
            if desktop.current_input == "先谈当前材料":
                return reply("当前材料。")
            if desktop.recalled_notes:
                return reply("过去的审批编号为 BK-99。")
            return recall(topic_id=desktop.topic_id, query="BK-99")

        model = Model(decide)
        await self.start(model)
        self.saved_turn("main", "old", "早期审批", "早期审批编号为 BK-99。")
        await self.send("先谈当前材料", "new")
        self.assertEqual(await self.send("再找一下审批编号", "find"), ["过去的审批编号为 BK-99。"])
        self.assertIn("早期审批编号为 BK-99", model.desktops[-1].recalled_notes[0].summary)

    async def test_miss_disables_recall_and_does_not_search_again(self):
        model = Model(lambda _: recall(query="没有的条目"))
        await self.start(model)
        with patch.object(self.history, "search_session_turns", wraps=self.history.search_session_turns) as search:
            answers = await self.send("刚才讨论的是哪份规格？", "miss")
        self.assertEqual(len(model.desktops), 2)
        self.assertFalse(model.desktops[-1].recall_available)
        self.assertIn("未找到", model.desktops[-1].recall_notice)
        self.assertEqual(search.call_count, 1)
        self.assertEqual(len(answers), 1)
        self.assertTrue(answers[0])

    async def test_miss_cannot_dispatch_a_specialist_to_act_on_missing_context(self):
        def decide(desktop):
            if desktop.recall_available:
                return recall(query="没有的条目")
            return BrainDecision(ActionType.DISPATCH_ORGAN, "直接执行。", target_organ="overview")

        await self.start(Model(decide))
        self.brain.register_organ(OverviewSpecialist())
        answers = await self.send("沿用刚才的概览生成图解", "miss")
        self.assertFalse(any(event.kind == EventKind.ORGAN_DISPATCH for event in self.events))
        self.assertIn("哪项内容", answers[0])

    async def test_failed_history_read_can_be_retried_on_the_next_turn(self):
        model = Model(lambda desk: reply("编号已找到。") if desk.recall_notice else recall(query="R-501"))
        await self.start(model)
        self.saved_turn("main", "old", "较早的资料", "记录编号是 R-501。")
        with self.assertLogs("human_agent.core.supervisor.brain_loop", level="ERROR"):
            with patch.object(self.history, "search_session_turns", side_effect=OSError("temporarily unavailable")):
                await self.send("查一下刚才的资料", "failed-read")
        failed = model.desktops[-1]
        self.assertIn("暂时无法读取", failed.recall_notice)
        self.assertEqual(failed.recalled_notes, [])
        await self.send("再查一下", "retry-read")
        self.assertIn("记录编号是 R-501", model.desktops[-1].recalled_notes[0].summary)

    async def test_duplicate_query_and_step_budget_stop_further_searches(self):
        async def run_case(queries, expected):
            requested = iter(queries)
            model = Model(lambda _: recall(query=next(requested), mode="pin_note"))
            await self.start(model)
            session = f"session-{expected}"
            self.saved_turn(session, "one", "Horizon", "第一个结论")
            self.saved_turn(session, "two", "Boreal", "第二个结论")
            with patch.object(self.history, "search_session_turns", wraps=self.history.search_session_turns) as search:
                await self.send("继续讨论已存档的结论", f"recall-{expected}", session)
            self.assertEqual(search.call_count, expected)
            self.assertEqual(len(model.desktops), 3)
            self.assertFalse(model.desktops[-1].recall_available)
            self.assertEqual(len(model.desktops[-1].recalled_notes), expected)
            await self.stop()

        await run_case(["Horizon", " horizon ", "Boreal"], 1)
        await run_case(["Horizon", "Boreal", "第三次尝试"], 2)


class LiveDatabaseBackfillTests(unittest.TestCase):
    def test_deployed_legacy_database_is_backfilled_on_a_read_only_source_copy(self):
        source = Path(__file__).resolve().parents[1] / "data" / "brain.db"
        if not source.is_file():
            self.skipTest("Local brain.db is available only in a running workspace")
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            copy = Path(directory) / "brain.db"
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original, \
                    closing(sqlite3.connect(copy)) as snapshot:
                original.backup(snapshot)
                tables = {name for name, in snapshot.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "workspace_turns" not in tables:
                    self.skipTest("Local brain.db has no workspace history")
                before = snapshot.execute("SELECT sequence, state_json FROM workspace_turns ORDER BY sequence").fetchall()
                snapshot.execute("DROP TABLE IF EXISTS workspace_turns_fts")
            graph = SQLiteGraphStore(copy)
            try:
                store = graph.open_conversations()
                report = "data/logs/task_1f51ed3ebbb44bd5_report.md"
                if any(sequence == 30 and report in raw for sequence, raw in before):
                    hits = store.search_workspace_turns(query=Path(report).name, limit=5)
                    matched = next((item for item in hits if item["sequence"] == 30), None)
                    self.assertIsNotNone(matched)
                    assert matched is not None
                    self.assertIn(report, matched["artifact_paths"])
                with closing(sqlite3.connect(copy)) as conn:
                    rows = conn.execute("SELECT sequence, state_json FROM workspace_turns ORDER BY sequence").fetchall()
                    valid = conn.execute("PRAGMA integrity_check").fetchone()[0]
                self.assertEqual(rows, before)
                self.assertEqual(valid, "ok")
            finally:
                graph.close()
