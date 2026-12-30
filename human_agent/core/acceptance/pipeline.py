"""Keep execution receipts separate from the independent content decision."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from human_agent.contracts import (
    AcceptanceReceipt,
    CriterionVerdict,
    OrganResult,
    OrganTicket,
)
from human_agent.ports import VerifierAgentPort

from .invariants import evaluate_invariants
from .judge_protocol import aggregate_outcome, effective_judge_criteria, select_tier

logger = logging.getLogger(__name__)
_SOURCE_EXTS = (
    ".csv", ".json", ".md", ".txt", ".log", ".tsv", ".py", ".yaml", ".yml",
    ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".sql", ".toml", ".xml", ".html", ".sh", ".ini", ".cfg",
)
_PATH_BOUNDARY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./-")


def _is_path_token_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_./-"


def _scan_source_paths(raw: str) -> list[str]:
    if not raw:
        return []
    lower = raw.lower()
    length = len(raw)
    hits: list[tuple[int, str]] = []
    seen_spans: set[tuple[int, int]] = set()
    for ext in _SOURCE_EXTS:
        elen = len(ext)
        search_from = 0
        while True:
            idx = lower.find(ext, search_from)
            if idx == -1:
                break
            end = idx + elen
            search_from = idx + 1
            if end < length and raw[end] in _PATH_BOUNDARY_CHARS:
                continue
            start = idx
            while start > 0 and _is_path_token_char(raw[start - 1]):
                start -= 1
            if start >= idx:
                continue
            cand = raw[start:end]
            if cand.startswith("/") or "//" in cand:
                continue
            if (start, end) not in seen_spans:
                seen_spans.add((start, end))
                hits.append((start, cand))
    hits.sort(key=lambda item: item[0])
    return [cand for _, cand in hits]


def extract_source_paths(ticket: OrganTicket, artifact_paths: tuple[str, ...]) -> tuple[str, ...]:
    excluded = set(artifact_paths) | {p.replace("app-artifacts/", "data/artifacts/", 1) for p in artifact_paths}
    candidates: list[str] = []
    for raw in (ticket.source_needed or "", ticket.user_request or ""):
        for match in _scan_source_paths(raw):
            norm = match.lstrip("/")
            if norm not in excluded and norm not in candidates and not any(part.startswith(".") for part in norm.split("/")):
                candidates.append(norm)
    return tuple(candidates[:8])


class AcceptancePipeline:
    """An execution receipt alone never verifies the quality of a deliverable."""

    def __init__(
        self,
        *,
        read_bytes: Callable[[str], bytes | None],
        judge: VerifierAgentPort | None = None,
        judge_enabled: bool = True,
        judge_timeout_s: int = 60,
    ) -> None:
        self._read_bytes = read_bytes
        self._judge = judge
        self._judge_enabled = judge_enabled
        self._judge_timeout_s = max(10, int(judge_timeout_s))

    async def evaluate(
        self,
        ticket: OrganTicket,
        result: OrganResult,
        *,
        source_digests: Mapping[str, str] | None = None,
    ) -> AcceptanceReceipt:
        root = ticket.root_task_id or ticket.task_id
        tier = select_tier(ticket, result)
        if ((result.task_id, result.organ_id) != (ticket.task_id, ticket.organ_id)
                or result.spinal_violation or result.approval_denied or result.needs_input
                or result.baseline_approved is False or result.merge_approved is False or not result.success):
            return AcceptanceReceipt(root=root, tier=tier, outcome="unknown", items=(
                CriterionVerdict("execution", "facts", "unknown", "hard", "任务未完成、未授权或回执不属于本次执行。"),
            ))
        before: dict[str, bytes | None] = {}

        def snapshot(path: str) -> bytes | None:
            if path not in before:
                before[path] = self._read_bytes(path)
            return before[path]

        l1_items, manifest = evaluate_invariants(
            ticket, result, read_bytes=snapshot, source_digests=source_digests,
        )
        items: list[CriterionVerdict] = list(l1_items)
        if aggregate_outcome(items) == "failed":
            return AcceptanceReceipt(
                root=root, tier=tier, outcome="failed", items=tuple(items),
                manifest=tuple(manifest),
            )

        judge_tokens: int | None = None
        judge_duration_ms: int | None = None
        if tier == 2:
            criteria = effective_judge_criteria(ticket)
            if ticket.expected_result == "code_change":
                paths = tuple(result.changed_files or ())
            else:
                paths = tuple(
                    p for p in (result.artifact_paths or ())
                    if p and p.rsplit("/", 1)[-1] != f"{result.task_id}_changes.patch"
                )
            artifacts = tuple(dict.fromkeys(p for p in paths if p))
            # Frozen inputs (source_digests) and explicitly declared source_needed paths require valid readbacks.
            # Multi-path source_needed lines (e.g. comma/space-separated) are split into individual paths first.
            pinned_sources = tuple(source_digests or ())
            excluded_artifacts = set(artifacts) | {
                p.replace("app-artifacts/", "data/artifacts/", 1) for p in artifacts
            }
            declared: list[str] = []
            for raw_line in (ticket.source_needed or "").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                scanned = _scan_source_paths(line)
                if scanned:
                    for p in scanned:
                        norm = p.lstrip("/")
                        if norm not in excluded_artifacts and norm not in declared and not any(part.startswith(".") for part in norm.split("/")):
                            declared.append(norm)
                elif (line.lower().endswith(_SOURCE_EXTS)
                        and line not in excluded_artifacts
                        and not line.startswith(("/", "http://", "https://"))
                        and all(_is_path_token_char(ch) or ch == " " for ch in line)):
                    declared.append(line)
            sources = tuple(dict.fromkeys([*pinned_sources, *declared]))
            if not sources:
                # Fallback to prose-mentioned paths ONLY when they actually exist on disk.
                prose_sources: list[str] = []
                for p in extract_source_paths(ticket, artifacts):
                    data = before[p] if p in before else self._read_bytes(p)
                    if data is not None:
                        before[p] = data
                        prose_sources.append(p)
                sources = tuple(prose_sources)
            for path in (*artifacts, *sources):
                snapshot(path)
            summary_parts: list[str] = []
            primary_summary = (result.deliverable_text or result.one_line_summary or "").strip()
            if primary_summary:
                summary_parts.append(primary_summary)
            if result.changed_files:
                summary_parts.append("变更文件：" + ", ".join(result.changed_files[:12]))
            if ticket.verify_command:
                summary_parts.append(f"验证命令：`{ticket.verify_command}` (exit_code={result.verification_exit_code})")
            if result.verification_message and result.verification_message.strip():
                summary_parts.append("验证输出摘要：\n" + result.verification_message.strip()[:1200])
            enriched_summary = "\n\n".join(summary_parts)
            reviewed = ()
            if self._judge_enabled and self._judge is not None and None not in before.values():
                try:
                    reviewed, judge_tokens, judge_duration_ms = await self._judge.evaluate_criteria(
                        user_request=ticket.user_request or ticket.instruction,
                        criteria=criteria,
                        artifact_paths=artifacts,
                        source_paths=sources,
                        result_summary=enriched_summary,
                        timeout_s=self._judge_timeout_s,
                        **({"execution_scope": ticket.execution_scope} if ticket.execution_scope is not None else {}),
                    )
                except Exception as exc:
                    logger.warning("Independent review unavailable for %s (%s)", root, type(exc).__name__)
            if any(data is None or self._read_bytes(path) != data for path, data in before.items()):
                reviewed = ()
            for spec in criteria:
                matches = [item for item in reviewed if item.criterion_id == spec.id]
                if (len(matches) != 1 or matches[0].layer != "semantic"
                        or matches[0].severity != spec.severity
                        or (matches[0].status != "unknown" and not matches[0].evidence.strip())):
                    items.append(CriterionVerdict(spec.id, "semantic", "unknown", spec.severity,
                                                  "缺少同版本的独立复核依据，请人工验收。"))
                else:
                    items.append(matches[0])

        outcome = aggregate_outcome(items)
        return AcceptanceReceipt(
            root=root,
            tier=tier,
            outcome=outcome,
            items=tuple(items),
            manifest=tuple(manifest),
            judge_tokens=judge_tokens,
            judge_duration_ms=judge_duration_ms,
        )

    @staticmethod
    def build_repair_instruction(ticket: OrganTicket, receipt: AcceptanceReceipt) -> str:
        """Build a concise, targeted repair instruction from grounded hard failures."""
        return (
            "独立验收发现以下具体问题，请仅修正这些问题并重新保存目标文件：\n"
            f"{receipt.repair_hint}\n\n"
            "修复后确认输出文件完整、准确，且不要修改原始输入材料。\n"
            f"原任务要求：{ticket.user_request[:1500]}"
        )
