"""Workspace collaboration transport adapters."""

from .settings import PeerSpaceSettings
from .transport import build_peer_transport

__all__ = ["PeerSpaceSettings", "RedisPeerSpace", "build_peer_transport"]


def __getattr__(name: str):
    if name == "RedisPeerSpace":
        from .redis_transport import RedisPeerSpace
        return RedisPeerSpace
    raise AttributeError(name)
