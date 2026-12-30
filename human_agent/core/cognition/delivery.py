"""One frozen contract per root. Facts, publication and learning have separate receipts."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import replace
from uuid import uuid4

from human_agent.contracts import LimbPlan, LimbStepSpec, OrganResult, OrganTicket
from human_agent.core.acceptance import (
    check,
    empty_test_run,
    source_group,
    test_evidence,
)
from human_agent.ports import AcceptancePort, CognitionJournal

from .global_growth import experience_rows, guidance, predict_delivery, reconcile_global, supported_links
from .reasoning import ExperienceLedger

logger = logging.getLogger(__name__)
_DOC_SUFFIXES = frozenset({"md", "csv", "txt", "tsv", "json", "htm", "html", "svg", "py", "yml", "yaml"})
_PLAIN_DOC_SUFFIXES = frozenset({"md", "csv", "txt", "tsv", "json"})
_TARGET_CLAUSE_TRANS = str.maketrans("。；，,;", "\n\n\n\n\n")
_OUTPUT_SENTENCE_TRANS = str.maketrans("。；", "\n\n")
_HEX_LOWER = frozenset("0123456789abcdef")


def _is_word_path_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_./-"


def _is_ascii_path_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_./-")


def _is_ascii_name_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_.-")


def _is_sha256_hex(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in _HEX_LOWER for ch in value)


class _ArtifactPathScanner:
    """Deterministic scanner for workspace artifact paths under data/artifacts/."""

    def __init__(self, *, suffixes: frozenset[str] = frozenset(), match_dirs: bool = False) -> None:
        self._suffixes = suffixes
        self._match_dirs = match_dirs

    def findall(self, text: str) -> list[str]:
        if not text:
            return []
        low = text.lower()
        prefix = "data/artifacts/"
        plen = len(prefix)
        n = len(text)
        found: list[str] = []
        pos = 0
        while True:
            idx = low.find(prefix, pos)
            if idx == -1:
                break
            if idx > 0 and _is_word_path_char(text[idx - 1]):
                pos = idx + 1
                continue
            end = idx + plen
            while end < n and _is_word_path_char(text[end]):
                end += 1
            candidate = text[idx:end]
            if self._match_dirs:
                if len(candidate) > plen and candidate.endswith("/"):
                    found.append(candidate)
            else:
                body = candidate[plen:]
                stem, dot, ext = body.rpartition(".")
                if dot == "." and stem and ext.lower() in self._suffixes:
                    found.append(candidate)
            pos = end if end > idx else idx + 1
        return found


DOCUMENT = _ArtifactPathScanner(suffixes=_DOC_SUFFIXES)
PLAIN_DOCUMENT = _ArtifactPathScanner(suffixes=_PLAIN_DOC_SUFFIXES)
DOCUMENT_DIR = _ArtifactPathScanner(match_dirs=True)


def _find_output_clause_start(sentence: str) -> int | None:
    low = sentence.lower()
    best: int | None = None
    for cue in ("保存", "输出", "写入", "写出", "存到"):
        idx = sentence.find(cue)
        if idx != -1 and (best is None or idx < best):
            best = idx
    # Match "生成" followed within 16 chars by 文件 / 报告 / 周报
    pos = 0
    while True:
        idx = sentence.find("生成", pos)
        if idx == -1:
            break
        window = sentence[idx + 2 : idx + 2 + 18]
        for target in ("文件", "报告", "周报"):
            t_idx = window.find(target)
            if 0 <= t_idx <= 16 and (best is None or idx < best):
                best = idx
                break
        pos = idx + 1
    # Match English "save to", "save as", "write to" with arbitrary whitespace
    for verb, preps in (("save", ("to", "as")), ("write", ("to",))):
        pos = 0
        while True:
            idx = low.find(verb, pos)
            if idx == -1:
                break
            after = idx + len(verb)
            if after < len(low) and low[after].isspace():
                k = after
                while k < len(low) and low[k].isspace():
                    k += 1
                if any(low.startswith(prep, k) for prep in preps):
                    if best is None or idx < best:
                        best = idx
                    break
            pos = idx + 1
    return best


def _extract_output_clauses(instruction: str) -> list[str]:
    clauses: list[str] = []
    for sentence in instruction.translate(_OUTPUT_SENTENCE_TRANS).splitlines():
        start = _find_output_clause_start(sentence)
        if start is not None:
            clauses.append(sentence[start:])
    return clauses


def _split_scope_paths(scope_paths: list[str] | tuple[str, ...]) -> tuple[list[str], list[str]]:
    files: list[str] = []
    dirs: list[str] = []
    for raw in scope_paths:
        entry = raw.strip().lstrip("/")
        if not entry:
            continue
        basename = entry.rsplit("/", 1)[-1]
        if entry.endswith("/") or "." not in basename:
            normalized = entry.rstrip("/") + "/"
            if normalized not in dirs:
                dirs.append(normalized)
        elif entry not in files:
            files.append(entry)
    return files, dirs


def _extract_instruction_targets(
    instruction: str, source_needed: str | None,
) -> tuple[list[str], list[str]]:
    if not instruction:
        return [], []
    source_text = source_needed or ""
    source_paths = set(DOCUMENT.findall(source_text))
    source_dirs = {d.rstrip("/") + "/" for d in DOCUMENT_DIR.findall(source_text)}
    output_clauses = _extract_output_clauses(instruction)
    files = list(
        dict.fromkeys(
            p
            for clause in output_clauses
            for p in DOCUMENT.findall(clause)
            if p not in source_paths
        )
    )
    if not files:
        files = list(
            dict.fromkeys(
                p for p in DOCUMENT.findall(instruction) if p not in source_paths
            )
        )
    dirs = list(
        dict.fromkeys(
            d.rstrip("/") + "/"
            for clause in output_clauses
            for d in DOCUMENT_DIR.findall(clause)
        )
    )
    if not dirs:
        dirs = list(
            dict.fromkeys(
                d.rstrip("/") + "/"
                for d in DOCUMENT_DIR.findall(instruction)
                if d.rstrip("/") + "/" not in source_dirs
            )
        )
    return files, dirs


def signature(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def unsupported(reason):
    return dict(outcome="unknown", checks=[check("publication", "unknown", reason)])


def _mentions_filename(clause: str, filename: str) -> bool:
    if not filename:
        return False
    flen = len(filename)
    n = len(clause)
    pos = 0
    while True:
        idx = clause.find(filename, pos)
        if idx == -1:
            return False
        end = idx + flen
        left_ok = idx == 0 or not _is_ascii_path_char(clause[idx - 1])
        right_ok = end == n or not _is_ascii_name_char(clause[end])
        if left_ok and right_ok:
            return True
        pos = idx + 1


def _target_instruction(text, path, paths):
    if len(paths) == 1:
        return text
    # Multiple outputs need a clause naming exactly one of them.
    names = {p: p.rsplit("/", 1)[-1] for p in paths}

    def mentions(clause, p):
        return p in clause or _mentions_filename(clause, names[p])

    return "\n".join(c for c in text.translate(_TARGET_CLAUSE_TRANS).splitlines()
                     if [p for p in paths if mentions(c, p)] == [path])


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

    def revise_topic(self, sid, topic, request):
        """A goal revision ends the scope of older predictions, including in-flight work."""
        if not sid or not topic or not self.learning or self.mode != "enforce":
            return
        if generation := self.db.session_generation(sid):
            with self.db.decision_scope(self.project, sid, generation):
                self.db.put_decision("delivery_revision", topic, dict(topic=topic, request=request))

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
        scope_files, scope_dirs = _split_scope_paths(ticket.scope_paths)
        instr_files, instr_dirs = (
            _extract_instruction_targets(ticket.instruction, ticket.source_needed)
            if kind == "file" and not docs
            else ([], [])
        )
        paths = (
            [
                path
                for step in plan.steps
                if step.expected_result == "file"
                for path in step.scope_paths
            ]
            if docs
            else scope_files
            or list(dict.fromkeys(DOCUMENT.findall(ticket.user_request)))
            or instr_files
        )
        if target := ticket.requirements.get("artifact"):
            paths = [target]
        target_dirs = (scope_dirs or instr_dirs) if (kind == "file" and not paths) else []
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
                    path
                    and all(_is_word_path_char(ch) for ch in path)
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
            target_dirs=target_dirs,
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
                if ticket.prior_attempts and (
                    ticket.prior_attempts[-1].get("id") != old["attempt"]
                    or ticket.prior_attempts[:-1] != old.get("prior_attempts", [])
                ):
                    raise ValueError("续做任务与上次交付记录不匹配。")
                contract = old["contract"]
            writer = (
                next(
                    (s.organ_id for s in plan.steps if s.expected_result == "file"),
                    ticket.organ_id,
                )
                if plan
                else ticket.organ_id
            )
            advice = {}
            if self.learning and self.mode == "enforce":
                try:
                    advice = guidance(self.db, kind, int(time.time()))
                except Exception:
                    logger.exception("Unable to load optional delivery guidance")
            hint = advice.get("hint", "")
            suffix = ""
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
            profile = [kind, writer, ticket.topic_id, sorted(contract["required"]),
                       sorted({p.rpartition(".")[-1].lower() for p in contract["targets"]})]
            if contract.get("rules"):
                profile.append(sorted(signature(entry["checks"]) for entry in contract["rules"].values()))
            row = dict(
                root=root,
                skill_id=advice.get("id", "") if applied else "",
                hint_suffix=suffix if applied else "",
                eligible=bool(advice) and (old is None or old.get("eligible") is True),
                topic=ticket.topic_id,
                revision=(self.db.decision_event("delivery_revision", ticket.topic_id) or {}).get("request"),
                grant=(self.db.decision_event("delivery_grant", "current") or {}).get("id"),
                concepts=list(ticket.activated_concepts[:3]),
                habits=[item.habit_id for item in ticket.context_pack.applied_habits if item.habit_id][:3]
                    if ticket.context_pack else [],
                profile=signature(profile),
                risk=advice.get("risk", "unknown"),
                attempt=ticket.task_id,
                nonce=uuid4().hex,
                generation=gen,
                contract=contract,
                round=ticket.followup_round,
                writer=writer,
                started=int(time.time()),
                group=source_group(sources),
                prior_attempts=ticket.prior_attempts,
                request=ticket.request_id,
            )
            if old:
                for key in ("profile", "group", "skill_id", "concepts", "habits", "started", "writer",
                            "topic", "revision", "grant"):
                    if key in old:
                        row[key] = old[key]
            try:
                if old and old.get("prediction") and row["eligible"]:
                    row["prediction"] = old["prediction"]
                else:
                    row["prediction"] = predict_delivery(self.db, row, int(time.time()))
            except Exception:
                logger.exception("Experience unavailable, dispatching without learned suggestions")
                row.update(eligible=False, prediction=dict(required=contract["required"], samples=0, guards={}))
            if row["skill_id"]:
                self.db.put_decision(
                    "global_use", root, dict(root=root, skill_id=row["skill_id"])
                )
            self.db.put_decision("delivery_pending", root, row)
        return replace(ticket, routing={**ticket.routing, "delivery": row})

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
            if contract.get("review") and contract.get("rules") and result.organ_id == "organ_cerebellum":
                checks.extend(result.bundle_checks)
            if (contract["kind"] == "code" and result.verification_passed is False
                    and result.verification_exit_code == 1
                    and test_evidence(ticket.verify_command, result.verification_message, failed=True)):
                checks.append(check("tests", "failed", "实际执行的测试有失败项。"))
            checks.append(
                check(
                    "execution",
                    "unknown" if result.needs_input else "failed",
                    result.one_line_summary[:300] or "执行未完成。",
                )
            )
        elif contract["kind"] == "file":
            from human_agent.contracts import VerifiedFile  # noqa: F401

            for path, digest in contract.get("inputs", {}).items():
                if not digest or not self.verifier.matches(path, digest):
                    checks.append(
                        check("source", "unknown", "缺少指定材料或版本已变化。")
                    )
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
            if targets:
                same = (
                    len(targets) == len(actual) == len(set(actual))
                    and set(verified) == set(actual)
                )
                for target in targets:
                    stem, _, suffix = target.rpartition(".")
                    if target not in logical and not (
                        result.repair_count and stem + "-v2." + suffix in logical
                    ):
                        same = False
            elif (
                not contract.get("review")
                and not ticket.requirements.get("artifact")
                and bool(actual)
                and len(actual) == len(set(actual))
                and set(verified) == set(actual)
            ):
                allowed_dirs = [
                    d.lstrip("/").rstrip("/") + "/"
                    for d in (contract.get("target_dirs") or ["data/artifacts/", "data/logs/"])
                    if d and d.strip("/")
                ]
                same = bool(allowed_dirs) and all(
                    ".." not in path.lstrip("/").split("/")
                    and any(path.lstrip("/").startswith(prefix) for prefix in allowed_dirs)
                    for path in logical
                )
            else:
                same = False
            if same:
                for path in actual:
                    f = verified[path]
                    if not _is_sha256_hex(f.digest) or not self.verifier.matches(path, f.digest):
                        same = False
                        break
                    manifest.append(dict(path=path, digest=f.digest))
            # A rejected, digest-verified draft is deliberately never published.
            rejected_draft = (
                ticket.stage_file and not actual and not verified and not prior.get("published")
                and prior.get("root") == row["root"] and prior.get("outcome") == "failed"
                and _is_sha256_hex(prior.get("staged_digest", ""))
                and any(c["status"] == "failed" and c["key"] in entry["checks"]
                        for entry in contract.get("rules", {}).values() for c in checks)
            )
            if not rejected_draft and (not same or not prior.get("artifact_digest")):
                if same:
                    pub_detail = "逐份回读与写入摘要一致。"
                elif not actual or set(verified) != set(actual):
                    pub_detail = "缺少可核验的文件写入回执。"
                else:
                    pub_detail = "缺少匹配的目标、版本或写入回执。"
                checks.append(
                    check(
                        "publication",
                        "passed" if same else "unknown",
                        pub_detail,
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
        if contract["kind"] == "file" and not contract.get("review"):
            if not any(c.get("layer") == "semantic" and c.get("severity") != "soft" and c.get("evidence") for c in checks):
                checks.append(check("semantic", "unknown", "缺少内容复核证据，请人工验收。"))
            reviewed = {f["path"]: f["digest"] for f in prior.get("manifest", ())}
            if reviewed and reviewed != {f["path"]: f["digest"] for f in manifest}:
                checks.append(check("version", "unknown", "复核过的产物与交付版本不同，请重新验收。"))
        if ticket.requirements and prior.get("outcome") != "passed":
            checks.append(check("review", "unknown", "原验收尚未通过。"))
        # Optional preferences must not overturn a verified user request.
        required = [c for c in checks if c.get("severity") != "soft"]
        status = (
            "failed"
            if any(c["status"] == "failed" for c in required)
            else "passed"
            if required and all(c["status"] == "passed" for c in required)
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
            settled["attempts"] = [*row.get("prior_attempts", []), ExperienceLedger.attempt(ticket, result)]
            settled["observed"] = ExperienceLedger.outcome(ticket, result, audit)
            self._settle(settled, audit, result.duration_ms)
        self.consume(sid, gen)
        return audit

    def _settle(self, row, audit, ms):
        root = row["root"]
        data = dict(row, audit=audit, duration_ms=ms, ended=int(time.time()))
        consent = self.db.decision_event("settings", "current") or {}
        data["settlement_grant"] = all(consent.get(k) is True for k in ("enabled", "global_learning"))
        data["experience"] = ExperienceLedger.summarize(row, audit, row.get("observed", "unknown"))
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
                    experience = data.get("experience", {})
                    consent = self.db.decision_event("settings", "current") or {}
                    allowed = all(
                        consent.get(k) is True for k in ("enabled", "global_learning")
                    )
                    grant = (self.db.decision_event("delivery_grant", "current") or {}).get("id")
                    topic = data.get("topic", "")
                    revision = (self.db.decision_event("delivery_revision", topic) or {}).get("request")
                    exclusions = [reason for reason, blocked in (
                        ("disabled_at_dispatch", not data.get("eligible")),
                        ("disabled_at_settlement", data.get("settlement_grant") is not True),
                        ("disabled_at_consumption", not allowed),
                        ("withdrawn", data.get("withdrawn")),
                        ("grant_changed", data.get("grant") != grant),
                        ("goal_revised", data.get("revision") != revision),
                        ("legacy", audit.get("legacy") or "experience" not in data),
                        ("unverified", experience.get("first_pass") is None),
                        ("no_source_group", not data["group"]),
                    ) if blocked]
                    self.db.put_decision(
                        "delivery_fact",
                        root,
                        dict(
                            root=root,
                            kind=data["contract"]["kind"],
                            skill_id=data.get("skill_id", ""),
                            ended=data["ended"],
                            eligible=not exclusions,
                            exclusions=exclusions,
                            experience=experience,
                            profile=data.get("profile", ""),
                            topic=topic, revision=revision, grant=grant,
                            group=data["group"],
                            writer=data["writer"],
                            duration_ms=experience.get("duration_ms", data["duration_ms"]),
                            outcome=audit["outcome"],
                            corrected=bool(experience.get("reworked") and audit["outcome"] == "passed"),
                            failed=experience.get("first_failed", []),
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

    def associations(self, sid, topic):
        """Session-only virtual edges. Recheck receipts after withdrawals or corrections."""
        if not sid or not topic or self.mode != "enforce" or not self.learning:
            return []
        try:
            generation = self.db.session_generation(sid)
            if not generation:
                return []
            with self.db.decision_scope(self.project, sid, generation):
                saved = self.db.decision_event("association", "current")
                if not saved or not (self.db.decision_event("settings", "current") or {}).get("training"):
                    return []
                links = [p for p in saved["pairs"] if p["topic"] == topic]
                if not links:
                    return []
                roots = {root for p in links for root in p["support"]}
                rows = [r for r in experience_rows(self.db, int(time.time())) if r["root"] in roots]
                active = {(p["concept"], p["habit"]): p["support"] for p in supported_links(self.db, rows)}
                return [dict(p, support=live) for p in links
                        if (live := active.get((p["concept"], p["habit"]))) and len(set(live) & set(p["support"])) >= 2]
        except Exception:
            logger.exception("Could not verify learned associations, using ordinary retrieval")
            return []
