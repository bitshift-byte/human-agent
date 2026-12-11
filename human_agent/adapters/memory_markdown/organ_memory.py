"""Read bound memory and mirror private, program-governed notes."""

from __future__ import annotations

import hashlib
import logging
import os
import stat
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import is_reparse_point, open_directory
from human_agent.contracts import (
    MAX_ORGAN_MEMORY_CHARS, MemoryBindingConfig, OrganCapabilityProfile, OrganLifecycleStatus, TaskContextPack,
    estimate_text_tokens,
)
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.ports import DynamicOrganStore

logger = logging.getLogger(__name__)
_DIRECT_PREFIX = "- 专员记录："
_NIGHTLY_PREFIX = "- 验收经验："
_MAX_DIRECT_CHARS = 500
_MAX_DIRECT_NOTES = 32


def fit_memory_context(sections: Iterable[str], budget: int) -> str:
    """Share the budget across the available sources and count the rendered separators."""
    sources = [text.strip() for text in sections if text.strip()]
    context = ""
    for index, source in enumerate(sources):
        used = estimate_text_tokens(context)
        share = max(0, budget - used) // (len(sources) - index)
        prefix = context + "\n\n" if context else ""
        limit = bisect_right(
            range(len(source) + 1), used + share,
            key=lambda offset: estimate_text_tokens(prefix + source[:offset]),
        ) - 1
        if limit > 0:
            context = (prefix + source[:limit]).rstrip()
    return context


def render_ticket_context(pack: TaskContextPack | None, instruction: str, binding: MemoryBindingConfig) -> str:
    if pack is None:
        return ""
    scoped = replace(
        pack,
        applied_habits=pack.applied_habits if binding.inherit_user_profile else [],
        topic_goal=pack.topic_goal if binding.inherit_project_context else "",
        recent_artifacts=pack.recent_artifacts if binding.inherit_project_context else [],
        recent_context=pack.recent_context if binding.inherit_project_context else "",
    )
    return scoped.render(instruction)


class SpecialistMemory:
    def __init__(self, store: DynamicOrganStore, engine: HippocampalMemoryEngine, global_dir: Path) -> None:
        self._store = store
        self._engine = engine
        self._global_dir = global_dir

    @staticmethod
    def _namespaces(organ_id: str, binding: MemoryBindingConfig) -> list[str]:
        return [
            *([f"organ:{organ_id}"] if binding.private_memory else []),
            *(f"shared:{name.removeprefix('shared:')}" for name in binding.shared_namespaces),
        ]

    def _private_text(self, organ_id: str) -> str:
        try:
            return self._store.read_memory_md(organ_id)
        except (KeyError, OSError, ValueError):
            logger.warning("Unable to read private memory for %s", organ_id, exc_info=True)
            return ""

    def _global_text(self, name: str) -> str:
        try:
            with open_directory(self._global_dir, Path("."), create=False) as directory:
                with os.fdopen(directory.read(name), "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or is_reparse_point(info):
                        raise ValueError("记忆文件必须是无链接的常规文件。")
                    return stream.read(MAX_ORGAN_MEMORY_CHARS * 4 + 1).decode("utf-8")[:MAX_ORGAN_MEMORY_CHARS]
        except FileNotFoundError:
            return ""
        except (OSError, ValueError):
            logger.warning("Unable to read workspace memory %s", name, exc_info=True)
            return ""

    def prepare(
        self, organ_id: str, instruction: str, binding: MemoryBindingConfig, context_pack: TaskContextPack | None,
    ) -> str:
        if not binding.context_token_budget:
            return ""
        sections = [render_ticket_context(context_pack, instruction, binding)]
        for enabled, name, label in (
            (binding.inherit_user_profile, "USER.md", "用户偏好"),
            (binding.inherit_project_context, "MEMORY.md", "项目记忆"),
        ):
            if enabled and (markdown := self._global_text(name)):
                sections.append(f"{label}\n{markdown}")
        if binding.private_memory and (markdown := self._private_text(organ_id)):
            sections.append(f"你的私有记忆\n{markdown}")
        if binding.recall_mode == "inject_only":
            sections.extend(self._engine.recall_namespaces(instruction, self._namespaces(organ_id, binding)))
        initial_budget = binding.context_token_budget
        if binding.recall_mode == "on_demand_tool":
            initial_budget //= 2
        return fit_memory_context(sections, initial_budget)

    def recall(self, organ_id: str, binding: MemoryBindingConfig, query: str) -> str:
        query = query.strip()
        if not query or len(query) > 400 or "\0" in query:
            raise ValueError("请输入 1 至 400 字符的记忆查询。")
        namespaces = self._namespaces(organ_id, binding)
        if binding.inherit_user_profile and binding.inherit_project_context:
            namespaces.append("global")
        notes = []
        if binding.private_memory:
            terms = query.casefold().split()
            notes = [
                line[:600] for line in self._private_text(organ_id).splitlines()
                if any(term in line.casefold() for term in terms)
            ][:8]
        hits = self._engine.recall_namespaces(query, namespaces)
        return fit_memory_context(dict.fromkeys([*notes, *hits]), binding.context_token_budget)

    def write_direct(self, organ_id: str, note: str) -> None:
        if not isinstance(note, str) or not note.strip() or len(note) > _MAX_DIRECT_CHARS or "\0" in note:
            raise ValueError(f"每条记忆须为 1 至 {_MAX_DIRECT_CHARS} 字符。")
        clean = " ".join(note.split())
        with self._store.transaction():
            spec = self._store.get_spec(organ_id)
            if spec is None or spec.capability_profile != OrganCapabilityProfile.ENGINEERING_SANDBOX or (
                not spec.config.memory.private_memory or spec.config.memory.write_policy != "private_direct"
                or spec.status not in {OrganLifecycleStatus.ACTIVE, OrganLifecycleStatus.TRIAL}
                or "save_organ_memory" in spec.config.execution.disallowed_tools
            ):
                raise ValueError("当前专员没有直接写入私有记忆的权限。")
            self._append(organ_id, _DIRECT_PREFIX, clean)

    def replace_document(self, organ_id: str, markdown: str) -> None:
        with self._store.transaction():
            self._store.write_memory_md(organ_id, markdown)
            notes = [
                line[len(prefix):] for line in markdown.splitlines()
                for prefix in (_DIRECT_PREFIX, _NIGHTLY_PREFIX) if line.startswith(prefix) and line[len(prefix):].strip()
            ]
            self._engine.reconcile_organ_notes(f"organ:{organ_id}", notes)

    def _append(self, organ_id: str, prefix: str, note: str) -> None:
        current = self._store.read_memory_md(organ_id)
        lines = current.splitlines()
        entry = prefix + note
        if entry not in lines:
            if prefix == _DIRECT_PREFIX and sum(line.startswith(prefix) for line in lines) >= _MAX_DIRECT_NOTES:
                raise ValueError(f"已达到 {_MAX_DIRECT_NOTES} 条专员记录上限，请在看板整理记忆。")
            markdown = f"{current.rstrip()}\n{entry}\n" if current.strip() else f"# 专员记忆\n\n{entry}\n"
            self._store.write_memory_md(organ_id, markdown)
        signature = hashlib.sha256(note.encode()).hexdigest()[:24]
        self._engine.record_fact(
            src_id=f"organ-note:{signature}", relation="organ_private_note", dst_id=f"organ-note-text:{signature}",
            fact_text=note, namespace=f"organ:{organ_id}",
        )

    def distill(self) -> list[str]:
        changes: list[str] = []
        for organ_id, root_task_id, lesson in self._store.pending_memory_lessons():
            distilled = False
            try:
                with self._store.transaction():
                    if not self._store.mark_memory_lesson_processed(organ_id, root_task_id):
                        continue
                    spec = self._store.get_spec(organ_id)
                    receipt = self._store.get_outcome(organ_id, root_task_id)
                    if (
                        spec and spec.config.memory.private_memory and spec.config.memory.write_policy == "nightly_distill"
                        and receipt and receipt.success and not receipt.spinal_violation
                    ):
                        self._append(organ_id, _NIGHTLY_PREFIX, lesson)
                        distilled = True
            except (OSError, ValueError):
                logger.warning("Retaining pending specialist memory receipt %s/%s", organ_id, root_task_id, exc_info=True)
                continue
            if distilled:
                changes.append(f"沉淀验收经验 · {spec.display_name}")
        return changes
