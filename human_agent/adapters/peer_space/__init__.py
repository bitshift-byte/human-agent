"""Redis-backed collaboration between Human Agent instances in a trusted room."""

from .settings import PeerSpaceSettings
from .transport import RedisPeerSpace

__all__ = ["PeerSpaceSettings", "RedisPeerSpace"]
