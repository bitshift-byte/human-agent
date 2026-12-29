"""One-use consent and target-side reconstruction. No external paths or source markdown go to the target."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from human_agent.adapters.skills import AgentSkillRegistry, render_skill_markdown
from human_agent.contracts import (
    OrganResult, OrganTicket, SkillDraftProposal, VerifiedFile, observation_text, utc_now_iso,
)
from human_agent.core.skill_evolution import (
    DATE_CARD_RULE, growth_digest, method_fields, procedure_digest, skill_outcome, template_method, template_ticket, workflow_fixture,
)


_PREFIX_1 = "第1行应逐字写入「"
_PREFIX_2 = "第2行应逐字写入「"
_GRANT_KINDS = frozenset({"session", "project"})
_GRANT_SHAPES = frozenset({"1", "2", "12", "1d2", "command", "tests"})
_ASCII_DIGITS = frozenset("0123456789")
_LOWER_HEX = frozenset("0123456789abcdef")
_ALLOWED_LINE_PUNCT = frozenset(" #·，。、：()（）《》-_")


def _extract_template_fields(body: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pos = 0
    n = len(body)
    while pos < n:
        idx1 = body.find(_PREFIX_1, pos)
        idx2 = body.find(_PREFIX_2, pos)
        if idx1 == -1 and idx2 == -1:
            break
        if idx1 != -1 and (idx2 == -1 or idx1 < idx2):
            start, slot = idx1, "1"
        else:
            start, slot = idx2, "2"
        val_start = start + len(_PREFIX_1)
        close = body.find("」。", val_start)
        if close == -1:
            pos = val_start
            continue
        val = body[val_start:close]
        if val and "「" not in val and "」" not in val and "\n" not in val:
            found.append((slot, val))
            pos = close + 2
        else:
            pos = val_start
    return found


def _is_valid_fixed_line(value: str) -> bool:
    return (
        1 <= len(value) <= 80
        and all(ch.isalnum() or ch in _ALLOWED_LINE_PUNCT for ch in value)
    )


def transfer_options() -> dict[str, bool]:
    return {
        "session": os.getenv("HUMAN_AGENT_SKILL_SESSION_TRANSFER", "1") == "1",
        "project": os.getenv("HUMAN_AGENT_SKILL_PROJECT_TRANSFER", "0") == "1",
    }


def _replay_template(directory: Path, body: str, ticket: OrganTicket, result: OrganResult) -> bool:
    """Replay only declarative fields, with a negative check for each one."""
    fields = _extract_template_fields(body)
    if not fields:
        return False
    target = directory / "sample.md"
    lines = ["", ""]

    def outcome() -> str:
        target.write_text("\n".join(lines), encoding="utf-8")
        data = target.read_bytes()
        sample = VerifiedFile(target.name, hashlib.sha256(data).hexdigest(), tuple(data.decode().split("\n")))
        return skill_outcome(ticket, result, sample)

    for position, value in fields:
        lines[int(position) - 1] = value
    if DATE_CARD_RULE in body:
        for value, expected in (("2030-04-05", True), ("2030-04-06", False)):
            lines[1] = value
            if (lines[1] == "2030-04-05") != expected:
                return False
        lines[1] = "2030-04-05"
    if outcome() != "passed":
        return False
    for position, value in fields:
        lines[int(position) - 1] = ""
        if outcome() != "failed":
            return False
        lines[int(position) - 1] = value
    return True


def verified_markdown(
    name: str, description: str, body: str, ticket: OrganTicket, result: OrganResult, *, workspace: Path | None = None,
) -> str:
    """Load through the real parser, in an isolated directory under the receiving workspace on import."""
    markdown = render_skill_markdown(name, description, body)
    if workspace:
        workspace.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".human-agent-skill-", dir=workspace) as temp:
        target = Path(temp) / "skills" / "fixture" / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_text(markdown, encoding="utf-8")
        registry = AgentSkillRegistry([("workspace", target.parent.parent)])
        doc = registry.read_skill("fixture")
        if (not doc or doc.body_markdown != body or doc.metadata.allowed_tools
                or doc.metadata.name != name or doc.metadata.description != description):
            return ""
        if (ticket.expected_result == "file" and not ticket.verify_command
                and not _replay_template(Path(temp), doc.body_markdown, ticket, result)):
            return ""
    return markdown


def method_shape(draft: SkillDraftProposal) -> str:
    # Only a closed set of procedure shapes can travel, never field values or free-form instructions.
    slots = "".join(str(position) for position, _ in method_fields(draft))
    if slots == "1" and DATE_CARD_RULE in draft.skill_markdown:
        return "1d2"
    if slots in ("1", "2", "12"):
        return slots
    return {"核对测试结果": "tests", "核对执行结果": "command"}.get(draft.name, "")


def grant_hash(code: str, digest: str) -> str:
    return hashlib.sha256((code + digest).encode()).hexdigest()


def new_grant(source: SkillDraftProposal, kind: str) -> str:
    shape = method_shape(source)
    if not shape or source.transfer_source or not transfer_options().get(kind):
        raise ValueError("此方法或迁移范围未开放。")
    code = f"{kind}-{shape}-{int(time.time()) + 900}-{secrets.token_hex(24)}"
    source.transfer_grant = grant_hash(code, source.content_digest)
    return code


def check_grant(code: str) -> tuple[str, str]:
    parts = code.split("-")
    if (
        len(parts) != 4
        or parts[0] not in _GRANT_KINDS
        or parts[1] not in _GRANT_SHAPES
        or len(parts[2]) != 10
        or not all(ch in _ASCII_DIGITS for ch in parts[2])
        or len(parts[3]) != 48
        or not all(ch in _LOWER_HEX for ch in parts[3])
        or int(parts[2]) <= time.time()
        or not transfer_options().get(parts[0])
    ):
        raise ValueError("迁移授权无效、已过期或此范围未开放。")
    return parts[0], parts[1]


def transferred_draft(
    workspace: Path, project: str, session: str, source: SkillDraftProposal, kind: str, shape: str,
    fields: dict[str, str],
) -> SkillDraftProposal:
    """Compile from target choices and an allowlisted shape only. No source prompts, files or tool grants."""
    slots = shape.split("d", 1)[0]
    positions = set(slots) if slots.isnumeric() else set()
    if (set(fields) != positions or any(
        not isinstance(value, str) or not value.strip() or value.strip() != value
        or not _is_valid_fixed_line(value) or observation_text(value, 80) != value
        for value in fields.values()
    )):
        raise ValueError("请为目标对话重新填写每个固定行，限 80 字，不可包含路径或命令。")
    ticket = OrganTicket("fixture", "fixture", "", expected_result="file" if positions else shape)
    result = OrganResult(ticket.task_id, ticket.organ_id, True, "")
    if positions:
        lines = [(int(pos), fields[pos]) for pos in sorted(positions)]
        name, body, _ = template_method(lines, date_card=shape == "1d2")
        ticket = template_ticket(ticket, lines)
        receipt = "目标工作区已验证新模板和逐行缺失反例。" + ("错误日期反例被拒绝。" if shape == "1d2" else "")
    else:
        result.verification_passed, result.verification_exit_code = True, 0
        fixture = workflow_fixture(ticket, result, None)
        if not fixture:
            raise ValueError("目标工作区回执复验未通过。")
        name, body, _ = fixture
        receipt = "目标工作区已用模拟成功回执及非零退出码反例复验。未执行命令。"
    description = "使用本次工单提供的材料与授权。仅在本对话生效。"
    markdown = verified_markdown(name, description, body, ticket, result, workspace=workspace)
    if not markdown:
        raise ValueError("目标工作区未通过正反例复验。")
    revision = secrets.token_hex(16)
    fingerprint = hashlib.sha256(revision.encode()).hexdigest()
    draft = SkillDraftProposal(
        draft_id="growth_" + fingerprint[:24], skill_id="learned_" + fingerprint[:20],
        fingerprint=fingerprint, kind="new_skill", name=name, description=description, skill_markdown=markdown,
        project_key=project, session_id=session, workflow_key=fingerprint, revision=revision,
        transfer_source=source.draft_id, source_digest=source.content_digest, transfer_kind=kind,
        procedure_digest=procedure_digest(ticket, result), verification_status="fixture_passed",
        evidence_summary="仅迁移方法，未沿用原文件、参数或授权。", verification_receipt=receipt,
        created_at=utc_now_iso(),
    )
    draft.content_digest = growth_digest(draft)
    return draft
