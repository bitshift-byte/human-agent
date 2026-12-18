"""Bounded plans are proposals. Only the local state machine can attach receipts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from .graph_models import utc_now_iso


class ProposedStep(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    instruction: str = Field(min_length=1, max_length=500)
    acceptance: str = Field(min_length=1, max_length=240)
    artifact: str = Field(default="", max_length=240)
    contains: str = Field(default="", max_length=120)

    @field_validator("artifact")
    @classmethod
    def relative_target(cls, value: str) -> str:
        if value and (any(part in {"", ".", ".."} for part in value.split("/"))
                      or any(c in value for c in "\\:\0\n\r")):
            raise ValueError("验收文件应为工作区相对路径。")
        return value

    @model_validator(mode="after")
    def check_proof(self):
        if self.contains and not self.artifact:
            raise ValueError("内容核验需要指定文件。")
        return self


class GoalPlan(BaseModel):
    _planning_tokens: int | None = PrivateAttr(default=None)
    model_config = ConfigDict(extra="forbid")
    steps: list[ProposedStep] = Field(min_length=1, max_length=8)

    @field_validator("steps")
    @classmethod
    def distinct(cls, items: list[ProposedStep]) -> list[ProposedStep]:
        if len({s.instruction.casefold() for s in items}) != len(items):
            raise ValueError("计划中有重复步骤。")
        return items


class GoalStep(ProposedStep):
    status: Literal["ready", "running", "review", "blocked", "done"] = "ready"
    evidence: str = ""
    request_id: str = ""
    attempts: int = 0
    requirements: dict = Field(default_factory=dict)
    audit: dict = Field(default_factory=dict)
    step_key: str = ""
    planning_tokens: int | None = None


class LongTermGoal(BaseModel):
    goal_id: str
    session_id: str
    project_key: str
    title: str
    revision: int = 0
    budget: dict[str, int] = Field(default_factory=dict)
    semantic_review: bool = False
    status: Literal["active", "running", "paused", "blocked", "completed", "cancelled"] = "active"
    steps: list[GoalStep]
    inflight: str = ""
    auto: bool = False
    allow_repair: bool = False
    note: str = ""
    source: Literal["model", "manual", "offline"] = "model"
    updated_at: str = Field(default_factory=utc_now_iso)
    history: list[str] = Field(default_factory=list)

    @property
    def current(self) -> GoalStep | None:
        return next((s for s in self.steps if s.status != "done"), None)
