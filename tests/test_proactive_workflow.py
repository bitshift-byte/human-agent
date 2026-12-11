from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType, AppraisalDecision, AppraisalLevel, ChatTurn, EventKind, IMChannelConfig, NeuralEvent,
    ObservationEvent, ObservationSourceKind, OrganResult, ProactiveMode, SignalLamp,
)
from human_agent.core.proactive import ProspectiveTracker


class ProactiveWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.bundle = assemble_system(self.workspace, enable_dashboard=False)
        self.store = self.bundle.store.open_proactive()
        self.store.set_mode(ProactiveMode.ACTIVE)
        self.events = []
        self.bundle.bus.tap(self.events.append)
        self.bundle.bus.start()

    async def asyncTearDown(self):
        await self.bundle.brain.stop()
        await self.bundle.bus.stop()
        self.bundle.telemetry.close()
        self.bundle.store.close()

    async def settle(self):
        await self.bundle.bus.drain_until_idle()
        await asyncio.gather(*tuple(self.bundle.brain._bg_tasks))
        await self.bundle.bus.drain_until_idle()

    async def test_probe_is_read_only_and_can_reverse_to_silent(self):
        first = AppraisalDecision(AppraisalLevel.INVESTIGATE_READONLY, False, .7, .7, "缺证据",
                                  investigate_instruction="核对回执", investigate_organ="organ_code_hands")
        second = AppraisalDecision.silent("已经恢复")
        with (
            patch.object(self.bundle.brain._llm, "appraise_observation", AsyncMock(side_effect=[first, second])) as model,
            patch.object(self.bundle.brain, "_observation_evidence", AsyncMock(return_value="exit_code=0")),
            patch.object(self.bundle.brain._organs["organ_search_eyes"], "execute",
                         AsyncMock(return_value=OrganResult("inspect", "organ_search_eyes", True, "重试全绿"))) as inspect,
        ):
            self.bundle.scheduler.trigger_webhook_alarm("测试波动", "已经重试")
            await self.settle()
        ticket = inspect.await_args.args[0]
        self.assertTrue(ticket.read_only)
        self.assertTrue(ticket.proactive)
        self.assertEqual((ticket.max_steps, ticket.timeout_sec, ticket.expected_result), (12, 45, "inspect"))
        self.assertEqual(ticket.restricted_tools, [])
        self.assertIn("exit_code=0", model.await_args.kwargs["investigation_evidence"])
        self.assertEqual(self.store.journal()[0]["action"], ActionType.SILENT_LOG)
        self.assertFalse(any(e.kind in {EventKind.BRAIN_REPLY, EventKind.ORGAN_PROGRESS, EventKind.ORGAN_DISPATCH}
                             for e in self.events))

    async def test_investigation_timeout_finishes_silently_without_second_call(self):
        first = AppraisalDecision(AppraisalLevel.INVESTIGATE_READONLY, False, .7, .7, "缺证据")
        with (
            patch.object(self.bundle.brain._llm, "appraise_observation", AsyncMock(return_value=first)) as model,
            patch.object(self.bundle.brain, "_observation_evidence", AsyncMock(side_effect=TimeoutError)),
        ):
            self.bundle.scheduler.trigger_webhook_alarm("查证超时", "缺证据")
            await self.settle()
        model.assert_awaited_once()
        self.assertEqual(self.store.journal()[0]["stage"], "appraised_l0")
        self.assertFalse(any(e.kind == EventKind.BRAIN_REPLY for e in self.events))

    async def test_proposals_hold_before_write_and_only_approved_ticket_runs(self):
        target = self.workspace / "approved.txt"
        model_decision = AppraisalDecision(
            AppraisalLevel.PROPOSE_RED, True, .95, .9, "已确认", "配置需要处理。",
            proposed_action_instruction="写入 approved.txt",
            proposed_action_kind="workspace_change", proposed_scope_paths=["approved.txt"],
        )

        async def execute(ticket):
            target.write_text("approved")
            return OrganResult(ticket.task_id, ticket.organ_id, True, "已写入")

        with (
            patch.object(self.bundle.brain._llm, "appraise_observation", AsyncMock(return_value=model_decision)),
            patch.object(self.bundle.brain._organs["organ_code_hands"], "execute", AsyncMock(side_effect=execute)) as run,
        ):
            for approve in (False, True):
                self.bundle.scheduler.trigger_webhook_alarm(f"修复建议 {approve}", "检测到配置缺失")
                await self.settle()
                holds = self.bundle.brain.get_status_snapshot()["held_approvals"]
                self.assertEqual(len(holds), 1)
                self.assertEqual(holds[0]["matched_rule"], "proactive_action")
                self.assertFalse(target.exists())
                run.assert_not_called()
                await self.bundle.bus.publish(NeuralEvent(
                    EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "tester",
                    {"task_id": holds[0]["task_id"], "approved": approve},
                ))
                await self.settle()
                self.assertEqual(target.exists(), approve)
            run.assert_awaited_once()
            self.assertTrue(run.await_args.args[0].require_isolated_write)

    async def test_external_send_only_after_approval_and_with_bound_destination(self):
        gateway = self.bundle.im_gateway
        assert gateway is not None
        gateway.upsert_channel(IMChannelConfig(
            "qa_sink", "feishu", "本地测试收件端", webhook_url="http://127.0.0.1/sink",
        ))
        sent = []
        gateway._http_transport = httpx.MockTransport(
            lambda request: sent.append(request) or httpx.Response(200, json={"code": 0}),
        )
        decision = AppraisalDecision(
            AppraisalLevel.PROPOSE_RED, True, .95, .86, "有已确认的影响", "建议通知测试渠道。",
            proposed_action_instruction="向测试渠道发送固定正文。",
            proposed_action_kind="im_message", proposed_channel_id="qa_sink", proposed_message="验收收件。",
        )
        self.bundle.im_gateway.start()
        try:
            with patch.object(self.bundle.brain._llm, "appraise_observation", AsyncMock(return_value=decision)):
                for index in range(3):
                    self.bundle.scheduler.trigger_webhook_alarm(f"外发审批 {index}", "需要工作台确认")
                    await self.settle()
                    hold = self.bundle.brain.get_status_snapshot()["held_approvals"][0]
                    self.assertEqual(sent, [])
                    self.assertEqual(hold["matched_rule"], "proactive_action")
                    if index == 1:
                        gateway.upsert_channel(IMChannelConfig(
                            "qa_sink", "feishu", "配置已更换", webhook_url="http://127.0.0.1/changed",
                        ))
                    await self.bundle.bus.publish(NeuralEvent(
                        EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "tester",
                        {"task_id": hold["task_id"], "approved": index > 0},
                    ))
                    await self.settle()
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0].url.path, "/changed")
        finally:
            await gateway.stop()

    async def test_cancelled_pending_approval_stays_cancelled_on_recovery(self):
        decision = AppraisalDecision(
            AppraisalLevel.PROPOSE_RED, True, .95, .9, "已确认", "需要修正。",
            proposed_action_instruction="写入 cancel.txt",
            proposed_action_kind="workspace_change", proposed_scope_paths=["cancel.txt"],
        )
        with patch.object(self.bundle.brain._llm, "appraise_observation", AsyncMock(return_value=decision)):
            self.bundle.scheduler.trigger_webhook_alarm("取消测试", "需要确认")
            await self.settle()
        hold = self.bundle.brain.get_status_snapshot()["held_approvals"][0]
        self.assertEqual(self.bundle.brain.cancel_task(hold["task_id"])["status"], "cancelled")
        self.bundle.brain.recover_proactive()
        self.assertEqual(self.bundle.brain.get_status_snapshot()["held_approvals"], [])
        self.assertEqual(self.store.journal()[0]["approval_state"], "cancelled")

    def test_watchlist_boost_capacity_and_expiry(self):
        tracker = ProspectiveTracker()
        now = datetime.now(timezone.utc)
        for idx in range(30):
            watch = tracker.create(f"支付发布 {idx}", ["pay_test"], "支付测试失败时核对", session_id="payments", now=now)
            self.assertTrue(self.store.add_intention(watch, now.isoformat()))
        overflow = tracker.create("另一个关注点", ["ci"], "等待 CI", session_id="payments", now=now)
        self.assertFalse(self.store.add_intention(overflow, now.isoformat()))
        obs = ObservationEvent.create(ObservationSourceKind.WORKSPACE_FS, "tests", "回执", "pay_test 失败",
                                      session_id="payments", severity_hint=.75)
        matches, boost = tracker.match(obs, self.store.active_intentions(obs.session_id, now.isoformat()), now)
        self.assertGreater(boost, 0.6)
        self.assertTrue(matches)
        later = (now + timedelta(days=4)).isoformat()
        self.assertEqual(self.store.active_intentions(obs.session_id, later), [])
        self.assertTrue(self.store.add_intention(overflow, later))


class WorkbenchProjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_notice_defers_and_does_not_corrupt_chat_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = assemble_system(Path(tmp), port=0)
            assert bundle.dashboard is not None
            store = bundle.store.open_proactive()
            store.set_mode(ProactiveMode.ACTIVE)
            history = bundle.store.open_conversations()
            history.create_session("scope_a", "会话 A")
            history.create_session("scope_b", "会话 B")
            history.add_turn(ChatTurn("scope_b", "request_b", "独立聊天"))
            bundle.brain.set_focus_dnd_mode(True)
            bundle.bus.start()
            url = await bundle.dashboard.start()
            try:
                with patch.object(bundle.brain._llm, "appraise_observation", AsyncMock(return_value=AppraisalDecision(
                    AppraisalLevel.NOTIFY_YELLOW, True, .9, .7, "已确认", "请核对回执。",
                ))):
                    bundle.scheduler.publish_observation(ObservationEvent.create(
                        ObservationSourceKind.WEBHOOK, "ci", "测试报告", "已有失败", session_id="scope_a",
                        severity_hint=.96,
                    ))
                    await bundle.bus.drain_until_idle()
                    await asyncio.gather(*tuple(bundle.brain._bg_tasks))
                async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
                    self.assertEqual((await client.get("/api/proactive?session_id=scope_a")).json()["notices"], [])
                    bundle.brain.set_focus_dnd_mode(False)
                    self.assertEqual(len((await client.get("/api/proactive?session_id=scope_a")).json()["notices"]), 1)
                    self.assertEqual((await client.get("/api/proactive?session_id=scope_b")).json()["notices"], [])
                    self.assertEqual((await client.get("/api/sessions")).status_code, 200)
                    self.assertIsNone(bundle.dashboard._workspace_error)
                    self.assertEqual(history.get_turn("scope_b", "request_b").user_text, "独立聊天")
            finally:
                await bundle.dashboard.stop()
                await bundle.brain.stop()
                await bundle.bus.stop()
                bundle.telemetry.close()
                bundle.store.close()
