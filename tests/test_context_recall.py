"""Conversation recall across topics, sessions, and restarts."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openai.types.chat import ChatCompletionMessage

from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages, build_tools, parse_response
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    ActionType, ActivatedNode, BrainDecision, ChatReply, ChatTurn, DesktopSnapshot, EventKind,
    NeuralEvent, Neuron, NeuronType, OrganResult, RecallRequest, RecalledContextItem, SignalLamp,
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

        source, rows, _ = builder.recall_local(RecallRequest(query="小脑"))
        self.assertEqual(source, topic)
        self.assertEqual(rows[0]["user_text"], "检索概览")
        self.assertIn(OVERVIEW, rows[0]["assistant_reply_summary"])

    def test_local_keywords_keep_numbered_references_literal(self):
        builder = DesktopBuilder()
        build(builder, "请定位条款")
        builder.append_turn("assistant", "补充条款写在第20页。")
        self.assertEqual(builder.recall_local(RecallRequest(query="第2页"))[:2], (None, []))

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
                     {"mode": "write"}, {"session_id": "other"}):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "recall_conversation"):
                parse_response(completion(("recall_conversation", args)), self.desktop)
        with self.assertRaisesRegex(ValueError, "recall_conversation"):
            parse_response(completion(("recall_conversation", {}), ("dispatch_organ", {})), self.desktop)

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

    def saved_turn(self, session, request, user, answer):
        self.history.create_session(session)
        turn, _ = self.history.add_turn(ChatTurn(session, request, user))
        turn.status = "replied"
        turn.replies = [ChatReply(request, answer, turn.created_at, "yellow")]
        self.history.save_turn(turn)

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
