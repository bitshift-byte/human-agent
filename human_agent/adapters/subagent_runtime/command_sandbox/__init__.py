"""OS-level isolation for subagent workspace commands."""

from human_agent.contracts import CommandArtifact

from .backend import SandboxRouter, build_command_sandbox
from .command_support import command_refusal
from .docker import execute_workspace_command
from .external_root import ExternalReadTarget, resolve_external_read_target
from .scope_resolver import WorkspaceScopeResolver
from .file_access import is_reparse_point, open_directory
from .rollback import RollbackConflictError, WorkspaceRollbackStore
from .workspace import WorkspaceBoundaryError, WorkspaceFiles, clone_fd_cow

__all__ = [
    "CommandArtifact", "ExternalReadTarget", "RollbackConflictError", "SandboxRouter", "WorkspaceBoundaryError",
    "WorkspaceFiles", "WorkspaceRollbackStore", "build_command_sandbox", "clone_fd_cow", "command_refusal",
    "execute_workspace_command", "is_reparse_point", "open_directory", "resolve_external_read_target",
    "WorkspaceScopeResolver",
]

# Fixed offline experiments share the command sandbox's local engine checks and cleanup.
from .docker import (
    IMAGE as DOCKER_IMAGE,
    _PROXY_VARIABLES as DOCKER_PROXIES,
    _docker_query as docker_query,
    _docker_ready as docker_ready,
    _remove_container as remove_container,
)

__all__ += ["DOCKER_IMAGE", "DOCKER_PROXIES", "docker_query", "docker_ready", "remove_container"]
