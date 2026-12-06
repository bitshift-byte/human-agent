"""Collaboration discovery and ranking against the real local graph store."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from human_agent.adapters.storage.sqlite import SQLiteGraphStore, seed_starter_brain
from human_agent.contracts import Neuron, NeuronType, PeerObservation, PeerProfile, SynapseStatus
from human_agent.core.peers import PeerDirectory


class PeerGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "brain.sqlite"

    def test_daytime_discovery_requires_distinct_verified_results_per_capability(self) -> None:
        with closing(SQLiteGraphStore(self.path)) as store:
            seed_starter_brain(store)
            graph_before = (store.list_neurons(), store.list_synapses())
            directory = PeerDirectory(store)
            public = PeerProfile("legal", "王同学", "法务助理")
            invisible = PeerProfile("engineer", "工程房间同伴")
            run = PeerObservation("engineer", "run-1", "engineering", "2026-12-05T09:00:00+00:00")
            another_kind = PeerObservation("engineer", "run-2", "report", "2026-12-05T09:01:00+00:00")
            second = PeerObservation("engineer", "run-3", "engineering", "2026-12-05T09:02:00+00:00")

            self.assertEqual(directory.discover([public, invisible], [run, run, another_kind])[0].peer_id, "legal")
            self.assertEqual(directory.rank("请协助修复代码", [public, invisible], [run, run, another_kind]), [])
            self.assertEqual(
                [item.peer_id for item in directory.rank("请协助修复代码", [public, invisible], [run, second])],
                ["engineer"],
            )
            self.assertEqual(graph_before, (store.list_neurons(), store.list_synapses()))
            self.assertEqual(store.get_peer_outcomes(["engineer"]), [])

    def test_ranking_uses_topic_trust_and_stable_ties(self) -> None:
        with closing(SQLiteGraphStore(self.path)) as store:
            seed_starter_brain(store)
            directory = PeerDirectory(store)
            expert = PeerProfile("b-expert", "王同学")
            newcomer = PeerProfile("a-new", "公开法务助理", capabilities=("legal",))
            tied = PeerProfile("z-new", "另一位法务助理", capabilities=("legal",))
            irrelevant = PeerProfile("engineer", "林同学", capabilities=("engineering",))
            evidence = [
                PeerObservation("b-expert", record_id, "legal", "2026-12-05T09:00:00+00:00")
                for record_id in ("one", "two")
            ]
            profiles = [irrelevant, tied, expert, newcomer]

            ranked = directory.rank("需要核对合同的条款", profiles, evidence)
            self.assertEqual([item.peer_id for item in ranked], ["b-expert", "a-new", "z-new"])
            self.assertGreater(ranked[0].trust, ranked[1].trust)
            self.assertGreater(ranked[0].score, ranked[1].score)
            self.assertIn("合同", ranked[0].reason)
            self.assertEqual(ranked[0].capability, "legal")
            self.assertEqual(directory.rank("需要核对合同的条款", [], evidence), [])

    def test_each_matched_capability_has_its_own_reputation_and_ranking_limit(self) -> None:
        profiles = [
            PeerProfile("helper", "林同学", capabilities=("engineering", "testing")),
            PeerProfile("tester", "张同学", capabilities=("testing",)),
        ]
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            directory.record_outcome("helper", "engineering", True, outcome_id="work-1")
            directory.record_outcome("helper", "testing", False, outcome_id="work-2")

            ranked = directory.rank("修复代码并运行测试", profiles, limit=1)
            self.assertEqual(
                [(item.peer_id, item.capability) for item in ranked],
                [("helper", "engineering"), ("tester", "testing")],
            )
            named = directory.rank("请林同学修复代码并运行测试", profiles, limit=1)
            self.assertEqual([(item.peer_id, item.capability) for item in named], [
                ("helper", "engineering"), ("helper", "testing"),
            ])

    def test_explicit_peer_name_cannot_disappear_on_an_off_topic_request(self) -> None:
        profiles = [PeerProfile("counsel", "陈同学", capabilities=("legal",)),
                    PeerProfile("coder", "李同学", capabilities=("engineering",)),
                    PeerProfile("beta", "乙", capabilities=("research",))]
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            only_named = directory.rank("请陈同学帮我修复代码", profiles)
            self.assertEqual([(p.peer_id, p.capability) for p in only_named], [("counsel", "legal")])
            single_cjk = directory.rank("请乙帮我查资料", profiles)
            self.assertEqual([(p.peer_id, p.capability) for p in single_cjk], [("beta", "research")])
            self.assertIn("点名「乙」", single_cjk[0].reason)
            both = directory.rank("请陈同学和李同学帮我修复代码", profiles)
            self.assertEqual({p.peer_id for p in both}, {"counsel", "coder"})

    def test_same_instance_id_in_different_rooms_cannot_inherit_trust(self) -> None:
        first = PeerProfile("counsel", "陈同学", capabilities=("legal",))
        second = PeerProfile("counsel", "另一个房间", capabilities=("legal",))
        with closing(SQLiteGraphStore(self.path)) as store:
            seed_starter_brain(store)
            one = PeerDirectory(store, room_key="one")
            two = PeerDirectory(store, room_key="two")
            one.record_outcome("counsel", "legal", True, outcome_id="accepted")
            self.assertGreater(one.rank("合同核对", [first])[0].trust, two.rank("合同核对", [second])[0].trust)
            one.archive([first], [])
            two.archive([second], [])
            self.assertEqual({n.title for n in store.list_neurons() if n.neuron_type == NeuronType.PEER},
                             {"陈同学", "另一个房间"})

    def test_night_wires_peers_once_and_reuses_archived_evidence_after_restart(self) -> None:
        profile = PeerProfile("jun", "俊同学")
        observations = [
            PeerObservation("jun", receipt, "report", "2026-12-05T09:00:00+00:00")
            for receipt in ("report-1", "report-2")
        ]
        with closing(SQLiteGraphStore(self.path)) as store:
            seed_starter_brain(store)
            directory = PeerDirectory(store)
            self.assertEqual(directory.archive([profile], observations), 1)
            peers = [node for node in store.list_neurons() if node.neuron_type == NeuronType.PEER]
            self.assertEqual([node.title for node in peers if node.neuron_id.startswith("peer_space_")], ["俊同学"])
            edge = next(edge for edge in store.list_synapses() if edge.to_id.startswith("peer_space_"))
            self.assertEqual(store.get_neuron(edge.from_id).neuron_type, NeuronType.CONCEPT)
            self.assertEqual((edge.status, edge.success_streak), (SynapseStatus.ACTIVE, 2))
            self.assertEqual(edge.from_id, "concept_weekly")
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            ranked = directory.rank("帮忙整理周报", [profile])
            self.assertEqual([item.peer_id for item in ranked], ["jun"])
            self.assertEqual(ranked[0].trust, edge.weight)
            directory.archive([profile], observations)
            self.assertEqual([link for link in store.list_synapses() if link.to_id == edge.to_id], [edge])

    def test_direct_receipt_changes_weight_once_and_survives_restart(self) -> None:
        primary = PeerProfile("a", "林同学", "工程专员")
        other = PeerProfile("b", "李同学", "工程专员")
        profiles = [primary, other]
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            directory.archive(profiles, [])
            self.assertEqual(directory.rank("修复代码", profiles)[0].peer_id, "a")
            directory.record_outcome("a", "engineering", True, outcome_id="job-1")
            fresh = directory.rank("修复代码", profiles)[0]
            self.assertEqual(fresh.peer_id, "a")
            self.assertTrue(any(link.weight == fresh.trust for link in store.list_synapses()))
            directory.record_outcome("a", "engineering", False, outcome_id="job-2")
            ranked_before = directory.rank("修复代码", profiles)
            self.assertEqual([candidate.peer_id for candidate in ranked_before], ["b", "a"])
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            directory.record_outcome("a", "engineering", False, outcome_id="job-2")
            directory.archive(profiles, [])
            self.assertEqual(directory.rank("修复代码", profiles), ranked_before)
            self.assertEqual(len(store.get_peer_outcomes(["a"])), 2)
            self.assertTrue(any(link.weight == ranked_before[1].trust for link in store.list_synapses()))

    def test_receipt_replay_does_not_credit_the_same_job_in_two_capabilities(self) -> None:
        profile = PeerProfile("helper", "林同学", "工程专员", ("engineering", "testing"))
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            directory.archive([profile], [])
            directory.record_outcome("helper", "engineering", True, outcome_id="work-1")
            directory.record_outcome("helper", "testing", True, outcome_id="work-1")
            duplicate = PeerObservation("helper", "work-1", "testing", "2026-12-05T09:00:00+00:00")
            directory.archive([profile], [duplicate])

            self.assertEqual([item.capability for item, _ in store.get_peer_outcomes(["helper"])], ["engineering"])
            self.assertGreater(
                directory.rank("修复代码", [profile])[0].trust,
                directory.rank("运行测试", [profile])[0].trust,
            )

    def test_opening_a_pre_peer_database_preserves_its_neurons_and_synapses(self) -> None:
        with closing(SQLiteGraphStore(self.path)) as store:
            seed_starter_brain(store)
            before = (store.list_neurons(), store.list_synapses(include_expired=True))
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("DROP TABLE peer_outcomes")
        with closing(SQLiteGraphStore(self.path)) as store:
            self.assertEqual(before, (store.list_neurons(), store.list_synapses(include_expired=True)))
            self.assertEqual(store.get_peer_outcomes(["legal"]), [])
            directory = PeerDirectory(store)
            directory.record_outcome("legal", "legal", True, outcome_id="job-1")
            self.assertEqual(len(store.get_peer_outcomes(["legal"])), 1)

    def test_seed_conversion_preserves_legal_anchor_and_never_discovers_a_fake_peer(self) -> None:
        with closing(SQLiteGraphStore(self.path)) as store:
            store.upsert_neuron(Neuron(
                "peer_legal_expert", NeuronType.PEER, "法务行家·老王Agent", ["合同"],
                "共享空间旁观识别出的法务隐形高手（历史口碑 96分），跨界合同问题优先摇他", activation_count=4,
            ))
            seed_starter_brain(store)

            anchor = store.get_neuron("peer_legal_expert")
            self.assertEqual((anchor.neuron_type, anchor.activation_count), (NeuronType.CONCEPT, 4))
            directory = PeerDirectory(store)
            self.assertEqual(directory.rank("查一下合同", []), [])
            directory.archive([PeerProfile("legal", "玲同学", "法务助理")], [])
            [edge] = store.list_synapses()
            self.assertEqual(edge.from_id, anchor.neuron_id)

    def test_retry_after_partial_archive_reuses_receipts_without_counting_twice(self) -> None:
        profile = PeerProfile("jun", "俊同学")
        receipts = [
            PeerObservation("jun", receipt, "report", "2026-12-05T09:00:00+00:00")
            for receipt in ("report-1", "report-2")
        ]
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            with patch.object(store, "upsert_synapse", side_effect=RuntimeError("interrupted")):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    directory.archive([profile], receipts)
            self.assertEqual(len(store.get_peer_outcomes(["jun"])), 2)
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            directory.archive([profile], receipts)
            [edge] = store.list_synapses()
            self.assertEqual(edge.success_streak, 2)

    def test_idle_weak_links_expire_and_fresh_success_keeps_historical_link(self) -> None:
        profile = PeerProfile("legal", "王同学", "法务助理")
        with closing(SQLiteGraphStore(self.path)) as store:
            directory = PeerDirectory(store)
            with patch("human_agent.core.peers.directory.utc_now_iso", return_value="2026-01-01T00:00:00+00:00"):
                directory.archive([profile], [])
                directory.record_outcome("legal", "legal", False, outcome_id="failure")
            with patch("human_agent.core.peers.directory.utc_now_iso", return_value="2026-01-15T00:00:00+00:00"):
                directory.archive([profile], [])
                self.assertEqual(len(store.list_synapses()), 1)
            with patch("human_agent.core.peers.directory.utc_now_iso", return_value="2026-02-01T00:00:00+00:00"):
                directory.archive([profile], [])
                self.assertEqual(store.list_synapses(), [])
                expired = store.list_synapses(include_expired=True)[0]
                self.assertEqual(expired.status, SynapseStatus.EXPIRED)
                self.assertEqual(store.get_neuron(expired.from_id).neuron_type, NeuronType.CONCEPT)
                directory.archive([profile], [])
                self.assertEqual(store.list_synapses(include_expired=True), [expired])
            with patch("human_agent.core.peers.directory.utc_now_iso", return_value="2026-02-02T00:00:00+00:00"):
                result = PeerObservation("legal", "fresh", "legal", "2026-02-02T00:00:00+00:00")
                directory.archive([profile], [result])
                active = store.list_synapses()
                self.assertEqual(len(active), 1)
                self.assertEqual((active[0].to_id, active[0].from_id), (expired.to_id, expired.from_id))
                self.assertNotEqual(active[0].edge_id, expired.edge_id)
                self.assertIn(expired, store.list_synapses(include_expired=True))
