"""Execute a validated limb DAG through the worktree and progress ports."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field, replace

from human_agent.contracts import (
    COMBO_ORGAN_LABELS, DELIVERABLE_TEXT_LIMIT, HandoffPacket, LimbPlan, LimbStatusRecord, LimbStepSpec, OrganExecutionRecord, OrganResult,
    OrganTicket, PLAN_ORGAN_LABELS, SignalLamp, WorktreeSpec, organ_task_tags, plan_completion_feedback,
    sanitize_deliverable_text, utc_now_iso, validate_limb_steps,
)
from human_agent.core.plasticity import execution_record
from human_agent.ports import OrganRecordStore, ProprioceptionStore, WorktreeError, WorktreeManagerPort

PLAN_ORGAN_ID = "organ_cerebellum"
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _Run:
    plan: LimbPlan
    ancestors: dict[str, set[str]]
    board_path: str
    target: tuple[str, str] | None
    results: dict[str, OrganResult] = field(default_factory=dict)
    attempts: dict[str, int] = field(default_factory=dict)
    retries: dict[str, int] = field(default_factory=dict)
    worktrees: dict[str, WorktreeSpec] = field(default_factory=dict)
    evidence: list[tuple[OrganTicket, OrganResult]] = field(default_factory=list)
    integration_count: int = 0

    @property
    def base(self) -> str | None:
        return self.target[1] if self.target else None

    @property
    def handoff_steps(self) -> set[str]:
        return {parent for step in self.plan.steps for parent in step.depends_on}


class CerebellumOrchestrator:
    def __init__(
        self, worktrees: WorktreeManagerPort, board: ProprioceptionStore, *,
        execute_step: Callable[[OrganTicket], Awaitable[OrganResult]],
        authorize: Callable[..., Awaitable[bool]],
        verify: Callable[[WorktreeSpec, str, str], Awaitable[tuple[int | None, str]]],
        on_step: Callable[[LimbStatusRecord], None],
        organ_ids: Collection[str],
        save_patch: Callable[[str, WorktreeSpec, str, str], Awaitable[str | None]] | None = None,
        organ_records: OrganRecordStore | None = None,
        on_artifacts: Callable[[str, list[str]], None] | None = None,
        on_board: Callable[[str, str, str | None], None] | None = None,
        on_outcomes: Callable[[str, list[tuple[OrganTicket, OrganResult]], OrganResult], None] | None = None,
    ) -> None:
        self._worktrees = worktrees
        self._board = board
        self._execute_step = execute_step
        self._authorize = authorize
        self._verify = verify
        self._on_step = on_step
        self._organ_ids = frozenset(organ_ids)
        self._dynamic_organs: dict[str, bool] = {}
        self._save_patch = save_patch
        self._organ_records = organ_records
        self._on_artifacts = on_artifacts
        self._on_board = on_board
        self._on_outcomes = on_outcomes
        self._live: dict[tuple[str, str], LimbStatusRecord] = {}

    def _emit_board(self, plan_id: str, reason: str, step_id: str | None = None) -> None:
        if self._on_board is not None:
            self._on_board(plan_id, reason, step_id)

    @property
    def organ_ids(self) -> frozenset[str]:
        return self._organ_ids.union(self._dynamic_organs)

    def register_organ(self, organ_id: str, *, allows_writes: bool) -> None:
        self._dynamic_organs[organ_id] = allows_writes

    def unregister_organ(self, organ_id: str) -> None:
        self._dynamic_organs.pop(organ_id, None)

    def report_progress(self, plan_id: str, step_id: str, text: str) -> None:
        key = (plan_id, step_id)
        record = self._live.get(key)
        if record is None:
            return
        note = self._board.collect_note(plan_id, step_id) or record.milestone_note
        if record.detail == text and record.milestone_note == note:
            return
        updated = replace(record, detail=text[:220], updated_at=utc_now_iso(), milestone_note=note)
        self._publish(updated)
        self._live[key] = updated

    async def execute_plan(self, plan: LimbPlan) -> OrganResult:
        result = OrganResult(plan.plan_id, PLAN_ORGAN_ID, False, "", lamp=SignalLamp.RED, exit_code=-1)
        run = None
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", plan.plan_id):
                raise ValueError("编排标识无效。")
            ancestors = validate_limb_steps(plan.steps, self.organ_ids)
            if any(
                step.expected_result != "inspect"
                and (step.organ_id == "organ_search_eyes" or self._dynamic_organs.get(step.organ_id) is False)
                for step in plan.steps
            ):
                raise ValueError("检索专员只能执行检查步骤。")
            needs_baseline = bool(plan.verify_command) or any(step.expected_result != "inspect" for step in plan.steps)
            has_baseline = await asyncio.to_thread(self._worktrees.has_baseline)
            if not has_baseline and needs_baseline:
                proposal = await asyncio.to_thread(self._worktrees.inspect_baseline_bootstrap)
                if proposal is not None:
                    if not await self._authorize(plan.plan_id, PLAN_ORGAN_ID, proposal, rule="init_git_baseline"):
                        result.baseline_approved = False
                        result.lamp = SignalLamp.YELLOW
                        result.one_line_summary = "未批准初始化 Git 基线，编排未修改当前目录。"
                        return result
                    target = await asyncio.to_thread(self._worktrees.bootstrap_baseline)
                else:
                    target = await asyncio.to_thread(self._worktrees.current_target)
            else:
                target = await asyncio.to_thread(self._worktrees.current_target) if has_baseline else None
            run = _Run(plan, ancestors, self._board.init_plan_board(plan), target)
            self._emit_board(plan.plan_id, "init")
            for step in self._board.get_plan_snapshot(plan.plan_id):
                self._on_step(step)
            failure = await self._run_steps(run)
            if failure:
                result.one_line_summary = failure.command_summary or failure.one_line_summary
                result.needs_input = failure.needs_input
                result.verification_passed = failure.verification_passed
                result.verification_exit_code = failure.verification_exit_code
                result.merge_approved = failure.merge_approved
                result.baseline_approved = failure.baseline_approved
                result.approval_denied = failure.approval_denied
                result.spinal_violation = failure.spinal_violation
                result.exit_code = failure.exit_code
                result.lamp = SignalLamp.YELLOW if result.needs_input else SignalLamp.RED
                if result.needs_input:
                    result.one_line_summary += " 补齐材料后可重新提交这项编排。"
            else:
                await self._complete(run, result)
                if result.success:
                    result.deliverable_text = self._build_plan_deliverable(run)
                    result.structured_findings = result.deliverable_text[:800]
        except asyncio.CancelledError:
            if run:
                self._board.finish_plan(plan.plan_id, "interrupted")
                self._emit_board(plan.plan_id, "finished")
            raise
        except (OSError, WorktreeError, ValueError) as exc:
            result.one_line_summary = f"编排未完成。{str(exc)[:300]}"
        except Exception:
            logger.exception("Plan failed: %s", plan.plan_id)
            result.one_line_summary = "编排遇到运行错误。可查看任务日志后重试。"
        if run:
            self._record_outcomes(run, result)
            if self._on_outcomes:
                try:
                    self._on_outcomes(plan.plan_id, run.evidence, result)
                except Exception:
                    logger.exception("Could not persist dynamic specialist receipts for %s", plan.plan_id)
            result.artifact_paths = list(dict.fromkeys([
                *result.artifact_paths, *(path for item in run.results.values() for path in item.artifact_paths),
            ]))
            if not result.success and result.merge_approved is not False and run.worktrees and not result.needs_input:
                branches = "、".join(spec.branch_name for spec in run.worktrees.values())
                result.one_line_summary += f" 现场保留在 {branches[:440]}。"
            status = (
                "completed" if result.success else "rejected" if result.merge_approved is False
                else "needs_input" if result.needs_input else "failed"
            )
            try:
                self._board.finish_plan(plan.plan_id, status)
                self._emit_board(plan.plan_id, "finished")
            except Exception:
                logger.exception("Could not update plan board after final result: %s", plan.plan_id)
        return result

    async def _run_steps(self, run: _Run) -> OrganResult | None:
        steps = {step.step_id: step for step in run.plan.steps}
        while len(run.results) < len(steps):
            ready = [step for step in steps.values() if step.step_id not in run.results
                     and set(step.depends_on) <= run.results.keys()]
            jobs = []
            for step in ready:
                writers = self._tips(run, run.ancestors[step.step_id])
                base = run.base
                if len(writers) == 1:
                    base = writers[0].commit_sha
                elif writers:
                    joined = await self._integrate(run, writers)
                    base, _, _ = await asyncio.to_thread(self._worktrees.summarize, joined, run.base)
                packets = [self._packet(key, run.results[key]) for key in step.depends_on]
                for writer in writers:
                    if writer not in [run.results[key] for key in step.depends_on]:
                        key = next(key for key, item in run.results.items() if item is writer)
                        packets.append(self._packet(key, writer))
                spec = await self._checkout(run, step, base)
                jobs.append((step, spec, packets))
            # A wave starts only after each member received its pinned base. Results are
            # applied in plan order so retries and dependency invalidation are deterministic.
            watcher = asyncio.create_task(self._watch_live_notes(run.plan.plan_id)) if len(jobs) > 1 else None
            try:
                async with asyncio.TaskGroup() as tasks:
                    batch = [
                        (step, tasks.create_task(self._call(run, step, spec, packets))) for step, spec, packets in jobs
                    ]
            finally:
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
            for step, task in batch:
                run.results[step.step_id] = task.result()
            failures = [(step, run.results[step.step_id]) for step, _ in batch if not run.results[step.step_id].success]
            for step, bad in failures:
                key = step.step_id
                if key not in run.results:
                    continue
                target_id = step.on_failure_retry_step
                count = run.retries.get(key, 0)
                if (
                    not target_id or count >= step.max_retries or bad.needs_input or bad.approval_denied
                    or bad.spinal_violation or False in (bad.merge_approved, bad.baseline_approved)
                    or not (bad.verification_passed is False or bad.exit_code != 0)
                ):
                    return bad
                run.retries[key] = count + 1
                previous = run.results[target_id]
                previous.verification_passed = False
                self._board.append_note(run.plan.plan_id, step.organ_id, f"{key} 验收失败，回打 {target_id}。")
                self._emit_board(run.plan.plan_id, "note_added", key)
                retry = await self._call(
                    run, steps[target_id], previous.worktree, [self._packet(key, bad, failure=True)],
                    cli_session_id=previous.cli_session_id,
                )
                run.results[target_id] = retry
                if not retry.success:
                    return retry
                for depend, ancestors in run.ancestors.items():
                    if target_id in ancestors and depend in run.results:
                        run.results.pop(depend)
                        self._publish(LimbStatusRecord(
                            run.plan.plan_id, depend, steps[depend].organ_id, "pending",
                            scope_paths=steps[depend].scope_paths, detail="等待基于修复后的提交重跑",
                            attempt=run.attempts[depend],
                        ))
        return None

    async def _checkout(self, run: _Run, step: LimbStepSpec, base: str | None) -> WorktreeSpec | None:
        if base is None:
            return None
        plan_id = run.plan.plan_id
        attempt = 1 + run.attempts.get(step.step_id, 0)
        step_branch = step.step_id if attempt == 1 else f"_retry_{step.step_id}_{attempt}"
        spec = await asyncio.to_thread(
            self._worktrees.create_worktree, f"{plan_id}-{step_branch}", f"ha/{plan_id}/{step_branch}",
            base, step.expected_result != "code_change",
        )
        run.worktrees[spec.worktree_id] = spec
        return spec

    async def _watch_live_notes(self, plan_id: str) -> None:
        while True:
            await asyncio.sleep(0.15)
            for current_plan, step_id in list(self._live):
                if current_plan != plan_id:
                    continue
                record = self._live.get((current_plan, step_id))
                if record is None:
                    continue
                note = self._board.collect_note(current_plan, step_id)
                if note and note != record.milestone_note:
                    updated = replace(record, milestone_note=note, updated_at=utc_now_iso())
                    self._publish(updated)
                    self._emit_board(current_plan, "note_added", step_id)
                    self._live[(current_plan, step_id)] = updated

    def _publish(self, record: LimbStatusRecord) -> None:
        self._board.update_step_status(record)
        self._on_step(record)
        self._emit_board(record.plan_id, "step_status", record.step_id)

    async def _call(
        self, run: _Run, step: LimbStepSpec, spec: WorktreeSpec | None, packets: list[HandoffPacket],
        *, cli_session_id: str | None = None,
    ) -> OrganResult:
        plan = run.plan
        attempt = run.attempts.get(step.step_id, 0) + 1
        run.attempts[step.step_id] = attempt
        task_id = f"{plan.plan_id}-{step.step_id}-{attempt}"
        record = LimbStatusRecord(
            plan.plan_id, step.step_id, step.organ_id, "running",
            worktree_path=spec.worktree_path if spec else None, branch_name=spec.branch_name if spec else None,
            scope_paths=step.scope_paths, attempt=attempt, detail="已接单",
        )
        self._publish(record)
        key = (plan.plan_id, step.step_id)
        self._live[key] = record
        ticket = None
        try:
            ticket = OrganTicket(
                task_id, step.organ_id, step.instruction, user_request=plan.user_request,
                expected_result=step.expected_result, topic_id=plan.topic_id,
                session_id=plan.session_id, request_id=plan.request_id,
                worktree_base_ref=spec.base_ref if spec else None, scope_paths=step.scope_paths,
                verify_command=step.verify_command, handoff_packets=packets, worktree=spec,
                worktree_key=spec.worktree_id if spec else None,
                collab_board_path=run.board_path,
                notes_path=self._board.note_path(*key) if step.step_id in run.handoff_steps else None,
                cli_session_id=cli_session_id, defer_merge_approval=True, read_only=step.read_only,
                plan_id=plan.plan_id, step_id=step.step_id,
                context_pack=None if cli_session_id else plan.context_pack,
            )
            outcome = await self._execute_step(ticket)
            if outcome.success and outcome.worktree and outcome.changed_files and outcome.commit_sha and self._save_patch:
                path = await self._save_patch(task_id, outcome.worktree, outcome.worktree.base_ref, outcome.commit_sha)
                if path:
                    outcome.artifact_paths.append(path)
        except asyncio.CancelledError:
            self._publish(replace(record, status="interrupted", detail="编排已中断", updated_at=utc_now_iso()))
            raise
        except (OSError, ValueError, WorktreeError) as exc:
            outcome = OrganResult(task_id, step.organ_id, False, str(exc)[:260], exit_code=-1, worktree=spec)
        except Exception:
            logger.exception("Limb step failed: %s", task_id)
            outcome = OrganResult(task_id, step.organ_id, False, "专员运行出错。", exit_code=-1, worktree=spec)
        finally:
            self._live.pop(key, None)
        if outcome.spinal_violation and outcome.success:
            outcome = replace(outcome, success=False, one_line_summary="专员触发安全拦截。")
        if step.expected_result == "code_change" and outcome.success and not (outcome.changed_files and outcome.commit_sha):
            outcome = replace(outcome, success=False, one_line_summary="写步骤没有可验收的提交。")
        if step.expected_result == "verify" and outcome.success and outcome.verification_passed is not True:
            outcome = replace(outcome, success=False, one_line_summary="验收步骤没有实际通过的测试回执。")
        if ticket is not None:
            run.evidence.append((ticket, outcome))
        self._publish(replace(
            record, status="completed" if outcome.success else "needs_input" if outcome.needs_input else "failed",
            detail=outcome.one_line_summary[:220],
            milestone_note=self._board.collect_note(*key) if ticket is not None and ticket.notes_path else "",
            updated_at=utc_now_iso(), artifact_paths=outcome.artifact_paths,
        ))
        return outcome

    @staticmethod
    def _build_plan_deliverable(run: _Run) -> str:
        reports: list[tuple[str, str]] = []
        handoff_steps = run.handoff_steps
        for step in run.plan.steps:
            if step.step_id in handoff_steps or step.expected_result != "inspect":
                continue
            result = run.results[step.step_id]
            text = sanitize_deliverable_text(result.deliverable_text or result.structured_findings)
            if text:
                reports.append((PLAN_ORGAN_LABELS.get(step.organ_id, "结果"), text))
        if len(reports) < 2:
            return reports[0][1] if reports else ""

        headings = ["" if text.startswith("#") else f"### {label}\n" for label, text in reports]
        bodies = [text for _, text in reports]
        remaining = DELIVERABLE_TEXT_LIMIT - sum(map(len, headings)) - 2 * (len(bodies) - 1)
        # Short reports use only their share, leaving the rest for longer reports.
        for rank, index in enumerate(sorted(range(len(bodies)), key=lambda i: len(bodies[i]))):
            share = remaining // (len(bodies) - rank)
            bodies[index] = sanitize_deliverable_text(bodies[index], share)
            remaining -= len(bodies[index])
        return "\n\n".join(heading + body for heading, body in zip(headings, bodies))

    def _record_outcomes(self, run: _Run, result: OrganResult) -> None:
        if self._organ_records is None:
            return
        records = [
            record for ticket, outcome in run.evidence
            if (record := execution_record(ticket, outcome, plan_outcome=result)) is not None
        ]
        attempted = {
            ticket.step_id: ticket.organ_id for ticket, _ in run.evidence if ticket.organ_id in COMBO_ORGAN_LABELS
        }
        chain = [key for key in run.ancestors if key in attempted]
        combo = [attempted[key] for key in chain]
        terminal = run.results.get(chain[-1]) if chain else None
        verified = result.verification_passed is True or bool(
            terminal and terminal.verification_passed is True and (
                not result.changed_files or (terminal.worktree and terminal.worktree.base_ref == result.commit_sha)
            )
        )
        failed_verification = result.verification_passed is False or any(
            outcome.verification_passed is False for outcome in run.results.values()
        )
        score_combo = (result.success and verified) or (
            not result.success and (failed_verification or result.merge_approved is False)
        )
        if score_combo and len(set(combo)) >= 2 and all(a in run.ancestors[b] for a, b in zip(chain, chain[1:])):
            all_tags = sorted({
                tag for ticket, outcome in run.evidence
                for tag in (organ_task_tags(" ".join([
                    ticket.instruction[:600], *ticket.scope_paths, *outcome.changed_files,
                ])) or ["coding"])
            })
            if not records:
                last_ticket, last_outcome = run.evidence[-1]
                records.append(OrganExecutionRecord(
                    f"combo_{run.plan.plan_id}", last_ticket.task_id, run.plan.plan_id, last_ticket.organ_id,
                    all_tags or ["coding"], result.exit_code, result.verification_passed, result.merge_approved,
                    last_outcome.duration_ms, accepted=result.success,
                ))
            records[-1].combo_sequence = combo
            records[-1].combo_success = result.success
            records[-1].combo_tags = all_tags or ["coding"]
        if not records:
            return
        try:
            self._organ_records.save_execution_records(records)
        except Exception:
            logger.exception("Could not persist plan execution receipts: %s", run.plan.plan_id)

    @staticmethod
    def _packet(key: str, result: OrganResult, failure: bool = False) -> HandoffPacket:
        return HandoffPacket(
            key, result.organ_id, result.branch_name, result.commit_sha, result.one_line_summary,
            result.changed_files, result.artifact_paths + (
                [result.detail_file_path] if failure and result.detail_file_path else []
            ), result.verification_passed,
            (result.verification_message or result.one_line_summary) if failure else "",
        )

    @staticmethod
    def _tips(run: _Run, selected: Collection[str]) -> list[OrganResult]:
        writing = [step.step_id for step in run.plan.steps if step.step_id in selected
                   and step.step_id in run.results and run.results[step.step_id].commit_sha
                   and run.results[step.step_id].changed_files]
        return [run.results[key] for key in writing if not any(key in run.ancestors[other] for other in writing)]

    async def _integrate(self, run: _Run, writers: list[OrganResult]) -> WorktreeSpec:
        run.integration_count += 1
        name = f"{run.plan.plan_id}-_join_{run.integration_count}"
        spec = await asyncio.to_thread(
            self._worktrees.create_worktree, name, f"ha/{run.plan.plan_id}/_join_{run.integration_count}", run.base,
        )
        run.worktrees[spec.worktree_id] = spec
        for writer in writers:
            conflicts = await asyncio.to_thread(self._worktrees.integrate_branch, spec, writer.commit_sha)
            if not conflicts:
                continue
            scopes = [step.scope_paths for step in run.plan.steps if step.expected_result == "code_change"]
            resolution = LimbStepSpec(
                f"_resolve_{run.integration_count}", writer.organ_id,
                f"解决当前工作树中的合并冲突，保留两边的任务目标。冲突文件 {'、'.join(conflicts)[:500]}。",
                scope_paths=list(dict.fromkeys(path for group in scopes for path in group)) if all(scopes) else [],
            )
            repaired = await self._call(run, resolution, spec, [])
            if not repaired.success:
                raise WorktreeError(f"临时集成仍存在冲突。{'、'.join(conflicts)[:300]}")
        return spec

    async def _complete(self, run: _Run, result: OrganResult) -> None:
        plan = run.plan
        writers = self._tips(run, run.results.keys())
        result.artifact_paths = list(dict.fromkeys(
            path for step_result in run.results.values() for path in step_result.artifact_paths
        ))
        if not writers:
            if plan.verify_command:
                if run.base is None:
                    raise WorktreeError("编排验收命令需要已有提交的仓库。")
                spec = await asyncio.to_thread(self._worktrees.create_worktree, f"{plan.plan_id}-_verify",
                                               f"ha/{plan.plan_id}/_verify", run.base, True)
                run.worktrees[spec.worktree_id] = spec
                if not await self._run_verification(plan, result, spec, run.base, [plan.verify_command]):
                    return
            result.success, result.lamp, result.exit_code = True, SignalLamp.YELLOW, 0
            summaries = [
                (PLAN_ORGAN_LABELS.get(step.organ_id, f"第 {index} 步"), run.results[step.step_id].command_summary or run.results[step.step_id].one_line_summary)
                for index, step in enumerate(plan.steps, start=1)
            ]
            result.one_line_summary = plan_completion_feedback(summaries)
            await self._cleanup(run)
            return
        spec = writers[0].worktree if len(writers) == 1 else await self._integrate(run, writers)
        if spec is None or run.target is None or run.base is None:
            raise WorktreeError("缺少可验证的集成工作树。")
        result.worktree, result.branch_name = spec, spec.branch_name
        result.commit_sha, result.changed_files, stat = await asyncio.to_thread(
            self._worktrees.summarize, spec, run.base, head_ref=writers[0].commit_sha if len(writers) == 1 else "HEAD",
        )
        if not result.changed_files:
            raise WorktreeError("集成提交没有可合并的文件变更。")
        commands = [plan.verify_command] if plan.verify_command else list(dict.fromkeys(
            step.verify_command for step in plan.steps if step.verify_command and run.integration_count
        ))
        result.exit_code = 0
        if not await self._run_verification(plan, result, spec, result.commit_sha, commands):
            return
        if self._save_patch and (path := await self._save_patch(plan.plan_id, spec, run.base, result.commit_sha)):
            result.artifact_paths.append(path)
            if self._on_artifacts:
                self._on_artifacts(plan.plan_id, result.artifact_paths)
        division = "\n".join(
            f"{step.step_id} {step.organ_id} {'、'.join(step.scope_paths)[:240]}"
            for step in plan.steps
        )
        verdict = "集成验收退出码 0" if commands else "步骤验收已通过" if any(
            item.verification_passed for item in run.results.values()
        ) else "未指定验收命令"
        approval = (
            f"统一合并编排改动\n{division}\n分支 {spec.branch_name}\n提交 {result.commit_sha}\n"
            f"文件 {'、'.join(result.changed_files)[:1000]}\n{stat}\n{verdict}"
        )
        self._board.finish_plan(plan.plan_id, "waiting_approval")
        self._emit_board(plan.plan_id, "waiting_approval")
        result.merge_approved = await self._authorize(plan.plan_id, PLAN_ORGAN_ID, approval, rule="merge_worktree_changes")
        if not result.merge_approved:
            result.lamp = SignalLamp.YELLOW
            result.one_line_summary = f"统一合并未获批准。改动保留在 {spec.branch_name}。"
            return
        result.success = await asyncio.to_thread(
            self._worktrees.merge_to_main, spec.branch_name, f"Human Agent: {plan.plan_id}",
            expected_commit=result.commit_sha, expected_target=run.target,
        )
        if not result.success:
            result.one_line_summary = "目标分支或工作区有变动，统一合并未执行。"
            return
        result.lamp = SignalLamp.YELLOW
        result.one_line_summary = f"已完成 {len(plan.steps)} 个步骤并合并 {len(result.changed_files)} 个文件的改动。"
        await self._cleanup(run)

    async def _run_verification(
        self, plan: LimbPlan, result: OrganResult, spec: WorktreeSpec, commit: str, commands: list[str],
    ) -> bool:
        for command in commands:
            if not await self._authorize(plan.plan_id, PLAN_ORGAN_ID, command):
                result.approval_denied = True
                result.verification_passed = False
                result.one_line_summary = "集成验收命令未获批准。"
                return False
            code, output = await self._verify(spec, command, commit)
            result.verification_exit_code = code
            result.verification_passed = code == 0
            if code != 0:
                result.verification_message = output[:220]
                result.one_line_summary = f"集成验收失败（退出码 {code}）。"
                return False
        return True

    async def _cleanup(self, run: _Run) -> None:
        for worktree in reversed(list(run.worktrees.values())):
            try:
                await asyncio.to_thread(self._worktrees.cleanup_worktree, worktree, delete_branch=True)
            except (OSError, WorktreeError):
                continue


class PlanOrgan:
    organ_id = PLAN_ORGAN_ID
    display_name = "多专员任务"
    core_summary = "按计划协作、验收并提交合并审批。"
    trigger_cues: list[str] = []
    skill_doc_path = None

    def __init__(self, cerebellum: CerebellumOrchestrator) -> None:
        self.cerebellum = cerebellum

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        assert ticket.limb_plan is not None
        return await self.cerebellum.execute_plan(ticket.limb_plan)
