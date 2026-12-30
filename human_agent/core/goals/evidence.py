"""Bounded, evidence-based review helpers for confirmed goal steps."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
import hashlib
import logging
import time

from human_agent.contracts import LongTermGoal, OrganResult, OrganTicket, TaskContextPack
from human_agent.core.dynamic_organs import assignment_type
from human_agent.ports import AcceptancePort, ConversationStore, PublicationPort

from .advisory import advisory
from .methods import ReportMethods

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
_SOURCE_EXTS = frozenset({"md", "txt", "csv", "json", "yaml", "yml", "py"})


def _is_source_path_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_./-")


def _extract_source_paths(text: str) -> list[str]:
    paths: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if not _is_source_path_char(text[i]):
            i += 1
            continue
        j = i + 1
        while j < n and _is_source_path_char(text[j]):
            j += 1
        token = text[i:j]
        stem, dot, ext = token.rpartition(".")
        if dot == "." and stem and ext in _SOURCE_EXTS:
            paths.append(token)
        i = j
    return paths


def _find_currency_amounts(text: str) -> list[tuple[int, int, str, str]]:
    found: list[tuple[int, int, str, str]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if not ("0" <= ch <= "9"):
            i += 1
            continue
        if i > 0 and text[i - 1] in "0123456789.,":
            i += 1
            continue
        j = i + 1
        while j < n and "0" <= text[j] <= "9":
            j += 1
        if j + 1 < n and text[j] == "." and "0" <= text[j + 1] <= "9":
            j += 1
            while j < n and "0" <= text[j] <= "9":
                j += 1
        k = j
        while k < n and text[k].isspace():
            k += 1
        if text.startswith("万元", k):
            found.append((i, k + 2, text[i:j], "万元"))
            i = k + 2
        elif text.startswith("元", k):
            found.append((i, k + 1, text[i:j], "元"))
            i = k + 1
        else:
            i = j
    return found


def risk_profile(rows: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for item in rows:
        groups[item["key"]].append(item["status"])
    profile = []
    for key, values in groups.items():
        valid = [v for v in values[-32:] if v in {"failed", "passed"}]
        risk = (
            len(valid) >= 5
            and valid[-5:].count("failed") >= 2
            and valid[-3:] != ["passed"] * 3
        )
        profile.append({
            "key": key,
            "samples": len(valid),
            "passed": valid.count("passed"),
            "risk": risk,
            "unknown": len(valid) < 5,
            "hint": _HINTS.get(key, "请按要求复核本次交付。") if risk else "",
        })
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
    return bool(spec.get("repairable"))


def _read_utf8(verifier: AcceptancePort, path: str) -> str | None:
    data = verifier.read_bytes(path)
    if data is None or b"\0" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        return None


class DeliveryReview:
    """Thin objective review coordinator for durable multi-step goals."""

    def __init__(
        self,
        history: ConversationStore,
        project: str,
        verifier: AcceptancePort,
        publisher: PublicationPort,
        *,
        repairs_enabled: bool,
        disabled=(),
        clock=time.time,
        skills_enabled: bool = True,
    ) -> None:
        self.skills_enabled = skills_enabled
        self.clock = clock
        self.disabled = set(disabled)
        self.methods = None if "methods" in disabled else ReportMethods(history, project)
        self.history, self.project = history, project
        self.verifier, self.publisher = verifier, publisher
        self.repairs_enabled = repairs_enabled

    def has_pinned_material(self, request: str) -> bool:
        """An approved reusable template still needs an actual material in this workspace."""
        paths = list(dict.fromkeys(_extract_source_paths(request)))
        return len(paths) == 2 and bool(self.verifier.digest(paths[0]))

    def freeze(self, step, approved: str, producers=()) -> dict:
        allowed = set(_extract_source_paths(approved)) | set(producers)
        sources: list[dict[str, str]] = []
        for path in dict.fromkeys(_extract_source_paths(f"{step.instruction}\n{step.acceptance}")):
            if path == step.artifact:
                continue
            if path in allowed:
                digest = "" if path in producers else self.verifier.digest(path)
                sources.append({"path": path, "digest": digest})
        kind = "document" if step.artifact else "inspect"
        spec: dict = {
            "version": 2,
            "kind": kind,
            "artifact": step.artifact or "",
            "contains": step.contains or "",
            "sources": sources,
            "required": ["path" if step.artifact else "execution", "semantic"],
            "repairable": bool(sources and step.artifact and step.artifact.lower().endswith((".md", ".txt", ".csv"))),
        }
        if repairable(spec):
            self.publisher.pin(spec)
        return spec

    def prepare(self, ticket: OrganTicket, goal: LongTermGoal | None) -> OrganTicket:
        if (
            not ticket.session_id
            or ticket.peer_id
            or ticket.proactive
            or ticket.peer_capability
            or ((ticket.plan_id or ticket.limb_plan) and not goal)
        ):
            return ticket
        spec: dict = {}
        if goal and goal.current:
            spec = goal.current.requirements
        elif ticket.followup_round and ticket.requirements:
            spec = ticket.requirements
        if not spec:
            return ticket
        generation = self.history.session_generation(ticket.session_id)
        if not generation:
            return ticket
        staging = bool(
            goal
            and goal.allow_repair
            and repairable(spec)
            and self.repairs_enabled
            and not ticket.read_only
        )
        ticket = replace(
            ticket,
            requirements=spec,
            acceptance_generation=generation,
            stage_file=staging,
        )
        rows = self.history.acceptance_history(self.project, ticket.organ_id, _group(ticket))
        profile = [row for row in risk_profile(rows) if row["key"] in spec.get("required", ())]
        hints = [row["hint"] for row in profile if row["risk"]]
        if hints:
            pack = ticket.context_pack or TaskContextPack()
            ticket = replace(
                ticket,
                context_pack=replace(
                    pack,
                    recent_context="本次需重点核对（不改变用户要求）" + "".join(hints[:3]) + "\n" + pack.recent_context,
                ),
            )
        return replace(ticket, routing={**ticket.routing, "risk_profile": profile})

    @staticmethod
    def _unit_signature(lines):
        text = "\n".join(lines)
        matches = _find_currency_amounts(text)
        if len(matches) != 1:
            return {}
        start, end, amount_str, unit = matches[0]
        normalized = Decimal(amount_str) * (10000 if unit == "万元" else 1)
        content = text[:start] + str(normalized.normalize()) + "元" + text[end:]
        return dict(unit=unit, shape=hashlib.sha256(content.encode()).hexdigest())

    def compare_edit(self, audit):
        path = audit["artifact"]
        digest = self.verifier.digest(path)
        text = _read_utf8(self.verifier, path)
        old = audit.get("representation", {})
        new = self._unit_signature(text.splitlines()) if text is not None else {}
        if (
            not old
            or not new
            or old["shape"] != new["shape"]
            or old["unit"] == new["unit"]
            or digest == audit["artifact_digest"]
        ):
            raise ValueError("仅比较同一报告中单个金额的等值单位修改，请检查数值或其他改动。")
        return dict(unit=new["unit"], edited=digest)

    @staticmethod
    def can_deliver(result: OrganResult) -> bool:
        return (
            result.success
            and not result.needs_input
            and not result.spinal_violation
            and not result.approval_denied
            and result.baseline_approved is not False
            and result.merge_approved is not False
            and result.exit_code == 0
            and result.verification_passed is not False
            and result.verification_exit_code in (None, 0)
        )

    def assess(self, ticket: OrganTicket, result: OrganResult, goal: LongTermGoal | None,
               *, semantic: dict | None = None) -> dict:
        if not self.can_deliver(result):
            raise ValueError("本次执行未成功、审批被拒或需要补充材料，不能发布。")
        spec = ticket.requirements
        root = ticket.root_task_id or ticket.task_id
        report: dict = dict(
            root=root,
            outcome="unknown",
            checks=[],
            first_failed=False,
            correction_eligible=False,
            corrected=False,
            repair_count=0,
            repair_tokens=0,
            version=spec.get("version", 1),
        )
        file = result.file_readback() if result.file_readback else None
        target = spec.get("artifact", "")
        if (
            result.task_id != ticket.task_id
            or result.organ_id != ticket.organ_id
            or (ticket.goal_step and (not goal or not goal.current or goal.current.requirements != spec))
            or self.history.session_generation(ticket.session_id or "") != ticket.acceptance_generation
        ):
            raise ValueError("任务、计划或会话已更改，停止验收。")
        report["task_type"] = _group(ticket)
        if goal and goal.current:
            report.update(step_key=goal.current.step_key, attempts=goal.current.attempts)
        try:
            checks: list[dict] = []
            for src in spec.get("sources", ()):
                path = src.get("path", "")
                digest = src.get("digest", "")
                if path and digest and not self.verifier.matches(path, digest):
                    checks.append(dict(key="source", status="failed", detail=f"输入材料 {path} 已变化。"))
            if ticket.stage_file and goal and semantic:
                semantic = dict(semantic)
                candidate = semantic.pop("candidate", None)
                first = semantic.pop("first", None)
                if first:
                    report.update(first_checks=[first], first_failed=True, correction_eligible=True, repair_count=1)
                if file:
                    report["staged_digest"] = file.digest
                if (not checks and candidate and goal.allow_repair and goal.semantic_review
                        and file and file.path == target and semantic.get("status") == "passed"
                        and semantic.get("digest") == hashlib.sha256(candidate.encode()).hexdigest()
                        and all(s.get("digest") for s in spec.get("sources", ()))):
                    if not first and not self.history.reserve_publication(
                        goal, ticket.acceptance_generation, root, 0, "",
                    ):
                        raise ValueError("交付任务已改变或重复，未发布。")
                    if not self.history.confirm_publication(goal, ticket.acceptance_generation, root, semantic["digest"]):
                        raise ValueError("计划已改变，未发布临时副本。")
                    result.file_readback = self.publisher.publish(result.file_readback, candidate)
                    report["published"] = True
                    file = result.file_readback()
                    if not file or file.digest != semantic["digest"] or result.file_readback() != file:
                        raise ValueError("交付版本已变化。")
                    report["corrected"] = bool(first)
                    checks.append(dict(key="publication", status="passed", detail="已发布经复核的版本。"))
                else:
                    checks.append(dict(key="publication", status="unknown", detail="临时副本未通过复核或已停止，未发布。"))
            if ticket.stage_file and not report.get("published"):
                checks.append(dict(key="path", status="unknown", detail="临时稿未发布。"))
            elif target:
                if not file or not file.digest or file.path != target or result.artifact_paths != [target]:
                    checks.append(dict(key="path", status="failed", detail="未取得本次指定产物的有效回执。"))
                elif not self.verifier.matches(target, file.digest):
                    checks.append(dict(key="path", status="failed", detail="无法回读同一版本的产物，请核对文件。"))
                else:
                    checks.append(dict(key="path", status="passed", detail="指定产物与写入回执一致。"))
            else:
                ok = self.can_deliver(result)
                checks.append(dict(
                    key="execution",
                    status="passed" if ok else "failed",
                    detail="步骤已执行完成。" if ok else (result.one_line_summary[:200] or "执行未通过。"),
                ))
            digest = file.digest if target and file else hashlib.sha256((result.deliverable_text or "").encode()).hexdigest()
            if ticket.stage_file and not report.get("published") and semantic and semantic.get("status") == "failed":
                checks.insert(0, semantic)
            else:
                checks.append(advisory(semantic, digest))
            report["checks"] = checks
            report["outcome"] = verdict(report["checks"])
            report["first_failed"] = report["first_failed"] or report["outcome"] == "failed"
            if report["outcome"] != "failed" and file and target and any(c["key"] == "path" and c["status"] == "passed" for c in checks):
                report["artifact_digest"] = file.digest
            if not self.history.settle_acceptance(self.project, ticket.acceptance_generation, ticket, _group(ticket), report):
                raise ValueError("已有验收记录或会话已失效，停止重复结算。")
        except Exception:
            if not report.get("published"):
                raise
            logging.getLogger(__name__).exception("Post-publication verification failed for %s", root)
            report.update(
                outcome="unknown",
                corrected=False,
                checks=[dict(key="publication", status="unknown", detail="文件已经写入，未能完成回读或记录。请核对文件后再继续。")],
            )
        return report

    def check(self, ticket: OrganTicket, result: OrganResult, *, superseded: bool = False) -> str:
        if superseded:
            return "superseded"
        if not result.success or result.needs_input or result.spinal_violation or result.approval_denied:
            return "failed"
        return "review"
