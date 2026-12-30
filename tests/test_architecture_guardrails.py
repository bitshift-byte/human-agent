"""AST-enforced architectural boundary & zero-coupling guardrail tests."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_ROOT = REPO_ROOT / "human_agent"

FORBIDDEN_IN_CORE = {
    "sqlite3",
    "openai",
    "urllib",
    "http",
    "httpx",
    "docker",
    "redis",
    "human_agent.adapters",
    "human_agent.organs",
    "human_agent.channels",
    "human_agent.dashboard",
    "human_agent.bootstrap",
}


class TestArchitectureGuardrails(unittest.TestCase):
    def test_core_has_zero_infrastructure_or_ui_coupling(self) -> None:
        """`core/` must never import sqlite3, network libraries, adapters, organs, channels, or dashboard."""
        core_dir = PKG_ROOT / "core"
        violations: list[str] = []

        for py_file in sorted(core_dir.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                imported_names: list[str] = []
                if isinstance(node, ast.Import):
                    imported_names.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.level == 0:
                        imported_names.append(node.module)

                for mod_name in imported_names:
                    for forbidden in FORBIDDEN_IN_CORE:
                        if mod_name == forbidden or mod_name.startswith(forbidden + "."):
                            rel = py_file.relative_to(REPO_ROOT)
                            violations.append(f"{rel}: forbidden import '{mod_name}'")

        self.assertEqual(violations, [], "Core coupling violation detected:\n" + "\n".join(violations))

    def test_cross_package_imports_use_public_package_doors(self) -> None:
        """External callers must import via subpackage `__init__.py`, never private internal `.py` modules."""
        violations: list[str] = []

        for py_file in sorted(PKG_ROOT.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                elif isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                else:
                    continue
                for name in names:
                    parts = name.split(".")
                    if parts[0] == "human_agent" and PKG_ROOT.joinpath(*parts[1:]).with_suffix(".py").is_file():
                        rel = py_file.relative_to(REPO_ROOT)
                        violations.append(f"{rel}: bypassed package __init__.py via '{name}'")

        self.assertEqual(violations, [], "Package boundary bypass detected:\n" + "\n".join(violations))

    def test_cognition_module_set_is_frozen(self) -> None:
        """Freeze `core/cognition/` to prevent further concept/metaphor module sprawl."""
        frozen_modules = {
            "__init__.py",
            "branches.py",
            "delivery.py",
            "development.py",
            "exploration.py",
            "forecasts.py",
            "global_growth.py",
            "intuition.py",
            "knowledge_index.py",
            "learning.py",
            "panel.py",
            "practice.py",
            "reasoning.py",
            "recipes.py",
            "service.py",
            "shadow.py",
            "sources.py",
            "trials.py",
            "trust_tiers.py",
        }
        actual = {p.name for p in (PKG_ROOT / "core" / "cognition").glob("*.py")}
        self.assertEqual(
            actual,
            frozen_modules,
            "core/cognition/ is frozen; do not add new modules without an approved architecture decision.",
        )

    def test_god_file_line_budgets(self) -> None:
        """Prevent regression back into monolithic supervisor, memory, orchestration, bootstrap, or HTTP server files."""
        budgets = {
            "human_agent/core/supervisor/brain_loop.py": 1100,
            "human_agent/dashboard/api/server.py": 750,
            "human_agent/core/memory/engine.py": 1500,
            "human_agent/core/orchestration/cerebellum.py": 900,
            "human_agent/core/supervisor/dispatch_coordinator.py": 950,
            "human_agent/bootstrap/app.py": 680,
        }
        for rel, limit in budgets.items():
            line_count = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(
                line_count,
                limit,
                f"{rel} has {line_count} lines (budget: {limit}). Extract cohesive modules instead of growing it.",
            )

    def test_no_silent_exception_swallowing(self) -> None:
        """Broad except handlers must never silently swallow errors with bare `pass` or `...`."""
        violations: list[str] = []
        for py_file in sorted(PKG_ROOT.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                is_broad = node.type is None or (
                    isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException")
                )
                if not is_broad:
                    continue
                is_silent = len(node.body) == 1 and (
                    isinstance(node.body[0], ast.Pass)
                    or (
                        isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and node.body[0].value.value is Ellipsis
                    )
                )
                if is_silent:
                    rel = py_file.relative_to(REPO_ROOT)
                    violations.append(f"{rel}:{node.lineno}")
        self.assertEqual(
            violations,
            [],
            "Silent broad exception handler detected:\n" + "\n".join(violations),
        )

    def test_zero_regex_across_entire_package(self) -> None:
        """Keep regex out of runtime, benchmark scripts, and test validators."""
        violations: list[str] = []
        roots = (PKG_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "tests")
        for py_file in sorted(p for folder in roots for p in folder.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel = py_file.relative_to(REPO_ROOT)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "re" or alias.name.startswith("re."):
                            violations.append(f"{rel}:{node.lineno}: forbidden 'import {alias.name}'")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "re" or node.module.startswith("re."):
                        violations.append(f"{rel}:{node.lineno}: forbidden 'from {node.module} import ...'")
                elif isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "pattern" and py_file.is_relative_to(PKG_ROOT):
                            violations.append(f"{rel}:{node.lineno}: forbidden regex keyword 'pattern='")

        self.assertEqual(
            violations,
            [],
            "Zero-regex architecture guardrail violation:\n" + "\n".join(violations),
        )


if __name__ == "__main__":
    unittest.main()
