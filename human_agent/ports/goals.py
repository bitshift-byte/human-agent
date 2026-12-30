"""Planning only proposes text and bounded checks, never performs the actual work."""

from typing import Protocol

from human_agent.contracts import GoalPlan, SemanticReview


class GoalPlanner(Protocol):
    @property
    def consultation_model(self) -> str: ...
    async def probe_hypothesis(self, role: str, facts: list[dict]) -> dict: ...

    async def scrutinize(self, task: str, excerpt: str, sources: dict[str,str]) -> SemanticReview: ...

    async def propose_goal(self, title: str, completed: list[str], note: str) -> GoalPlan | None: ...
