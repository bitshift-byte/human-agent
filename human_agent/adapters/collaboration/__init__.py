"""Workspace-level peer discovery and consultation wiring."""

from .service import WorkspacePeerService
from .unified import UnifiedPeerCollaboration

__all__ = ["UnifiedPeerCollaboration", "WorkspacePeerService"]
