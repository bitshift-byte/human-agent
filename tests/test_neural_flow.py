"""End-to-end neural tests: pure in-memory decoupling, spreading activation, spinal guard, DND lamps, and Web API."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from collections.abc import Collection
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType,
    BrainDecision,
    DesktopSnapshot,
    EventKind,
    LearnedHabitSpec,
    NeuralEvent,
    Neuron,
    NeuronType,
    OrganResult,
    OrganTicket,
    SignalLamp,
    SubAgentRunOutput,
    Synapse,
    SynapseStatus,
)
from human_agent.core.activation import SpreadingActivator
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain


class InMemoryGraphStore:
    """Pure dict GraphStore proving core can run independently of SQLite."""

    def __init__(self) -> None:
        self.neurons: dict[str, Neuron] = {}
        self.synapses: dict[str, Synapse] = {}
        self.sleep_checkpoint: tuple[str, set[str]] | None = None

    def upsert_neuron(self, neuron: Neuron) -> None:
        self.neurons[neuron.neuron_id] = neuron

    def get_neuron(self, neuron_id: str) -> Neuron | None:
        return self.neurons.get(neuron_id)

    def get_neurons(self, neuron_ids: Collection[str]) -> list[Neuron]:
        return [n for n in self.neurons.values() if n.neuron_id in neuron_ids and n.retired_at is None]

    def list_neurons(self) -> list[Neuron]:
        return list(self.neurons.values())

    def upsert_synapse(self, synapse: Synapse) -> None:
        self.synapses[synapse.edge_id] = synapse

    def list_synapses(self, include_expired: bool = False) -> list[Synapse]:
        if include_expired:
            return list(self.synapses.values())
        return [s for s in self.synapses.values() if s.is_live]

    def get_synapses(self, edge_ids: Collection[str]) -> list[Synapse]:
        return [s for s in self.list_synapses() if s.edge_id in edge_ids]

    def get_adjacent_synapses(self, neuron_ids: Collection[str], *, limit_per_direction: int) -> list[Synapse]:
        live = sorted(self.list_synapses(), key=lambda s: (-s.weight, s.edge_id))
        edges: dict[str, Synapse] = {}
        for neuron_id in neuron_ids:
            for endpoint in ("from_id", "to_id"):
                matches = [s for s in live if getattr(s, endpoint) == neuron_id][:limit_per_direction]
                edges.update((s.edge_id, s) for s in matches)
        return list(edges.values())

    def replace_habit(self, neuron: Neuron, synapses: list[Synapse], replaced_at: str):
        for current in self.neurons.values():
            if (current.neuron_type == NeuronType.HABIT and current.retired_at is None
                    and current.topic_key == neuron.topic_key and current.core_summary == neuron.core_summary):
                return current, [], []
        expired = self.expire_topic_habits(neuron.topic_key, neuron.neuron_id, replaced_at)
        self.upsert_neuron(neuron)
        added = [s for s in synapses if s.edge_id not in self.synapses]
        for link in added:
            self.upsert_synapse(link)
        return neuron, added, expired

    def get_sleep_checkpoint(self, batch_key: str) -> set[str] | None:
        if self.sleep_checkpoint is not None and self.sleep_checkpoint[0] == batch_key:
            return self.sleep_checkpoint[1]
        return None

    def insert_sleep_habits(self, habits: list[tuple[Neuron, list[Synapse]]], batch_key: str) -> set[str]:
        added: set[str] = set()
        for node, links in habits:
            if any(n.neuron_type == NeuronType.HABIT and (n.topic_key == node.topic_key or n.core_summary == node.core_summary)
                   for n in self.neurons.values()):
                continue
            self.upsert_neuron(node)
            for link in links:
                self.upsert_synapse(link)
            added.add(node.neuron_id)
        if added:
            self.sleep_checkpoint = batch_key, added
        return added

    def forget_habit(self, neuron_id: str, expired_at: str):
        neuron = self.neurons.get(neuron_id)
        if neuron is None or neuron.neuron_type != NeuronType.HABIT or neuron.retired_at is not None:
            return None, []
        neuron.retired_at = expired_at
        return neuron, self._expire({neuron_id}, expired_at)

    def expire_topic_habits(self, topic_key: str, except_neuron_id: str, expired_at: str) -> list[Synapse]:
        old_ids = {
            n.neuron_id for n in self.neurons.values()
            if n.neuron_type == NeuronType.HABIT and n.topic_key == topic_key and n.neuron_id != except_neuron_id
        }
        for old_id in old_ids:
            self.neurons[old_id].retired_at = expired_at
        return self._expire(old_ids, expired_at)

    def _expire(self, old_ids: set[str], expired_at: str) -> list[Synapse]:
        expired: list[Synapse] = []
        for s in self.synapses.values():
            if (s.from_id in old_ids or s.to_id in old_ids) and s.is_live:
                s.status = SynapseStatus.EXPIRED
                s.valid_until = expired_at
                expired.append(s)
        return expired

    def record_activation(self, neuron_ids: list[str], activated_at: str) -> None:
        for nid in neuron_ids:
            if nid in self.neurons:
                self.neurons[nid].activation_count += 1
                self.neurons[nid].last_activated_at = activated_at

    def search_dendrite_seeds(self, cue_text: str, limit: int = 5) -> dict[str, float]:
        return {n.neuron_id: 0.0 for n in self.neurons.values() if n.retired_at is None}


class StubLLMClient:
    provider_name = "stub-test-llm"

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        titles = [n.neuron.title for n in desktop.lit_neurons]
        return BrainDecision(
            action=ActionType.REPLY_NOW,
            reply_text=f"Lit={','.join(titles)}",
        )


class TestNeuralSupervisorFlow(unittest.IsolatedAsyncioTestCase):
    async def test_spinal_hold_preserves_request_and_rewritten_ticket(self) -> None:
        request = "记住：报告只写负责人和日期。再帮我执行 rm -rf 清空数据库"
        habit = LearnedHabitSpec("report_fields", "报告字段", ["报告"], "报告只写负责人和日期")
        instruction = "读取当前存储状态并总结"
        organ = Mock(
            organ_id="test_reader", display_name="读取专员", trigger_cues=[],
            core_summary="读取状态", skill_doc_path=None,
        )
        def finish_read(ticket: OrganTicket) -> OrganResult:
            return OrganResult(ticket.task_id, ticket.organ_id, True, "读取完成")

        organ.execute = AsyncMock(side_effect=finish_read)
        llm = StubLLMClient()
        llm.decide = AsyncMock(return_value=BrainDecision(
            action=ActionType.DISPATCH_ORGAN, target_organ=organ.organ_id,
            reply_text="已派单", organ_instruction=instruction, learned_habit=habit,
        ))
        bus = NerveBus()
        events: list[NeuralEvent] = []
        bus.tap(events.append)
        store = InMemoryGraphStore()
        brain = SupervisorBrain(bus, store, llm)
        brain.register_organ(organ)
        bus.start()
        try:
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": request}))
            await bus.drain_until_idle()
            llm.decide.assert_awaited_once()
            organ.execute.assert_not_awaited()
            [held] = brain.get_status_snapshot()["held_approvals"]
            self.assertEqual(held["user_request"], request)
            self.assertEqual(held["instruction"], instruction)
            self.assertEqual(held["matched_rule"], "destructive_delete")
            [reply] = [e.payload["text"] for e in events if e.kind == EventKind.BRAIN_REPLY]
            hold = next(e.payload for e in events if e.kind == EventKind.SPINAL_HOLD)
            self.assertEqual(hold["user_request"], request)
            self.assertEqual(hold["instruction"], instruction)
            self.assertIn("需要你的批准", reply)
            saved = [n for n in store.list_neurons() if n.topic_key == habit.topic_key]
            self.assertEqual([n.core_summary for n in saved], [habit.core_summary])
            self.assertIn(f"记住了。{habit.core_summary}", reply)
            self.assertNotIn("已派单", reply)

            await bus.publish(NeuralEvent(
                EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test",
                {"task_id": held["task_id"], "approved": True},
            ))
            await bus.drain_until_idle()
            organ.execute.assert_awaited_once()
            [ticket] = organ.execute.await_args.args
            self.assertEqual(ticket.task_id, held["task_id"])
            self.assertEqual(ticket.instruction, instruction)
            self.assertEqual(brain.get_status_snapshot()["held_approvals"], [])
        finally:
            await bus.stop()

    async def test_pure_in_memory_core_without_sqlite_or_dashboard(self) -> None:
        """Prove SupervisorBrain runs with a swapped-in dict store, stub LLM, and zero UI."""
        store = InMemoryGraphStore()
        store.upsert_neuron(Neuron("c1", NeuronType.CONCEPT, "部署", ["部署", "上线"], "上线入口"))
        store.upsert_neuron(Neuron("h1", NeuronType.HABIT, "灰度发布规矩", ["灰度"], "必须先跑5%灰度流量"))
        store.upsert_synapse(Synapse("e1", "c1", "h1", weight=0.9, status=SynapseStatus.ACTIVE))

        bus = NerveBus()
        replies: list[str] = []
        bus.tap(lambda ev: replies.append(ev.payload["text"]) if ev.kind == EventKind.BRAIN_REPLY else None)

        _brain = SupervisorBrain(bus=bus, store=store, llm=StubLLMClient(), activator=SpreadingActivator())
        bus.start()
        try:
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "准备部署服务"}))
            await bus.drain_until_idle()
            self.assertEqual(len(replies), 1)
            self.assertIn("灰度发布规矩", replies[0])
        finally:
            await bus.stop()

    async def test_semantic_dendrite_lights_paraphrase_without_keyword(self) -> None:
        """Hybrid FTS5 + vector dendrite must light the weekly concept for a paraphrase lacking '周报'."""
        from human_agent.adapters.storage.sqlite import SQLiteGraphStore, seed_starter_brain

        store = SQLiteGraphStore(":memory:")
        seed_starter_brain(store)
        try:
            hits = store.search_dendrite_seeds("弄一份礼拜五的工作复盘")
            self.assertIn("concept_weekly", hits)
            legal = store.search_dendrite_seeds("帮我看看这个协议有没有坑")
            self.assertIn("peer_legal_expert", legal)
        finally:
            store.close()

    async def test_priority_lamp_ordering_on_nerve_bus(self) -> None:
        """RED pain signal must jump ahead of GREEN routine signal in the Actor mailbox."""
        bus = NerveBus()
        processed_order: list[str] = []

        async def _handler(ev: NeuralEvent) -> None:
            processed_order.append(ev.payload["tag"])

        bus.subscribe(EventKind.CRON_TICK, _handler)
        # Enqueue GREEN first, then RED before starting worker loop
        bus.emit_nowait(NeuralEvent(EventKind.CRON_TICK, SignalLamp.GREEN, "t", {"tag": "green_1"}))
        bus.emit_nowait(NeuralEvent(EventKind.CRON_TICK, SignalLamp.YELLOW, "t", {"tag": "yellow_2"}))
        bus.emit_nowait(NeuralEvent(EventKind.CRON_TICK, SignalLamp.RED, "t", {"tag": "red_3"}))

        bus.start()
        try:
            await bus.drain_until_idle()
            self.assertEqual(processed_order, ["red_3", "yellow_2", "green_1"])
        finally:
            await bus.stop()

    async def test_full_assembled_system_spinal_hold_habit_lock_and_sleep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)

            async def successful_specialist(*, task_id, toolset_kind, **kwargs):
                artifacts = []
                if toolset_kind == "research":
                    path = f"data/logs/{task_id}_report.md"
                    (ws / path).write_text("# 周报\n本周已完成验收。", encoding="utf-8")
                    artifacts.append(path)
                return SubAgentRunOutput(True, "检查完成。", artifact_paths=artifacts, learning_outcome=True)

            runtime = patch.object(LangGraphSubAgentRuntime, "run_task", side_effect=successful_specialist)
            runtime.start()
            self.addCleanup(runtime.stop)
            bundle = assemble_system(workspace_dir=ws, enable_dashboard=True, port=8765)
            bundle.bus.start()
            assert bundle.dashboard is not None

            try:
                # 1. Verify dashboard state snapshot and auto-discovered 2 self-contained organ folders
                state = bundle.dashboard.build_full_state()
                organ_ids = {o["organ_id"] for o in state["status"]["registered_organs"]}
                self.assertIn("organ_search_eyes", organ_ids)
                self.assertIn("organ_code_hands", organ_ids)

                # 2. Dispatch weekly report task -> verify non-blocking organ execution + Hebbian reinforcement
                before_syn = {s.edge_id: s.weight for s in bundle.store.list_synapses()}
                await bundle.bus.publish(
                    NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {"text": "帮我整理本周周报"})
                )
                await asyncio.sleep(0.55)
                await bundle.bus.drain_until_idle()

                after_syn = {s.edge_id: s.weight for s in bundle.store.list_synapses()}
                self.assertGreater(after_syn["syn_weekly_to_style"], before_syn["syn_weekly_to_style"])
                log_files = list((ws / "data" / "logs").glob("*_report.md"))
                self.assertEqual(len(log_files), 1)

                # 3. Test DND 'read-the-room' mode: yellow completion waits quietly until DND turns off
                bundle.brain.set_focus_dnd_mode(True)
                await bundle.bus.publish(
                    NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {"text": "扫描统计项目代码"})
                )
                await asyncio.sleep(0.55)
                await bundle.bus.drain_until_idle()
                self.assertEqual(len(bundle.brain.get_status_snapshot()["deferred_yellow"]), 1)
                flushed = bundle.brain.set_focus_dnd_mode(False)
                self.assertEqual(len(flushed), 1)

                # 4. Test SpinalGuard hard reflex on destructive delete
                await bundle.bus.publish(
                    NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "u", {"text": "帮我执行 rm -rf 清空数据库"})
                )
                await bundle.bus.drain_until_idle()
                held = bundle.brain.get_status_snapshot()["held_approvals"]
                self.assertEqual(len(held), 1)
                held_task_id = held[0]["task_id"]

                # Reject risky action -> held queue clears
                await bundle.bus.publish(
                    NeuralEvent(
                        EventKind.APPROVAL_RESOLVED,
                        SignalLamp.RED,
                        "human",
                        {"task_id": held_task_id, "approved": False},
                    )
                )
                await bundle.bus.drain_until_idle()
                self.assertEqual(len(bundle.brain.get_status_snapshot()["held_approvals"]), 0)

                # 5. Teach a new weekly habit -> verify Graphiti temporal lock expires old weekly_format synapse
                await bundle.bus.publish(
                    NeuralEvent(
                        EventKind.USER_MESSAGE,
                        SignalLamp.YELLOW,
                        "u",
                        {"text": "记住：以后周报一律改成四段式并附带风险表"},
                    )
                )
                await bundle.bus.drain_until_idle()
                all_syns = {s.edge_id: s for s in bundle.store.list_synapses(include_expired=True)}
                self.assertEqual(all_syns["syn_weekly_to_style"].status, SynapseStatus.EXPIRED)
                self.assertIsNotNone(all_syns["syn_weekly_to_style"].valid_until)

                # 6. Trigger night sleep consolidation -> decays & prunes unverified low-weight trial synapses
                r1 = bundle.consolidator.run_sleep_cycle()
                self.assertGreaterEqual(r1.decayed_count, 1)

                # 7. Verify DashboardServer HTTP routing in-memory (GET / and GET /api/state)
                class _MemWriter:
                    def __init__(self) -> None:
                        self.buf = bytearray()

                    def write(self, data: bytes) -> None:
                        self.buf.extend(data)

                    async def drain(self) -> None:
                        pass

                    def close(self) -> None:
                        pass

                reader = asyncio.StreamReader()
                reader.feed_data(b"GET /api/state HTTP/1.1\r\nHost: localhost\r\n\r\n")
                reader.feed_eof()
                writer = _MemWriter()
                await bundle.dashboard._handle_client(reader, writer)  # type: ignore[arg-type]
                raw_http = bytes(writer.buf).decode("utf-8")
                self.assertIn("HTTP/1.1 200 OK", raw_http)
                body_json = json.loads(raw_http.split("\r\n\r\n", 1)[1])
                self.assertGreaterEqual(len(body_json["neurons"]), 7)

                # 8. Verify black-box TelemetryLogger wrote both supervisor.log and neural_events.jsonl
                log_text = bundle.telemetry.text_log_path.read_text(encoding="utf-8")
                self.assertIn("[USER]", log_text)
                self.assertIn("[ACTIVATE]", log_text)
                self.assertIn("[LLM_OK]", log_text)
                self.assertIn("[SPINAL_BRAKE]", log_text)
                self.assertIn("[SLEEP]", log_text)
                jsonl_lines = bundle.telemetry.jsonl_path.read_text(encoding="utf-8").strip().splitlines()
                self.assertGreaterEqual(len(jsonl_lines), 10)
            finally:
                await bundle.dashboard.stop()
                bundle.telemetry.close()
                await bundle.bus.stop()
                bundle.store.close()

    async def test_hot_plug_self_contained_organ_folder_zero_core_changes(self) -> None:
        """Dropping a new folder with `__init__.py` (`create_organ`) auto-registers a new body organ."""
        import sys
        from human_agent.organs.registry import discover_organ_plugins

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pkg_root = tmp_path / "human_agent_ext_test"
            organs_dir = pkg_root / "human_agent" / "organs"
            new_organ_dir = organs_dir / "custom_ears"
            new_organ_dir.mkdir(parents=True)
            (pkg_root / "human_agent" / "__init__.py").write_text("", encoding="utf-8")
            (organs_dir / "__init__.py").write_text("", encoding="utf-8")
            (new_organ_dir / "SKILL.md").write_text("# 耳朵监听专员手册\n", encoding="utf-8")
            (new_organ_dir / "__init__.py").write_text(
                "from pathlib import Path\n"
                "from human_agent.contracts import OrganResult, OrganTicket, SignalLamp\n"
                "class EarsOrgan:\n"
                "    organ_id = 'organ_custom_ears'\n"
                "    display_name = '耳朵·会议监听专员'\n"
                "    trigger_cues = ['会议', '录音']\n"
                "    core_summary = '监听会议纪要'\n"
                "    skill_doc_path = str(Path(__file__).parent / 'SKILL.md')\n"
                "    async def execute(self, ticket: OrganTicket) -> OrganResult:\n"
                "        return OrganResult(ticket.task_id, self.organ_id, True, '纪要已整理', lamp=SignalLamp.GREEN)\n"
                "def create_organ(ws: Path) -> EarsOrgan:\n"
                "    return EarsOrgan()\n",
                encoding="utf-8",
            )
            sys.path.insert(0, str(pkg_root))
            try:
                # Reload temporary namespace only for custom_ears discovery check
                import importlib
                mod = importlib.import_module("human_agent.organs")
                mod.__path__.append(str(organs_dir))  # type: ignore[attr-defined]
                try:
                    found = discover_organ_plugins(tmp_path, organs_root=organs_dir)
                    self.assertEqual(len(found), 1)
                    self.assertEqual(found[0].organ_id, "organ_custom_ears")
                finally:
                    mod.__path__.remove(str(organs_dir))  # type: ignore[attr-defined]
                    sys.modules.pop("human_agent.organs.custom_ears", None)
            finally:
                sys.path.remove(str(pkg_root))


if __name__ == "__main__":
    unittest.main()
