"""Atomic JSON store for distilled SKILL.md review drafts and processed trace receipts."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from human_agent.contracts import SkillDraftProposal, SkillDraftStatus, utc_now_iso


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete_on_close=False,
    ) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.replace(tmp.name, path)


def _valid_state(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    traces, keys, drafts = raw.get("processed_traces", {}), raw.get("known_fingerprints", []), raw.get("drafts", [])
    if not (isinstance(traces, dict) and all(isinstance(t, dict) for t in traces.values())
            and isinstance(keys, list) and all(isinstance(key, str) for key in keys) and isinstance(drafts, list)):
        return False
    for row in drafts:
        required = ("draft_id", "fingerprint", "skill_id", "name", "description", "skill_markdown")
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in required):
            return False
        sources = row.get("source_traces", [])
        usage = row.get("usage", {})
        if not (isinstance(sources, list) and all(isinstance(s, str) for s in sources)
                and isinstance(usage, dict) and all(v in ("passed", "failed", "unknown") for v in usage.values())):
            return False
        try:
            SkillDraftProposal.from_dict(row)
        except (TypeError, ValueError, KeyError, OverflowError):
            return False
    return True


class JSONSkillDraftStore:
    """Thread-safe JSON persistence satisfying `SkillDraftStore`."""

    _locks: dict[Path, threading.RLock] = {}
    _guard = threading.Lock()

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        with self._guard:
            self._lock = self._locks.setdefault(self._path.resolve(), threading.RLock())

    def transaction(self):
        """Serialize whole review/revocation cycles across workspace adapters of the same desktop."""
        return self._lock

    @property
    def path(self) -> Path:
        return self._path

    def _load(self, *, strict: bool = False) -> dict[str, Any]:
        empty = {"version": 1, "processed_traces": {}, "known_fingerprints": [], "drafts": []}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            if strict:
                raise OSError("技能记录不可读，无法确认撤销状态。") from exc
            return empty
        if not _valid_state(raw):
            if strict:
                raise OSError("技能记录格式无效，无法确认撤销状态。")
            return empty
        return {
            "version": 1,
            "processed_traces": dict(raw.get("processed_traces") or {}),
            "known_fingerprints": list(dict.fromkeys(str(x) for x in (raw.get("known_fingerprints") or []) if x)),
            "drafts": list(raw.get("drafts") or []),
        }

    def _save(self, state: dict[str, Any]) -> None:
        _atomic_write_json(self._path, state)

    def list_drafts(self, *, status: SkillDraftStatus | None = None) -> list[SkillDraftProposal]:
        with self._lock:
            state = self._load()
            items: list[SkillDraftProposal] = []
            for raw in state["drafts"]:
                if not isinstance(raw, dict):
                    continue
                try:
                    item = SkillDraftProposal.from_dict(raw)
                except (KeyError, TypeError, ValueError):
                    continue
                if status is None or item.status == status:
                    items.append(item)
            # Pending first, then newest created_at descending
            order = {"pending": 0, "approved": 1, "rejected": 2}
            items.sort(key=lambda d: (order.get(d.status, 3), d.created_at), reverse=False)
            pending = sorted([d for d in items if d.status == "pending"], key=lambda d: d.created_at, reverse=True)
            decided = sorted([d for d in items if d.status != "pending"], key=lambda d: d.created_at, reverse=True)
            return [*pending, *decided]

    def get_draft(self, draft_id: str) -> SkillDraftProposal | None:
        clean = draft_id.strip()
        if not clean:
            return None
        for draft in self.list_drafts():
            if draft.draft_id == clean:
                return draft
        return None

    def upsert_draft(self, draft: SkillDraftProposal) -> None:
        with self._lock:
            state = self._load(strict=True)
            drafts: list[dict[str, Any]] = [
                raw for raw in state["drafts"]
                if isinstance(raw, dict) and raw.get("draft_id") != draft.draft_id
            ]
            drafts.append(draft.to_dict())
            fps = list(state["known_fingerprints"])
            if draft.fingerprint and draft.fingerprint not in fps:
                fps.append(draft.fingerprint)
            state["drafts"] = drafts
            state["known_fingerprints"] = fps
            self._save(state)

    def forget_session_drafts(self, session_id: str) -> None:
        """Revoke every scoped version in one replace, preserving all other review and trace receipts."""
        if not session_id:
            return
        with self._lock:
            state = self._load(strict=True)
            removed = {
                raw.get("fingerprint") for raw in state["drafts"]
                if isinstance(raw, dict) and raw.get("project_key") and raw.get("session_id") == session_id
            }
            if not removed:
                return
            state["drafts"] = [raw for raw in state["drafts"] if not (
                isinstance(raw, dict) and raw.get("project_key") and raw.get("session_id") == session_id
            )]
            state["known_fingerprints"] = [fp for fp in state["known_fingerprints"] if fp not in removed]
            self._save(state)

    def is_trace_processed(self, trace_name: str) -> bool:
        with self._lock:
            state = self._load()
            return trace_name in state["processed_traces"]

    def mark_trace_processed(self, trace_name: str, *, outcome: str) -> None:
        with self._lock:
            state = self._load(strict=True)
            state["processed_traces"][trace_name] = {
                "outcome": outcome,
                "at": utc_now_iso(),
            }
            self._save(state)

    def is_fingerprint_known(self, fingerprint: str) -> bool:
        with self._lock:
            state = self._load()
            return fingerprint in state["known_fingerprints"]

    def list_known_fingerprints(self) -> set[str]:
        with self._lock:
            state = self._load()
            return set(state["known_fingerprints"])

    def record_decision(
        self,
        draft_id: str,
        *,
        status: SkillDraftStatus,
        decided_at: str,
        note: str | None = None,
        applied_path: str | None = None,
    ) -> SkillDraftProposal:
        with self._lock:
            state = self._load(strict=True)
            updated: SkillDraftProposal | None = None
            new_drafts: list[dict[str, Any]] = []
            for raw in state["drafts"]:
                if not isinstance(raw, dict):
                    continue
                if raw.get("draft_id") != draft_id:
                    new_drafts.append(raw)
                    continue
                current = SkillDraftProposal.from_dict(raw)
                if current.status != "pending":
                    raise ValueError(f"技能草案 {draft_id} 已审阅完成（当前状态：{current.status}）。")
                current.status = status
                current.decided_at = decided_at
                current.decision_note = note
                if applied_path is not None:
                    current.applied_path = applied_path
                fps = list(state["known_fingerprints"])
                if current.fingerprint and current.fingerprint not in fps:
                    fps.append(current.fingerprint)
                state["known_fingerprints"] = fps
                updated = current
                new_drafts.append(current.to_dict())
            if updated is None:
                raise KeyError(f"找不到技能草案：{draft_id}")
            state["drafts"] = new_drafts
            self._save(state)
            return updated
