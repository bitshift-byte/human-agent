"""Bounded, evidence-based decisions for a single root assignment."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import hashlib
import logging
import re
import time

from human_agent.contracts import LongTermGoal, OrganResult, OrganTicket, TaskContextPack, VerificationContract
from .advisory import advisory
from .methods import ReportMethods, CHECKLISTS, checklist_for
from human_agent.core.acceptance import (
    authorized_sources, citation_gap, citation_pattern, citation_reviews, compile_requirements, relocate_citation,
    repair_field, repair_preview, verify_non_regression_patch,
)
from human_agent.core.cognition import bind_skill, settle_skill, valid_skill
from human_agent.core.dynamic_organs import assignment_type
from human_agent.core.plasticity import SynapticPlasticity
from human_agent.ports import AcceptancePort, ConversationStore, PublicationPort

_HINTS = {
    "date": "请从本次原文提取日期，写入后逐字比对。",
    "title": "请核对本次指定的首行标题与标点。",
    "structure": "请在交付前逐行核对文件结构。",
    "number": "请依据原文复算并核对数字。",
    "citation": "请逐条回查引用位置。",
    "formula": "请核对公式和单元格位置。",
    "path": "请核对本次指定的输出路径。",
    "scope": "请核对本次允许修改的文件范围。",
    "tests": "请检查测试入口、退出码和覆盖范围。",
}
_TARGET = re.compile(
    r"(?:生成|输出|另存为|写入|保存为|写到)(?:一份|一个)?(?:文件)?\s*[「“\x60\"]?"
    r"([A-Za-z0-9_./-]+\.(?:md|txt|csv|xlsx))(?=$|[^A-Za-z0-9_./-])", re.I,
)


def risk_profile(rows: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for item in rows:
        groups[item["key"]].append(item["status"])
    profile = []
    for key, values in groups.items():
        valid = [v for v in values[-32:] if v in {"failed", "passed"}]
        risk = (len(valid) >= 5 and valid[-5:].count("failed") >= 2
                and valid[-3:] != ["passed"] * 3)
        profile.append({"key": key, "samples": len(valid), "passed": valid.count("passed"),
                        "risk": risk, "unknown": len(valid) < 5,
                        "hint": _HINTS.get(key, "请按要求复核本次交付。") if risk else ""})
    return profile


def verdict(checks: list[dict]) -> str:
    if any(c["status"] == "failed" for c in checks):
        return "failed"
    if checks and all(c["status"] == "passed" for c in checks):
        return "passed"
    return "unknown"


def _group(ticket: OrganTicket) -> str:
    return assignment_type(ticket) + "/" + ticket.requirements.get("kind", "other")


def repairable(spec: dict) -> bool:
    return spec.get("kind") == "card" or bool(spec.get("repairable"))


class DeliveryReview:
    def __init__(self, history: ConversationStore, project: str, verifier: AcceptancePort,
                 publisher: PublicationPort, *, repairs_enabled: bool, disabled=(), clock=time.time, skills_enabled=True):
        self.skills_enabled = skills_enabled
        self.clock = clock
        self.disabled = set(disabled)
        self.methods = None if "methods" in disabled else ReportMethods(history,project)
        self.history, self.project = history, project
        self.verifier, self.publisher = verifier, publisher
        self.repairs_enabled = repairs_enabled

    def freeze(self, step, approved: str, producers=()) -> dict:
        args = step.instruction, step.artifact, step.contains, step.acceptance
        proposed = compile_requirements(*args, enhanced=getattr(self.verifier, "enhanced", False))
        if proposed.get("regression_required"):
            permitted = compile_requirements(approved, "", "", "", enhanced=True).get("scope", [])
            if not proposed.get("scope") or proposed["scope"]!=permitted:
                raise ValueError("请明确指定允许修复的单个 Python 文件。")
        allowed = set(authorized_sources(approved, step.artifact, code=proposed.get("profile") == "technical")) | set(producers)
        for source in proposed["sources"]:
            if source["path"] not in allowed:
                raise ValueError("计划引用了未指定的来源。请写清材料路径或手动规划。")
        spec = proposed
        for source in spec["sources"]:
            source["digest"] = "" if source["path"] in producers else self.verifier.digest(source["path"])
        if repairable(spec):
            self.publisher.pin(spec)
        return spec

    def prepare(self, ticket: OrganTicket, goal: LongTermGoal | None) -> OrganTicket:
        if (not ticket.session_id or ticket.peer_id or ticket.proactive
                or ticket.peer_capability or (ticket.plan_id or ticket.limb_plan) and not goal):
            return ticket
        spec = {}
        if goal and goal.current:
            spec = goal.current.requirements
        elif not ticket.goal_step:
            # Chat text may specify the target. Never infer it from an untrusted result.
            if ticket.followup_round and ticket.requirements:
                spec = ticket.requirements
            elif ticket.expected_result == "file":
                targets = set(_TARGET.findall(ticket.user_request))
                if len(targets) == 1:
                    method = ticket.method_card_title
                    rule = "只写两行，第二行只写本次原文中的活动日期。" if method else ""
                    spec = self.verifier.freeze(ticket.user_request, targets.pop(), "", rule)
                    if not spec["title"] and (method or "title" in spec["required"]):
                        header = method or SynapticPlasticity.requested_header(ticket)
                        if header:
                            spec["title"] = header
                            if "title" not in spec["required"]:
                                spec["required"].append("title")
                    if spec.get("required") == ["path", "review"]:
                        spec = {}
            elif ticket.expected_result in {"code_change", "engineering"}:
                spec = self.verifier.freeze(ticket.user_request, "", "", "")
                if spec.get("kind") != "code":
                    spec = {}
        if not spec:
            return ticket
        if (ticket.method_card_title and not ticket.goal_step and not ticket.followup_round
                and spec.get("title") == ticket.method_card_title and len(spec.get("sources", [])) == 1):
            # A planner may have expanded “last format” from an unrelated recalled turn.
            # Keep the user's current materials and let the version-checked skill supply the format.
            ticket = replace(ticket, instruction=ticket.user_request + "\n按当前对话已批准并加载的技能核对格式。"
                             "只读取本次指定的原文，缺少技能或材料时先询问。",
                             source_needed=spec["sources"][0]["path"],
                             context_pack=TaskContextPack(user_request=ticket.user_request))
        generation = self.history.session_generation(ticket.session_id)
        if not generation:
            return ticket
        staging = bool(goal and goal.allow_repair and repairable(spec)
                       and self.repairs_enabled and not ticket.read_only)
        if staging:
            # Preserve the actual approved name even when the planner used “指定产物” as a placeholder.
            instruction=goal.current.instruction+"\n唯一输出文件为 "+spec["artifact"]
            if spec.get("enhanced") and spec.get("metric") and spec["artifact"].lower().endswith((".md",".txt")):
                instruction+=("\n按已核准的验收要求写简明记录。先读原文，只输出要求的指标，不额外抄基期值、"
                    "绝对差额或推断原因。每条正文依次写对象、期间、指标名、数值和单位，"
                    "如需涨幅则紧接着写“，环比增长 N%，同比增长 N%”，按实际情况选增长或下降。"
                    "行尾使用方括号引用 [原文文件名:L行号]，不要用圆括号。"
                    "只保留要求的项目，替换示意符号，不能编造数值。")
            ticket = replace(ticket,instruction=instruction)
        if staging and spec.get("metric") and "report_repair" in self.disabled:
            raise ValueError("报告自动纠错已关闭，请取消勾选后手动核对。")
        if spec.get("metric") or checklist_for(spec):
            ticket = self._apply_methods(ticket, spec)
        ticket = replace(ticket, requirements=spec, acceptance_generation=generation, stage_file=staging)
        if self.skills_enabled and staging and "learning" not in self.disabled and not re.search(
                r"(?:禁止|不要|不许|不得|不可|无需|别)(?:自动)?(?:改|修|调整|更正|纠正)", ticket.user_request):
            trial = bind_skill(self.history, self.project, ticket, goal, self.verifier, int(self.clock()))
            if trial:
                ticket = replace(ticket, routing={**ticket.routing, "citation_trial": trial})
        rows = self.history.acceptance_history(self.project, ticket.organ_id, _group(ticket))
        profile = [row for row in risk_profile(rows) if row["key"] in spec["required"]]
        hints = [row["hint"] for row in profile if row["risk"]]
        if hints:
            pack = ticket.context_pack or TaskContextPack()
            ticket = replace(ticket, context_pack=replace(pack, recent_context=(
                "本次需重点核对（不改变用户要求）" + "".join(hints[:3]) + "\n" + pack.recent_context)))
        return replace(ticket, routing={**ticket.routing, "risk_profile": profile})

    @staticmethod
    def _unit_signature(lines):
        # The fingerprint ignores only the one numeric representation, never other text.
        text = "\n".join(lines)
        matches = list(re.finditer(r"(?<![\d.,])([0-9]+(?:\.[0-9]+)?)\s*(万元|元)",text))
        if len(matches)!=1:
            return {}
        from decimal import Decimal
        value = matches[0]
        normalized = Decimal(value[1]) * (10000 if value[2]=="万元" else 1)
        content = text[:value.start()]+str(normalized.normalize())+"元"+text[value.end():]
        return dict(unit=value[2],shape=hashlib.sha256(content.encode()).hexdigest())

    def compare_edit(self, audit):
        from human_agent.contracts import VerifiedFile
        path = audit["artifact"]
        digest = self.verifier.digest(path)
        file = VerifiedFile(path,digest,())
        result = self.verifier.evidence_text({"artifact":path,"sources":[]},file)
        old = audit.get("representation",{})
        new = self._unit_signature(result[0].splitlines()) if result else {}
        if (not old or not new or old["shape"]!=new["shape"] or old["unit"]==new["unit"]
                or digest==audit["artifact_digest"]):
            raise ValueError("仅比较同一报告中单个金额的等值单位修改，请检查数值或其他改动。")
        return dict(unit=new["unit"],edited=digest)

    def _apply_methods(self, ticket, spec):
        hints = []
        routing = dict(ticket.routing)
        if self.methods and (method := self.methods.select(ticket.session_id, spec)):
            routing["report_method"] = method
            if method.get("checklist"):
                hints.append(CHECKLISTS[method["checklist"]][1])
            elif method.get("selected"):
                cols=method["columns"]
                hints.append(f"已批准的环比方法，按{cols['entity']}和{cols['period']}唯一定位，核对{cols['unit']}，"
                             f"按本月与上月的{cols['amount']}计算环比。缺失、重复或基数非正时停下。")
        if "learning" not in self.disabled and spec.get("metric")=="销售额" and "月报" in ticket.user_request:
            data = self.history.report_experience(self.project,ticket.session_id)
            if data["error"]:
                field = {"region":"地区","amount":"金额与单位","period":"期间"}[data["error"]]
                hints.append("上次有用户更正，重点核对"+field+"。")
            if not spec.get("unit"):
                rule = self.history.report_rule(self.project,ticket.session_id)
                if rule:
                    routing["report_rule"] = rule
                    hints.append("已确认的月报偏好，金额用"+rule["unit"]+"。")
        if spec.get("unit"):
            hints.append("本次指定金额用"+spec["unit"]+"。")
        instruction = ticket.instruction
        if hints:
            instruction += "\n"+"".join(hints)+"只使用本次指定的材料，不复用旧数值。"
        return replace(ticket, instruction=instruction, routing=routing)

    def _current_spec(self,ticket):
        spec = ticket.requirements
        if applied := ticket.routing.get("report_rule"):
            if self.history.report_rule(self.project,ticket.session_id)!=applied:
                raise ValueError("月报偏好已变更，停止使用旧规则。")
            spec = {**spec,"unit":applied["unit"]}
        method = ticket.routing.get("report_method",{})
        if method.get("selected"):
            if not self.methods or method!=self.methods.select(ticket.session_id,spec):
                raise ValueError("获批方法已经变更，不能继续使用旧版。")
            if not method.get("checklist"):
                spec = {**spec,"columns":method["columns"]}
        return spec

    @staticmethod
    def can_deliver(result):
        return (result.success and not result.needs_input and not result.spinal_violation
                and not result.approval_denied and result.baseline_approved is not False
                and result.merge_approved is not False and result.exit_code == 0
                and result.verification_passed is not False and result.verification_exit_code in (None,0))

    def assess(self, ticket: OrganTicket, result: OrganResult, goal: LongTermGoal | None) -> dict:
        interrupted = True
        try:
            report = self._assess(ticket, result, goal)
            interrupted = False
            return report
        finally:
            settle_skill(self.history, self.project, ticket, self.verifier, int(self.clock()),
                         interrupted=interrupted, critical=ticket.routing.get("citation_violation", False))

    def _assess(self, ticket, result, goal):
        spec = ticket.requirements
        root = ticket.root_task_id or ticket.task_id
        report = dict(root=root, outcome="unknown", checks=[], first_failed=False, correction_eligible=False,
                      corrected=False, repair_count=0, repair_tokens=0, version=spec["version"])
        if (ticket.stage_file or spec.get("enhanced") and spec.get("artifact")) and not self.can_deliver(result):
            raise ValueError("专员执行未完成或审批已拒绝，禁止发布。")
        file = result.file_readback() if result.file_readback else None
        target = spec["artifact"]
        if (result.task_id != ticket.task_id or result.organ_id != ticket.organ_id
                or (ticket.goal_step and (not goal or not goal.current or goal.current.requirements != spec))
                or self.history.session_generation(ticket.session_id or "") != ticket.acceptance_generation):
            raise ValueError("任务、计划或会话已更改，停止验收。")
        spec = self._current_spec(ticket)
        report["task_type"] = _group(ticket)
        if checklist := checklist_for(spec):
            report.update(checklist=checklist, rework_tracked=True, phase=51)
        if spec.get("metric"):
            report.update(metric=spec["metric"], artifact=target, unit=spec.get("unit",""),
                          rework_tracked="learning" not in self.disabled and spec["metric"]=="销售额" and "月报" in ticket.user_request,
                          rule=ticket.routing.get("report_rule"), phase=5)
        if goal and goal.current:
            report.update(step_key=goal.current.step_key, attempts=goal.current.attempts)
        try:
            match = ticket.routing.get("skill_match", {})
            if ticket.method_card_title and (not match.get("selected") or match["selected"] not in match.get("loaded", [])):
                report["checks"] = [dict(key="review", status="unknown", detail="未能加载已批准的模板，请核对格式。")]
            elif target and (not file or not file.digest or file.path != target or result.artifact_paths != [target]):
                report["checks"] = [dict(key="path", status="failed", detail="未取得本次指定产物的有效回执。")]
            elif ticket.stage_file:
                self._review_draft(ticket, goal, result, file, report)
            else:
                report["checks"] = self.verifier.verify(spec, file, result) + advisory(ticket,file.digest if file else "")
            if spec.get("regression_required") and not self.can_deliver(result):
                report["checks"].append(dict(key="publication",status="failed",detail="代码执行或复验未通过，禁止交付。"))
            report["outcome"] = verdict(report["checks"])
            if method := ticket.routing.get("report_method"):
                loaded = bool(method.get("selected") and any(c["key"]=="mom" for c in report["checks"]))
                grade = "unknown"
                if loaded and report["outcome"]=="passed":
                    grade = "passed"
                elif loaded and all(c["status"]=="passed" for c in report["checks"] if c["key"]!="mom"):
                    if any(c["key"]=="mom" and c["status"]=="failed" and c.get("locations")
                           for c in report["checks"]):
                        grade = "failed"
                if name := method.get("checklist"):
                    key=CHECKLISTS[name][0]
                    status=next((c["status"] for c in report["checks"] if c["key"]==key),None)
                    loaded=status is not None
                    grade="passed" if loaded and report["outcome"]=="passed" else (
                        "failed" if status=="failed" else "unknown")
                report["method"] = {**method,"loaded":loaded,"grade":grade}
            report["first_failed"] = verdict(report.get("first_checks", report["checks"])) == "failed"
            report["corrected"] = bool(report["repair_count"] and report["outcome"] == "passed")
            if report["outcome"] == "passed" and result.file_readback:
                written = result.file_readback()
                if (not written or not file or written.path!=target or
                        written.digest != report.get("patch",{}).get("after",file.digest)):
                    raise ValueError("交付物已发生变化，请重新核对。")
                report["artifact_digest"] = written.digest
                if spec.get("metric")=="销售额":
                    data = self.verifier.evidence_text(spec,written)
                    if data:
                        report["representation"] = self._unit_signature(data[0].splitlines())
            if not self.history.settle_acceptance(self.project, ticket.acceptance_generation, ticket, _group(ticket), report):
                raise ValueError("已有验收记录或会话已失效，停止重复结算。")
        except Exception:
            if not report.get("published"):
                raise
            logging.getLogger(__name__).exception("Post-publication verification failed for %s", root)
            report.update(outcome="unknown", corrected=False, checks=[dict(
                key="publication", status="unknown", detail="文件已经写入，未能完成回读或记录。请核对文件后再继续。",
            )])
        return report

    def _skill_guard(self, ticket):
        if ticket.routing.get("citation_trial") and not self.skills_enabled:
            raise ValueError("引文核验已关闭，已停止使用试用版本。")
        return valid_skill(self.history, self.project, ticket, self.verifier, int(self.clock()))

    def _citation_patch(self, ticket, spec, file, text, report=None):
        """Inspect only the current staged bytes. Inactive candidates cannot supply a patch."""
        with self._skill_guard(ticket) as binding:
            if not binding:
                return None
            evidence = self.verifier.evidence_text(spec, file, text)
            if not evidence:
                return None
            sources = evidence[1]
            reviews = citation_reviews(spec, text, sources)
            if report is not None:
                report["citation_reviews"] = reviews
                if binding.get("id"):
                    report["skill"] = dict(id=binding["id"], applied=False, failed=False)
                elif citation_gap(reviews) and not spec.get("citations") and all(
                        c["status"] == "passed" or c["key"] in binding["fields"] for c in report["first_checks"]):
                    normalized = re.sub(r"\s+", "", next(iter(sources.values())))
                    report["citation_gap"] = dict(
                        **binding, pattern=citation_pattern(spec, text, sources, reviews),
                        fingerprint=hashlib.sha256(normalized.encode()).hexdigest(),
                    )
            if binding.get("id") and citation_gap(reviews):
                return relocate_citation(spec, text, sources, binding["steps"])
        return None

    def _review_draft(self, ticket, goal, result, file, report):
        spec = self._current_spec(ticket)
        latest = self.history.list_turns(goal.session_id, 1)
        if not goal.allow_repair or not latest or latest[0].request_id != goal.inflight:
            raise ValueError("自动纠错已停止或本对话有新任务，已丢弃临时副本。")
        staged = result.file_readback
        initial = self.publisher.candidate(staged)
        if hashlib.sha256(initial.encode()).hexdigest() != file.digest:
            raise ValueError("临时副本与本次写入回执不一致。")
        checks = self.verifier.verify_text(spec, initial)
        report.update(checks=checks, first_checks=checks)
        citation = self._citation_patch(ticket, spec, file, initial, report)
        candidate = initial
        failed = verdict(checks) == "failed"
        if failed:
            start = time.monotonic()
            if not self.repairs_enabled or not (citation or repair_field(spec, initial, checks)):
                return
            if ticket.routing.get("semantic") and not result.prepared_repair:
                report["correction_eligible"] = True
                report["checks"] = [*checks, ticket.routing["semantic"]]
                return
            report["correction_eligible"] = True
            if result.prepared_repair:
                before_digest, candidate, start = result.prepared_repair()
                if before_digest != file.digest:
                    raise ValueError("待复核草稿已变更。")
            elif not self.history.reserve_publication(goal, ticket.acceptance_generation, report["root"], 1, ""):
                report["checks"] = [dict(key="publication", status="unknown", detail="纠错预算已用尽或计划已更新。")]
                return
            report["repair_count"] = 1
            # One deterministic alternative, zero model calls. Never repeat an unchanged strategy.
            if not result.prepared_repair:
                candidate = citation[0] if citation else self.verifier.repair(spec, file, checks, staged_text=initial)
            if not candidate or candidate == initial:
                return
            fields = []
            if citation:
                if candidate != citation[0]:
                    ticket.routing["citation_violation"] = True
                    raise ValueError("引文修订越出允许的行号范围，已停止交付。")
                fields = [citation[1]]
                report["skill"]["applied"] = True
            elif spec.get("enhanced") and spec.get("metric"):
                fields = repair_preview(spec, initial, checks, candidate)
                if not fields:
                    raise ValueError("修订超出已核实的字段范围，请核对原稿。")
            checks = self.verifier.verify_text(spec, candidate)
            if citation and any(c["key"] == "citation" and c["status"] == "failed" for c in checks):
                report["skill"]["failed"] = True
            prior_passed = {
                c["key"] for c in (report.get("first_checks") or ())
                if isinstance(c, dict) and c.get("status") == "passed" and c.get("key")
            }
            regressed_keys = [
                c["key"] for c in checks
                if c.get("key") in prior_passed and c.get("status") != "passed"
            ]
            if spec.get("contract"):
                contract_raw = spec["contract"]
                contract = (
                    contract_raw
                    if isinstance(contract_raw, VerificationContract)
                    else VerificationContract.from_dict(contract_raw)
                )
                sources_map = self.verifier._sources(spec) if hasattr(self.verifier, "_sources") else None
                ok_contract, _, contract_regressed = verify_non_regression_patch(
                    contract, initial, candidate, sources=sources_map,
                )
                if not ok_contract:
                    for key in contract_regressed:
                        if key not in regressed_keys:
                            regressed_keys.append(key)
            if regressed_keys:
                report["regression_blocked"] = regressed_keys
                report["checks"] = [
                    *checks,
                    {
                        "key": "non_regression",
                        "status": "failed",
                        "detail": f"修订稿导致原有通过项退化：{', '.join(regressed_keys)}",
                    },
                ]
                return
            if verdict(checks) == "passed":
                before, after = initial.splitlines(), candidate.splitlines()
                changed = [i for i, pair in enumerate(zip(before, after), 1) if pair[0] != pair[1]]
                report["patch"] = {"lines": changed, "before": file.digest, "after": hashlib.sha256(candidate.encode()).hexdigest()}
                if fields:
                    report["patch"]["fields"] = fields
            report["repair_ms"] = round((time.monotonic() - start) * 1000, 2)
            if report["repair_ms"] >= 120000 or verdict(checks) != "passed":
                return
        if verdict(checks) != "passed":
            return
        digest = hashlib.sha256(candidate.encode()).hexdigest()
        extra = advisory(ticket,digest)
        if ticket.routing.get("delivery",{}).get("contract",{}).get("mode")=="enforce":
            from human_agent.core.acceptance import diagram_checks,order_checks
            if spec["artifact"].endswith(".md"):
                extra.extend(diagram_checks(candidate))
                if rendering:=self.verifier.render(candidate):
                    extra.append(rendering)
            elif spec["artifact"].endswith(".csv"):
                from human_agent.contracts import VerifiedFile
                sample=self.verifier.evidence_text(spec,VerifiedFile(spec["artifact"],digest,()),candidate)
                if sample:
                    extra.extend(order_checks([*sample[1].values(),candidate]))
        if report.get("skill"):
            from human_agent.contracts import VerifiedFile
            with self._skill_guard(ticket):
                evidence = self.verifier.evidence_text(spec, VerifiedFile(spec["artifact"], digest, ()), candidate)
            reviews = citation_reviews(spec, candidate, evidence[1] if evidence else None)
            report["citation_recheck"] = reviews
            for review in reviews:
                if review["status"] != "passed":
                    extra.append(dict(key="citation_review", status=review["status"], detail=review["detail"]))
                    if citation and review["role"] == "citation" and review["status"] == "failed":
                        report["skill"]["failed"] = True
        report["checks"] = [*checks,*extra]
        if verdict(report["checks"])!="passed":
            return
        if not failed and not self.history.reserve_publication(goal, ticket.acceptance_generation, report["root"], 0, ""):
            raise ValueError("计划已更新或操作已记录，请核对后继续。")
        if any(not self.verifier.matches(s["path"], s["digest"]) for s in spec.get("sources", [])):
            raise ValueError("原文版本已变化，已停止交付。请刷新来源。")
        self._current_spec(ticket)
        if goal.budget:
            used = self.history.model_usage(self.project,goal.session_id,goal.goal_id)
            if ("seconds" in goal.budget and used["elapsed_ms"]>goal.budget["seconds"]*1000
                    or "tokens" in goal.budget and used["unknown"]
                    or "cents" in goal.budget and used["calls"] and (used["cost_micros"] is None
                        or used["cost_micros"]>goal.budget["cents"]*10000)):
                raise ValueError("模型用量未结清或时间超限，未发布临时副本。")
        if not self.history.confirm_publication(goal, ticket.acceptance_generation, report["root"], digest):
            raise ValueError("授权或对话已经变化，已停止交付。")
        with self._skill_guard(ticket):
            result.file_readback = self.publisher.publish(staged, candidate)
            report["published"] = True
        actual = result.file_readback()
        if not actual or actual.path!=spec["artifact"] or actual.digest!=digest:
            raise ValueError("发布后版本已变化。")
        report["checks"] = self.verifier.verify(spec, actual, result) + extra
