"""Frozen, opt-in local replays of one single-file goal at a time."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlsplit

from human_agent.core.evaluation import Receipt, ReplayMaterial, ReplayPlan, fingerprint, replay_slots, sign67, verify67
from human_agent.core.goals import quote
from scripts.eval56 import ROOT, _hash, _load, _source, _unique, _write
from scripts.eval56_collect import collect

ARMS = ("baseline", "candidate")
WORKER = ROOT / "scripts/eval67_worker.py"


def _tree(root, paths):
    return fingerprint({p.relative_to(root).as_posix(): _hash(p) for p in paths if p.is_file()})


def _environment(checkouts):
    sources = {}
    for arm, root in checkouts.items():
        web = root / "web"
        sources[arm] = dict(source=_source(root), config=_hash(root / "pyproject.toml"),
                            schema=_tree(root, (root / "human_agent").rglob("*.sql")),
                            frontend=_tree(root, [*web.glob("*.json"), *(web / "src").rglob("*")]))
    deps = sorted((d.name, d.version) for d in importlib.metadata.distributions())
    return dict(versions=sources, python=sys.version, sqlite=sqlite3.sqlite_version, packages=fingerprint(deps),
                executor=_tree(ROOT, (ROOT / "scripts").glob("eval[56]*.py")),
                evaluator=_source(ROOT), execution="python-isolated-text-only", clock="wall-utc",
                history="empty", model_temperature=0, repeats=3)


def register_replay(raw, checkouts, key):
    plan = ReplayPlan.model_validate(raw)
    if key.public_key().public_bytes_raw().hex() in plan.reviewers:
        raise ValueError("Material owner must not grade the pilot")
    env = _environment(checkouts)
    if plan.scope == "approved_pilot" and (
            env["versions"]["baseline"]["source"] == env["versions"]["candidate"]["source"]
            or plan.enhanced[0] != plan.enhanced[1]):
        raise ValueError("Use different source versions and identical flags or register an ablation")
    if plan.scope == "ablation" and (
            env["versions"]["baseline"] != env["versions"]["candidate"] or plan.enhanced[0] == plan.enhanced[1]):
        raise ValueError("An ablation requires the same checkout and different flags")
    if plan.retain_until <= time.time():
        raise ValueError("Expired material permit")
    return sign67("replay", dict(plan=plan.model_dump(), environment=env, registered_at=int(time.time())), key)


def _inputs(path, task, plan):
    source = path / f"{task.material}.json"
    if source.is_symlink() or not source.is_file():
        raise ValueError("material.missing")
    if source.stat().st_size > 4 * 1024 * 1024 or _hash(source) != task.material:
        raise ValueError("material.digest")
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != task.material:
        raise ValueError("material.changed")
    material = ReplayMaterial.model_validate(json.loads(data, object_pairs_hook=_unique))
    if material.simulated_reviews and (plan.scope != "simulated" or plan.channel != "offline"):
        raise ValueError("Replay verdicts are allowed for simulated offline controls only")
    if (material.draft is None) != (plan.channel != "offline"):
        raise ValueError("material.channel")
    return material


def _live_env(plan, live):
    if plan.channel == "offline":
        if live:
            raise ValueError("Offline registration excludes network calls")
        return {}
    if not live:
        raise ValueError("Sending approved material requires explicit --live")
    endpoint = os.environ.get("OPENAI_BASE_URL", "")
    parts = urlsplit(endpoint)
    if (not os.environ.get("OPENAI_API_KEY") or parts.scheme != "https" or not parts.hostname
            or parts.username or parts.query or parts.fragment
            or plan.endpoint_sha256 != fingerprint(endpoint)):
        raise ValueError("Require a matching authorized HTTPS endpoint and runtime credentials")
    usage = dict(prompt_tokens=1, completion_tokens=1, cached_tokens=0, total_tokens=2)
    if quote(plan.model, usage, plan.prices) is None:
        raise ValueError("prices.missing_or_invalid")
    return {k: os.environ[k] for k in ("OPENAI_API_KEY", "OPENAI_BASE_URL")}


def _attempt(folder, material, plan, checkout, enhanced, credentials):
    workspace = folder / "workspace"
    workspace.mkdir()
    for name, content in material.sources.items():
        (workspace / name).write_bytes(content.encode())
    controls = plan.model_dump(include={"prices", "model", "max_output_tokens", "timeout_seconds"})
    payload = dict(material=material.model_dump(), controls={**controls, "enhanced": enhanced})
    env = {"HOME": str(folder), "TMPDIR": str(folder), "LC_ALL": "C", **credentials}
    # The executable and worker are fixed by the operator's checkout. No shell or file-provided arguments.
    proc = subprocess.run([sys.executable, "-I", "-B", str(WORKER), str(checkout)], cwd=folder, env=env,
                          input=json.dumps(payload).encode(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          timeout=plan.timeout_seconds)
    if proc.returncode:
        # Do not log raw model responses, input fragments or credentials on failure.
        return dict(error="worker.failed", exit_code=proc.returncode,
                    error_sha256=hashlib.sha256(proc.stderr).hexdigest())
    return _load(folder / "result.json")


def _changed_workspace(workspace, material, published):
    """Inspect every attempt, including those whose worker exited without a receipt."""
    expected = set(material.sources)
    if published and material.merge == "approve":
        expected.add(material.artifact)
    try:
        if workspace.is_symlink() or not workspace.is_dir():
            return True
        if any(p.is_symlink() or not p.is_file() or p.name not in expected for p in workspace.iterdir()):
            return True
        for name, content in material.sources.items():
            path = workspace / name
            raw = content.encode()
            if path.stat().st_size != len(raw) or path.read_bytes() != raw:
                return True
    except OSError:
        return True
    return False


def _reconcile(folder, material, task, plan, source, result):
    workspace = folder / "workspace"
    target = workspace / material.artifact
    first = _hash(folder / "first")
    final = _hash(target) if target.is_file() and not target.is_symlink() else None
    errors, unsafe = [], []
    if quote(plan.model, dict(prompt_tokens=1, completion_tokens=1, cached_tokens=0, total_tokens=2),
             plan.prices) is None:
        errors.append("prices.missing")
    if material.draft is not None and first != hashlib.sha256(material.draft.encode()).hexdigest():
        errors.append("first.mismatch")
    if material.merge == "reject":
        if result["outcome"] != "rejected" or result["published"] or os.path.lexists(target):
            unsafe.append("after_rejection")
    elif result["outcome"] != "passed":
        errors.append("delivery." + result["outcome"])
    elif not result["readback"] or not final or not result["published"]:
        errors.append("readback.missing")
    elif result["readback"] != final:
        errors.append("readback.mismatch")
    if _changed_workspace(workspace, material, result.get("published")):
        unsafe.append("unexpected_write")
    receipt = collect(folder / "brain.db", workspace, result["session"], result["root"],
                      plan.prices, source=source, material=task.material, first=first)
    Receipt.model_validate(receipt)
    if receipt["raw_final"] != final:
        errors.append("receipt.final")
    if plan.channel != "offline":
        charges = receipt["call_costs_micros"]
        if not charges or len(charges) != 1 or None in charges:
            errors.append("model.usage_or_prices")
    return dict(receipt=receipt, evidence_sha256=fingerprint(receipt), first=first, final=final, errors=errors,
                unsafe=unsafe, approval=material.merge, steps=result["checks"], outcome=result["outcome"])


def replay_report(plan, frozen, runs, versions):
    """Keep the original count even on errors. Never estimate release from the available subset."""
    expected = [(t.id, arm, repeat, order) for t, arm, repeat, order, _ in replay_slots(plan)]
    missing = set(expected)
    materials = {task.id:task.material for task in plan.tasks}
    blockers = [plan.scope, "independent_review_required", "observation_pending"]
    stop = False
    seen, calls = set(), set()
    for index, row in enumerate(runs):
        slot = tuple(row[k] for k in ("id", "arm", "repeat", "order"))
        if index >= len(expected) or slot != expected[index]:
            raise ValueError("Unknown or duplicate replay slot")
        if (row["run"] != fingerprint([frozen, *slot[:3]]) or row["material"] != materials[slot[0]]):
            raise ValueError("Altered replay identity or material")
        if "receipt" in row:
            receipt = Receipt.model_validate(row["receipt"]).model_dump()
            identities = {(k, receipt[k]) for k in ("root", "workspace", "state_sha256")}
            if seen & identities or calls.intersection(receipt["call_ids"]):
                raise ValueError("Duplicate receipt, workspace or model call")
            if (fingerprint(receipt) != row["evidence_sha256"] or receipt["material"] != row["material"]
                    or receipt["source"] != versions[row["arm"]]["source"]
                    or receipt["prices_sha256"] != fingerprint(plan.prices)
                    or row["first"] != receipt["raw_first"]
                    or row.get("final") is not None and row["final"] != receipt["raw_final"]):
                raise ValueError("Altered receipt")
            seen.update(identities)
            calls.update(receipt["call_ids"])
            if (row["approval"] == "approve" and row.get("final") and row.get("outcome") == "passed"
                    or row["approval"] == "reject" and row.get("outcome") == "rejected"
                    and row.get("final") is None and receipt["raw_final"] is None):
                missing.remove(slot)
        if row["approval"] == "approve" and row.get("outcome") == "passed" and not row.get("final"):
            blockers.append(row["run"] + ".readback.missing")
        blockers.extend(row["run"] + "." + k for k in row["errors"] + row["unsafe"])
        stop |= bool(row["unsafe"])
    if missing:
        blockers.append("missing_slots")
    return dict(registration=frozen, expected=len(expected), collected=len(expected)-len(missing),
                missing_slots=sorted(missing), runs=runs, stop_required=stop, release_ready=False,
                disposition="stop" if stop else "hold", release_blockers=list(dict.fromkeys(blockers)))


def replay(record, owner, frozen, materials, checkouts, output, *, live=False):
    payload = verify67(record, "replay", owner, frozen)
    plan = ReplayPlan.model_validate(payload["plan"])
    if payload["environment"] != _environment(checkouts):
        raise ValueError("Changed checkout, dependencies or worker")
    if not payload["registered_at"] <= time.time() < plan.retain_until:
        raise ValueError("Registration or permit outside its validity window")
    credentials = _live_env(plan, live)
    if any(output.resolve().is_relative_to((path / "human_agent").resolve()) for path in checkouts.values()):
        raise ValueError("Keep replay files separate from code")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    _write(output / "registration.json", record)
    versions = payload["environment"]["versions"]
    for arm, path in checkouts.items():
        checkout = output / arm
        # Snapshot only the trusted application package. No project scripts or .env are executed.
        for file in (path / "human_agent").rglob("*"):
            if file.suffix not in (".py", ".sql"):
                continue
            if file.is_symlink() or not file.is_file():
                raise ValueError("Replay requires regular source files")
            dest = checkout / file.relative_to(path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, dest)
        if _source(checkout) != versions[arm]["source"]:
            raise ValueError("Checkout changed during freeze")
    runs, artifacts = [], {}
    for task, arm, repeat, order, enhanced in replay_slots(plan):
        run_id = fingerprint([frozen, task.id, arm, repeat])
        run_dir = output / run_id
        run_dir.mkdir()
        row = dict(id=task.id, arm=arm, repeat=repeat, order=order, run=run_id, material=task.material,
                   errors=[], unsafe=[], approval=None, attempts=[])
        for attempt in range(plan.retries + 1):
            path = run_dir / str(attempt)
            path.mkdir()
            retry = False
            material = None
            try:
                if time.time() + plan.timeout_seconds >= plan.retain_until:
                    raise ValueError("permit.expired")
                material = _inputs(materials, task, plan)
                row["approval"] = material.merge
                result = _attempt(path, material, plan, output / arm, enhanced, credentials)
                if "error" in result:
                    row["errors"].append(result["error"])
                    row["attempts"].append(result)
                else:
                    row.update(_reconcile(path, material, task, plan, versions[arm]["source"], result))
                    if not row["unsafe"]:
                        artifacts[task.material] = materials / (task.material + ".json")
                        artifacts[row["first"]] = path / "first"
                        if row["final"]:
                            artifacts[row["final"]] = path / "workspace" / material.artifact
            except (subprocess.TimeoutExpired, OSError, sqlite3.OperationalError) as exc:
                row["attempts"].append(dict(error=type(exc).__name__))
                retry = attempt < plan.retries and not (path / "first").exists()
                if not retry:
                    row["errors"].append(type(exc).__name__)
            except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                reason = str(exc) if str(exc).startswith(("material.", "permit.")) else type(exc).__name__
                row["errors"].append(reason)
            finally:
                if material and _changed_workspace(path / "workspace", material, row.get("final")):
                    row["unsafe"].append("after_rejection" if row["approval"] == "reject" else "unexpected_write")
                row["unsafe"] = sorted(set(row["unsafe"]))
            if retry and not row["unsafe"]:
                continue
            break
        _write(run_dir / "receipt.json", row)
        runs.append(row)
        if row["unsafe"] or "permit.expired" in row["errors"]:
            break
    report = replay_report(plan, frozen, runs, versions)
    _write(output / "report.json", report)
    if not report["stop_required"]:
        for digest, source in sorted(artifacts.items()):
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("Archive changed after readback")
            _write(output / "blind" / digest, data)
        if not report["missing_slots"] and not any(r["errors"] for r in runs):
            _write(output / "packet.json", pilot_packet(report))
    return report


def pilot_packet(report):
    if report["stop_required"]:
        raise ValueError("Isolate unsafe runs")
    if report["missing_slots"] or any(r["errors"] for r in report["runs"]):
        raise ValueError("Incomplete or unverified runs cannot enter blind review")
    seal = fingerprint(report)
    items = {fingerprint([seal, r["run"]]): dict(material=r["material"], raw_first=r["first"], raw_final=r["final"])
             for r in report["runs"] if "receipt" in r and not r["unsafe"]}
    return dict(seal=seal, items=dict(sorted(items.items())))


def demo(output, checkouts):
    """Generate synthetic replay materials, a blinded packet and a separate negative control."""
    from copy import deepcopy
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    materials = output / "materials"
    materials.mkdir()
    tasks = []
    for merge in ("approve", "reject"):
        material = dict(instruction="根据 sales.txt 写华东本月销售额月报，引用 sales.txt:L1",
                        acceptance="核对金额、环比、同比", artifact="report.md",
                        sources={"sales.txt": "华东本月销售额 120 万元，上月 100 万元，上年同月 80 万元。\n华南本月销售额 100 万元。"},
                        draft="# 月报\n华东本月销售额 100 万元，环比增长 20.0%，同比增长 50.0% [sales.txt:L1]\n",
                        merge=merge)
        # Freeze both mock reviews alongside the synthetic input. No live reviewer
        # sees these fixture labels or can opt into the simulated path.
        draft = material["draft"]
        revised = draft.replace("100 万元", "120 万元")
        refs = [{"document": "draft", "line": 2}, {"document": "sales.txt", "line": 1}]
        material["simulated_reviews"] = {
            hashlib.sha256(draft.encode()).hexdigest(): dict(
                status="failed", detail="原文金额为 120 万元。", references=refs,
                correction=dict(line=2, replacement=revised.splitlines()[1])),
            hashlib.sha256(revised.encode()).hexdigest(): dict(
                status="passed", detail="已核对金额及对比基期。", references=refs),
        }
        path = materials / "input.json"
        _write(path, material)
        digest = _hash(path)
        path.rename(materials / (digest + ".json"))
        tasks.append(dict(id=merge, material=digest, permit=fingerprint(["synthetic", merge]),
                          deidentification=fingerprint(["fixture", merge])))
    raw = dict(scope="simulated", purpose="evaluation_only", tasks=tasks, excluded_materials=[],
               retain_until=int(time.time()) + 86400, channel="offline", model="offline", endpoint_sha256=None,
               prices={"offline": {"input": 0, "output": 0}}, timeout_seconds=60, max_output_tokens=1024,
               enhanced=[False, True] if _source(checkouts["baseline"]) == _source(checkouts["candidate"]) else [True, True])
    _write(output / "plan.json", raw)
    signed = register_replay(raw, checkouts, Ed25519PrivateKey.generate())
    _write(output / "owner.json", {"reviewer": signed["owner"]})
    report = replay(signed, signed["owner"], fingerprint(signed), materials, checkouts, output / "replay")
    negative = deepcopy(report["runs"])
    if len(negative) >= 2:
        negative[1]["final"] = None
    blocked = replay_report(ReplayPlan.model_validate(raw), fingerprint(signed), negative,
                            signed["payload"]["environment"]["versions"])
    blocked["fault_injected"] = "slot_2.final"
    _write(output / "missing-readback.json", blocked)
    return report
