"""Document workflows must not edit code or use a Git snapshot of live inputs."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from openai.types.chat import ChatCompletionMessage

from human_agent.adapters.llm.openai_compat.prompt_codec import build_tools, parse_response
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime, LangGraphSubAgentRuntime
from human_agent.contracts import ActiveTaskItem, DesktopSnapshot, LimbPlan, LimbStatusRecord, OrganResult, OrganTicket
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain
from human_agent.core.orchestration import CerebellumOrchestrator
from human_agent.organs.search_eyes import SearchEyesOrgan

READER = "organ_search_eyes"
REPORT = "data/artifacts/report.md"
SOURCE = "inputs/first.csv"


def step(key, kind="inspect", **kw):
    return dict(step_id=key, organ_id=kw.pop("organ_id", READER), instruction="核对本步输入并给出结论", expected_result=kind, **kw)


def parse(*steps, protected=False, **kwargs):
    desk = DesktopSnapshot("", [], [], [], "继续", plan_organ_ids=[READER, "organ_code_hands"])
    if protected:
        desk.protected_project = True
    tool = next(t["function"] for t in build_tools(desk) if t["function"]["name"] == "dispatch_plan")
    args = json.dumps(dict(steps=steps, **kwargs))
    call = {"id": "plan", "type": "function", "function": {"name": tool["name"], "arguments": args}}
    return parse_response(ChatCompletionMessage(role="assistant", tool_calls=[call]), desk)


def call(name, **args):
    return AIMessage("", tool_calls=[dict(id="tool_" + name, name=name, args=args)])


class Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class DocumentPlanTests(unittest.IsolatedAsyncioTestCase):
    def test_review_is_not_command_verification(self):
        with self.assertRaisesRegex(ValueError, "inspect"):
            parse(step("review", "verify"))
        decision = parse(step("read", source_needed=SOURCE), step(
            "deliver", "file", depends_on=["read"], scope_paths=[REPORT]),
            step("review", depends_on=["deliver"], source_needed=REPORT))
        self.assertNotIn("合并", decision.reply_text)
        self.assertEqual(decision.plan_steps[0].source_needed, SOURCE)

    def test_protected_code_not_silently_downgraded(self):
        code = step("edit", "code_change", organ_id="organ_code_hands", scope_paths=["src/app.py"])
        with self.assertRaisesRegex(ValueError, "独立项目"):
            parse(code, protected=True)
        self.assertEqual(parse(code).plan_steps[0].expected_result, "code_change")
        with self.assertRaises(ValueError):
            parse(code, step("report", "file", scope_paths=[REPORT]))

    def test_no_directory_escape_parallel_overwrite_or_unexecuted_verify(self):
        for path in ("data/artifacts/", "report.md", "data/artifacts/../app.md",
                     "data/artifacts/a.py", "data/logs/input.csv", "data/artifacts/.git/x.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                parse(step("output", "file", scope_paths=[path]))
        writer = step("output", "file", scope_paths=[REPORT])
        with self.assertRaises(ValueError):
            parse(writer, step("other", "file", scope_paths=[REPORT]))
        with self.assertRaises(ValueError):
            parse(writer, verify_command="pytest")

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "inputs").mkdir()
        (self.root / SOURCE).write_text("a,v1,amount,12000\n")
        (self.root / "inputs/last.csv").write_text("held out")
        store = SQLiteGraphStore(self.root / "test.db")
        self.addCleanup(store.close)
        self.board = store.open_proprioception(self.root)
        self.worktrees = Mock()
        self.runtime = LangGraphSubAgentRuntime(self.root, api_key="fake", write_roots=[self.root / "data/artifacts"])
        self.reader = SearchEyesOrgan(self.root, self.runtime)

    async def execute(self, *steps, run=None):
        orchestrator = CerebellumOrchestrator(
            self.worktrees, self.board, execute_step=run or self.reader.execute, authorize=Mock(),
            verify=Mock(), on_step=lambda r: None, organ_ids=[READER],
        )
        plan = LimbPlan("plan_docs", "先核对 inputs/first.csv，稍后再读 inputs/last.csv", parse(*steps).plan_steps)
        return await orchestrator.execute_plan(plan)

    async def test_live_step_inputs_and_generated_report_are_readable_without_git(self):
        model = Model(responses=[
            call("read_file_slice", rel_path=SOURCE),
            call("confirm_task_source", source=SOURCE, excerpt="a,v1,amount,12000"),
            call("write_workspace_file", rel_path=REPORT, content="amount is 12000 cents"),
            AIMessage("报告已生成。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="12000 cents"),
            call("submit_document_review", verdict="pass", summary="复核通过，金额为 120 元。", fix_paths=[]),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(
                step("report", "file", source_needed=SOURCE, scope_paths=[REPORT]),
                step("review", depends_on=["report"], source_needed=REPORT),
            )
        self.assertTrue(result.success, result.one_line_summary)
        self.assertIn("120 元", result.deliverable_text)
        self.assertEqual(result.artifact_paths, [REPORT])
        self.assertEqual((self.root / REPORT).read_text(), "amount is 12000 cents")
        self.assertFalse(self.worktrees.mock_calls)
        self.assertEqual(self.board.get_board_snapshot("plan_docs").step_specs[0].source_needed, SOURCE)
        self.assertFalse(self.board.get_board_snapshot("plan_docs").require_merge_approval)

    async def test_later_input_unavailable_even_when_named_in_parent_request(self):
        other = "inputs/last.csv"
        model = Model(responses=[
            call("read_file_slice", rel_path=other),
            call("confirm_task_source", source=other, excerpt="held out"),
            call("write_workspace_file", rel_path=REPORT, content="unverified"),
            AIMessage("已交付。"),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("report", "file", source_needed=SOURCE, scope_paths=[REPORT]))
        self.assertFalse(result.success)
        self.assertTrue(result.needs_input)
        self.assertFalse((self.root / REPORT).exists())
        trace = next((self.root / "data/logs").glob("*_react_trace.json"))
        self.assertIn("路径超出本步", trace.read_text())

    async def test_document_review_cannot_pass_with_truncated_reply(self):
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="order report"),
            AIMessage("已生成。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="order report"),
            AIMessage("复核通过，但", response_metadata={"finish_reason": "length"}),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(
                step("report", "file", scope_paths=[REPORT]),
                step("review", depends_on=["report"], source_needed=REPORT),
            )
        self.assertFalse(result.success)
        self.assertIn("截断", result.one_line_summary)
        self.assertEqual((self.root / REPORT).read_text(), "order report")

    async def test_document_review_deadline_excludes_file_generation(self):
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="order report"),
            AIMessage("已生成。"),
            AIMessage("复核通过。"),
        ])
        module = "human_agent.adapters.subagent_runtime.langgraph_runner.runner"
        with patch(module + ".ChatOpenAI", return_value=model), patch(module + "._DOCUMENT_READ_CALL_SECONDS", 0):
            result = await self.execute(
                step("report", "file", scope_paths=[REPORT]),
                step("review", depends_on=["report"], source_needed=REPORT),
            )
        self.assertFalse(result.success)
        self.assertIn("时限", result.one_line_summary)
        self.assertEqual((self.root / REPORT).read_text(), "order report")

    async def test_existing_file_is_not_overwritten(self):
        path = self.root / REPORT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("previous report")
        model = Model(responses=[call("write_workspace_file", rel_path=REPORT, content="new"), AIMessage("写入完成")])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("report", "file", scope_paths=[REPORT]))
        self.assertFalse(result.success)
        self.assertEqual(path.read_text(), "previous report")

    async def test_readback_detects_interleaved_replacement(self):
        async def authorize(*_):
            if (self.root / REPORT).exists():
                (self.root / REPORT).write_text("concurrent update")
            return True
        self.reader = SearchEyesOrgan(self.root, LangGraphSubAgentRuntime(
            self.root, api_key="fake", on_tool_action=authorize))
        second = "data/artifacts/checks.csv"
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="report"),
            call("write_workspace_file", rel_path=second, content="checks"),
            AIMessage("已交付。"),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("report", "file", scope_paths=[REPORT, second]))
        self.assertFalse(result.success)
        self.assertIn("回读", result.one_line_summary)
        self.assertEqual((self.root / REPORT).read_text(), "concurrent update")

    async def test_engineering_specialist_respects_document_step_not_parent_outputs(self):
        runtime = BuiltinCodeRuntime(self.runtime, self.worktrees, self.root, self.root / "data/logs",
                                     authorize=Mock(), on_artifacts=Mock())
        model = Model(responses=[call("write_workspace_file", rel_path=REPORT, content="order"), AIMessage("完成。")])
        ticket = OrganTicket("task_docs", "organ_code_hands", "生成本步报告", plan_id="plan_docs",
                             user_request="另一步保存为 data/artifacts/other.csv", expected_result="file",
                             scope_paths=[REPORT], document_step=True, defer_merge_approval=True)
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await runtime.run_ticket(ticket)
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(result.artifact_paths, [REPORT])
        self.assertFalse(self.worktrees.mock_calls)

    async def test_unwitnessed_file_does_not_unlock_review(self):
        async def pretend(ticket):
            self.assertEqual(ticket.step_id, "report")
            return OrganResult(ticket.task_id, ticket.organ_id, True, "已写完")
        result = await self.execute(step("report", "file", scope_paths=[REPORT]),
                                    step("review", depends_on=["report"]), run=pretend)
        self.assertFalse(result.success)

    async def test_cannot_write_out_of_scope_or_ignore_missing_second_output(self):
        extra = "data/artifacts/unplanned.csv"
        model = Model(responses=[
            call("write_workspace_file", rel_path=extra, content="wrong"),
            call("write_workspace_file", rel_path=REPORT, content="partial"),
            AIMessage("完成。"),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("report", "file", scope_paths=[REPORT, "data/artifacts/totals.csv"]))
        self.assertFalse(result.success)
        self.assertFalse((self.root / extra).exists())
        self.assertEqual((self.root / REPORT).read_text(), "partial")
    async def test_issues_in_prose_never_pass_without_review_receipt(self):
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="draft content"),
            AIMessage("报告已生成。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="draft content"),
            AIMessage("需修正：实际 20 步，报告误写 18。"),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("report", "file", scope_paths=[REPORT]),
                                        step("review", depends_on=["report"], source_needed=REPORT))
        self.assertFalse(result.success)
        self.assertIn("复核", result.one_line_summary)

    async def test_revision_is_new_file_and_gets_a_fresh_review(self):
        revised = "data/artifacts/report-v2.md"
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="18 messages"),
            AIMessage("已生成。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="18 messages"),
            call("submit_document_review", verdict="revise", summary="已只读核对，不改文件。请写作者将 18 改为 20", fix_paths=[REPORT]),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="18 messages"),
            call("write_workspace_file", rel_path=revised, content="20 messages"),
            AIMessage("修正了编号。"),
            call("read_file_slice", rel_path=revised),
            call("confirm_task_source", source=revised, excerpt="20 messages"),
            call("submit_document_review", verdict="pass", summary="已核对 20 条消息。", fix_paths=[]),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("draw", "file", scope_paths=[REPORT]),
                                        step("review", depends_on=["draw"], source_needed=REPORT))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(result.artifact_paths, [revised])
        self.assertIn("report-v2.md", result.deliverable_text)
        self.assertNotIn("18", result.deliverable_text)
        self.assertEqual((self.root / REPORT).read_text(), "18 messages")
        self.assertEqual((self.root / revised).read_text(), "20 messages")
        self.assertEqual({r.attempt for r in self.board.get_plan_snapshot("plan_docs")}, {2})


    async def _review_numbered_issues(self, resolved):
        revised = "data/artifacts/report-v2.md"
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="18 messages"),
            AIMessage("已生成。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="18 messages"),
            call("submit_document_review", verdict="revise", summary="已只读核对，不改文件。请写作者将 18 改为 20", fix_paths=[REPORT],
                 issues=["行 1 消息总数", "图 1 推断标注", "行 4 偏好无依据", "末段事实范围"]),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="18 messages"),
            call("write_workspace_file", rel_path=revised, content="20 messages"),
            AIMessage("修正了编号。"),
            call("read_file_slice", rel_path=revised),
            call("confirm_task_source", source=revised, excerpt="20 messages"),
            call("submit_document_review", verdict="pass", summary="已核对 20 条消息。", fix_paths=[], rechecks=resolved),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("draw", "file", scope_paths=[REPORT]),
                                        step("review", depends_on=["draw"], source_needed=REPORT))
        return result

    async def test_recheck_cannot_silently_drop_a_finding(self):
        result = await self._review_numbered_issues(["行 1 已核对", "图 1 已标注", "行 4 已移除"])
        self.assertFalse(result.success)
        self.assertIn("逐项复验记录不完整", result.one_line_summary)

    async def test_recheck_retains_four_findings_and_receipts(self):
        result = await self._review_numbered_issues(["行 1 已核对", "图 1 已标注", "行 4 已移除", "末段已说明"])
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual([row["index"] for row in result.initial_checks], [1,2,3,4])
        self.assertEqual([row["index"] for row in result.bundle_checks], [1,2,3,4])

    async def test_explicit_input_only_does_not_block_a_scoped_new_file(self):
        model = Model(responses=[
            call("read_file_slice", rel_path=SOURCE),
            call("confirm_task_source", source=SOURCE, excerpt="a,v1,amount,12000"),
            call("write_workspace_file", rel_path=REPORT, content="report content"),
            AIMessage("已保存。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="report content"),
            call("submit_document_review", verdict="pass", summary="结果与要求相符。", fix_paths=[]),
        ])
        spec = step("report", "file", scope_paths=[REPORT], source_needed=SOURCE)
        spec["instruction"] = f"只读 {SOURCE}，将结果写入 {REPORT}"
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(spec)
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(result.artifact_paths, [REPORT])
        self.assertEqual(len(self.board.get_plan_snapshot("plan_docs")), 2)

    async def test_parenthetical_source_read_only_leaves_only_declared_output_writable(self):
        model = Model(responses=[
            call("read_file_slice", rel_path=SOURCE),
            call("confirm_task_source", source=SOURCE, excerpt="a,v1,amount,12000"),
            call("write_workspace_file", rel_path=REPORT, content="report content"),
            AIMessage("已保存。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="report content"),
            call("submit_document_review", verdict="pass", summary="结果与要求相符。", fix_paths=[]),
        ])
        spec = step("report", "file", scope_paths=[REPORT], source_needed=SOURCE)
        spec["instruction"] = f"读取 {SOURCE}（只读这一个文件，不要读取其他材料），本步只读初稿，将结果写入 {REPORT}"
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(spec)
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(result.artifact_paths, [REPORT])
        self.assertEqual(len(self.board.get_plan_snapshot("plan_docs")), 2)

    async def test_file_step_still_honors_explicit_read_only(self):
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="report content"), AIMessage("已保存。"),
        ])
        spec = step("report", "file", scope_paths=[REPORT])
        spec["instruction"] = "只读检查，不要写入任何文件。"
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(spec)
        self.assertFalse(result.success)
        self.assertFalse((self.root / REPORT).exists())

    async def test_review_cannot_revise_input_files(self):
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="draft content"),
            AIMessage("已写入。"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="draft content"),
            call("submit_document_review", verdict="revise", summary="覆盖原始材料", fix_paths=[SOURCE]),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("write", "file", scope_paths=[REPORT]))
        self.assertFalse(result.success)
        self.assertEqual((self.root / SOURCE).read_text(), "a,v1,amount,12000\n")
        self.assertFalse((self.root / "data/artifacts/report-v2.md").exists())

    async def test_no_third_write_on_repeated_rejection(self):
        revised = "data/artifacts/report-v2.md"
        model = Model(responses=[
            call("write_workspace_file", rel_path=REPORT, content="draft content"), AIMessage("初稿"),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="draft content"),
            call("submit_document_review", verdict="revise", summary="缺标题", fix_paths=[REPORT]),
            call("read_file_slice", rel_path=REPORT),
            call("confirm_task_source", source=REPORT, excerpt="draft content"),
            call("write_workspace_file", rel_path=revised, content="draft content 2"), AIMessage("二稿"),
            call("read_file_slice", rel_path=revised),
            call("confirm_task_source", source=revised, excerpt="draft content 2"),
            call("submit_document_review", verdict="revise", summary="仍缺标题", fix_paths=[revised]),
        ])
        with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
            result = await self.execute(step("report", "file", scope_paths=[REPORT]))
        self.assertFalse(result.success)
        self.assertIn("复验未通过", result.one_line_summary)
        self.assertFalse(result.deliverable_text)
        self.assertEqual(len(list((self.root / "data/artifacts").glob("*.md"))), 2)

    def test_draft_does_not_claim_immutable_download_index_before_review(self):
        specs = parse(step("write", "file", scope_paths=[REPORT])).plan_steps
        plan = LimbPlan("plan_doc", "画图", specs)
        owner = OrganTicket(plan.plan_id, "organ_cerebellum", "画图", limb_plan=plan)
        item = ActiveTaskItem(plan.plan_id, owner.organ_id, "编排器", "正在执行")
        brain = SupervisorBrain(NerveBus(), Mock(), Mock())
        self.addAsyncCleanup(brain.stop)
        brain._running_tickets[plan.plan_id] = owner
        brain._active_tasks[plan.plan_id] = item
        record = LimbStatusRecord(plan.plan_id, "write", READER, "completed", artifact_paths=[REPORT])
        brain.report_plan_step(record)
        self.assertEqual(item.artifact_paths, [])
        self.assertEqual(item.step_details[0]["artifact_paths"], [REPORT])
