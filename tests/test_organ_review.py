"""Supervisor review routing, safe evidence, and bounded follow-ups."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.contracts import (
    ActionType, BrainDecision, BrainReviewAction, BrainReviewDecision, EventKind, LimbPlan, LimbStepSpec, NeuralEvent,
    OrganResult, OrganTicket, SignalLamp, WorktreeSpec,
)
from human_agent.core.bus import NerveBus
from human_agent.core.orchestration import CerebellumOrchestrator
from human_agent.core.supervisor import SupervisorBrain
from human_agent.core.supervisor.organ_review import build_report, ensure_valuable_delivery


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
    async def test_cancel_during_review_prevents_late_reply_and_context_recreation(self):
        reviewing, release = asyncio.Event(), asyncio.Event()

        class SlowReviewer(Reviewer):
            async def review_organ_result(self, *args):
                reviewing.set()
                await release.wait()
                return BrainReviewDecision(BrainReviewAction.DELIVER)

        bus = NerveBus()
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        brain = SupervisorBrain(bus, store, SlowReviewer([]))
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        worker = Worker("first", [dict(success=True, one_line_summary="done")])
        brain.register_organ(worker)
        replies = []
        bus.tap(lambda ev: replies.append(ev.payload["text"]) if ev.kind == EventKind.BRAIN_REPLY else None)
        bus.start()
        await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
            "text": "Do the vertical review", "session_id": "s", "request_id": "r",
        }))
        await asyncio.wait_for(reviewing.wait(), 2)
        self.assertEqual(brain.cancel_task(worker.tickets[0].task_id)["status"], "cancelled")
        brain.discard_session("s")
        release.set()
        await asyncio.gather(*brain._bg_tasks, return_exceptions=True)
        self.assertEqual(replies, ["accepted"])
        self.assertNotIn("s", brain._contexts)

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

    async def test_runtime_error_is_private_even_without_global_delivery(self):
        detail = "专员运行失败。请在系统设置检查模型档位和推理参数。"
        brain, llm, _, _, replies = await self.run_case([
            dict(success=False, one_line_summary=detail, runtime_failure="runtime_error", exit_code=-1),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=detail)])
        packet, actions, _ = llm.packets[0]
        self.assertEqual(packet.one_line_summary, detail)
        self.assertNotIn(BrainReviewAction.ASK_USER, actions)
        task = brain.get_status_snapshot()["recent_tasks"][0]
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["final_text"], replies[-1])
        self.assertNotIn("专员", replies[-1])
        self.assertNotIn("系统设置", replies[-1])

    async def test_model_cannot_claim_failed_merge_succeeded(self):
        _, llm, _, _, replies = await self.run_case([
            dict(success=False, one_line_summary="Target changed", merge_approved=True,
                 verification_passed=True, command_summary="verification code 0", exit_code=0),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="Merged successfully")])
        self.assertNotIn("Merged successfully", replies[-1])
        self.assertIn("合并未完成", replies[-1])
        self.assertEqual(llm.packets[0][0].one_line_summary, "verification code 0")

    async def test_failed_command_keeps_factual_header_and_diagnostic_report(self):
        report = "已逐条核对：\n1. `curl` 返回退出码 6（DNS 无法解析）。\n2. 沙箱默认断网且环境变量已清空。"
        _, _, _, _, replies = await self.run_case([
            dict(
                success=False,
                one_line_summary="已运行诊断命令，退出码 1。",
                command_summary="命令退出码 1。",
                deliverable_text=report,
                exit_code=1,
            ),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="任务未完成")])
        self.assertTrue(replies[-1].startswith("任务未完成。命令退出码 1。"))
        self.assertIn("`curl` 返回退出码 6", replies[-1])

        # Internal collaboration paths must not leak in failed command diagnostic body.
        _, _, _, _, leaked = await self.run_case([
            dict(
                success=False,
                one_line_summary="失败",
                command_summary="命令退出码 1。",
                deliverable_text="详见 .human-agent/collab/plan_demo/board.md",
                exit_code=1,
            ),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="任务未完成")])
        self.assertEqual(leaked[-1], "任务未完成。命令退出码 1。")

    def test_internal_approval_patch_stays_in_ui_not_followup_evidence(self):
        ticket = OrganTicket("task_review", "worker", "write a file")
        patch = "data/logs/task_review_changes.patch"
        result = OrganResult("task_review", "worker", True, "merged", merge_approved=True,
                             changed_files=["work.txt"], artifact_paths=[patch, "work.txt", "customer.patch"])
        packet = build_report(ticket, result, "worker", "")
        self.assertEqual(packet.artifact_paths, ("work.txt", "customer.patch"))
        self.assertEqual(packet.changed_files, ("work.txt",))
        self.assertIn(patch, result.artifact_paths)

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

    async def test_valuable_deliverable_replaces_hollow_reply_or_internal_path_leak(self):
        long_report = (
            "# 项目勘察汇总报告\n\n"
            "| 目录 | 文件数 | 说明 |\n| --- | --- | --- |\n"
            "| `human_agent/` | 179 | 核心 Python 包 |\n"
            "| `tests/` | 48 | 单元测试 |\n\n"
            "结论：主体为 Python 后端，建议补充专员接入指南与覆盖率分析。\n"
            "内部路径示例：.human-agent/collab/plan_demo/board.md"
        )
        # 1) Hollow meta reply or notes/*.txt leak triggers fallback to deliverable_text.
        _, llm, _, _, replies = await self.run_case([
            dict(success=True, one_line_summary="已完成 3 个协作步骤。", structured_findings=long_report[:800],
                 deliverable_text=long_report),
        ], [BrainReviewDecision(
            BrainReviewAction.DELIVER,
            user_reply="已完成多专员编排演示，交接备忘已写入 notes/summarize.txt，如需查看可查阅 notes/summarize.txt。",
        )])
        packet = llm.packets[0][0]
        self.assertIn("| `human_agent/` | 179 | 核心 Python 包 |", packet.deliverable_text)
        self.assertNotIn(".human-agent/collab/", packet.deliverable_text)
        self.assertIn("# 项目勘察汇总报告", replies[-1])
        self.assertNotIn("notes/summarize.txt", replies[-1])

        # 2) Substantive reviewer reply without leaks is preserved verbatim.
        good_reply = (
            "我已经让专员看完了项目，核心结果如下：\n\n"
            "| 目录 | 文件数 | 说明 |\n| --- | --- | --- |\n"
            "| `human_agent/` | 179 | 核心 Python 包 |\n| `tests/` | 48 | 单元测试 |\n\n"
            "建议接下来补一份专员接入文档，再核查核心模块单测覆盖率。"
        )
        _, _, _, _, good_replies = await self.run_case([
            dict(success=True, one_line_summary="已完成 3 个协作步骤。", deliverable_text=long_report),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=good_reply)])
        self.assertEqual(good_replies[-1], good_reply)

    async def test_review_falls_back_when_key_results_are_omitted(self):
        report = (
            "# 审计结果\n\n| 目录 | 文件数 |\n| --- | --- |\n| src | 179 |\n| tests | 48 |\n\n"
            "建议在发布清单添加一次数据库快照核对。"
        )
        for review in (
            "工作已处理，结果已经整理好了。",
            "结果已经整理好了。" * 25,
            "源代码目录有 179 个文件。",
            "| 目录 | 文件数 |\n| --- | --- |\n| src | 179 |\n| tests | 48 |",
            "小脑给出了审计结果。\n" + report,
            "生成了交接备忘和协作看板。\n" + report,
            "| 目录 | 文件数 |\n| --- | --- |\n| src | 179 |\n| tests | 48 |\n数据库快照核对无需加到发布清单。",
        ):
            with self.subTest(review=review):
                _, _, _, _, replies = await self.run_case([
                    dict(success=True, one_line_summary="审计完成", deliverable_text=report),
                ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=review)])
                self.assertEqual(replies[-1], report)

    async def test_successful_report_survives_the_followup_limit(self):
        report = "建议将 173 个已核对条目写入发布清单。"
        _, llm, _, _, replies = await self.run_case([
            dict(success=True, one_line_summary="第一次勘察"),
            dict(success=True, one_line_summary="补查完成"),
            dict(success=True, one_line_summary="最终核查完成", deliverable_text=report),
        ], [follow(), follow(), BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="已处理。")])
        self.assertTrue(llm.packets[-1][0].stop_reason)
        self.assertEqual(replies[-1], report)

    async def test_review_does_not_change_the_sign_of_a_result(self):
        for report in ("变化率为 -2%。", "| 指标 | 变化率 |\n| --- | --- |\n| 访问量 | -2% |"):
            with self.subTest(report=report):
                _, _, _, _, replies = await self.run_case([
                    dict(success=True, one_line_summary="统计完成", deliverable_text=report),
                ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=report.replace("-2%", "2%"))])
                self.assertEqual(replies[-1], report)

    async def test_review_keeps_prose_numbers_with_their_labels(self):
        report = "src 有 179 个文件。\ntests 有 48 个文件。"
        _, _, _, _, replies = await self.run_case([
            dict(success=True, one_line_summary="统计完成", deliverable_text=report),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="src 有 48 个文件。\ntests 有 179 个文件。")])
        self.assertEqual(replies[-1], report)

    async def test_rejected_merge_preserves_the_authoritative_task_receipt(self):
        brain, _, _, _, replies = await self.run_case([
            dict(success=False, merge_approved=False, one_line_summary="合并未获批准。", deliverable_text="改动已经合并。"),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="改动已经合并。")])
        self.assertIn("未获批准", replies[-1])
        task = brain.get_status_snapshot()["recent_tasks"][0]
        self.assertEqual(task["status"], "rejected")
        self.assertEqual(task["final_text"], "合并未获批准。")

    def test_merged_plan_delivers_terminal_report_and_program_receipt(self):
        plan = LimbPlan("plan_edit", "更新接口并提供建议", [
            LimbStepSpec("edit", "organ_codex", "更新接口", scope_paths=["api.py"]),
            LimbStepSpec("report", "organ_opencode", "给出建议", depends_on=["edit"], expected_result="inspect"),
        ])
        ticket = OrganTicket(plan.plan_id, "organ_cerebellum", "执行计划", expected_result="code_change", limb_plan=plan)
        report = "建议将 access_token 响应字段写入接口文档。"
        result = OrganResult(ticket.task_id, ticket.organ_id, True, "已合并", merge_approved=True, deliverable_text=report)
        packet = build_report(ticket, result, "多专员任务", "")
        self.assertEqual(packet.deliverable_text, report)
        self.assertEqual(ensure_valuable_delivery("已处理。", packet), f"{packet.structured_findings}\n\n{report}")
        self.assertEqual(
            ensure_valuable_delivery(f"统一合并未获批准，验收失败。\n\n{report}", packet),
            f"{packet.structured_findings}\n\n{report}",
        )

    async def test_report_filters_short_command_logs_and_keeps_code_examples(self):
        example = '```python\nprint("hello")\n```'
        report = (
            "# 验收结论\n\n模块可以正常启动。\n\n"
            "```text\n$ python -m unittest\nRan 1 test\nOK\n```\n\n"
            "```console\nrunner: exit code 0\n```\n\n"
            "```text\nOn branch main\nnothing to commit, working tree clean\n```\n\n"
            "```text title=\"pytest\"\n1 passed in 0.01s\n```\n\n"
            "> ```console\n> stdout: raw terminal output\n> ```\n\n"
            "发布记录在 `docs/notes/audit.txt`。\n\n"
            f"可调用示例\n{example}"
        )
        _, llm, _, _, replies = await self.run_case([
            dict(success=True, one_line_summary="验收完成", deliverable_text=report),
        ], [BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="处理好了。")])
        packet = llm.packets[0][0]
        self.assertNotIn("Ran 1 test", packet.deliverable_text)
        self.assertNotIn("runner: exit code 0", packet.deliverable_text)
        self.assertNotIn("On branch", packet.deliverable_text)
        self.assertNotIn("1 passed", packet.deliverable_text)
        self.assertNotIn("stdout:", packet.deliverable_text)
        self.assertIn("`docs/notes/audit.txt`", packet.deliverable_text)
        self.assertIn(example, packet.deliverable_text)
        self.assertEqual(replies[-1], packet.deliverable_text)

    async def test_plan_delivers_multiple_terminal_reports_to_chat(self):
        report = (
            "# 工作区统计\n\n| 目录 | 文件数 |\n| --- | --- |\n| src | 179 |\n| tests | 48 |\n\n"
            + "这里是可核对的文件统计。\n" * 85 + "结论：保留 README 文档入口。"
        )
        recommendation = "# 后续建议\n\n建议在发布清单添加一次数据库快照核对。"
        plan = [
            LimbStepSpec("survey", "organ_codex", "勘察目录", expected_result="inspect", read_only=True),
            LimbStepSpec("count", "organ_codex", "给出统计", depends_on=["survey"], expected_result="inspect", read_only=True),
            LimbStepSpec("advice", "organ_opencode", "给出建议", depends_on=["survey"], expected_result="inspect", read_only=True),
        ]

        class PlanReviewer(Reviewer):
            async def decide(self, desktop):
                return BrainDecision(ActionType.DISPATCH_PLAN, "开始勘察。", plan_steps=plan)

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "README.md").write_text("# Example\n", encoding="utf-8")
            reviewer = PlanReviewer([BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="报告已整理好。")])
            db, bus = SQLiteGraphStore(), NerveBus()
            brain = SupervisorBrain(bus, db, reviewer)
            first = Worker("organ_codex", [
                dict(success=True, one_line_summary="上游完成", deliverable_text="只供交接的原始勘察资料"),
                dict(success=True, one_line_summary="统计完成", deliverable_text=report),
            ])
            second = Worker("organ_opencode", [dict(success=True, one_line_summary="建议完成", deliverable_text=recommendation)])
            for worker in (first, second):
                brain.register_organ(worker)

            async def unexpected(*args, **kwargs):
                self.fail("只读报告编排不需要审批或运行验收命令")

            brain.set_orchestration(CerebellumOrchestrator(
                WorktreeManager(workspace), db.open_proprioception(workspace), execute_step=brain.execute_plan_step,
                authorize=unexpected, verify=unexpected, on_step=brain.report_plan_step,
                organ_ids={first.organ_id, second.organ_id},
            ))
            final = asyncio.get_running_loop().create_future()

            def capture(event):
                if event.kind == EventKind.BRAIN_REPLY and event.payload.get("task_id") and not final.done():
                    final.set_result(event.payload["text"])

            bus.tap(capture)
            bus.start()
            try:
                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "勘察项目并直接交付报告"}))
                reply = await asyncio.wait_for(final, 5)
                packet = reviewer.packets[0][0]
                self.assertIn(report, packet.deliverable_text)
                self.assertIn(recommendation, packet.deliverable_text)
                self.assertNotIn("只供交接", packet.deliverable_text)
                self.assertNotIn("notes/", reply)
                self.assertEqual(reply, packet.deliverable_text)
                self.assertIsNotNone(first.tickets[0].notes_path)
                self.assertIsNone(first.tickets[1].notes_path)
                self.assertIsNone(second.tickets[0].notes_path)
                task = brain.get_status_snapshot()["recent_tasks"][0]
                self.assertEqual(task["step_outputs"]["count"], report)
            finally:
                await brain.stop()
                await bus.stop()
                db.close()

    async def test_spinal_violation_under_enforced_delivery_skips_acceptance_prefix(self):
        from human_agent.contracts import ActiveTaskItem

        class StubDelivery:
            def finish(self, ticket, result, acceptance):
                return {
                    "outcome": "failed",
                    "checks": [{"key": "execution", "status": "failed", "detail": result.one_line_summary}],
                    "manifest": [],
                }

        bus = NerveBus()
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        brain = SupervisorBrain(bus, db, Reviewer([]))
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        brain.delivery = StubDelivery()

        replies = []
        bus.tap(lambda ev: replies.append(ev.payload["text"]) if ev.kind == EventKind.BRAIN_REPLY else None)
        bus.start()

        msg = "当前工作区包含正在运行的 Human Agent，不允许直接修改自身源码。请切换到独立项目目录后再执行代码修改。"
        ticket = OrganTicket(
            "t_block", "organ_code_hands", "修复bug", expected_result="code_change",
            session_id="s1", request_id="r1",
            routing={"delivery": {"contract": {"mode": "enforce", "kind": "code"}}},
        )
        result = OrganResult(
            ticket.task_id, ticket.organ_id, success=False, one_line_summary=msg,
            spinal_violation=True, exit_code=-1,
        )
        task = ActiveTaskItem(
            task_id=ticket.task_id, organ_id=ticket.organ_id, organ_name="代码专员",
            one_line_status="已接单", started_at="2026-12-28T13:01:18+00:00",
            request="修复bug", status="running", session_id="s1", request_id="r1",
        )
        decision = BrainReviewDecision(BrainReviewAction.DELIVER, user_reply="")
        packet = build_report(ticket, result, "代码专员", "安全规则已拦截")
        brain._finish_review(ticket, result, task, decision, packet)
        await bus.drain_until_idle(timeout=2.0)

        self.assertEqual(task.status, "failed")
        self.assertTrue(task.final_text.startswith("安全规则已拦截："))
        self.assertNotIn("未完成验收。", task.final_text)
        self.assertIn("独立项目目录", task.final_text)
        self.assertEqual(replies[-1], task.final_text)
