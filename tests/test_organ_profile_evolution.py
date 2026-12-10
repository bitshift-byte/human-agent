import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.sleep import OrganProfileDistiller
from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, seed_starter_brain
from human_agent.contracts import Neuron, NeuronType, OrganExecutionRecord, SynapseStatus
from human_agent.core.bus import NerveBus
from human_agent.core.plasticity import SynapticPlasticity


class OrganEvolutionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "brain.db"
        graph = SQLiteGraphStore(self.db)
        seed_starter_brain(graph)
        for organ in ("organ_codex", "organ_claude_code"):
            graph.upsert_neuron(Neuron(organ, NeuronType.ORGAN, organ, [organ], "通用专员"))
        graph.close()
        self.graph = SQLiteGraphStore(self.db)
        self.records = self.graph.open_organ_records()
        self.distiller = OrganProfileDistiller(self.records)
        self.addCleanup(lambda: self.graph.close())

    def evidence(self, record_id, *, organ="organ_codex", exit_code=0, verification=True, approved=True, combo=None):
        return OrganExecutionRecord(
            record_id, record_id, record_id if combo else None, organ, ["frontend"], exit_code,
            verification, approved, 10, combo_sequence=combo or [], combo_success=True if combo else None,
        )

    async def test_sleep_uses_real_receipts_locks_and_restart_cursor(self):
        self.records.save_execution_record(self.evidence("good"))
        self.records.save_execution_record(self.evidence("good"))
        self.assertEqual(len(self.records.list_unprocessed_records()), 1)
        sleep = SleepConsolidator(self.graph, NerveBus(), api_key="", organ_distiller=self.distiller)
        report = await sleep.run_sleep_cycle_async()
        self.assertTrue(report.success)
        first = next(edge for edge in self.graph.list_synapses() if edge.edge_id == "cli:frontend:organ_codex")
        self.assertGreater(first.weight, 0.55)
        self.assertIn("前端", self.graph.get_neuron("organ_codex").trigger_cues)
        self.graph.close()

        self.graph = SQLiteGraphStore(self.db)
        self.records = self.graph.open_organ_records()
        distiller = OrganProfileDistiller(self.records)
        self.assertEqual(distiller.run(), [])
        self.assertEqual(self.graph.get_synapses([first.edge_id])[0].weight, first.weight)
        self.assertIsNotNone(self.graph.get_neuron("concept_weekly"))

        self.records.set_user_profile("organ_codex", "以后前端都优先给 Codex", "frontend")
        self.records.save_execution_record(self.evidence("refused", approved=False))
        distiller.run()
        self.assertTrue(self.records.is_organ_profile_locked("organ_codex"))
        self.assertEqual(self.graph.get_neuron("organ_codex").core_summary, "以后前端都优先给 Codex")
        self.assertEqual(self.records.preferred_organ("frontend"), "organ_codex")
        self.assertLess(self.graph.get_synapses([first.edge_id])[0].weight, first.weight)

    async def test_combo_edges_promote_once_per_successful_plan(self):
        combo = ["organ_claude_code", "organ_codex"]
        for index in range(3):
            self.records.save_execution_record(self.evidence(f"plan{index}", combo=combo))
            self.distiller.run()
            habits = [node for node in self.graph.list_neurons() if (node.topic_key or "").startswith("cli_combo_")]
            self.assertEqual(len(habits), 1)
            edges = [edge for edge in self.graph.list_synapses() if edge.from_id == habits[0].neuron_id]
            self.assertTrue(edges)
            self.assertEqual(SynapticPlasticity().apply_outcome(self.graph, [e.edge_id for e in edges], False), [])
            self.assertTrue(all(edge.status == (SynapseStatus.ACTIVE if index == 2 else SynapseStatus.TRIAL)
                                for edge in edges))
        self.assertEqual(self.distiller.run(), [])

    async def test_builtin_specialist_combo_is_learned_without_cli_profile_stats(self):
        for organ in ("organ_search_eyes", "organ_code_hands"):
            self.graph.upsert_neuron(Neuron(organ, NeuronType.ORGAN, organ, [organ], "内置专员"))
        combo = ["organ_search_eyes", "organ_code_hands"]
        self.records.save_execution_record(self.evidence("builtin_plan", organ="organ_code_hands", combo=combo))
        self.distiller.run()
        habits = [node for node in self.graph.list_neurons() if (node.topic_key or "").startswith("cli_combo_")]
        self.assertEqual(len(habits), 1)
        self.assertIn("检索专员", habits[0].core_summary)
        self.assertIn("代码专员", habits[0].core_summary)
        self.assertEqual(self.records.organ_stats("organ_code_hands"), {})

    async def test_profile_and_processed_cursor_share_one_transaction(self):
        record = self.evidence("pending")
        self.records.save_execution_record(record)

        def fail(store, records):
            store.add_outcome(records[0].organ_id, "frontend", True)
            raise RuntimeError("forced rollback")

        with self.assertRaisesRegex(RuntimeError, "rollback"):
            self.records.apply_pending(fail)
        self.assertEqual([item.record_id for item in self.records.list_unprocessed_records()], ["pending"])
        self.assertEqual(self.records.organ_stats("organ_codex"), {})
        self.distiller.run()
        self.assertEqual(self.records.organ_stats("organ_codex")["frontend"], (1, 0))

    async def test_skill_edit_takes_effect_without_waiting_for_sleep(self):
        path = self.db.with_name("SKILL.md")
        path.write_text("# 专员\n\n通用定位。\n", encoding="utf-8")
        self.records.sync_skill("organ_codex", path)
        path.write_text("# 专员\n\n优先进行后端维护。\n触发词：后端，API\n", encoding="utf-8")
        self.records.sync_skill("organ_codex", path)
        self.assertTrue(self.records.is_organ_profile_locked("organ_codex"))
        self.assertIn("优先进行后端维护", self.graph.get_neuron("organ_codex").core_summary)
        self.assertIn("后端", self.graph.get_neuron("organ_codex").trigger_cues)

    async def test_preferences_are_independent_and_unlock_retires_the_graph_edges(self):
        self.records.set_user_profile("organ_codex", "以后前端都优先给 Codex", "frontend")
        self.records.set_user_profile("organ_codex", "以后后端都优先给 Codex", "backend")
        self.records.set_user_profile("organ_claude_code", "以后前端都优先给 Claude Code", "frontend")
        self.assertEqual(self.records.preferred_organ("frontend"), "organ_claude_code")
        self.assertEqual(self.records.preferred_organ("backend"), "organ_codex")
        self.records.set_organ_profile_locked("organ_claude_code", False)
        self.assertIsNone(self.records.preferred_organ("frontend"))
        edges = [e for e in self.graph.list_synapses() if e.edge_id.startswith("cli_preferred:")]
        self.assertEqual([edge.to_id for edge in edges], ["organ_codex"])
        self.assertNotIn("优先给", self.graph.get_neuron("organ_claude_code").core_summary)
