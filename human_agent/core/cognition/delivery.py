"""One frozen contract per root. Facts, publication and learning have separate receipts."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import replace
from uuid import uuid4

from human_agent.contracts import LimbPlan, LimbStepSpec, OrganResult, OrganTicket
from human_agent.core.acceptance import (
    check,
    diagram_checks,
    empty_test_run,
    order_checks,
)
from human_agent.ports import AcceptancePort, CognitionJournal

from .global_growth import guidance, reconcile_global

logger = logging.getLogger(__name__)
DOCUMENT = re.compile(
    r"(?<![\w./-])data/artifacts/[\w./-]+\.(?:md|csv|txt|tsv|json)(?![\w./-])", re.I
)


def signature(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def unsupported(reason):
    return dict(outcome="unknown", checks=[check("publication", "unknown", reason)])


def as_document(ticket):
    """Use the existing read-only join for ordinary, explicitly named local documents."""
    if (
        ticket.limb_plan
        or ticket.expected_result != "file"
        or ticket.requirements
        or ticket.goal_step
        or ticket.organ_id not in {"organ_search_eyes", "organ_code_hands"}
        or ticket.read_only
        or ticket.routing.get("skill_match", {}).get("selected")
        or ticket.followup_round
        or ticket.restricted_tools
        or ticket.organ_config
        or ticket.verify_command
        or ticket.proactive
        or ticket.peer_id
        or ticket.plan_id
        or ticket.require_isolated_write
    ):
        return ticket
    outputs = list(dict.fromkeys(DOCUMENT.findall(ticket.user_request)))
    if len(outputs) != 1 or (ticket.scope_paths and ticket.scope_paths != outputs):
        return ticket
    writer = LimbStepSpec(
        "write",
        ticket.organ_id,
        ticket.instruction,
        scope_paths=outputs,
        expected_result="file",
        source_needed=ticket.source_needed,
    )
    reviewer = LimbStepSpec(
        "audit",
        ticket.organ_id,
        "只读复核交付物与获准材料。" + ticket.user_request[:1500],
        depends_on=["write"],
        expected_result="inspect",
        read_only=True,
        source_needed=ticket.source_needed,
    )
    plan = LimbPlan(
        ticket.task_id,
        ticket.user_request,
        [writer, reviewer],
        False,
        ticket.session_id,
        ticket.request_id,
        ticket.topic_id,
        context_pack=ticket.context_pack,
    )
    return replace(ticket, organ_id="organ_cerebellum", limb_plan=plan)


class GlobalDelivery:
    def __init__(
        self,
        db: CognitionJournal,
        project: str,
        verifier: AcceptancePort,
        *,
        mode="enforce",
        learning=True,
    ):
        self.db, self.project, self.verifier = db, project, verifier
        self.mode, self.learning = mode, learning

    def recommendation(self, sid, kind):
        if not sid or not self.learning or self.mode != "enforce":
            return ""
        with self.db.decision_scope(self.project, sid, self.db.session_generation(sid)):
            return guidance(self.db, kind, int(time.time())).get("recommended", "")

    def prepare(self, ticket: OrganTicket):
        if (
            self.mode == "off"
            or not ticket.session_id
            or ticket.proactive
            or ticket.peer_id
            or ticket.plan_id
            or ticket.peer_capability
            or ticket.expected_result
            not in {"file", "code_change", "engineering", "verify", "tests"}
        ):
            return ticket
        root = ticket.root_task_id or ticket.task_id
        sid = ticket.session_id
        gen = self.db.session_generation(sid)
        if not gen:
            raise ValueError("对话已变化，请刷新。")
        plan = ticket.limb_plan
        docs = bool(plan and plan.document_plan)
        kind = "file" if ticket.expected_result == "file" else "code"
        paths = (
            [
                path
                for step in plan.steps
                if step.expected_result == "file"
                for path in step.scope_paths
            ]
            if docs
            else ticket.scope_paths or DOCUMENT.findall(ticket.user_request)
        )
        if target := ticket.requirements.get("artifact"):
            paths = [target]
        sources = [
            s["digest"]
            for s in ticket.requirements.get("sources", [])
            if s.get("digest")
        ]
        pinned = {}
        if kind == "file":
            materials = [ticket.source_needed]
            if docs:
                materials.extend(s.source_needed for s in plan.steps)
            for path in dict.fromkeys(
                line for item in materials if item for line in item.splitlines()
            ):
                if (
                    re.fullmatch(r"[\w./-]+", path)
                    and "." in path
                    and path not in paths
                ):
                    pinned[path] = self.verifier.digest(path)
            sources.extend(digest for digest in pinned.values() if digest)
        contract = dict(
            inputs=pinned,
            kind=kind,
            goal=signature([ticket.user_request, ticket.requirements]),
            targets=paths,
            review=docs,
            mode=self.mode,
            version=1,
            required=list(ticket.requirements.get("required", []))
            + (
                ["path", "semantic"]
                if docs
                else ["path"]
                if kind == "file"
                else ["tests"]
            ),
        )
        with self.db.decision_scope(self.project, sid, gen):
            if self.db.decision_event("delivery_root", root):
                raise ValueError("该任务已结算，请刷新记录。")
            old = self.db.decision_event("delivery_pending", root)
            if old and (
                not ticket.followup_round or ticket.followup_round <= old["round"]
            ):
                raise ValueError("已有同一任务正在执行。")
            if old:
                contract = old["contract"]
            writer = (
                next(
                    (s.organ_id for s in plan.steps if s.expected_result == "file"),
                    ticket.organ_id,
                )
                if plan
                else ticket.organ_id
            )
            advice = (
                guidance(self.db, kind, int(time.time()))
                if self.learning and self.mode == "enforce"
                else {}
            )
            hint = advice.get("hint", "")
            applied = False
            if hint and not ticket.followup_round and not ticket.stage_file:
                suffix = "\n已核验经验提示（不改变权限或用户要求）" + hint
                if docs and all(
                    len(s.instruction + suffix) <= 4000 for s in plan.steps
                ):
                    plan = replace(
                        plan,
                        steps=[
                            replace(s, instruction=s.instruction + suffix)
                            if s.expected_result == "file"
                            else s
                            for s in plan.steps
                        ],
                    )
                    ticket = replace(ticket, limb_plan=plan)
                    applied = True
                elif (
                    not plan
                    and not ticket.goal_step
                    and writer in {"organ_code_hands", "organ_search_eyes"}
                ):
                    ticket = replace(ticket, instruction=ticket.instruction + suffix)
                    applied = True
            row = dict(
                root=root,
                skill_id=advice.get("id", "") if applied else "",
                eligible=bool(advice),
                risk=advice.get("risk", "unknown"),
                attempt=ticket.task_id,
                nonce=uuid4().hex,
                generation=gen,
                contract=contract,
                round=ticket.followup_round,
                writer=writer,
                started=int(time.time()),
                group=signature(sorted(sources)) if sources else "",
                request=ticket.request_id,
            )
            if row["skill_id"]:
                self.db.put_decision(
                    "global_use", root, dict(root=root, skill_id=row["skill_id"])
                )
            self.db.put_decision("delivery_pending", root, row)
        return replace(ticket, routing={**ticket.routing, "delivery": row})

    def check_rendering(self, ticket, result, publisher):
        """Run before final version checks. Never publish or mutate the task here."""
        if ticket.stage_file and publisher and result.file_readback:
            self.verifier.render(publisher.candidate(result.file_readback))
        elif not ticket.limb_plan:
            callbacks = result.document_readbacks or (
                (result.file_readback,) if result.file_readback else ()
            )
            for callback in callbacks:
                file = callback()
                if file and file.path.endswith(".md"):
                    sample = self.verifier.evidence_text(
                        {"artifact": file.path, "sources": []}, file
                    )
                    if sample:
                        self.verifier.render(sample[0])

    def _review(self, ticket, result, prior, row):
        contract = row["contract"]
        checks = list(prior.get("checks", []))
        manifest = []
        if (
            not result.success
            or result.exit_code != 0
            or result.needs_input
            or result.spinal_violation
            or result.merge_approved is False
            or result.approval_denied
            or result.baseline_approved is False
            or result.verification_passed is False
        ):
            checks.append(
                check(
                    "execution",
                    "unknown" if result.needs_input else "failed",
                    result.one_line_summary[:300] or "执行未完成。",
                )
            )
        elif contract["kind"] == "file":
            tables = []
            from human_agent.contracts import VerifiedFile

            for path, digest in contract.get("inputs", {}).items():
                if not digest or not self.verifier.matches(path, digest):
                    checks.append(
                        check("source", "unknown", "缺少指定材料或版本已变化。")
                    )
                elif path.endswith(".csv"):
                    sample = self.verifier.evidence_text(
                        {"artifact": path, "sources": []},
                        VerifiedFile(path, digest, ()),
                    )
                    if sample:
                        tables.append(sample[0])
            callbacks = result.document_readbacks or (
                (result.file_readback,) if result.file_readback else ()
            )
            files = [cb() for cb in callbacks]
            verified = {f.path: f for f in files if f}
            actual = list(result.artifact_paths)
            if (
                result.merge_approved is True
                and result.commit_sha
                and result.changed_files
                and set(result.changed_files) == set(verified)
            ):
                # The separately archived approval patch is not part of the deliverable.
                actual = [p for p in actual if p in verified]
            if (
                ticket.requirements
                and prior.get("outcome") == "passed"
                and prior.get("artifact_digest")
            ):
                actual = [p for p in actual if p in verified]
                # Old single-file providers supplied verified prefixes with opaque ids.
                # Preserve the goal verdict without creating a digest-backed release.
                if (
                    ticket.goal_step
                    and len(verified) == 1
                    and len(prior["artifact_digest"]) < 64
                    and prior["artifact_digest"] == next(iter(verified.values())).digest
                ):
                    return dict(prior, global_version=1, legacy=True, manifest=[])
            targets = contract["targets"]
            logical = [
                path.replace("app-artifacts/", "data/artifacts/", 1) for path in actual
            ]
            same = (
                bool(targets)
                and len(targets) == len(actual) == len(set(actual))
                and set(verified) == set(actual)
            )
            for target in targets:
                stem, _, suffix = target.rpartition(".")
                if target not in logical and not (
                    result.repair_count and stem + "-v2." + suffix in logical
                ):
                    same = False
            if same:
                for path in actual:
                    f = verified[path]
                    if not re.fullmatch(
                        "[0-9a-f]{64}", f.digest
                    ) or not self.verifier.matches(path, f.digest):
                        same = False
                        break
                    manifest.append(dict(path=path, digest=f.digest))
            if not same or not prior.get("artifact_digest"):
                checks.append(
                    check(
                        "publication",
                        "passed" if same else "unknown",
                        "逐份回读与写入摘要一致。"
                        if same
                        else "缺少匹配的目标、版本或写入回执。",
                    )
                )
            if contract["review"]:
                review = result.document_review
                passed = bool(
                    review
                    and review.verdict == "pass"
                    and not review.fix_paths
                    and review.summary.strip()
                )
                checks.append(
                    check(
                        "semantic",
                        "passed" if passed else "unknown",
                        "独立复核已通过。" if passed else "需独立复核当前版本。",
                    )
                )
                checks.extend(result.bundle_checks)
            elif same and not ticket.stage_file:
                for f in files:
                    if f.path.endswith((".csv", ".md")):
                        evidence = self.verifier.evidence_text(
                            {"artifact": f.path, "sources": []}, f
                        )
                        if not evidence:
                            checks.append(check("path", "unknown", "内容已变化。"))
                        elif f.path.endswith(".md"):
                            checks.extend(diagram_checks(evidence[0]))
                            if rendering := self.verifier.render(evidence[0]):
                                checks.append(rendering)
                        else:
                            tables.append(evidence[0])
                checks.extend(order_checks(tables))
        else:
            passed = (
                result.verification_passed is True
                and result.verification_exit_code in (None, 0)
                and not empty_test_run(result.verification_message)
            )
            checks.append(
                check(
                    "tests",
                    "passed" if passed else "unknown",
                    "验收命令已执行并通过。"
                    if passed
                    else "缺少有效的执行验证，请提供验收命令和测试结果。",
                )
            )
        if ticket.requirements and prior.get("outcome") != "passed":
            checks.append(check("review", "unknown", "原验收尚未通过。"))
        status = (
            "failed"
            if any(c["status"] == "failed" for c in checks)
            else "passed"
            if checks and all(c["status"] == "passed" for c in checks)
            else "unknown"
        )
        count = result.repair_count or prior.get("repair_count", 0)
        return dict(
            prior,
            root=row["root"],
            outcome=status,
            checks=checks,
            repair_count=count,
            first_checks=result.initial_checks or prior.get("first_checks", checks),
            corrected=bool(count and status == "passed"),
            manifest=manifest if status == "passed" else [],
            global_version=1,
        )

    def finish(self, ticket: OrganTicket, result: OrganResult, prior: dict):
        row = ticket.routing["delivery"]
        sid, gen, root = ticket.session_id, row["generation"], row["root"]
        audit = self._review(ticket, result, prior, row)
        with self.db.decision_scope(self.project, sid, gen):
            pending = self.db.decision_event("delivery_pending", root)
            if (
                pending != row
                or result.task_id != ticket.task_id
                or result.organ_id != ticket.organ_id
            ):
                previous = self.db.decision_event("delivery_root", root)
                if (
                    previous
                    and previous.get("nonce") == row["nonce"]
                    and previous["audit"] == audit
                ):
                    return audit
                return unsupported("任务版本已过期，请核对当前结果。")
            if audit["manifest"] and row["contract"]["mode"] == "enforce":
                self.db.publish_bundle(ticket.task_id, audit["manifest"])
            settled = dict(row)
            if not settled["group"]:
                settled["group"] = result.source_group or result.commit_sha or ""
            self._settle(settled, audit, result.duration_ms)
        self.consume(sid, gen)
        return audit

    def _settle(self, row, audit, ms):
        root = row["root"]
        data = dict(row, audit=audit, duration_ms=ms, ended=int(time.time()))
        self.db.put_decision("delivery_root", root, data)
        self.db.forget_decision("delivery_pending", root)
        if self.learning and row["contract"]["mode"] == "enforce":
            self.db.put_decision("delivery_outbox", root, dict(root=root))

    def consume(self, sid, gen):
        try:
            with self.db.decision_scope(self.project, sid, gen):
                for item in self.db.decision_events("delivery_outbox"):
                    root = item["root"]
                    data = self.db.decision_event("delivery_root", root)
                    audit = data["audit"]
                    consent = self.db.decision_event("settings", "current") or {}
                    allowed = all(
                        consent.get(k) is True for k in ("enabled", "global_learning")
                    )
                    self.db.put_decision(
                        "delivery_fact",
                        root,
                        dict(
                            root=root,
                            kind=data["contract"]["kind"],
                            skill_id=data.get("skill_id", ""),
                            ended=data["ended"],
                            eligible=bool(
                                allowed
                                and data.get("eligible")
                                and not audit.get("legacy")
                                and audit["outcome"] != "unknown"
                                and data["group"]
                            ),
                            group=data["group"],
                            writer=data["writer"],
                            duration_ms=data["duration_ms"],
                            outcome=audit["outcome"],
                            corrected=audit.get("corrected", False),
                            failed=[
                                c["key"]
                                for c in audit.get("first_checks", [])
                                if c["status"] == "failed"
                            ],
                        ),
                    )
                    self.db.forget_decision("delivery_outbox", root)
                if self.learning:
                    reconcile_global(self.db, int(time.time()))
        except Exception:
            logger.exception("Delivery learning pending; retry on recovery")

    def stop(self, ticket):
        row = ticket.routing["delivery"]
        try:
            with self.db.decision_scope(
                self.project, ticket.session_id, row["generation"]
            ):
                if self.db.decision_event("delivery_pending", row["root"]) == row:
                    self._settle(row, unsupported("已停止，未结算为成功。"), 0)
        except ValueError:
            logger.info("Obsolete delivery discarded")

    def recover(self):
        for sid, gen in self.db.delivery_sessions(self.project):
            with self.db.decision_scope(self.project, sid, gen):
                for row in self.db.decision_events("delivery_pending"):
                    self._settle(
                        row,
                        unsupported(
                            "中断前未取得完整回执，请确认已有结果，禁止重复操作。"
                        ),
                        0,
                    )
            self.consume(sid, gen)

    def view(self, sid):
        with self.db.decision_scope(self.project, sid, self.db.session_generation(sid)):
            return dict(roots=self.db.decision_events("delivery_root"))
