"""Select a collaboration transport without importing optional server dependencies."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path

from human_agent.ports import PeerTransport

from .settings import PeerSpaceSettings


def build_peer_transport(
    settings: PeerSpaceSettings, workspace: Path, *, state_root: Path | None = None,
) -> PeerTransport:
    if settings.mode == "redis":
        try:
            from .redis_transport import RedisPeerSpace
        except ModuleNotFoundError as exc:
            if exc.name != "redis":
                raise
            raise ValueError("Redis 协作需要安装 human-agent 的 redis 可选依赖。") from exc
        return RedisPeerSpace(settings)

    from .mesh_transport import MeshPeerTransport

    workspace = workspace.resolve()
    if state_root is None:
        if sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support" / "HumanAgent"
        elif os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "HumanAgent"
        else:
            base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "human-agent"
        state_root = base.resolve() / "peer-spaces"
    root = Path(os.path.abspath(state_root))
    if root.resolve() != root or root.is_relative_to(workspace):
        raise ValueError("协作状态需要存放在独立的应用数据目录。")
    key = hashlib.sha256(os.fsencode(workspace)).hexdigest()
    state = root / key
    for directory in (root, state):
        if directory.is_symlink():
            raise ValueError("协作状态目录包含符号链接。")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("协作状态目录需要当前用户独占权限。")
    if settings.mode == "lan":
        from .lan_mdns import LanMdnsWire
        wire = LanMdnsWire(settings)
    elif settings.mode == "relay":
        from .ws_relay import WsRelayWire
        wire = WsRelayWire(settings)
    else:
        raise ValueError("协作传输尚未启用。")
    return MeshPeerTransport(settings, wire, state)
