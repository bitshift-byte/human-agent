"""Pure-core bidirectional USER.md and MEMORY.md codec with non-destructive synced sections."""

from __future__ import annotations

import hashlib

SYNC_START = "<!-- human-agent:synced:start -->"
SYNC_END = "<!-- human-agent:synced:end -->"


def _find_synced_span(text: str, start: int = 0) -> tuple[int, int] | None:
    s_idx = text.find(SYNC_START, start)
    if s_idx == -1:
        return None
    e_idx = text.find(SYNC_END, s_idx + len(SYNC_START))
    if e_idx == -1:
        return None
    return s_idx, e_idx + len(SYNC_END)


def strip_synced_section(text: str) -> str:
    """Remove auto-generated synced block before parsing human-edited rules."""
    parts: list[str] = []
    pos = 0
    while True:
        span = _find_synced_span(text, pos)
        if span is None:
            parts.append(text[pos:])
            break
        parts.append(text[pos : span[0]])
        pos = span[1]
    return "".join(parts).strip()


def _parse_heading(line: str) -> str | None:
    s = line.strip()
    if not s.startswith("#"):
        return None
    hashes = 0
    while hashes < len(s) and s[hashes] == "#":
        hashes += 1
    if not (1 <= hashes <= 6) or hashes >= len(s) or not s[hashes].isspace():
        return None
    title = s[hashes:].lstrip()
    return title if title else None


def _parse_bullet(line: str) -> str | None:
    s = line.lstrip()
    if len(s) < 2 or s[0] not in "-*+" or not s[1].isspace():
        return None
    rest = s[1:].lstrip()
    if len(rest) >= 4 and rest[0] == "[" and rest[1] in " xX" and rest[2] == "]" and rest[3].isspace():
        rest = rest[3:].lstrip()
    item = rest.strip()
    return item if item else None


def _parse_kv(item: str) -> tuple[str, str] | None:
    c_ascii = item.find(":")
    c_full = item.find("：")
    indices = [idx for idx in (c_ascii, c_full) if idx != -1]
    if not indices:
        return None
    sep = min(indices)
    raw_key = item[:sep]
    if not raw_key or len(raw_key.rstrip()) > 40 or not raw_key.strip():
        return None
    val = item[sep + 1 :].lstrip()
    if not val:
        return None
    return raw_key.strip(), val


def _slot_key(raw_key: str, *, prefix: str, idx: int) -> str:
    chars: list[str] = []
    prev_sep = False
    for ch in raw_key.casefold():
        if ch.isascii() and (ch.isalnum() or ch in "_-"):
            chars.append(ch)
            prev_sep = False
        elif not prev_sep:
            chars.append("_")
            prev_sep = True
    cleaned = "".join(chars).strip("_-")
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
        hm = _parse_heading(line)
        if hm is not None:
            heading = hm.strip()
            continue
        item = _parse_bullet(line)
        if item is None or item.startswith("<!--"):
            continue
        idx += 1
        kv = _parse_kv(item)
        if kv is not None:
            key, val = kv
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
        hm = _parse_heading(line)
        if hm is not None:
            heading = hm.strip()
            category = _classify_memory_heading(heading)
            continue
        item = _parse_bullet(line)
        if item is None or item.startswith("<!--"):
            continue
        idx += 1
        kv = _parse_kv(item)
        if kv is not None:
            key, val = kv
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
    span = _find_synced_span(existing_text)
    if span is not None:
        replaced = existing_text[: span[0]] + block + existing_text[span[1] :]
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
