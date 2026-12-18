"""Pure-core procedural skill distillation and admission gate rules."""

from .analyzer import evaluate_skill_candidates, extract_trace_evidence, sanitize_skill_id
from .matching import match_skill, method_fields, permitted_skill, template_ticket
from .verified import (
    DATE_CARD_RULE, growth_digest, growth_opportunity, procedure_digest, skill_outcome, template_method, verified_artifact, workflow_fixture,
)

__all__ = [
    "evaluate_skill_candidates",
    "extract_trace_evidence",
    "sanitize_skill_id",
    "DATE_CARD_RULE",
    "match_skill",
    "method_fields",
    "permitted_skill",
    "template_ticket",
    "template_method",
    "growth_digest",
    "growth_opportunity",
    "procedure_digest",
    "skill_outcome",
    "verified_artifact",
    "workflow_fixture",
]
