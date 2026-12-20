"""Public entry points for frozen requirements and deterministic checks."""

from .checks import evaluate, repair_field, repair_preview, suggest_repair
from .citations import (
    citation_fields, citation_gap, citation_pattern, citation_plan, citation_reviews, citation_scope,
    relocate_citation,
)
from .rehearsal import replay_failure, screen_unit
from .records import change_rate
from .regression import regression_checks
from .requirements import authorized_sources, compile_contract_from_text, compile_requirements

__all__ = [
    "authorized_sources", "change_rate", "citation_fields", "citation_gap", "citation_pattern",
    "citation_plan", "citation_reviews", "citation_scope", "compile_contract_from_text", "compile_requirements", "evaluate",
    "regression_checks", "relocate_citation", "repair_field", "repair_preview", "replay_failure",
    "screen_unit", "suggest_repair",
]

from .bundle import check, diagram_checks, order_checks, empty_test_run
__all__ += ["check", "diagram_checks", "order_checks", "empty_test_run"]
from .bundle import test_evidence
__all__ += ["test_evidence"]
from .packs import (
    VerifierPackRegistry,
    apply_targeted_patch,
    evaluate_contract,
    verify_non_regression_patch,
)
__all__ += [
    "VerifierPackRegistry",
    "apply_targeted_patch",
    "evaluate_contract",
    "verify_non_regression_patch",
]
