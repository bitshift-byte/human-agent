"""Exercise the handoffs between topic routing, durable memory and habit credit."""

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.contracts import (
    ActionType, BrainDecision, EventKind, LearnedHabitSpec, NeuralEvent, Neuron, NeuronType,
    OrganResult, SessionSummary, SignalLamp, SynapseStatus, TopicRouteDecision, TopicSummary, utc_now_iso,
)
from human_agent.core.activation import SpreadingActivator
from human_agent.core.bus import NerveBus
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.plasticity import SynapticPlasticity
from human_agent.core.supervisor import DesktopBuilder, SupervisorBrain


class FactIntentTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteMemoryStore(":memory:")
        self.addCleanup(self.store.close)
        self.engine = HippocampalMemoryEngine(self.store, HybridEmbeddingProvider())

    def test_only_confirmed_choices_replace_facts_even_after_compaction(self):
        questions = [
            "SQLite 是什么？", "要不要改用 SQLite", "比较 SQLite 和 PostgreSQL。",
            "如果决定采用 SQLite，会怎样？", "不要改用 SQLite。", "我们不再用 MongoDB。",
            "有人建议采用 SQLite。", "Should we switch to SQLite?", "放弃 Docker。", "Vue 和 React 哪个好？",
            "别使用 SQLite", "从未使用 SQLite", "暂未采用 SQLite", "并非使用 SQLite", "请问你们使用 SQLite 么",
            "请评估改用 SQLite 的风险。", "能改用 SQLite 么", "Can we use SQLite", "以前使用 SQLite。",
            "示例\n```md\n数据库采用 SQLite。\n```", "上次讨论了改用 SQLite 的风险。",
        ]
        for i, text in enumerate(["这个项目的数据库确定采用 PostgreSQL。", *questions], 1):
            self.engine.ingest_episode(
                session_id="s", topic_id="t", sequence=i, user_text=text,
                assistant_text="可以考虑采用 SQLite，但需要讨论。" * 6,
            )
        self.assertEqual([f.dst_id for f in self.engine.query_facts(limit=300) if f.relation.startswith("uses_")],
                         ["choice:postgres"])
        state = self.store.get_topic_state("t")
        bundle = self.engine.assemble_consciousness_frame(session_id="s", topic_id="t", query="当前数据库方案是什么？")
        self.assertLessEqual(len(bundle.hot_turns), 4)
        self.assertLessEqual(bundle.budget.used_total, 2500)
        self.assertTrue(state.decisions)
        self.assertTrue(all("PostgreSQL" in d["text"] for d in state.decisions))
        self.engine.ingest_episode(session_id="s", topic_id="t", sequence=len(questions) + 2,
                                   user_text="数据库从 PostgreSQL 改用 SQLite，前端确定用 Vue。", assistant_text="好。")
        self.assertCountEqual([f.dst_id for f in self.engine.query_facts(limit=300) if f.relation.startswith("uses_")],
                              ["choice:sqlite", "choice:vue"])

    def test_no_cross_topic_technology_leak(self):
        self.engine.ingest_episode(session_id="s", topic_id="t", sequence=1,
                                   user_text="这个项目的数据库确定采用 PostgreSQL。", assistant_text="收到，已经记住。")
        for query in ("帮我写一首关于秋天的短诗。", "给我写首诗吧。", "请你给我讲个笑话。", "请解释手机存储空间为何不足"):
            with self.subTest(query=query):
                poetry = self.engine.assemble_context(session_id="s2", topic_id="poem", query=query)
                self.assertFalse(poetry.active_facts)
                self.assertFalse(poetry.recent_episodes)
        data = self.engine.assemble_context(session_id="s3", topic_id="data", query="项目的数据库是什么？")
        self.assertEqual([f.dst_id for f in data.active_facts], ["choice:postgres"])

    def test_late_receipt_does_not_replay_an_earlier_choice(self):
        for eid, value in (("a", "PostgreSQL"), ("b", "SQLite"), ("a", "PostgreSQL")):
            self.engine.ingest_episode(session_id="s", topic_id=eid, episode_id=eid,
                                       user_text=f"数据库采用 {value}。", assistant_text="已处理")
        self.assertEqual([e.dst_id for e in self.store.list_active_edges(relation="uses_database")], ["choice:sqlite"])

    def test_independent_prompt_omits_directory_previews_until_history_is_requested(self):
        desktop = DesktopBuilder().build("给我写首诗吧。", [], [], {})
        desktop.recent_sessions = [SessionSummary("s", "采用 PostgreSQL", utc_now_iso(), "确认")]
        desktop.other_topics = [TopicSummary("t", is_current=False, topic="SQLite 用法")]
        prompt = str(build_messages(desktop))
        self.assertNotIn("PostgreSQL", prompt)
        self.assertNotIn("SQLite", prompt)
        desktop.current_input = "上次讨论了什么？"
        prompt = str(build_messages(desktop))
        self.assertIn("PostgreSQL", prompt)
        self.assertIn("SQLite", prompt)

    def test_revision_clears_derived_state_but_preserves_manually_set_values(self):
        self.engine.ingest_episode(session_id="s", topic_id="t", user_text="必须统计行数，禁止查导入，放弃扫描。",
                                   assistant_text="完成", artifact_paths=["count.csv"])
        self.engine.update_working_state("t", constraints=["必须统计行数", "只读"])
        self.engine.revise_goal("t", "检查导入", project_key="default")
        card = self.store.get_topic_state("t")
        self.assertEqual(card.constraints, ["只读"])
        self.assertFalse(card.key_artifacts)
        self.assertFalse(card.rejected_options)
        other = self.engine.assemble_context(session_id="s", topic_id="other", query="统计行数")
        self.assertFalse(other.recent_episodes)


class RoutedBrain:
    provider_name = "test"

    def __init__(self):
        self.desktops = []

    async def route_topic(self, current_input, topics):
        topic = next(t for t in topics if t.is_current)
        if "改成" in current_input:
            return TopicRouteDecision("revise_goal", topic.topic_id, "检查导入", "只查未使用的 import")
        return TopicRouteDecision("continue", topic.topic_id, goal=topic.goal)

    async def decide(self, desktop):
        self.desktops.append(desktop)
        return BrainDecision(ActionType.REPLY_NOW, "收到。")


class GoalRevisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelling_during_database_write_persists_both_views(self):
        db, bus, llm = SQLiteGraphStore(), NerveBus(), RoutedBrain()
        self.addCleanup(db.close)
        history = db.open_conversations()
        history.create_session("s")
        memory = SQLiteMemoryStore(":memory:")
        self.addCleanup(memory.close)
        engine = HippocampalMemoryEngine(memory)
        brain = SupervisorBrain(bus, db, llm, conversations=history, memory_engine=engine)
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        entered, release = asyncio.Event(), threading.Event()
        loop, revise = asyncio.get_running_loop(), engine.revise_goal

        def slow_revision(*args, **kwargs):
            loop.call_soon_threadsafe(entered.set)
            release.wait(3)
            revise(*args, **kwargs)

        engine.revise_goal = slow_revision
        bus.start()
        for rid, text in (("a", "统计代码行数。"), ("b", "改成只查未使用的 import。")):
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test",
                                          {"session_id": "s", "request_id": rid, "text": text}))
        await asyncio.wait_for(entered.wait(), 2)
        try:
            self.assertEqual(brain.cancel_turn("b")["status"], "cancelling")
            await asyncio.sleep(0)
        finally:
            release.set()
        await bus.drain_until_idle()
        topic = llm.desktops[0].topic_id
        self.assertEqual(history.get_context("s")["desktop"]["topic_meta"][topic]["goal"], "只查未使用的 import")
        self.assertEqual(memory.get_topic_state(f"s::{topic}").goal, "只查未使用的 import")

    async def test_cancelled_revision_and_late_requests_for_input_do_not_resume_old_work(self):
        for late in (False, True):
            with self.subTest(late=late):
                await self._exercise_revision_while_waiting(late)

    async def _exercise_revision_while_waiting(self, late):
        started, release, revising = asyncio.Event(), asyncio.Event(), asyncio.Event()
        tickets = []

        class Worker:
            organ_id = display_name = "counter"
            core_summary = "统计行数"
            trigger_cues = ["统计行数"]
            skill_doc_path = None

            async def execute(self, ticket):
                tickets.append(ticket)
                started.set()
                await release.wait()
                return OrganResult(ticket.task_id, self.organ_id, success=False, needs_input=True,
                                   one_line_summary="请补充统计路径", cli_session_id="old")

        class Router(RoutedBrain):
            async def decide(self, desktop):
                self.desktops.append(desktop)
                if desktop.current_input == "统计行数":
                    return BrainDecision(ActionType.DISPATCH_ORGAN, "收到", "counter", "统计行数")
                if "改成" in desktop.current_input:
                    revising.set()
                    await asyncio.Event().wait()
                return BrainDecision(ActionType.REPLY_NOW, "只检查导入。")

        db, bus, llm = SQLiteGraphStore(), NerveBus(), Router()
        self.addCleanup(db.close)
        history = db.open_conversations()
        history.create_session("s")
        memory = SQLiteMemoryStore(":memory:")
        self.addCleanup(memory.close)
        brain = SupervisorBrain(bus, db, llm, conversations=history,
                                memory_engine=HippocampalMemoryEngine(memory))
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        brain.register_organ(Worker())
        bus.start()

        async def send(rid, text):
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test",
                                          {"session_id": "s", "request_id": rid, "text": text}))

        async def settle():
            async with asyncio.timeout(3):
                while not brain.is_idle():
                    await asyncio.sleep(0.01)
                await bus.drain_until_idle()
                await brain.wait_for_memory_writes()

        await send("a", "统计行数")
        await asyncio.wait_for(started.wait(), 2)
        if not late:
            release.set()
            await settle()
            self.assertTrue(history.get_context("s")["pending_cli_topics"])
        await send("b", "改成只查未使用的 import，路径是 main.py")
        await asyncio.wait_for(revising.wait(), 2)
        self.assertEqual(brain.cancel_turn("b")["status"], "cancelling")
        release.set()
        await settle()
        saved = history.get_context("s")
        self.assertFalse(saved["pending_cli_topics"])
        self.assertIsNone(saved["desktop"]["needs_input_topic"])
        await brain.stop()
        await bus.stop()
        bus = NerveBus()
        brain = SupervisorBrain(bus, db, llm, conversations=history,
                                memory_engine=HippocampalMemoryEngine(memory))
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        brain.register_organ(Worker())
        bus.start()
        await send("c", "路径是 main.py")
        await settle()
        self.assertEqual(len(tickets), 1)
        self.assertEqual(llm.desktops[-1].current_input, "路径是 main.py")
        self.assertEqual(llm.desktops[-1].current_goal, "只查未使用的 import")
        self.assertEqual(llm.desktops[-1].memory_context["working_state"]["goal"], "只查未使用的 import")

    async def test_revision_survives_recall_late_write_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "brain.db"
            llm = RoutedBrain()
            for batch in (["决定统计代码行数。", "只看 Python 文件。", "忽略临时目录。", "改成只查未使用的 import。"],
                          ["继续。", "继续检查。"]):
                db = SQLiteGraphStore(path)
                history = db.open_conversations()
                history.create_session("s")
                memory = SQLiteMemoryStore(path.with_name("memory.db"))
                engine = HippocampalMemoryEngine(memory)
                bus = NerveBus()
                brain = SupervisorBrain(bus, db, llm, conversations=history, memory_engine=engine)
                bus.start()
                try:
                    for text in batch:
                        await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                            "text": text, "session_id": "s", "request_id": f"r{len(llm.desktops)}",
                        }))
                        await bus.drain_until_idle()
                        await brain.wait_for_memory_writes()
                    topic = "s::" + llm.desktops[-1].topic_id
                    if len(batch) == 4:
                        engine.ingest_episode(session_id="s", topic_id=topic, sequence=99, episode_id="ep_r0__s",
                                              user_text=batch[0], assistant_text="迟到的统计结果。")
                    self.assertIsNotNone(engine.fetch_episode("ep_r0__s"))
                    self.assertEqual(memory.get_topic_state(topic).goal, "只查未使用的 import")
                finally:
                    await brain.stop()
                    await bus.stop()
                    memory.close()
                    db.close()
            self.assertEqual(len(llm.desktops), 6)
            for desktop in llm.desktops[3:]:
                self.assertEqual(desktop.current_goal, "只查未使用的 import")
                self.assertNotIn("统计代码行数", str(build_messages(desktop)))
            self.assertLessEqual(len(llm.desktops[3].recent_turns), 2)
            self.assertIn("继续。", str(llm.desktops[-1].recent_turns))


class HabitFeedbackTests(unittest.TestCase):
    def test_feedback_cannot_penalize_another_habit_via_a_shared_concept(self):
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        db.upsert_neuron(Neuron("c", NeuronType.CONCEPT, "报告", ["报告"], "报告"))
        scoring = SynapticPlasticity()
        spec = LearnedHabitSpec("blue", "蓝松", ["蓝松"], "只写负责人")
        a, [feedback], _ = scoring.encode_new_habit(db, spec)
        scoring.encode_new_habit(db, spec, "c")
        b, [link], _ = scoring.encode_new_habit(db, LearnedHabitSpec("red", "红枫", ["红枫"], "只写日期"), "c")
        nodes = SpreadingActivator().activate(db, "蓝松 红枫").top_nodes
        edges = next(node.via_edges for node in nodes if node.neuron.neuron_id == b.neuron_id)
        self.assertEqual(edges, [link.edge_id])
        scoring.apply_outcome(db, edges, False)
        self.assertIsNone(db.get_neuron(a.neuron_id).retired_at)
        self.assertEqual(db.get_synapses([feedback.edge_id])[0].success_streak, 0)

    def test_isolated_habit_feedback_survives_restart_and_is_not_propagated(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "brain.db"
            db = SQLiteGraphStore(path)
            db.upsert_neuron(Neuron("legacy", NeuronType.HABIT, "蓝松", ["蓝松"], "蓝松附日期", topic_key="blue"))
            db.close()
            db = SQLiteGraphStore(path)
            scoring = SynapticPlasticity()
            activator = SpreadingActivator()
            try:
                trace = activator.activate(db, "蓝松")
                self.assertEqual(len(trace.top_nodes), 1)
                self.assertAlmostEqual(trace.top_nodes[0].energy, 1.0)
                edges = trace.top_nodes[0].via_edges
                self.assertEqual(len(edges), 1)
                self.assertEqual(db.get_synapses(edges)[0].success_streak, 0)
                for _ in range(2):
                    scoring.apply_outcome(db, edges, True)
                self.assertGreater(activator.activate(db, "蓝松").top_nodes[0].energy, 1.0)
            finally:
                db.close()
            db = SQLiteGraphStore(path)
            try:
                self.assertEqual(len(db.list_synapses()), 1)
                self.assertEqual(db.get_synapses(edges)[0].status, SynapseStatus.ACTIVE)
                db.forget_habit("legacy", utc_now_iso())
            finally:
                db.close()
            db = SQLiteGraphStore(path)
            self.addCleanup(db.close)
            self.assertFalse(db.list_synapses())
            self.assertNotIn("legacy", activator.activate(db, "蓝松").seed_ids)

    def test_taught_and_distilled_habits_have_independent_feedback(self):
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        scoring = SynapticPlasticity()
        spec = LearnedHabitSpec("export_fields", "蓝松字段", ["蓝松"], "只写负责人")
        taught, links, _ = scoring.encode_new_habit(db, spec)
        self.assertEqual(len(links), 1)
        self.assertEqual(scoring.encode_new_habit(db, spec)[1], [])
        other = LearnedHabitSpec("red", "红枫字段", ["红枫"], "只写日期")
        [distilled] = scoring.insert_distilled_habits(db, [(other, None)], "batch")
        self.assertEqual(len(db.list_synapses()), 2)
        [node] = SpreadingActivator().activate(db, "蓝松").top_nodes
        scoring.apply_outcome(db, node.via_edges, False)
        self.assertIsNotNone(db.get_neuron(taught.neuron_id).retired_at)
        self.assertIsNone(db.get_neuron(distilled).retired_at)
        self.assertEqual(len(db.list_synapses()), 1)
