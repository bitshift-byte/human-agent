"""Pure-core bidirectional USER.md and MEMORY.md codec with non-destructive synced sections."""

from __future__ import annotations

import hashlib
import re

SYNC_START = "<!-- human-agent:synced:start -->"
SYNC_END = "<!-- human-agent:synced:end -->"
_SYNC_BLOCK_RE = re.compile(
    re.escape(SYNC_START) + r".*?" + re.escape(SYNC_END),
    re.DOTALL,
)
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(?:\[[ xX]\]\s+)?(.+?)\s*$")
_KV_RE = re.compile(r"^([^:：]{1,40})\s*[:：]\s*(.+)$")


def strip_synced_section(text: str) -> str:
    """Remove auto-generated synced block before parsing human-edited rules."""
    return _SYNC_BLOCK_RE.sub("", text).strip()


def _slot_key(raw_key: str, *, prefix: str, idx: int) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw_key.casefold()).strip("_-")
    if cleaned and cleaned[0].isalnum():
        return cleaned[:40]
    digest = hashlib.sha256(f"{prefix}:{raw_key}:{idx}".encode("utf-8")).hexdigest()[:8]
    return f"{prefix}_{idx}_{digest}"


def parse_user_markdown(text: str) -> list[tuple[str, str]]:
    """Parse explicit human preferences/profile bullets from USER.md -> [(slot_key, fact_text)]."""
    body = strip_synced_section(text)
    items: list[tuple[str, str]] = []
    seen_slots: set[str] = set()
    heading = "profile"
    idx = 0

    for line in body.splitlines():
        hm = _HEADING_RE.match(line.strip())
        if hm:
            heading = hm.group(1).strip()
            continue
        bm = _BULLET_RE.match(line)
        if not bm:
            continue
        item = bm.group(1).strip()
        if not item or item.startswith("<!--"):
            continue
        idx += 1
        kv = _KV_RE.match(item)
        if kv:
            key, val = kv.group(1).strip(), kv.group(2).strip()
            slot = _slot_key(f"{heading}_{key}", prefix="pref", idx=idx)
            fact_text = f"{key}：{val}"
        else:
            slot = _slot_key(f"{heading}_{idx}", prefix="pref", idx=idx)
            fact_text = item
        if slot in seen_slots:
            slot = f"{slot}_{idx}"
        seen_slots.add(slot)
        items.append((slot, fact_text[:240]))
        if len(items) >= 40:
            break
    return items


def _classify_memory_heading(heading: str) -> str:
    low = heading.casefold()
    if any(cue in low for cue in ("约束", "禁止", "规则", "constraint", "rule")):
        return "constraint"
    if any(cue in low for cue in ("决策", "决定", "选型", "decision", "choice")):
        return "decision"
    return "fact"


def parse_memory_markdown(text: str) -> list[tuple[str, str, str]]:
    """Parse long-term constraints, decisions, and facts from MEMORY.md -> [(category, slot_key, fact_text)]."""
    body = strip_synced_section(text)
    items: list[tuple[str, str, str]] = []
    seen_slots: set[str] = set()
    category = "fact"
    heading = "memory"
    idx = 0

    for line in body.splitlines():
        hm = _HEADING_RE.match(line.strip())
        if hm:
            heading = hm.group(1).strip()
            category = _classify_memory_heading(heading)
            continue
        bm = _BULLET_RE.match(line)
        if not bm:
            continue
        item = bm.group(1).strip()
        if not item or item.startswith("<!--"):
            continue
        idx += 1
        kv = _KV_RE.match(item)
        if kv:
            key, val = kv.group(1).strip(), kv.group(2).strip()
            slot = _slot_key(f"{category}_{key}", prefix=category, idx=idx)
            fact_text = f"{key}：{val}"
        else:
            slot = _slot_key(f"{heading}_{idx}", prefix=category, idx=idx)
            fact_text = item
        if slot in seen_slots:
            slot = f"{slot}_{idx}"
        seen_slots.add(slot)
        items.append((category, slot, fact_text[:240]))
        if len(items) >= 60:
            break
    return items


def _merge_synced_block(existing_text: str, default_header: str, synced_lines: list[str]) -> str:
    block = "\n".join([SYNC_START, *synced_lines, SYNC_END])
    if not existing_text.strip():
        return f"{default_header.rstrip()}\n\n{block}\n"
    if _SYNC_BLOCK_RE.search(existing_text):
        replaced = _SYNC_BLOCK_RE.sub(lambda _: block, existing_text, count=1)
        return replaced.rstrip() + "\n"
    return existing_text.rstrip() + "\n\n" + block + "\n"


def render_user_markdown(
    existing_text: str,
    habits: list[str],
    pref_facts: list[str],
) -> str:
    """Render USER.md while preserving all human-edited sections verbatim."""
    default_header = (
        "# USER.md — 个人画像与长期偏好\n\n"
        "> 此区域可直接编辑，保存后会自动通过双时态事实写入 HCME v2 长期记忆。\n\n"
        "## 我的显式偏好\n"
        "- 回复语言：简洁中文为主，代码与路径使用反引号标注\n"
    )
    lines = ["## 系统同步画像（自动更新，请勿手动编辑此区块）"]
    if habits:
        lines.append("### 已学习习惯与偏好")
        lines.extend(f"- {item}" for item in habits[:20])
    if pref_facts:
        lines.append("### 活跃偏好事实")
        lines.extend(f"- {item}" for item in pref_facts[:20])
    if not habits and not pref_facts:
        lines.append("- 暂无自动同步的用户偏好记录。")
    return _merge_synced_block(existing_text, default_header, lines)


def render_memory_markdown(
    existing_text: str,
    constraints: list[str],
    decisions: list[str],
    active_facts: list[str],
) -> str:
    """Render MEMORY.md while preserving all human-edited sections verbatim."""
    default_header = (
        "# MEMORY.md — 工作区长期记忆与约束\n\n"
        "> 可在此直接增删约束或关键决策；保存后会同步到知识图谱并参与每次快速上下文装配。\n\n"
        "## 核心约束\n"
        "- 默认改动前先通过现有测试并说明验证证据\n\n"
        "## 关键决策\n"
        "- 保持 Ports & Adapters 分层边界\n"
    )
    lines = ["## 系统同步记忆摘要（自动更新，请勿手动编辑此区块）"]
    if constraints:
        lines.append("### 近期活跃约束")
        lines.extend(f"- {item}" for item in constraints[:12])
    if decisions:
        lines.append("### 近期架构与项目决策")
        lines.extend(f"- {item}" for item in decisions[:12])
    if active_facts:
        lines.append("### 双时态活跃事实")
        lines.extend(f"- {item}" for item in active_facts[:16])
    if not (constraints or decisions or active_facts):
        lines.append("- 暂无自动同步的长期事实记录。")
    return _merge_synced_block(existing_text, default_header, lines)
