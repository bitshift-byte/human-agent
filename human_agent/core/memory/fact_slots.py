"""Extensible registry for deterministic bi-temporal fact slots."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from human_agent.contracts import BiTemporalEdge


def cue_pattern(cue: str) -> str:
    return rf"(?<![a-z0-9_]){re.escape(cue)}(?![a-z0-9_])" if cue.isascii() else re.escape(cue)


_CODE_BLOCK_RE = re.compile(r"(```|~~~).*?(?:\1|\Z)", re.S)
_EN_SELECTION_ALT = (
    r"(?:(?:we|our\s+team|this\s+project|our\s+project|the\s+project|project)\s+"
    r"(?:(?:now|will|officially|always)\s+)?"
    r"(?:use|uses|chose|selected|decided\s+to\s+use|switched\s+to|migrated\s+to|changed\s+to|standardize\s+on|standardized\s+on|prefer|prefers|adopt|adopts)\b)"
    r"|(?:(?:database|frontend|sandbox|package\s+manager|test\s+runner|backend\s+framework|output\s+format)\s+(?:is|now\s+uses|switched\s+to|changed\s+to)\b)"
    r"|(?:switch(?:ed)?\s+to|migrat(?:ed)?\s+to|chang(?:ed)?\s+to)\b"
)
_SELECTION_RE = re.compile(
    r"^(?:另外|此外|同时|顺便|还有|"
    r"我(?:们)?|这个项目|本项目|该项目|项目|当前|现在|以后|最终|正式|已经|已|就|统一|"
    r"确定|决定|确认|记住|请|的|"
    r"数据库|前端|沙箱|包管理器|包管理|依赖管理|测试框架|测试工具|单测框架|"
    r"后端框架|接口框架|服务框架|输出格式|文档格式|报告格式|"
    r"从\s*[a-z0-9_]+|[：:\s])*"
    r"(?:采用|使用|选用|选择|改用|换成|改为|换为|迁移到|切换到|只用|用|是|为|"
    + _EN_SELECTION_ALT
    + r")\s*(?:了|的是)?\s*`?",
    re.I,
)
_NEGATED_RE = re.compile(r"不|别|未|没|并非|避免|取消|放弃|禁止|拒绝|否决|排除|\b(?:not|never|don't|do not|won't|avoid)\b", re.I)
_REVISION_RE = re.compile(
    r"改用|换成|改为|换为|迁移到|切换到|最终|\b(?:switch(?:ed)?\s+to|migrat(?:ed)?\s+to|chang(?:ed)?\s+to|now\s+uses?)\b",
    re.I,
)
_OPEN_SLOT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_UNCERTAIN_EVIDENCE_RE = re.compile(
    r"[?？]|是否|要不要|能否|可否|怎么|如何|为什么|什么|[吗么呢]|哪个|还是|或者|对比|比较|区别|建议|"
    r"如果|假如|假设|可能|考虑|打算|计划|尝试|例如|比如|举例|能不能|可不可以|尚未|还没|"
    r"暂定|暂时|备选|待定|尚待|有待|待确认|倾向|或许|提议|引用|示例|假定|不确定|"
    r"评估|讨论|调研|分析|请问|以前|曾经|过去|历史上|原先|之前|上次|原来|据说|听说|提到|"
    r"[\"“「『>]|"
    r"\b(?:if|should|could|would|might|maybe|compare|vs|or|whether|consider|example|suggest|"
    r"can|shall|do|does|did|previously|formerly|evaluate)\b",
    re.I,
)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

# Public aliases so memory engine and slot registry share a single source of truth.
SELECTION_RE = _SELECTION_RE
NEGATED_RE = _NEGATED_RE
REVISION_RE = _REVISION_RE
UNCERTAIN_RE = _UNCERTAIN_EVIDENCE_RE


def extract_assertions(text: str) -> list[str]:
    """Keep user statements, excluding quoted examples, questions, and conditional sentences."""
    clauses: list[str] = []
    for sentence in re.findall(r"[^。！？?!；;\n]+[。！？?!；;]?", _CODE_BLOCK_RE.sub("\n", text)):
        if _UNCERTAIN_EVIDENCE_RE.search(sentence) or any(mark in sentence for mark in ('"', "“", "「", "『", ">")):
            continue
        clauses.extend(part.strip() for part in re.split(r"[,，]", sentence))
    return clauses


@dataclass(frozen=True, slots=True)
class StructuredFactProposal:
    """Model-proposed open fact slot. Always gated deterministically before bi-temporal write."""

    slot_key: str
    relation: str
    value: str
    evidence_text: str
    speaker: str = "user"
    confidence: float = 1.0


@dataclass(frozen=True, slots=True)
class FactSlotSpec:
    """Definition of a single mutually-exclusive bi-temporal fact slot."""

    src_id: str
    relation: str
    subjects: tuple[str, ...]
    candidates: tuple[tuple[str, tuple[str, ...]], ...]


DEFAULT_FACT_SLOTS: tuple[FactSlotSpec, ...] = (
    FactSlotSpec(
        src_id="pref:sandbox",
        relation="uses_sandbox",
        subjects=("沙箱", "隔离方案", "sandbox"),
        candidates=(
            ("native", ("原生", "seatbelt", "native")),
            ("docker", ("docker", "容器")),
            ("microvm", ("microvm", "微沙箱")),
        ),
    ),
    FactSlotSpec(
        src_id="pref:database",
        relation="uses_database",
        subjects=("数据库", "数据存储方案", "database"),
        candidates=(
            ("sqlite", ("sqlite", "sqlite3")),
            ("postgres", ("postgres", "postgresql")),
            ("mongodb", ("mongodb", "mongo")),
            ("neo4j", ("neo4j",)),
        ),
    ),
    FactSlotSpec(
        src_id="pref:frontend",
        relation="uses_frontend",
        subjects=("前端", "frontend"),
        candidates=(
            ("react", ("react",)),
            ("vue", ("vue",)),
            ("svelte", ("svelte",)),
        ),
    ),
    FactSlotSpec(
        src_id="pref:package_manager",
        relation="uses_package_manager",
        subjects=("包管理器", "包管理", "依赖管理", "package manager"),
        candidates=(
            ("uv", ("uv",)),
            ("pip", ("pip",)),
            ("poetry", ("poetry",)),
            ("pnpm", ("pnpm",)),
            ("npm", ("npm",)),
            ("yarn", ("yarn",)),
            ("bun", ("bun",)),
        ),
    ),
    FactSlotSpec(
        src_id="pref:test_runner",
        relation="uses_test_runner",
        subjects=("测试框架", "测试工具", "单测框架", "test runner"),
        candidates=(
            ("unittest", ("unittest",)),
            ("pytest", ("pytest",)),
            ("vitest", ("vitest",)),
            ("jest", ("jest",)),
        ),
    ),
    FactSlotSpec(
        src_id="pref:backend_framework",
        relation="uses_backend_framework",
        subjects=("后端框架", "接口框架", "服务框架", "backend framework"),
        candidates=(
            ("fastapi", ("fastapi",)),
            ("django", ("django",)),
            ("flask", ("flask",)),
            ("express", ("express",)),
            ("nestjs", ("nestjs",)),
        ),
    ),
    FactSlotSpec(
        src_id="pref:doc_format",
        relation="uses_doc_format",
        subjects=("输出格式", "文档格式", "报告格式", "output format"),
        candidates=(
            ("markdown", ("markdown",)),
            ("json", ("json",)),
            ("csv", ("csv",)),
            ("yaml", ("yaml",)),
            ("html", ("html",)),
        ),
    ),
)


class FactSlotRegistry:
    """Compiled registry for extracting and checking bi-temporal slot decisions."""

    def __init__(self, specs: Iterable[FactSlotSpec] = DEFAULT_FACT_SLOTS) -> None:
        self._specs: dict[str, FactSlotSpec] = {}
        self._cues: list[tuple[str, str, str, re.Pattern[str]]] = []
        self._subjects: dict[str, tuple[str, ...]] = {}
        self._selection_re: re.Pattern[str] = _SELECTION_RE
        for spec in specs:
            self.register(spec)

    def register(self, spec: FactSlotSpec) -> None:
        self._specs[spec.relation] = spec
        self._subjects[spec.relation] = spec.subjects
        self._rebuild()

    def _rebuild(self) -> None:
        self._cues = [
            (spec.src_id, spec.relation, value, re.compile("|".join(map(cue_pattern, cues)), re.I))
            for spec in self._specs.values()
            for value, cues in spec.candidates
        ]
        all_subjects = sorted(
            {s for spec in self._specs.values() for s in spec.subjects if s},
            key=len,
            reverse=True,
        )
        subj_alt = "|".join(re.escape(s) for s in all_subjects)
        extra = f"{subj_alt}|" if subj_alt else ""
        self._selection_re = re.compile(
            r"^(?:另外|此外|同时|顺便|还有|"
            r"我(?:们)?|这个项目|本项目|该项目|项目|当前|现在|以后|最终|正式|已经|已|就|统一|"
            r"确定|决定|确认|记住|请|的|"
            + extra
            + r"从\s*[a-z0-9_]+|[：:\s])*"
            r"(?:采用|使用|选用|选择|改用|换成|改为|换为|迁移到|切换到|只用|用|是|为|"
            + _EN_SELECTION_ALT
            + r")\s*(?:了|的是)?\s*`?",
            re.I,
        )

    def copy(self) -> FactSlotRegistry:
        return FactSlotRegistry(self._specs.values())

    def slot_relations(self) -> dict[str, tuple[str, ...]]:
        return dict(self._subjects)

    def choice_sets(self, clauses: list[str]) -> dict[tuple[str, str], set[str]]:
        choices: dict[tuple[str, str], set[str]] = defaultdict(set)
        for clause in clauses:
            choice = self._selection_re.match(clause)
            if not choice or _NEGATED_RE.search(clause):
                continue
            target = clause[choice.end():]
            for src, relation, value, pattern in self._cues:
                if pattern.match(target):
                    # An explicit revision supersedes earlier values. Two simultaneous requirements
                    # must be clarified before either one displaces the last confirmed decision.
                    if _REVISION_RE.search(clause[:choice.end()]):
                        choices[src, relation].clear()
                    choices[src, relation].add(value)
                    break
        return choices

    def technology_choices(self, clauses: list[str]) -> dict[tuple[str, str], str]:
        return {key: next(iter(values)) for key, values in self.choice_sets(clauses).items() if len(values) == 1}

    def stated_choices(self, clauses: list[str]) -> dict[str, list[str]]:
        return {
            self._subjects[relation][0]: sorted(values)
            for (_, relation), values in self.choice_sets(clauses).items()
        }

    def related_relations(self, query: str) -> set[str]:
        return {
            relation for relation, subjects in self._subjects.items()
            if any(re.search(cue_pattern(word), query, re.I) for word in subjects)
        } | {relation for _, relation, _, pattern in self._cues if pattern.search(query)}

    def conflicts_with_choice(self, text: str, current: Mapping[str, BiTemporalEdge]) -> bool:
        return any(
            relation in current and pattern.search(text) and current[relation].dst_id != f"choice:{value}"
            for _, relation, value, pattern in self._cues
        )

    @staticmethod
    def validate_proposal(proposal: StructuredFactProposal) -> tuple[bool, str]:
        """Deterministic safety gate for open structured fact proposals."""
        if (proposal.speaker or "").strip().lower() != "user":
            return False, "仅接受用户本人明确陈述的事实，拒收助手或外部建议。"
        if not _OPEN_SLOT_KEY_RE.fullmatch((proposal.slot_key or "").strip()):
            return False, "槽位键名须匹配 ^[a-z][a-z0-9_]{1,40}$。"
        relation = (proposal.relation or "").strip()
        if not _OPEN_SLOT_KEY_RE.fullmatch(relation):
            return False, "关系名称须匹配 ^[a-z][a-z0-9_]{1,40}$。"
        value = (proposal.value or "").strip()
        if not (1 <= len(value) <= 64) or _CONTROL_CHAR_RE.search(value):
            return False, "事实取值须为 1–64 字符且不含控制字符。"
        try:
            confidence = float(proposal.confidence)
        except (TypeError, ValueError):
            return False, "置信度无效。"
        if confidence < 0.7:
            return False, "置信度低于 0.7 门禁阈值。"
        evidence = (proposal.evidence_text or "").strip()
        if not evidence:
            return False, "缺少原文依据。"
        if _UNCERTAIN_EVIDENCE_RE.search(evidence):
            return False, "原文包含疑问、假设、引用或待定语境，不得升级为确认事实。"
        if _NEGATED_RE.search(evidence):
            return False, "原文包含否定语境，不得直接写入肯定事实。"
        return True, "ok"

    @classmethod
    def normalize_open_slot(cls, proposal: StructuredFactProposal) -> tuple[str, str, str] | None:
        ok, _ = cls.validate_proposal(proposal)
        if not ok:
            return None
        slot_key = proposal.slot_key.strip()
        relation = proposal.relation.strip()
        value = proposal.value.strip()
        return (f"pref:{slot_key}", relation, value)


_COMMON_OPEN_SLOTS: dict[str, tuple[str, str]] = {
    "ci": ("ci_provider", "uses_ci"),
    "持续集成": ("ci_provider", "uses_ci"),
    "部署方式": ("deploy_strategy", "uses_deploy_strategy"),
    "部署": ("deploy_strategy", "uses_deploy_strategy"),
    "日志格式": ("log_format", "uses_log_format"),
    "代码风格": ("code_style", "uses_code_style"),
    "分支策略": ("branch_strategy", "uses_branch_strategy"),
    "发布策略": ("release_strategy", "uses_release_strategy"),
    "监控方案": ("monitoring_tool", "uses_monitoring"),
    "鉴权方式": ("auth_method", "uses_auth_method"),
    "缓存方案": ("cache_backend", "uses_cache"),
    "消息队列": ("message_queue", "uses_message_queue"),
    "branch_strategy": ("branch_strategy", "uses_branch_strategy"),
    "deploy_strategy": ("deploy_strategy", "uses_deploy_strategy"),
    "log_format": ("log_format", "uses_log_format"),
    "code_style": ("code_style", "uses_code_style"),
    "ci_provider": ("ci_provider", "uses_ci"),
}
_OPEN_CN_FACT_RE = re.compile(
    r"(?:本项目|这个项目|该项目|项目)\s*(?:的\s*)?([a-zA-Z][a-zA-Z0-9_]{1,32}|[\u4e00-\u9fff]{2,8}?)\s*"
    r"(?:统一|正式|以后|默认|最终)?\s*(?:采用|使用|改用|改为|换成|切换为|切换到)\s*`?([A-Za-z0-9_./-]{2,48})`?",
    re.I,
)
_OPEN_EN_FACT_RE = re.compile(
    r"\b(?:(?:this|our)\s+)?project\s+([a-z][a-z0-9_]{1,32})\s+(?:uses|is|switched to|changed to|adopts)\s+`?([A-Za-z0-9_./-]{2,48})`?",
    re.I,
)
_OPEN_EN_FOR_RE = re.compile(
    r"\bwe\s+(?:use|switched to|adopted|standardized on)\s+`?([A-Za-z0-9_./-]{2,48})`?\s+for\s+([a-z][a-z0-9_]{1,32})\b",
    re.I,
)


def extract_open_fact_proposals(
    text: str,
    *,
    excluded_relations: Iterable[str] = (),
) -> list[StructuredFactProposal]:
    """Deterministically extract explicit open project-config declarations gated by validate_proposal."""
    excluded = set(excluded_relations)
    proposals: list[StructuredFactProposal] = []
    for sentence in re.split(r"[。！？?!；;\n]+", text or ""):
        clause = sentence.strip()
        if not clause:
            continue
        pairs: list[tuple[str, str]] = [
            (match.group(1), match.group(2))
            for match in (*_OPEN_CN_FACT_RE.finditer(clause), *_OPEN_EN_FACT_RE.finditer(clause))
        ]
        pairs.extend((match.group(2), match.group(1)) for match in _OPEN_EN_FOR_RE.finditer(clause))
        for raw_key, raw_val in pairs:
            raw_key = raw_key.strip()
            raw_val = raw_val.strip().rstrip(".,;:!?，。；：！？")
            mapped = _COMMON_OPEN_SLOTS.get(raw_key.casefold()) or _COMMON_OPEN_SLOTS.get(raw_key)
            if mapped is not None:
                slot_key, relation = mapped
            elif _OPEN_SLOT_KEY_RE.fullmatch(raw_key.casefold()):
                slot_key = raw_key.casefold()
                relation = f"uses_{slot_key}"
            else:
                continue
            if relation in excluded:
                continue
            candidate = StructuredFactProposal(
                slot_key=slot_key,
                relation=relation,
                value=raw_val,
                evidence_text=clause,
                speaker="user",
                confidence=0.95,
            )
            ok, _ = FactSlotRegistry.validate_proposal(candidate)
            if ok:
                proposals.append(candidate)
    return proposals
