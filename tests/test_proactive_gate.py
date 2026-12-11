from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType, AppraisalDecision, EventKind, Neuron, NeuronType, ObservationEvent,
    ObservationSourceKind, ProactiveMode, NeuralEvent, SignalLamp, observation_text,
)
from human_agent.core.activation import SpreadingActivator
from human_agent.core.proactive import SalienceGate
from human_agent.core.bus import NerveBus


class ProactiveGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_observe_only_and_fifty_repeats_or_low_scores_stay_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = assemble_system(Path(tmp), enable_dashboard=False)
            store = bundle.store.open_proactive()
            replies = []
            bundle.bus.tap(lambda event: replies.append(event) if event.kind == EventKind.BRAIN_REPLY else None)
            bundle.bus.start()
            try:
                with patch.object(bundle.brain._llm, "appraise_observation", AsyncMock(
                    return_value=AppraisalDecision.silent("正常波动"),
                )) as appraise:
                    bundle.scheduler.trigger_webhook_alarm("仅观察", "仅落盘")
                    await bundle.bus.drain_until_idle()
                    appraise.assert_not_awaited()
                    self.assertEqual(store.journal()[0]["stage"], "observed")
                    store.set_mode(ProactiveMode.ACTIVE)
                    for n in range(50):
                        bundle.scheduler.publish_observation(ObservationEvent.create(
                            ObservationSourceKind.WORKSPACE_FS, "noise", f"普通变化 {n}", "正常波动",
                        ))
                    for _ in range(50):
                        bundle.scheduler.trigger_webhook_alarm("同一告警", "同一波动")
                    await bundle.bus.drain_until_idle()
                    await asyncio.gather(*tuple(bundle.brain._bg_tasks))
                    appraise.assert_awaited_once()
                    self.assertEqual(replies, [])
                    self.assertIn(ActionType.SILENT_LOG.value, {row["action"] for row in store.journal(limit=150)})
                    store.set_mode(ProactiveMode.OFF)
                    bundle.scheduler.trigger_webhook_alarm("关闭", "不落盘")
                    await bundle.bus.drain_until_idle()
                    self.assertNotIn("关闭", {row["title"] for row in store.journal()})
            finally:
                await bundle.brain.stop()
                await bundle.bus.stop()
                bundle.telemetry.close()
                bundle.store.close()

    def test_existing_database_gains_only_three_tables_and_keeps_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "brain.db"
            store = SQLiteGraphStore(path)
            store.upsert_neuron(Neuron("existing", NeuronType.CONCEPT, "旧概念", ["旧线索"], "旧记录"))
            store.close()
            additions = {"prospective_intentions", "observation_journal", "attention_thresholds"}
            with sqlite3.connect(path) as legacy:
                for name in additions:
                    legacy.execute(f"DROP TABLE IF EXISTS {name}")
                before = dict(legacy.execute("SELECT name, sql FROM sqlite_schema WHERE type = 'table'"))
            legacy.close()
            for _ in range(2):
                store = SQLiteGraphStore(path)
                self.assertEqual(store.get_neuron("existing").core_summary, "旧记录")
                self.assertEqual(store.open_proactive().mode().value, "observe_only")
                store.close()
            with sqlite3.connect(path) as migrated:
                after = dict(migrated.execute("SELECT name, sql FROM sqlite_schema WHERE type = 'table'"))
            migrated.close()
            self.assertEqual(set(after) - set(before), additions)
            self.assertEqual({key: after[key] for key in before}, before)

    def test_rolling_budget_and_cooldown_survive_reopen_and_apply_to_urgent_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "brain.db"
            graph = SQLiteGraphStore(database)
            proactive = graph.open_proactive()
            proactive.set_mode(ProactiveMode.ACTIVE)
            gate = SalienceGate()
            start = 1_800_000_000

            def alarm(key, now):
                observation = ObservationEvent.create(
                    ObservationSourceKind.WEBHOOK, "ci", "告警", "构建失败", incident_key=key, severity_hint=1,
                )
                return proactive.record_observation(observation, now, lambda state: gate.evaluate(
                    state, severity=1, source_kind=ObservationSourceKind.WEBHOOK,
                ))

            self.assertTrue(alarm("repeat", start))
            self.assertFalse(alarm("repeat", start + 20))
            self.assertEqual(proactive.journal()[0]["drop_reason"], "cooldown")
            for hour in range(5):
                for index in range(1 if hour == 0 else 0, 12):
                    self.assertTrue(alarm(f"{hour}-{index}", start + hour * 3600 + 30))
                self.assertFalse(alarm("hourly-limit", start + hour * 3600 + 40))
            graph.close()

            graph = SQLiteGraphStore(database)
            try:
                proactive = graph.open_proactive()
                self.assertEqual(proactive.mode(), ProactiveMode.ACTIVE)
                self.assertFalse(alarm("daily-limit", start + 5 * 3600))
                self.assertEqual(proactive.journal()[0]["drop_reason"], "budget_exhausted")
                self.assertEqual(proactive.budget(start + 5 * 3600).daily, 60)
                self.assertTrue(alarm("repeat", start + 24 * 3600 + 60))
            finally:
                graph.close()

    def test_graph_fast_path_does_not_call_embedding_provider(self):
        graph = SQLiteGraphStore()
        try:
            graph.upsert_neuron(Neuron("ci", NeuronType.CONCEPT, "编译失败", ["编译失败"], "检查编译"))
            with patch.object(graph._embedder, "embed_one", side_effect=AssertionError("cloud lookup")):
                trace = SpreadingActivator().activate(graph, "编译失败", local_only=True)
            self.assertEqual(trace.top_nodes[0].neuron.neuron_id, "ci")
        finally:
            graph.close()

    async def test_observation_backpressure_never_occupies_approval_mailbox(self):
        bus = NerveBus(max_queue_size=2)
        handler = AsyncMock()
        bus.subscribe(EventKind.OBSERVATION_RECEIVED, handler)
        approvals = AsyncMock()
        bus.subscribe(EventKind.APPROVAL_RESOLVED, approvals)
        for _ in range(2):
            bus.emit_nowait(NeuralEvent(EventKind.OBSERVATION_RECEIVED, SignalLamp.GREEN, "test"))
        with self.assertRaises(asyncio.QueueFull):
            bus.emit_nowait(NeuralEvent(EventKind.OBSERVATION_RECEIVED, SignalLamp.GREEN, "test"))
        bus.emit_nowait(NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test"))
        bus.start()
        try:
            await bus.drain_until_idle()
            approvals.assert_awaited_once()
        finally:
            await bus.stop()

    def test_masks_ticket_like_secrets_in_json_and_headers(self):
        for input_text in (
            '{"api_key":"fixture-opaque-012345"}',
            '{"Authorization": "Bearer fixture-opaque-012345"}',
            "Authorization: Bearer fixture-opaque-012345",
        ):
            self.assertNotIn("fixture-opaque-012345", observation_text(input_text))
