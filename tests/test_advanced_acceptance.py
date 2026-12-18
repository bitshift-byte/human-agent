"""Phase 5.1 acceptance is opt-in. No changes outside approved numeric spans."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.verified_delivery import StagedDelivery
from human_agent.contracts import OrganResult, OrganTicket, VerifiedFile
from human_agent.core.acceptance import repair_field
from human_agent.core.goals import DeliveryReview, GoalManager

SOURCE = "华东本月销售额 120 万元，上月 100 万元，上年同月 80 万元。\n华南本月销售额 100 万元。"
REQUEST = "根据 sales.txt 写华东本月销售额月报，引用 sales.txt:L1"
CRITERIA = "核对金额、环比、同比"
WRONG = "\ufeff# 月报\r\n华东本月销售额 100 万元，环比增长 25.0%，同比增长 50.0% [sales.txt:L1]\r\n"
RIGHT = WRONG.replace("100 万元", "120 万元").replace("25.0%", "20.0%")


def receipt(name, content):
    return VerifiedFile(name, sha256(content.encode()).hexdigest(), ())


class NumericRepair(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "sales.txt"
        self.source.write_text(SOURCE)

    def test_two_wrong_values_are_eligible_together_only_on_opt_in(self):
        verifier = AcceptanceVerifier(self.root)
        spec = verifier.freeze(REQUEST, "report.md", "", CRITERIA)
        self.assertIsNone(repair_field(spec, WRONG, verifier.verify_text(spec, WRONG)))
        spec["enhanced"] = True
        self.assertTrue(repair_field(spec, WRONG, verifier.verify_text(spec, WRONG)))

    def stage(self, text, request=REQUEST, name="report.md", criteria=CRITERIA):
        self.verifier = AcceptanceVerifier(self.root, enhanced=True)
        self.spec = self.verifier.freeze(request, name, "", criteria)
        self.checks = self.verifier.verify_text(self.spec, text)
        self.file = receipt(name, text)

    def repair(self, text):
        return self.verifier.repair(self.spec, self.file, self.checks, staged_text=text)

    def test_markdown_context_precision_and_frozen_evidence(self):
        for text, expected in ((WRONG, RIGHT), (WRONG.replace("100 ", "100.00 "), RIGHT.replace("120 ", "120.00 ")),
                               (WRONG.replace("50.0%", "41.0%"), RIGHT)):
            self.stage(text)
            self.assertEqual(self.repair(text), expected)
            self.assertIsNone(self.repair(text + " "))
            self.assertIsNone(repair_field(self.spec, text.replace("月报", "说明"), self.checks))
        self.assertFalse((self.root / "report.md").exists())
        self.source.write_text(SOURCE.replace("120", "135"))
        self.assertIsNone(self.repair(text))

    def test_csv_quoted_fields_keep_bom_and_crlf(self):
        text = '\ufeff地区,月份,销售额（万元）,环比（%）,同比（%）,备注\r\n华东,本月,"100","25.0",50.0,"a,b"\r\n'
        self.stage(text, "根据 sales.txt 导出华东本月销售额，主键「地区、月份」", "report.csv")
        self.assertEqual(self.repair(text), text.replace('"100","25.0"', '"120","20.0"'))
        self.assertEqual([c["repair"]["column"] for c in self.checks if c.get("repair")],
                         ["销售额（万元）", "环比（%）"])

    def test_ambiguous_sources_missing_fields_or_new_claims_block_entire_group(self):
        for source in (SOURCE + "\n" + SOURCE, SOURCE.replace("100", "0"), SOURCE.replace("上月", "华南上月"),
                       SOURCE.replace("上月 100", "上月 180")):
            self.source.write_text(source)
            self.stage(WRONG)
            self.assertIsNone(self.repair(WRONG))
        self.source.write_text(SOURCE)
        for text in (WRONG.replace("L1", "L2"), WRONG.replace("，同比增长 50.0%", ""),
                     WRONG.replace("增长 25", "下降 25"), WRONG.replace("增长 25", "-25"),
                     WRONG + "促销带来增长。", WRONG + "华东本月销售额 120 万元 [sales.txt:L1]",
                     WRONG + "全国各地销量领先。", WRONG + "本月销售额下降。"):
            with self.subTest(text=text):
                self.stage(text)
                self.assertIsNone(self.repair(text))
        text = WRONG.replace("环比增长 25.0%", "环比增长 20.0%") + "华南本月销售额 50 万元 [sales.txt:L2]"
        self.stage(text)
        self.assertIsNone(self.repair(text))

    def test_repair_is_not_allowed_to_cross_keys_or_sources(self):
        table = "地区,月份,金额（万元）,环比（%）\n华东,本月,100,20.0\n华南,本月,100,25.0\n"
        self.source.write_text(SOURCE.replace("华南本月销售额 100 万元。", "华南本月销售额 100 万元，上月 50 万元。"))
        self.stage(table, "根据 sales.txt 写各地区本月销售额", "report.csv", "金额和环比")
        self.assertIsNone(self.repair(table))
        (self.root / "other.txt").write_text("华南本月销售额 100 万元。")
        self.source.write_text(SOURCE.splitlines()[0])
        self.stage(WRONG, REQUEST.replace("sales.txt 写", "sales.txt 和 other.txt 写"))
        self.assertIsNone(self.repair(WRONG))

    def test_unverified_comparisons_block_repair_even_when_all_numbers_are_located(self):
        for claim in ("华东销售额不及华南。", "华东与华南持平。", "华南比华东多。", "华南更高。"):
            with self.subTest(claim=claim):
                text = WRONG + claim
                self.stage(text)
                self.assertIn("unknown", {c["status"] for c in self.checks})
                self.assertIsNone(self.repair(text))
                self.stage(RIGHT + claim)
                self.assertIn("unknown", {c["status"] for c in self.checks})
        text = "地区,月份,销售额（万元）,环比（%）,备注\n华东,本月,100,25.0,华东销售额不及华南\n"
        self.stage(text, "根据 sales.txt 导出华东本月销售额", "report.csv", "金额和环比")
        self.assertIsNone(self.repair(text))

    def test_unsubstantiated_rankings_are_not_preserved_in_a_repair(self):
        for claim in ("华东是全国冠军。", "华东业绩表现最佳。", "华东荣登榜首。", "该地区位列第一。"):
            with self.subTest(claim=claim):
                text = WRONG + claim
                self.stage(text)
                self.assertIn("unknown", {c["status"] for c in self.checks})
                self.assertIsNone(self.repair(text))
        headed = WRONG.replace("# 月报", "# 华东销售月报")
        self.stage(headed)
        self.assertEqual(self.repair(headed), RIGHT.replace("# 月报", "# 华东销售月报"))


class Publication(unittest.IsolatedAsyncioTestCase):
    async def prepare(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "sales.txt").write_text(SOURCE)
        db = SQLiteGraphStore(self.root / "db")
        self.addCleanup(db.close)
        history = db.open_conversations()
        history.create_session("s")
        review = DeliveryReview(history, "p", AcceptanceVerifier(self.root, enhanced=True),
                                StagedDelivery(self.root), repairs_enabled=True)
        planner = Mock(scrutinize=AsyncMock(return_value=[]))
        self.goals = GoalManager(history, planner, "p", review)
        step = dict(instruction=REQUEST, artifact="report.md", acceptance=CRITERIA)
        goal = await self.goals.change("s", dict(action="create", title="月报", semantic_review=True, steps=[step]))
        goal = await self.goals.change("s", dict(action="run", goal_id=goal.goal_id, revision=goal.revision,
                                                 allow_repair=True))
        turn = self.goals.turn(goal)
        history.add_turn(turn)
        self.ticket = self.goals.prepare(OrganTicket("task", "organ_search_eyes", turn.user_text, session_id="s",
                                                    request_id=goal.inflight, expected_result="file",
                                                    user_request=turn.user_text, goal_step=True))
        receipts = {}
        with review.publisher.scope(self.ticket.requirements):
            tools = {t.name: t for t in build_workspace_tools(self.root, write_receipts=receipts)}
            tools["write_workspace_file"].func("report.md", WRONG)
        self.result = OrganResult("task", self.ticket.organ_id, True, "ok", artifact_paths=["report.md"],
                                  file_readback=receipts["report.md"])
        await self.goals.scrutinize(self.ticket, self.result)
        self.assertFalse((self.root / "report.md").exists())

    async def test_one_review_one_settlement_and_field_preview(self):
        await self.prepare()
        audit = self.goals.assess(self.ticket, self.result)
        self.assertTrue(audit["corrected"], audit)
        self.assertEqual(self.goals.planner.scrutinize.await_count, 1)
        self.assertEqual((self.root / "report.md").read_bytes(), RIGHT.encode())
        self.assertEqual(audit["artifact_digest"], sha256(RIGHT.encode()).hexdigest())
        self.assertEqual(audit["repair_count"], 1)
        self.assertEqual([(p["field"], p["old"], p["value"], p["source"]) for p in audit["patch"]["fields"]],
                         [("number", "100", "120", "sales.txt:L1"), ("mom", "25.0", "20.0", "sales.txt:L1")])

    async def test_prepared_draft_cannot_modify_any_other_bytes(self):
        await self.prepare()
        original = self.result.prepared_repair
        self.assertIsNotNone(original)
        digest, _, start = original()
        self.result.prepared_repair = lambda: (digest, RIGHT + "\r\n", start)
        self.ticket.routing["semantic"]["digest"] = sha256((RIGHT + "\r\n").encode()).hexdigest()
        with self.assertRaises(ValueError):
            self.goals.assess(self.ticket, self.result)
        self.assertFalse((self.root / "report.md").exists())
