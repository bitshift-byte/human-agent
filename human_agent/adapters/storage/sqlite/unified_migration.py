"""Automatic lossless migration from legacy brain.db + memory.db into the V3.0 Unified Memory Graph."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any

from human_agent.contracts import cjk_fts_tokens, utc_now_iso
from human_agent.ports import EmbeddingProvider

_LOG = logging.getLogger(__name__)


def _one_line(text: str, limit: int = 80) -> str:
    return " ".join((text or "").split())[:limit]


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _index_unified_node_fts(
    conn: sqlite3.Connection,
    stored_node_id: str,
    title: str,
    summary: str,
    tags_text: str,
) -> None:
    conn.execute("DELETE FROM unified_nodes_fts WHERE node_id = ?", (stored_node_id,))
    conn.execute(
        "INSERT INTO unified_nodes_fts (node_id, title_tokens, body_tokens, tag_tokens) VALUES (?, ?, ?, ?)",
        (
            stored_node_id,
            " ".join(cjk_fts_tokens(title.casefold())),
            " ".join(cjk_fts_tokens(summary.casefold())),
            " ".join(cjk_fts_tokens(tags_text.casefold())),
        ),
    )


def _merge_legacy_memory_db(
    conn: sqlite3.Connection,
    legacy_memory_db: Path,
) -> dict[str, int]:
    """Losslessly copy tables from a legacy sibling memory.db into brain.db (idempotent)."""
    stats = {"topics": 0, "episodes": 0, "nodes": 0, "edges": 0, "exclusions": 0}
    if not legacy_memory_db.is_file():
        return stats
    migration_key = f"legacy_memory_db:{legacy_memory_db.resolve()}"
    done = conn.execute(
        "SELECT 1 FROM unified_migration_log WHERE migration_key = ?",
        (migration_key,),
    ).fetchone()
    if done is not None:
        return stats

    src = sqlite3.connect(f"file:{legacy_memory_db.resolve()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        if _table_exists(src, "memory_legacy_exclusions"):
            rows = src.execute("SELECT session_id, edge_ids_json FROM memory_legacy_exclusions").fetchall()
            for r in rows:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO memory_legacy_exclusions (session_id, edge_ids_json) VALUES (?, ?)",
                    (r["session_id"], r["edge_ids_json"]),
                )
                stats["exclusions"] += cur.rowcount

        if _table_exists(src, "memory_topics"):
            cols = {c["name"] for c in src.execute("PRAGMA table_info(memory_topics)").fetchall()}
            ns_expr = "namespace" if "namespace" in cols else "'global' AS namespace"
            rows = src.execute(
                f"SELECT topic_id, project_key, title, status, working_state_json, last_compacted_seq, updated_at, {ns_expr} FROM memory_topics"
            ).fetchall()
            for r in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO memory_topics (
                           topic_id, project_key, title, status, working_state_json, last_compacted_seq, updated_at, namespace
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        r["topic_id"], r["project_key"], r["title"], r["status"],
                        r["working_state_json"], r["last_compacted_seq"], r["updated_at"], r["namespace"],
                    ),
                )
                stats["topics"] += cur.rowcount

        if _table_exists(src, "memory_episodes"):
            cols = {c["name"] for c in src.execute("PRAGMA table_info(memory_episodes)").fetchall()}
            ns_expr = "namespace" if "namespace" in cols else "'global' AS namespace"
            rows = src.execute(
                f"""SELECT episode_id, session_id, topic_id, project_key, sequence,
                           user_text, assistant_text, summary, artifact_paths_json,
                           importance, stability_hours, access_count, last_accessed_at,
                           embedding, created_at, {ns_expr}
                    FROM memory_episodes"""
            ).fetchall()
            for r in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO memory_episodes (
                           episode_id, session_id, topic_id, project_key, sequence,
                           user_text, assistant_text, summary, artifact_paths_json,
                           importance, stability_hours, access_count, last_accessed_at,
                           embedding, created_at, namespace
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        r["episode_id"], r["session_id"], r["topic_id"], r["project_key"], r["sequence"],
                        r["user_text"], r["assistant_text"], r["summary"], r["artifact_paths_json"],
                        r["importance"], r["stability_hours"], r["access_count"], r["last_accessed_at"],
                        r["embedding"], r["created_at"], r["namespace"],
                    ),
                )
                if cur.rowcount:
                    stats["episodes"] += 1
                    artifacts = json.loads(r["artifact_paths_json"] or "[]")
                    title_tokens = " ".join(cjk_fts_tokens((r["summary"] or r["user_text"][:80]).casefold()))
                    body_tokens = " ".join(cjk_fts_tokens(f"{r['user_text']}\n{r['assistant_text']}".casefold()))
                    artifact_tokens = " ".join(cjk_fts_tokens(" ".join(artifacts).casefold()))
                    conn.execute("DELETE FROM memory_episodes_fts WHERE episode_id = ?", (r["episode_id"],))
                    conn.execute(
                        "INSERT INTO memory_episodes_fts (episode_id, title_tokens, body_tokens, artifact_tokens) VALUES (?, ?, ?, ?)",
                        (r["episode_id"], title_tokens, body_tokens, artifact_tokens),
                    )

        if _table_exists(src, "memory_nodes"):
            cols = {c["name"] for c in src.execute("PRAGMA table_info(memory_nodes)").fetchall()}
            ns_expr = "namespace" if "namespace" in cols else "'global' AS namespace"
            rows = src.execute(
                f"""SELECT node_id, node_type, project_key, title, summary,
                           pinned, stability_hours, access_count, last_accessed_at,
                           embedding, created_at, updated_at, {ns_expr}
                    FROM memory_nodes"""
            ).fetchall()
            for r in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO memory_nodes (
                           node_id, node_type, project_key, title, summary,
                           pinned, stability_hours, access_count, last_accessed_at,
                           embedding, created_at, updated_at, namespace
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        r["node_id"], r["node_type"], r["project_key"], r["title"], r["summary"],
                        r["pinned"], r["stability_hours"], r["access_count"], r["last_accessed_at"],
                        r["embedding"], r["created_at"], r["updated_at"], r["namespace"],
                    ),
                )
                stats["nodes"] += cur.rowcount

        if _table_exists(src, "memory_edges"):
            cols = {c["name"] for c in src.execute("PRAGMA table_info(memory_edges)").fetchall()}
            ns_expr = "namespace" if "namespace" in cols else "'global' AS namespace"
            pk_expr = "project_key" if "project_key" in cols else "NULL AS project_key"
            rows = src.execute(
                f"""SELECT edge_id, src_id, relation, dst_id, fact_text, source_episode_id,
                           confidence, weight, valid_from, valid_until, superseded_by,
                           recorded_at, {pk_expr}, {ns_expr}
                    FROM memory_edges"""
            ).fetchall()
            for r in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO memory_edges (
                           edge_id, src_id, relation, dst_id, fact_text, source_episode_id,
                           confidence, weight, valid_from, valid_until, superseded_by,
                           recorded_at, project_key, namespace
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        r["edge_id"], r["src_id"], r["relation"], r["dst_id"], r["fact_text"],
                        r["source_episode_id"], r["confidence"], r["weight"], r["valid_from"],
                        r["valid_until"], r["superseded_by"], r["recorded_at"], r["project_key"], r["namespace"],
                    ),
                )
                stats["edges"] += cur.rowcount

        conn.execute(
            "INSERT OR REPLACE INTO unified_migration_log (migration_key, source_path, migrated_at, stats_json) VALUES (?, ?, ?, ?)",
            (migration_key, str(legacy_memory_db.resolve()), utc_now_iso(), json.dumps(stats, ensure_ascii=False)),
        )
    finally:
        src.close()
    _LOG.info("Losslessly migrated legacy memory.db (%s) into unified brain.db: %s", legacy_memory_db, stats)
    return stats


def _project_legacy_tables_to_unified(
    conn: sqlite3.Connection,
    embedder: EmbeddingProvider | None = None,
) -> dict[str, int]:
    """Project existing neurons, synapses, peer_outcomes, episodes, and bi-temporal facts into unified_nodes/edges."""
    stats = {"neurons": 0, "synapses": 0, "episodes": 0, "facts": 0, "turns": 0}
    now = utc_now_iso()

    # 1. Project brain.db neurons (habit -> habit, organ/peer -> actor, concept -> fact)
    if _table_exists(conn, "neurons"):
        peer_scores: dict[str, tuple[int, int]] = {}
        if _table_exists(conn, "peer_outcomes"):
            for prow in conn.execute("SELECT peer_id, verified FROM peer_outcomes").fetchall():
                pid = str(prow["peer_id"])
                passed, failed = peer_scores.get(pid, (0, 0))
                if int(prow["verified"]):
                    passed += 1
                else:
                    failed += 1
                peer_scores[pid] = (passed, failed)

        synapse_status: dict[str, tuple[str, float]] = {}
        if _table_exists(conn, "synapses"):
            for srow in conn.execute(
                "SELECT from_id, to_id, status, weight FROM synapses WHERE valid_until IS NULL AND status != 'expired'"
            ).fetchall():
                for endpoint in (srow["from_id"], srow["to_id"]):
                    prev = synapse_status.get(endpoint)
                    st = str(srow["status"])
                    w = float(srow["weight"])
                    if prev is None or (st == "active" and prev[0] != "active") or w > prev[1]:
                        synapse_status[endpoint] = (st, w)

        for row in conn.execute("SELECT * FROM neurons").fetchall():
            nid = str(row["neuron_id"])
            ntype = str(row["neuron_type"])
            if ntype == "habit":
                kind = "habit"
            elif ntype in ("organ", "peer"):
                kind = "actor"
            else:
                kind = "fact"
            retired_at = row["retired_at"]
            syn_st, syn_w = synapse_status.get(nid, ("active" if kind == "actor" else "trial", 0.62))
            if retired_at:
                status = "expired"
            elif kind == "habit":
                status = "active" if (syn_st == "active" or row["habit_origin"] == "explicit") else "trial"
            else:
                status = "active"
            credit = syn_w
            if ntype == "peer":
                for pid_key, (ok_cnt, bad_cnt) in peer_scores.items():
                    if pid_key.endswith(nid) or nid.endswith(pid_key):
                        credit = max(0.2, min(1.0, 0.55 + 0.12 * ok_cnt - 0.18 * bad_cnt))
            elif ntype == "organ":
                credit = max(0.75, syn_w)
            elif kind == "habit" and row["habit_origin"] == "explicit":
                credit = max(0.85, syn_w)
            cues = json.loads(row["trigger_cues_json"] or "[]")
            meta = {
                "legacy_neuron_type": ntype,
                "topic_key": row["topic_key"] or "",
                "trigger_cues": cues,
                "habit_origin": row["habit_origin"],
            }
            if ntype in ("organ", "peer"):
                meta["actor_role"] = ntype
            emb = row["embedding_blob"]
            if emb is None and embedder is not None:
                emb = embedder.embed_one(f"{row['title']} {' '.join(cues)} {row['core_summary']}")
            cur = conn.execute(
                """INSERT OR IGNORE INTO unified_nodes (
                       node_id, node_kind, project_key, title, summary, pointer_uri,
                       status, credit_weight, pinned, stability_hours, access_count,
                       last_accessed_at, valid_from, valid_until, created_at, updated_at,
                       metadata_json, embedding, namespace
                   ) VALUES (?, ?, 'global', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'global')""",
                (
                    nid, kind, row["title"], _one_line(row["core_summary"], 80), row["doc_path"] or "",
                    status, round(credit, 4), int(kind == "habit" and row["habit_origin"] == "explicit"),
                    720.0 if kind in ("habit", "actor") else 360.0,
                    int(row["activation_count"] or 0), row["last_activated_at"],
                    now, retired_at, now, now, json.dumps(meta, ensure_ascii=False), emb,
                ),
            )
            if cur.rowcount:
                stats["neurons"] += 1
                _index_unified_node_fts(conn, nid, row["title"], row["core_summary"], " ".join(cues))

    # 2. Project brain.db synapses into unified_edges
    if _table_exists(conn, "synapses"):
        for row in conn.execute("SELECT * FROM synapses").fetchall():
            eid = str(row["edge_id"])
            from_id = str(row["from_id"])
            to_id = str(row["to_id"])
            if from_id == to_id:
                continue
            edge_kind = (
                "SOLVED_BY"
                if (to_id.startswith(("organ_", "peer_", "dyn_")) or eid.startswith(("syn_peer_", "cli_")))
                else "RELATES_TO"
            )
            status = "expired" if (row["status"] == "expired" or row["valid_until"] is not None) else row["status"]
            cur = conn.execute(
                """INSERT OR IGNORE INTO unified_edges (
                       edge_id, src_id, edge_kind, dst_id, label, weight, confidence, status,
                       source_episode_id, valid_from, valid_until, superseded_by, recorded_at,
                       project_key, namespace
                   ) VALUES (?, ?, ?, ?, ?, ?, 0.85, ?, NULL, ?, ?, NULL, ?, 'global', 'global')""",
                (
                    f"syn:{eid}", from_id, edge_kind, to_id, edge_kind.lower(),
                    float(row["weight"]), status, row["valid_from"], row["valid_until"], row["valid_from"],
                ),
            )
            stats["synapses"] += cur.rowcount

    # 3. Project memory_episodes into unified_nodes (node_kind='episode')
    if _table_exists(conn, "memory_episodes"):
        for row in conn.execute("SELECT * FROM memory_episodes").fetchall():
            ns = str(row["namespace"] or "global")
            raw_ep_id = str(row["episode_id"])
            prefix = "" if ns == "global" else f"\x1f{len(ns)}:{ns}"
            logical_ep_id = raw_ep_id.removeprefix(prefix)
            node_id = f"{prefix}ep:{logical_ep_id}"
            artifacts = json.loads(row["artifact_paths_json"] or "[]")
            summary = _one_line(row["summary"] or f"{_one_line(row['user_text'], 36)} -> {_one_line(row['assistant_text'], 40)}", 80)
            title = _one_line(row["user_text"], 40) or "历史经历"
            meta = {
                "session_id": row["session_id"],
                "topic_id": row["topic_id"],
                "sequence": int(row["sequence"]),
                "artifact_paths": artifacts,
                "importance": float(row["importance"]),
            }
            cur = conn.execute(
                """INSERT OR IGNORE INTO unified_nodes (
                       node_id, node_kind, project_key, title, summary, pointer_uri,
                       status, credit_weight, pinned, stability_hours, access_count,
                       last_accessed_at, valid_from, valid_until, created_at, updated_at,
                       metadata_json, embedding, namespace
                   ) VALUES (?, 'episode', ?, ?, ?, ?, 'active', ?, 0, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)""",
                (
                    node_id, row["project_key"], title, summary, f"mem://ep/{logical_ep_id}",
                    round(max(0.45, min(1.0, float(row["importance"] or 0.55))), 4),
                    float(row["stability_hours"] or 72.0), int(row["access_count"] or 0),
                    row["last_accessed_at"], row["created_at"], row["created_at"], row["created_at"],
                    json.dumps(meta, ensure_ascii=False), row["embedding"], ns,
                ),
            )
            if cur.rowcount:
                stats["episodes"] += 1
                _index_unified_node_fts(
                    conn, node_id, title, f"{summary} {row['user_text'][:240]} {row['assistant_text'][:240]}",
                    " ".join(artifacts),
                )

    # 4. Project memory_edges into unified_nodes (facts) and unified_edges (RELATES_TO / SUPERSEDES)
    if _table_exists(conn, "memory_edges"):
        for row in conn.execute("SELECT * FROM memory_edges").fetchall():
            ns = str(row["namespace"] or "global")
            prefix = "" if ns == "global" else f"\x1f{len(ns)}:{ns}"
            logical_edge_id = str(row["edge_id"]).removeprefix(prefix)
            rel = str(row["relation"])
            proj = str(row["project_key"] or "global")
            if rel == "mentions":
                cur = conn.execute(
                    """INSERT OR IGNORE INTO unified_edges (
                           edge_id, src_id, edge_kind, dst_id, label, weight, confidence, status,
                           source_episode_id, valid_from, valid_until, superseded_by, recorded_at,
                           project_key, namespace
                       ) VALUES (?, ?, 'RELATES_TO', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        f"{prefix}u:{logical_edge_id}", row["src_id"], row["dst_id"],
                        _one_line(row["fact_text"], 80), float(row["weight"]), float(row["confidence"]),
                        "expired" if row["valid_until"] else "active", row["source_episode_id"],
                        row["valid_from"], row["valid_until"], row["superseded_by"], row["recorded_at"],
                        proj, ns,
                    ),
                )
                stats["facts"] += cur.rowcount
                continue

            fact_node_id = f"{prefix}fact:{logical_edge_id}"
            fact_status = "expired" if row["valid_until"] else "active"
            fact_meta = {
                "src_id": row["src_id"],
                "relation": rel,
                "dst_id": row["dst_id"],
                "source_episode_id": row["source_episode_id"],
                "superseded_by": row["superseded_by"],
            }
            emb = embedder.embed_one(row["fact_text"]) if embedder is not None and row["fact_text"] else None
            cur = conn.execute(
                """INSERT OR IGNORE INTO unified_nodes (
                       node_id, node_kind, project_key, title, summary, pointer_uri,
                       status, credit_weight, pinned, stability_hours, access_count,
                       last_accessed_at, valid_from, valid_until, created_at, updated_at,
                       metadata_json, embedding, namespace
                   ) VALUES (?, 'fact', ?, ?, ?, ?, ?, ?, 1, 720.0, 0, NULL, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    fact_node_id, proj, _one_line(f"{row['src_id']} {rel}", 40),
                    _one_line(row["fact_text"], 80),
                    f"mem://ep/{row['source_episode_id']}" if row["source_episode_id"] else "",
                    fact_status, round(max(0.5, float(row["weight"])), 4),
                    row["valid_from"], row["valid_until"], row["recorded_at"], row["recorded_at"],
                    json.dumps(fact_meta, ensure_ascii=False), emb, ns,
                ),
            )
            if cur.rowcount:
                stats["facts"] += 1
                _index_unified_node_fts(conn, fact_node_id, rel, row["fact_text"], f"{row['src_id']} {row['dst_id']}")

            # Link fact to source episode & subject entity
            if row["source_episode_id"]:
                conn.execute(
                    """INSERT OR IGNORE INTO unified_edges (
                           edge_id, src_id, edge_kind, dst_id, label, weight, confidence, status,
                           source_episode_id, valid_from, valid_until, superseded_by, recorded_at,
                           project_key, namespace
                       ) VALUES (?, ?, 'RELATES_TO', ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
                    (
                        f"{prefix}fep:{logical_edge_id}", f"ep:{row['source_episode_id']}", f"fact:{logical_edge_id}",
                        rel, float(row["weight"]), float(row["confidence"]), fact_status,
                        row["source_episode_id"], row["valid_from"], row["valid_until"], row["recorded_at"],
                        proj, ns,
                    ),
                )
            if row["superseded_by"] and not str(row["superseded_by"]).startswith("invalidated"):
                conn.execute(
                    """INSERT OR IGNORE INTO unified_edges (
                           edge_id, src_id, edge_kind, dst_id, label, weight, confidence, status,
                           source_episode_id, valid_from, valid_until, superseded_by, recorded_at,
                           project_key, namespace
                       ) VALUES (?, ?, 'SUPERSEDES', ?, 'supersedes', 0.95, 0.95, 'active', ?, ?, NULL, NULL, ?, ?, ?)""",
                    (
                        f"{prefix}sup:{row['superseded_by']}:{logical_edge_id}",
                        f"fact:{row['superseded_by']}", f"fact:{logical_edge_id}",
                        row["source_episode_id"], row["valid_until"] or row["recorded_at"], row["recorded_at"],
                        proj, ns,
                    ),
                )

    return stats


def migrate_into_unified_graph(
    conn: sqlite3.Connection,
    lock: RLock,
    *,
    legacy_memory_db: Path | None = None,
    embedder: EmbeddingProvider | None = None,
) -> dict[str, Any]:
    """Run idempotent lossless migration from legacy memory.db and brain.db into Unified Memory Graph."""
    result: dict[str, Any] = {"legacy_memory_db": {}, "projected": {}}
    with lock, conn:
        if legacy_memory_db is not None and legacy_memory_db.is_file():
            result["legacy_memory_db"] = _merge_legacy_memory_db(conn, legacy_memory_db)
        result["projected"] = _project_legacy_tables_to_unified(conn, embedder=embedder)
    return result
