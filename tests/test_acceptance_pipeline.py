"""Unit tests for the next-generation 3-layer AcceptancePipeline."""

from __future__ import annotations

import json
import unittest
from dataclasses import dataclass, replace
from hashlib import sha256
from unittest.mock import patch

from human_agent.adapters.llm.openai_compat.prompt_codec import build_tools, parse_response
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.bootstrap import RuntimeConfig
from human_agent.contracts import (
    AssertionRule,
    BrainReviewAction,
    BrainReviewDecision,
    CriterionSpec,
    CriterionVerdict,
    DesktopSnapshot,
    EventKind,
    OrganResult,
    OrganTicket,
    VerificationContract,
    VerifiedFile,
)
from human_agent.core.acceptance import (
    AcceptancePipeline,
    aggregate_outcome,
    evaluate_invariants,
    parse_judge_verdicts,
    select_tier,
)
from human_agent.core.bus import NerveBus
from human_agent.core.evaluation import evaluate_explicit_contracts
from human_agent.core.supervisor import SupervisorBrain
from human_agent.core.supervisor.organ_review import build_report


class _StubJudge:
    def __init__(self, responses):
        self._responses = iter(responses)
        self.calls = []

    async def evaluate_criteria(self, **kwargs):
        self.calls.append(kwargs)
        item = next(self._responses)
        if isinstance(item, Exception):
            raise item
        return item


class _DummyWorker:
    trigger_cues = ["report"]
    core_summary = "generate report"
    skill_doc_path = None

    def __init__(self, organ_id, outcomes):
        self.organ_id = self.display_name = organ_id
        self.outcomes = iter(outcomes)
        self.tickets = []

    async def execute(self, ticket):
        self.tickets.append(ticket)
        return replace(next(self.outcomes), task_id=ticket.task_id, organ_id=ticket.organ_id)


class _DummyReviewer:
    provider_name = "test"
    review_enabled = True

    async def decide(self, desktop):
        raise NotImplementedError

    async def review_organ_result(self, packet, allowed_actions, available_organs):
        return BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=packet.deliverable_text or packet.one_line_summary)


class TestAcceptancePipeline(unittest.IsolatedAsyncioTestCase):
    async def test_l1_file_receipt_does_not_decide_content_or_requested_syntax(self) -> None:
        files = {
            "data/artifacts/settlement.md": "# 结算报告\n\nEast 净额: 2846.00 元\n总计: 7190.50 元\n".encode("utf-8"),
            "data/artifacts/ok.json": json.dumps({"total": 60}).encode("utf-8"),
            "data/artifacts/bad.json": b"{invalid json",
            "data/artifacts/bad.py": b"def broken(:\n    pass\n",
            "data/artifacts/empty.csv": b"   \n",
            "data/orders.csv": b"id,amount\n1,100\n",
        }
        reader = files.get
        # Derived numbers not present in raw source must PASS L1 when prompt mentions 金额/预算.
        ticket = OrganTicket(
            "t1", "organ_code_hands", "按公式核算金额和预算",
            user_request="核算金额和预算总计，写入 data/artifacts/settlement.md",
            expected_result="file",
        )
        res = OrganResult("t1", "organ_code_hands", True, "done", artifact_paths=["data/artifacts/settlement.md"])
        items, manifest = evaluate_invariants(
            ticket, res, read_bytes=reader,
            source_digests={"data/orders.csv": sha256(files["data/orders.csv"]).hexdigest()},
        )
        self.assertEqual(aggregate_outcome(items), "passed")
        self.assertEqual(len(manifest), 1)

        # The task may request malformed examples; the extension is not an instruction.
        judge = _StubJudge([((CriterionVerdict("meets_request", "semantic", "failed", "hard",
                   "要求可解析文件，实际无效", evidence="文件第 1 行"),), 10, 1)] * 3)
        pipeline = AcceptancePipeline(read_bytes=reader, judge=judge)
        for bad_path in ("data/artifacts/bad.json", "data/artifacts/bad.py", "data/artifacts/empty.csv"):
            bad_res = OrganResult(ticket.task_id, "organ_code_hands", True, "done", artifact_paths=[bad_path])
            bad_items, _ = evaluate_invariants(ticket, bad_res, read_bytes=reader)
            self.assertEqual(aggregate_outcome(bad_items), "passed", bad_path)
            invalid = replace(ticket, user_request="输出合法文件，内容不可为空。")
            self.assertEqual((await pipeline.evaluate(invalid, bad_res)).outcome, "failed", bad_path)
        self.assertEqual(len(judge.calls), 3)

        # Tampered source fails L1.
        tampered, _ = evaluate_invariants(ticket, res, read_bytes=reader, source_digests={"data/orders.csv": "0" * 64})
        self.assertEqual(aggregate_outcome(tampered), "failed")

    def test_l1_code_invariants_check_commit_scope_and_tests(self) -> None:
        ticket = OrganTicket("t_code", "organ_code_hands", "fix", expected_result="code_change", scope_paths=["pkg/cart.py"])
        good = OrganResult(
            "t_code", "organ_code_hands", True, "ok",
            commit_sha="abcdef123456", changed_files=["pkg/cart.py"],
            exit_code=0, verification_passed=True, verification_exit_code=0,
            verification_message="Ran 6 tests in 0.01s\nOK",
        )
        items, _ = evaluate_invariants(ticket, good, read_bytes=lambda _p: None)
        self.assertEqual(aggregate_outcome(items), "passed")

        out_of_scope = OrganResult(
            "t_code", "organ_code_hands", True, "ok",
            commit_sha="abcdef123456", changed_files=["tests/test_cart.py"],
            exit_code=0, verification_passed=True, verification_exit_code=0,
            verification_message="Ran 6 tests in 0.01s\nOK",
        )
        bad_items, _ = evaluate_invariants(ticket, out_of_scope, read_bytes=lambda _p: None)
        self.assertEqual(aggregate_outcome(bad_items), "failed")

    def test_l2_explicit_contracts_and_schema_criteria(self) -> None:
        files = {"data/artifacts/out.json": json.dumps({"total": 60, "top_ip": "1.2.3.4"})}
        ticket = OrganTicket(
            "t_l2", "organ_code_hands", "输出统计", expected_result="file",
            acceptance_criteria=[CriterionSpec("keys", "必须包含 total 和 top_ip", mode="schema", check_expr="json_keys:total,top_ip")],
        )
        res = OrganResult("t_l2", "organ_code_hands", True, "ok", artifact_paths=["data/artifacts/out.json"])
        passed = evaluate_explicit_contracts(ticket, res, read_text=files.get)
        self.assertEqual(aggregate_outcome(passed), "passed")

        bad_ticket = OrganTicket(
            "t_l2", "organ_code_hands", "输出统计", expected_result="file",
            routing={"verification_contract": VerificationContract(
                "vc_1", 1, "data/artifacts/out.json",
                rules=(AssertionRule("k", "json_keys", target="data/artifacts/out.json", expected=["missing_key"]),),
            )},
        )
        failed = evaluate_explicit_contracts(bad_ticket, res, read_text=files.get)
        self.assertEqual(aggregate_outcome(failed), "failed")

    def test_l3_tier_routing_and_anti_over_rejection(self) -> None:
        self.assertEqual(select_tier(OrganTicket("a", "o", "q", expected_result="inspect"), OrganResult("a", "o", True, "")), 0)
        self.assertEqual(select_tier(OrganTicket("a", "o", "q", expected_result="inspect"), OrganResult("a", "o", True, "ok")), 2)
        self.assertEqual(select_tier(OrganTicket("b", "o", "q", expected_result="code_change"), OrganResult("b", "o", True, "ok")), 1)
        self.assertEqual(
            select_tier(
                OrganTicket("c", "o", "q", expected_result="file"),
                OrganResult("c", "o", True, "ok", artifact_paths=["data/artifacts/r.md"]),
            ),
            2,
        )

        criteria = (CriterionSpec("calc", "金额核算准确", mode="judge", severity="hard"),)
        # Ungrounded failed verdict MUST be downgraded to unknown.
        ungrounded = parse_judge_verdicts(
            json.dumps({"items": [{"criterion_id": "calc", "status": "failed", "detail": "看着不对", "evidence": ""}]}),
            criteria,
        )
        self.assertEqual(ungrounded[0].status, "unknown")
        self.assertEqual(aggregate_outcome(ungrounded), "unknown")

        # Grounded failed verdict stays failed and triggers repair.
        grounded = parse_judge_verdicts(
            json.dumps({"items": [{"criterion_id": "calc", "status": "failed", "detail": "East 净额错误", "evidence": "报告 9999 vs 重算 2846", "fix_hint": "改为 2846.00"}]}),
            criteria,
        )
        self.assertEqual(grounded[0].status, "failed")
        self.assertEqual(aggregate_outcome(grounded), "failed")

        # Unparseable output degrades cleanly to unknown.
        broken = parse_judge_verdicts("not json at all", criteria)
        self.assertEqual(broken[0].status, "unknown")

    async def test_pipeline_judge_timeout_degrades_to_unknown_without_blocking(self) -> None:
        files = {"data/artifacts/report.md": b"# OK\ncontent\n"}
        pipeline = AcceptancePipeline(
            read_bytes=files.get,
            judge=_StubJudge([TimeoutError("judge timeout")]),
            judge_enabled=True,
        )
        ticket = OrganTicket("t_to", "organ_code_hands", "写报告", expected_result="file")
        res = OrganResult("t_to", "organ_code_hands", True, "done", artifact_paths=["data/artifacts/report.md"])
        receipt = await pipeline.evaluate(ticket, res)
        self.assertEqual(receipt.tier, 2)
        self.assertEqual(receipt.outcome, "unknown")
        audit = receipt.to_audit_dict()
        self.assertNotIn("pipeline_version", audit)
        self.assertEqual(audit["tier"], 2)
        self.assertEqual(audit["outcome"], "unknown")

    async def test_review_coordinator_triggers_single_targeted_repair_on_grounded_failure(self) -> None:
        files = {"data/artifacts/settlement.md": b"# report\nEast: 9999.00\n"}
        judge = _StubJudge([
            (
                (CriterionVerdict(
                    "meets_request", "semantic", "failed", "hard",
                    "East 净额计算错误", evidence="报告 9999.00 vs 独立重算 2846.00", fix_hint="将 East 改为 2846.00",
                ),),
                500, 1200,
            ),
            (
                (CriterionVerdict(
                    "meets_request", "semantic", "passed", "hard",
                    "各地区重算一致", evidence="East=2846.00 核对无误",
                ),),
                450, 900,
            ),
        ])
        pipeline = AcceptancePipeline(read_bytes=files.get, judge=judge, judge_enabled=True)
        bus = NerveBus()
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        brain = SupervisorBrain(bus, db, _DummyReviewer())
        brain.acceptance_pipeline = pipeline
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)

        first_res = OrganResult("t_r1", "organ_code_hands", True, "初稿完成", artifact_paths=["data/artifacts/settlement.md"], deliverable_text="East: 9999.00")
        second_res = OrganResult("t_r2", "organ_code_hands", True, "已修正", artifact_paths=["data/artifacts/settlement.md"], deliverable_text="East: 2846.00")
        worker = _DummyWorker("organ_code_hands", [first_res, second_res])
        brain.register_organ(worker)

        replies = []
        bus.tap(lambda ev: replies.append(ev.payload["text"]) if ev.kind == EventKind.BRAIN_REPLY else None)
        bus.start()

        ticket = OrganTicket("t_r1", "organ_code_hands", "写结算报告", user_request="核算并写 data/artifacts/settlement.md", expected_result="file", session_id="s1", request_id="r1")
        brain._dispatch_or_hold(worker, ticket, "开始", "", "r1")
        import asyncio
        for _ in range(50):
            if brain.get_status_snapshot()["recent_tasks"]:
                break
            await asyncio.sleep(0.02)
        await bus.drain_until_idle(timeout=5.0)

        self.assertEqual(len(worker.tickets), 2)
        self.assertIn("2846.00", worker.tickets[1].instruction)
        final_task = brain.get_status_snapshot()["recent_tasks"][0]
        self.assertEqual(final_task["status"], "completed")
        self.assertEqual(final_task["acceptance"]["outcome"], "passed")
        self.assertTrue(final_task["acceptance"]["corrected"])
        self.assertEqual(final_task["acceptance"]["repair_count"], 1)

    def test_prompt_codec_parses_acceptance_criteria_and_config_flags(self) -> None:
        from openai.types.chat import ChatCompletionMessage

        cfg = RuntimeConfig.from_env({
            "HUMAN_AGENT_VERIFIER_ENABLED": "0",
            "HUMAN_AGENT_VERIFIER_TIMEOUT_SEC": "999",
        })
        self.assertFalse(cfg.verifier_enabled)
        self.assertEqual(cfg.verifier_timeout_sec, 180)
        default_cfg = RuntimeConfig.from_env({})
        self.assertTrue(default_cfg.verifier_enabled)
        self.assertEqual(default_cfg.verifier_timeout_sec, 60)

        desk = DesktopSnapshot("", [], [], [], "核算报表", available_organs=[
            {"organ_id": "organ_code_hands", "display_name": "代码专员", "core_summary": "写代码"},
        ])
        tool = next(t["function"] for t in build_tools(desk) if t["function"]["name"] == "dispatch_organ")
        self.assertIn("acceptance_criteria", tool["parameters"]["properties"])
        call = {
            "id": "c1", "type": "function",
            "function": {
                "name": "dispatch_organ",
                "arguments": json.dumps({
                    "target_organ": "organ_code_hands",
                    "organ_instruction": "核算订单",
                    "source_needed": "data/orders.csv",
                    "expected_result": "file",
                    "acceptance_criteria": [
                        {"id": "net_sum", "description": "各地区净额与总计严格一致", "mode": "judge", "severity": "hard"},
                    ],
                }),
            },
        }
        decision = parse_response(ChatCompletionMessage(role="assistant", tool_calls=[call]), desk)
        self.assertEqual(len(decision.acceptance_criteria), 1)
        self.assertEqual(decision.acceptance_criteria[0].id, "net_sum")

    def test_continue_organ_review_repairs_file_in_place_without_worktree(self) -> None:
        bus = NerveBus()
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        brain = SupervisorBrain(bus, db, _DummyReviewer())
        worker = _DummyWorker("organ_search_eyes", [])
        brain.register_organ(worker)

        ticket = OrganTicket(
            "t_fix1", "organ_search_eyes", "核算并写入报告",
            user_request="核算并写入 data/artifacts/report.md",
            expected_result="file",
            scope_paths=["data/artifacts/report.md"],
            session_id="s1",
            request_id="r1",
        )
        result = OrganResult(
            "t_fix1", "organ_search_eyes", True, "初稿完成",
            artifact_paths=["data/artifacts/report.md"],
            deliverable_text="错误数值",
        )
        from human_agent.contracts import ActiveTaskItem
        task = ActiveTaskItem("t_fix1", "organ_search_eyes", "检索专员", "running", "初稿完成")
        task.followup_timeline.append({"round": 0})
        packet = build_report(ticket, result, "检索专员", "")
        decision = BrainReviewDecision(
            BrainReviewAction.FOLLOWUP_SAME_ORGAN,
            followup_instruction="修正 East 净额为 2846.00",
            gap_reason="acceptance_repair",
        )
        dispatched = []
        with patch.object(brain, "_dispatch_or_hold", side_effect=lambda *args, **kwargs: dispatched.append(args)):
            ok = brain._continue_organ_review(ticket, result, task, packet, decision)
        self.assertTrue(ok)
        self.assertEqual(len(dispatched), 1)
        retry_ticket = dispatched[0][1]
        self.assertFalse(retry_ticket.require_isolated_write)
        self.assertFalse(retry_ticket.read_only)
        self.assertEqual(retry_ticket.scope_paths, ["data/artifacts/report.md"])

    def test_can_fast_deliver_parallel_read_only_plan_and_rejects_partial(self) -> None:
        from human_agent.contracts import LimbPlan, LimbStepSpec
        from human_agent.core.supervisor.organ_review import can_fast_deliver

        plan = LimbPlan(
            "plan_ro", "对比两个模块",
            steps=[
                LimbStepSpec("s1", "organ_code_hands", "检查 payment.py", expected_result="inspect"),
                LimbStepSpec("s2", "organ_code_hands", "检查 notification.py", expected_result="inspect"),
            ],
        )
        ticket = OrganTicket("plan_ro", "organ_cerebellum", "audit", expected_result="inspect", limb_plan=plan)
        ok_res = OrganResult("plan_ro", "organ_cerebellum", True, "已完成全部并行检查。", exit_code=0, deliverable_text="### 汇总\n缺陷定位完成")
        ok_pkt = build_report(ticket, ok_res, "编排器", "")
        self.assertTrue(can_fast_deliver(ticket, ok_res, ok_pkt))

        partial_res = OrganResult("plan_ro", "organ_cerebellum", True, "并行检查部分完成（1/2 步成功）；失败步骤：s2。", exit_code=0, deliverable_text="部分结果")
        partial_pkt = build_report(ticket, partial_res, "编排器", "")
        self.assertFalse(can_fast_deliver(ticket, partial_res, partial_pkt))

    async def test_judge_adapter_uses_engineering_toolset_with_readonly_allowlist(self) -> None:
        from types import SimpleNamespace
        from human_agent.adapters.acceptance.judge_adapter import ToolUsingJudgeAdapter

        captured = {}

        class _FakeRuntime:
            async def run_task(self, **kwargs):
                captured.update(kwargs)
                for path in ("data/artifacts/r.md", "data/orders.csv"):
                    runtime.call_args.kwargs["on_stream"](kwargs["task_id"], "verifier_judge",
                        {"kind": "tool_end", "status": "done", "read_path": path})
                return SimpleNamespace(
                    success=True,
                    deliverable_text=json.dumps({
                        "items": [{"criterion_id": "c1", "status": "passed", "detail": "ok", "evidence": "2846.00"}]
                    }),
                    one_line_summary="",
                )

        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.LangGraphSubAgentRuntime", return_value=_FakeRuntime()) as runtime:
            adapter = ToolUsingJudgeAdapter(workspace_dir=".")
        verdicts, _tokens, _ms = await adapter.evaluate_criteria(
            user_request="核算订单",
            criteria=(CriterionSpec("c1", "金额正确", mode="judge", severity="hard"),),
            artifact_paths=("data/artifacts/r.md",),
            source_paths=("data/orders.csv",),
            result_summary="ok",
        )
        self.assertEqual(verdicts[0].status, "passed")
        self.assertEqual(captured["toolset_kind"], "engineering")
        self.assertFalse(captured["writable"])
        self.assertIn("run_workspace_command", captured["allowed_tools"])
        self.assertNotIn("write_workspace_file", captured["allowed_tools"])
        self.assertNotIn("apply_patch", captured["allowed_tools"])
