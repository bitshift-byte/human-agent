"""Turn-local state transitions. Background completions must never steal focus."""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from human_agent.contracts import BrainState, DesktopSnapshot, NeuronType, OrganTicket

if TYPE_CHECKING:
    from .brain_loop import SupervisorBrain


class CognitiveLoop:
    def __init__(self, brain: SupervisorBrain):
        self.brain = brain

    def focus(self, desktop: DesktopSnapshot, session: str | None, request: str) -> None:
        context = self.brain._context(session)
        context.focus = BrainState(
            request_id=request, topic_id=desktop.topic_id,
            goal=(desktop.current_goal or desktop.current_input)[:160], phase="deciding",
            active_ids=tuple(node.neuron.neuron_id for node in desktop.lit_neurons),
            concepts=tuple(node.neuron.neuron_id for node in desktop.lit_neurons
                           if node.neuron.neuron_type == NeuronType.CONCEPT),
            recalled=len(desktop.recalled_notes),
            used_tokens=((desktop.consciousness_frame or {}).get("budget") or {}).get("used_total"),
        )

    def _current(self, session):
        return self.brain._contexts.get(session) if session else self.brain._default_context

    def snapshot(self, session):
        context = self._current(session)
        if context is None and session and self.brain._conversations:
            if self.brain._conversations.get_context(session):
                context = self.brain._context(session)
        if not context or not context.focus:
            return {}
        state = asdict(context.focus)
        state["pending"] = [
            {"root": task.task_id, "phase": task.status, "topic": task.topic_id}
            for task in self.brain._active_tasks.values() if task.session_id == session
        ]
        return state

    def reply(self, payload):
        context = self._current(payload.get("session_id"))
        if (context and context.focus and context.focus.request_id == payload.get("reply_to")
                and context.focus.phase == "deciding"):
            phase = "interrupted" if payload.get("interrupted") else "failed" if payload.get("failed") else "answered"
            context.focus = replace(context.focus, phase=phase)

    def advance(self, ticket: OrganTicket, phase: str, **changes) -> None:
        context = self._current(ticket.session_id)
        if not context or not (state := context.focus) or state.request_id != ticket.request_id:
            return
        root = ticket.root_task_id or ticket.task_id
        if state.root and root != state.root:
            return
        if phase not in ("held", "running") and state.attempt and state.attempt != ticket.task_id:
            return
        prediction = ticket.routing.get("delivery", {}).get("prediction", {})
        context.focus = replace(
            state, phase=phase, root=root, attempt=ticket.task_id, organ=ticket.organ_id,
            expected=tuple(prediction.get("required") or [ticket.expected_result]),
            risks=tuple(prediction.get("guards", {})), **changes,
        )
