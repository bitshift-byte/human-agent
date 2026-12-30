"""Extensible registry for deterministic bi-temporal fact slots."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from human_agent.contracts import BiTemporalEdge

_CN_FIXED_PREFIXES: tuple[str, ...] = (
    "这个项目", "本项目", "该项目", "另外", "此外", "同时", "顺便", "还有",
    "我们", "项目", "当前", "现在", "以后", "最终", "正式", "已经", "统一",
    "确定", "决定", "确认", "记住", "我", "已", "就", "请", "的",
)
_CN_SELECTION_VERBS: tuple[str, ...] = (
    "迁移到", "切换到", "采用", "使用", "选用", "选择", "改用", "换成", "改为", "换为", "只用", "用", "是", "为",
)
_EN_TEAM_SUBJECTS: tuple[tuple[str, ...], ...] = (
    ("our", "team"),
    ("this", "project"),
    ("our", "project"),
    ("the", "project"),
    ("project",),
    ("we",),
)
_EN_ADVERBS: tuple[str, ...] = ("now", "will", "officially", "always")
_EN_TEAM_VERBS: tuple[tuple[str, ...], ...] = (
    ("decided", "to", "use"),
    ("standardized", "on"),
    ("standardize", "on"),
    ("switched", "to"),
    ("migrated", "to"),
    ("changed", "to"),
    ("selected",),
    ("prefers",),
    ("prefer",),
    ("adopts",),
    ("adopt",),
    ("chose",),
    ("uses",),
    ("use",),
)
_EN_SLOT_SUBJECTS: tuple[tuple[str, ...], ...] = (
    ("package", "manager"),
    ("test", "runner"),
    ("backend", "framework"),
    ("output", "format"),
    ("database",),
    ("frontend",),
    ("sandbox",),
)
_EN_SLOT_VERBS: tuple[tuple[str, ...], ...] = (
    ("now", "uses"),
    ("switched", "to"),
    ("changed", "to"),
    ("is",),
)
_EN_DIRECT_SWITCH_VERBS: tuple[tuple[str, ...], ...] = (
    ("switched", "to"),
    ("switch", "to"),
    ("migrated", "to"),
    ("migrate", "to"),
    ("changed", "to"),
    ("change", "to"),
)

_CN_NEGATED_CUES: tuple[str, ...] = (
    "不", "别", "未", "没", "并非", "避免", "取消", "放弃", "禁止", "拒绝", "否决", "排除",
)
_EN_NEGATED_CUES: tuple[str, ...] = ("not", "never", "don't", "do not", "won't", "avoid")

_CN_REVISION_CUES: tuple[str, ...] = ("改用", "换成", "改为", "换为", "迁移到", "切换到", "最终")
_EN_REVISION_CUES: tuple[str, ...] = (
    "switch to", "switched to", "migrate to", "migrated to",
    "change to", "changed to", "now use", "now uses",
)

_UNCERTAIN_MARKS: tuple[str, ...] = ("?", "？", '"', "“", "「", "『", ">")
_CN_UNCERTAIN_CUES: tuple[str, ...] = (
    "是否", "要不要", "能否", "可否", "怎么", "如何", "为什么", "什么", "吗", "么", "呢",
    "哪个", "还是", "或者", "对比", "比较", "区别", "建议",
    "如果", "假如", "假设", "可能", "考虑", "打算", "计划", "尝试", "例如", "比如", "举例",
    "能不能", "可不可以", "尚未", "还没",
    "暂定", "暂时", "备选", "待定", "尚待", "有待", "待确认", "倾向", "或许", "提议",
    "引用", "示例", "假定", "不确定",
    "评估", "讨论", "调研", "分析", "请问", "以前", "曾经", "过去", "历史上", "原先",
    "之前", "上次", "原来", "据说", "听说", "提到",
)
_EN_UNCERTAIN_CUES: tuple[str, ...] = (
    "if", "should", "could", "would", "might", "maybe", "compare", "vs", "or",
    "whether", "consider", "example", "suggest", "can", "shall", "do", "does",
    "did", "previously", "formerly", "evaluate",
)
_SENTENCE_DELIMS = frozenset("。！？?!；;")
_CLAUSE_COMMA_TRANS = str.maketrans("，,", "\n\n")


def _is_ascii_ident(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _contains_ascii_phrase(collapsed_lower: str, phrase: str) -> bool:
    plen = len(phrase)
    n = len(collapsed_lower)
    pos = 0
    while True:
        idx = collapsed_lower.find(phrase, pos)
        if idx == -1:
            return False
        end = idx + plen
        left_ok = idx == 0 or not _is_ascii_ident(collapsed_lower[idx - 1])
        right_ok = end == n or not _is_ascii_ident(collapsed_lower[end])
        if left_ok and right_ok:
            return True
        pos = idx + 1


def _contains_cue(text: str, cue: str) -> bool:
    if not cue:
        return False
    text_cf = text.casefold()
    cue_cf = cue.casefold()
    if cue_cf.isascii():
        return _contains_ascii_phrase(text_cf, cue_cf)
    return cue_cf in text_cf


def _startswith_cue(text: str, cues: tuple[str, ...]) -> bool:
    text_cf = text.casefold()
    n = len(text_cf)
    for cue in cues:
        cue_cf = cue.casefold()
        if not text_cf.startswith(cue_cf):
            continue
        if cue_cf.isascii():
            end = len(cue_cf)
            if end == n or not _is_ascii_ident(text_cf[end]):
                return True
        else:
            return True
    return False


def is_negated(text: str) -> bool:
    if any(cue in text for cue in _CN_NEGATED_CUES):
        return True
    collapsed = " ".join(text.casefold().split())
    return any(_contains_ascii_phrase(collapsed, cue) for cue in _EN_NEGATED_CUES)


def is_revision(text: str) -> bool:
    if any(cue in text for cue in _CN_REVISION_CUES):
        return True
    collapsed = " ".join(text.casefold().split())
    return any(_contains_ascii_phrase(collapsed, cue) for cue in _EN_REVISION_CUES)


def is_uncertain_evidence(text: str) -> bool:
    if any(mark in text for mark in _UNCERTAIN_MARKS):
        return True
    if any(cue in text for cue in _CN_UNCERTAIN_CUES):
        return True
    collapsed = " ".join(text.casefold().split())
    return any(_contains_ascii_phrase(collapsed, cue) for cue in _EN_UNCERTAIN_CUES)


def _is_open_slot_key(text: str) -> bool:
    return (
        2 <= len(text) <= 41
        and "a" <= text[0] <= "z"
        and all(("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_" for ch in text)
    )


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _strip_code_blocks(text: str) -> str:
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        i_bt = text.find("```", pos)
        i_tl = text.find("~~~", pos)
        hits = [idx for idx in (i_bt, i_tl) if idx != -1]
        if not hits:
            out.append(text[pos:])
            break
        start = min(hits)
        fence = text[start : start + 3]
        out.append(text[pos:start])
        close = text.find(fence, start + 3)
        out.append("\n")
        if close == -1:
            break
        pos = close + 3
    return "".join(out)


def _split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    buf: list[str] = []
    for ch in text:
        if ch == "\n":
            if buf:
                sentences.append("".join(buf))
                buf.clear()
        elif ch in _SENTENCE_DELIMS:
            buf.append(ch)
            sentences.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
    if buf:
        sentences.append("".join(buf))
    return sentences


def extract_assertions(text: str) -> list[str]:
    """Keep user statements, excluding quoted examples, questions, and conditional sentences."""
    clauses: list[str] = []
    for sentence in _split_sentences(_strip_code_blocks(text)):
        if is_uncertain_evidence(sentence):
            continue
        clauses.extend(part.strip() for part in sentence.translate(_CLAUSE_COMMA_TRANS).split("\n"))
    return clauses


def _match_words_at(text_cf: str, pos: int, words: tuple[str, ...]) -> int | None:
    n = len(text_cf)
    cur = pos
    for idx, word in enumerate(words):
        if idx > 0:
            ws_start = cur
            while cur < n and text_cf[cur].isspace():
                cur += 1
            if cur == ws_start:
                return None
        if not text_cf.startswith(word, cur):
            return None
        cur += len(word)
    if cur < n and _is_ascii_ident(text_cf[cur]):
        return None
    return cur


def _match_en_selection_at(text_cf: str, pos: int) -> int | None:
    if pos > 0 and _is_ascii_ident(text_cf[pos - 1]):
        return None
    n = len(text_cf)
    for subj in _EN_TEAM_SUBJECTS:
        after_subj = _match_words_at(text_cf, pos, subj)
        if after_subj is None or after_subj >= n or not text_cf[after_subj].isspace():
            continue
        k = after_subj
        while k < n and text_cf[k].isspace():
            k += 1
        # Optional adverb
        adv_end = k
        for adv in _EN_ADVERBS:
            maybe = _match_words_at(text_cf, k, (adv,))
            if maybe is not None and maybe < n and text_cf[maybe].isspace():
                adv_end = maybe
                while adv_end < n and text_cf[adv_end].isspace():
                    adv_end += 1
                break
        for verb in _EN_TEAM_VERBS:
            v_end = _match_words_at(text_cf, adv_end, verb)
            if v_end is not None:
                return v_end
    for subj in _EN_SLOT_SUBJECTS:
        after_subj = _match_words_at(text_cf, pos, subj)
        if after_subj is None or after_subj >= n or not text_cf[after_subj].isspace():
            continue
        k = after_subj
        while k < n and text_cf[k].isspace():
            k += 1
        for verb in _EN_SLOT_VERBS:
            v_end = _match_words_at(text_cf, k, verb)
            if v_end is not None:
                return v_end
    for verb in _EN_DIRECT_SWITCH_VERBS:
        v_end = _match_words_at(text_cf, pos, verb)
        if v_end is not None:
            return v_end
    return None


def _advance_after_verb(text_cf: str, pos: int) -> int:
    n = len(text_cf)
    while pos < n and text_cf[pos].isspace():
        pos += 1
    if text_cf.startswith("的是", pos):
        pos += 2
    elif text_cf.startswith("了", pos):
        pos += 1
    while pos < n and text_cf[pos].isspace():
        pos += 1
    if pos < n and text_cf[pos] == "`":
        pos += 1
    return pos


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
            ("mysql", ("mysql",)),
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
    """Deterministic registry for extracting and checking bi-temporal slot decisions."""

    def __init__(self, specs: Iterable[FactSlotSpec] = DEFAULT_FACT_SLOTS) -> None:
        self._specs: dict[str, FactSlotSpec] = {}
        self._cues: list[tuple[str, str, str, tuple[str, ...]]] = []
        self._subjects: dict[str, tuple[str, ...]] = {}
        self._prefixes: tuple[str, ...] = _CN_FIXED_PREFIXES
        for spec in specs:
            self.register(spec)

    def register(self, spec: FactSlotSpec) -> None:
        self._specs[spec.relation] = spec
        self._subjects[spec.relation] = spec.subjects
        self._rebuild()

    def _rebuild(self) -> None:
        self._cues = [
            (spec.src_id, spec.relation, value, tuple(sorted(cues, key=len, reverse=True)))
            for spec in self._specs.values()
            for value, cues in spec.candidates
        ]
        all_prefixes = {p.casefold() for p in _CN_FIXED_PREFIXES}
        all_prefixes.update(s.casefold() for spec in self._specs.values() for s in spec.subjects if s)
        self._prefixes = tuple(sorted(all_prefixes, key=len, reverse=True))

    def copy(self) -> FactSlotRegistry:
        return FactSlotRegistry(self._specs.values())

    def slot_relations(self) -> dict[str, tuple[str, ...]]:
        return dict(self._subjects)

    def _selection_endpoints(self, clause: str) -> list[int]:
        clause_cf = clause.casefold()
        n = len(clause_cf)
        endpoints: list[int] = []
        pos = 0
        while pos <= n:
            en_end = _match_en_selection_at(clause_cf, pos)
            if en_end is not None:
                endpoints.append(_advance_after_verb(clause_cf, en_end))
            for verb in _CN_SELECTION_VERBS:
                if clause_cf.startswith(verb, pos):
                    endpoints.append(_advance_after_verb(clause_cf, pos + len(verb)))
                    break
            if pos >= n:
                break
            ch = clause_cf[pos]
            if ch in ":：" or ch.isspace():
                pos += 1
                continue
            if ch == "从":
                k = pos + 1
                while k < n and clause_cf[k].isspace():
                    k += 1
                start_tok = k
                while k < n and _is_ascii_ident(clause_cf[k]):
                    k += 1
                if k > start_tok:
                    pos = k
                    continue
            advanced = False
            for prefix in self._prefixes:
                if clause_cf.startswith(prefix, pos):
                    pos += len(prefix)
                    advanced = True
                    break
            if not advanced:
                break
        return endpoints

    def choice_sets(self, clauses: list[str]) -> dict[tuple[str, str], set[str]]:
        choices: dict[tuple[str, str], set[str]] = defaultdict(set)
        for clause in clauses:
            if is_negated(clause):
                continue
            endpoints = self._selection_endpoints(clause)
            if not endpoints:
                continue
            matched = False
            for end in reversed(endpoints):
                target = clause[end:]
                for src, relation, value, cues in self._cues:
                    if _startswith_cue(target, cues):
                        # An explicit revision supersedes earlier values. Two simultaneous requirements
                        # must be clarified before either one displaces the last confirmed decision.
                        if is_revision(clause[:end]):
                            choices[src, relation].clear()
                        choices[src, relation].add(value)
                        matched = True
                        break
                if matched:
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
            if any(_contains_cue(query, word) for word in subjects)
        } | {
            relation for _, relation, _, cues in self._cues
            if any(_contains_cue(query, cue) for cue in cues)
        }

    def conflicts_with_choice(self, text: str, current: Mapping[str, BiTemporalEdge]) -> bool:
        return any(
            relation in current
            and any(_contains_cue(text, cue) for cue in cues)
            and current[relation].dst_id != f"choice:{value}"
            for _, relation, value, cues in self._cues
        )

    @staticmethod
    def validate_proposal(proposal: StructuredFactProposal) -> tuple[bool, str]:
        """Deterministic safety gate for open structured fact proposals."""
        if (proposal.speaker or "").strip().lower() != "user":
            return False, "仅接受用户本人明确陈述的事实，拒收助手或外部建议。"
        if not _is_open_slot_key((proposal.slot_key or "").strip()):
            return False, "槽位键名须匹配 ^[a-z][a-z0-9_]{1,40}$。"
        relation = (proposal.relation or "").strip()
        if not _is_open_slot_key(relation):
            return False, "关系名称须匹配 ^[a-z][a-z0-9_]{1,40}$。"
        value = (proposal.value or "").strip()
        if not (1 <= len(value) <= 64) or _has_control_char(value):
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
        if is_uncertain_evidence(evidence):
            return False, "原文包含疑问、假设、引用或待定语境，不得升级为确认事实。"
        if is_negated(evidence):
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
    "代码检查": ("linter", "uses_linter"),
    "lint": ("linter", "uses_linter"),
    "linter": ("linter", "uses_linter"),
    "格式化": ("formatter", "uses_formatter"),
    "formatter": ("formatter", "uses_formatter"),
    "分支策略": ("branch_strategy", "uses_branch_strategy"),
    "发布策略": ("release_strategy", "uses_release_strategy"),
    "监控方案": ("monitoring_tool", "uses_monitoring"),
    "鉴权方式": ("auth_method", "uses_auth_method"),
    "认证方式": ("auth_method", "uses_auth_method"),
    "缓存方案": ("cache_backend", "uses_cache"),
    "缓存": ("cache_backend", "uses_cache"),
    "cache": ("cache_backend", "uses_cache"),
    "消息队列": ("message_queue", "uses_message_queue"),
    "orm": ("orm", "uses_orm"),
    "接口风格": ("api_style", "uses_api_style"),
    "api_style": ("api_style", "uses_api_style"),
    "构建工具": ("bundler", "uses_bundler"),
    "bundler": ("bundler", "uses_bundler"),
    "状态管理": ("state_management", "uses_state_management"),
    "state_management": ("state_management", "uses_state_management"),
    "branch_strategy": ("branch_strategy", "uses_branch_strategy"),
    "deploy_strategy": ("deploy_strategy", "uses_deploy_strategy"),
    "log_format": ("log_format", "uses_log_format"),
    "code_style": ("code_style", "uses_code_style"),
    "ci_provider": ("ci_provider", "uses_ci"),
}
_KNOWN_CN_KEYS: tuple[str, ...] = tuple(
    sorted((k for k in _COMMON_OPEN_SLOTS if not k.isascii()), key=len, reverse=True)
)
_OPEN_CN_SUBJECTS = ("本项目", "这个项目", "该项目", "项目", "我们", "团队")
_OPEN_CN_TIME = ("以后", "之后", "后续", "现在")
_OPEN_CN_MODS = ("统一", "正式", "以后", "默认", "最终", "全部")
_OPEN_CN_VERBS = ("切换为", "切换到", "采用", "使用", "改用", "改为", "换成", "用")
_OPEN_EN_FACT_VERBS: tuple[tuple[str, ...], ...] = (
    ("switched", "to"),
    ("changed", "to"),
    ("migrated", "to"),
    ("uses",),
    ("adopts",),
    ("is",),
)
_OPEN_EN_SWITCH_VERBS: tuple[str, ...] = ("switched", "switch", "changed", "change", "migrated", "migrate")
_OPEN_EN_FOR_VERBS: tuple[tuple[str, ...], ...] = (
    ("switched", "to"),
    ("standardized", "on"),
    ("adopted",),
    ("use",),
)
_OPEN_SPLIT_TRANS = str.maketrans("。！？?!；;", "\n\n\n\n\n\n\n")


def _is_cjk(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _is_open_ascii_val_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_./-")


def _consume_open_value(text: str, pos: int, *, allow_cjk: bool = True) -> tuple[str, int] | None:
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    if pos >= n:
        return None
    has_tick = text[pos] == "`"
    if has_tick:
        pos += 1
    if pos >= n:
        return None
    if _is_open_ascii_val_char(text[pos]):
        end = pos
        while end < n and end - pos < 48 and _is_open_ascii_val_char(text[end]):
            end += 1
        if end - pos < 2:
            return None
        val = text[pos:end]
        if end < n and text[end] == "`":
            end += 1
        return val, end
    if allow_cjk and _is_cjk(text[pos]):
        end = pos
        while end < n and end - pos < 16 and _is_cjk(text[end]):
            end += 1
        if end - pos < 2:
            return None
        val = text[pos:end]
        if end < n and text[end] == "`":
            end += 1
        return val, end
    return None


def _consume_cn_mod_verb_val(clause: str, pos: int) -> tuple[str, int] | None:
    n = len(clause)
    k = pos
    while k < n and clause[k].isspace():
        k += 1
    for mod in _OPEN_CN_MODS:
        if clause.startswith(mod, k):
            k += len(mod)
            while k < n and clause[k].isspace():
                k += 1
            break
    matched_verb = ""
    for verb in _OPEN_CN_VERBS:
        if clause.startswith(verb, k):
            matched_verb = verb
            break
    if not matched_verb:
        return None
    return _consume_open_value(clause, k + len(matched_verb), allow_cjk=True)


def _scan_open_pairs(clause: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    n = len(clause)
    low = clause.casefold()

    # 1. CN project-scoped: "(本项目|我们|...) [时间] [的] <key> [修饰] <verb> <val>"
    for subj in _OPEN_CN_SUBJECTS:
        pos = 0
        while True:
            idx = clause.find(subj, pos)
            if idx == -1:
                break
            k = idx + len(subj)
            while k < n and clause[k].isspace():
                k += 1
            for t_word in _OPEN_CN_TIME:
                if clause.startswith(t_word, k):
                    k += len(t_word)
                    while k < n and clause[k].isspace():
                        k += 1
                    break
            if k < n and clause[k] == "的":
                k += 1
                while k < n and clause[k].isspace():
                    k += 1
            if k < n and clause[k].isascii() and clause[k].isalpha():
                ke = k + 1
                while ke < n and ke - k < 33 and _is_ascii_ident(clause[ke]):
                    ke += 1
                if ke - k >= 2:
                    res = _consume_cn_mod_verb_val(clause, ke)
                    if res is not None:
                        pairs.append((clause[k:ke], res[0]))
            elif k < n and _is_cjk(clause[k]):
                # Shortest 2..8 CJK key before modifier + verb (mirrors non-greedy [\u4e00-\u9fff]{2,8}?)
                for length in range(2, min(9, n - k + 1)):
                    key_cand = clause[k : k + length]
                    if not all(_is_cjk(ch) for ch in key_cand):
                        break
                    res = _consume_cn_mod_verb_val(clause, k + length)
                    if res is not None:
                        pairs.append((key_cand, res[0]))
                        break
            pos = idx + 1

    # 2. CN known key at boundary
    for key in _KNOWN_CN_KEYS:
        pos = 0
        while True:
            idx = clause.find(key, pos)
            if idx == -1:
                break
            if idx == 0 or clause[idx - 1] in "，," or clause[idx - 1].isspace():
                res = _consume_cn_mod_verb_val(clause, idx + len(key))
                if res is not None:
                    pairs.append((key, res[0]))
            pos = idx + 1

    # 3. EN fact: "<key> [now] <verb> <val>"
    i = 0
    while i < n:
        if low[i].isascii() and low[i].isalpha() and (i == 0 or not _is_ascii_ident(low[i - 1])):
            j = i + 1
            while j < n and j - i < 33 and _is_ascii_ident(low[j]):
                j += 1
            key_tok = clause[i:j]
            if 2 <= len(key_tok) <= 33 and j < n and clause[j].isspace():
                k = j
                while k < n and clause[k].isspace():
                    k += 1
                maybe_now = _match_words_at(low, k, ("now",))
                if maybe_now is not None and maybe_now < n and clause[maybe_now].isspace():
                    k = maybe_now
                    while k < n and clause[k].isspace():
                        k += 1
                for verb in _OPEN_EN_FACT_VERBS:
                    v_end = _match_words_at(low, k, verb)
                    if v_end is not None and v_end < n and clause[v_end].isspace():
                        res = _consume_open_value(clause, v_end, allow_cjk=False)
                        if res is not None:
                            pairs.append((key_tok, res[0]))
                            break
            i = j
        else:
            i += 1

    # 4. EN switch: "[we] (switch|switched|change|changed|migrate|migrated) <key> to <val>"
    for sw in _OPEN_EN_SWITCH_VERBS:
        pos = 0
        while True:
            idx = low.find(sw, pos)
            if idx == -1:
                break
            if idx == 0 or not _is_ascii_ident(low[idx - 1]):
                after = idx + len(sw)
                if after < n and clause[after].isspace():
                    k = after
                    while k < n and clause[k].isspace():
                        k += 1
                    if k < n and low[k].isascii() and low[k].isalpha():
                        ke = k + 1
                        while ke < n and ke - k < 33 and _is_ascii_ident(low[ke]):
                            ke += 1
                        if ke - k >= 2 and ke < n and clause[ke].isspace():
                            t = ke
                            while t < n and clause[t].isspace():
                                t += 1
                            to_end = _match_words_at(low, t, ("to",))
                            if to_end is not None and to_end < n and clause[to_end].isspace():
                                res = _consume_open_value(clause, to_end, allow_cjk=False)
                                if res is not None:
                                    pairs.append((clause[k:ke], res[0]))
            pos = idx + 1

    # 5. EN for: "[we] (use|switched to|adopted|standardized on) <val> for <key>"
    for verb in _OPEN_EN_FOR_VERBS:
        first = verb[0]
        pos = 0
        while True:
            idx = low.find(first, pos)
            if idx == -1:
                break
            if idx == 0 or not _is_ascii_ident(low[idx - 1]):
                v_end = _match_words_at(low, idx, verb)
                if v_end is not None and v_end < n and clause[v_end].isspace():
                    res = _consume_open_value(clause, v_end, allow_cjk=False)
                    if res is not None:
                        val_str, after_val = res
                        if after_val < n and clause[after_val].isspace():
                            f_pos = after_val
                            while f_pos < n and clause[f_pos].isspace():
                                f_pos += 1
                            for_end = _match_words_at(low, f_pos, ("for",))
                            if for_end is not None and for_end < n and clause[for_end].isspace():
                                k = for_end
                                while k < n and clause[k].isspace():
                                    k += 1
                                if k < n and low[k].isascii() and low[k].isalpha():
                                    ke = k + 1
                                    while ke < n and ke - k < 33 and _is_ascii_ident(low[ke]):
                                        ke += 1
                                    if ke - k >= 2 and (ke == n or not _is_ascii_ident(low[ke])):
                                        pairs.append((clause[k:ke], val_str))
            pos = idx + 1

    return pairs


def extract_open_fact_proposals(
    text: str,
    *,
    excluded_relations: Iterable[str] = (),
) -> list[StructuredFactProposal]:
    """Deterministically extract explicit open project-config declarations gated by validate_proposal."""
    excluded = set(excluded_relations)
    proposals: list[StructuredFactProposal] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    for sentence in (text or "").translate(_OPEN_SPLIT_TRANS).splitlines():
        clause = sentence.strip()
        if not clause:
            continue
        for raw_key, raw_val in _scan_open_pairs(clause):
            raw_key = raw_key.strip()
            raw_val = raw_val.strip().rstrip(".,;:!?，。；：！？")
            mapped = _COMMON_OPEN_SLOTS.get(raw_key.casefold()) or _COMMON_OPEN_SLOTS.get(raw_key)
            if mapped is not None:
                slot_key, relation = mapped
            elif _is_open_slot_key(raw_key.casefold()) and raw_key.casefold() not in {"we", "our", "this", "project", "team"}:
                slot_key = raw_key.casefold()
                relation = f"uses_{slot_key}"
            else:
                continue
            if relation in excluded:
                continue
            sig = (slot_key, relation, raw_val)
            if sig in seen_pairs:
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
                seen_pairs.add(sig)
                proposals.append(candidate)
    return proposals
