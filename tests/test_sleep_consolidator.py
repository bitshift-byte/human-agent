"""Regression coverage for replaying episodic logs after transient model failures."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, seed_starter_brain
from human_agent.contracts import ChatTurn, LearnedHabitSpec, SynapseStatus, utc_now_iso
from human_agent.core.plasticity import SynapticPlasticity


def completion(content: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class SleepReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name)
        self.store = SQLiteGraphStore(":memory:")
        self.addCleanup(self.store.close)
        seed_starter_brain(self.store)
        self.worker = SleepConsolidator(self.store, logs_dir=self.logs, api_key="test")
        client_patch = patch("human_agent.adapters.sleep.consolidator.worker.AsyncOpenAI")
        self.create = AsyncMock()
        client_patch.start().return_value.chat.completions.create = self.create
        self.addCleanup(client_patch.stop)

    def write_turns(self, count):
        records = [
            {"kind": "user_message", "payload": {"text": f"turn {i}."}}
            for i in range(count)
        ]
        (self.logs / "neural_events.jsonl").write_text(
            "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
        )

    async def test_unused_taught_rules_survive_a_week_and_can_still_be_forgotten(self):
        scorer = SynapticPlasticity()
        for anchor in (None, "concept_weekly"):
            with self.subTest(anchor=anchor):
                spec = LearnedHabitSpec(f"blue_{anchor}", "蓝杉周报", ["蓝杉"], "每周五的蓝杉周报先列风险")
                habit, [link], _ = scorer.encode_new_habit(self.store, spec, anchor)
                for day in (1, 1, 2, 3, 4, 5, 6, 7):
                    await self.worker.run_sleep_cycle_async(scheduled_night=f"2026-12-{day:02d}")
                self.assertEqual(self.store.get_synapses([link.edge_id]), [link])
                self.assertIn(habit.neuron_id, self.store.search_dendrite_seeds("蓝杉"))
                self.assertEqual(self.store.get_neuron(habit.neuron_id).habit_origin, "explicit")
                self.store.forget_habit(habit.neuron_id, utc_now_iso())
                await self.worker.run_sleep_cycle_async(scheduled_night="2026-12-08")
                self.assertNotIn(habit.neuron_id, self.store.search_dendrite_seeds("蓝杉"))

    async def test_legacy_habits_keep_unknown_origin_and_weight_across_migrations(self):
        db = self.logs / "legacy.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript("""
                CREATE TABLE neurons (
                    neuron_id TEXT PRIMARY KEY, neuron_type TEXT NOT NULL, title TEXT NOT NULL,
                    trigger_cues_json TEXT NOT NULL, core_summary TEXT NOT NULL, doc_path TEXT,
                    topic_key TEXT, activation_count INTEGER NOT NULL DEFAULT 0, last_activated_at TEXT
                );
                INSERT INTO neurons VALUES ('old', 'habit', '蓝杉', '["蓝杉"]', '先列风险', NULL, 'old', 0, NULL);
            """)
        for day in (1, 2):
            with closing(SQLiteGraphStore(db)) as store:
                worker = SleepConsolidator(store, api_key="")
                await worker.run_sleep_cycle_async(scheduled_night=f"2026-12-0{day}")
                self.assertEqual(store.list_synapses()[0].weight, 0.62)
                self.assertEqual(store.get_neuron("old").habit_origin, "unknown")
                self.assertIn("old", store.search_dendrite_seeds("蓝杉"))

    async def test_teaching_an_existing_inference_changes_origin_without_erasing_feedback(self):
        scorer = SynapticPlasticity()
        spec = LearnedHabitSpec("blue", "蓝杉", ["蓝杉"], "先列风险")
        [habit_id] = scorer.insert_distilled_habits(self.store, [(spec, None)], "test-batch")
        self.assertEqual(self.store.get_neuron(habit_id).to_dict().get("habit_origin"), "inferred")
        [link] = self.store.get_adjacent_synapses([habit_id], limit_per_direction=1)
        [credited] = scorer.apply_outcome(self.store, [link.edge_id], True)
        confirmed, created, expired = scorer.encode_new_habit(self.store, spec)
        self.assertEqual(confirmed.neuron_id, habit_id)
        self.assertEqual((created, expired), ([], []))
        self.assertEqual(self.store.get_neuron(habit_id).habit_origin, "explicit")
        self.assertEqual(self.store.get_synapses([link.edge_id]), [credited])

    async def test_inferred_trials_decay_once_per_night_without_erasing_confirmed_use(self):
        scorer = SynapticPlasticity()
        spec = LearnedHabitSpec("tone", "语气", ["感谢信"], "简洁自然")
        used_spec = LearnedHabitSpec("detail", "细节", ["感谢信"], "附日期")
        ids = scorer.insert_distilled_habits(
            self.store, [(spec, None), (used_spec, None)], "batch", scheduled_night="2026-12-01",
        )
        links = {self.store.get_neuron(s.from_id).topic_key: s for s in self.store.list_synapses() if s.from_id in ids}
        [credited] = scorer.apply_outcome(self.store, [links["detail"].edge_id], True)
        for day, weight in ((1, 0.62), (2, 0.527), (2, 0.527), (1, 0.527)):
            await self.worker.run_sleep_cycle_async(scheduled_night=f"2026-12-0{day}")
            [link] = self.store.get_synapses([links["tone"].edge_id])
            self.assertEqual(link.weight, weight)
            self.assertEqual(self.store.get_neuron(link.from_id).to_dict().get("habit_origin"), "inferred")
        await self.worker.run_sleep_cycle_async(scheduled_night="2026-12-03")
        self.assertEqual(self.store.get_synapses([links["tone"].edge_id]), [])
        self.assertEqual(self.store.get_synapses([credited.edge_id]), [credited])

    async def test_reused_ids_only_replay_current_turn_and_its_own_tasks(self):
        history = self.store.open_conversations()
        self.worker._conversations = history
        history.create_session("reused")
        files = [{"name": "readme", "rel_path": "docs/readme"}]
        history.add_turn(ChatTurn("reused", "req", "核对附件", attachments=files))
        scope = {"session_id": "reused", "request_id": "req"}
        records = [
            {"kind": "user_message", "payload": {**scope, "text": "已删除的用户消息"}},
            {"kind": "spinal_hold", "payload": {**scope, "task_id": "old", "instruction": "已删除的审批"}},
            {"kind": "organ_result", "payload": {
                **scope, "task_id": "old", "learning_outcome": True, "one_line_summary": "已删除的专员结果",
            }},
            {"kind": "user_message", "payload": {
                **scope, "text": "核对附件\n\n[附带文件]\n- readme (docs/readme)", "attachments": files,
            }},
        ]
        (self.logs / "neural_events.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8",
        )
        self.create.return_value = completion('{"habits": []}')
        await self.worker._distill_from_episodic_logs()
        body = self.create.await_args.kwargs["messages"][-1]["content"]
        self.assertNotIn("已删除的", body)
        self.assertIn("核对附件", body)

    async def test_invalid_model_reply_retried_and_trial_edge_persisted(self):
        self.write_turns(1)
        habit = {
            "topic_key": "deadline",
            "title": "负责人和日期",
            "trigger_cues": ["纪要"],
            "core_summary": "提取负责人和截止日期",
            "anchor_concept_id": "concept_weekly",
        }
        self.create.side_effect = [
            completion("invalid-json"),
            completion("{}"),
            completion('{"error":"busy"}'),
            completion(json.dumps({"habits": [habit, habit]})),
        ]
        for _ in range(3):
            failure = await self.worker.run_sleep_cycle_async()
            self.assertIn("重试", failure.summary)
            self.assertFalse((self.logs / ".sleep_cursor").exists())
        retry = await self.worker.run_sleep_cycle_async()
        self.assertEqual(retry.distilled_count, 1)
        self.assertEqual(self.create.call_args_list, [self.create.call_args] * 4)
        synapse = next(s for s in self.store.list_synapses() if s.to_id.startswith("habit_deadline_"))
        self.assertEqual((synapse.status, synapse.weight), (SynapseStatus.TRIAL, 0.62))
        self.assertEqual((self.logs / ".sleep_cursor").read_text(), "1")
        await self.worker.run_sleep_cycle_async()
        self.assertEqual(self.create.await_count, 4)

    async def test_failed_model_batch_leaves_existing_trial_links_unchanged(self):
        self.write_turns(1)
        self.create.return_value = completion("{}")
        before = self.store.get_synapses(["syn_weekly_to_trial"])
        for _ in range(2):
            report = await self.worker.run_sleep_cycle_async()
            self.assertIn("重试", report.summary)
            self.assertEqual(report.decayed_count, 0)
        self.assertEqual(self.store.get_synapses(["syn_weekly_to_trial"]), before)
        self.assertFalse((self.logs / ".sleep_cursor").exists())

    async def test_invalid_later_proposal_does_not_write_an_earlier_proposal(self):
        self.write_turns(1)
        item = {"topic_key": "deadline", "title": "截止日期",
                "trigger_cues": ["纪要"], "core_summary": "提取截止日期"}
        self.create.return_value = completion(json.dumps({
            "habits": [item, {**item, "topic_key": "", "core_summary": "提取负责人"}],
        }))
        try:
            report = await self.worker.run_sleep_cycle_async()
        except ValueError as exc:
            self.fail(f"Invalid batch should produce a retry report: {exc}")

        self.assertIn("重试", report.summary)
        self.assertFalse(any(n.topic_key == "deadline" for n in self.store.list_neurons()))
        self.assertFalse((self.logs / ".sleep_cursor").exists())

    async def test_distillation_preserves_habits_saved_while_model_was_pending(self):
        self.write_turns(1)
        started, resume = asyncio.Event(), asyncio.Event()
        item = {"topic_key": "deadline", "title": "截止日期",
                "trigger_cues": ["纪要"], "core_summary": "写上负责人"}

        async def finish_model(**kwargs):
            started.set()
            await resume.wait()
            same_topic = {**item, "core_summary": "写上时间"}
            historical_summary = {**item, "topic_key": "another_topic"}
            return completion(json.dumps({"habits": [same_topic, historical_summary]}))

        self.create.side_effect = finish_model
        pending = asyncio.create_task(self.worker.run_sleep_cycle_async())
        try:
            await asyncio.wait_for(started.wait(), 2)
            plasticity = SynapticPlasticity()
            explicit, _, _ = plasticity.encode_new_habit(
                self.store, LearnedHabitSpec("deadline", "截止时间", ["纪要"], "写上日期"),
            )
            forgotten, _, _ = plasticity.encode_new_habit(
                self.store, LearnedHabitSpec("owner", "负责人", ["纪要"], "写上负责人"),
            )
            self.store.forget_habit(forgotten.neuron_id, utc_now_iso())
        finally:
            resume.set()
            report = await pending

        self.assertEqual(report.distilled_count, 0)
        self.assertIsNone(self.store.get_neuron(explicit.neuron_id).retired_at)
        self.assertIsNotNone(self.store.get_neuron(forgotten.neuron_id).retired_at)
        self.assertFalse(any(n.topic_key == "another_topic" for n in self.store.list_neurons()))

    async def test_backlog_is_consumed_in_order(self):
        self.write_turns(81)
        self.create.return_value = completion('{"habits":[]}')
        await self.worker.run_sleep_cycle_async()
        self.assertEqual((self.logs / ".sleep_cursor").read_text(), "80")
        await self.worker.run_sleep_cycle_async()
        self.assertEqual((self.logs / ".sleep_cursor").read_text(), "81")
        prompts = [c.kwargs["messages"][1]["content"] for c in self.create.call_args_list]
        self.assertIn("turn 0.", prompts[0])
        self.assertIn("turn 79.", prompts[0])
        self.assertIn("turn 80.", prompts[1])

    async def test_bad_cursor_replays_from_first_record(self):
        self.write_turns(2)
        self.create.return_value = completion('{"habits":[]}')
        cursor = self.logs / ".sleep_cursor"
        for data in (b"", b"partial", b"\xff", b"-1", b"300"):
            with self.subTest(data=data):
                self.create.reset_mock()
                cursor.write_bytes(data)
                await self.worker.run_sleep_cycle_async()
                prompt = self.create.call_args.kwargs["messages"][1]["content"]
                self.assertIn("turn 0.", prompt)
                self.assertIn("turn 1.", prompt)
                self.assertEqual(cursor.read_text(), "2")

    async def test_failed_cursor_replace_preserves_previous_position(self):
        self.write_turns(2)
        self.create.return_value = completion('{"habits":[]}')
        cursor = self.logs / ".sleep_cursor"
        cursor.write_text("1")
        with patch("os.replace", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                await self.worker.run_sleep_cycle_async()
        self.assertEqual(cursor.read_text(), "1")
        self.assertEqual(set(self.logs.iterdir()), {cursor, self.logs / "neural_events.jsonl"})
        await self.worker.run_sleep_cycle_async()
        self.assertEqual(cursor.read_text(), "2")
        self.assertEqual(self.create.call_args_list[0], self.create.call_args_list[1])

    async def test_retry_checkpoint_does_not_age_newly_distilled_habit(self):
        self.write_turns(1)
        item = {"topic_key": "deadline", "title": "截止日期", "trigger_cues": ["纪要"],
                "core_summary": "提取截止日期", "anchor_concept_id": "concept_weekly"}
        self.create.return_value = completion(json.dumps({"habits": [item]}))
        db = self.logs / "brain.db"
        with closing(SQLiteGraphStore(db)) as store:
            seed_starter_brain(store)
            worker = SleepConsolidator(store, logs_dir=self.logs, api_key="test")
            with patch("os.replace", side_effect=OSError("interrupted")):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    await worker.run_sleep_cycle_async()

        with closing(SQLiteGraphStore(db)) as reopened:
            worker = SleepConsolidator(reopened, logs_dir=self.logs, api_key="test")
            await worker.run_sleep_cycle_async()
            link = next(s for s in reopened.list_synapses() if s.to_id.startswith("habit_deadline_"))
            self.assertEqual(link.weight, 0.62)
        self.assertEqual(self.create.await_count, 1)
        self.assertEqual((self.logs / ".sleep_cursor").read_text(), "1")

    async def test_scheduled_decay_is_durable_once_per_night(self):
        db = self.logs / "scheduled.db"
        slot = "2026-12-05"
        with closing(SQLiteGraphStore(db)) as store:
            seed_starter_brain(store)
            before = {edge.edge_id: edge for edge in store.list_synapses(include_expired=True)}
            worker = SleepConsolidator(store, api_key="")
            first = await worker.run_sleep_cycle_async(scheduled_night=slot)
            self.assertGreater(first.decayed_count, 0)
            after = {edge.edge_id: edge for edge in store.list_synapses(include_expired=True)}
            self.assertEqual(set(before), set(after))
        with closing(SQLiteGraphStore(db)) as reopened:
            worker = SleepConsolidator(reopened, api_key="")
            duplicate = await worker.run_sleep_cycle_async(scheduled_night=slot)
            self.assertEqual(duplicate.decayed_count, 0)
            self.assertEqual(after, {edge.edge_id: edge for edge in reopened.list_synapses(include_expired=True)})
