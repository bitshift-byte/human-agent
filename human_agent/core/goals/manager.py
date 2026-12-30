"""Durable, user-scoped sequential goals. Dispatch stays on the normal conversation path."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    ChatTurn, GoalPlan, GoalStep, LongTermGoal, OrganResult, OrganTicket, utc_now_iso,
)
from human_agent.ports import ConversationStore, GoalPlanner

from .evidence import DeliveryReview, repairable
from .resources import Account, BudgetStop, accounting, limits, quote
from .advisory import inspect_claims
from .impact import preview, refresh, validate_dependencies


def _is_path_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_./-")


def _replace_path_token(text: str, target: str, replacement: str) -> str:
    if not target:
        return text
    out: list[str] = []
    pos = 0
    tlen = len(target)
    n = len(text)
    while True:
        idx = text.find(target, pos)
        if idx == -1:
            out.append(text[pos:])
            break
        end = idx + tlen
        left_ok = idx == 0 or not _is_path_char(text[idx - 1])
        right_ok = end == n or not _is_path_char(text[end])
        if left_ok and right_ok:
            out.append(text[pos:idx])
            out.append(replacement)
            pos = end
        else:
            out.append(text[pos : idx + 1])
            pos = idx + 1
    return "".join(out)


class GoalConflict(ValueError):
    """A concurrent request, a stale plan or a running step prevented the write."""


class GoalManager:
    def __init__(self, history: ConversationStore, planner: GoalPlanner, project: str,
                 review: DeliveryReview | None = None, *, rates: dict | None = None):
        self.rates = rates or {}
        self.history = history
        self.planner = planner
        self.project = project
        self.review = review
        self.decisions = None

    def call_bounds(self, model):
        rate = self.rates.get(model) or {}
        cap = rate.get("max_call_tokens")
        if type(cap) is not int or not 0 < cap <= 100000000 or rate.get("enforced_context_limit") is not True:
            return dict(tokens=0, cents=None)
        costs = [quote(model, dict(prompt_tokens=p, completion_tokens=cap-p, cached_tokens=c,
                                  total_tokens=cap), self.rates)
                 for p,c in ((cap,0),(cap,cap),(0,0))]
        return dict(tokens=cap, cents=max(cost[1] for cost in costs)/10000 if all(costs) else None)

    def account(self, session, request, goal=None, *, optional_reserve=None):
        if not session or not request or not self.review:
            return nullcontext()
        goal = goal or self._running(session,request)
        if not goal:
            if request.startswith("goal_"):
                raise BudgetStop("目标已失效，未再次执行。")
            return nullcontext()
        budget = goal.budget
        if optional_reserve:
            budget = {k:max(0, v-(optional_reserve[k] or 0)) for k,v in budget.items()}
        return accounting(Account(self.history,self.project,session,self.history.session_generation(session),
                                  goal.goal_id,request,budget,self.rates))

    def _stale_inputs(self, goal):
        if not self.review or not goal or not any(s.status=="done" for s in goal.steps):
            return False
        changes = preview(goal,self.review.verifier,review=self.review)
        return any(goal.steps[i-1].status=="done" for i in changes["redo"])

    def decision_versions(self, goal):
        """Check one step using the same producer binding as reserve(), without mutation."""
        spec=goal.current.requirements
        versions={}
        if not self.review:
            return versions, "缺少文件验收服务。" if goal.current.artifact else ""
        if self._stale_inputs(goal):
            return versions, "前置材料已变化，请先更新目标。"
        for s in spec.get("sources", []):
            version=s.get("digest")
            if s.get("producer"):
                version=next((step.audit.get("artifact_digest") for step in goal.steps
                    if step.status=="done" and step.step_key==s["producer"] and step.artifact==s["path"]),None)
            if not version or not self.review.verifier.matches(s["path"],version):
                return versions, "计划材料已改版，请先更新目标。"
            versions[s["path"]]=version
        if goal.current.artifact:
            if not (repairable(spec) and self.review.repairs_enabled and spec.get("previous")):
                return versions, "该产物无法在预演中暂存，请从长期目标核对后执行。"
            current=dict(spec)
            try:
                self.review.publisher.pin(current)
            except (ValueError,OSError,RuntimeError):
                return versions, "无法安全核对目标文件，请检查路径。"
            if current["previous"]!=spec["previous"]:
                return versions, "目标文件已变化，请核对新版本后重新规划。"
            versions[spec["artifact"]]=current["previous"]
        return versions,""

    def guard_decision(self, goal):
        if goal and self.decisions and not self.decisions.valid_run(goal.session_id,goal.inflight):
            raise GoalConflict("预演依据已过期、已撤回或被更正，请重新确认。")

    def prepare(self, ticket: OrganTicket) -> OrganTicket:
        if not self.review:
            return ticket
        goal = self._running(ticket.session_id or "", ticket.request_id or "") if ticket.goal_step else None
        if ticket.goal_step and not goal:
            raise GoalConflict("计划已变化，停止旧步骤。")
        if goal and goal.budget and (ticket.organ_id not in {"organ_search_eyes","organ_code_hands"}
                                     or ticket.limb_plan or ticket.peer_id or ticket.peer_capability or ticket.plan_id):
            raise GoalConflict("该执行器不能保证模型硬预算。请改用本机检索或代码专员。")
        self.guard_decision(goal)
        prepared = self.review.prepare(ticket, goal)
        if (prepared.stage_file and ticket.goal_step and ticket.expected_result in {"inspect","code_change"}
                and not ticket.read_only and not ticket.verify_command
                and (not ticket.scope_paths or prepared.requirements["artifact"] in ticket.scope_paths)):
            # The approved single-file plan is authoritative. Never execute a general checkout here.
            prepared=replace(prepared,expected_result="file",scope_paths=[prepared.requirements["artifact"]])
        if prepared.stage_file and (
            ticket.organ_id not in {"organ_search_eyes", "organ_code_hands"}
            or prepared.expected_result != "file" or ticket.limb_plan or ticket.read_only or ticket.plan_id
        ):
            raise GoalConflict("自动修订只支持本机文件专员。请关闭自动修订或调整计划。")
        if goal and goal.allow_repair and goal.current and repairable(goal.current.requirements) and not prepared.stage_file:
            raise GoalConflict("该步骤无法暂存，请关闭自动修订后重新确认。")
        if self.decisions and prepared.requirements and ticket.session_id:
            spec=prepared.requirements
            lesson=self.decisions.lesson(ticket.session_id,spec["required"],
                trusted=bool(spec.get("sources") or spec.get("scope")),
                missing="review" in spec["required"] or any(not s.get("digest") for s in spec.get("sources",[])))
            if lesson:
                prepared=replace(prepared,instruction=prepared.instruction+"\n复核提醒："+lesson["hint"],
                                 routing={**prepared.routing,"lesson":lesson["id"]})
        if goal and self.decisions and hasattr(self.decisions,"development"):
            self.decisions.development.bind_specialist(prepared)
        return prepared

    async def scrutinize(self, ticket: OrganTicket, result: OrganResult) -> dict | None:
        if not self.review or not self.review.can_deliver(result) or "semantic" in self.review.disabled:
            return None
        goal = self._running(ticket.session_id, ticket.request_id)
        self.guard_decision(goal)
        if goal and goal.semantic_review and goal.current and ticket.requirements:
            return await inspect_claims(self.review, self.planner, ticket, result, goal)
        return None

    def assess(self, ticket: OrganTicket, result: OrganResult, *, semantic: dict | None = None) -> dict:
        if not self.review or not ticket.requirements:
            return {}
        goal = self._running(ticket.session_id or "", ticket.request_id or "") if ticket.goal_step else None
        self.guard_decision(goal)
        if self._stale_inputs(goal):
            raise GoalConflict("前置依据已变化，停止交付，请检查材料变化。")
        if self.decisions and ticket.routing.get("lesson") and self.decisions.lesson(
                ticket.session_id, ticket.requirements["required"]).get("id")!=ticket.routing["lesson"]:
            raise GoalConflict("复核提醒已撤回，请重新确认。")
        return self.review.assess(ticket, result, goal, semantic=semantic if goal and goal.semantic_review else None)

    def revoke(self, root: str) -> None:
        if self.review:
            self.history.revoke_acceptance(self.project, root)

    def list(self, session: str) -> list[LongTermGoal]:
        return self.history.list_goals(self.project, session)

    def _running(self, session: str, request: str) -> LongTermGoal | None:
        if not request.startswith("goal_"):
            return None
        return next(iter(self.history.list_goals(self.project, session, inflight=request)), None)

    def _save(self, goal: LongTermGoal, event: str, generation: str | None = None) -> LongTermGoal:
        revision = goal.revision
        goal.updated_at = utc_now_iso()
        goal.history = [*goal.history[-31:], event[:320]]
        goal.revision += 1
        if not self.history.save_goal(goal, revision, generation):
            raise GoalConflict("目标已更新或本对话有步骤正在执行，请刷新后重试。")
        return goal

    async def _plan(self, goal: LongTermGoal, data: dict[str, Any]) -> LongTermGoal:
        generation = self.history.session_generation(goal.session_id)
        if not generation:
            raise GoalConflict("会话已删除或发生变化。")
        done = [s for s in goal.steps if s.status == "done"]
        note = data.get("note", "")
        if not isinstance(note, str) or len(note) > 600:
            raise ValueError("请将调整要求控制在 600 字以内。")
        previous = goal.current
        context = note.strip()
        if previous and previous.evidence:
            context += f"\n上次未完成的步骤为{previous.instruction}。原因是{previous.evidence}"
        if "steps" in data:
            try:
                plan = GoalPlan.model_validate({"steps": data["steps"]})
            except ValueError as exc:
                raise ValueError("请提供 1 至 8 个不同的步骤，每步写明任务和验收条件。") from exc
            goal.source = "manual"
        else:
            try:
                with self.account(goal.session_id, "plan_"+goal.goal_id, goal):
                    plan = await self.planner.propose_goal(goal.title, [s.instruction for s in done], context)
            except BudgetStop as exc:
                raise GoalConflict(str(exc)) from exc
            goal.source = "model" if plan else "offline"
            if plan is None:
                lines = [s.strip() for s in (note.strip() or goal.title).splitlines() if s.strip()]
                if len(lines) > 8:
                    raise ValueError("离线时请按行提供不超过 8 个步骤。")
                plan = GoalPlan.model_validate({"steps": [
                    {"instruction": s, "acceptance": "核对本步结果并确认完成"} for s in lines
                ]})
        if len(done) + len(plan.steps) > 32 or any(
            item.instruction.casefold() == old.instruction.casefold() for item in plan.steps for old in done
        ):
            raise ValueError("计划重复已完成的步骤或超出 32 步，请缩小范围。")
        remaining = []
        for item in plan.steps:
            spec = {}
            if self.review:
                approved = goal.title + "\n" + item.instruction + "\n" + item.acceptance if goal.source == "manual" else (
                    goal.title + "\n" + note
                )
                try:
                    producers = {s.artifact: s for s in [*done, *remaining] if s.artifact}
                    spec = self.review.freeze(item, approved, producers)
                    if item.artifact and item.artifact in producers:
                        raise ValueError("每步需使用不同的产物路径，避免覆盖已验收的版本。")
                    for source in spec["sources"]:
                        if prior := producers.get(source["path"]):
                            source.update(producer=prior.step_key, digest="")
                except OSError as exc:
                    raise ValueError("无法核对材料或目标文件，请检查路径。") from exc
            remaining.append(GoalStep(**item.model_dump(), requirements=spec, step_key=uuid4().hex))
        remaining[0].planning_tokens = plan._planning_tokens
        goal.steps = [*done, *remaining]
        validate_dependencies(goal.steps)
        goal.allow_repair = False
        goal.status, goal.note, goal.auto = "active", note.strip(), False
        return self._save(goal, "已重新规划未完成部分 " + goal.note if previous else "已生成计划，等待确认", generation)

    def impact(self, goal: LongTermGoal) -> dict:
        if not self.review or "planning" in self.review.disabled or goal.inflight or goal.status in {"cancelled", "paused"}:
            return {}
        return preview(goal, self.review.verifier,review=self.review,
                       usage=self.history.model_usage(self.project,goal.session_id,goal.goal_id))

    async def change(self, session: str, data: dict[str, Any]) -> LongTermGoal:
        action = data.get("action")
        if action == "create":
            title = data.get("title")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 500:
                raise ValueError("请输入 1 到 500 个字符的目标。")
            goal = LongTermGoal(goal_id=uuid4().hex, session_id=session, project_key=self.project,
                                title=title.strip(), steps=[], budget=limits(data.get("budget",{})),
                                semantic_review=data.get("semantic_review") is True)
            return await self._plan(goal, data)
        goal = next((g for g in self.list(session) if g.goal_id == data.get("goal_id")), None)
        if not goal:
            raise ValueError("当前对话中没有这个目标。")
        if type(data.get("revision")) is not int or goal.revision != data["revision"]:
            raise GoalConflict("计划已变化，请刷新后再操作。")
        if action == "refresh_plan":
            view = self.impact(goal)
            if not view.get("redo") or data.get("preview") != view["digest"] or view["blocked"]:
                raise GoalConflict("来源或产物已变化，请刷新核对后重新确认。")
            refresh(goal, view)
            return self._save(goal, f"已更新来源，重做步骤 {view['redo']}，保留 {view['reuse']}，等待确认。")
        if action=="budget" and not goal.inflight and goal.status not in {"cancelled","paused"}:
            goal.budget=limits(data.get("budget",{}))
            goal.semantic_review = data.get("semantic_review",goal.semantic_review) is True
            goal.auto=goal.allow_repair=False
            return self._save(goal,"已调整模型预算，等待确认。")
        step = goal.current
        if not step or goal.status in {"cancelled", "completed"}:
            raise ValueError("目标已结束。")
        if action == "stop_repair" and goal.allow_repair:
            goal.allow_repair = False
            goal.auto = False
            return self._save(goal, "已关闭自动修订和后续推进")
        if action == "stop_auto" and goal.auto:
            goal.auto = False
            return self._save(goal, "本步结束后停止自动推进")
        if goal.inflight:
            raise GoalConflict("请先处理当前任务或在对话中停止它。")
        if action == "cancel":
            goal.status, goal.auto = "cancelled", False
            return self._save(goal, "已终止目标")
        if goal.status == "paused":
            if action != "resume":
                raise ValueError("请先恢复目标。")
            goal.status = "active" if step.status == "ready" else "blocked"
            return self._save(goal, "已恢复，等待确认")
        if action == "pause":
            goal.status, goal.auto = "paused", False
            return self._save(goal, "已暂停")
        if action == "replan":
            return await self._plan(goal, data)
        if action == "accept" and step.status == "review":
            if self.review and (self._stale_inputs(goal) or any(
                src.get("digest") and not self.review.verifier.matches(src["path"], src["digest"])
                for src in step.requirements.get("sources", ())
            )):
                return self.block(goal, "输入材料已变化，请重新核对后再验收。")
            return self._advance(goal, step, "用户已验收")
        if action in ("run", "run_all"):
            repair = data.get("allow_repair", False)
            if type(repair) is not bool:
                raise ValueError("请明确是否允许修订临时副本。")
            if repair and not goal.semantic_review:
                raise ValueError("自动修订需要先启用独立语义复核。")
            if repair and (not self.review or not self.review.repairs_enabled or not any(
                repairable(s.requirements) for s in goal.steps if s.status != "done"
            )):
                raise ValueError("当前计划没有可安全修订的文本或表格。")
            goal.allow_repair = repair
            return self.reserve(goal, auto=action == "run_all")
        raise ValueError("该操作与当前进度不符。")

    def reserve(self, goal: LongTermGoal, *, auto: bool) -> LongTermGoal:
        step = goal.current
        if not step or goal.inflight or goal.status not in {"active", "blocked"}:
            raise GoalConflict("当前目标无法继续派发。")
        if self._stale_inputs(goal):
            reason = "前置依据已变化，请检查材料变化并确认更新。"
            self.block(goal,reason)
            raise GoalConflict(reason)
        if self.review and "semantic" in self.review.disabled and goal.semantic_review:
            raise GoalConflict("额外语义复核已关闭。请调整目标的复核选项。")
        if self.review:
            for source in step.requirements.get("sources", []):
                if "producer" not in source:
                    continue
                prior = next((s for s in goal.steps if s.status == "done" and s.step_key == source["producer"]
                              and s.artifact == source["path"]), None)
                digest = prior.audit.get("artifact_digest", "") if prior else ""
                if not digest or not self.review.verifier.matches(source["path"], digest):
                    reason = f"前置产物 {source['path']} 缺少验收版本或已变化，请核对后调整计划。"
                    self.block(goal, reason)
                    raise GoalConflict(reason)
                source["digest"] = digest
        if self.review and any(
            s.get("digest") and not self.review.verifier.matches(s["path"], s["digest"])
            for item in goal.steps if item is step or item.status == "done"
            for s in item.requirements.get("sources", []) if not s.get("producer")
        ):
            self.block(goal, "原文版本已变化，请查看受影响的步骤并确认更新。")
            raise GoalConflict("原文版本已变化，请刷新并确认更新。")
        goal.inflight, goal.auto = "goal_" + uuid4().hex, auto
        goal.status, step.status, step.request_id = "running", "running", goal.inflight
        step.attempts += 1
        step.evidence = ""
        step.audit = {}
        return self._save(goal, f"第 {goal.steps.index(step) + 1} 步第 {step.attempts} 次派发")

    @staticmethod
    def turn(goal: LongTermGoal) -> ChatTurn:
        step = goal.current
        assert step and goal.inflight
        instruction, acceptance = step.instruction, step.acceptance.rstrip("。")
        check = ""
        if step.artifact:
            # Declare the output once, separately from evidence inputs parsed by the runner.
            instruction = _replace_path_token(instruction, step.artifact, "指定产物")
            acceptance = _replace_path_token(acceptance, step.artifact, "指定产物")
            check = f"。生成文件 {step.artifact}"
        if step.contains:
            check += f"，首两行需包含「{step.contains}」"
        # File/source checks parse the whole request. Never include paths from future steps.
        text = (
            f"执行长期目标第 {goal.steps.index(step) + 1} 步。只处理以下任务。\n"
            f"{instruction}\n验收条件为 {acceptance}{check}。"
        )
        metrics = {}
        if step.attempts == 1 and step.planning_tokens:
            metrics["planning_tokens"] = step.planning_tokens
        return ChatTurn(goal.session_id, goal.inflight, text, metrics=metrics)

    def check(self, ticket: OrganTicket, result: OrganResult, *, superseded: bool) -> str:
        """Read back the specific authorized output. A model's verdict is insufficient."""
        goal = self._running(ticket.session_id or "", ticket.request_id or "")
        if not goal or not (step := goal.current):
            return ""
        if (superseded or ticket.task_id != result.task_id or ticket.organ_id != result.organ_id
                or not result.success or result.spinal_violation or result.needs_input or result.approval_denied
                or result.baseline_approved is False or result.merge_approved is False or result.exit_code != 0
                or result.verification_passed is False or result.verification_exit_code not in (None, 0)):
            return "failed"
        if step.requirements:
            # New plans are settled by assess() only. Never fall back to phrase matching.
            return "review"
        if not step.artifact:
            return "review"
        readback = result.file_readback() if result.file_readback else None
        if (not readback or not readback.digest or readback.path != step.artifact
                or readback.path not in result.artifact_paths):
            return "mismatch"
        # Legacy plans only have a phrase and no evidence of an independent decision.
        return "review"

    def _advance(self, goal: LongTermGoal, step: GoalStep, evidence: str) -> LongTermGoal:
        if self.review and all(s is step or s.status == "done" for s in goal.steps):
            for prior in goal.steps:
                digest = prior.audit.get("artifact_digest", "")
                if (prior.artifact and len(digest) == 64
                        and not self.review.verifier.matches(prior.artifact, digest)):
                    return self.block(goal, f"最终复核时 {prior.artifact} 已变化，请检查文件并调整计划。")
        goal.inflight, step.status, step.evidence = "", "done", evidence
        goal.status = "active" if goal.current else "completed"
        goal.auto = goal.auto and goal.status == "active"
        goal.allow_repair = goal.allow_repair and goal.auto
        return self._save(goal, f"第 {goal.steps.index(step) + 1} 步通过 · {evidence}")

    def block(self, goal: LongTermGoal, reason: str, *, review: bool = False) -> LongTermGoal:
        step = goal.current
        assert step
        step.status, step.evidence = "review" if review else "blocked", reason
        goal.status, goal.auto, goal.inflight = "blocked", False, ""
        goal.allow_repair = False
        return self._save(goal, reason)

    def observe(self, turn: ChatTurn, *, allow_auto: bool = True) -> LongTermGoal | None:
        if turn.incomplete or not (goal := self._running(turn.session_id, turn.request_id)):
            return None
        if goal.current and len(turn.tasks) == 1:
            goal.current.audit = turn.tasks[0].acceptance
        if not allow_auto:
            goal.auto = False
        if any(a.status in ("rejected", "interrupted") for a in turn.approvals):
            return self.block(goal, "审批被拒绝或中断，已停止自动推进。")
        messages = [task.one_line_status for task in turn.tasks] + [r.text for r in turn.replies]
        if reason := next((text for text in messages if text and (
                "模型预算" in text or "硬预算" in text or "单次上界" in text or "模型调用超时" in text)),None):
            return self.block(goal, reason[:180] + " 请在目标中检查预算与已用额度。")
        if turn.status != "replied":
            return self.block(goal, "本次执行中断或失败，请核对再重试。")
        if goal.current and goal.current.audit and goal.current.audit.get("outcome") != "passed":
            audit = goal.current.audit
            reason = next((c["detail"] for c in audit.get("checks", []) if c["status"] != "passed"),
                          "尚无完整验收证据。")
            return self.block(goal, reason, review=bool(audit.get("manual_review")))
        if any(t.status == "needs_input" for t in turn.tasks):
            return self.block(goal, "请查看对话中缺少的材料，补充后调整计划。")
        if any(t.status != "completed" or t.goal_check == "failed" for t in turn.tasks):
            return self.block(goal, "任务未成功交付，请检查执行详情。")
        if any(t.goal_check == "mismatch" for t in turn.tasks):
            return self.block(goal, "实际文件或内容未通过核对，请检查结果后重试。")
        if len(turn.tasks) == 1 and turn.tasks[0].goal_check == "verified" and goal.current:
            audit = goal.current.audit
            if audit and any(c.get("layer") == "semantic" and c["status"] == "passed" and c.get("evidence")
                             for c in audit.get("checks", ())):
                evidence = f"{len(audit['checks'])} 项核对通过"
                if audit.get("corrected"):
                    evidence += "，已修订临时副本并重新验收"
                return self._advance(goal, goal.current, evidence)
            return self.block(goal, "未找到独立复核证据，请人工验收。", review=True)
        return self.block(goal, "缺少可自动判定的证据，请查看对话结果后验收。", review=True)

    def recover(self) -> None:
        for goal in self.history.list_goals(self.project, None):
            if not goal.inflight:
                goal.allow_repair = False
                goal.auto = False
                self._save(goal, "服务曾中断，请确认后再继续。")
                continue
            turn = self.history.get_turn(goal.session_id, goal.inflight)
            goal.auto = False
            if turn and not turn.incomplete and turn.status == "replied":
                self.observe(turn, allow_auto=False)
            else:
                reason = "服务曾中断，未自动重试。请核对已有结果。"
                if self.review and goal.current and goal.current.requirements:
                    digest = self.history.publication_digest(goal)
                    if digest:
                        path = goal.current.artifact
                        matched = self.review.verifier.matches(path, digest)
                        reason = (f"{path} 与中断前的交付记录一致。请先核对，系统不会自动重写。" if matched else
                                  f"{path} 缺失或与交付记录不符。请检查文件，系统不会自动重写。")
                        settled = self.history.settled_publication(goal) if matched else None
                        if settled:
                            goal.current.audit = settled
                            self.block(goal,"已找到同一任务的交付和结算回执，文件未变。请确认后继续，不会重复写入。",review=True)
                            continue
                        goal.current.audit = {"outcome": "unknown", "published": False, "checks": [
                            {"key": "publication", "status": "unknown", "detail": reason},
                        ]}
                self.block(goal, reason)
