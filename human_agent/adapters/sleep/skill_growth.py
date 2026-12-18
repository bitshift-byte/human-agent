"""Session-scoped skill review and post-adoption receipts alongside the sleep distiller."""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from human_agent.adapters.skills import scoped_skills
from human_agent.contracts import OrganResult, OrganTicket, ReflectionEvidence, SkillDraftProposal, VerifiedFile, utc_now_iso
from human_agent.core.skill_evolution import (
    DATE_CARD_RULE, growth_digest, growth_opportunity, match_skill, method_fields, permitted_skill, procedure_digest, skill_outcome,
    template_ticket, verified_artifact, workflow_fixture,
)
from human_agent.ports import SkillDraftStore

from .skill_transfer import (
    check_grant, grant_hash, method_shape, new_grant, transfer_options, transferred_draft, verified_markdown,
)

_LOG = logging.getLogger(__name__)


def is_growth(draft: SkillDraftProposal) -> bool:
    return bool(draft.session_id or draft.project_key or draft.draft_id.startswith("growth_"))


def _eligible(ticket: OrganTicket) -> bool:
    return bool(ticket.session_id and not (
        ticket.proactive or ticket.peer_id or ticket.limb_plan or ticket.plan_id
    ))


class VerifiedSkillGrowth:
    """Only this adapter can admit a scoped skill. Ordinary trace decisions never select these rows."""

    def __init__(self, workspace: Path, store: SkillDraftStore) -> None:
        self._root = workspace.resolve() / ".human-agent" / "skills"
        self._project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
        self._store = store
        self._lock = threading.RLock()
        self._loads: OrderedDict[tuple[str, str], dict[str, str]] = OrderedDict()

    def growth_drafts(self, session_id: str) -> list[SkillDraftProposal]:
        drafts = self._session_drafts(session_id)
        for draft in drafts:
            if draft.status not in {"pending", "approved"}:
                continue
            if not self._origin_enabled(draft):
                draft.disabled_reason = "来源已撤回、版本已变更或迁移已关闭，当前无法加载。"
            elif draft.status == "approved" and (not self._approved(draft) or not self._file_current(draft)):
                draft.disabled_reason = "已批准的版本无法核对，当前无法加载。"
        return drafts

    def _session_drafts(self, session_id: str) -> list[SkillDraftProposal]:
        return [d for d in self._store.list_drafts()
                if session_id and d.session_id == session_id and d.project_key == self._project]

    def close_session(self, session_id: str) -> None:
        with self._lock, self._store.transaction():
            drafts = self._session_drafts(session_id)
            self._store.forget_session_drafts(session_id)
            for draft in drafts:
                if draft.applied_path and draft.content_digest == growth_digest(draft):
                    self._remove_managed(draft)
            for key in list(self._loads):
                if key[0] == session_id:
                    del self._loads[key]

    def _path(self, draft: SkillDraftProposal) -> Path:
        if not draft.fingerprint or draft.skill_id != "learned_" + draft.fingerprint[:20] or not all(
            ch in "abcdef0123456789" for ch in draft.fingerprint
        ):
            raise ValueError("技能目录标识无效。")
        path = self._root / ".verified" / draft.skill_id / "SKILL.md"
        if any(part.is_symlink() for part in (self._root.parent, self._root, path.parent.parent, path.parent, path)):
            raise ValueError("技能目录包含符号链接，已停止操作。")
        return path

    @staticmethod
    def transfer_options() -> dict[str, bool]:
        return transfer_options()

    @staticmethod
    def _approved(draft: SkillDraftProposal) -> bool:
        return (draft.status == "approved" and draft.verification_status == "fixture_passed"
                and bool(draft.verification_receipt) and growth_digest(draft) == draft.content_digest)

    def _origin_enabled(self, draft: SkillDraftProposal) -> bool:
        if not draft.transfer_source:
            return True
        if not transfer_options().get(draft.transfer_kind):
            return False
        source = self._store.get_draft(draft.transfer_source)
        return bool(source and not source.transfer_source and source.content_digest == draft.source_digest
                    and self._approved(source) and self._valid_destination(source, draft.session_id, draft.transfer_kind)
                    and (draft.transfer_kind == "project" or self._file_current(source)))

    def _valid_destination(self, source: SkillDraftProposal, session: str, kind: str) -> bool:
        if not session or not source.project_key or not source.session_id:
            return False
        if kind == "session":
            return source.project_key == self._project and source.session_id != session
        return kind == "project" and source.project_key != self._project

    def _file_current(self, draft: SkillDraftProposal) -> bool:
        try:
            path = self._path(draft)
            return (draft.applied_path == str(path) and path.is_file()
                    and path.stat().st_size <= 128 * 1024 and path.read_bytes() == draft.skill_markdown.encode())
        except (OSError, ValueError):
            return False

    def issue_transfer(self, session_id: str, draft_id: str, digest: str, kind: str) -> str:
        with self._lock, self._store.transaction():
            source = next((d for d in self._session_drafts(session_id) if d.draft_id == draft_id), None)
            if not source:
                raise KeyError(draft_id)
            if source.content_digest != digest or not self._approved(source) or not self._file_current(source):
                raise ValueError("原方法已变更或停用，请刷新后重新核对。")
            code = new_grant(source, kind)
            self._store.upsert_draft(source)
            return code

    def redeem_transfer(self, session_id: str, code: str, fields: dict[str, str]) -> SkillDraftProposal:
        with self._lock, self._store.transaction():
            kind, shape = check_grant(code)
            source = next((d for d in self._store.list_drafts(status="approved")
                           if d.transfer_grant and d.transfer_grant == grant_hash(code, d.content_digest)), None)
            if (not source or source.transfer_source or not self._valid_destination(source, session_id, kind)
                    or not self._approved(source) or method_shape(source) != shape
                    or kind == "session" and not self._file_current(source)):
                raise ValueError("迁移授权无效、范围不符或已使用。")
            if self._root.parent.is_symlink() or self._root.is_symlink():
                raise ValueError("目标技能目录包含符号链接，已取消导入。")
            draft = transferred_draft(self._root, self._project, session_id, source, kind, shape, fields)
            # Consume before saving the pending proposal. On a disk failure a new grant is required.
            source.transfer_grant = ""
            self._store.upsert_draft(source)
            self._store.upsert_draft(draft)
            return draft

    def _available(self, ticket: OrganTicket) -> list[SkillDraftProposal]:
        return [draft for draft in self._session_drafts(ticket.session_id or "")
                if permitted_skill(ticket, draft.skill_id) and self._approved(draft)
                and self._origin_enabled(draft) and self._file_current(draft)]

    def prepare_ticket(self, ticket: OrganTicket) -> OrganTicket:
        rows = []
        if os.getenv("HUMAN_AGENT_SKILL_AUTO_MATCH", "1") != "1" or not _eligible(ticket):
            match = match_skill(replace(ticket, user_request="", instruction=""), [], self._project)
        else:
            rows = self._available(ticket) if ticket.expected_result in {"file", "command", "tests"} else []
            match = match_skill(ticket, rows, self._project)
        pinned = ticket.routing.get("skill_match", {})
        if (pinned.get("decision") == "unavailable" or pinned.get("selected")
                and (pinned["selected"] != match["selected"] or pinned.get("digest") != match["digest"])):
            match.update(decision="unavailable", selected="", digest="")
        title = ""
        if match["selected"] and not ticket.goal_step:
            draft = next(d for d in rows if d.skill_id == match["selected"])
            if DATE_CARD_RULE in draft.skill_markdown:
                title = dict(method_fields(draft)).get(1, "")
        return replace(ticket, method_card_title=title, routing={**ticket.routing, "skill_match": match})

    @contextmanager
    def task_scope(self, ticket: OrganTicket) -> Iterator[None]:
        session = ticket.session_id or ""
        match = ticket.routing.get("skill_match")
        selected = match.get("selected", "") if match else ""
        current = self._available(ticket) if _eligible(ticket) and (match is None or selected) else []
        if selected:
            live = match_skill(ticket, current, self._project)
            if (live["selected"] != selected or live["digest"] != match.get("digest")
                    or os.getenv("HUMAN_AGENT_SKILL_AUTO_MATCH", "1") != "1"):
                current = []
                match.update(decision="unavailable", selected="", digest="")
            else:
                current = [d for d in current if d.skill_id == selected and d.content_digest == match["digest"]]
        elif match is None and current:
            # Direct callers of the old tool API may manually load a matching method, never preload one.
            live = match_skill(ticket, current, self._project)
            if ticket.user_request or live["decision"] in {"override", "ambiguous", "transfer_required"}:
                current = [d for d in current if d.skill_id == live["selected"]]
        pins = {d.skill_id: d.content_digest for d in current if permitted_skill(ticket, d.skill_id)}
        versions = {d.skill_id: hashlib.sha256(d.skill_markdown.encode()).hexdigest()
                    for d in current if d.skill_id in pins}

        def still_enabled(skill_id: str) -> bool:
            return (permitted_skill(ticket, skill_id)
                    and (not match or os.getenv("HUMAN_AGENT_SKILL_AUTO_MATCH", "1") == "1")
                    and any(d.skill_id == skill_id and d.content_digest == pins.get(skill_id)
                            and self._approved(d) and self._origin_enabled(d) and self._file_current(d)
                            for d in self._session_drafts(session)))

        card = None
        spec = ticket.requirements
        if (ticket.method_card_title and spec.get("title") == ticket.method_card_title
                and spec.get("artifact") and len(spec.get("sources", [])) == 1):
            card = (spec["sources"][0]["path"], spec["artifact"], ticket.method_card_title)
        with scoped_skills(self._root, versions, still_enabled, auto_load=selected if selected in pins else "",
                           card=card) as loaded:
            try:
                yield
            finally:
                if match is not None:
                    match["loaded"] = sorted(loaded)
                if loaded:
                    with self._lock:
                        self._loads[session, ticket.task_id] = {key: pins[key] for key in loaded}
                        while len(self._loads) > 256:
                            self._loads.popitem(last=False)

    def observe_result(self, ticket: OrganTicket, result: OrganResult, facts: list[ReflectionEvidence]) -> None:
        if (not _eligible(ticket) or ticket.task_id != result.task_id or ticket.organ_id != result.organ_id):
            return
        session = ticket.session_id or ""
        with self._lock, self._store.transaction():
            loads = self._loads.pop((session, ticket.task_id), {})
            opportunity = growth_opportunity(ticket, facts, self._project)
            if not loads and not opportunity:
                return
            file = verified_artifact(ticket, result)
            if loads:
                self._measure(ticket, result, loads, file)
            if not opportunity:
                return
            workflow, roots = opportunity
            fingerprint = hashlib.sha256(repr((self._project, session, workflow)).encode()).hexdigest()
            if self._store.is_fingerprint_known(fingerprint):
                return
            skill_id = "learned_" + fingerprint[:20]
            # No commands, network, original paths, or full trace are admitted into this workspace.
            fixture = workflow_fixture(ticket, result, file)
            if not fixture:
                return
            name, body, receipt = fixture
            description = f"在当前对话中复用已核验的流程，{name}。仍需遵守本次工单的范围与审批。"
            markdown = verified_markdown(name, description, body, ticket, result)
            if not markdown:
                return
            draft = SkillDraftProposal(
                draft_id="growth_" + fingerprint[:24], fingerprint=fingerprint, kind="new_skill",
                skill_id=skill_id, name=name, description=description, skill_markdown=markdown,
                project_key=self._project, session_id=session, workflow_key=workflow, source_traces=roots,
                procedure_digest=procedure_digest(ticket, result),
                evidence_summary=f"同一流程已有 {len(roots)} 个独立任务通过验收。",
                verification_status="fixture_passed", verification_receipt="临时工作区加载通过。" + receipt,
                created_at=utc_now_iso(), revision=secrets.token_hex(16),
            )
            draft.content_digest = growth_digest(draft)
            self._store.upsert_draft(draft)

    def _measure(
        self, ticket: OrganTicket, result: OrganResult, loaded: dict[str, str], file: VerifiedFile | None,
    ) -> None:
        root = ticket.root_task_id or ticket.task_id
        match = ticket.routing.get("skill_match")
        for draft in self._session_drafts(ticket.session_id or ""):
            if (loaded.get(draft.skill_id) != draft.content_digest or not self._approved(draft)
                    or not self._origin_enabled(draft)):
                continue
            verdict = "unknown"
            fields = method_fields(draft)
            if match and match.get("selected") == draft.skill_id and fields:
                verdict = skill_outcome(template_ticket(ticket, fields), result, file)
                if (DATE_CARD_RULE in draft.skill_markdown and verdict == "passed"
                        and (result.acceptance_outcome != "passed" or ticket.requirements.get("date_line") != 2)):
                    verdict = "unknown"
            elif draft.procedure_digest == procedure_digest(ticket, result) or draft.transfer_source:
                verdict = skill_outcome(ticket, result, file)
            if match is not None:
                match["verdict"] = verdict
            if root in draft.usage:
                continue
            draft.usage[root] = verdict
            if list(draft.usage.values())[-2:] == ["failed", "failed"]:
                self._disable(draft, "连续两次加载后验收失败，已自动停用。")
            else:
                self._store.upsert_draft(draft)

    def _disable(self, draft: SkillDraftProposal, reason: str) -> None:
        draft.status, draft.disabled_at, draft.disabled_reason = "disabled", utc_now_iso(), reason
        # Revocation takes effect before cleanup. Never remove a file edited by the user.
        self._store.upsert_draft(draft)
        self._remove_managed(draft)

    def _remove_managed(self, draft: SkillDraftProposal) -> None:
        try:
            target = self._path(draft)
            if target.is_file() and target.read_bytes() == draft.skill_markdown.encode():
                target.unlink()
        except (OSError, ValueError):
            _LOG.warning("Disabled %s, could not remove managed file", draft.draft_id, exc_info=True)

    def review_growth(
        self, session_id: str, draft_id: str, digest: str, action: str,
    ) -> SkillDraftProposal:
        with self._lock, self._store.transaction():
            draft = next((d for d in self._session_drafts(session_id) if d.draft_id == draft_id), None)
            if not draft:
                raise KeyError(draft_id)
            if not digest or draft.content_digest != digest or growth_digest(draft) != digest:
                raise ValueError("草稿内容已变更，请刷新后重新核对。")
            if action == "disable" and draft.status == "approved":
                self._disable(draft, "已手动停用，后续任务不会再加载。")
                return draft
            if action not in {"approve", "reject"} or draft.status != "pending":
                raise ValueError("当前状态不允许此操作，请刷新。")
            if action == "approve":
                if not self._origin_enabled(draft):
                    raise ValueError("来源已撤回或迁移功能已关闭。")
                if draft.verification_status != "fixture_passed" or not draft.verification_receipt:
                    raise ValueError("缺少隔离验证回执，不能启用。")
                target = self._path(draft)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with NamedTemporaryFile(dir=target.parent) as output:
                        output.write(draft.skill_markdown.encode())
                        output.flush()
                        os.fsync(output.fileno())
                        os.link(output.name, target)
                except FileExistsError:
                    if target.read_bytes() != draft.skill_markdown.encode():
                        raise ValueError("存在不同内容的同名文件，已取消启用。") from None
                draft.applied_path = str(target)
            draft.status = "approved" if action == "approve" else "rejected"
            draft.decided_at = utc_now_iso()
            self._store.upsert_draft(draft)
            return draft
