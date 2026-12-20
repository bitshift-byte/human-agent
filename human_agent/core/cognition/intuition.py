"""System 2 -> System 1 pre-dispatch intuition compiler."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
import re

from human_agent.contracts import IntuitionPack, ProceduralKnowledgeItem

from .knowledge_index import UnifiedKnowledgeIndex

_CHECK_KEY_GUARDS: dict[str, str] = {
    "citation": "引用原文时逐行核对来源路径与行号。",
    "date": "日期必须来自唯一原文并核对格式。",
    "number": "数值须核对对象、期间、数量级与单位。",
    "mom": "环比须核对本期与上期唯一键及同单位。",
    "yoy": "同比须核对上年同月可比基期。",
    "messages": "时序图须逐条清点消息数量并与正文总数一致。",
    "diagram": "Mermaid 代码块须闭合且语法合法。",
    "orders": "订单须按订单号核对重复、缺漏与单位换算。",
    "structure": "严格核对要求的行数、标题与章节结构。",
    "scope": "仅修改批准范围内的文件。",
    "tests": "提交前核对测试命令退出码与实际断言。",
    "json_keys": "JSON 输出须合法并包含全部必填键。",
    "csv_schema": "CSV 输出须包含要求表头列与数据行。",
    "python_ast_symbols": "Python 产物须语法合法并保留要求的类与函数。",
}


_CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"})
_CODE_TASK_KINDS = frozenset({"code", "code_change", "tests", "verify", "command"})
_SUFFIX_IN_TEXT_RE = re.compile(r"\.([a-z0-9]{1,8})(?![a-z0-9_])", re.I)


def _is_failure_key_relevant(
    key: str,
    *,
    query: str,
    task_kind: str,
    artifact_paths: Sequence[str],
) -> bool:
    """Filter failure-history guards by target file type and task context to reduce prompt noise."""
    q = (query or "").casefold()
    kind = (task_kind or "").casefold()
    suffixes = {PurePosixPath(p).suffix.lower() for p in artifact_paths if p and "." in p}
    suffixes.update(f".{m.group(1).lower()}" for m in _SUFFIX_IN_TEXT_RE.finditer(q))

    if key == "json_keys":
        return ".json" in suffixes or "json" in q
    if key == "csv_schema":
        return ".csv" in suffixes or "csv" in q or "表格" in q
    if key == "python_ast_symbols":
        return ".py" in suffixes or "python" in q or ".py" in q or "ast" in q
    if key in ("diagram", "messages"):
        return any(tok in q for tok in ("mermaid", "时序图", "流程图", "diagram"))
    if key == "orders":
        return "订单" in q or "order" in q
    if key in ("mom", "yoy"):
        return any(tok in q for tok in ("环比", "同比", "月报"))
    if key in ("tests", "scope"):
        return (
            kind in _CODE_TASK_KINDS
            or bool(suffixes & _CODE_SUFFIXES)
            or any(tok in q for tok in ("测试", "单测", "pytest", "unittest"))
        )
    return True


class PreDispatchIntuitionCompiler:
    """Compile verified procedural knowledge and recent weak spots into a bounded prompt bundle."""

    def __init__(self, *, max_chars: int = 600, max_items: int = 5) -> None:
        self._max_chars = max(80, int(max_chars))
        self._max_items = max(1, int(max_items))

    def compile(
        self,
        *,
        query: str,
        knowledge_items: Sequence[ProceduralKnowledgeItem] = (),
        failure_counts: Mapping[str, int] | None = None,
        task_kind: str = "",
        organ_id: str = "",
        artifact_paths: Sequence[str] = (),
        user_overrides: Sequence[str] = (),
    ) -> IntuitionPack:
        relevant = UnifiedKnowledgeIndex.select_relevant(
            [item for item in knowledge_items if item.status == "active" and not item.conflicts_with],
            query=query,
            task_kind=task_kind,
            organ_id=organ_id,
            user_overrides=user_overrides,
            limit=self._max_items,
        )

        pitfall_guards: list[str] = []
        preferred_methods: list[str] = []
        check_before_submit: list[str] = []
        applied_ids: list[str] = []
        used_chars = 0

        def _append(bucket: list[str], line: str, item_id: str = "") -> bool:
            nonlocal used_chars
            text = " ".join(line.split()).strip()
            if not text or text in bucket:
                return False
            cost = len(text) + 4
            if used_chars + cost > self._max_chars:
                return False
            bucket.append(text)
            used_chars += cost
            if item_id and item_id not in applied_ids:
                applied_ids.append(item_id)
            return True

        # 1) Compile verified habits/skills/methods/lessons into structured intuition slots.
        for item in relevant:
            if item.source_kind in ("skill", "method"):
                if _append(preferred_methods, item.guidance, item.item_id):
                    _append(check_before_submit, f"确认已遵守：{item.guidance[:60]}")
            elif item.source_kind == "lesson":
                _append(pitfall_guards, item.guidance, item.item_id)
            else:
                _append(check_before_submit, item.guidance, item.item_id)

        # 2) Fold recurring objective failure keys into pre-submit guards (highest count first).
        if failure_counts:
            ranked = sorted(
                (
                    (str(k), int(v))
                    for k, v in failure_counts.items()
                    if int(v) >= 2
                    and _is_failure_key_relevant(
                        str(k),
                        query=query,
                        task_kind=task_kind,
                        artifact_paths=artifact_paths,
                    )
                ),
                key=lambda pair: (-pair[1], pair[0]),
            )
            for key, count in ranked[:3]:
                guard = _CHECK_KEY_GUARDS.get(key) or f"近期 {key} 检查失败 {count} 次，提交前请重点复核。"
                _append(pitfall_guards, guard, f"failure:{key}")

        return IntuitionPack(
            check_before_submit=tuple(check_before_submit),
            pitfall_guards=tuple(pitfall_guards),
            preferred_methods=tuple(preferred_methods),
            applied_item_ids=tuple(applied_ids),
            char_count=used_chars,
        )
