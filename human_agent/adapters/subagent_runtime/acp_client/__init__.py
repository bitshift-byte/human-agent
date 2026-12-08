"""ACP v1 client for a subprocess whose stdio has been opened by an isolated launcher."""

from .stdio import ACPStdioClient

__all__ = ["ACPStdioClient"]
