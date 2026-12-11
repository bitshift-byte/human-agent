"""Parse a monitor receipt without granting access to caller-selected files or URLs."""

from collections.abc import Callable
from typing import Any

from human_agent.contracts import ObservationEvent, ObservationSourceKind


def parse_webhook(payload: dict[str, Any], reference: Callable[[str], str | None]) -> ObservationEvent:
    source_id, title, summary = (payload.get(key) for key in ("source_id", "title", "summary"))
    if not all(isinstance(value, str) and value.strip() for value in (source_id, title, summary)):
        raise ValueError("请提供信号源、标题和摘要。")
    severity = payload.get("severity_hint", 0.95)
    if type(severity) not in (int, float) or not 0 <= severity <= 1:
        raise ValueError("严重程度必须在 0 和 1 之间。")
    evidence_path = payload.get("evidence_path", "")
    if not isinstance(evidence_path, str) or (evidence_path and reference(evidence_path) is None):
        raise ValueError("证据必须是本机已配置的测试回执或日志。")
    incident_key = payload.get("incident_key", "")
    if not isinstance(incident_key, str):
        raise ValueError("事件指纹必须是文本。")
    return ObservationEvent.create(
        ObservationSourceKind.WEBHOOK, source_id, title, summary, incident_key=incident_key,
        severity_hint=severity, raw_ref=reference(evidence_path) if evidence_path else None,
    )
