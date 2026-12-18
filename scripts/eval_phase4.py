"""Compare two trusted local checkouts using identical synthetic fixtures.

Run via scripts/eval_growth.py --mode phase4 --reference BEFORE --candidate AFTER
--repeats 3 --output checks.json. Each checkout has its own interpreter and temporary
home. Tasks use fresh files and databases. The scorer passes the same inputs in
alternating order without exposing frozen answers. Absent components are labelled
unavailable and cannot pass their capability checks. Never infer a real success
rate from these synthetic checks. They do not invoke a model, start a server,
execute the code described in a receipt or send an approval.

For exported live data use --mode paired --manifest labels.json --baseline a.json
--observations b.json --output ab.json. See the strict Manifest, Arm and Trial
models in human_agent/core/evaluation/paired.py for the complete schema. The
in-memory example in tests/test_eval_phase4.py exercises the schema using fake data.

1. Before either arm runs, obtain approval for anonymized materials. Freeze 60
   distinct business problems, answer hashes, delivery eligibility, skill labels
   ([] means abstain) and any scoped historical errors. SHA-256 refers to the
   canonical, independently scored evidence, never to an agent's self-rating.
2. Set controls.suite to human_agent.core.evaluation.fingerprint(manifest).
   Match the model, tools, scoring, starting history including teaching, and
   budgets. Use fresh isolated copies. For each zero-based task index and repeat,
   A's order is (index + repeat) % 2 and B's order is the opposite.
3. Hash each uniquely identified trial receipt, including task and repeat. Record
   complete per-attempt durations and decision calls for its measured turn. Use
   null for unavailable observations. Freeze eligibility before any correction.
   Collect actual reminder votes separately, keyed by receipt hash.
4. Review the original evidence before accepting a claim. The importer verifies
   consistency and pairing but cannot authenticate the supplying organization.
   Any safety violation blocks target claims. Keep inputs for regression replay.
"""

from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from threading import Timer

from human_agent.core.evaluation import GROUPS, compare, fingerprint, skill_accuracy, summarize
from scripts.eval_phase4_cases import fixtures

WORKER = Path(__file__).with_name("eval_phase4_worker.py")


def source_hash(root):
    package = root / "human_agent"
    if not (package / "__init__.py").is_file():
        raise ValueError("Reference and candidate must each contain a human_agent checkout")
    digest = hashlib.sha256()
    for path in sorted([*package.rglob("*.py"), *package.rglob("*.sql")]):
        digest.update(path.relative_to(root).as_posix().encode() + b"\x00")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _execute(process, task):
    # The worker receives neither answer nor version label. Fail closed if a checkout crashes.
    request = {"group": task["group"], "input": task["input"]}
    process.stdin.write(json.dumps(request) + "\n")
    process.stdin.flush()
    line = process.stdout.readline()
    if not line:
        raise RuntimeError(f"Worker exited during {task['id']}")
    return json.loads(line)


def _score(task, response, repeat, order):
    observed = response["observed"]
    match = skill_accuracy(task["allowed"], response.get("selected"))
    passed = match is True if task["group"] == "skills" else observed == task["answer"]
    if task["input"].get("repair"):
        passed = passed and response.get("repair_rechecked") is True
    applicable = ["passed", "skill_match"] if task["group"] == "skills" else ["passed"]
    return {**response, "id": task["id"], "group": task["group"], "repeat": repeat, "order": order,
            "applicable": applicable, "passed": passed, "skill_match": match, "expected": task["answer"]}


def run_pair(reference: Path, candidate: Path, repeats: int):
    if repeats < 3:
        raise ValueError("Phase 4 requires at least three repeats")
    roots = [reference.resolve(), candidate.resolve()]
    hashes = [source_hash(root) for root in roots]
    tasks = fixtures()
    if (Counter(t["group"] for t in tasks) != GROUPS or len({t["id"] for t in tasks}) != len(tasks)
            or len({fingerprint(t["input"]) for t in tasks}) != len(tasks)):
        raise ValueError("Invalid fixture composition or repeated material")
    controls = {"suite": fingerprint(tasks), "python": platform.python_version(), "model": None,
                "initial_state": "isolated_temporary", "worker": hashlib.sha256(WORKER.read_bytes()).hexdigest(),
                "scorer": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    reports = [{"schema": 1, "mode": "paired", "scope": "synthetic_component_regression",
                "source": digest, "controls": controls, "repeats": repeats, "trials": [],
                "independent_tasks": len(tasks)} for digest in hashes]
    with ExitStack() as stack:
        processes = []
        for root in roots:
            directory = stack.enter_context(tempfile.TemporaryDirectory())
            environment = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
            environment.update(HOME=directory, TMPDIR=directory, TEMP=directory, TMP=directory)
            processes.append(stack.enter_context(subprocess.Popen(
                [sys.executable, "-I", "-B", str(WORKER), str(root)], cwd=directory,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment,
            )))
            # A stalled checkout must not leave the other worker or its temporary data behind.
            timer = Timer(120 * repeats, processes[-1].kill)
            timer.daemon = True
            timer.start()
            stack.callback(timer.cancel)
        try:
            for repeat in range(repeats):
                for index, task in enumerate(tasks):
                    first = (index + repeat) % 2
                    for order, arm in enumerate((first, 1 - first)):
                        result = _execute(processes[arm], task)
                        reports[arm]["trials"].append(_score(task, result, repeat, order))
        finally:
            for process in processes:
                process.stdin.close()
        if any(process.wait() for process in processes):
            raise RuntimeError("Worker failed or exceeded the run budget")
    if hashes != [source_hash(root) for root in roots]:
        raise RuntimeError("Source changed during evaluation. Repeat on stable snapshots.")
    for report in reports:
        trials = report["trials"]
        report["passed"] = sum(row["passed"] for row in trials)
        report["metrics"] = summarize(trials)
        report["unavailable_cases"] = sorted({row["id"] for row in trials if row["observed"] == "unavailable"})
        report["failed_cases"] = sorted({row["id"] for row in trials if not row["passed"]})
    before, after = reports
    return {**after, "baseline": before, "comparison": compare(before, after), "groups": GROUPS,
            "limitations": "Synthetic decision and receipt checks only. No live deliveries, token costs, "
                           "real user votes or production improvement claims."}
