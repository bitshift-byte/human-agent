"""Bounded proposals and observations. Neither accepts tool commands or verdicts."""

from typing import Literal

from pydantic import Field

from .cognition import Label, StrictModel


class TrialProposal(StrictModel):
    fact_id: Label
    template: Literal["report_order", "factorial", "amount_unit"]


class TrialRound(StrictModel):
    round: int = Field(ge=1, le=3)
    # AA, BA, AB, BB in canonical order, independent of actual execution order.
    order: list[int] = Field(min_length=4, max_length=4)
    values: list[int] = Field(min_length=4, max_length=4)
    control: int = Field(gt=0, le=1_000_000)
    checks: int = Field(gt=0, le=1_000_000)
    failures: int = Field(ge=0, le=1_000_000)


class HypothesisProposal(StrictModel):
    cause: Label
    metric: Label
    control: Label
    probe: Label
    refute: Label
    alternative: Label
    requires: list[Label] = Field(min_length=1, max_length=8)
