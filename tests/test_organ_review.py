"""Supervisor review routing, safe evidence, and bounded follow-ups."""
from __future__ import annotations

import asyncio
import unittest

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    ActionType, BrainDecision, BrainReviewAction, BrainReviewDecision, EventKind, NeuralEvent,
    OrganResult, SignalLamp, WorktreeSpec,
)
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain


class Worker:
    trigger_cues = ["vertical"]
    core_summary = "run the task"
    skill_doc_path = None

    def __init__(self, organ_id, outcomes):
        self.organ_id = self.display_name = organ_id
        self.outcomes = iter(outcomes)
        self.tickets = []

    async def execute(self, ticket):
        self.tickets.append(ticket)
        return OrganResult(ticket.task_id, self.organ_id, **next(self.outcomes))


class Reviewer:
    provider_name = "test"
    def __init__(self, reviews):
        self.reviews = iter(reviews)
        self.packets = []

    async def decide(self, desktop):
        return BrainDecision(ActionType.DISPATCH_ORGAN, "accepted", "first", desktop.current_input)

    async def review_organ_result(self, packet, allowed_actions, available_organs):
        self.packets.append((packet, allowed_actions, available_organs))
        decision = next(self.reviews)
        if isinstance(decision, Exception):
            raise decision
        return decision


def follow(target=None):
    action = BrainReviewAction.HANDOFF_OTHER_ORGAN if target else BrainReviewAction.FOLLOWUP_SAME_ORGAN
    return BrainReviewDecision(action, followup_instruction="Check the missing clause", target_organ=target)


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, outcomes, reviews, other=()):
        bus = NerveBus()
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        llm = Reviewer(reviews)
        brain = SupervisorBrain(bus, db, llm)
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        first = Worker("first", outcomes)
        second = Worker("second", other)
        brain.register_organ(first)
        brain.register_organ(second)
        done = asyncio.Event()
        replies = []

        def tap(event):
            if event.kind == EventKind.BRAIN_REPLY:
                replies.append(event.payload["text"])
                if event.payload.get("task_id"):
                    done.set()

        bus.tap(tap)
        bus.start()
        await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "Do the vertical review"}))
        await asyncio.wait_for(done.wait(), 2)
        return brain, llm, first, second, replies

    async def test_same_organ_resume_and_single_root_card(self):
        worktree = WorktreeSpec("checkout", "branch", "/checkout", "base")
        brain, llm, first, _, replies = await self.run_case([
            dict(success=False, one_line_summary="Original failure", exit_code=1, cli_session_id="abc",
                 worktree=worktree, structured_findings="x" * 1200, detail_file_path="PRIVATERAW.log"),
            dict(success=True, one_line_summary="Original success"),
        ], [follow(), BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="Reviewed delivery")])
        start, retry = first.tickets
        self.assertEqual(retry.root_task_id, start.task_id)
        self.assertEqual(retry.followup_round, 1)
        self.assertEqual((retry.cli_session_id, retry.worktree), ("abc", worktree))
        self.assertIn("Original failure", retry.previous_attempt_summary)
        packet = llm.packets[0][0]
        self.assertEqual(len(packet.structured_findings), 800)
        self.assertNotIn("PRIVATERAW", str(packet.to_dict()))
        self.assertEqual(replies, ["accepted", "Reviewed delivery"])
        tasks = brain.get_status_snapshot()["recent_tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual([attempt["round"] for attempt in tasks[0]["followup_timeline"]], [0, 1])

    async def test_handoff_and_hard_cap(self):
        result = dict(success=False, one_line_summary="Blocked")
        _, llm, first, second, replies = await self.run_case(
            [result], [follow("second"), follow(), follow()], [result, result],
        )
        self.assertEqual(len(first.tickets) + len(second.tickets), 3)
        self.assertEqual(second.tickets[0].handoff_packets[0].from_organ_id, "first")
        self.assertNotIn(BrainReviewAction.FOLLOWUP_SAME_ORGAN, llm.packets[-1][1])
        self.assertIn("Blocked", replies[-1])

    async def test_approval_rejection_and_identical_error_stop_retries(self):
        for outcomes, count in [
            ([dict(success=False, one_line_summary="Rejected", merge_approved=False)], 1),
            ([dict(success=False, one_line_summary="Rejected", baseline_approved=False)], 1),
            ([dict(success=False, one_line_summary="Same error", exit_code=3)] * 2, 2),
        ]:
            with self.subTest(count=count, outcomes=outcomes):
                _, llm, first, _, _ = await self.run_case(outcomes, [follow()] * count)
                self.assertEqual(len(first.tickets), count)
                self.assertNotIn(BrainReviewAction.FOLLOWUP_SAME_ORGAN, llm.packets[-1][1])

    async def test_ask_user_and_reviewer_failure(self):
        _, llm, first, _, replies = await self.run_case(
            [dict(success=False, one_line_summary="Need material", needs_input=True)],
            [BrainReviewDecision(BrainReviewAction.ASK_USER, user_reply="Please provide the source path")],
        )
        self.assertEqual(llm.packets[0][1], frozenset({BrainReviewAction.ASK_USER}))
        self.assertEqual(len(first.tickets), 1)
        self.assertEqual(replies[-1], "Please provide the source path")
        _, _, _, _, replies = await self.run_case(
            [dict(success=True, one_line_summary="Fallback answer")], [RuntimeError("review unavailable")],
        )
        self.assertEqual(replies[-1], "Fallback answer")

    async def test_model_cannot_claim_failed_merge_succeeded(self):
        _, llm, _, _, replies = await self.run_case([
            dict(success=False, one_line_summary="Target changed", merge_approved=True,
                 verification_passed=True, command_summary="verification code 0", exit_code=0),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="Merged successfully")])
        self.assertNotIn("Merged successfully", replies[-1])
        self.assertIn("合并未完成", replies[-1])
        self.assertEqual(llm.packets[0][0].one_line_summary, "verification code 0")

    async def test_program_merge_receipt_replaces_before_merge_worker_claim(self):
        _, llm, _, _, replies = await self.run_case([
            dict(success=True, one_line_summary="已合并", structured_findings="正在等待审批，未提交合并",
                 merge_approved=True, verification_passed=True, verification_exit_code=0),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="已批准并完成交付")])
        packet = llm.packets[0][0]
        self.assertTrue(packet.merge_completed)
        self.assertNotIn("未提交合并", packet.structured_findings)
        self.assertIn("退出码 0", packet.structured_findings)
        self.assertEqual(replies[-1], "已批准并完成交付")
