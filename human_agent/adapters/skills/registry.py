"""Filesystem scanner and progressive reader for agentskills.io skill directories."""

from __future__ import annotations

import os
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any, Literal

from human_agent.contracts import MAX_SKILL_CHARS, AgentSkillDocument, AgentSkillMetadata

from .parser import parse_allowed_tools, parse_skill_frontmatter
from .scoped import active_scope

SkillSource = Literal["workspace", "user_home", "custom"]
_MAX_SKILL_FILE_BYTES = 128 * 1024
_MAX_BODY_CHARS = 12000
_MAX_REFERENCE_CHARS = 6000
_SKILL_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_TOPIC_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_LOWER_HEX = frozenset("0123456789abcdef")
_CUE_DELIMITERS = str.maketrans({ch: " " for ch in ",，。；;、/|:"})


def _slugify(value: str, allowed: frozenset[str]) -> str:
    out: list[str] = []
    prev_sep = False
    for ch in value.lower():
        if ch in allowed:
            out.append(ch)
            prev_sep = False
        elif not prev_sep:
            out.append("_")
            prev_sep = True
    return "".join(out).strip("_")


def _is_learned_skill_id(skill_id: str) -> bool:
    return (
        len(skill_id) == 28
        and skill_id.startswith("learned_")
        and all(ch in _LOWER_HEX for ch in skill_id[8:])
    )


def _first_summary_line(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if stripped:
            return stripped[:180]
    return "外部技能说明"


def _list_subfiles(skill_dir: Path, subdir_name: str, *, limit: int = 50) -> list[str]:
    sub = skill_dir / subdir_name
    if not sub.is_dir() or sub.is_symlink():
        return []
    resolved_root = skill_dir.resolve()
    files: list[str] = []
    for path in sorted(sub.rglob("*")):
        if len(files) >= limit:
            break
        if path.is_symlink() or not path.is_file():
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(resolved_root):
            continue
        files.append(path.relative_to(skill_dir).as_posix())
    return files


class AgentSkillRegistry:
    def __init__(self, roots: Sequence[tuple[SkillSource, Path]]) -> None:
        self._roots: list[tuple[SkillSource, Path]] = [(src, Path(p)) for src, p in roots]

    @property
    def source_roots(self) -> tuple[Path, ...]:
        return tuple(path.absolute() for _, path in self._roots)

    @classmethod
    def from_workspace(
        cls,
        workspace: Path,
        *,
        include_user_home: bool = True,
    ) -> AgentSkillRegistry:
        roots: list[tuple[SkillSource, Path]] = [
            ("workspace", workspace / ".agents" / "skills"),
            ("workspace", workspace / ".human-agent" / "skills"),
        ]
        if include_user_home and os.environ.get("HUMAN_AGENT_DISABLE_USER_SKILLS", "0") != "1":
            roots.append(("user_home", Path.home() / ".agents" / "skills"))
        extra = os.environ.get("HUMAN_AGENT_SKILLS_DIRS", "").strip()
        if extra:
            for raw in extra.split(os.pathsep):
                if raw.strip():
                    roots.append(("custom", Path(raw.strip())))
        return cls(roots)

    def _scan(self, *, allowed_skill_ids: Collection[str] | None = None) -> dict[str, AgentSkillMetadata]:
        discovered: dict[str, AgentSkillMetadata] = {}
        if allowed_skill_ids is not None and not allowed_skill_ids:
            return discovered
        scope = active_scope.get()
        roots = list(self._roots)
        if scope and scope.versions and ("workspace", scope.root) in roots:
            roots.insert(0, ("workspace", scope.root / ".verified"))
        for source, root_dir in roots:
            managed = root_dir.name == ".verified"
            if not root_dir.is_dir() or root_dir.is_symlink():
                continue
            try:
                resolved_root = root_dir.resolve()
                children = sorted(root_dir.iterdir(), key=lambda p: p.name.casefold())
            except OSError:
                continue
            for entry in children:
                skill_id = _slugify(entry.name, _SKILL_ID_CHARS) or "skill"
                # Reserved IDs cannot fall through to a same-named user or workspace skill on revocation.
                if not managed and _is_learned_skill_id(skill_id):
                    continue
                if managed and (not scope or entry.name not in scope.versions):
                    continue
                if skill_id in discovered or (allowed_skill_ids is not None and skill_id not in allowed_skill_ids):
                    continue
                if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
                    continue
                skill_md = entry / "SKILL.md"
                if not skill_md.is_file() or skill_md.is_symlink():
                    continue
                try:
                    resolved_md = skill_md.resolve()
                    if not resolved_md.is_relative_to(resolved_root):
                        continue
                    if skill_md.stat().st_size > _MAX_SKILL_FILE_BYTES:
                        continue
                    raw = skill_md.read_bytes().decode("utf-8", errors="replace")
                except OSError:
                    continue

                if managed and (not scope or not scope.accepts(skill_md, raw)):
                    continue
                fm, body = parse_skill_frontmatter(raw)
                name = str(fm.get("name") or entry.name).strip()[:80] or entry.name
                desc = str(fm.get("description") or "").strip()[:300] or _first_summary_line(body)
                allowed = parse_allowed_tools(fm.get("allowed-tools") or fm.get("allowed_tools"))
                refs = [] if managed else _list_subfiles(entry, "references")
                assets = [] if managed else _list_subfiles(entry, "assets")
                scripts = [] if managed else _list_subfiles(entry, "scripts")
                discovered[skill_id] = AgentSkillMetadata(
                    skill_id=skill_id,
                    name=name,
                    description=desc,
                    source=source,
                    skill_dir=str(entry),
                    skill_md_path=str(skill_md),
                    has_scripts=bool(scripts),
                    has_references=bool(refs),
                    has_assets=bool(assets),
                    allowed_tools=allowed,
                    reference_files=[*refs, *assets],
                    script_files=scripts,
                )
        return discovered

    def list_skills(self, *, allowed_skill_ids: Collection[str] | None = None) -> list[AgentSkillMetadata]:
        return list(self._scan(allowed_skill_ids=allowed_skill_ids).values())

    def search_skills(
        self, query: str = "", *, limit: int = 8, allowed_skill_ids: Collection[str] | None = None,
    ) -> list[AgentSkillMetadata]:
        skills = self.list_skills(allowed_skill_ids=allowed_skill_ids)
        terms = [tok for tok in query.casefold().split() if tok]
        if not terms:
            return skills[:max(1, min(limit, 24))]
        scored: list[tuple[int, AgentSkillMetadata]] = []
        for skill in skills:
            hay = f"{skill.skill_id} {skill.name} {skill.description}".casefold()
            hits = sum(
                3 if term in skill.skill_id.casefold() else 2 if term in skill.name.casefold() else 1
                for term in terms if term in hay
            )
            if hits > 0:
                scored.append((hits, skill))
        scored.sort(key=lambda item: (-item[0], item[1].skill_id))
        return [item[1] for item in scored[:max(1, min(limit, 24))]]

    def read_skill(self, skill_id: str) -> AgentSkillDocument | None:
        skill_id = skill_id.strip()
        meta = self._scan(allowed_skill_ids={skill_id}).get(skill_id)
        if meta is None:
            return None
        path = Path(meta.skill_md_path)
        if not path.is_file() or path.is_symlink():
            return None
        raw = path.read_bytes().decode("utf-8", errors="replace")
        if path.parent.parent.name == ".verified":
            scope = active_scope.get()
            if not scope or not scope.accepts(path, raw):
                return None
        fm, body = parse_skill_frontmatter(raw)
        return AgentSkillDocument(
            metadata=meta,
            body_markdown=body[:_MAX_BODY_CHARS],
            frontmatter=fm,
        )

    def read_reference(self, skill_id: str, rel_path: str) -> str:
        skill_id = skill_id.strip()
        meta = self._scan(allowed_skill_ids={skill_id}).get(skill_id)
        if meta is None:
            raise KeyError(f"未找到外部技能：{skill_id}")
        if Path(meta.skill_dir).parent.name == ".verified":
            raise ValueError("自动提炼的技能只允许读取已批准的技能正文。")
        clean_rel = rel_path.strip().replace("\\", "/")
        if not clean_rel or "\0" in clean_rel or clean_rel.startswith("/"):
            raise ValueError("参考文件路径必须为相对路径。")
        parts = Path(clean_rel).parts
        if ".." in parts or not parts or parts[0] not in {"references", "assets"}:
            raise ValueError("仅允许读取技能目录下的 references/ 或 assets/ 文件。")

        skill_dir = Path(meta.skill_dir)
        resolved_root = skill_dir.resolve()
        candidate = skill_dir
        for part in parts:
            candidate = candidate / part
            if candidate.is_symlink():
                raise ValueError("禁止读取指向技能目录外部的符号链接。")
        if not candidate.is_file():
            raise FileNotFoundError(f"参考文件不存在：{clean_rel}")
        if not candidate.resolve().is_relative_to(resolved_root):
            raise ValueError("参考文件路径越界。")
        return candidate.read_text(encoding="utf-8", errors="replace")[:_MAX_REFERENCE_CHARS]

    def import_to_organ_proposal(
        self,
        skill_id: str,
        *,
        capability_profile: str = "research_readonly",
    ) -> dict[str, Any]:
        doc = self.read_skill(skill_id)
        if doc is None:
            raise KeyError(f"未找到外部技能：{skill_id}")
        meta = doc.metadata
        if Path(meta.skill_dir).parent.name == ".verified":
            raise ValueError("当前对话的技能不能转为长期专员，请在技能成长中单独授权迁移。")
        topic_raw = _slugify(f"skill_{meta.skill_id}", _TOPIC_CHARS)
        if not topic_raw or not topic_raw[0].isalpha():
            topic_raw = f"skill_{topic_raw}"
        topic_key = topic_raw[:48]
        display_name = (meta.name or meta.skill_id).strip()[:64]
        core_summary = (meta.description or display_name).strip()[:80]

        candidates: list[str] = [
            meta.skill_id[:48],
            display_name[:48],
        ]
        for token in meta.description.translate(_CUE_DELIMITERS).split():
            tok = token.strip()
            if len(tok) >= 2:
                candidates.append(tok[:48])
        for fallback in ("外部技能", "技能手册", "标准流程", "专业任务", "操作指南"):
            candidates.append(fallback)

        cues: list[str] = []
        seen_fold: set[str] = set()
        for cand in candidates:
            if not cand or cand.casefold() in seen_fold:
                continue
            seen_fold.add(cand.casefold())
            cues.append(cand)
            if len(cues) >= 8:
                break

        skill_markdown = (doc.body_markdown or core_summary).strip()[:MAX_SKILL_CHARS]
        return {
            "topic_key": topic_key,
            "display_name": display_name,
            "capability_profile": capability_profile,
            "trigger_cues": cues,
            "core_summary": core_summary,
            "skill_markdown": skill_markdown,
            "pinned": True,
        }
