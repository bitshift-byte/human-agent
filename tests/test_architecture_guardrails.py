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
        private_leaf_modules = {
            "nerve_bus",
            "spreader",
            "guard",
            "rules",
            "scorer",
            "desktop_builder",
            "brain_loop",
            "store",
            "seed_data",
            "client",
            "prompt_codec",
            "worker",
            "loader",
            "organ",
            "server",
            "heartbeat",
            "shell",
            "logger",
            "env_loader",
            "toolset",
            "runner",
            "provider",
            "code_runtime",
            "backend",
            "command_models",
            "command_support",
            "native_os",
            "linux_native",
            "windows_native",
            "micro_vm",
            "mesh_transport",
            "desktop_settings",
            "system_keyring",
            "desktop_models",
            "runtime_settings",
            "redis_transport",
            "identity_crypto",
            "lan_mdns",
            "ws_relay",
            "file_access",
            "snapshot_worktree",
            "structured_edits",
            "stdio",
            "worktree_artifacts",
        }
        violations: list[str] = []

        for py_file in sorted(PKG_ROOT.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    parts = node.module.split(".")
                    if parts[0] == "human_agent" and len(parts) >= 3 and parts[-1] in private_leaf_modules:
                        rel = py_file.relative_to(REPO_ROOT)
                        violations.append(f"{rel}: bypassed package __init__.py via '{node.module}'")

        self.assertEqual(violations, [], "Package boundary bypass detected:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
