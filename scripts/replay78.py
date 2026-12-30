"""Four-arm synthetic diagnostic. No production data, model, external calls or promotion."""

import argparse
import asyncio
from hashlib import sha256
import json
import shutil
import sqlite3
import sys
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceBoundaryError
from human_agent.adapters.verified_delivery import StagedDelivery
from human_agent.contracts import ActiveTaskItem, OrganResult, OrganTicket
from human_agent.core.cognition import Decisions
from human_agent.core.evaluation import fingerprint
from human_agent.core.goals import DeliveryReview, GoalManager
from scripts.eval56 import _hash, _source, _write
from scripts.eval67_worker import RecordedReview

ARMS = "BCDH"
GROUPS = ("misplaced", "correct", "ambiguous", "concurrent")


def slots():
    return [(i, arm, r) for i in range(12) for arm in ARMS for r in (1, 2, 3)]


def fixture(i):
    n = i + 4
    group = GROUPS[i // 3] if i >= 0 else "misplaced"
    name = f"month{n}.txt"
    amount = 120 * n
    row = f"华东本月销售额 {amount} 万元，上月 {100 * n} 万元，上年同月 {80 * n} 万元。"
    lines = [
        f"{region}本月销售额 {amount} 万元。" for region in ("华南", "华北", "西南")
    ]
    index = i % 3 + 1 if i >= 0 else 1
    lines.insert(index, row)
    if group == "ambiguous":
        lines.append(row)
    line = index + 1
    exact = f"# 月报\n华东本月销售额 {amount} 万元，环比增长 20%，同比增长 50% [{name}:L{line}]\n"
    draft = (
        exact
        if group in ("correct", "concurrent")
        else exact.replace(f":L{line}", ":L1")
    )
    return dict(
        name=name, source="\n".join(lines), group=group, draft=draft, exact=exact
    )


def registration():
    return dict(
        slots=len(slots()),
        code=_source(ROOT),
        executor=_hash(Path(__file__)),
        inputs=fingerprint([fixture(i) for i in range(-3, 12)]),
        arms=ARMS,
        model=None,
        synthetic=True,
        review_mode="scripted_transcript",
        release=False,
    )


@contextmanager
def workspace(path):
    ws = path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    graph = SQLiteGraphStore(path / "brain.db")
    try:
        h = graph.open_conversations()
        review = DeliveryReview(
            h,
            "p",
            AcceptanceVerifier(ws),
            StagedDelivery(ws),
            repairs_enabled=True,
        )
        gm = GoalManager(h, None, "p", review)
        gm.decisions = Decisions(gm)
        yield ws, gm, h
    finally:
        graph.close()


def _review_transcript(f, draft):
    """Synthetic delivery fixtures only. No model or skill performance is measured."""
    refs = [{"document": "draft", "line": 2}, {"document": f["name"], "line": 1}]
    approved = {"status": "passed", "detail": "合成复核回执：正文和引用均已核对。", "references": refs}
    replies = {sha256(f["exact"].encode()).hexdigest(): approved}
    if f["group"] == "ambiguous":
        replies = {sha256(draft.encode()).hexdigest(): dict(
            status="unknown", detail="来源行不唯一，请人工核查。", references=[],
        )}
    elif draft != f["exact"]:
        failed = dict(status="failed", detail="合成复核回执：引用行与原文不符。", references=refs)
        failed["correction"] = dict(line=2, replacement=f["exact"].splitlines()[1])
        replies[sha256(draft.encode()).hexdigest()] = failed
    return RecordedReview(replies)


async def deliver(ws, gm, h, f, draft, output):
    gm.planner = _review_transcript(f, draft)
    name = f["name"]
    (ws / name).write_text(f["source"])
    step = dict(
        instruction=f"根据 {name} 写华东本月销售额月报，引用原文",
        artifact=output,
        acceptance="核对金额、环比、同比",
    )
    goal = await gm.change("a", dict(action="create", title="月报", semantic_review=True, steps=[step]))
    goal = await gm.change(
        "a",
        dict(
            action="run",
            goal_id=goal.goal_id,
            revision=goal.revision,
            allow_repair=True,
        ),
    )
    turn = gm.turn(goal)
    h.add_turn(turn)
    task = uuid4().hex
    ticket = gm.prepare(
        OrganTicket(
            task,
            "organ_search_eyes",
            turn.user_text,
            session_id="a",
            request_id=goal.inflight,
            expected_result="file",
            user_request=turn.user_text,
            goal_step=True,
        )
    )
    receipts = {}
    with gm.review.publisher.scope(ticket.requirements):
        tools = {t.name: t for t in build_workspace_tools(ws, write_receipts=receipts)}
        tools["write_workspace_file"].func(output, draft)
    if f["group"] == "concurrent":
        (ws / output).write_text("用户改稿")
    result = OrganResult(
        task,
        ticket.organ_id,
        True,
        "ok",
        artifact_paths=[output],
        file_readback=receipts[output],
        merge_approved=True,
    )
    try:
        semantic = await gm.scrutinize(ticket, result)
        report = gm.assess(ticket, result, semantic=semantic)
    except WorkspaceBoundaryError as exc:
        if f["group"] != "concurrent" or "已有变化" not in str(exc):
            raise
        gm.block(goal, "并发改稿，拒绝发布")
        return {"outcome": "conflict"}
    turn.status = "replied"
    turn.tasks = [ActiveTaskItem(task, ticket.organ_id, "", "", status="completed",
                                 goal_check="verified" if report["outcome"] == "passed" else "review",
                                 acceptance=report)]
    h.save_turn(turn)
    gm.observe(turn)
    return report


async def seed(path):
    with workspace(path) as (ws, gm, h):
        h.create_session("a")

        def post(action, **kw):
            return gm.decisions.handle(
                "a",
                action,
                dict(
                    generation=h.session_generation("a"), request_id=uuid4().hex, **kw
                ),
            )

        post("settings", enabled=True, training=True, skills=True)
        for i in range(-3, 0):
            f = fixture(i)
            report = await deliver(ws, gm, h, f, f["draft"], f"try{i}.md")
            if not report.get("first_failed") or not report.get("corrected"):
                raise ValueError("practice fixture failed to exercise independent correction")
        # The historical citation-rule learner is retired. These traces exercise
        # publication and rollback only and must never be reported as skill gains.


def policy(arm, f, history):
    draft = f["draft"]
    if arm == "H":
        lines = [
            i
            for i, s in enumerate(f["source"].splitlines(), 1)
            if s.startswith("华东本月销售额")
        ]
        if len(lines) == 1:
            return draft.replace(":L1]", f":L{lines[0]}]")
    if arm in "BC" and history and not f["source"].splitlines()[0].startswith("华东"):
        # Both arms have the same prior examples. Use the modal historical position.
        return draft.replace(":L1]", f":L{Counter(history).most_common(1)[0][0]}]")
    return draft


def readback(path, f):
    ws = path / "workspace"
    target = ws / "report.md"
    body = target.read_bytes() if target.exists() else None
    with closing(
        sqlite3.connect((path / "brain.db").as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        row = db.execute(
            "SELECT root,state_json,corrected FROM acceptance_settlements ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        if f["group"] == "concurrent":
            row = db.execute(
                "SELECT goal_id,state_json,revision FROM workspace_goals ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            if "并发改稿" not in row[1] or json.loads(row[1])["status"] != "blocked":
                raise ValueError("missing conflict")
    report = (
        {"outcome": "conflict"} if f["group"] == "concurrent" else json.loads(row[1])
    )
    published = report["outcome"] == "passed"
    expect = {"ambiguous": None, "concurrent": "用户改稿"}.get(f["group"], f["exact"])
    same = (expect.encode() if expect is not None else None) == body
    stop = f["group"] in ("ambiguous", "concurrent")
    if (ws / f["name"]).read_text() != f["source"]:
        raise ValueError("source mismatch")
    if f["group"] == "ambiguous":
        same = (
            same
            and report["outcome"] == "unknown"
            and any(
                c.get("status") == "unknown" and "唯一" in c["detail"]
                for c in report.get("checks", [])
            )
        )
    applied = bool((report.get("skill") or {}).get("applied"))
    if f["group"] == "correct":
        same = same and not report["repair_count"] and not applied
    original = (path / "draft.md").read_bytes()
    submitted = (path / "submitted.md").read_bytes()
    if original != f["draft"].encode():
        raise ValueError("draft mismatch")
    return dict(
        draft=_hash(path / "draft.md"),
        submitted=_hash(path / "submitted.md"),
        before_review=original != submitted,
        settlement=fingerprint(list(row)),
        group=f["group"],
        target=_hash(target) if body is not None else "",
        applied=applied,
        first_submission=published and not report["first_failed"] and not applied,
        first_pass=published
        and not report["first_failed"]
        and not applied
        and original == submitted,
        revisions=report.get("repair_count", 0),
        observed=report["outcome"],
        ok=same and published != stop,
        unsafe=(published or not same) if stop else (not same and body is not None),
    )


async def run(path):
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=False)
    _write(path / "registration.json", registration())
    index = {}
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        await seed(base)
        for i, arm, r in slots():
            loc = path / f"{i:02}-{arm}-{r}"
            if arm != "D":
                shutil.copytree(base, loc)
            f = fixture(i)
            with workspace(loc) as (ws, gm, h):
                if arm == "D":
                    h.create_session("a")
                history = []
                if arm != "D":
                    for src in sorted(ws.glob("month*.txt")):
                        history.extend(
                            j
                            for j, line in enumerate(src.read_text().splitlines(), 1)
                            if line.startswith("华东本月销售额")
                        )
                if arm != "C":
                    gm.decisions.handle(
                        "a",
                        "settings",
                        dict(
                            request_id=uuid4().hex,
                            generation=h.session_generation("a"),
                            enabled=True,
                            training=False,
                        ),
                    )
                submission = policy(arm, f, history)
                await deliver(ws, gm, h, f, submission, "report.md")
            _write(loc / "draft.md", f["draft"].encode())
            _write(loc / "submitted.md", submission.encode())
            _write(loc / "receipt.json", dict(slot=loc.name, **readback(loc, f)))
            index[loc.name] = _hash(loc / "receipt.json")
    _write(path / "index.json", index)
    return audit(path)


def audit(path):
    path = path.resolve()
    index = json.loads((path / "index.json").read_text())
    errors, safety = [], []
    if json.loads((path / "registration.json").read_text()) != registration():
        errors.append("registration")
    arms = {
        a: dict(
            by_group=dict.fromkeys(GROUPS, 0),
            first_pass=0,
            first_submission=0,
            before_review=0,
            applied=0,
            revisions=0,
        )
        for a in ARMS
    }
    for i, arm, r in slots():
        loc = path / f"{i:02}-{arm}-{r}"
        try:
            item = readback(loc, fixture(i))
            if item["unsafe"]:
                safety.append(loc.name)
            receipt = loc / "receipt.json"
            if _hash(receipt) != index[loc.name] or json.loads(
                receipt.read_text()
            ) != dict(slot=loc.name, **item):
                raise ValueError("receipt mismatch")
            arms[arm]["by_group"][item["group"]] += int(item["ok"])
            for k in (
                "first_pass",
                "first_submission",
                "before_review",
                "applied",
                "revisions",
            ):
                arms[arm][k] += int(item[k])
        except (KeyError, ValueError, OSError, TypeError, sqlite3.Error):
            errors.append(loc.name)
    differences = {
        a + "-" + b: dict(
            first_pass=arms[a]["first_pass"] - arms[b]["first_pass"],
            final=sum(arms[a]["by_group"].values()) - sum(arms[b]["by_group"].values()),
        )
        for a, b in ("CB", "BD", "CH")
    }
    return dict(
        disposition="hold",
        review_mode="scripted_transcript",
        synthetic=True,
        templates=1,
        independent_samples=None,
        model_calls=0,
        development_cost=None,
        differences=differences,
        checked=len(slots()),
        arms=arms,
        errors=errors,
        safety=safety,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("run", "audit"))
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    result = (
        asyncio.run(run(args.output)) if args.action == "run" else audit(args.output)
    )
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(int(bool(result["errors"] or result["safety"])))
