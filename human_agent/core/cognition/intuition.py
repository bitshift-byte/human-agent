"""System 2 -> System 1 pre-dispatch intuition compiler."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

from human_agent.contracts import IntuitionPack, ProceduralKnowledgeItem

from .knowledge_index import UnifiedKnowledgeIndex

CHECK_KEY_GUARDS: dict[str, str] = {
    "citation": "引用原文时逐行核对来源路径与行号。",
    "date": "日期必须来自唯一原文并核对格式。",
    "number": "数值须核对对象、期间、数量级与单位。",
    "mom": "环比须核对本期与上期唯一键及同单位。",
    "yoy": "同比须核对上年同月可比基期。",
    "mom_precision": "逐行检查环比列，按要求保留一位小数，包括末尾的零。",
    "yoy_precision": "逐行检查同比列，按要求保留一位小数，包括末尾的零。",
    "messages": "时序图须逐条清点消息数量并与正文总数一致。",
    "message_arrows": "按原始消息顺序逐条核对发送方、接收方及箭头的方向和虚实。",
    "phase_mapping": "按有效消息重新编号，逐段核对阶段名与起止步骤。",
    "diagram": "Mermaid 代码块须闭合且语法合法。",
    "orders": "订单须按订单号核对重复、缺漏与单位换算。",
    "order_rank": "按订单号回查原始 rank，以整数核对指定的排序方向。",
    "structure": "严格核对要求的行数、标题与章节结构。",
    "scope": "仅修改批准范围内的文件。",
    "tests": "提交前核对测试命令退出码与实际断言。",
    "json_keys": "JSON 输出须合法并包含全部必填键。",
    "csv_schema": "CSV 输出须包含要求表头列与数据行。",
    "python_ast_symbols": "Python 产物须语法合法并保留要求的类与函数。",
}


_CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"})
_CODE_TASK_KINDS = frozenset({"code", "code_change", "tests", "verify", "command"})
_DOC_CITATION_CUES = ("引用", "原文", "行号", "来源", "cite", "citation", "月报", "报告")
_DOC_DATE_CUES = ("日期", "时间", "月份", "date", "月报", "周报", "报告")
_DOC_NUMBER_CUES = ("数值", "金额", "数量", "统计", "汇总", "同比", "环比", "月报", "报告", "sales", "metric")


def _extract_dot_suffixes(text: str) -> set[str]:
    found: set[str] = set()
    n = len(text)
    pos = 0
    while True:
        idx = text.find(".", pos)
        if idx == -1:
            break
        end = idx + 1
        while end < n and text[end].isascii() and text[end].isalnum():
            end += 1
        length = end - (idx + 1)
        if 1 <= length <= 8 and (end == n or not (text[end].isascii() and (text[end].isalnum() or text[end] == "_"))):
            found.add(f".{text[idx + 1 : end].lower()}")
        pos = idx + 1
    return found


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
    suffixes.update(_extract_dot_suffixes(q))
    is_pure_code = (kind in _CODE_TASK_KINDS) or (bool(suffixes) and suffixes <= _CODE_SUFFIXES)

    if key == "json_keys":
        return ".json" in suffixes or "json" in q
    if key == "csv_schema":
        return ".csv" in suffixes or "csv" in q or "表格" in q
    if key == "python_ast_symbols":
        return ".py" in suffixes or "python" in q or ".py" in q or "ast" in q
    if key in ("diagram", "messages", "message_arrows", "phase_mapping"):
        return any(tok in q for tok in ("mermaid", "时序图", "流程图", "diagram"))
    if key == "order_rank":
        return any(tok in q for tok in ("订单", "order", "rank"))
    if key in ("mom_precision", "yoy_precision"):
        return ("环比" if key == "mom_precision" else "同比") in q
    if key == "orders":
        return "订单" in q or "order" in q
    if key in ("mom", "yoy"):
        return any(tok in q for tok in ("环比", "同比", "月报"))
    if key == "citation":
        return not is_pure_code or any(tok in q for tok in _DOC_CITATION_CUES)
    if key == "date":
        return not is_pure_code or any(tok in q for tok in _DOC_DATE_CUES)
    if key == "number":
        return not is_pure_code or any(tok in q for tok in _DOC_NUMBER_CUES)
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

    @staticmethod
    def corrective_prompt(keys: Sequence[str]) -> str:
        """Current-attempt checks only. Never replay model text or execute a suggested action."""
        reminders = [CHECK_KEY_GUARDS[key] for key in dict.fromkeys(keys) if key in CHECK_KEY_GUARDS]
        return "本次返工请复核下列项目\n" + "\n".join(reminders[:3]) if reminders else ""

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
                guard = CHECK_KEY_GUARDS.get(key) or f"近期 {key} 检查失败 {count} 次，提交前请重点复核。"
                _append(pitfall_guards, guard, f"failure:{key}")

        return IntuitionPack(
            check_before_submit=tuple(check_before_submit),
            pitfall_guards=tuple(pitfall_guards),
            preferred_methods=tuple(preferred_methods),
            applied_item_ids=tuple(applied_ids),
            char_count=used_chars,
        )
