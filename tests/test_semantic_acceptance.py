"""Regression probes for the live review paths. No benchmark labels enter production."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from human_agent.adapters.acceptance import ToolUsingJudgeAdapter
from human_agent.adapters.acceptance.judge_adapter import _is_mutating_command
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    CriterionSpec,
    CriterionVerdict,
    HabitContextItem,
    LearnedHabitSpec,
    OrganResult,
    OrganTicket,
    SemanticReview,
    TaskContextPack,
)
from human_agent.core.acceptance import (
    AcceptancePipeline,
    aggregate_outcome,
    evaluate_invariants,
    parse_judge_verdicts,
)
from human_agent.core.goals import ground_review
from human_agent.core.plasticity import SynapticPlasticity


class SemanticAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.files = {"report.md": b"draft", "source.txt": b"v1"}
        self.ticket = OrganTicket("r", "eyes", "review", expected_result="file", source_needed="source.txt")
        self.result = OrganResult("r", "eyes", True, "done", artifact_paths=["report.md"])
        self.judge = AsyncMock()
        self.pipeline = AcceptancePipeline(read_bytes=self.files.get, judge=self.judge)
        self.passed = CriterionVerdict("meets_request", "semantic", "passed", "hard",
                                       "confirmed", evidence="draft and source line 1")

    async def test_no_disabled_empty_duplicate_or_unsubstantiated_success(self):
        disabled = AcceptancePipeline(read_bytes=self.files.get, judge_enabled=False)
        self.assertEqual((await disabled.evaluate(self.ticket, self.result)).outcome, "unknown")
        for items in ((), (self.passed, self.passed),
                      (CriterionVerdict("meets_request", "semantic", "passed", "hard", "ok"),)):
            self.judge.evaluate_criteria.return_value = (items, 0, 0)
            self.assertEqual((await self.pipeline.evaluate(self.ticket, self.result)).outcome, "unknown")

    async def test_no_schema_shortcut_or_auto_pass_from_soft_criteria(self):
        self.ticket.acceptance_criteria = [CriterionSpec(
            "legacy", "检查数字而非逐字比对", mode="schema", check_expr="contains:120000",
        )]
        self.files["report.md"] = "12 万元".encode()
        self.judge.evaluate_criteria.return_value = ((self.passed,), 0, 0)
        self.assertEqual((await self.pipeline.evaluate(self.ticket, self.result)).outcome, "unknown")
        self.assertEqual(len(self.judge.evaluate_criteria.await_args.kwargs["criteria"]), 2)
        self.judge.evaluate_criteria.return_value = ((self.passed, CriterionVerdict(
            "legacy", "semantic", "passed", "hard", "单位等价", evidence="12 万元等于 120000 元",
        )), 0, 0)
        self.assertEqual((await self.pipeline.evaluate(self.ticket, self.result)).outcome, "passed")

    async def test_mutation_while_awaiting_judge(self):
        for name in self.files:
            async def change(**kwargs):
                self.files[name] += b"changed"
                return (self.passed,), 0, 1
            self.judge.evaluate_criteria.side_effect = change
            receipt = await self.pipeline.evaluate(self.ticket, self.result)
            self.assertEqual(receipt.outcome, "unknown")

    async def test_claimed_evidence_without_a_read_is_insufficient(self):
        claim = json.dumps({"items": [self.passed.to_dict()]})
        runtime = SimpleNamespace(run_task=AsyncMock(return_value=SimpleNamespace(
            success=True, deliverable_text=claim, one_line_summary="",
        )))
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.LangGraphSubAgentRuntime",
                   return_value=runtime):
            adapter = ToolUsingJudgeAdapter(workspace_dir=".")
        pipeline = AcceptancePipeline(read_bytes=self.files.get, judge=adapter)
        self.assertEqual((await pipeline.evaluate(self.ticket, self.result)).outcome, "unknown")

    def test_duplicate_ids_and_invalid_line_numbers(self):
        item = self.passed.to_dict()
        criteria = (CriterionSpec("meets_request", "check"),)
        self.assertEqual(parse_judge_verdicts(json.dumps({"items": [item, item]}), criteria)[0].status, "unknown")
        for line in (2, 9):
            proposal = SemanticReview(status="passed", detail="ok", references=[
                {"document":"draft", "line":1}, {"document":"input.txt", "line":line},
            ])
            self.assertEqual(ground_review(proposal, "ok", {"input.txt":"yes\n \n"}).status, "unknown")

    def test_readonly_judge_allows_python_comparisons_and_blocks_mutations(self):
        self.assertFalse(_is_mutating_command('python3 -c "vals=[1,5,9]; print([x for x in vals if x > 3 and x >= 5])"'))
        self.assertFalse(_is_mutating_command("python3 -c 'def f(x: int) -> bool: return x > 0\nprint(f(2))'"))
        self.assertTrue(_is_mutating_command("echo hi > out.txt"))
        self.assertTrue(_is_mutating_command("cat a.txt >> b.txt"))
        self.assertTrue(_is_mutating_command("rm -rf /tmp/foo"))
        self.assertTrue(_is_mutating_command("sed -i 's/a/b/' file.txt"))
        self.assertTrue(_is_mutating_command('python3 -c "open(\'x.txt\', \'w\').write(\'bad\')"'))
        self.assertTrue(_is_mutating_command('python3 -c "from pathlib import Path; Path(\'x\').write_text(\'bad\')"'))

    async def test_nonexistent_prose_filename_does_not_abort_semantic_judge(self):
        self.ticket.user_request = "不要生成 old_draft.md，只读取 source.txt 并输出 report.md"
        self.judge.evaluate_criteria.return_value = ((self.passed,), 120, 40)
        receipt = await self.pipeline.evaluate(self.ticket, self.result)
        self.assertEqual(receipt.outcome, "passed")
        self.assertEqual(self.judge.evaluate_criteria.await_args.kwargs["source_paths"], ("source.txt",))

    def test_think_tags_parsed_and_custom_test_runner_not_rejected(self):
        criteria = (CriterionSpec("meets_request", "check"),)
        raw = "<think>let me verify...</think>\n```json\n" + json.dumps({"items": [self.passed.to_dict()]}) + "\n```"
        verdicts = parse_judge_verdicts(raw, criteria)
        self.assertEqual(verdicts[0].status, "passed")

        code_ticket = OrganTicket("c1", "organ_code_hands", "fix", expected_result="code_change", verify_command="cargo test")
        code_res = OrganResult(
            "c1", "organ_code_hands", True, "ok",
            commit_sha="1234567890ab", changed_files=["src/lib.rs"],
            exit_code=0, verification_passed=True, verification_exit_code=0,
            verification_message="test result: ok. 4 passed; 0 failed",
        )
        items, _ = evaluate_invariants(code_ticket, code_res, read_bytes=lambda _p: None)
        self.assertEqual(aggregate_outcome(items), "passed")

    async def test_code_change_ignores_internal_patch_artifact_and_reviews_changed_files(self):
        files = {"pkg/cart.py": b"def total(): return 10\n", "tests/test_cart.py": b"assert True\n"}
        pipeline = AcceptancePipeline(read_bytes=files.get, judge=self.judge)
        ticket = OrganTicket(
            "t_code", "organ_code_hands", "fix cart",
            user_request="修复 pkg/cart.py 并通过 tests/test_cart.py",
            expected_result="code_change",
            source_needed="pkg/cart.py, tests/test_cart.py",
            verify_command="python3 -m unittest tests.test_cart",
        )
        res = OrganResult(
            "t_code", "organ_code_hands", True, "done",
            commit_sha="1234567890ab",
            changed_files=["pkg/cart.py"],
            artifact_paths=["data/logs/t_code_changes.patch"],
            exit_code=0, verification_passed=True, verification_exit_code=0,
            verification_message="Ran 6 tests in 0.01s\nOK",
        )
        self.judge.evaluate_criteria.return_value = ((self.passed,), 150, 80)
        receipt = await pipeline.evaluate(ticket, res)
        self.assertEqual(receipt.outcome, "passed")
        self.assertEqual(self.judge.evaluate_criteria.await_args.kwargs["artifact_paths"], ("pkg/cart.py",))
        self.assertEqual(self.judge.evaluate_criteria.await_args.kwargs["source_paths"], ("tests/test_cart.py",))

    def test_spinal_policy_allows_readonly_payment_code_audit_but_blocks_real_transfers(self):
        from human_agent.core.spinal_guard import DefaultSpinalPolicy

        policy = DefaultSpinalPolicy()
        readonly_audit = OrganTicket(
            "t_ro", "organ_code_hands", "只读排查 services/payment.py 中的扣款逻辑缺陷",
            user_request="排查 services/payment.py 的缺陷", expected_result="inspect", read_only=True,
        )
        self.assertTrue(policy.inspect(readonly_audit).allowed)

        real_transfer = OrganTicket(
            "t_pay", "organ_code_hands", "调用接口给用户扣款 500 元",
            user_request="帮我扣款 500 元", expected_result="command", read_only=False,
        )
        self.assertFalse(policy.inspect(real_transfer).allowed)

    async def test_semantic_habit_criterion_settles_plasticity_without_regex_rules(self):
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        plasticity = SynapticPlasticity()
        habit_neuron, edges, _ = plasticity.encode_new_habit(
            store,
            LearnedHabitSpec(
                topic_key="exec_summary",
                title="汇报先给结论",
                trigger_cues=["汇报", "报告"],
                core_summary="每次汇报必须先给核心结论再附风险等级表",
            ),
        )
        habit_id = habit_neuron.neuron_id
        ticket = OrganTicket(
            "t_hab", "organ_search_eyes", "写汇报",
            user_request="根据 source.txt 写汇报到 report.md",
            expected_result="file",
            source_needed="source.txt",
            used_edge_ids=[edges[0].edge_id],
            context_pack=TaskContextPack(
                applied_habits=[HabitContextItem("汇报先给结论", "每次汇报必须先给核心结论再附风险等级表", habit_id=habit_id)]
            ),
        )
        res = OrganResult("t_hab", "organ_search_eyes", True, "done", artifact_paths=["report.md"])
        self.judge.evaluate_criteria.return_value = (
            (
                self.passed,
                CriterionVerdict(f"habit:{habit_id}", "semantic", "passed", "soft", "已遵循偏好", evidence="report.md L1-L5"),
            ),
            100,
            50,
        )
        receipt = await self.pipeline.evaluate(ticket, res)
        self.assertEqual(receipt.outcome, "passed")
        updated = plasticity.assess_delivery(store, ticket, res, project_key="proj", acceptance_audit=receipt.to_audit_dict())
        self.assertTrue(updated)
        exp = plasticity.habit_experience(store, project_key="proj", root_task_id="t_hab")
        self.assertEqual(len(exp), 1)
        self.assertEqual(exp[0]["met"], 1)

    async def test_mismatched_task_or_rejected_approval_never_reaches_model(self):
        self.result.approval_denied = True
        receipt = await self.pipeline.evaluate(self.ticket, self.result)
        self.assertEqual(receipt.outcome, "unknown")
        self.result.approval_denied = False
        self.result.task_id = "another"
        self.assertEqual((await self.pipeline.evaluate(self.ticket, self.result)).outcome, "unknown")
        self.judge.evaluate_criteria.assert_not_awaited()

    async def test_malformed_example_is_allowed_when_requested(self):
        self.ticket.user_request = "给我一个缺少右括号的 JSON 错误示例"
        self.result.artifact_paths = ["invalid.json"]
        self.files["invalid.json"] = b'{"a":1'
        self.judge.evaluate_criteria.return_value = ((self.passed,), 10, 1)
        receipt = await self.pipeline.evaluate(self.ticket, self.result)
        self.assertEqual(receipt.outcome, "passed")
        self.assertEqual(self.judge.evaluate_criteria.await_args.kwargs["user_request"], self.ticket.user_request)

    async def test_two_reviews_interleaved_cannot_share_a_read_receipt(self):
        import asyncio

        gate = asyncio.Event()
        first = asyncio.Event()

        async def run_task(task_id, **kwargs):
            if not first.is_set():
                for path in ("report.md", "source.txt"):
                    emit(task_id, "verifier_judge", {"kind": "tool_end", "status": "done", "read_path": path})
                first.set()
                await gate.wait()
            else:
                gate.set()
            return SimpleNamespace(success=True, one_line_summary="",
                                   deliverable_text=json.dumps({"items": [self.passed.to_dict()]}))

        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.LangGraphSubAgentRuntime",
                   return_value=SimpleNamespace(run_task=run_task)) as runtime:
            adapter = ToolUsingJudgeAdapter(workspace_dir=".")
            emit = runtime.call_args.kwargs["on_stream"]
        pipeline = AcceptancePipeline(read_bytes=self.files.get, judge=adapter)
        a = asyncio.create_task(pipeline.evaluate(self.ticket, self.result))
        await asyncio.wait_for(first.wait(), 2)
        second = await pipeline.evaluate(self.ticket, self.result)
        self.assertEqual((await a).outcome, "passed")
        self.assertEqual(second.outcome, "unknown")

    async def test_declared_missing_source_cannot_be_ignored_as_an_example(self):
        self.ticket.source_needed = "missing.txt"
        self.judge.evaluate_criteria.return_value = ((self.passed,), 100, 2)
        receipt = await self.pipeline.evaluate(self.ticket, self.result)
        self.assertEqual(receipt.outcome, "unknown")
        self.judge.evaluate_criteria.assert_not_awaited()

    def test_soft_unknown_cannot_train_a_skill_even_if_title_matches(self):
        from human_agent.contracts import VerifiedFile
        from human_agent.core.skill_evolution import skill_outcome

        self.ticket.context_pack = TaskContextPack(applied_habits=[
            HabitContextItem("标题", "首行必须是蓝杉简讯", habit_id="blue"),
        ])
        file = VerifiedFile("report.md", "1" * 64, ("蓝杉简讯",))
        self.result.acceptance_outcome = "passed"
        self.result.reviewed_habits = {}
        self.assertEqual(skill_outcome(self.ticket, self.result, file), "unknown")
        self.result.reviewed_habits = {"blue": "violated"}
        self.assertEqual(skill_outcome(self.ticket, self.result, file), "failed")
        self.result.reviewed_habits = {"blue": "met"}
        self.assertEqual(skill_outcome(self.ticket, self.result, file), "passed")
