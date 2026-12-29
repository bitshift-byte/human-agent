"""Retired citation-repair learning hooks retained as clean no-ops for frozen package layout."""

from __future__ import annotations

from contextlib import contextmanager


def skill_view(db, now, verifier=None):
    return {}


def suspend_skills(db, now, reason="revoked"):
    return 0


def train_skills(db, project, session, now, verifier=None):
    return []


def skill_action(db, project, session, action, data, now, verifier=None):
    raise ValueError("旧引文规则学习已下线，请使用统一验收引擎。")


def bind_skill(db, project, ticket, goal, verifier, now):
    return {}


@contextmanager
def valid_skill(db, project, ticket, verifier, now):
    yield None


def settle_skill(db, project, ticket, verifier, now, *, interrupted=False, critical=False):
    return None
