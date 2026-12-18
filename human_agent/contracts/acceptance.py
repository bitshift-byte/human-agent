"""Transient normalized evidence. Reports retain only bounded mismatch previews."""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class SheetEvidence:
    names: tuple[str, ...]
    cells: dict[str, str] = field(default_factory=dict)
    formulas: dict[str, str] = field(default_factory=dict)
    csv: bool = False
    numeric: frozenset[str] = frozenset()
    issues: tuple[str, ...] = ()
