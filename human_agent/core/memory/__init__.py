"""Public entrypoint for HCME v2 core memory engine."""

from .engine import HippocampalMemoryEngine, mask_large_payload, stated_choices
from .fact_slots import (
    DEFAULT_FACT_SLOTS,
    FactSlotRegistry,
    FactSlotSpec,
    StructuredFactProposal,
    extract_open_fact_proposals,
)
from .markdown_codec import (
    SYNC_END,
    SYNC_START,
    parse_memory_markdown,
    parse_user_markdown,
    render_memory_markdown,
    render_user_markdown,
    strip_synced_section,
)

__all__ = [
    "DEFAULT_FACT_SLOTS",
    "FactSlotRegistry",
    "FactSlotSpec",
    "StructuredFactProposal",
    "extract_open_fact_proposals",
    "HippocampalMemoryEngine", "mask_large_payload", "stated_choices",
    "SYNC_END",
    "SYNC_START",
    "parse_memory_markdown",
    "parse_user_markdown",
    "render_memory_markdown",
    "render_user_markdown",
    "strip_synced_section",
]
