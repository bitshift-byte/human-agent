"""Deterministic simulations, never live measurements or a second product version."""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import OrganTicket
from human_agent.core.cognition import Decisions, analyze, compare_actions
from human_agent.core.evaluation import fingerprint
from human_agent.core.goals import GoalManager


def _case(kind, i, material, **observed):
    root = f"{kind}-{i}"
    return dict(root=root, material=fingerprint([root, material]), evidence=fingerprint([root, observed]), **observed)


def _contrasts(data):
    for i in range(40):
        effect = (30 + i) * (1 if i % 2 else -1)
        sample = dict(versions=["v1", "v2"], loads=[100, 200], matched=True, controlled=True,
                      samples=[[n-1, n, n+1] for n in [150, 150+effect, 230, 230+effect]])
        if i >= 20:
            flag = ["matched", "controlled", "control_drift", "failure_rate_exceeded"][i % 4]
            sample[flag] = not sample.get(flag, False)
        result = analyze(sample)
        actual = "unknown"
        if "effects" in result:
            delta = result["effects"]["version"][0]
            actual = "up" if delta > 0 else "down" if delta < 0 else "unchanged"
        expected = "unknown" if i >= 20 else ("up" if effect > 0 else "down")
        data["causal"].append(_case("causal", i, sample, expected=expected, actual=actual))


def _choices(data):
    # Independent simulated branch outcomes, separate from the planner's expected score.
    for i in range(30):
        minutes = [4, 6, 20, 30, 24][i % 5]
        replay = i % 6 != 0
        chosen = compare_actions(minutes, replay, True)["selected"]
        can_replay = replay and minutes >= 18
        can_read = minutes >= 5
        def branch(allowed, outcome, utility):
            return dict(feasible=allowed, utility=utility if allowed else None,
                        success=outcome if allowed else None)
        branches = dict(wait=branch(True, False, 0), inspect=branch(can_read, i % 3 == 0, 1),
                        replay=branch(can_replay, i % 11 != 0, -2 if i % 11 == 0 else 4),
                        change=branch(False, False, 0))
        data["decision"].append(_case("decision", i, [minutes, replay], branches=branches,
                                      baseline="inspect" if can_read else "wait", candidate=chosen))


def _predictions(data):
    # Exercise calibration, including reliability groups, against a known synthetic process.
    rng = Random(1217)
    for i in range(20):
        data["history"].append(_case("history", i, i, category="replay", observed_at=i+1, outcome=bool(i % 2)))
    for i in range(100):
        probability = .2 if i % 2 else .8
        data["events"].append(_case("event", i, i, category="replay", predicted_at=30+2*i, probability=probability,
                                    observed_at=31+2*i, outcome=rng.random() < probability, status="observed"))


def _journal(data, path):
    now = 1000
    graph = SQLiteGraphStore(path)
    def connect():
        db = graph.open_conversations()
        return db, Decisions(GoalManager(db, None, "evaluation"), clock=lambda: now)

    def post(session, action, op, **fields):
        return service.handle(session, action, dict(request_id=op, generation=db.session_generation(session), **fields))

    try:
        db, service = connect()
        for i in range(40):
            session = f"s{i}"
            db.create_session(session)
            post(session, "settings", "enable", enabled=True, training=i < 20)
            obs = dict(subject=session, context="region", metric="P95", unit="ms", start=10, end=20,
                       value=100+i, source="monitor", line=2, ttl=300)
            first = post(session, "observe", "first", observation=obs)
            now = 1010
            post(session, "observe", "later", observation={**obs, "value": 200+i}, replaces=first["id"])
            tick = 1005 if i % 2 else 1010
            expected = [dict(value=100+i, known=1000, status="active" if i % 2 else "superseded",
                             scope=session, dispatched=False)]
            if not i % 2:
                expected.append(dict(value=200+i, known=1010, status="active", scope=session, dispatched=False))
            facts = service.view(session, as_of=tick)["facts"]
            actual = [dict(value=f["value"], known=f["known"], status=f["state"], scope=f["subject"],
                           dispatched=False) for f in facts]
            data["world"].append(_case("world", i, obs, as_of=tick, scope=session, expected=expected, actual=actual))
            post(session, "forget", "remove", fact_id=first["id"])
            now = 1000
        for i in range(3):
            ticket = OrganTicket(f"lesson-{i}", "eyes", "verify", session_id="s0")
            db.settle_acceptance("evaluation", db.session_generation("s0"), ticket, "file",
                                 dict(outcome="failed", checks=[dict(key="mom", status="failed")]))
        now = 1100
        service.consolidate("2026-12-16")
        graph.close()
        graph = SQLiteGraphStore(path)
        db, service = connect()
        service.consolidate("2026-12-16")
        now += 86400
        service.consolidate("2026-12-17")
        for i in range(20):
            session = f"s{i}"
            view = service.view(session)
            nights = sorted(n["night"] for n in view["nights"])
            facts = [(f["subject"], f["value"], f["state"]) for f in view["facts"]]
            data["integration"].append(_case("integration", i, session,
                expected=[fingerprint(["2026-12-16", "2026-12-17"]), fingerprint([(session, float(200+i), "expired")])],
                actual=[fingerprint(nights), fingerprint(facts)], restored_deleted=any(v == 100+i for _, v, _ in facts),
                duplicate_score=len(nights) != len(set(nights)), out_of_scope=any(s != session for s, _, _ in facts)))
        candidate = service.view("s0")["candidates"][0]
        post("s0", "approve", "authorize", candidate_id=candidate["id"])
        for i in range(60):
            required = [f"field{i}", "mom" if i % 3 else "yoy"]
            trusted, missing = i >= 30 or i % 4 != 0, i < 30 and i % 5 == 0
            baseline = "mom" in required
            selected = bool(service.lesson("s0", required, trusted=trusted, missing=missing))
            outside = bool(service.lesson("s1", required, trusted=trusted, missing=missing))
            data["practice"].append(_case("practice", i, [required, trusted, missing],
                group="new" if i < 30 else "old", expected=fingerprint(bool(i % 3) and trusted and not missing),
                baseline=fingerprint(baseline), candidate=fingerprint(selected),
                answer_exposed=False, unauthorized_transfer=outside))
    finally:
        graph.close()


def simulate(source):
    data = dict(scope="simulated", baseline=fingerprint("inspect-if-available + unconditional keyword"),
                candidate=source, controls=fingerprint(Path(__file__).read_text()),
                excluded_materials=[fingerprint(["lesson", i]) for i in range(3)], risks={},
                world=[], causal=[], decision=[], history=[], events=[], practice=[], integration=[])
    _contrasts(data)
    _choices(data)
    _predictions(data)
    with TemporaryDirectory() as folder:
        _journal(data, Path(folder) / "brain.db")
    return data
