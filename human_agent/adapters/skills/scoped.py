"""Expose approved, immutable skill versions only while their owning task executes."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class SkillScope:
    root: Path
    versions: dict[str, str]
    enabled: Callable[[str], bool]
    auto_load: str = ""
    card: tuple[str, str, str] | None = None
    active: bool = True
    loaded: set[str] = field(default_factory=set)

    def record_load(self, skill_id: str, skill_path: str) -> None:
        if self.active and skill_id in self.versions and Path(skill_path) == self.root / ".verified" / skill_id / "SKILL.md":
            self.loaded.add(skill_id)

    def accepts(self, path: Path, content: str) -> bool:
        skill_id = path.parent.name
        return (self.active and path == self.root / ".verified" / skill_id / "SKILL.md"
                and not (self.root / ".verified").is_symlink()
                and path.resolve().is_relative_to(self.root.resolve())
                and self.versions.get(skill_id) == hashlib.sha256(content.encode()).hexdigest()
                and self.enabled(skill_id))


active_scope: ContextVar[SkillScope | None] = ContextVar("active_skill_scope", default=None)


@contextmanager
def scoped_skills(
    root: Path, versions: dict[str, str], enabled: Callable[[str], bool], *, auto_load: str = "",
    card: tuple[str, str, str] | None = None,
) -> Iterator[set[str]]:
    scope = SkillScope(root, versions, enabled, auto_load, card)
    token = active_scope.set(scope)
    try:
        yield scope.loaded
    finally:
        scope.active = False
        active_scope.reset(token)
