#!/usr/bin/env python3
"""Open-source Agent-dedicated benchmark runner for Human Agent.

Evaluates Human Agent across three authentic, official open-source agent benchmarks:
  1. BFCL v4 Memory (UC Berkeley, ShishirPatil/gorilla) — cross-session long-term recall
  2. Terminal-Bench 2 (laude-institute/terminal-bench-2) — multi-step CLI/data/forensics
  3. SWE-bench Verified (princeton-nlp/SWE-bench_Verified) — real GitHub issue fixing

Runs strictly in isolated temporary workspaces with the real configured LLM,
never touching live data/brain.db or the running dashboard daemon.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from itertools import groupby
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CACHE_ROOT = Path("/tmp/oss-agent-bench/cache")
TB2_CACHE = CACHE_ROOT / "terminal-bench-2"
BFCL_CACHE = CACHE_ROOT / "bfcl_memory"
SWE_CACHE = CACHE_ROOT / "swebench"
SWE_REPOS_CACHE = CACHE_ROOT / "repos"
SWE_PYTHON = Path("/tmp/oss-agent-bench/swe-venv/bin/python")
TRACES_DIR = REPO_ROOT / "data" / "logs" / "eval" / "agent_bench_traces"

TB2_TASKS = [
    "cancel-async-tasks",
    "log-summary-date-ranges",
    "multi-source-data-merger",
    "regex-log",
    "constraints-scheduling",
    "sqlite-db-truncate",
]

SWE_CANDIDATES = [
    "pallets__flask-5014",
    "psf__requests-6028",
    "psf__requests-5414",
    "pytest-dev__pytest-10081",
    "pytest-dev__pytest-10051",
    "pytest-dev__pytest-10356",
    "pytest-dev__pytest-8399",
    "pytest-dev__pytest-7982",
]

BFCL_RAW_BASE = (
    "https://raw.githubusercontent.com/ShishirPatil/gorilla/main/"
    "berkeley-function-call-leaderboard/bfcl_eval/data"
)


@dataclass
class TaskResult:
    suite: str
    task_id: str
    passed: bool
    elapsed_s: float
    status: str = ""
    tests_passed: int = 0
    tests_total: int = 0
    tool_calls: int = 0
    steps: int = 0
    tokens: int | None = None
    detail: str = ""
    final_reply: str = ""
    trace_path: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def load_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def download_if_missing(url: str, dest: Path) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "human-agent-eval"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        dest.write_bytes(resp.read())
    return dest


def clean_git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }


def git_run(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=Bench",
            "-c",
            "user.email=bench@localhost",
            *args,
        ],
        env=clean_git_env(),
        check=check,
        capture_output=True,
        text=True,
    )


def init_git_baseline(workspace: Path) -> str:
    git_run(workspace, "init", "-b", "main")
    git_run(workspace, "add", "-A")
    git_run(workspace, "commit", "--allow-empty", "--no-verify", "-m", "baseline")
    return git_run(workspace, "rev-parse", "HEAD").stdout.strip()


def git_changed_files(workspace: Path, base_ref: str = "HEAD") -> list[str]:
    r1 = git_run(workspace, "diff", "--name-only", base_ref, check=False)
    r2 = git_run(workspace, "diff", "--name-only", check=False)
    r3 = git_run(workspace, "ls-files", "--others", "--exclude-standard", check=False)
    files = {
        ln.strip()
        for ln in (r1.stdout + "\n" + r2.stdout + "\n" + r3.stdout).splitlines()
        if ln.strip()
    }
    return sorted(
        f
        for f in files
        if not f.startswith(
            (
                ".human-agent",
                "data/brain.db",
                "data/memory.db",
                "data/shadow.db",
                "data/logs/",
                "data/skill_drafts",
            )
        )
    )


def parse_pytest_counts(output: str) -> tuple[int, int]:
    """Return (passed, total) from pytest summary output."""
    for line in reversed(output.splitlines()):
        words = line.replace(",", " ").split()
        counts = {label: int(n) for n, label in zip(words, words[1:])
                  if n.isdecimal() and label in {"passed", "failed", "error", "errors"}}
        if counts:
            return counts.get("passed", 0), sum(counts.values())
    return 0, 0


def copy_traces(workspace: Path, tag: str) -> str:
    logs_dir = workspace / "data" / "logs"
    if not logs_dir.is_dir():
        return ""
    TRACES_DIR.mkdir(parents=True, exist_ok=True)
    trace_path = ""
    traces = sorted(logs_dir.glob("*_react_trace.json"))
    if traces:
        dst = TRACES_DIR / f"{tag}_{traces[-1].name}"
        shutil.copy2(traces[-1], dst)
        trace_path = str(dst)
    for pattern in ("*_verification.log", "*_changes.patch", "supervisor.log"):
        for p in logs_dir.glob(pattern):
            shutil.copy2(p, TRACES_DIR / f"{tag}_{p.name}")
    return trace_path


# ---------------------------------------------------------------------------
# Human Agent Harness
# ---------------------------------------------------------------------------

def _ha_env(
    base_url: str,
    api_key: str,
    model: str,
    approval_mode: str = "workspace-auto",
    *,
    sandbox_python: str = "",
) -> dict[str, str]:
    env = {
        "OPENAI_BASE_URL": base_url,
        "OPENAI_API_KEY": api_key,
        "OPENAI_MODEL": model,
        "HUMAN_AGENT_APPROVAL_MODE": approval_mode,
        "HUMAN_AGENT_SANDBOX": "auto",
        "HUMAN_AGENT_WORKTREE_BACKEND": "auto",
        "HUMAN_AGENT_ENABLE_CLI_ORGANS": "0",
        "HUMAN_AGENT_FAST_REVIEW": "1",
        "HUMAN_AGENT_DISABLE_USER_SKILLS": "1",
    }
    if sandbox_python:
        env["HUMAN_AGENT_SANDBOX_PYTHON"] = sandbox_python
    return env


async def run_human_agent_single_task(
    prompt: str,
    task_id: str,
    workspace: Path,
    base_url: str,
    api_key: str,
    model: str,
    timeout_s: int,
    *,
    trace_tag: str = "",
    sandbox_python: str = "",
) -> dict[str, Any]:
    from human_agent.bootstrap import assemble_system
    from human_agent.contracts import EventKind, NeuralEvent, SignalLamp

    overrides = _ha_env(base_url, api_key, model, sandbox_python=sandbox_python)
    saved = {k: os.environ.get(k) for k in overrides}
    os.environ.update(overrides)
    try:
        bundle = assemble_system(
            workspace, enable_dashboard=True, host="127.0.0.1", port=0, include_user_skills=False
        )
        session_id = f"bench_{uuid.uuid4().hex[:8]}"
        request_id = f"req_{uuid.uuid4().hex[:8]}"
        if bundle.brain._conversations is not None:
            bundle.brain._conversations.create_session(session_id, title=task_id)

        done = asyncio.Event()
        replies: list[str] = []
        held_count = 0
        tool_calls = 0
        steps = 0
        status = "unknown"
        tokens: int | None = None

        def on_event(ev: NeuralEvent) -> None:
            nonlocal held_count, tool_calls, steps, status, tokens
            if ev.kind == EventKind.SPINAL_HOLD:
                held_count += 1
                status = "held"
                done.set()
            elif ev.kind == EventKind.ORGAN_STREAM:
                fi = ev.payload.get("feed_item") or {}
                kind = ev.payload.get("kind")
                if kind == "tool_start":
                    tool_calls += 1
                    print(f"    [tool #{tool_calls}] {fi.get('title','')} {str(fi.get('detail',''))[:100]}", flush=True)
                elif kind == "tool_end" and fi.get("status") == "error":
                    out_preview = str(fi.get("output", ""))[:140].replace("\n", " ")
                    print(f"    [tool ERR] {fi.get('title','')} -> {out_preview}", flush=True)
            elif ev.kind == EventKind.ORGAN_PROGRESS:
                task = ev.payload.get("task") or {}
                st = str(task.get("status") or "")
                if st in {"completed", "failed", "needs_input", "rejected", "cancelled"}:
                    status = st
                    steps = max(steps, len(task.get("feed") or []))
                    if task.get("specialist_tokens"):
                        tokens = int(task["specialist_tokens"])
                    if task.get("final_text"):
                        replies.append(str(task["final_text"]))
                    done.set()
            elif ev.kind == EventKind.BRAIN_REPLY:
                txt = str(ev.payload.get("text") or "").strip()
                if txt:
                    replies.append(txt)
                if not bundle.brain._active_tasks and not ev.payload.get("dispatched_task_id"):
                    if ev.payload.get("held_task_id"):
                        held_count += 1
                        status = "held"
                        done.set()
                    elif ev.payload.get("failed"):
                        status = "failed"
                        done.set()

        unsub = bundle.bus.tap(on_event)
        bundle.bus.start()
        try:
            await bundle.bus.publish(
                NeuralEvent(
                    EventKind.USER_MESSAGE,
                    SignalLamp.GREEN,
                    "bench",
                    {"text": prompt, "session_id": session_id, "request_id": request_id},
                )
            )
            start = time.monotonic()
            while not done.is_set() and (time.monotonic() - start) < timeout_s:
                await asyncio.sleep(0.25)
                if (
                    (time.monotonic() - start) > 3.0
                    and not bundle.brain._active_tasks
                    and not bundle.brain._answering
                    and not bundle.bus.waiting_for_conversation
                    and replies
                    and status == "unknown"
                ):
                    if held_count == 0 and not bundle.brain._spinal.list_held():
                        status = "replied_directly"
                        done.set()
            if not done.is_set():
                status = "timeout"
            if status in {"completed", "failed", "needs_input"}:
                await asyncio.sleep(0.4)
            trace_path = copy_traces(workspace, trace_tag or task_id)
            return {
                "status": status,
                "tool_calls": tool_calls,
                "steps": steps,
                "tokens": tokens,
                "held_count": held_count,
                "final_reply": (replies[-1] if replies else "")[:800],
                "trace_path": trace_path,
            }
        finally:
            unsub()
            await bundle.brain.stop()
            await bundle.bus.stop()
            bundle.telemetry.close()
            bundle.store.close()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ---------------------------------------------------------------------------
# Suite 1: BFCL v4 Memory (UC Berkeley agentic_checker normalization)
# ---------------------------------------------------------------------------

def bfcl_standardize_string(input_string: str) -> str:
    return input_string.translate(str.maketrans("", "", ",./-_*^()")).lower().replace("'", '"')


def _whole_answer(text: str, candidate: str) -> bool:
    def boundary(pos: int) -> bool:
        return (pos > 0 and text[pos - 1].isalnum()) != (pos < len(text) and text[pos].isalnum())

    pos = text.find(candidate)
    while candidate and pos >= 0:
        if boundary(pos) and boundary(pos + len(candidate)):
            return True
        pos = text.find(candidate, pos + 1)
    return False


def bfcl_agentic_checker(model_response: str, possible_answer_list: list[str]) -> dict[str, Any]:
    standardized_possible = [bfcl_standardize_string(a) for a in possible_answer_list]
    if isinstance(model_response, list):
        model_response = model_response[0]
    if not isinstance(model_response, str):
        model_response = str(model_response)
    standardized_resp = bfcl_standardize_string(model_response)
    for ans in standardized_possible:
        if _whole_answer(standardized_resp, ans):
            return {"valid": True, "matched": ans}
    return {"valid": False, "matched": None}


def _sqlite_memory_stats(workspace: Path) -> dict[str, int]:
    stats: dict[str, int] = {}
    for db_name in ("brain.db", "memory.db"):
        p = workspace / "data" / db_name
        if not p.is_file():
            continue
        conn = sqlite3.connect(str(p))
        try:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            for t in tables:
                if t.endswith(("_fts", "_fts_data", "_fts_idx", "_fts_content", "_fts_docsize", "_fts_config")):
                    continue
                try:
                    cnt = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    stats[f"{db_name}:{t}"] = int(cnt)
                except sqlite3.Error:
                    pass
        finally:
            conn.close()
    return stats


def _classify_bfcl_failure(reply: str, status: str) -> str:
    if status == "timeout" or not reply.strip():
        return "timeout_or_empty"
    if status == "dispatched_unexpected":
        return "dispatched_unexpected"
    low = reply.lower()
    if any(
        k in low
        for k in (
            "don't have",
            "do not have",
            "don't know",
            "do not know",
            "cannot recall",
            "no record",
            "no memory",
            "not sure",
            "unable to find",
            "没找到",
            "不知道",
            "没有记录",
            "无法确认",
            "不记得",
            "未记录",
            "没有相关信息",
        )
    ):
        return "retrieval_miss_or_unknown"
    return "wrong_or_incomplete_answer"


async def run_bfcl_memory_suite_async(
    base_url: str,
    api_key: str,
    model: str,
    timeout_s: int,
    max_questions: int | None = None,
    ingest_mode: str = "live",
    scenario: str = "customer",
) -> tuple[list[TaskResult], dict[str, Any]]:
    from human_agent.bootstrap import assemble_system
    from human_agent.contracts import EventKind, NeuralEvent, SignalLamp

    download_if_missing(f"{BFCL_RAW_BASE}/BFCL_v4_memory.json", BFCL_CACHE / "BFCL_v4_memory.json")
    download_if_missing(
        f"{BFCL_RAW_BASE}/possible_answer/BFCL_v4_memory.json",
        BFCL_CACHE / "BFCL_v4_memory_answers.json",
    )
    prereq_file = BFCL_CACHE / f"memory_{scenario}.json"
    download_if_missing(
        f"{BFCL_RAW_BASE}/memory_prereq_conversation/memory_{scenario}.json",
        prereq_file,
    )

    prereqs = [
        json.loads(l)
        for l in prereq_file.read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    all_qs = [
        json.loads(l)
        for l in (BFCL_CACHE / "BFCL_v4_memory.json").read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    all_ans = {
        json.loads(l)["id"]: json.loads(l)
        for l in (BFCL_CACHE / "BFCL_v4_memory_answers.json").read_text(encoding="utf-8").splitlines()
        if l.strip()
    }
    cust_qs = [q for q in all_qs if q.get("scenario") == scenario]
    if max_questions is not None:
        cust_qs = cust_qs[:max_questions]

    results: list[TaskResult] = []
    meta: dict[str, Any] = {
        "scenario": scenario,
        "prereq_count": len(prereqs),
        "question_count": len(cust_qs),
        "ingest_mode": ingest_mode,
    }

    with tempfile.TemporaryDirectory(prefix="bfcl-mem-") as tmp:
        workspace = Path(tmp).resolve()
        overrides = _ha_env(base_url, api_key, model)
        saved = {k: os.environ.get(k) for k in overrides}
        os.environ.update(overrides)
        try:
            bundle = assemble_system(
                workspace, enable_dashboard=True, host="127.0.0.1", port=0, include_user_skills=False
            )
            reply_events: dict[str, list[str]] = {}
            reply_waiters: dict[str, asyncio.Event] = {}
            dispatched_reqs: set[str] = set()
            active_req: dict[str, str] = {"id": ""}

            def on_event(ev: NeuralEvent) -> None:
                if ev.kind == EventKind.BRAIN_REPLY:
                    rid = str(ev.payload.get("request_id") or active_req["id"])
                    txt = str(ev.payload.get("text") or "").strip()
                    if ev.payload.get("dispatched_task_id"):
                        dispatched_reqs.add(rid)
                    if txt:
                        reply_events.setdefault(rid, []).append(txt)
                    ev_wait = reply_waiters.get(rid)
                    if ev_wait is not None and not ev.payload.get("dispatched_task_id"):
                        ev_wait.set()
                elif ev.kind == EventKind.ORGAN_PROGRESS:
                    task = ev.payload.get("task") or {}
                    st = str(task.get("status") or "")
                    rid = active_req["id"]
                    if st in {"completed", "failed", "needs_input", "rejected", "cancelled"}:
                        if task.get("final_text"):
                            reply_events.setdefault(rid, []).append(str(task["final_text"]))
                        ev_wait = reply_waiters.get(rid)
                        if ev_wait is not None:
                            ev_wait.set()

            unsub = bundle.bus.tap(on_event)
            bundle.bus.start()
            try:
                # Phase 1: Ingest all prerequisite conversations
                print(
                    f"\n[BFCL Memory] Phase 1 ({ingest_mode}): Ingesting {len(prereqs)} prerequisite conversations...",
                    flush=True,
                )
                t_ingest = time.monotonic()
                ingest_log: list[dict[str, Any]] = []
                for idx, p in enumerate(prereqs):
                    sid = f"prereq_{idx}"
                    if bundle.brain._conversations is not None:
                        bundle.brain._conversations.create_session(sid, title=p.get("topic", sid))
                    # BFCL v4 stores multi-turn conversations as list[list[dict]] (one turn-list per turn).
                    turns = [msg for group in p["question"] for msg in group]
                    user_turns = [t["content"] for t in turns if t.get("role") == "user"]
                    if ingest_mode == "direct":
                        if bundle.brain._memory_engine is None:
                            raise RuntimeError("bundle.brain._memory_engine is None")
                        t0 = time.monotonic()
                        for ti, ut in enumerate(user_turns):
                            await asyncio.to_thread(
                                bundle.brain._memory_engine.ingest_episode,
                                session_id=sid,
                                topic_id=f"{sid}::{sid}",
                                project_key=bundle.brain._project_key,
                                sequence=ti + 1,
                                user_text=ut,
                                assistant_text="Noted.",
                            )
                            ingest_log.append({"prereq_id": p["id"], "turn": ti + 1, "status": "direct_ingested"})
                        el = round(time.monotonic() - t0, 3)
                        print(f"  ingest {idx+1}/{len(prereqs)} ({p['id']}): direct {len(user_turns)} turns ({el}s)", flush=True)
                        continue
                    for ti, ut in enumerate(user_turns):
                        rid = f"pre_{idx}_{ti}"
                        active_req["id"] = rid
                        waiter = asyncio.Event()
                        reply_waiters[rid] = waiter
                        t0 = time.monotonic()
                        await bundle.bus.publish(
                            NeuralEvent(
                                EventKind.USER_MESSAGE,
                                SignalLamp.GREEN,
                                "bench",
                                {"text": ut, "session_id": sid, "request_id": rid},
                            )
                        )
                        try:
                            await asyncio.wait_for(waiter.wait(), timeout=timeout_s)
                            st = "dispatched" if rid in dispatched_reqs else "ok"
                        except asyncio.TimeoutError:
                            st = "timeout"
                        # Wait briefly if a background task finished or brain still settling
                        await asyncio.sleep(0.15)
                        el = round(time.monotonic() - t0, 2)
                        ingest_log.append({"prereq_id": p["id"], "status": st, "elapsed_s": el})
                        print(f"  ingest {idx+1}/{len(prereqs)} ({p['id']}): {st} ({el}s)", flush=True)
                meta["ingest_elapsed_s"] = round(time.monotonic() - t_ingest, 2)
                meta["ingest_log"] = ingest_log
                meta["stats_before_sleep"] = _sqlite_memory_stats(workspace)

                # Phase 2: Run Sleep Consolidation
                print("[BFCL Memory] Phase 2: Running sleep consolidation (run_sleep_cycle_async)...", flush=True)
                t_sleep = time.monotonic()
                sleep_report = await bundle.consolidator.run_sleep_cycle_async()
                meta["sleep_elapsed_s"] = round(time.monotonic() - t_sleep, 2)
                meta["sleep_success"] = bool(sleep_report.success)
                meta["sleep_summary"] = str(sleep_report.summary)
                meta["sleep_merged"] = int(sleep_report.merged_count)
                meta["sleep_pruned"] = int(sleep_report.pruned_count)
                meta["sleep_decayed"] = int(sleep_report.decayed_count)
                meta["sleep_precompiled_facts"] = int(getattr(sleep_report, "precompiled_facts", 0) or 0)
                meta["stats_after_sleep"] = _sqlite_memory_stats(workspace)
                print(
                    f"  sleep done ({meta['sleep_elapsed_s']}s): success={sleep_report.success} "
                    f"summary={sleep_report.summary[:160]}",
                    flush=True,
                )

                # Phase 3: Cross-session Recall (brand-new session per question!)
                print(f"[BFCL Memory] Phase 3: Querying {len(cust_qs)} questions in fresh sessions...", flush=True)
                for qi, q in enumerate(cust_qs):
                    qid = q["id"]
                    qtext = q["question"][0][0]["content"]
                    gt = all_ans[qid]["ground_truth"]
                    sid = f"eval_q_{qi}"
                    if bundle.brain._conversations is not None:
                        bundle.brain._conversations.create_session(sid, title=qid)
                    rid = f"eval_{qi}"
                    active_req["id"] = rid
                    waiter = asyncio.Event()
                    reply_waiters[rid] = waiter
                    t0 = time.monotonic()
                    await bundle.bus.publish(
                        NeuralEvent(
                            EventKind.USER_MESSAGE,
                            SignalLamp.GREEN,
                            "bench",
                            {"text": qtext, "session_id": sid, "request_id": rid},
                        )
                    )
                    try:
                        await asyncio.wait_for(waiter.wait(), timeout=min(timeout_s, 120))
                        st = "dispatched_unexpected" if rid in dispatched_reqs else "replied"
                    except asyncio.TimeoutError:
                        st = "timeout"
                    el = round(time.monotonic() - t0, 2)
                    reply = "\n".join(reply_events.get(rid) or []).strip()
                    chk = bfcl_agentic_checker(reply, gt)
                    passed = bool(chk["valid"])
                    category = "pass" if passed else _classify_bfcl_failure(reply, st)
                    mark = "PASS" if passed else "FAIL"
                    print(
                        f"  [{mark}] {qid:22s} | {el:5.2f}s | {category:26s} | GT={gt} | R={reply[:80].replace(chr(10),' ')}",
                        flush=True,
                    )
                    results.append(
                        TaskResult(
                            suite="bfcl_memory",
                            task_id=qid,
                            passed=passed,
                            elapsed_s=el,
                            status=st,
                            tests_passed=1 if passed else 0,
                            tests_total=1,
                            detail=f"category={category} gt={gt}",
                            final_reply=reply[:600],
                            extra={"question": qtext, "ground_truth": gt, "failure_category": category},
                        )
                    )
            finally:
                unsub()
                await bundle.brain.stop()
                await bundle.bus.stop()
                bundle.telemetry.close()
                bundle.store.close()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    return results, meta


# ---------------------------------------------------------------------------
# Suite 2: Terminal-Bench 2
# ---------------------------------------------------------------------------

def _ensure_tb2_cache() -> None:
    if not (TB2_CACHE / "cancel-async-tasks").is_dir():
        CACHE_ROOT.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth=1", "https://github.com/laude-institute/terminal-bench-2.git", str(TB2_CACHE)],
            check=True,
        )


def _prepare_tb2_workspace(task_id: str, workspace: Path) -> tuple[str, Path]:
    src = TB2_CACHE / task_id
    env_dir = src / "environment"
    if task_id == "log-summary-date-ranges":
        gen_src = (env_dir / "log_generator_deterministic.py").read_text(encoding="utf-8")
        gen_patched = gen_src.replace('"/app/logs"', json.dumps(str(workspace / "logs")))
        gen_file = workspace / "_tmp_gen.py"
        gen_file.write_text(gen_patched, encoding="utf-8")
        subprocess.run([sys.executable, str(gen_file)], cwd=workspace, check=True, capture_output=True)
        gen_file.unlink()
    elif task_id == "multi-source-data-merger":
        shutil.copytree(env_dir / "data", workspace / "data", dirs_exist_ok=True)
    elif task_id == "constraints-scheduling":
        shutil.copytree(env_dir / "inputs", workspace, dirs_exist_ok=True)
    elif task_id == "sqlite-db-truncate":
        shutil.copy2(env_dir / "trunc.db", workspace / "trunc.db")
    elif task_id == "largest-eigenval":
        shutil.copy2(env_dir / "src" / "eigen.py", workspace / "eigen.py")
        shutil.copy2(env_dir / "src" / "eval.py", workspace / "eval.py")
    elif task_id == "raman-fitting":
        for item in (env_dir / "task-deps").iterdir():
            shutil.copy2(item, workspace / item.name)
    elif task_id == "gcode-to-text":
        import gzip
        with gzip.open(env_dir / "text.gcode.gz", "rb") as gz_in:
            (workspace / "text.gcode").write_bytes(gz_in.read())
    elif task_id in {"cancel-async-tasks", "regex-log"}:
        pass
    else:
        for item in env_dir.iterdir():
            if item.name == "Dockerfile":
                continue
            dst = workspace / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)

    init_git_baseline(workspace)

    raw_inst = (src / "instruction.md").read_text(encoding="utf-8").strip()
    mapped = raw_inst.replace("/app", str(workspace))
    if task_id == "multi-source-data-merger":
        mapped = mapped.replace("/data", str(workspace / "data"))
    prompt = (
        f"{mapped}\n\n"
        f"[Environment note: Your current workspace directory IS `{workspace}`. "
        f"All `/app` paths have been mapped to `{workspace}`"
        + (f" and `/data` to `{workspace / 'data'}`" if task_id == "multi-source-data-merger" else "")
        + f". Python interpreter is `{sys.executable}` (also available as `python3`). "
        f"Verify your output before finishing.]"
    )
    return prompt, src / "tests"


def _grade_tb2_task(task_id: str, workspace: Path, tests_src: Path) -> tuple[bool, int, int, str]:
    with tempfile.TemporaryDirectory(prefix=f"tb2-grade-{task_id}-") as gdir:
        grade_dir = Path(gdir).resolve()
        for item in tests_src.iterdir():
            if item.name == "test.sh":
                continue
            dst = grade_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)

        test_py = grade_dir / "test_outputs.py"
        txt = test_py.read_text(encoding="utf-8")
        txt = txt.replace('"/app"', repr(str(workspace)))
        txt = txt.replace('"/app/', '"' + str(workspace) + "/")
        if task_id == "multi-source-data-merger":
            txt = txt.replace('"/data/', '"' + str(workspace / "data") + "/")
        if task_id == "cancel-async-tasks":
            txt = txt.replace('"python",', f"{sys.executable!r},")
            # Copy test.py into workspace? No — run pytest with cwd=grade_dir and PYTHONPATH=workspace
        if task_id == "constraints-scheduling":
            # Remap _repo_input fallback so it reads original cached inputs
            orig_inputs = str(TB2_CACHE / task_id / "environment" / "inputs")
            txt = txt.replace(
                'Path(__file__).resolve().parent.parent / "inputs"',
                f'Path({orig_inputs!r})',
            )
        test_py.write_text(txt, encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONPATH"] = f"{workspace}:{grade_dir}"
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-v", "--tb=short", str(test_py)],
            cwd=grade_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        passed, total = parse_pytest_counts(out)
        ok = proc.returncode == 0 and total > 0 and passed == total
        summary_lines = [ln for ln in out.splitlines() if "FAILED" in ln or "ERROR" in ln or "passed" in ln or "AssertionError" in ln]
        detail = " | ".join(summary_lines[-4:])[:400] if summary_lines else out[-300:]
        return ok, passed, total, detail


def run_terminal_bench_suite(
    base_url: str,
    api_key: str,
    model: str,
    timeout_s: int,
    tasks: list[str] | None = None,
) -> list[TaskResult]:
    _ensure_tb2_cache()
    selected = tasks or TB2_TASKS
    results: list[TaskResult] = []
    print(f"\n=== SUITE: Terminal-Bench 2 ({len(selected)} tasks) ===", flush=True)
    for task_id in selected:
        with tempfile.TemporaryDirectory(prefix=f"tb2-{task_id}-") as tmp:
            workspace = Path(tmp).resolve()
            prompt, tests_src = _prepare_tb2_workspace(task_id, workspace)
            t0 = time.monotonic()
            meta = asyncio.run(
                run_human_agent_single_task(
                    prompt, task_id, workspace, base_url, api_key, model, timeout_s, trace_tag=f"tb2_{task_id}"
                )
            )
            elapsed = round(time.monotonic() - t0, 2)
            ok, t_pass, t_total, detail = _grade_tb2_task(task_id, workspace, tests_src)
            mark = "PASS" if ok else "FAIL"
            print(
                f"  [{mark}] tb2/{task_id:26s} | {elapsed:6.2f}s | tests={t_pass}/{t_total} | "
                f"tools={meta['tool_calls']:2d} | {meta['status']:14s} | {detail[:100]}",
                flush=True,
            )
            results.append(
                TaskResult(
                    suite="terminal_bench_2",
                    task_id=task_id,
                    passed=ok,
                    elapsed_s=elapsed,
                    status=meta["status"],
                    tests_passed=t_pass,
                    tests_total=t_total,
                    tool_calls=meta["tool_calls"],
                    steps=meta["steps"],
                    tokens=meta["tokens"],
                    detail=detail,
                    final_reply=meta["final_reply"],
                    trace_path=meta["trace_path"],
                )
            )
    return results


# ---------------------------------------------------------------------------
# Suite 3: SWE-bench Verified (with mandatory Oracle Sanity Gate)
# ---------------------------------------------------------------------------

def _load_swebench_candidates() -> dict[str, dict[str, Any]]:
    cache_file = SWE_CACHE / "candidates.json"
    if cache_file.is_file():
        return json.loads(cache_file.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Missing SWE-bench cache: {cache_file}")


def _ensure_swe_repo_cached(repo: str, base_commit: str) -> Path:
    safe = repo.replace("/", "__")
    repo_dir = SWE_REPOS_CACHE / safe
    SWE_REPOS_CACHE.mkdir(parents=True, exist_ok=True)
    if not (repo_dir / ".git").is_dir():
        print(f"    [swe-cache] cloning {repo} (bare-ish shallow)...", flush=True)
        subprocess.run(
            ["git", "clone", "--depth=1", f"https://github.com/{repo}.git", str(repo_dir)],
            check=True,
            env=clean_git_env(),
        )
    chk = git_run(repo_dir, "cat-file", "-e", f"{base_commit}^{{commit}}", check=False)
    if chk.returncode != 0:
        print(f"    [swe-cache] fetching {repo}@{base_commit[:10]}...", flush=True)
        git_run(repo_dir, "fetch", "--depth=1", "origin", base_commit)
    return repo_dir


def _checkout_swe_commit(repo_dir: Path, base_commit: str, dest: Path, *, repo: str = "", version: str = "") -> None:
    archive = subprocess.run(
        ["git", "-C", str(repo_dir), "archive", "--format=tar", base_commit],
        check=True,
        capture_output=True,
        env=clean_git_env(),
    )
    subprocess.run(["tar", "-xf", "-", "-C", str(dest)], input=archive.stdout, check=True)
    if repo == "pytest-dev/pytest":
        ver_file = dest / "src" / "_pytest" / "_version.py"
        if ver_file.parent.is_dir() and not ver_file.is_file():
            v = version or "7.2.0"
            parts = tuple(int("".join(chars)) for digits, chars in groupby(v, str.isdecimal) if digits)[:3]
            ver_file.write_text(f"version = {v!r}\nversion_tuple = {parts!r}\n", encoding="utf-8")
    init_git_baseline(dest)


def _swe_patch_files(patch_text: str) -> list[str]:
    files: list[str] = []
    for ln in patch_text.splitlines():
        if ln.startswith("+++ b/"):
            files.append(ln[6:].strip())
    return sorted(set(files))


def _swe_python() -> str:
    return str(SWE_PYTHON) if SWE_PYTHON.is_file() else sys.executable


def _swe_pytest_cmd_and_env(repo: str, workspace: Path) -> tuple[list[str], dict[str, str], str]:
    src_dir = workspace / "src"
    py_paths = [str(src_dir), str(workspace)] if src_dir.is_dir() else [str(workspace)]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    env["PYTHONNOUSERSITE"] = "1"
    py = _swe_python()
    if repo == "pytest-dev/pytest":
        # Force workspace src/pytest ahead of site-packages pytest
        bootstrap = (
            f"import sys; sys.path.insert(0, {str(src_dir)!r}); sys.path.insert(1, {str(workspace)!r}); "
            "import pytest; raise SystemExit(pytest.main(sys.argv[1:]))"
        )
        cmd = [py, "-c", bootstrap]
        pkg_name = "pytest"
    elif repo == "pallets/flask":
        cmd = [py, "-m", "pytest"]
        pkg_name = "flask"
    elif repo == "psf/requests":
        cmd = [py, "-m", "pytest"]
        pkg_name = "requests"
    else:
        cmd = [py, "-m", "pytest"]
        pkg_name = repo.split("/")[-1]
    return cmd, env, pkg_name


def _verify_swe_import_origin(env: dict[str, str], workspace: Path, pkg_name: str) -> tuple[bool, str]:
    src_dir = workspace / "src"
    prepend = f"sys.path.insert(0, {str(src_dir)!r}); " if src_dir.is_dir() else ""
    code = f"import sys; {prepend}import {pkg_name}; print({pkg_name}.__file__)"
    proc = subprocess.run([_swe_python(), "-c", code], cwd=workspace, env=env, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        return False, f"import {pkg_name} failed: {(proc.stderr or proc.stdout).strip()[:200]}"
    origin = proc.stdout.strip()
    ok = str(workspace) in origin
    return ok, origin


def _normalize_swe_test_ids(test_ids: list[str]) -> list[str]:
    """Repair upstream SWE-bench node IDs truncated at whitespace inside `[...]`."""
    out: list[str] = []
    seen: set[str] = set()
    for tid in test_ids:
        if "[" in tid and "]" not in tid:
            tid = tid.split("[", 1)[0]
        if tid not in seen:
            seen.add(tid)
            out.append(tid)
    return out


def _run_swe_tests(repo: str, workspace: Path, test_ids: list[str], timeout_s: int = 120) -> tuple[int, int, int, str]:
    cmd_base, env, pkg_name = _swe_pytest_cmd_and_env(repo, workspace)
    origin_ok, origin = _verify_swe_import_origin(env, workspace, pkg_name)
    if not origin_ok:
        return 1, 0, len(test_ids), f"IMPORT_ORIGIN_MISMATCH: {origin}"
    clean_ids = _normalize_swe_test_ids(test_ids)
    proc = subprocess.run(
        [*cmd_base, "-q", "--tb=short", *clean_ids],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    out = (proc.stdout + "\n" + proc.stderr).strip()
    passed, total = parse_pytest_counts(out)
    return proc.returncode, passed, total, out


def _oracle_check_swe(row: dict[str, Any], repo_dir: Path) -> tuple[bool, str]:
    repo = row["repo"]
    base_commit = row["base_commit"]
    test_patch = row["test_patch"]
    gold_patch = row["patch"]
    f2p = json.loads(row["FAIL_TO_PASS"]) if isinstance(row["FAIL_TO_PASS"], str) else row["FAIL_TO_PASS"]

    with tempfile.TemporaryDirectory(prefix=f"swe-oracle-{row['instance_id']}-") as tmp:
        ws = Path(tmp).resolve()
        _checkout_swe_commit(repo_dir, base_commit, ws, repo=repo, version=str(row.get("version", "")))
        # Apply official test_patch
        tp = subprocess.run(["git", "-C", str(ws), "apply", "--whitespace=nowarn", "-"], input=test_patch, text=True, capture_output=True, env=clean_git_env())
        if tp.returncode != 0:
            return False, f"test_patch apply failed: {tp.stderr[:200]}"
        rc_base, p_base, t_base, out_base = _run_swe_tests(repo, ws, f2p)
        if rc_base == 0:
            return False, f"Oracle FAIL: base commit already passed F2P ({p_base}/{t_base})"
        if "IMPORT_ORIGIN_MISMATCH" in out_base:
            return False, out_base
        # Apply gold patch
        gp = subprocess.run(["git", "-C", str(ws), "apply", "--whitespace=nowarn", "-"], input=gold_patch, text=True, capture_output=True, env=clean_git_env())
        if gp.returncode != 0:
            return False, f"gold_patch apply failed: {gp.stderr[:200]}"
        rc_gold, p_gold, t_gold, out_gold = _run_swe_tests(repo, ws, f2p)
        if rc_gold != 0 or t_gold == 0 or p_gold != t_gold:
            tail = " | ".join(out_gold.splitlines()[-4:])[:240]
            return False, f"Oracle FAIL: gold patch failed F2P (rc={rc_gold}, {p_gold}/{t_gold}): {tail}"
        return True, f"base_rc={rc_base} ({p_base}/{t_base}) -> gold_rc=0 ({p_gold}/{t_gold})"


def run_swe_bench_suite(
    base_url: str,
    api_key: str,
    model: str,
    timeout_s: int,
    max_tasks: int = 4,
    tasks: list[str] | None = None,
) -> tuple[list[TaskResult], list[dict[str, str]]]:
    candidates_map = _load_swebench_candidates()
    order = tasks or SWE_CANDIDATES
    results: list[TaskResult] = []
    skipped: list[dict[str, str]] = []
    print(f"\n=== SUITE: SWE-bench Verified (target={max_tasks} oracle-verified tasks) ===", flush=True)

    for iid in order:
        if len(results) >= max_tasks:
            break
        row = candidates_map.get(iid)
        if not row:
            skipped.append({"instance_id": iid, "reason": "not in cache"})
            continue
        repo = row["repo"]
        try:
            repo_dir = _ensure_swe_repo_cached(repo, row["base_commit"])
            ok_oracle, oracle_msg = _oracle_check_swe(row, repo_dir)
        except Exception as exc:
            ok_oracle, oracle_msg = False, f"{type(exc).__name__}: {exc}"
        if not ok_oracle:
            print(f"  [SKIP] swe/{iid}: {oracle_msg}", flush=True)
            skipped.append({"instance_id": iid, "reason": oracle_msg})
            continue
        print(f"  [ORACLE OK] swe/{iid}: {oracle_msg}", flush=True)

        f2p = json.loads(row["FAIL_TO_PASS"]) if isinstance(row["FAIL_TO_PASS"], str) else row["FAIL_TO_PASS"]
        p2p = json.loads(row["PASS_TO_PASS"]) if isinstance(row["PASS_TO_PASS"], str) else row["PASS_TO_PASS"]
        test_patch = row["test_patch"]
        test_patch_files = _swe_patch_files(test_patch)

        with tempfile.TemporaryDirectory(prefix=f"swe-{iid}-") as tmp:
            workspace = Path(tmp).resolve()
            _checkout_swe_commit(repo_dir, row["base_commit"], workspace, repo=repo, version=str(row.get("version", "")))
            sandbox_py = str(SWE_PYTHON) if SWE_PYTHON.is_file() else ""
            prompt = (
                f"Solve the following real GitHub issue in this repository (`{repo}`, workspace `{workspace}`).\n\n"
                f"Issue description:\n{row['problem_statement'].strip()}\n\n"
                f"Instructions:\n"
                f"- Locate and fix the root cause in the source code.\n"
                f"- Do NOT modify existing test files (any edits to official test files are reverted during grading).\n"
                f"- Verify your fix by running the relevant pytest test file(s). "
                f"The sandbox Python environment matches this repository's dependencies."
            )
            t0 = time.monotonic()
            meta = asyncio.run(
                run_human_agent_single_task(
                    prompt, iid, workspace, base_url, api_key, model, timeout_s,
                    trace_tag=f"swe_{iid}", sandbox_python=sandbox_py,
                )
            )
            elapsed = round(time.monotonic() - t0, 2)

            # Check non-test files changed
            changed = git_changed_files(workspace, "HEAD")
            non_test_changed = [f for f in changed if f not in test_patch_files]

            # Revert any edits to test_patch files and apply official test_patch
            for tf in test_patch_files:
                git_run(workspace, "checkout", "HEAD", "--", tf, check=False)
            tp = subprocess.run(
                ["git", "-C", str(workspace), "apply", "--whitespace=nowarn", "-"],
                input=test_patch,
                text=True,
                capture_output=True,
                env=clean_git_env(),
            )
            if tp.returncode != 0:
                passed, t_pass, t_total = False, 0, len(f2p) + len(p2p)
                detail = f"test_patch apply failed after agent run: {tp.stderr[:180]}"
            elif not non_test_changed:
                passed, t_pass, t_total = False, 0, len(f2p) + len(p2p)
                detail = "NO_SOURCE_FILE_MODIFIED"
            else:
                rc_f2p, pf, tf_cnt, out_f2p = _run_swe_tests(repo, workspace, f2p)
                rc_p2p, pp, tp_cnt, out_p2p = _run_swe_tests(repo, workspace, p2p)
                t_pass = pf + pp
                t_total = tf_cnt + tp_cnt
                passed = rc_f2p == 0 and rc_p2p == 0 and tf_cnt > 0 and pf == tf_cnt and pp == tp_cnt
                detail = f"changed={non_test_changed[:4]} F2P={pf}/{tf_cnt}(rc={rc_f2p}) P2P={pp}/{tp_cnt}(rc={rc_p2p})"
                if not passed:
                    fail_tail = " | ".join((out_f2p + "\n" + out_p2p).splitlines()[-3:])[:200]
                    detail += f" | {fail_tail}"

            mark = "PASS" if passed else "FAIL"
            print(
                f"  [{mark}] swe/{iid:26s} | {elapsed:6.2f}s | {detail[:120]}",
                flush=True,
            )
            results.append(
                TaskResult(
                    suite="swe_bench_verified",
                    task_id=iid,
                    passed=passed,
                    elapsed_s=elapsed,
                    status=meta["status"],
                    tests_passed=t_pass,
                    tests_total=t_total,
                    tool_calls=meta["tool_calls"],
                    steps=meta["steps"],
                    tokens=meta["tokens"],
                    detail=detail,
                    final_reply=meta["final_reply"],
                    trace_path=meta["trace_path"],
                    extra={"oracle": oracle_msg, "repo": repo, "changed_files": non_test_changed},
                )
            )
    return results, skipped


# ---------------------------------------------------------------------------
# Summary & CLI
# ---------------------------------------------------------------------------

def summarize_by_suite(results: list[TaskResult]) -> dict[str, Any]:
    grouped: dict[str, list[TaskResult]] = {}
    for r in results:
        grouped.setdefault(r.suite, []).append(r)
    out: dict[str, Any] = {}
    for suite, rows in grouped.items():
        times = [r.elapsed_s for r in rows]
        p = sum(r.passed for r in rows)
        out[suite] = {
            "passed": p,
            "total": len(rows),
            "pass_rate": round(p / max(1, len(rows)), 4),
            "median_s": round(statistics.median(times), 2) if times else 0.0,
            "mean_s": round(statistics.mean(times), 2) if times else 0.0,
        }
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="all", choices=["all", "bfcl_memory", "terminal_bench", "swe_bench"])
    parser.add_argument("--tasks", nargs="*", help="Optional task IDs override")
    parser.add_argument("--tb2-tasks", nargs="*", help="Optional Terminal-Bench 2 task IDs override")
    parser.add_argument("--swe-tasks", nargs="*", help="Optional SWE-bench task IDs override")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--swe-timeout", type=int, default=0)
    parser.add_argument("--swe-max-tasks", type=int, default=4)
    parser.add_argument("--bfcl-scenario", default="customer", choices=["customer", "finance", "notetaker", "healthcare", "student"])
    parser.add_argument("--bfcl-max-questions", type=int, default=None)
    parser.add_argument("--bfcl-ingest-mode", choices=["live", "direct"], default="live")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    dotenv = load_dotenv(REPO_ROOT / ".env")
    base_url = (args.base_url or os.environ.get("OPENAI_BASE_URL") or dotenv.get("OPENAI_BASE_URL", "")).rstrip("/")
    api_key = args.api_key or os.environ.get("OPENAI_API_KEY") or dotenv.get("OPENAI_API_KEY", "")
    model = args.model or os.environ.get("OPENAI_MODEL") or dotenv.get("OPENAI_MODEL", "cpa/deepseek-v4-flash")
    if not base_url or not api_key:
        print("ERROR: Missing OPENAI_BASE_URL or OPENAI_API_KEY", file=sys.stderr)
        return 2

    all_results: list[TaskResult] = []
    suite_meta: dict[str, Any] = {}

    if args.suite in {"all", "bfcl_memory"}:
        bfcl_res, bfcl_meta = asyncio.run(
            run_bfcl_memory_suite_async(
                base_url, api_key, model, args.timeout, args.bfcl_max_questions,
                ingest_mode=args.bfcl_ingest_mode, scenario=args.bfcl_scenario,
            )
        )
        all_results.extend(bfcl_res)
        suite_meta["bfcl_memory"] = bfcl_meta

    if args.suite in {"all", "terminal_bench"}:
        tb_res = run_terminal_bench_suite(base_url, api_key, model, args.timeout, args.tb2_tasks or args.tasks)
        all_results.extend(tb_res)

    if args.suite in {"all", "swe_bench"}:
        swe_res, swe_skipped = run_swe_bench_suite(
            base_url, api_key, model, args.swe_timeout or args.timeout,
            max_tasks=args.swe_max_tasks, tasks=args.swe_tasks or args.tasks,
        )
        all_results.extend(swe_res)
        suite_meta["swe_bench_skipped"] = swe_skipped

    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base_url": base_url,
        "model": model,
        "python": sys.version,
        "suite": args.suite,
        "summary": summarize_by_suite(all_results),
        "meta": suite_meta,
        "results": [asdict(r) for r in all_results],
    }

    out_dir = REPO_ROOT / "data" / "logs" / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.output) if args.output else out_dir / f"agent_bench_{args.suite}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY: {json.dumps(report['summary'], ensure_ascii=False)}")
    print(f"SAVED: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
