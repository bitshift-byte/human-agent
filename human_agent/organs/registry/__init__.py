"""Public entrypoint for the Organ auto-discovery registry."""

from .loader import discover_organ_plugins

__all__ = ["discover_organ_plugins"]
