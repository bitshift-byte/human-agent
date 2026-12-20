"""Durable observation admission, audit records, and attention settings."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from human_agent.contracts import (
    ActionType, AppraisalDecision, AppraisalLevel, ApprovalMode, AttentionThreshold, BudgetUsage, FeedbackVerdict,
    ObservationAdmission, ObservationEvent, ObservationSourceKind, ProactiveBudgetPolicy, ProactiveMode, ProspectiveIntention,
    SalienceVerdict, SalienceWeights, utc_now_iso,
)
from human_agent.core.proactive import (
    ProactiveBudgetTracker, ProspectiveTracker, ReflectionEngine, SalienceGate, ThresholdCalibrator,
)


class SQLiteProactiveStore:
    def __init__(self, connection: sqlite3.Connection, lock: RLock, project_key: str | None = None) -> None:
        self._conn = connection
        self._lock = lock
        self._project_key = project_key
        self._project_match = "%" + ReflectionEngine.project_token(project_key) + "%" if project_key else "%"

    def mode(self) -> ProactiveMode:
        with self._lock:
            row = self._conn.execute(
                "SELECT mode FROM attention_thresholds WHERE source_kind = 'settings' AND source_id = 'mode'"
            ).fetchone()
            return ProactiveMode(row["mode"]) if row else ProactiveMode.OBSERVE_ONLY

    def set_mode(self, mode: ProactiveMode) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO attention_thresholds(source_kind, source_id, mode, updated_at)
                   VALUES('settings', 'mode', ?, ?)
                   ON CONFLICT(source_kind, source_id) DO UPDATE
                   SET mode = excluded.mode, updated_at = excluded.updated_at""",
                (ProactiveMode(mode).value, utc_now_iso()),
            )

    def approval_mode(self) -> ApprovalMode | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT mode FROM attention_thresholds WHERE source_kind = 'settings' AND source_id = 'approval_mode'"
            ).fetchone()
            if not row or not row["mode"]:
                return None
            try:
                return ApprovalMode(row["mode"])
            except ValueError:
                return None

    def set_approval_mode(self, mode: ApprovalMode) -> None:
        resolved = ApprovalMode(mode)
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO attention_thresholds(source_kind, source_id, mode, updated_at)
                   VALUES('settings', 'approval_mode', ?, ?)
                   ON CONFLICT(source_kind, source_id) DO UPDATE
                   SET mode = excluded.mode, updated_at = excluded.updated_at""",
                (resolved.value, utc_now_iso()),
            )

    def budget(self, now: float) -> BudgetUsage:
        hour = now - ProactiveBudgetTracker.HOUR
        day = now - ProactiveBudgetTracker.DAY
        with self._lock:
            row = self._conn.execute(
                """SELECT COUNT(*) AS daily, COUNT(CASE WHEN ts > ? THEN 1 END) AS hourly
                   FROM (
                       SELECT appraisal_at AS ts FROM observation_journal WHERE appraisal_at > ?
                       UNION ALL
                       SELECT reappraisal_at FROM observation_journal WHERE reappraisal_at > ?
                   )""",
                (hour, day, day),
            ).fetchone()
            return BudgetUsage(row["hourly"], row["daily"])

    def admission(self, observation: ObservationEvent, now: float) -> ObservationAdmission:
        with self._lock:
            mode = self.mode()
            if mode == ProactiveMode.OFF:
                return ObservationAdmission(mode, AttentionThreshold(), BudgetUsage())
            row = self._attention_row(observation.source_kind, observation.source_id)
            attention = self._threshold(row)
            reflection = observation.source_kind == ObservationSourceKind.REFLECTION
            if reflection:
                # Replaying a snapshot must not repeat a notice, even after restart or cooldown.
                duplicate = self._conn.execute(
                    """SELECT 1 FROM observation_journal WHERE fingerprint = ? AND recorded_at > ?
                       AND (notice_delivered = 1 OR stage IN ('appraising', 'notified_l2')) LIMIT 1""",
                    (observation.fingerprint, now - ReflectionEngine.MAX_AGE_SECONDS),
                ).fetchone()
            else:
                duplicate = self._conn.execute(
                    """SELECT 1 FROM observation_journal
                       WHERE fingerprint = ? AND recorded_at > ? AND drop_reason != 'duplicate' LIMIT 1""",
                    (observation.fingerprint, now - SalienceGate.DUPLICATE_SECONDS),
                ).fetchone()
            cooling = self._conn.execute(
                """SELECT 1 FROM observation_journal
                   WHERE fingerprint = ? AND recorded_at > ? AND appraisal_at IS NOT NULL LIMIT 1""",
                (observation.fingerprint, now - attention.cooldown_sec),
            ).fetchone()
            source_cooling = (
                row is not None and (reflection or attention.cooldown_sec > AttentionThreshold().cooldown_sec)
                and row["last_triggered_at"] is not None and row["last_triggered_at"] > now - attention.cooldown_sec
            )
            return ObservationAdmission(
                mode, attention, self.budget(now) if mode == ProactiveMode.ACTIVE else BudgetUsage(),
                duplicate is not None, cooling is not None or source_cooling,
            )

    def _attention_row(self, source_kind: str, source_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM attention_thresholds WHERE source_kind = ? AND source_id = ?", (source_kind, source_id),
        ).fetchone()

    @staticmethod
    def _threshold(row: sqlite3.Row | None) -> AttentionThreshold:
        if row is None:
            return AttentionThreshold()
        return AttentionThreshold(
            row["threshold"], row["cooldown_sec"], bool(row["muted"]), row["helpful_count"], row["dismissed_count"],
        )

    def record_observation(
        self, observation: ObservationEvent, now: float, assess: Callable[[ObservationAdmission], SalienceVerdict],
    ) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            state = self.admission(observation, now)
            if state.mode == ProactiveMode.OFF:
                return False
            verdict = assess(state)
            reserve = verdict.passed and state.mode == ProactiveMode.ACTIVE
            stage = "appraising" if reserve else "observed" if verdict.passed else "filtered_system1"
            gate = {"matched_intentions": verdict.matched_intentions, "lit_neuron_ids": verdict.lit_neuron_ids}
            if verdict.features:
                gate["features"] = verdict.features
            if observation.source_kind == ObservationSourceKind.REFLECTION:
                if not reserve:
                    previous = self._conn.execute(
                        """SELECT stage, drop_reason FROM observation_journal WHERE fingerprint = ?
                           ORDER BY recorded_at DESC, rowid DESC LIMIT 1""", (observation.fingerprint,),
                    ).fetchone()
                    if previous and tuple(previous) == (stage, verdict.drop_reason):
                        return False
                gate.update({key: observation.metadata[key] for key in (
                    "reflection_kind", "evidence_count", "evidence_ids",
                )})
            created = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
            written = self._conn.execute(
                """INSERT INTO observation_journal(
                       observation_id, source_kind, source_id, fingerprint, title, summary, session_id, raw_ref,
                       salience_score, threshold, drop_reason, stage, gate_json, appraisal_at, created_at, recorded_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(observation_id) DO NOTHING""",
                (
                    observation.observation_id, observation.source_kind, observation.source_id,
                    observation.fingerprint, observation.title, observation.summary, observation.session_id,
                    observation.raw_ref, verdict.salience_score, verdict.threshold, verdict.drop_reason, stage,
                    json.dumps(gate, ensure_ascii=False),
                    now if reserve else None, created, now,
                ),
            ).rowcount
            if written and reserve:
                self._conn.execute(
                    """INSERT INTO attention_thresholds(source_kind, source_id, last_triggered_at, updated_at)
                       VALUES (?, ?, ?, ?) ON CONFLICT(source_kind, source_id) DO UPDATE
                       SET last_triggered_at = excluded.last_triggered_at, updated_at = excluded.updated_at""",
                    (observation.source_kind, observation.source_id, now, created),
                )
            return bool(written and reserve)

    def finish_observation(
        self, observation_id: str, stage: str, decision: AppraisalDecision, *, evidence: str = "",
        approval_state: str | None = None,
    ) -> None:
        action = ActionType.SILENT_LOG.value if decision.level == AppraisalLevel.SILENT_LOG else decision.level.value
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE observation_journal SET stage = ?, action = ?, decision_json = ?, evidence = ?,
                       approval_state = ?
                   WHERE observation_id = ?""",
                (stage, action, json.dumps(asdict(decision), ensure_ascii=False), evidence, approval_state, observation_id),
            )

    def can_deliver(self, observation_id: str) -> bool:
        with self._lock:
            if self.mode() != ProactiveMode.ACTIVE:
                return False
            row = self._conn.execute(
                """SELECT t.muted, j.stage, j.approval_state FROM observation_journal AS j
                   LEFT JOIN attention_thresholds AS t USING(source_kind, source_id)
                   WHERE j.observation_id = ?
                     AND (j.source_kind != 'reflection' OR j.stage IN ('appraising', 'notified_l2'))""",
                (observation_id,),
            ).fetchone()
            return (
                row is not None and not row["muted"] and row["stage"] != "notice_suppressed"
                and row["approval_state"] not in ("cancelled", "interrupted")
            )

    def mark_delivered(self, observation_id: str) -> bool:
        with self._lock, self._conn:
            if not self.can_deliver(observation_id):
                return False
            return bool(self._conn.execute(
                """UPDATE observation_journal SET notice_delivered = 1
                   WHERE observation_id = ? AND notice_delivered = 0
                     AND (source_kind != 'reflection' OR stage = 'notified_l2')""",
                (observation_id,),
            ).rowcount)

    def recent_observations(self, observation: ObservationEvent) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT title, summary, stage, feedback, created_at FROM observation_journal
                   WHERE source_kind = ? AND source_id = ? AND session_id IS ? AND observation_id != ?
                   ORDER BY recorded_at DESC LIMIT 3""",
                (observation.source_kind, observation.source_id, observation.session_id, observation.observation_id),
            ).fetchall()
            return [dict(row) for row in rows]

    @staticmethod
    def _journal_entry(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["decision"] = json.loads(data.pop("decision_json"))
        data["gate"] = json.loads(data.pop("gate_json"))
        data["notice_delivered"] = bool(data["notice_delivered"])
        data["investigated"] = data["reappraisal_at"] is not None or data["stage"] == "investigated_l1"
        return data

    def journal(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM observation_journal ORDER BY recorded_at DESC LIMIT ?", (min(max(limit, 1), 200),),
            ).fetchall()
            return [self._journal_entry(row) for row in rows]

    def observation(self, observation_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM observation_journal WHERE observation_id = ?
                   AND (source_kind != 'reflection' OR source_id LIKE ?)""", (observation_id, self._project_match),
            ).fetchone()
            return self._journal_entry(row) if row else None

    def reserve_reappraisal(self, observation_id: str, now: float, policy: ProactiveBudgetPolicy) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not self.can_deliver(observation_id) or ProactiveBudgetTracker(policy).exhausted(self.budget(now)):
                return False
            return bool(self._conn.execute(
                """UPDATE observation_journal SET reappraisal_at = ?
                   WHERE observation_id = ? AND appraisal_at IS NOT NULL AND stage = 'investigated_l1'
                       AND reappraisal_at IS NULL""",
                (now, observation_id),
            ).rowcount)

    @staticmethod
    def _intention(row: sqlite3.Row) -> ProspectiveIntention:
        data = dict(row)
        data["trigger_cues"] = json.loads(data.pop("trigger_cues_json"))
        data.pop("updated_at")
        return ProspectiveIntention(**data)

    def active_intentions(self, session_id: str | None, now: str) -> list[ProspectiveIntention]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM prospective_intentions WHERE status = 'active'
                   AND (expires_at IS NULL OR expires_at > ?)
                   AND (? IS NULL OR session_id IS NULL OR session_id = ?)
                   ORDER BY priority DESC, created_at DESC""",
                (now, session_id, session_id),
            ).fetchall()
            return [self._intention(row) for row in rows]

    def due_intentions(self, now: str, until: str) -> list[ProspectiveIntention]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM prospective_intentions AS p WHERE status = 'active'
                   AND expires_at > ? AND expires_at <= ?
                   AND NOT EXISTS (SELECT 1 FROM observation_journal AS j
                       WHERE j.source_kind = 'prospective_due' AND j.source_id = p.intention_id)
                   ORDER BY priority DESC, expires_at LIMIT 30""",
                (now, until),
            ).fetchall()
            return [self._intention(row) for row in rows]

    def list_intentions(self, session_id: str | None) -> list[ProspectiveIntention]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM prospective_intentions WHERE (session_id IS ? OR session_id IS NULL)
                   ORDER BY status != 'active', created_at DESC LIMIT 200""",
                (session_id,),
            ).fetchall()
            return [self._intention(row) for row in rows]

    def add_intention(self, intention: ProspectiveIntention, now: str) -> bool:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            active = self._conn.execute(
                """SELECT title, trigger_cues_json, condition_summary FROM prospective_intentions
                   WHERE session_id IS ? AND status = 'active' AND (expires_at IS NULL OR expires_at > ?)""",
                (intention.session_id, now),
            ).fetchall()
            cues = json.dumps(intention.trigger_cues, ensure_ascii=False)
            if any(tuple(row) == (intention.title, cues, intention.condition_summary) for row in active):
                return True
            if len(active) >= ProspectiveTracker.MAX_PER_SESSION:
                return False
            self._conn.execute(
                """INSERT INTO prospective_intentions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (intention.intention_id, intention.title, cues, intention.condition_summary,
                 intention.source_topic_id, intention.session_id, intention.priority, intention.status,
                 intention.expires_at, intention.created_at, now),
            )
            return True

    def settle_intentions(self, intention_ids: list[str], now: str) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                """UPDATE prospective_intentions SET status = 'resolved', updated_at = ?
                   WHERE intention_id = ? AND status = 'active' AND (expires_at IS NULL OR expires_at > ?)""",
                ((now, identifier, now) for identifier in intention_ids),
            )

    def delete_intention(self, intention_id: str) -> bool:
        with self._lock, self._conn:
            return bool(self._conn.execute(
                "DELETE FROM prospective_intentions WHERE intention_id = ?", (intention_id,),
            ).rowcount)

    def close_session(self, session_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM prospective_intentions WHERE session_id = ?", (session_id,))
            self._conn.execute(
                "DELETE FROM attention_thresholds WHERE source_kind = 'reflection' AND source_id LIKE ?",
                ("%" + ReflectionEngine.session_suffix(session_id),),
            )
            self._conn.execute(
                "DELETE FROM observation_journal WHERE source_kind = 'reflection' AND session_id = ?", (session_id,),
            )
            self._conn.execute(
                """UPDATE observation_journal
                   SET approval_state = CASE WHEN approval_state = 'pending' THEN 'cancelled' ELSE approval_state END,
                       stage = CASE WHEN notice_delivered = 0 THEN 'notice_suppressed' ELSE stage END
                   WHERE session_id = ? AND (approval_state = 'pending'
                         OR stage IN ('appraising', 'investigated_l1', 'notified_l2', 'proposed_l3'))""",
                (session_id,),
            )

    def proposal_receipts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM observation_journal WHERE approval_state IN ('pending', 'approved')
                   ORDER BY recorded_at DESC""",
            ).fetchall()
            return [self._journal_entry(row) for row in rows]

    def transition_proposal(self, observation_id: str, previous: str, status: str, result: str = "") -> bool:
        with self._lock, self._conn:
            return bool(self._conn.execute(
                """UPDATE observation_journal SET approval_state = ?,
                       decision_json = json_set(decision_json, '$.action_result', ?)
                   WHERE observation_id = ? AND approval_state = ?""",
                (status, result, observation_id, previous),
            ).rowcount)

    def attention(self, source_kind: ObservationSourceKind, source_id: str) -> AttentionThreshold:
        with self._lock:
            return self._threshold(self._attention_row(source_kind, source_id))

    def salience_weights(self, source_kind: ObservationSourceKind, source_id: str) -> SalienceWeights:
        """Read adaptive salience weights stored in attention_thresholds with zero schema change."""
        key = f"{source_kind}:{source_id}"
        with self._lock:
            row = self._attention_row("salience_weights", key)
        if row is None or not row["mode"]:
            return SalienceWeights()
        try:
            raw = json.loads(row["mode"])
            return SalienceWeights.normalized(raw["prior"], raw["intention"], raw["energy"])
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            return SalienceWeights()

    def apply_feedback(self, observation_id: str, verdict: FeedbackVerdict, now: float) -> AttentionThreshold:
        verdict = FeedbackVerdict(verdict)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                """SELECT source_kind, source_id, feedback, gate_json FROM observation_journal
                   WHERE observation_id = ? AND notice_delivered = 1""",
                (observation_id,),
            ).fetchone()
            if row is None:
                raise ValueError("只有已经发出的提醒可以提交反馈。")
            key = row["source_kind"], row["source_id"]
            current = self._threshold(self._attention_row(*key))
            if row["feedback"]:
                if row["feedback"] != verdict:
                    raise ValueError("这条提醒已经收到反馈。")
                return current
            calibrator = ThresholdCalibrator()
            updated = calibrator.apply(current, verdict)
            self._conn.execute(
                """UPDATE attention_thresholds SET threshold = ?, cooldown_sec = ?, muted = ?,
                       helpful_count = ?, dismissed_count = ?, updated_at = ?,
                       last_triggered_at = CASE WHEN ? THEN MAX(COALESCE(last_triggered_at, 0), ?)
                                                ELSE last_triggered_at END
                   WHERE source_kind = ? AND source_id = ?""",
                (updated.threshold, updated.cooldown_sec, int(updated.muted), updated.helpful_count,
                 updated.dismissed_count, utc_now_iso(), verdict == FeedbackVerdict.DISMISSED, now, *key),
            )
            features = {"prior": 0.33, "intention": 0.33, "energy": 0.33}
            if row["gate_json"]:
                try:
                    parsed_gate = json.loads(row["gate_json"])
                    if isinstance(parsed_gate, dict) and isinstance(parsed_gate.get("features"), dict):
                        f = parsed_gate["features"]
                        features = {
                            "prior": float(f.get("prior", 0.33)),
                            "intention": float(f.get("intention", 0.33)),
                            "energy": float(f.get("energy", 0.33)),
                        }
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
            w_key = f"{key[0]}:{key[1]}"
            w_row = self._attention_row("salience_weights", w_key)
            current_w = SalienceWeights()
            if w_row is not None and w_row["mode"]:
                try:
                    raw_w = json.loads(w_row["mode"])
                    current_w = SalienceWeights.normalized(raw_w["prior"], raw_w["intention"], raw_w["energy"])
                except (TypeError, ValueError, KeyError, json.JSONDecodeError):
                    current_w = SalienceWeights()
            new_w = calibrator.calibrate_weights(
                current_w,
                verdict,
                prior=features["prior"],
                intention=features["intention"],
                energy=features["energy"],
            )
            self._conn.execute(
                """INSERT INTO attention_thresholds(source_kind, source_id, mode, updated_at)
                   VALUES ('salience_weights', ?, ?, ?)
                   ON CONFLICT(source_kind, source_id) DO UPDATE SET mode = excluded.mode, updated_at = excluded.updated_at""",
                (
                    w_key,
                    json.dumps({"prior": new_w.prior, "intention": new_w.intention, "energy": new_w.energy}),
                    utc_now_iso(),
                ),
            )
            self._conn.execute(
                "UPDATE observation_journal SET feedback = ? WHERE observation_id = ?", (verdict, observation_id),
            )
            return updated

    def unmute(self, source_kind: ObservationSourceKind, source_id: str, *, session_id: str | None = None) -> bool:
        if source_kind == ObservationSourceKind.REFLECTION and (
            not session_id or not source_id.endswith(ReflectionEngine.session_suffix(session_id))
            or (self._project_key and not ReflectionEngine.in_scope(source_id, self._project_key, session_id))
        ):
            return False
        with self._lock, self._conn:
            return bool(self._conn.execute(
                """UPDATE attention_thresholds SET muted = 0, updated_at = ?
                   WHERE source_kind = ? AND source_id = ? AND muted = 1""",
                (utc_now_iso(), source_kind, source_id),
            ).rowcount)

    def attention_overrides(self, session_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT source_kind, source_id, threshold, cooldown_sec, muted, helpful_count, dismissed_count
                   FROM attention_thresholds WHERE source_kind NOT IN ('settings', 'salience_weights')
                   AND (source_kind != 'reflection' OR (source_id LIKE ? AND source_id LIKE ?))
                   AND (muted = 1 OR threshold != 0.55 OR cooldown_sec != 1800)
                   ORDER BY muted DESC, updated_at DESC LIMIT 200""",
                ("%" + ReflectionEngine.session_suffix(session_id) if session_id else None, self._project_match),
            ).fetchall()
            return [{**dict(row), "muted": bool(row["muted"])} for row in rows]

    def workspace_observations(self, session_id: str | None, *, notices: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM observation_journal WHERE (session_id IS NULL OR session_id IS ?)
                   AND (source_kind != 'reflection' OR source_id LIKE ?)
                   AND (? = 0 OR notice_delivered = 1)
                   ORDER BY CASE WHEN ? AND approval_state IN ('pending', 'approved') THEN 0 ELSE 1 END,
                       recorded_at DESC LIMIT ?""",
                (session_id, self._project_match, notices, notices, 30 if notices else 80),
            ).fetchall()
            return [self._journal_entry(row) for row in rows]

    def workspace_counts(self, session_id: str | None, since: float) -> dict[str, int]:
        with self._lock:
            row = self._conn.execute(
                """SELECT COUNT(*) AS observed, COUNT(CASE WHEN stage = 'filtered_system1' THEN 1 END) AS filtered,
                          COUNT(CASE WHEN action = 'silent_log' THEN 1 END) AS silent
                   FROM observation_journal WHERE recorded_at >= ? AND (session_id IS NULL OR session_id IS ?)
                   AND (source_kind != 'reflection' OR source_id LIKE ?)""",
                (since, session_id, self._project_match),
            ).fetchone()
            return dict(row)

    def deferred_notices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM observation_journal WHERE notice_delivered = 0
                   AND (source_kind != 'reflection' OR source_id LIKE ?)
                   AND stage IN ('notified_l2', 'proposed_l3') ORDER BY recorded_at""", (self._project_match,),
            ).fetchall()
            return [self._journal_entry(row) for row in rows]

    def suppress_notices(self, observation_ids: list[str]) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                """UPDATE observation_journal SET stage = 'notice_suppressed'
                   WHERE observation_id = ? AND notice_delivered = 0""",
                ((identifier,) for identifier in observation_ids),
            )

    def recover_unfinished_observations(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE observation_journal SET stage = 'appraised_l0', action = 'silent_log',
                       decision_json = ?
                   WHERE stage IN ('appraising', 'investigated_l1')""",
                (json.dumps(asdict(AppraisalDecision.silent("服务重启，本次研判已归档。")), ensure_ascii=False),),
            )

    def prune(self, now: float) -> tuple[int, int, list[tuple[str, str]]]:
        date = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
        oldest = now - 14 * ProactiveBudgetTracker.DAY
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            expired = self._conn.execute(
                """UPDATE prospective_intentions SET status = 'expired', updated_at = ?
                   WHERE status = 'active' AND expires_at <= ?""", (date, date),
            ).rowcount
            self._conn.execute(
                """DELETE FROM prospective_intentions WHERE status IN ('expired', 'resolved') AND updated_at < ?""",
                (datetime.fromtimestamp(oldest, timezone.utc).isoformat(timespec="seconds"),),
            )
            removed = self._conn.execute("DELETE FROM observation_journal WHERE recorded_at < ?", (oldest,)).rowcount
            rows = self._conn.execute(
                """SELECT j.source_kind, j.source_id FROM observation_journal AS j
                   JOIN attention_thresholds AS t USING(source_kind, source_id)
                   WHERE j.feedback = 'helpful' AND j.notice_delivered = 1 AND t.muted = 0
                   AND j.source_kind != 'reflection'
                   GROUP BY j.source_kind, j.source_id HAVING COUNT(DISTINCT j.fingerprint) >= 3
                   ORDER BY COUNT(DISTINCT j.fingerprint) DESC, j.source_id LIMIT 10""",
            ).fetchall()
            return expired, removed, [(row["source_kind"], row["source_id"]) for row in rows]
