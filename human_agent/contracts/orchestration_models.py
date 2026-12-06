"""Worktree and handoff data shared by the coordinator and CLI adapters."""

from __future__ import annotations

import re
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
    return not parent.is_absolute() and ".." not in parent.parts and child.is_relative_to(parent)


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


@dataclass(slots=True)
class HabitContextItem:
    title: str
    summary: str
    doc_path: str | None = None


@dataclass(slots=True)
class TaskContextPack:
    user_request: str = ""
    topic_goal: str = ""
    applied_habits: list[HabitContextItem] = field(default_factory=list)
    recent_artifacts: list[str] = field(default_factory=list)
    recent_context: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, object] | None) -> TaskContextPack | None:
        if not isinstance(raw, dict):
            return None
        habits = [
            HabitContextItem(
                title=str(item.get("title", "")),
                summary=str(item.get("summary", "")),
                doc_path=str(item["doc_path"]) if item.get("doc_path") else None,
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
        )
        return None if pack.is_empty() else pack

    def is_empty(self) -> bool:
        return not (
            self.user_request.strip()
            or self.topic_goal.strip()
            or self.applied_habits
            or self.recent_artifacts
            or self.recent_context.strip()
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


def validate_limb_steps(steps: list[LimbStepSpec], organ_ids: Collection[str]) -> dict[str, set[str]]:
    if not 1 <= len(steps) <= 12:
        raise ValueError("编排需要 1 至 12 个步骤。")
    by_id = {step.step_id: step for step in steps}
    if len(by_id) != len(steps):
        raise ValueError("编排步骤名必须唯一。")
    for step in steps:
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,39}", step.step_id) or step.organ_id not in organ_ids:
            raise ValueError("步骤名无效或专员不可用。")
        if not step.instruction.strip() or len(step.instruction) > 4000:
            raise ValueError("每一步需要长度合理的工单。")
        if step.expected_result not in {"inspect", "code_change", "verify"}:
            raise ValueError("步骤验收类型无效。")
        if step.read_only and step.expected_result == "code_change":
            raise ValueError("写步骤不能声明只读。")
        if step.expected_result == "verify" and not (step.verify_command or "").strip():
            raise ValueError("验收步骤需要填写实际命令。")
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


def organ_task_tags(text: str) -> list[str]:
    text = text.casefold()
    tags = []
    for tag, cues in ORGAN_TASK_CUES.items():
        for cue in cues:
            token = cue.casefold()
            pattern = re.escape(token)
            if token.isascii():
                pattern = ("" if token.startswith(".") else r"(?<![a-z])") + pattern + r"(?![a-z])"
            if re.search(pattern, text):
                tags.append(tag)
                break
    return tags


def explicit_organ_preference(text: str) -> tuple[str, str] | None:
    match = re.fullmatch(
        r"(?:请\s*)?(?:记住[，,：:\s]*)?(?:以后|今后|从现在起)\s*(.{1,100}?)"
        r"(?:都)?优先(?:交|派|分)?给\s*(Codex|Claude(?:\s+Code)?|OpenCode)(?:\s*专员)?[。！!\s]*",
        text.strip(), flags=re.IGNORECASE,
    )
    if not match:
        return None
    name = match.group(2).casefold()
    organ = next((organ_id for organ_id, label in CLI_ORGAN_LABELS.items() if name == label.casefold()), None)
    tags = organ_task_tags(match.group(1))
    if name == "claude":
        organ = "organ_claude_code"
    return (organ, tags[0]) if organ and tags else None
