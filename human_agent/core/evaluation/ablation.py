"""Three-arm paired ablation evaluator for pre-dispatch intuition & non-regression patching."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from human_agent.contracts import (
    IntuitionPack,
    ProceduralKnowledgeItem,
    TargetedReplacement,
    VerificationContract,
    estimate_text_tokens,
)
from human_agent.core.acceptance import (
    apply_targeted_patch,
    evaluate_contract,
    verify_non_regression_patch,
)
from human_agent.core.cognition import PreDispatchIntuitionCompiler


@dataclass(frozen=True, slots=True)
class AblationTaskCase:
    """One synthetic benchmark task with separate first-draft outputs under bare vs intuition prompts."""

    case_id: str
    task_kind: str
    query: str
    contract: VerificationContract
    bare_first_draft: str
    intuition_first_draft: str
    repair_replacements: tuple[TargetedReplacement, ...] = ()
    knowledge_items: tuple[ProceduralKnowledgeItem, ...] = ()
    failure_counts: dict[str, int] | None = None
    sources: dict[str, str] | None = None
    regressing_draft: str = ""


@dataclass(frozen=True, slots=True)
class AblationArmResult:
    arm: str
    total_cases: int
    first_pass_count: int
    final_pass_count: int
    repair_triggered_count: int
    regression_blocked_count: int
    avg_prompt_chars: float
    avg_prompt_tokens: float

    @property
    def first_pass_rate(self) -> float:
        return round(self.first_pass_count / self.total_cases, 4) if self.total_cases else 0.0

    @property
    def final_pass_rate(self) -> float:
        return round(self.final_pass_count / self.total_cases, 4) if self.total_cases else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "total_cases": self.total_cases,
            "first_pass_count": self.first_pass_count,
            "first_pass_rate": self.first_pass_rate,
            "final_pass_count": self.final_pass_count,
            "final_pass_rate": self.final_pass_rate,
            "repair_triggered_count": self.repair_triggered_count,
            "regression_blocked_count": self.regression_blocked_count,
            "avg_prompt_chars": self.avg_prompt_chars,
            "avg_prompt_tokens": self.avg_prompt_tokens,
        }


@dataclass(frozen=True, slots=True)
class AblationComparison:
    evidence_kind: str
    arms: dict[str, AblationArmResult]
    deltas: dict[str, float]
    per_case: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_kind": self.evidence_kind,
            "note": "合成对照基准，用于验证机制链路与回归防护，不代表真实生产 30 天收益。",
            "arms": {k: v.to_dict() for k, v in self.arms.items()},
            "deltas": dict(self.deltas),
            "per_case": list(self.per_case),
        }


def _passed(rows: Sequence[dict[str, Any]]) -> bool:
    return bool(rows) and all(r["status"] == "passed" for r in rows)


def run_intuition_ablation(
    cases: Sequence[AblationTaskCase],
    *,
    compiler: PreDispatchIntuitionCompiler | None = None,
) -> AblationComparison:
    """Compare bare_baseline vs post_hoc_only vs intuition_full on paired cases."""
    comp = compiler or PreDispatchIntuitionCompiler()
    stats = {
        arm: {"first": 0, "final": 0, "repair": 0, "blocked": 0, "chars": 0, "tokens": 0}
        for arm in ("bare_baseline", "post_hoc_only", "intuition_full")
    }
    per_case: list[dict[str, Any]] = []

    for case in cases:
        bare_rows = evaluate_contract(case.contract, text=case.bare_first_draft, sources=case.sources)
        bare_ok = _passed(bare_rows)

        # Arm 1: bare_baseline
        if bare_ok:
            stats["bare_baseline"]["first"] += 1
            stats["bare_baseline"]["final"] += 1

        # Arm 2: post_hoc_only (contract + targeted non-regression patch)
        post_final = bare_ok
        post_repaired = False
        post_blocked = False
        if bare_ok:
            stats["post_hoc_only"]["first"] += 1
        elif case.repair_replacements:
            post_repaired = True
            candidate = apply_targeted_patch(case.bare_first_draft, case.repair_replacements)
            if candidate is not None:
                ok, _, _ = verify_non_regression_patch(
                    case.contract, case.bare_first_draft, candidate, sources=case.sources
                )
                post_final = ok
        if case.regressing_draft:
            ok_reg, _, regressed = verify_non_regression_patch(
                case.contract, case.intuition_first_draft, case.regressing_draft, sources=case.sources
            )
            if not ok_reg and regressed:
                post_blocked = True
        if post_final:
            stats["post_hoc_only"]["final"] += 1
        stats["post_hoc_only"]["repair"] += int(post_repaired)
        stats["post_hoc_only"]["blocked"] += int(post_blocked)

        # Arm 3: intuition_full (pre-dispatch intuition + contract + non-regression patch)
        pack: IntuitionPack = comp.compile(
            query=case.query,
            knowledge_items=case.knowledge_items,
            failure_counts=case.failure_counts,
            task_kind=case.task_kind,
        )
        block = pack.render_prompt_block()
        stats["intuition_full"]["chars"] += len(block)
        stats["intuition_full"]["tokens"] += estimate_text_tokens(block) if block else 0

        full_rows = evaluate_contract(case.contract, text=case.intuition_first_draft, sources=case.sources)
        full_first = _passed(full_rows)
        full_final = full_first
        full_repaired = False
        if full_first:
            stats["intuition_full"]["first"] += 1
        elif case.repair_replacements:
            full_repaired = True
            candidate = apply_targeted_patch(case.intuition_first_draft, case.repair_replacements)
            if candidate is not None:
                ok, _, _ = verify_non_regression_patch(
                    case.contract, case.intuition_first_draft, candidate, sources=case.sources
                )
                full_final = ok
        if full_final:
            stats["intuition_full"]["final"] += 1
        stats["intuition_full"]["repair"] += int(full_repaired)
        stats["intuition_full"]["blocked"] += int(post_blocked)

        per_case.append(
            {
                "case_id": case.case_id,
                "bare_first_pass": bare_ok,
                "post_hoc_final_pass": post_final,
                "intuition_first_pass": full_first,
                "intuition_final_pass": full_final,
                "intuition_chars": len(block),
                "applied_item_ids": list(pack.applied_item_ids),
                "regression_blocked": post_blocked,
            }
        )

    total = len(cases)
    arms: dict[str, AblationArmResult] = {}
    for arm, row in stats.items():
        arms[arm] = AblationArmResult(
            arm=arm,
            total_cases=total,
            first_pass_count=row["first"],
            final_pass_count=row["final"],
            repair_triggered_count=row["repair"],
            regression_blocked_count=row["blocked"],
            avg_prompt_chars=round(row["chars"] / total, 2) if total else 0.0,
            avg_prompt_tokens=round(row["tokens"] / total, 2) if total else 0.0,
        )

    deltas = {
        "intuition_vs_bare_first_pass": round(
            arms["intuition_full"].first_pass_rate - arms["bare_baseline"].first_pass_rate, 4
        ),
        "intuition_vs_post_hoc_first_pass": round(
            arms["intuition_full"].first_pass_rate - arms["post_hoc_only"].first_pass_rate, 4
        ),
        "intuition_vs_bare_final_pass": round(
            arms["intuition_full"].final_pass_rate - arms["bare_baseline"].final_pass_rate, 4
        ),
        "post_hoc_vs_bare_final_pass": round(
            arms["post_hoc_only"].final_pass_rate - arms["bare_baseline"].final_pass_rate, 4
        ),
    }

    return AblationComparison(
        evidence_kind="synthetic_paired_ablation",
        arms=arms,
        deltas=deltas,
        per_case=tuple(per_case),
    )
