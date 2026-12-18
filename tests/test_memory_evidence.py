"""Regression cases B/C: overnight evidence and bounded graph retrieval."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages
from human_agent.adapters.sleep import SleepContextPrecompiler
from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
from human_agent.contracts import DesktopSnapshot
from human_agent.core.memory import HippocampalMemoryEngine


class MemoryFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.open_memory()

    def open_memory(self):
        self.store = SQLiteMemoryStore(self.root / "memory.db")
        self.addCleanup(self.store.close)
        self.engine = HippocampalMemoryEngine(
            self.store, HybridEmbeddingProvider(embedding_model="", api_key=""), project_key="demo",
        )
        self.pre = SleepContextPrecompiler(workspace_dir=self.root, memory_engine=self.engine, project_key="demo")

    def ask(self, query, *, topic="new", **kwargs):
        return self.engine.assemble_context(session_id="new", topic_id=topic, query=query, **kwargs)

    def prompt(self, bundle):
        desktop = DesktopSnapshot(
            baseline_rules="", task_board=[], lit_neurons=[], recent_turns=[],
            current_input=bundle.working_state.goal, memory_context=bundle.to_dict(),
        )
        return str(build_messages(desktop))

    def ingest(self, user_text, assistant_text="收到。", *, topic="old", session="old", **kwargs):
        return self.engine.ingest_episode(
            session_id=session, topic_id=topic, user_text=user_text, assistant_text=assistant_text, **kwargs,
        )


class MemoryEvidenceTest(MemoryFixture):
    def test_history_prompt_labels_superseded_facts_and_dates(self):
        self.ingest("数据库采用 PostgreSQL。", created_at="2026-10-01T00:00:00+00:00")
        self.ingest("数据库采用 SQLite。", created_at="2026-10-02T00:00:00+00:00")
        prompt = self.prompt(self.ask("以前项目用哪个数据库？"))
        self.assertIn("已失效", prompt)
        self.assertIn("2026-10-01", prompt)
        self.assertIn("2026-10-02", prompt)
        self.assertIn("postgres", prompt.casefold())

    def test_overnight_rules_require_user_confirmation_and_relevance(self):
        self.ingest("我们确定采用 PostgreSQL。")
        for text in ("要不要改用 SQLite？", "如果改用 SQLite，必须清库。", "“决定采用 SQLite”是例句。",
                     "暂定改用 SQLite。", "比较 SQLite 和 PostgreSQL。", "是否必须改用 SQLite？"):
            self.ingest(text, "可以考虑采用 SQLite，但还需要评估。")
        for turn in range(3):
            with self.subTest(turn=turn):
                if turn:
                    brief, _ = self.pre.run()
                    self.assertIn("postgres", str(brief.active_decisions).casefold())
                    self.assertNotIn("SQLite", brief.rules_fact_text())
                    self.assertFalse(brief.active_constraints)
                poem = self.ask("帮我写一首关于秋天的短诗。")
                self.assertFalse(poem.active_facts)
                self.assertFalse(poem.recent_episodes)
                data = self.ask("项目用哪个数据库？")
                self.assertEqual([edge.dst_id for edge in data.active_facts], ["choice:postgres"])
        self.store.close()
        self.open_memory()
        self.assertFalse(self.ask("写一首关于秋天的短诗").active_facts)
        self.assertNotIn("SQLite", str(self.ask("项目规范有哪些？").active_facts))

    def test_changed_choice_expires_cached_rules_and_history_is_explicit(self):
        self.ingest("数据库确定采用 PostgreSQL。")
        self.pre.run()
        self.ingest("数据库改用 SQLite。", topic="changed")
        for _ in range(2):
            self.assertNotIn("postgres", str(self.ask("项目规范是什么？").active_facts).casefold())
            self.assertNotIn("postgres", str(self.ask("项目用哪个数据库？").to_dict()).casefold())
            hist = self.ask("以前项目用哪个数据库？")
            self.assertTrue(any(f.dst_id == "choice:postgres" for f in hist.historical_facts))
            self.assertEqual([f.dst_id for f in hist.active_facts], ["choice:sqlite"])
            brief, _ = self.pre.run()
            self.assertIn("sqlite", str(brief.active_decisions).casefold())
            self.assertNotIn("postgres", str(brief.active_decisions).casefold())

    def test_legacy_cached_rules_and_freeform_digests_cannot_override_user_choices(self):
        self.ingest("数据库采用 PostgreSQL。")
        for kind in ("rules", "digest"):
            self.engine.record_fact(
                src_id="workspace:demo", relation=f"workspace_{kind}", dst_id=f"ws_{kind}:legacy",
                fact_text="决定使用 SQLite LEGACY_FAKE",
            )
        self.store.close()
        self.open_memory()
        for _ in range(2):
            self.assertNotIn("LEGACY_FAKE", str(self.ask("项目规范和数据库选型").to_dict()))
            self.assertNotIn("LEGACY_FAKE", str(self.engine.recall_namespaces("LEGACY_FAKE", {"global"})))
            self.pre.run()
        self.assertNotIn("LEGACY_FAKE", str(self.store.list_active_edges()))

    def test_revision_exclusion_or_deletion_cannot_rebuild_workspace_rules(self):
        for mode in ("revise", "exclude", "delete"):
            with self.subTest(mode=mode):
                topic = f"{mode}::topic"
                source = self.ingest("必须遵守蓝杉规范。数据库采用 SQLite。", topic=topic, session=mode)
                brief, _ = self.pre.run()
                self.assertTrue(brief.active_constraints)
                self.assertTrue(brief.active_decisions)
                if mode == "revise":
                    self.engine.revise_goal(topic, "写首诗", project_key="demo")
                elif mode == "exclude":
                    self.engine.exclude_episode(topic, source.episode_id)
                else:
                    self.store.forget_session(mode)
                for _ in range(2):
                    self.assertNotIn("蓝杉", str(self.ask("项目规范和数据库选型").active_facts))
                    self.assertNotIn("choice:sqlite", str(self.ask("项目用哪个数据库？").active_facts))
                    brief, _ = self.pre.run()
                    self.assertFalse(brief.active_constraints)
                    self.assertFalse(brief.active_decisions)
                    self.assertFalse(self.store.list_active_edges(relation="workspace_rules"))
                    self.store.close()
                    self.open_memory()

    def test_other_project_cannot_replace_or_recall_a_project_choice(self):
        self.ingest("项目数据库采用 PostgreSQL。")
        self.ingest("项目数据库采用 SQLite。", topic="elsewhere", project_key="other")
        self.pre.run()
        for project, expected in (("demo", "postgres"), ("other", "sqlite")):
            with self.subTest(project=project):
                bundle = self.ask("项目数据库采用什么？", topic=f"ask-{project}", project_key=project)
                self.assertEqual([edge.dst_id for edge in bundle.active_facts], [f"choice:{expected}"])
                self.assertTrue(all(ep.topic_id != ("elsewhere" if project == "demo" else "old")
                                    for ep in bundle.recent_episodes))


    def test_scoped_specialist_recall_rechecks_project_and_source(self):
        source = self.ingest("BLUE_SECRET 归档")
        other = self.ingest("GREEN_SECRET 归档", topic="elsewhere", project_key="other")
        self.assertIsNone(self.engine.fetch_episode(other.episode_id))
        with self.assertRaises(ValueError):
            self.engine.revise_goal("elsewhere", "重新开始", project_key="demo")
        self.assertIn("BLUE_SECRET", str(self.engine.recall_namespaces("归档", {"global"})))
        self.engine.exclude_episode("old", source.episode_id)
        self.assertNotIn("SECRET", str(self.engine.recall_namespaces("归档", {"global"})))
        with self.assertRaises(ValueError):
            self.ingest("必须执行另一个项目的约束", topic="old", project_key="other")
        self.assertNotIn("另一个项目", str(self.store.get_topic_state("old")))

    def test_shared_entity_cannot_replace_another_projects_unsourced_fact(self):
        for project in ("demo", "other"):
            self.engine.record_fact(src_id="ent:release", relation="alias", dst_id=f"tag:{project}",
                                    fact_text=f"RELEASE {project}", project_key=project)
        self.assertEqual(self.engine.recall_namespaces("RELEASE", {"global"}), ["RELEASE demo"])
        for project in ("demo", "other"):
            edges = self.store.list_active_edges(project_key=project, relation="alias")
            self.assertEqual([e.fact_text for e in edges], [f"RELEASE {project}"])

    def test_exclusion_removes_derived_card_and_does_not_reappear_after_compaction(self):
        source = self.ingest("必须遵守 BLUE_MARK。前端采用 Vue。")
        self.engine.exclude_episode("old", source.episode_id)
        for i in range(10):
            self.ingest(f"后续材料 {i}。" * 350)
        bundle = self.ask("前端和项目规范", topic="old")
        self.assertNotIn("BLUE_MARK", str(bundle.working_state.constraints))
        self.assertNotIn("BLUE_MARK", str(bundle.working_state.compacted_milestones))
        self.assertNotIn(source.episode_id, str(bundle.working_state.decisions))
        self.assertFalse(bundle.active_facts)

    def test_slot_specific_sources_and_distractors(self):
        self.ingest("数据库只用 PostgreSQL。前端采用 React。")
        self.ingest("数据库改用 SQLite。", topic="new")
        ignore = self.ingest("今天是星期几？", topic="ignore")
        self.ingest("必须遵守蓝杉规范。", topic="scope")
        self.engine.exclude_episode("new", ignore.episode_id)
        brief, _ = self.pre.run()
        self.assertNotIn("postgres", brief.rules_fact_text().casefold())
        self.assertIn("蓝杉", str(self.ask("项目规范是什么？").active_facts))
        self.assertNotIn("PostgreSQL", str(self.ask("数据库和前端选型", topic="old").working_state.constraints))
        for i in range(75):
            self.ingest(f"另一个项目 unrelated example history {i}", topic="elsewhere", project_key="other")
        self.assertIn("postgres", str(self.ask("以前用哪个数据库？").historical_facts))

    def test_history_limit_applied_after_filtering_tech_slots(self):
        self.ingest("数据库采用 PostgreSQL。前端采用 React。")
        self.ingest("数据库改用 SQLite。", topic="new")
        for i in range(90):
            self.ingest(f"无关项目 noise file{i}.md module_{i} flag_{i}", topic="elsewhere", project_key="other")
        self.assertIn("postgres", str(self.ask("以前用哪个数据库？").historical_facts))
        card = self.ask("数据库和前端", topic="old").working_state
        self.assertNotIn("PostgreSQL", str(card.decisions))
        self.assertIn("React", str(card.decisions))


class GraphEvidenceTest(MemoryFixture):
    def seed(self, *, hours, **kwargs):
        created = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        episode = self.ingest(
            "修改 `ArtifactGallery.tsx` 的 `_DESKTOP_CSP` 允许 blob 预览。",
            "已更新 `ArtifactGallery.tsx` 中的 `_DESKTOP_CSP` 配置。", created_at=created, **kwargs,
        )
        self.engine.record_fact(
            src_id="ent:iframe白屏", relation="caused_by", dst_id="ent:_desktop_csp",
            fact_text="桌面端 iframe白屏 通常由 _DESKTOP_CSP 策略引起",
        )
        return episode

    def graph_query(self, **kwargs):
        return self.ask("排查一下 iframe白屏 问题", **kwargs)

    def test_graph_supplies_old_candidates_after_recent_and_node_cutoffs(self):
        for hours, noise in ((30, 0), (30, 39), (30, 40), (120, 0), (120, 1000)):
            with self.subTest(hours=hours, noise=noise), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.open_memory()
                old = self.seed(hours=hours)
                for index in range(noise):
                    self.ingest(f"无关 {index} abc{index}", topic="noise")
                with patch.object(self.engine, "_run_ppr", return_value={}):
                    self.assertFalse(self.graph_query().recent_episodes)
                bundle = self.graph_query()
                self.assertIn(old.episode_id, [ep.episode_id for ep in bundle.recent_episodes])
                self.assertLessEqual(len(bundle.recent_episodes), 4)
                self.assertLessEqual(bundle.budget.zone_c_tokens, 1600)
                if hours > 72:
                    prompt = self.prompt(bundle)
                    self.assertIn("ArtifactGallery", prompt)
                    self.assertNotIn("近 72 小时自动关联", prompt)

    def test_graph_candidates_recheck_authorization_and_source(self):
        for mode in ("project", "namespace", "delete", "source", "target", "revise", "missing", "hidden"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                self.open_memory()
                sid = str(uuid4())
                topic = f"{sid}::topic"
                old = self.seed(
                    hours=120, topic=topic, session=sid, episode_id=f"ep_{uuid4()}__{sid}",
                    namespace="organ:private" if mode == "namespace" else "global",
                    project_key="other" if mode == "project" else "demo",
                )
                if mode == "delete":
                    self.store.forget_session(sid)
                elif mode == "source":
                    self.engine.exclude_episode(topic, old.episode_id)
                elif mode == "target":
                    self.graph_query()
                    self.engine.exclude_episode("new", old.episode_id)
                elif mode == "revise":
                    self.engine.revise_goal(topic, "新任务", project_key="demo")
                elif mode == "missing":
                    with self.store._conn:
                        self.store._conn.execute("DELETE FROM memory_topics WHERE topic_id = ?", (topic,))
                elif mode == "hidden":
                    self.store.hide_unlinked_web_chats(set())
                with patch.object(self.engine, "_run_ppr", return_value={f"ep:{old.episode_id}": 1.0}):
                    self.assertNotIn("ArtifactGallery", str(self.graph_query().to_dict()))

    def test_ppr_failure_preserves_authorized_lexical_results(self):
        old = self.ingest("这里是 ACORN2547 的处理步骤。")
        with patch.object(self.engine, "_run_ppr", side_effect=RuntimeError("damaged graph")):
            bundle = self.ask("ACORN2547")
        self.assertEqual([ep.episode_id for ep in bundle.recent_episodes], [old.episode_id])

    def test_graph_is_bounded_and_indexed(self):
        db = self.store._conn
        plan = db.execute("""EXPLAIN QUERY PLAN SELECT * FROM visible_edges
            WHERE namespace = 'global' AND valid_until IS NULL
            ORDER BY weight DESC, recorded_at DESC LIMIT 400""").fetchall()
        self.assertFalse(any("TEMP B-TREE FOR ORDER BY" in row["detail"] for row in plan))
