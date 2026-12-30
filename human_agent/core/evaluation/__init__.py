"""Aggregate observations and compare repeated fixed-task runs."""

from .contracts_engine import compile_contract_from_text, evaluate_explicit_contracts
from .packs import (
    VerifierPackRegistry,
    apply_targeted_patch,
    evaluate_contract,
    verify_non_regression_patch,
)
from .advanced_review import Enrollment, Receipt, Registration, register_review, blind_packet, disputes, score_reviews, sign_review
from .advanced import Phase6, evaluate_phase6
from .metrics import TARGETS, compare, skill_accuracy, summarize, summarize_costs
from .phase5_pair import import_phase5
from .phase5 import PHASE5_TARGETS, goal_costs, phase5_metrics
from .phase67 import Audit67, Study67, evaluate67, registration67
from .phase78 import evaluate78
from .phase78_records import Audit78, Prior78, Study78, gates78, registration78, variant78
from .protocol67 import ReplayMaterial, ReplayPlan, replay_slots, review_pilot, sign67, verify67
from .paired import GROUPS, fingerprint, import_pair
from .ablation import AblationArmResult, AblationComparison, AblationTaskCase, run_intuition_ablation
from .trace_stats import build_trace_tree, group_events_into_traces, summarize_traces

__all__ = [
    "VerifierPackRegistry",
    "apply_targeted_patch",
    "evaluate_contract",
    "verify_non_regression_patch",
    "evaluate_explicit_contracts",
    "compile_contract_from_text",
    "AblationArmResult", "AblationComparison", "AblationTaskCase", "run_intuition_ablation",
    "build_trace_tree", "group_events_into_traces", "summarize_traces",
    "Enrollment", "Receipt", "Registration", "register_review", "blind_packet", "disputes", "score_reviews", "sign_review",
    "Audit67", "Study67", "evaluate67", "registration67",
    "Audit78", "Prior78", "Study78", "gates78", "evaluate78", "registration78", "variant78",
    "ReplayMaterial", "ReplayPlan", "replay_slots", "review_pilot", "sign67", "verify67",
    "Phase6", "evaluate_phase6",
    "import_phase5", "PHASE5_TARGETS", "goal_costs", "phase5_metrics",
    "GROUPS", "TARGETS", "compare", "fingerprint", "import_pair", "skill_accuracy", "summarize", "summarize_costs",
]
