from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from human_agent.contracts import PEER_CAPABILITIES


_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")


def valid_id(value: object, limit: int = 64) -> bool:
    return isinstance(value, str) and len(value) <= limit and _IDENTIFIER.fullmatch(value) is not None


def valid_text(value: object, limit: int) -> bool:
    if not isinstance(value, str) or len(value) > limit:
        return False
    try:
        return len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


@dataclass(frozen=True, slots=True)
class PeerSpaceSettings:
    url: str = field(repr=False)
    instance_id: str
    space_name: str = "office"
    instance_name: str = ""
    instance_title: str = ""
    instance_capabilities: tuple[str, ...] = ()
    request_timeout: float = 120

    def __post_init__(self) -> None:
        try:
            parsed = urlsplit(self.url)
            valid_url = (
                parsed.scheme in {"redis", "rediss"} and bool(parsed.hostname) and parsed.port != 0
            ) or (parsed.scheme == "unix" and bool(parsed.path))
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("HUMAN_AGENT_SPACE_URL 必须是有效的 Redis URL。")
        if not valid_id(self.space_name) or not valid_id(self.instance_id):
            raise ValueError("共享空间名称和实例 ID 必须使用至多 64 个字母、数字、点、下划线或连字符。")
        name = self.instance_name or self.instance_id
        if not valid_text(name, 192) or not valid_text(self.instance_title, 192):
            raise ValueError("实例显示名和头衔必须是至多 192 字节的 UTF-8 文本。")
        if any(capability not in PEER_CAPABILITIES for capability in self.instance_capabilities):
            raise ValueError("HUMAN_AGENT_INSTANCE_CAPABILITIES 包含未定义的能力类别。")
        if not math.isfinite(self.request_timeout) or not 0.05 <= self.request_timeout <= 300:
            raise ValueError("协作请求时限必须在 0.05 到 300 秒之间。")
        object.__setattr__(self, "instance_name", name)
        object.__setattr__(self, "instance_capabilities", tuple(dict.fromkeys(self.instance_capabilities)))

    @classmethod
    def from_env(cls) -> PeerSpaceSettings | None:
        url = os.getenv("HUMAN_AGENT_SPACE_URL", "").strip()
        if not url:
            return None
        return cls(
            url=url,
            instance_id=os.getenv("HUMAN_AGENT_INSTANCE_ID", "").strip(),
            space_name=os.getenv("HUMAN_AGENT_SPACE_NAME", "").strip() or "office",
            instance_name=os.getenv("HUMAN_AGENT_INSTANCE_NAME", "").strip(),
            instance_title=os.getenv("HUMAN_AGENT_INSTANCE_TITLE", "").strip(),
            instance_capabilities=tuple(
                capability.strip()
                for capability in os.getenv("HUMAN_AGENT_INSTANCE_CAPABILITIES", "").split(",")
                if capability.strip()
            ),
        )
