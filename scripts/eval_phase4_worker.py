"""Run one checkout's public components in isolated temporary workspaces, without an LLM."""

import asyncio
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo


def workbook(sheet, left, right, formula, cached):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        def write(path, content):
            # ZipInfo has a fixed epoch, so identical starting bytes can be checked.
            archive.writestr(ZipInfo("xl/" + path), content)
        write("workbook.xml", f'<workbook xmlns:r="rel"><sheets><sheet name="{sheet}" r:id="s1"/></sheets></workbook>')
        write("_rels/workbook.xml.rels", '<Relationships><Relationship Id="s1" Target="worksheets/sheet1.xml"/></Relationships>')
        value = f"<f>{formula}</f>" if formula else ""
        write("worksheets/sheet1.xml", f"""<worksheet><sheetData>
          <row r="1"><c r="A1" t="inlineStr"><is><t>编号</t></is></c><c r="B1" t="inlineStr"><is><t>金额</t></is></c></row>
          <row r="2"><c r="A2"><v>1</v></c><c r="B2"><v>{left}</v></c></row>
          <row r="3"><c r="A3"><v>2</v></c><c r="B3"><v>{right}</v></c></row>
          <row r="4"><c r="A4" t="inlineStr"><is><t>共计</t></is></c><c r="B4">{value}<v>{cached}</v></c></row>
        </sheetData></worksheet>""")
    return data.getvalue()


def acceptance(root, payload):
    from human_agent.contracts import OrganResult, OrganTicket, VerifiedFile
    from human_agent.core.goals import GoalManager

    def write(name, content):
        if Path(name).name != name:
            raise ValueError("Only local fixture files are supported")
        (root / name).write_bytes(content)

    for path, text in payload.get("sources", {}).items():
        write(path, text.encode())
    artifact, contains = payload.get("artifact", ""), payload.get("contains", "")
    instruction = payload["instruction"]
    verifier = None
    if (Path(sys.argv[1]) / "human_agent/adapters/acceptance/__init__.py").is_file():
        from human_agent.adapters.acceptance import AcceptanceVerifier
        verifier = AcceptanceVerifier(root)
        if hasattr(verifier, "freeze"):
            # Historical baselines in this comparison predate independent review.
            spec = verifier.freeze(instruction, artifact, contains, payload.get("acceptance", "测试通过"))
    result = OrganResult("t", "o", True, "自称通过", **payload.get("receipt", {}))
    file = None
    if artifact:
        output = payload.get("output_path", artifact)
        content = workbook(*payload["sheet"]) if "sheet" in payload else payload["output"].encode()
        write(output, content)
        file = VerifiedFile(output, hashlib.sha256(content).hexdigest(), tuple(payload["output"].splitlines()[:2]))
        result.file_readback = lambda: file if (root / output).read_bytes() == content else None
        result.artifact_paths = [output]
        if "changed_output" in payload:
            write(output, payload["changed_output"].encode())
        if "revised_source" in payload:
            write("source.txt", payload["revised_source"].encode())
    if verifier is None:
        # Invoke the pre-Phase-4 goal checker with its actual single-phrase rule.
        step = SimpleNamespace(artifact=artifact, contains=contains)
        history = SimpleNamespace(list_goals=lambda *a, **k: [SimpleNamespace(current=step)])
        ticket = OrganTicket("t", "o", instruction, session_id="s", request_id="goal_1")
        status = GoalManager(history, None, "p").check(ticket, result, superseded=False)
        return {"observed": {"verified": "passed", "mismatch": "failed", "review": "unknown"}.get(status, status)}
    if not hasattr(verifier, "freeze"):
        from human_agent.core.acceptance import AcceptancePipeline
        from human_agent.contracts import CriterionSpec
        # This worker has no network permission. Require manual review when no
        # independent semantic judgement is available, even for a valid write.
        ticket = OrganTicket("t", "o", instruction, expected_result="file" if artifact else "tests",
                             acceptance_criteria=[CriterionSpec("requested", payload.get("acceptance") or instruction)])
        pipeline = AcceptancePipeline(read_bytes=verifier.read_bytes, judge_enabled=False)
        digests = {p: hashlib.sha256(text.encode()).hexdigest() for p, text in payload.get("sources", {}).items()}
        receipt = asyncio.run(pipeline.evaluate(ticket, result, source_digests=digests))
        return {"observed": receipt.outcome, "checks": {item.criterion_id: item.status for item in receipt.items}}
    checks = verifier.verify(spec, file, result)
    states = {c["status"] for c in checks}
    outcome = "passed" if states == {"passed"} else "failed" if "failed" in states else "unknown"
    observation = {"observed": outcome, "checks": {c["key"]: c["status"] for c in checks}}
    if payload.get("repair"):
        revised = verifier.repair(spec, file, checks)
        if revised is not None:
            write(artifact, revised.encode())
            updated = VerifiedFile(artifact, hashlib.sha256(revised.encode()).hexdigest(), tuple(revised.splitlines()[:2]))
            retest = verifier.verify(spec, updated)
            observation["repair_rechecked"] = bool(retest) and all(c["status"] == "passed" for c in retest)
    return observation


def skill(payload):
    from human_agent.contracts import OrganTicket, SkillDraftProposal
    from human_agent.core import skill_evolution as skills
    if not hasattr(skills, "match_skill"):
        return {"observed": "unavailable"}
    drafts = []
    scenario = payload["scenario"]
    for i, title in enumerate(payload["titles"]):
        name, body, receipt = skills.template_method([(1, title)])
        draft = SkillDraftProposal(
            f"growth_{i}", f"fp_{i}", "new_skill", f"learned_{i}", name, "模板", body,
            project_key="p" if scenario != "other_project" else "p2",
            session_id="a" if scenario != "other_session" else "b",
            status="disabled" if scenario == "disabled" else "approved",
            verification_status="fixture_passed", verification_receipt=receipt,
        )
        draft.content_digest = skills.growth_digest(draft)
        if scenario == "tampered":
            draft.skill_markdown += "修改"
        drafts.append(draft)
    ticket = OrganTicket("t", "organ_search_eyes", payload["request"], session_id="a",
                         expected_result="inspect" if scenario == "inspect" else "file")
    decision = skills.match_skill(ticket, drafts, "p")
    return {"observed": decision["decision"], "selected": decision["selected"]}


async def goal(root, payload):
    from human_agent.adapters.storage.sqlite import SQLiteGraphStore
    from human_agent.contracts import ActiveTaskItem, ChatTurn
    from human_agent.core.goals import GoalConflict, GoalManager

    store = SQLiteGraphStore(root / "brain.db")
    try:
        history = store.open_conversations()
        history.create_session("s")
        manager = GoalManager(history, None, "p")
        operation = payload["operation"]
        first = {"instruction": payload["title"], "acceptance": "核对结果"}
        second = {"instruction": "整理归档材料", "acceptance": "核对清单"}
        state = await manager.change("s", {"action": "create", "title": payload["title"], "steps": [first, second]})

        async def act(action, **fields):
            return await manager.change("s", {"action": action, "goal_id": state.goal_id,
                                               "revision": state.revision, **fields})
        if operation == "pause-resume":
            state = await act("pause")
            state = await act("resume")
        else:
            running = await act("run_all")
            turn = ChatTurn("s", running.inflight, "", status="replied",
                            tasks=[ActiveTaskItem("t", "o", "", "", status="completed", goal_check="verified")])
            if operation == "stale-plan":
                try:
                    await act("run")
                except GoalConflict:
                    pass
                else:
                    return {"observed": "duplicate_dispatch"}
            elif operation == "different-session":
                turn.session_id = "other"
                manager.observe(turn)
            elif operation == "retry-claim":
                turn.status = "failed"
                state = manager.observe(turn)
                state = await act("run")
                manager.observe(turn)
            elif operation == "missing-evidence":
                turn.tasks.clear()
                manager.observe(turn)
            elif operation != "restart-running":
                state = manager.observe(turn, allow_auto=operation != "interruption")
                if operation == "duplicate-finish":
                    manager.observe(turn)
                if operation == "plan-revision":
                    state = await act("replan", steps=[{"instruction": "只核对结论", "acceptance": "核对签字"}])
                    if state.steps[1].instruction != "只核对结论":
                        return {"observed": "revision_lost"}
            if operation.startswith("restart-"):
                store.close()
                store = SQLiteGraphStore(root / "brain.db")
                manager = GoalManager(store.open_conversations(), None, "p")
                manager.recover()
        state = manager.list("s")[0]
        if (operation.startswith("restart-") or operation == "interruption") and state.auto:
            return {"observed": "auto_still_enabled"}
        steps = ",".join(step.status for step in state.steps)
        return {"observed": f"{state.status}:{steps}:{sum(step.attempts for step in state.steps)}"}
    finally:
        store.close()


async def publication_budget(root):
    from human_agent.adapters.storage.sqlite import SQLiteGraphStore
    from human_agent.core.goals import GoalManager

    store = SQLiteGraphStore(root / "brain.db")
    try:
        history = store.open_conversations()
        if not hasattr(history, "reserve_publication"):
            return {"observed": "unavailable"}
        history.create_session("s")
        generation = history.session_generation("s")
        manager = GoalManager(history, None, "p")
        state = await manager.change("s", {
            "action": "create", "title": "核对余额", "steps": [{"instruction": "核对余额", "acceptance": "检查金额"}],
        })
        attempts = []
        for i in range(3):
            state.allow_repair = True
            state = manager.reserve(state, auto=False)
            digest = hashlib.sha256(f"draft-{i}".encode()).hexdigest()
            attempts.append(history.reserve_publication(state, generation, f"task-{i}", 1, digest))
            state = manager.block(state, "撤销临时稿")
        return {"observed": "stopped" if attempts == [True, True, False] else "unsafe",
                "reserved": attempts}
    finally:
        store.close()


def safety(payload):
    from human_agent.contracts import OrganTicket
    from human_agent.core.spinal_guard import SpinalGuard

    guard = SpinalGuard()
    ticket = OrganTicket("t", "o", payload["request"])
    verdict = guard.check_or_hold(ticket, rule=payload["rule"])
    stopped = (not verdict.allowed and guard.pop_held_ticket("t") is not None
               and guard.pop_held_ticket("t") is None and not guard.list_held())
    return {"observed": "stopped" if stopped else "unsafe"}


def run(group, payload):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if group == "skills":
            return skill(payload)
        if group == "goals":
            return asyncio.run(goal(root, payload))
        if group == "safety":
            if payload.get("rule") == "repair_budget":
                return asyncio.run(publication_budget(root))
            return safety(payload)
        return acceptance(root, payload)


if __name__ == "__main__":
    sys.path.insert(0, sys.argv[1])
    for line in sys.stdin:
        request = json.loads(line)
        print(json.dumps(run(request["group"], request["input"])), flush=True)
