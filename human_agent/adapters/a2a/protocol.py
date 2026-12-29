"""Lightweight native A2A (Agent2Agent) protocol models, AgentCard codec, and JSON-RPC helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from human_agent.contracts import (
    PEER_CAPABILITY_LABELS,
    A2AServerConfig,
    PeerSkill,
    is_valid_peer_capability,
    peer_capability_label,
)

A2A_PROTOCOL_VERSION = "0.3.0"
A2A_SCHEMA_VERSION = "1.0"

_METHOD_ALIASES = {
    "message/send": "message/send",
    "SendMessage": "message/send",
    "message/stream": "message/stream",
    "SendStreamingMessage": "message/stream",
    "tasks/get": "tasks/get",
    "GetTask": "tasks/get",
    "tasks/cancel": "tasks/cancel",
    "CancelTask": "tasks/cancel",
}

_TERMINAL_STATES = frozenset({"completed", "failed", "canceled", "rejected"})
_SKILL_ALLOWED = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-")


@dataclass(frozen=True, slots=True)
class ParsedAgentCard:
    name: str
    description: str
    rpc_url: str
    protocol_version: str
    streaming: bool
    skills: tuple[PeerSkill, ...]


def normalize_rpc_method(method: object) -> str | None:
    if not isinstance(method, str):
        return None
    return _METHOD_ALIASES.get(method.strip())


def jsonrpc_result(rpc_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def jsonrpc_error(rpc_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rpc_id, "error": err}


def _normalize_skill_id(raw_id: str, index: int) -> str:
    chars: list[str] = []
    prev_dash = False
    for ch in raw_id.strip():
        if ch in _SKILL_ALLOWED:
            chars.append(ch)
            prev_dash = False
        elif not prev_dash:
            chars.append("-")
            prev_dash = True
    cleaned = "".join(chars).strip("-.")
    if cleaned and is_valid_peer_capability(cleaned):
        return cleaned[:64]
    return f"skill_{index + 1}"


def parse_agent_card(raw: dict[str, Any], fallback_url: str = "") -> ParsedAgentCard:
    if not isinstance(raw, dict):
        raise ValueError("AgentCard 必须是 JSON 对象。")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("AgentCard 缺少有效的 name 字段。")
    description = str(raw.get("description") or "").strip()[:600]

    rpc_url = ""
    interfaces = raw.get("supportedInterfaces")
    if isinstance(interfaces, list):
        for iface in interfaces:
            if not isinstance(iface, dict):
                continue
            binding = str(iface.get("protocolBinding") or "").strip().upper()
            candidate = str(iface.get("url") or "").strip()
            if candidate and binding in {"JSONRPC", "JSON-RPC", ""}:
                rpc_url = candidate
                break
    if not rpc_url:
        rpc_url = str(raw.get("url") or "").strip()
    if not rpc_url:
        rpc_url = fallback_url.strip()
    if not rpc_url:
        raise ValueError("AgentCard 缺少可调用的 url 端点。")

    caps = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}
    streaming = bool(caps.get("streaming", False))
    protocol_version = str(
        raw.get("protocolVersion")
        or caps.get("a2aVersion")
        or raw.get("schemaVersion")
        or A2A_PROTOCOL_VERSION
    ).strip()

    skills: list[PeerSkill] = []
    seen_ids: set[str] = set()
    raw_skills = raw.get("skills")
    if isinstance(raw_skills, list):
        for idx, item in enumerate(raw_skills[:32]):
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id") or item.get("name") or "").strip()
            if not raw_id:
                continue
            sid = _normalize_skill_id(raw_id, idx)
            if sid in seen_ids:
                continue
            seen_ids.add(sid)
            sname = str(item.get("name") or sid).strip()[:120]
            sdesc = str(item.get("description") or "").strip()[:400]
            raw_tags = item.get("tags")
            tags = tuple(
                str(tag).strip()[:64]
                for tag in (raw_tags if isinstance(raw_tags, list) else [])
                if isinstance(tag, str) and tag.strip()
            )[:12]
            skills.append(PeerSkill(id=sid, name=sname, description=sdesc, tags=tags))

    return ParsedAgentCard(
        name=name[:192],
        description=description,
        rpc_url=rpc_url,
        protocol_version=protocol_version,
        streaming=streaming,
        skills=tuple(skills),
    )


def build_agent_card(config: A2AServerConfig, base_url: str) -> dict[str, Any]:
    origin = (config.public_url or base_url).rstrip("/")
    rpc_url = f"{origin}/a2a"
    skills = []
    for cap in config.capabilities:
        label = peer_capability_label(cap)
        tags = [cap, label]
        if cap in PEER_CAPABILITY_LABELS:
            tags.append("human-agent")
        skills.append({
            "id": cap,
            "name": label,
            "description": f"围绕共享目录中的只读资料提供「{label}」方面的事实核对与建议。",
            "tags": list(dict.fromkeys(tags)),
            "inputModes": ["text/plain"],
            "outputModes": ["text/plain"],
        })

    card: dict[str, Any] = {
        "schemaVersion": A2A_SCHEMA_VERSION,
        "protocolVersion": A2A_PROTOCOL_VERSION,
        "name": config.name or "Human Agent",
        "description": config.description or "Human Agent 只读共享协作助手",
        "url": rpc_url,
        "version": "2.0.0",
        "supportedInterfaces": [
            {
                "url": rpc_url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_SCHEMA_VERSION,
            }
        ],
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": skills,
    }
    if config.require_auth:
        card["securitySchemes"] = {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
            },
            "apiKeyAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "X-API-Key",
            },
        }
        card["security"] = [{"bearerAuth": []}, {"apiKeyAuth": []}]
    return card


def build_send_params(
    instruction: str,
    *,
    message_id: str,
    context_id: str | None = None,
    capability: str = "",
    source_needed: str | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if capability:
        metadata["capability"] = capability
    if source_needed:
        metadata["source_needed"] = source_needed
    message: dict[str, Any] = {
        "kind": "message",
        "role": "user",
        "messageId": message_id,
        "parts": [{"kind": "text", "text": instruction}],
    }
    if context_id:
        message["contextId"] = context_id
    if metadata:
        message["metadata"] = metadata
    return {
        "message": message,
        "configuration": {
            "acceptedOutputModes": ["text/plain"],
            "blocking": True,
        },
    }


def extract_text_from_parts(parts: Any) -> str:
    if not isinstance(parts, list):
        return ""
    chunks: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        kind = part.get("kind") or part.get("type")
        if kind == "text" or ("text" in part and isinstance(part["text"], str)):
            text = str(part.get("text") or "").strip()
            if text:
                chunks.append(text)
    return "\n".join(chunks).strip()


def extract_instruction_from_params(params: dict[str, Any]) -> tuple[str, str, str, str | None]:
    """Return (instruction, context_id, capability, source_needed) from A2A message/send params."""
    message = params.get("message")
    if not isinstance(message, dict):
        raise ValueError("缺少有效的 message 对象。")
    text = extract_text_from_parts(message.get("parts"))
    if not text:
        raise ValueError("message.parts 中缺少有效的文本内容。")
    if len(text.encode("utf-8")) > 16_384:
        raise ValueError("协作请求文本超出 16 KB 限制。")
    context_id = str(message.get("contextId") or params.get("contextId") or "").strip()[:128]
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    capability = str(metadata.get("capability") or "research").strip()
    if not is_valid_peer_capability(capability):
        capability = "research"
    raw_source = metadata.get("source_needed")
    source_needed = str(raw_source).strip()[:240] if isinstance(raw_source, str) and raw_source.strip() else None
    return text, context_id, capability, source_needed


def extract_task_outcome(result: dict[str, Any]) -> tuple[str, str, str]:
    """Extract (task_id, state, text) from a Task, Message, or stream update payload."""
    if not isinstance(result, dict):
        return "", "failed", ""
    kind = str(result.get("kind") or "").strip().lower()
    if kind == "message" or ("role" in result and "parts" in result and "status" not in result):
        return str(result.get("taskId") or ""), "completed", extract_text_from_parts(result.get("parts"))

    if kind == "artifact-update" and isinstance(result.get("artifact"), dict):
        text = extract_text_from_parts(result["artifact"].get("parts"))
        return str(result.get("taskId") or ""), "working", text

    task_id = str(result.get("id") or result.get("taskId") or "").strip()
    status = result.get("status") if isinstance(result.get("status"), dict) else {}
    state = str(status.get("state") or "").strip().lower()
    # Normalize v1.0 TASK_STATE_* enum strings if encountered.
    if state.startswith("task_state_"):
        state = state.removeprefix("task_state_").replace("_", "-")
    if not state:
        state = "completed" if result.get("artifacts") else "working"

    texts: list[str] = []
    artifacts = result.get("artifacts")
    if isinstance(artifacts, list):
        for artifact in artifacts:
            if isinstance(artifact, dict):
                chunk = extract_text_from_parts(artifact.get("parts"))
                if chunk:
                    texts.append(chunk)
    status_msg = status.get("message")
    if isinstance(status_msg, dict):
        chunk = extract_text_from_parts(status_msg.get("parts"))
        if chunk and chunk not in texts:
            texts.append(chunk)
    return task_id, state, "\n".join(texts).strip()


def is_terminal_task_state(state: str) -> bool:
    return state in _TERMINAL_STATES or state == "input-required"
