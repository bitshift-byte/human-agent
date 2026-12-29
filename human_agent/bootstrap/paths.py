"""User-owned destinations for the installed desktop application."""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DesktopPaths:
    root: Path

    @classmethod
    def open(cls, root: Path | None = None) -> DesktopPaths:
        if root is None:
            override = os.environ.get("HUMAN_AGENT_DESKTOP_DATA_DIR")
            if override:
                root = Path(override).expanduser()
            elif sys.platform == "darwin":
                root = Path.home() / "Library" / "Application Support" / "HumanAgent"
            elif os.name == "nt":
                root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "HumanAgent"
            else:
                root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "HumanAgent"
        absolute = Path(os.path.abspath(root))
        target = absolute.parent.resolve() / absolute.name
        if target.is_symlink() or target in {Path.home(), Path(target.anchor)}:
            raise ValueError("桌面版应用数据必须使用独立的用户目录。")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = target.lstat()
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("桌面版应用数据目录需要当前用户独占权限。")
        if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise ValueError("应用数据目录不能是重解析点。")
        return cls(target)

    @property
    def brain(self) -> Path:
        return self.root / "brain.db"

    @property
    def configuration(self) -> Path:
        return self.root / "settings.json"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def artifacts(self) -> Path:
        return self.root / "artifacts"

    @staticmethod
    def private_directory(directory: Path) -> Path:
        if directory.is_symlink():
            raise ValueError("应用数据子目录不能是符号链接。")
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("应用数据子目录必须是普通目录。")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("应用数据子目录需要当前用户独占权限。")
        return directory

    @property
    def workspace_during_setup(self) -> Path:
        return self.private_directory(self.root / "workspace")


def resolve_agent_home(env: dict[str, str] | None = None) -> Path | None:
    """Resolve optional HUMAN_AGENT_HOME for decoupling brain state from the active project directory."""
    source = os.environ if env is None else env
    raw = (source.get("HUMAN_AGENT_HOME") or "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("HUMAN_AGENT_HOME 请填写绝对路径。")
    absolute = Path(os.path.abspath(candidate))
    target = absolute.parent.resolve() / absolute.name
    if target.is_symlink() or target in {Path.home().resolve(), Path(target.anchor)}:
        raise ValueError("HUMAN_AGENT_HOME 必须使用独立的目录（不能是根目录或用户主目录本身）。")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    return target
