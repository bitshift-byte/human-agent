"""Persistent non-secret desktop configuration."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DesktopRuntimeConfig:
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    workspace: str = ""
    sandbox: str = "auto"
    peer_mode: str = "lan"
    relay_url: str = ""
