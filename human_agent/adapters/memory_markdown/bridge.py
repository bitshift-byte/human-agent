"""Bidirectional USER.md / MEMORY.md <-> Unified Memory Graph adapter."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from human_agent.contracts import (
    MemoryFileKind,
    MemoryMarkdownDocument,
    MemorySyncResult,
    NeuronType,
    utc_now_iso,
)
from human_agent.core.memory import (
    HippocampalMemoryEngine,
    parse_memory_markdown,
    parse_user_markdown,
    render_memory_markdown,
    render_user_markdown,
)
from human_agent.ports import GraphStore

_MAX_MARKDOWN_CHARS = 65536


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete_on_close=False,
    ) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.replace(tmp.name, path)


class WorkspaceMemoryMarkdownBridge:
    """Safely syncs human-editable USER.md & MEMORY.md with the Unified Memory Graph and GraphStore."""

    def __init__(
        self,
        *,
        base_dir: Path,
        graph_store: GraphStore,
        memory_engine: HippocampalMemoryEngine,
        project_key: str = "default",
    ) -> None:
        self._base_dir = Path(base_dir)
        self._graph = graph_store
        self._memory = memory_engine
        self._project_key = project_key or "default"

    def _safe_path(self, kind: MemoryFileKind) -> Path:
        if kind not in ("user", "memory"):
            raise ValueError(f"不支持的记忆文件类型：{kind}")
        if self._base_dir.is_symlink():
            raise ValueError("拒绝读写符号链接形式的记忆目录。")
        self._base_dir.mkdir(parents=True, exist_ok=True)
        resolved_root = self._base_dir.resolve()
        filename = "USER.md" if kind == "user" else "MEMORY.md"
        target = self._base_dir / filename
        if target.is_symlink():
            raise ValueError(f"拒绝读写符号链接形式的 {filename}。")
        if not target.resolve().is_relative_to(resolved_root):
            raise ValueError("记忆文件路径越界，已拦截。")
        return target

    def read_document(self, kind: MemoryFileKind) -> MemoryMarkdownDocument:
        path = self._safe_path(kind)
        if not path.is_file():
            self.export_from_memory(kind)
        content = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        prefix = "user_md:" if kind == "user" else "memory_md:"
        synced_facts = sum(
            1 for edge in self._memory.query_facts(include_historical=False, limit=200)
            if edge.src_id.startswith(prefix)
        )
        return MemoryMarkdownDocument(
            kind=kind,
            path=str(path),
            content=content,
            updated_at=utc_now_iso(),
            synced_facts=synced_facts,
        )

    def write_and_sync(self, kind: MemoryFileKind, content: str) -> MemorySyncResult:
        if not isinstance(content, str) or len(content) > _MAX_MARKDOWN_CHARS:
            raise ValueError(f"Markdown 内容长度必须在 0 至 {_MAX_MARKDOWN_CHARS} 字符之间。")
        path = self._safe_path(kind)
        _atomic_write_text(path, content.rstrip() + "\n" if content.strip() else "")
        now = utc_now_iso()
        imported = 0

        if kind == "user":
            entries = parse_user_markdown(content)
            for slot, fact_text in entries:
                sig = hashlib.sha256(fact_text.encode("utf-8")).hexdigest()[:12]
                self._memory.record_fact(
                    src_id=f"user_md:{slot}",
                    relation="user_preference",
                    dst_id=f"mdval:{sig}",
                    fact_text=fact_text,
                    project_key=self._project_key,
                    confidence=0.95,
                    weight=0.95,
                    valid_from=now,
                )
                imported += 1
        else:
            entries_mem = parse_memory_markdown(content)
            for category, slot, fact_text in entries_mem:
                sig = hashlib.sha256(fact_text.encode("utf-8")).hexdigest()[:12]
                self._memory.record_fact(
                    src_id=f"memory_md:{category}:{slot}",
                    relation=f"memory_{category}",
                    dst_id=f"mdval:{sig}",
                    fact_text=fact_text,
                    project_key=self._project_key,
                    confidence=0.94,
                    weight=0.93,
                    valid_from=now,
                )
                imported += 1

        return MemorySyncResult(
            kind=kind,
            path=str(path),
            imported_count=imported,
            exported_count=0,
            updated_at=now,
        )

    def export_from_memory(self, kind: MemoryFileKind) -> MemorySyncResult:
        path = self._safe_path(kind)
        existing = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        now = utc_now_iso()
        facts = self._memory.query_facts(include_historical=False, limit=120)
        exported = 0

        if kind == "user":
            habits = [
                f"{n.title}：{n.core_summary}"
                for n in self._graph.list_neurons()
                if n.neuron_type == NeuronType.HABIT and n.retired_at is None
            ][:20]
            pref_facts = [
                f.fact_text
                for f in facts
                if f.src_id.startswith(("pref:", "user_md:"))
            ][:20]
            exported = len(habits) + len(pref_facts)
            rendered = render_user_markdown(existing, habits, pref_facts)
        else:
            constraints, decisions = self._memory.collect_project_signals(self._project_key)
            active_facts = [
                f.fact_text
                for f in facts
                if f.relation != "mentions"
                and not f.src_id.startswith(("pref:", "user_md:"))
            ][:16]
            exported = len(constraints) + len(decisions) + len(active_facts)
            rendered = render_memory_markdown(existing, constraints, decisions, active_facts)

        _atomic_write_text(path, rendered)
        return MemorySyncResult(
            kind=kind,
            path=str(path),
            imported_count=0,
            exported_count=exported,
            updated_at=now,
        )
