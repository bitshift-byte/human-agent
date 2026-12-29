#!/usr/bin/env python3
"""Entry script to launch Human Agent Supervisor (auto-selects project .venv if present)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent
VENV_PY = WORKSPACE / ".venv" / "bin" / "python"
if os.environ.get("HUMAN_AGENT_DESKTOP") != "1" and VENV_PY.is_file() and Path(sys.prefix).resolve() != VENV_PY.parent.parent.resolve():
    os.execv(str(VENV_PY), [str(VENV_PY), *sys.argv])

import argparse
import asyncio

from human_agent.bootstrap import WorkspaceAlreadyRunningError, run_application, run_desktop_application


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch Human Agent Neural Supervisor")
    parser.add_argument("--cli", action="store_true", help="Run in terminal CLI mode without Web Dashboard")
    parser.add_argument("--port", type=int, default=8765, help="Port for Web EEG Dashboard (default: 8765)")
    parser.add_argument("--db-path", type=Path, help="SQLite database path (default: data/brain.db)")
    parser.add_argument("--workspace", type=Path, default=WORKSPACE, help="Separate workspace for this instance")
    parser.add_argument("--agent-home", type=Path, help="Separate Agent Home directory for brain.db, memory, logs, and artifacts")
    args = parser.parse_args()

    try:
        if args.agent_home is not None:
            os.environ["HUMAN_AGENT_HOME"] = str(args.agent_home.expanduser().resolve())
        if os.environ.get("HUMAN_AGENT_DESKTOP") == "1":
            asyncio.run(run_desktop_application())
        else:
            asyncio.run(run_application(
                workspace_dir=args.workspace.resolve(), cli_only=args.cli, port=args.port, db_path=args.db_path,
            ))
    except KeyboardInterrupt:
        print("\n已安全休眠退出。")
    except (WorkspaceAlreadyRunningError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
