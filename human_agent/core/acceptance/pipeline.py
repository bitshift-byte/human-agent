"""Unified 3-layer acceptance pipeline (L1 invariants -> L2 contracts -> L3 judge)."""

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

from .contracts_engine import evaluate_explicit_contracts
from .invariants import evaluate_invariants
from .judge_protocol import aggregate_outcome, effective_judge_criteria, select_tier
from .packs import VerifierPackRegistry

logger = logging.getLogger(__name__)
_SOURCE_EXTS = (".csv", ".json", ".md", ".txt", ".log", ".tsv", ".py", ".yaml", ".yml")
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
    """Orchestrates L1 hard facts, L2 explicit contracts, and L3 read-only semantic judge."""

    def __init__(
        self,
        *,
        read_bytes: Callable[[str], bytes | None],
        judge: VerifierAgentPort | None = None,
        packs: VerifierPackRegistry | None = None,
        judge_enabled: bool = True,
        judge_timeout_s: int = 60,
    ) -> None:
        self._read_bytes = read_bytes
        self._judge = judge
        self._packs = packs
        self._judge_enabled = judge_enabled
        self._judge_timeout_s = max(10, int(judge_timeout_s))

    def _read_text(self, path: str) -> str | None:
        data = self._read_bytes(path)
        if data is None or b"\0" in data:
            return None
        try:
            return data.decode("utf-8-sig")
        except UnicodeError:
            return None

    async def evaluate(
        self,
        ticket: OrganTicket,
        result: OrganResult,
        *,
        source_digests: Mapping[str, str] | None = None,
    ) -> AcceptanceReceipt:
        root = ticket.root_task_id or ticket.task_id
        tier = select_tier(ticket, result)
        l1_items, manifest = evaluate_invariants(
            ticket, result, read_bytes=self._read_bytes, source_digests=source_digests,
        )
        items: list[CriterionVerdict] = list(l1_items)
        if aggregate_outcome(items) == "failed":
            return AcceptanceReceipt(
                root=root, tier=tier, outcome="failed", items=tuple(items),
                manifest=tuple(manifest),
            )

        l2_items = evaluate_explicit_contracts(
            ticket, result, read_text=self._read_text, packs=self._packs,
        )
        items.extend(l2_items)
        if aggregate_outcome(items) == "failed":
            return AcceptanceReceipt(
                root=root, tier=tier, outcome="failed", items=tuple(items),
                manifest=tuple(manifest),
            )

        judge_tokens: int | None = None
        judge_duration_ms: int | None = None
        if tier == 2 and self._judge is not None and self._judge_enabled and result.document_review is None:
            criteria = effective_judge_criteria(ticket)
            artifacts = tuple(dict.fromkeys(p for p in (result.artifact_paths or ()) if p))
            sources = extract_source_paths(ticket, artifacts)
            try:
                j_items, judge_tokens, judge_duration_ms = await self._judge.evaluate_criteria(
                    user_request=ticket.user_request or ticket.instruction,
                    criteria=criteria,
                    artifact_paths=artifacts,
                    source_paths=sources,
                    result_summary=result.deliverable_text or result.one_line_summary or "",
                    timeout_s=self._judge_timeout_s,
                    **({"execution_scope": ticket.execution_scope} if ticket.execution_scope is not None else {}),
                )
                items.extend(j_items)
            except Exception:
                logger.warning("Verifier judge failed unexpectedly for %s", root, exc_info=True)
                items.extend(
                    CriterionVerdict(c.id, "semantic", "unknown", c.severity, "独立验证眼暂不可用，降级为待核对。")
                    for c in criteria
                )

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
