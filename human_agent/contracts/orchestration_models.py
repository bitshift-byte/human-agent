"""Worktree and handoff data shared by the coordinator and CLI adapters."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
from pathlib import PurePosixPath

from .graph_models import utc_now_iso


@dataclass(frozen=True, slots=True)
class WorktreeSpec:
    worktree_id: str
    branch_name: str
    worktree_path: str
    base_ref: str
    read_only: bool = False
    target_ref: str = ""
    target_commit: str = ""


@dataclass(slots=True)
class HandoffPacket:
    from_step_id: str
    from_organ_id: str
    branch_name: str | None
    commit_sha: str | None
    one_line_summary: str
    changed_files: list[str] = field(default_factory=list)
    artifact_paths: list[str] = field(default_factory=list)
    verification_passed: bool | None = None
    failure_summary: str = ""


def scope_contains(scope: str, path: str) -> bool:
    parent, child = PurePosixPath(scope), PurePosixPath(path)
    return (
        not parent.is_absolute() and not child.is_absolute() and ".." not in parent.parts and ".." not in child.parts
        and child.is_relative_to(parent)
    )


@dataclass(slots=True)
class LimbStepSpec:
    step_id: str
    organ_id: str
    instruction: str
    depends_on: list[str] = field(default_factory=list)
    scope_paths: list[str] = field(default_factory=list)
    expected_result: str = "code_change"
    verify_command: str | None = None
    on_failure_retry_step: str | None = None
    max_retries: int = 1
    read_only: bool = False
    source_needed: str | None = None


@dataclass(slots=True)
class HabitContextItem:
    title: str
    summary: str
    doc_path: str | None = None
    habit_id: str = ""


@dataclass(slots=True)
class TaskContextPack:
    user_request: str = ""
    topic_goal: str = ""
    applied_habits: list[HabitContextItem] = field(default_factory=list)
    recent_artifacts: list[str] = field(default_factory=list)
    recent_context: str = ""
    intuition_prompt: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, object] | None) -> TaskContextPack | None:
        if not isinstance(raw, dict):
            return None
        habits = [
            HabitContextItem(
                title=str(item.get("title", "")),
                summary=str(item.get("summary", "")),
                doc_path=str(item["doc_path"]) if item.get("doc_path") else None,
                habit_id=str(item.get("habit_id") or ""),
            )
            for item in raw.get("applied_habits", ())
            if isinstance(item, dict) and item.get("summary")
        ]
        artifacts = [str(p) for p in raw.get("recent_artifacts", ()) if isinstance(p, str) and p]
        pack = cls(
            user_request=str(raw.get("user_request", "")),
            topic_goal=str(raw.get("topic_goal", "")),
            applied_habits=habits,
            recent_artifacts=artifacts,
            recent_context=str(raw.get("recent_context", "")),
            intuition_prompt=str(raw.get("intuition_prompt", "")),
        )
        return None if pack.is_empty() else pack

    def is_empty(self) -> bool:
        return not (
            self.user_request.strip()
            or self.topic_goal.strip()
            or self.applied_habits
            or self.recent_artifacts
            or self.recent_context.strip()
            or self.intuition_prompt.strip()
        )

    def render(self, instruction: str = "") -> str:
        norm_inst = " ".join(instruction.split())
        parts: list[str] = []
        req = self.user_request.strip()
        if req and " ".join(req.split()) != norm_inst:
            parts.append(f"用户原话：{req[:300]}")
        goal = self.topic_goal.strip()
        if goal and " ".join(goal.split()) not in {norm_inst, " ".join(req.split())}:
            parts.append(f"当前事项：{goal[:160]}")
        if self.applied_habits:
            habit_lines = []
            for h in self.applied_habits[:3]:
                doc = f"（参考文件：{h.doc_path}）" if h.doc_path else ""
                habit_lines.append(f"- {h.title}：{h.summary}{doc}")
            parts.append("适用偏好与规范：\n" + "\n".join(habit_lines))
        intuition = self.intuition_prompt.strip()
        if intuition:
            parts.append(intuition[:600])
        if self.recent_artifacts:
            parts.append("本话题近期关联文件：" + "、".join(self.recent_artifacts[:5]))
        ctx = self.recent_context.strip()
        if ctx:
            parts.append("近期相关上下文：\n" + ctx[:450])
        if not parts:
            return ""
        body = "\n".join(parts)[:1200]
        return "参考背景（仅供理解上下文；操作权限、文件范围与交付要求以工单为准）\n" + body


@dataclass(slots=True)
class LimbPlan:
    plan_id: str
    user_request: str
    steps: list[LimbStepSpec]
    require_merge_approval: bool = True
    session_id: str | None = None
    request_id: str | None = None
    topic_id: str = ""
    verify_command: str | None = None
    context_pack: TaskContextPack | None = None
    trace_id: str = ""
    parent_span_id: str = ""

    @property
    def document_plan(self) -> bool:
        return any(step.expected_result == "file" for step in self.steps)


@dataclass(slots=True)
class LimbStatusRecord:
    plan_id: str
    step_id: str
    organ_id: str
    status: str
    worktree_path: str | None = None
    branch_name: str | None = None
    scope_paths: list[str] = field(default_factory=list)
    milestone_note: str = ""
    updated_at: str = field(default_factory=utc_now_iso)
    attempt: int = 0
    detail: str = ""
    artifact_paths: list[str] = field(default_factory=list)


@dataclass(slots=True)
class BoardNoteRecord:
    seq: int
    plan_id: str
    organ_id: str
    note: str
    created_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "plan_id": self.plan_id,
            "organ_id": self.organ_id,
            "note": self.note,
            "created_at": self.created_at,
        }


@dataclass(slots=True)
class PlanBoardSummary:
    plan_id: str
    status: str
    user_request: str
    session_id: str | None
    request_id: str | None
    step_count: int
    completed_count: int
    running_count: int
    note_count: int
    board_bytes: int
    updated_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan_id,
            "status": self.status,
            "user_request": self.user_request,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "step_count": self.step_count,
            "completed_count": self.completed_count,
            "running_count": self.running_count,
            "note_count": self.note_count,
            "board_bytes": self.board_bytes,
            "updated_at": self.updated_at,
        }


@dataclass(slots=True)
class PlanBoardSnapshot:
    plan_id: str
    status: str
    updated_at: str
    user_request: str
    session_id: str | None
    request_id: str | None
    require_merge_approval: bool
    verify_command: str | None
    step_specs: list[LimbStepSpec]
    steps: list[LimbStatusRecord]
    notes: list[BoardNoteRecord]
    board_path: str
    board_markdown: str
    board_bytes: int
    board_in_sync: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan_id,
            "status": self.status,
            "updated_at": self.updated_at,
            "user_request": self.user_request,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "require_merge_approval": self.require_merge_approval,
            "verify_command": self.verify_command,
            "step_specs": [
                {
                    "step_id": s.step_id,
                    "organ_id": s.organ_id,
                    "organ_name": PLAN_ORGAN_LABELS.get(s.organ_id, s.organ_id),
                    "instruction": s.instruction,
                    "depends_on": list(s.depends_on),
                    "scope_paths": list(s.scope_paths),
                    "expected_result": s.expected_result,
                    "verify_command": s.verify_command,
                    "on_failure_retry_step": s.on_failure_retry_step,
                    "max_retries": s.max_retries,
                    "read_only": s.read_only,
                    "source_needed": s.source_needed,
                }
                for s in self.step_specs
            ],
            "steps": [
                {
                    "plan_id": r.plan_id,
                    "step_id": r.step_id,
                    "organ_id": r.organ_id,
                    "organ_name": PLAN_ORGAN_LABELS.get(r.organ_id, r.organ_id),
                    "status": r.status,
                    "worktree_path": r.worktree_path,
                    "branch_name": r.branch_name,
                    "scope_paths": list(r.scope_paths),
                    "milestone_note": r.milestone_note,
                    "updated_at": r.updated_at,
                    "attempt": r.attempt,
                    "detail": r.detail,
                    "artifact_paths": list(r.artifact_paths),
                }
                for r in self.steps
            ],
            "notes": [n.to_dict() for n in self.notes],
            "board_path": self.board_path,
            "board_markdown": self.board_markdown,
            "board_bytes": self.board_bytes,
            "board_in_sync": self.board_in_sync,
        }


_STEP_ID_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_STEP_ID_REST = _STEP_ID_FIRST | frozenset("0123456789_-")


def _is_valid_step_id(step_id: str) -> bool:
    return 1 <= len(step_id) <= 40 and step_id[0] in _STEP_ID_FIRST and all(ch in _STEP_ID_REST for ch in step_id[1:])


def validate_limb_steps(
    steps: list[LimbStepSpec], organ_ids: Collection[str], *,
    verify_command: str | None = None, protected_project: bool = False,
) -> dict[str, set[str]]:
    if not 1 <= len(steps) <= 12:
        raise ValueError("编排需要 1 至 12 个步骤。")
    by_id = {step.step_id: step for step in steps}
    if len(by_id) != len(steps):
        raise ValueError("编排步骤名必须唯一。")
    documents = any(s.expected_result == "file" for s in steps)
    if documents and verify_command:
        raise ValueError("文档交付请用 inspect 复核，不运行编排级验收命令。")
    outputs: set[str] = set()
    for step in steps:
        if not _is_valid_step_id(step.step_id) or step.organ_id not in organ_ids:
            raise ValueError("步骤名无效或专员不可用。")
        if not step.instruction.strip() or len(step.instruction) > 4000:
            raise ValueError("每一步需要长度合理的工单。")
        if step.expected_result not in {"inspect", "file", "code_change", "verify"}:
            raise ValueError("步骤验收类型无效。")
        if step.read_only and step.expected_result in {"code_change", "file"}:
            raise ValueError("写步骤不能声明只读。")
        if step.expected_result == "verify" and not (step.verify_command or "").strip():
            raise ValueError("verify 需要实际命令。阅读材料或独立复核请用 inspect，不填命令和回打步骤。")
        if protected_project and step.expected_result == "code_change":
            raise ValueError("运行中的应用禁止改源码。报告或表格请用 file，代码修改需要独立项目。")
        if documents and (step.expected_result not in {"inspect", "file"} or step.verify_command
                          or step.organ_id not in {"organ_search_eyes", "organ_code_hands"}):
            raise ValueError("文档编排仅支持内置检索或代码专员的 inspect 和 file 步骤，不能混入代码或命令。")
        if step.expected_result == "file":
            if not step.scope_paths:
                raise ValueError("file 的 scope_paths 需要列出 data/artifacts/ 下的完整输出文件名。")
            for path in step.scope_paths:
                target = PurePosixPath(path)
                if (not path.startswith("data/artifacts/") or target.as_posix() != path
                        or any(part.startswith(".") for part in target.parts)
                        or target.suffix.lower() not in {".md", ".csv", ".txt", ".json", ".tsv"}):
                    raise ValueError("文档只可交付 data/artifacts/ 下的 .md、.csv、.txt、.json 或 .tsv 文件。")
                if path.casefold() in outputs:
                    raise ValueError("每份文档只安排一个写步骤，复核请用 inspect。")
                outputs.add(path.casefold())
        if not set(step.depends_on) <= by_id.keys():
            raise ValueError("步骤引用了不存在的依赖。")
        if any(not p or "\\" in p or PurePosixPath(p).is_absolute() or ".." in PurePosixPath(p).parts
               or any(ord(ch) < 32 for ch in p) for p in step.scope_paths):
            raise ValueError("负责范围必须是有效的仓库相对路径。")
        if not 0 <= step.max_retries <= 3:
            raise ValueError("每个验证步骤可回打 0 至 3 次。")
    try:
        order = tuple(TopologicalSorter({step.step_id: step.depends_on for step in steps}).static_order())
    except CycleError as exc:
        raise ValueError("编排依赖存在环。") from exc
    ancestors: dict[str, set[str]] = {}
    for step_id in order:
        step = by_id[step_id]
        ancestors[step_id] = set(step.depends_on).union(*(ancestors[parent] for parent in step.depends_on))
        target = step.on_failure_retry_step
        if target and (step.expected_result != "verify" or target not in ancestors[step_id]
                       or by_id[target].expected_result != "code_change"):
            raise ValueError("失败回打必须从验收步骤指向上游写步骤。")
    writers = [step for step in steps if step.expected_result == "code_change"]
    for first, second in combinations(writers, 2):
        if first.step_id in ancestors[second.step_id] or second.step_id in ancestors[first.step_id]:
            continue
        if not first.scope_paths or not second.scope_paths:
            raise ValueError("并行写步骤需要划定文件或目录范围。")
        if any(scope_contains(a, b) or scope_contains(b, a) for a in first.scope_paths for b in second.scope_paths):
            raise ValueError("并行写步骤的负责范围重叠。")
    return ancestors


CLI_ORGAN_LABELS = {
    "organ_codex": "Codex",
    "organ_claude_code": "Claude Code",
    "organ_opencode": "OpenCode",
}
COMBO_ORGAN_LABELS = {
    **CLI_ORGAN_LABELS,
    "organ_search_eyes": "检索专员",
    "organ_code_hands": "代码专员",
    "organ_acp": "ACP 扩展专员",
}
PLAN_ORGAN_LABELS = {
    "organ_search_eyes": "检索专员",
    "organ_code_hands": "代码专员",
    "organ_acp": "ACP 扩展专员",
    **{organ_id: f"{label} 专员" for organ_id, label in CLI_ORGAN_LABELS.items()},
}
CLI_PROFILE_EDGE_PREFIXES = ("cli:", "cli_combo:", "cli_preferred:")

ORGAN_TASK_CUES: dict[str, tuple[str, ...]] = {
    "frontend": ("前端", "界面", "frontend", "react", "vue"),
    "backend": ("后端", "服务端", "backend", "API"),
    "python": ("Python", ".py"),
    "javascript": ("JavaScript", "TypeScript", ".ts", ".js"),
    "tests": ("测试", "单测", "test"),
    "docs": ("文档", "Markdown", ".md"),
    "coding": ("改代码", "代码修改", "开发", "工程"),
}


@dataclass(slots=True)
class OrganExecutionRecord:
    record_id: str
    task_id: str
    plan_id: str | None
    organ_id: str
    task_tags: list[str]
    exit_code: int
    verification_passed: bool | None
    merge_approved: bool | None
    duration_ms: int
    combo_sequence: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)
    accepted: bool = True
    combo_success: bool | None = None
    combo_tags: list[str] = field(default_factory=list)

    @property
    def succeeded(self) -> bool:
        return (
            self.accepted and self.exit_code == 0 and self.verification_passed is not False
            and self.merge_approved is not False
        )


def _contains_ascii_cue(text: str, token: str) -> bool:
    token_len = len(token)
    check_left = not token.startswith(".")
    start = 0
    while True:
        idx = text.find(token, start)
        if idx < 0:
            return False
        left_ok = not check_left or idx == 0 or not ("a" <= text[idx - 1] <= "z")
        end = idx + token_len
        right_ok = end == len(text) or not ("a" <= text[end] <= "z")
        if left_ok and right_ok:
            return True
        start = idx + 1


def organ_task_tags(text: str) -> list[str]:
    text = text.casefold()
    tags = []
    for tag, cues in ORGAN_TASK_CUES.items():
        for cue in cues:
            token = cue.casefold()
            matched = _contains_ascii_cue(text, token) if token.isascii() else (token in text)
            if matched:
                tags.append(tag)
                break
    return tags


_ORGAN_PREF_MAP = {
    "codex": "organ_codex",
    "claude": "organ_claude_code",
    "claude code": "organ_claude_code",
    "opencode": "organ_opencode",
}


def _match_organ_tail(rhs: str) -> str | None:
    s = rhs.lstrip()
    # Strip trailing punctuation and whitespace: [。！!\s]*
    while s and (s[-1] in "。！!" or s[-1].isspace()):
        s = s[:-1]
    if s.endswith("专员"):
        s = s[:-2].rstrip()
    if not s:
        return None
    parts = s.casefold().split()
    key = " ".join(parts)
    if key in _ORGAN_PREF_MAP:
        return _ORGAN_PREF_MAP[key]
    return None


def explicit_organ_preference(text: str) -> tuple[str, str] | None:
    s = text.strip()
    if not s or "\n" in s:
        return None
    if s.startswith("请"):
        s = s[1:].lstrip()
    if s.startswith("记住"):
        s = s[2:]
        while s and (s[0] in "，,：:" or s[0].isspace()):
            s = s[1:]
    for prefix in ("以后", "今后", "从现在起"):
        if s.startswith(prefix):
            s = s[len(prefix):].lstrip()
            break
    else:
        return None

    pos = 0
    while True:
        idx = s.find("优先", pos)
        if idx < 0:
            return None
        after = s[idx + 2:]
        if after.startswith(("交给", "派给", "分给")):
            rhs = after[2:]
        elif after.startswith("给"):
            rhs = after[1:]
        else:
            pos = idx + 2
            continue
        subject = s[: idx - 1] if idx > 1 and s[idx - 1] == "都" else s[:idx]
        if 1 <= len(subject) <= 100:
            organ = _match_organ_tail(rhs)
            if organ is not None:
                tags = organ_task_tags(subject)
                return (organ, tags[0]) if tags else None
        pos = idx + 2
