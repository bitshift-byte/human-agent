"""Sleep-time Compute pre-compiler: indexes workspace structure, rules, and failure pitfalls into the Unified Memory Graph."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from human_agent.contracts import WorkspaceBrief, utc_now_iso
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.skill_evolution import extract_trace_evidence

_LOG = logging.getLogger(__name__)

_IGNORED_DIRS = frozenset({
    ".git", "node_modules", ".venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    "dist", "build", "target", ".human-agent-worktrees", "data",
})
_ENTRYPOINT_CANDIDATES = (
    "AGENTS.md",
    "README.md",
    "pyproject.toml",
    "package.json",
    "run.py",
    "main.py",
    "Makefile",
    "web/package.json",
)


class SleepContextPrecompiler:
    """Offline context pre-compiler backed by V3.0 Unified Memory Graph bi-temporal facts."""

    def __init__(
        self,
        *,
        workspace_dir: Path,
        memory_engine: HippocampalMemoryEngine,
        logs_dir: Path | None = None,
        project_key: str | None = None,
        summary_refiner: Callable[[WorkspaceBrief], str | None] | None = None,
    ) -> None:
        self._workspace = Path(workspace_dir)
        self._memory = memory_engine
        self._logs_dir = Path(logs_dir) if logs_dir is not None else None
        self._project_key = (project_key or self._workspace.name or "default").strip() or "default"
        self._summary_refiner = summary_refiner

    def _scan_workspace(self) -> tuple[list[str], list[str], list[str]]:
        if not self._workspace.is_dir():
            return [], [], []
        top_modules: list[str] = []
        try:
            entries = sorted(self._workspace.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            entries = []
        for entry in entries:
            if entry.name.startswith(".") or entry.name in _IGNORED_DIRS or entry.is_symlink():
                continue
            if entry.is_dir():
                top_modules.append(entry.name)
                if len(top_modules) >= 12:
                    break

        entrypoints = [
            rel for rel in _ENTRYPOINT_CANDIDATES
            if (self._workspace / rel).is_file() and not (self._workspace / rel).is_symlink()
        ]

        test_commands: list[str] = []
        if (self._workspace / "tests").is_dir():
            test_commands.append(".venv/bin/python -m unittest discover -s tests -v")
        pyproject = self._workspace / "pyproject.toml"
        if pyproject.is_file() and not pyproject.is_symlink():
            try:
                if "pytest" in pyproject.read_text(encoding="utf-8", errors="replace"):
                    test_commands.append("pytest")
            except OSError:
                pass
        if (self._workspace / "web" / "package.json").is_file():
            test_commands.append("cd web && npx tsc --noEmit && npm run build")
        elif (self._workspace / "package.json").is_file():
            test_commands.append("npm test")
        return top_modules, entrypoints, test_commands

    def _scan_recurring_errors(self, *, max_traces: int = 30) -> list[str]:
        if self._logs_dir is None or not self._logs_dir.is_dir():
            return []
        trace_paths = sorted(self._logs_dir.glob("*_react_trace.json"))[-max_traces:]
        counts: Counter[str] = Counter()
        for path in trace_paths:
            if path.is_symlink() or not path.is_file():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(raw, dict) or str(raw.get("organ_id", "")).startswith("dyn_"):
                continue
            ev = extract_trace_evidence(raw, path.name)
            if not ev.succeeded:
                for sig in ev.error_signatures[:2]:
                    counts[sig] += 1
        return [sig for sig, cnt in counts.most_common(6) if cnt >= 2]

    def run(self) -> tuple[WorkspaceBrief, int]:
        top_modules, entrypoints, test_commands = self._scan_workspace()
        constraints, decisions = self._memory.collect_project_signals(self._project_key)
        recurring_errors = self._scan_recurring_errors()

        fp_payload = {
            "top_modules": top_modules,
            "entrypoints": entrypoints,
            "test_commands": test_commands,
            "active_constraints": constraints,
            "active_decisions": decisions,
            "recurring_errors": recurring_errors,
        }
        fingerprint = hashlib.sha256(
            json.dumps(fp_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]

        brief = WorkspaceBrief(
            project_key=self._project_key,
            workspace_root=str(self._workspace),
            top_modules=top_modules,
            entrypoints=entrypoints,
            test_commands=test_commands,
            active_constraints=constraints,
            active_decisions=decisions,
            recurring_errors=recurring_errors,
            compiled_at=utc_now_iso(),
            fingerprint=fingerprint,
        )
        edges = self._memory.store_workspace_brief(brief)
        count = len(edges)
        if self._summary_refiner is not None:
            try:
                digest = self._summary_refiner(brief)
            except Exception:
                _LOG.warning("Context precompiler digest failed", exc_info=True)
                digest = None
            if isinstance(digest, str):
                clean = " ".join(digest.split())[:400]
                if clean:
                    sig = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:12]
                    self._memory.record_fact(
                        src_id=f"workspace:{brief.project_key}",
                        relation="workspace_digest",
                        dst_id=f"ws_digest:{sig}",
                        fact_text=clean,
                        project_key=brief.project_key,
                        confidence=0.9,
                        weight=0.91,
                        valid_from=brief.compiled_at,
                    )
                    count += 1
        return brief, count
