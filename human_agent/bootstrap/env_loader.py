"""Minimal zero-dependency .env loader for bootstrap."""

from __future__ import annotations

import os
from pathlib import Path


def load_dotenv_if_present(workspace_dir: Path) -> None:
    env_file = workspace_dir / ".env"
    if not env_file.is_file():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip()
        v = val.strip().strip("'").strip('"')
        if k and k not in os.environ:
            os.environ[k] = v
