"""Public entry points for the unified 3-layer acceptance engine."""

from .bundle import check, empty_test_run, source_group, test_evidence
from .contracts_engine import compile_contract_from_text, evaluate_explicit_contracts
from .invariants import evaluate_invariants
from .judge_protocol import (
    DEFAULT_JUDGE_CRITERION,
    aggregate_outcome,
    build_judge_prompt,
    effective_judge_criteria,
    parse_judge_verdicts,
    select_tier,
)
from .packs import (
    VerifierPackRegistry,
    apply_targeted_patch,
    evaluate_contract,
    verify_non_regression_patch,
)
from .pipeline import AcceptancePipeline, extract_source_paths
from .regression import regression_checks

__all__ = [
    "AcceptancePipeline",
    "DEFAULT_JUDGE_CRITERION",
    "VerifierPackRegistry",
    "aggregate_outcome",
    "apply_targeted_patch",
    "build_judge_prompt",
    "check",
    "compile_contract_from_text",
    "effective_judge_criteria",
    "empty_test_run",
    "evaluate_contract",
    "evaluate_explicit_contracts",
    "evaluate_invariants",
    "extract_source_paths",
    "parse_judge_verdicts",
    "regression_checks",
    "select_tier",
    "source_group",
    "test_evidence",
    "verify_non_regression_patch",
]
