"""Public A2A protocol adapter exports."""

from .client import A2AClientAdapter
from .mdns_discovery import (
    A2A_MDNS_SERVICE,
    A2AMdnsDiscovery,
    DiscoveredA2APeer,
    is_allowed_lan_target,
    local_ipv4_interfaces,
)
from .pairing import A2APairingManager, InboundPairingSession, OutboundPairingSession
from .protocol import (
    A2A_PROTOCOL_VERSION,
    A2A_SCHEMA_VERSION,
    ParsedAgentCard,
    build_agent_card,
    build_send_params,
    extract_instruction_from_params,
    extract_task_outcome,
    extract_text_from_parts,
    is_terminal_task_state,
    jsonrpc_error,
    jsonrpc_result,
    normalize_rpc_method,
    parse_agent_card,
)
from .server import A2AServerHandler
from .store import A2AConfigStore, normalize_agent_id, validate_http_url

__all__ = [
    "A2A_MDNS_SERVICE",
    "A2AClientAdapter",
    "A2AConfigStore",
    "A2AMdnsDiscovery",
    "A2APairingManager",
    "A2AServerHandler",
    "A2A_PROTOCOL_VERSION",
    "A2A_SCHEMA_VERSION",
    "DiscoveredA2APeer",
    "InboundPairingSession",
    "OutboundPairingSession",
    "ParsedAgentCard",
    "build_agent_card",
    "build_send_params",
    "extract_instruction_from_params",
    "extract_task_outcome",
    "extract_text_from_parts",
    "is_allowed_lan_target",
    "is_terminal_task_state",
    "jsonrpc_error",
    "jsonrpc_result",
    "local_ipv4_interfaces",
    "normalize_agent_id",
    "normalize_rpc_method",
    "parse_agent_card",
    "validate_http_url",
]
