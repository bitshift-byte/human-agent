"""CLI organ plugin entrypoint."""

from .organ import create_organ

requires_cli = True

__all__ = ["create_organ", "requires_cli"]
