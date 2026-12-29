import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.contracts import ActiveTaskItem, ChatTurn, LimbPlan, LimbStepSpec, OrganResult, SignalLamp
from human_agent.core.orchestration import CerebellumOrchestrator
from test_worktree_manager import git


class CerebellumTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        for path in ("left.txt", "right.txt"):
            (self.repo / path).write_text("initial\n")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "init")
        self.original = git(self.repo, "rev-parse", "HEAD")
        self.manager = WorktreeManager(self.repo, (self.repo / ".human-agent",))
        self.graph = SQLiteGraphStore(root / "old-brain.db")
        self.addCleanup(self.graph.close)
        self.board = self.graph.open_proprioception(self.repo)
        self.active = set()
        self.concurrent = False
        self.approvals = []
        self.tickets = []
        self.progress = []
        self.approve = True

        async def approval(*args, **kwargs):
            if "rule" not in kwargs:
                return True
            self.approvals.append((args, kwargs, git(self.repo, "rev-parse", "HEAD")))
            return self.approve

        async def verify(spec, command, commit=None):
            text = (Path(spec.worktree_path) / "left.txt").read_text()
            return (0, "ok") if text == command else (7, "unexpected left value")

        async def execute(ticket):
            self.tickets.append(ticket)
            self.active.add(ticket.task_id)
            self.concurrent |= len(self.active) > 1
            await asyncio.sleep(0.02)
            self.active.remove(ticket.task_id)
            self.assertTrue(Path(ticket.collab_board_path).is_file())
            spec = ticket.worktree
            self.assertIsNotNone(spec)
            directory = Path(spec.worktree_path)
            result = OrganResult(ticket.task_id, ticket.organ_id, True, "completed", worktree=spec,
                                 cli_session_id="test-session-1")
            if ticket.verify_command:
                result.verification_exit_code, result.one_line_summary = await verify(spec, ticket.verify_command)
                result.verification_passed = result.verification_exit_code == 0
                result.success = result.verification_passed
            if ticket.expected_result == "code_change":
                name = ticket.scope_paths[0] if ticket.scope_paths else "left.txt"
                content = "fixed" if ticket.cli_session_id else ticket.instruction
                (directory / name).write_text(content)
                result.commit_sha, result.changed_files, _ = self.manager.inspect_changes(spec)
                result.branch_name = spec.branch_name
            return result

        self.execute = execute
        self.cerebellum = CerebellumOrchestrator(
            self.manager, self.board, execute_step=execute, authorize=approval,
            verify=verify, on_step=lambda record: self.progress.append(record),
            organ_ids={"organ_codex", "organ_opencode"},
        )

    async def test_read_only_completion_gives_each_specialist_a_summary(self):
        async def inspect(ticket):
            result = await self.execute(ticket)
            result.one_line_summary = (
                "已核对 README 工作台入口。" + "较长的说明。" * 100 if ticket.step_id == "entry"
                else "已整理 AGENTS 工作台验收要点。"
            )
            return result

        self.cerebellum._execute_step = inspect
        result = await self.cerebellum.execute_plan(LimbPlan("plan_inspect", "读取项目说明", [
            LimbStepSpec("entry", "organ_codex", "读取 README", expected_result="inspect", read_only=True),
            LimbStepSpec("check", "organ_opencode", "读取 AGENTS", depends_on=["entry"],
                         expected_result="inspect", read_only=True),
        ]))

        self.assertTrue(result.success)
        self.assertIn("README 工作台入口", result.one_line_summary)
        self.assertIn("AGENTS 工作台验收要点", result.one_line_summary)
        self.assertIn("Codex 专员", result.one_line_summary)
        self.assertIn("OpenCode 专员", result.one_line_summary)
        self.assertLess(len(result.one_line_summary), 360)
        self.assertEqual(self.approvals, [])

    async def test_parallel_share_board_integrate_then_ask_once(self):
        result = await self.cerebellum.execute_plan(LimbPlan("plan_ab", "write both", [
            LimbStepSpec("left", "organ_codex", "left", scope_paths=["left.txt"]),
            LimbStepSpec("right", "organ_opencode", "right", scope_paths=["right.txt"]),
        ], verify_command="left"))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertTrue(self.concurrent)
        self.assertEqual(len({t.collab_board_path for t in self.tickets}), 1)
        self.assertTrue(all(t.defer_merge_approval for t in self.tickets))
        self.assertEqual([step.status for step in self.board.get_plan_snapshot("plan_ab")], ["completed", "completed"])
        self.assertEqual(len(self.approvals), 1)
        self.assertEqual(self.approvals[0][1]["rule"], "merge_worktree_changes")
        self.assertEqual(self.approvals[0][2], self.original)
        self.assertEqual((self.repo / "right.txt").read_text(), "right")

    async def test_serial_inherits_sha_and_failed_verify_retries_on_same_worktree(self):
        result = await self.cerebellum.execute_plan(LimbPlan("plan_retry", "write and test", [
            LimbStepSpec("write", "organ_codex", "bad", scope_paths=["left.txt"]),
            LimbStepSpec("test", "organ_opencode", "verify", depends_on=["write"],
                         expected_result="verify", verify_command="fixed", on_failure_retry_step="write"),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        from human_agent.adapters.acceptance import AcceptanceVerifier
        from human_agent.contracts import OrganTicket
        from human_agent.core.cognition import GlobalDelivery
        history = self.graph.open_conversations()
        history.create_session("retry")
        delivery = GlobalDelivery(history, "p", AcceptanceVerifier(self.repo))
        ticket = delivery.prepare(OrganTicket(result.task_id, result.organ_id, "verify",
                                               expected_result="code_change", session_id="retry"))
        delivery.finish(ticket, result, {})
        ex = delivery.view("retry")["roots"][0]["experience"]
        self.assertTrue(ex["reworked"])
        self.assertFalse(ex["first_pass"])
        self.assertIn("tests", ex["first_failed"])
        first, test, retry, retest = self.tickets
        self.assertEqual(test.worktree_base_ref, test.handoff_packets[0].commit_sha)
        self.assertEqual(first.worktree, retry.worktree)
        self.assertEqual(retry.cli_session_id, "test-session-1")
        self.assertIn("unexpected left value", retry.handoff_packets[-1].failure_summary)
        self.assertNotEqual(test.worktree_base_ref, retest.worktree_base_ref)
        self.assertEqual((self.repo / "left.txt").read_text(), "fixed")

    async def test_exhausted_retry_stops_and_preserves_main(self):
        result = await self.cerebellum.execute_plan(LimbPlan("plan_fail", "write and test", [
            LimbStepSpec("write", "organ_codex", "bad", scope_paths=["left.txt"]),
            LimbStepSpec("test", "organ_opencode", "verify", depends_on=["write"],
                         expected_result="verify", verify_command="never", on_failure_retry_step="write"),
        ]))
        self.assertFalse(result.success)
        self.assertEqual(result.lamp, SignalLamp.RED)
        self.assertEqual(len(self.tickets), 4)
        self.assertFalse(self.approvals)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.original)
        self.assertTrue(Path(self.tickets[0].worktree.worktree_path).exists())

    async def test_tool_abort_is_not_evidence_to_redo_a_write_step(self):
        async def abort_verify(ticket):
            if ticket.expected_result == "verify":
                self.tickets.append(ticket)
                return OrganResult(ticket.task_id, ticket.organ_id, False, "重复调用工具",
                                   exit_code=-1, runtime_failure="tool_loop")
            return await self.execute(ticket)

        self.cerebellum._execute_step = abort_verify
        result = await self.cerebellum.execute_plan(LimbPlan("plan_abort", "write and test", [
            LimbStepSpec("write", "organ_codex", "left", scope_paths=["left.txt"]),
            LimbStepSpec("test", "organ_opencode", "verify", depends_on=["write"],
                         expected_result="verify", verify_command="left", on_failure_retry_step="write"),
        ]))
        self.assertEqual(result.runtime_failure, "tool_loop")
        self.assertEqual([ticket.step_id for ticket in self.tickets], ["write", "test"])
        self.assertNotIn("重复调用工具", self.progress[-1].detail)
        self.assertFalse(self.approvals)

    async def test_rejected_plan_approval_does_not_move_target(self):
        self.approve = False
        result = await self.cerebellum.execute_plan(LimbPlan("plan_reject", "change", [
            LimbStepSpec("write", "organ_codex", "left", scope_paths=["left.txt"]),
        ]))
        self.assertFalse(result.merge_approved)
        self.assertFalse(result.success)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.original)

    async def test_rejects_cycles_and_overlapping_parallel_scopes(self):
        invalid = [
            [LimbStepSpec("a", "organ_codex", "do", depends_on=["b"]),
             LimbStepSpec("b", "organ_opencode", "do", depends_on=["a"])],
            [LimbStepSpec("a", "organ_codex", "do", scope_paths=["src"]),
             LimbStepSpec("b", "organ_opencode", "do", scope_paths=["src/file.py"])],
        ]
        for index, steps in enumerate(invalid):
            result = await self.cerebellum.execute_plan(LimbPlan(f"plan_invalid{index}", "bad plan", steps))
            self.assertFalse(result.success)
        self.assertEqual(self.tickets, [])

    async def test_integration_conflict_is_resolved_in_temporary_checkout(self):
        # Simulate an older writer whose committed changes predate scope enforcement.
        async def write_conflict(ticket):
            return await self.execute(replace(ticket, scope_paths=["left.txt"]))

        self.cerebellum._execute_step = write_conflict
        result = await self.cerebellum.execute_plan(LimbPlan("plan_conflict", "merge both", [
            LimbStepSpec("a", "organ_codex", "first", scope_paths=["left.txt"]),
            LimbStepSpec("b", "organ_opencode", "second", scope_paths=["right.txt"]),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertTrue(any(ticket.step_id.startswith("_resolve") for ticket in self.tickets))
        self.assertEqual(self.approvals[0][2], self.original)
        self.assertNotIn("<<<<<<<", (self.repo / "left.txt").read_text())

    async def test_merge_approval_alone_does_not_train_a_serial_combo(self):
        receipts = self.graph.open_organ_records()
        self.cerebellum._organ_records = receipts
        result = await self.cerebellum.execute_plan(LimbPlan("plan_no_tests", "write both", [
            LimbStepSpec("first", "organ_codex", "left", scope_paths=["left.txt"]),
            LimbStepSpec("second", "organ_opencode", "right", depends_on=["first"], scope_paths=["right.txt"]),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(len(receipts.list_unprocessed_records()), 2)
        self.assertTrue(all(record.combo_success is None for record in receipts.list_unprocessed_records()))

    async def test_restarting_an_interrupted_chat_keeps_completed_step_state(self):
        history = self.graph.open_conversations()
        history.create_session("session")
        turn, _ = history.add_turn(ChatTurn("session", "request", "run"))
        turn.tasks.append(ActiveTaskItem("plan_case", "organ_cerebellum", "多专员任务", "run", step_details=[
            {"step_id": "first", "status": "completed"}, {"step_id": "second", "status": "running"},
            {"step_id": "third", "status": "pending"},
        ]))
        history.save_turn(turn)
        history.interrupt_unfinished()
        task = history.get_turn("session", "request").tasks[0]
        self.assertEqual(task.status, "interrupted")
        self.assertEqual([step["status"] for step in task.step_details], ["completed", "interrupted", "interrupted"])

    async def test_non_git_and_unborn_workspace_bootstrap_and_retry(self):
        with tempfile.TemporaryDirectory() as outer:
            plain = Path(outer).resolve() / "plain_project"
            plain.mkdir()
            for name in ("left.txt", "right.txt"):
                (plain / name).write_text("initial\n")
            (plain / ".env").write_text("API_KEY=keep_private\n")
            plain_manager = WorktreeManager(plain, (plain / ".human-agent",))
            plain_board = self.graph.open_proprioception(plain)
            receipts = self.graph.open_organ_records()
            decisions: list[str] = []
            allow_init = False

            async def gate(*args, **kwargs):
                rule = kwargs.get("rule")
                if not rule:
                    return True
                decisions.append(rule)
                return allow_init if rule == "init_git_baseline" else True

            async def run_step(ticket):
                spec = ticket.worktree
                if spec is not None and ticket.expected_result == "code_change":
                    target_name = ticket.scope_paths[0]
                    (Path(spec.worktree_path) / target_name).write_text(ticket.instruction)
                    sha, files, _ = plain_manager.inspect_changes(spec)
                    return OrganResult(
                        ticket.task_id, ticket.organ_id, True, "done", worktree=spec,
                        commit_sha=sha, changed_files=files, branch_name=spec.branch_name,
                        cli_session_id="sess-plain",
                    )
                return OrganResult(ticket.task_id, ticket.organ_id, True, "inspected")

            orchestrator = CerebellumOrchestrator(
                plain_manager, plain_board, execute_step=run_step, authorize=gate,
                verify=lambda _s, _c, _sha=None: asyncio.sleep(0, result=(0, "ok")),
                on_step=lambda _r: None, organ_ids={"organ_codex", "organ_opencode"},
                organ_records=receipts,
            )
            plan = LimbPlan("plan_plain_1", "optimize project", [
                LimbStepSpec("left", "organ_codex", "left-updated\n", scope_paths=["left.txt"]),
                LimbStepSpec("right", "organ_opencode", "right-updated\n", scope_paths=["right.txt"]),
            ])

            # 1. Rejecting baseline init leaves directory untouched and records zero organ penalties
            declined = await orchestrator.execute_plan(plan)
            self.assertFalse(declined.success)
            self.assertIs(declined.baseline_approved, False)
            self.assertEqual(declined.lamp, SignalLamp.YELLOW)
            self.assertFalse((plain / ".git").exists())
            self.assertEqual(receipts.list_unprocessed_records(), [])

            # 2. Retrying with approval bootstraps Git baseline and completes parallel merge
            allow_init = True
            completed = await orchestrator.execute_plan(replace(plan, plan_id="plan_plain_2"))
            self.assertTrue(completed.success, completed.one_line_summary)
            self.assertEqual(decisions, ["init_git_baseline", "init_git_baseline", "merge_worktree_changes"])
            self.assertEqual((plain / "left.txt").read_text(), "left-updated\n")
            self.assertEqual((plain / "right.txt").read_text(), "right-updated\n")
            self.assertEqual(git(plain, "ls-files"), "left.txt\nright.txt")

            # 3. Unborn Git repo runs read-only inspect plan without prompting or failing
            unborn = Path(outer).resolve() / "unborn_project"
            unborn.mkdir()
            git(unborn, "init", "-b", "main")
            (unborn / "doc.md").write_text("hello\n")
            unborn_orch = CerebellumOrchestrator(
                WorktreeManager(unborn), self.graph.open_proprioception(unborn),
                execute_step=run_step, authorize=gate,
                verify=lambda _s, _c, _sha=None: asyncio.sleep(0, result=(0, "ok")),
                on_step=lambda _r: None, organ_ids={"organ_codex"},
            )
            decisions.clear()
            ro = await unborn_orch.execute_plan(LimbPlan("plan_unborn_ro", "inspect", [
                LimbStepSpec("s1", "organ_codex", "read doc", expected_result="inspect", read_only=True),
            ]))
            self.assertTrue(ro.success, ro.one_line_summary)
            self.assertEqual(decisions, [])

    async def test_parallel_specialists_align_through_the_board_tools(self):
        from human_agent.adapters.subagent_runtime.builtin_tools import build_collab_tools

        seen = {}

        async def execute(ticket):
            tools = {tool.name: tool for tool in build_collab_tools(ticket.collab_board_path, ticket.notes_path)}
            spec = ticket.worktree
            if ticket.step_id == "summarize":
                self.assertEqual(set(tools), {"read_collab_board"})
                return OrganResult(
                    ticket.task_id, ticket.organ_id, True, "共享接口已确定", worktree=spec,
                    deliverable_text="建议将 access_token 响应字段写入接口文档。",
                )
            if ticket.step_id == "left":
                await asyncio.sleep(0.05)
                tools["post_collab_note"].invoke({"note": "POST /login 返回 access_token\n不要使用 token 字段"})
                await asyncio.sleep(0.6)
                content = "access_token"
            else:
                board = ""
                for _ in range(60):
                    board = tools["read_collab_board"].invoke({})
                    if "access_token" in board:
                        break
                    await asyncio.sleep(0.05)
                seen["board"] = board
                content = "uses access_token" if "access_token" in board else "guessed token"
            (Path(spec.worktree_path) / ticket.scope_paths[0]).write_text(content)
            sha, files, _ = self.manager.inspect_changes(spec)
            return OrganResult(ticket.task_id, ticket.organ_id, True, "ok", worktree=spec,
                               commit_sha=sha, changed_files=files, branch_name=spec.branch_name)

        self.cerebellum._execute_step = execute
        result = await self.cerebellum.execute_plan(LimbPlan("plan_align", "align contract", [
            LimbStepSpec("left", "organ_codex", "define api", scope_paths=["left.txt"]),
            LimbStepSpec("right", "organ_opencode", "use api", scope_paths=["right.txt"]),
            LimbStepSpec("summarize", "organ_codex", "记录接口", depends_on=["left", "right"],
                         expected_result="inspect", read_only=True),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertIn("## 共享契约与交接备忘", seen["board"])
        self.assertIn("left · organ_codex", seen["board"])
        self.assertEqual((self.repo / "right.txt").read_text(), "uses access_token")
        self.assertTrue(result.merge_approved)
        self.assertEqual(result.deliverable_text, "建议将 access_token 响应字段写入接口文档。")

    async def test_board_keeps_every_note_and_rewrites_do_not_duplicate(self):
        plan = LimbPlan("plan_notes", "notes", [LimbStepSpec("a", "organ_codex", "a", scope_paths=["left.txt"])])
        board_path = Path(self.board.init_plan_board(plan))
        note = Path(self.board.note_path("plan_notes", "a"))
        note.write_text("第一条契约\n")
        self.board.collect_note("plan_notes", "a")
        with note.open("a") as stream:
            stream.write("第二条契约\n")
        self.assertEqual(self.board.collect_note("plan_notes", "a"), "第二条契约")
        note.write_text("第二条契约\n第三条契约\n")
        self.board.collect_note("plan_notes", "a")
        self.board.collect_note("plan_notes", "a")
        text = board_path.read_text()
        for line in ("第一条契约", "第二条契约", "第三条契约"):
            self.assertEqual(text.count(line), 1, text)

    async def test_builtin_specialists_have_readable_plan_labels(self):
        async def inspect(ticket):
            return OrganResult(ticket.task_id, ticket.organ_id, True, "completed")

        self.cerebellum._organ_ids = frozenset({"organ_search_eyes", "organ_code_hands"})
        self.cerebellum._execute_step = inspect
        result = await self.cerebellum.execute_plan(LimbPlan("plan_labels", "inspect", [
            LimbStepSpec("find", "organ_search_eyes", "find", expected_result="inspect", read_only=True),
            LimbStepSpec("check", "organ_code_hands", "check", depends_on=["find"],
                         expected_result="inspect", read_only=True),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertIn("检索专员", result.one_line_summary)
        self.assertIn("代码专员", result.one_line_summary)

    async def test_collab_tools_are_bound_to_exactly_two_files(self):
        from human_agent.adapters.subagent_runtime.builtin_tools import build_collab_tools

        self.assertEqual(build_collab_tools(None, None), [])
        with tempfile.TemporaryDirectory() as folder:
            board, note = Path(folder) / "board.md", Path(folder) / "note.txt"
            board.write_text("# board\n")
            note.write_text("")
            tools = {tool.name: tool for tool in build_collab_tools(str(board), str(note))}
            self.assertEqual(set(tools), {"read_collab_board", "post_collab_note"})
            self.assertEqual(tools["read_collab_board"].invoke({}), "# board\n")
            tools["post_collab_note"].invoke({"note": "字段\n名称 access_token"})
            self.assertEqual(note.read_text(), "字段 名称 access_token\n")
            link = Path(folder) / "link.txt"
            link.symlink_to(note)
            bound = {tool.name: tool for tool in build_collab_tools(str(board), str(link))}
            self.assertIn("无法写入", bound["post_collab_note"].invoke({"note": "x"}))
            note.write_text("x" * 4000)
            self.assertIn("已满", tools["post_collab_note"].invoke({"note": "y"}))

    async def test_terminal_sink_omits_note_file_and_exposes_deliverable_text(self):
        final_report = (
            "# Human Agent 勘察汇总\n\n"
            "| 目录 | 文件数 |\n| --- | --- |\n"
            "| `human_agent/` | 179 |\n| `tests/` | 48 |\n\n"
            "建议下一步优先补齐核心模块的测试覆盖率与开发文档。"
        )
        seen_tickets = {}

        async def run_step(ticket):
            seen_tickets[ticket.step_id] = ticket
            if ticket.step_id == "summarize":
                return OrganResult(
                    ticket.task_id, ticket.organ_id, True,
                    one_line_summary="已完成勘察汇总。",
                    structured_findings=final_report[:800],
                    deliverable_text=final_report,
                    worktree=ticket.worktree,
                )
            return OrganResult(
                ticket.task_id, ticket.organ_id, True,
                one_line_summary=f"{ticket.step_id} 已完成。",
                worktree=ticket.worktree,
            )

        self.cerebellum._organ_ids = frozenset({"organ_search_eyes", "organ_code_hands", "organ_claude_code"})
        self.cerebellum._execute_step = run_step
        result = await self.cerebellum.execute_plan(LimbPlan("plan_sink_deliverable", "勘察项目并汇总", [
            LimbStepSpec("survey_docs", "organ_search_eyes", "读 README", expected_result="inspect", read_only=True),
            LimbStepSpec("survey_structure", "organ_code_hands", "统计目录", expected_result="inspect", read_only=True),
            LimbStepSpec("summarize", "organ_claude_code", "汇总报告", depends_on=["survey_docs", "survey_structure"],
                         expected_result="inspect", read_only=True),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertIsNotNone(seen_tickets["survey_docs"].notes_path)
        self.assertIsNotNone(seen_tickets["survey_structure"].notes_path)
        self.assertIsNotNone(seen_tickets["summarize"].collab_board_path)
        self.assertIsNone(seen_tickets["summarize"].notes_path)
        self.assertLess(len(result.one_line_summary), 360)
        self.assertEqual(result.deliverable_text, final_report)
        self.assertIn("Human Agent 勘察汇总", result.structured_findings)

    async def test_multiple_terminal_reports_share_the_budget_without_upstream_text(self):
        async def inspect(ticket):
            self.tickets.append(ticket)
            return OrganResult(ticket.task_id, ticket.organ_id, True, "勘察完成", deliverable_text=reports[ticket.step_id])

        self.cerebellum._execute_step = inspect
        for case, length in (("fits", 240), ("bounded", 520)):
            with self.subTest(case=case):
                self.tickets.clear()
                reports = {
                    "survey": "# 仅供前序交接的资料\n" + "上游记录。\n" * 300,
                    "audit": "# 审计结论\n\n| 目录 | 文件数 |\n| --- | --- |\n| src | 179 |\n\n"
                             + "本行是审计证据。\n" * length + "审计结尾建议保留基线。",
                    "recommend": "# 改进建议\n\n- 在发布清单里记录检测结果。",
                }
                result = await self.cerebellum.execute_plan(LimbPlan(f"plan_{case}", "勘察项目", [
                    LimbStepSpec("survey", "organ_codex", "读取资料", expected_result="inspect", read_only=True),
                    LimbStepSpec("audit", "organ_codex", "审计", depends_on=["survey"], expected_result="inspect", read_only=True),
                    LimbStepSpec("recommend", "organ_opencode", "给出建议", depends_on=["survey"],
                                 expected_result="inspect", read_only=True),
                ]))
                self.assertTrue(result.success, result.one_line_summary)
                self.assertEqual(
                    {ticket.step_id: bool(ticket.notes_path) for ticket in self.tickets},
                    {"survey": True, "audit": False, "recommend": False},
                )
                self.assertNotIn("仅供前序交接", result.deliverable_text)
                self.assertIn("| src | 179 |", result.deliverable_text)
                self.assertIn("在发布清单里记录检测结果", result.deliverable_text)
                self.assertLess(result.deliverable_text.index("审计结论"), result.deliverable_text.index("改进建议"))
                if case == "fits":
                    self.assertIn("审计结尾建议保留基线", result.deliverable_text)
                self.assertLessEqual(len(result.deliverable_text), 3600)
                self.assertLessEqual(len(result.structured_findings), 800)

    async def test_builtin_pure_inspect_skips_worktree_creation(self):
        seen_worktrees = []

        async def inspect(ticket):
            seen_worktrees.append(ticket.worktree)
            return OrganResult(ticket.task_id, ticket.organ_id, True, f"{ticket.step_id} ok",
                               deliverable_text=f"结果：{ticket.step_id}")

        from unittest.mock import patch

        self.cerebellum._organ_ids = frozenset({"organ_search_eyes", "organ_code_hands"})
        self.cerebellum._execute_step = inspect
        with patch.object(self.manager, "create_worktree", wraps=self.manager.create_worktree) as spy:
            result = await self.cerebellum.execute_plan(LimbPlan("plan_pure_ro", "分头查看前后端", [
                LimbStepSpec("docs", "organ_search_eyes", "查文档", expected_result="inspect", read_only=True),
                LimbStepSpec("code", "organ_code_hands", "查代码", expected_result="inspect", read_only=True),
            ]))
            self.assertTrue(result.success, result.one_line_summary)
            self.assertEqual(spy.call_count, 0)
            self.assertEqual(seen_worktrees, [None, None])

    async def test_max_parallel_steps_caps_wave_concurrency(self):
        current = 0
        peak = 0

        async def inspect(ticket):
            nonlocal current, peak
            current += 1
            peak = max(peak, current)
            await asyncio.sleep(0.03)
            current -= 1
            return OrganResult(ticket.task_id, ticket.organ_id, True, f"{ticket.step_id} done")

        capped = CerebellumOrchestrator(
            self.manager, self.board, execute_step=inspect, authorize=self.cerebellum._authorize,
            verify=self.cerebellum._verify, on_step=lambda record: self.progress.append(record),
            organ_ids={"organ_search_eyes", "organ_code_hands"}, max_parallel_steps=2,
        )
        steps = [
            LimbStepSpec(f"s{i}", "organ_code_hands", f"检查 {i}", expected_result="inspect", read_only=True)
            for i in range(5)
        ]
        result = await capped.execute_plan(LimbPlan("plan_sem_cap", "批量检查", steps))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(peak, 2)

    async def test_same_organ_parallel_deliverables_distinguish_step_headings(self):
        async def inspect(ticket):
            return OrganResult(ticket.task_id, ticket.organ_id, True, f"{ticket.step_id} 摘要")

        self.cerebellum._organ_ids = frozenset({"organ_code_hands"})
        self.cerebellum._execute_step = inspect
        result = await self.cerebellum.execute_plan(LimbPlan("plan_same_organ", "分头排查", [
            LimbStepSpec("backend_audit", "organ_code_hands", "查后端", expected_result="inspect", read_only=True),
            LimbStepSpec("frontend_audit", "organ_code_hands", "查前端", expected_result="inspect", read_only=True),
        ]))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertIn("### 代码专员（backend_audit）", result.deliverable_text)
        self.assertIn("### 代码专员（frontend_audit）", result.deliverable_text)
        self.assertIn("backend_audit 摘要", result.deliverable_text)
        self.assertIn("frontend_audit 摘要", result.deliverable_text)

    async def test_pure_inspect_partial_failure_keeps_completed_branches_and_marks_dependents(self):
        async def inspect(ticket):
            if ticket.step_id == "bad_branch":
                return OrganResult(ticket.task_id, ticket.organ_id, False, "读取超时", exit_code=-1)
            return OrganResult(ticket.task_id, ticket.organ_id, True, f"{ticket.step_id} 完成",
                               deliverable_text=f"正常结果：{ticket.step_id}")

        self.cerebellum._organ_ids = frozenset({"organ_search_eyes", "organ_code_hands"})
        self.cerebellum._execute_step = inspect
        result = await self.cerebellum.execute_plan(LimbPlan("plan_partial_ro", "多路检查", [
            LimbStepSpec("ok_a", "organ_search_eyes", "查A", expected_result="inspect", read_only=True),
            LimbStepSpec("bad_branch", "organ_code_hands", "查B", expected_result="inspect", read_only=True),
            LimbStepSpec("ok_c", "organ_code_hands", "查C", expected_result="inspect", read_only=True),
            LimbStepSpec("after_bad", "organ_search_eyes", "汇总B", depends_on=["bad_branch"],
                         expected_result="inspect", read_only=True),
        ]))
        self.assertTrue(result.success)
        self.assertEqual(result.lamp, SignalLamp.YELLOW)
        self.assertIn("部分完成（2/4 步成功）", result.one_line_summary)
        self.assertIn("正常结果：ok_a", result.deliverable_text)
        self.assertIn("正常结果：ok_c", result.deliverable_text)
        self.assertIn("未完成：读取超时", result.deliverable_text)
        self.assertIn("上游步骤 bad_branch 未完成，已跳过", result.deliverable_text)

        # Write plans still fail fast when any branch fails.
        async def write_fail(ticket):
            if ticket.step_id == "left":
                return OrganResult(ticket.task_id, ticket.organ_id, False, "写入失败", exit_code=-1)
            return OrganResult(ticket.task_id, ticket.organ_id, True, "ok")

        self.cerebellum._organ_ids = frozenset({"organ_codex", "organ_opencode"})
        self.cerebellum._execute_step = write_fail
        write_res = await self.cerebellum.execute_plan(LimbPlan("plan_write_ff", "并行写", [
            LimbStepSpec("left", "organ_codex", "写左", scope_paths=["left.txt"]),
            LimbStepSpec("right", "organ_opencode", "写右", scope_paths=["right.txt"]),
        ]))
        self.assertFalse(write_res.success)

