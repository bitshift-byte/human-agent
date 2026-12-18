"""Closed-form claims must be bound to an authorized record before comparing figures."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.contracts import VerifiedFile
from human_agent.core.acceptance import repair_field


SALES = "华东本月销售额 120 万元，华南本月销售额 100 万元。"
REPORT = "根据 sales.txt 写华东本月销售额报告，引用 sales.txt:L1"
HISTORY = "华东本月销售额 120 万元，上月 100 万元，上年同月 80 万元。"
RATES = "华东本月销售额 120 万元，环比增长 20.0%，同比增长 50.0% [sales.txt:L1]"


class SalesEvidence(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.verifier = AcceptanceVerifier(self.root)
        self.source = self.root / "sales.txt"
        self.source.write_text(SALES)

    def freeze(self, instruction=REPORT, artifact="report.md", acceptance="金额正确"):
        self.spec = json.loads(json.dumps(self.verifier.freeze(instruction, artifact, "", acceptance)))
        return self.spec

    def check(self, text, *, staged=False):
        data = text.encode()
        name = self.spec["artifact"]
        self.file = VerifiedFile(name, hashlib.sha256(data).hexdigest(), tuple(text.splitlines()[:2]))
        if staged:
            self.checks = self.verifier.verify_text(self.spec, text)
        else:
            (self.root/name).write_bytes(data)
            self.checks = self.verifier.verify(self.spec, self.file)
        return {c["key"]: c["status"] for c in self.checks}

    def repair(self, staged_text=None):
        return self.verifier.repair(self.spec, self.file, self.checks, staged_text=staged_text)

    def test_same_line_region_mismatch_unit_conversion_and_frozen_source(self):
        self.freeze()
        for value, verdict in (("100 万元", "failed"), ("110 万元", "failed"),
                               ("120 万元", "passed"), ("1,200,000 元", "passed")):
            with self.subTest(value=value):
                self.assertEqual(self.check(f"华东 {value} [sales.txt:L1]"),
                                 {"path": "passed", "citation": "passed", "number": verdict,
                                  "causality": "passed"})
        wrong = "华东 100 万元 [sales.txt:L1]"
        self.check(wrong)
        self.source.write_text("华东本月销售额 135 万元。")
        self.assertIsNone(self.repair())
        stale = self.check(wrong)
        self.assertEqual(stale["number"], "unknown")
        self.assertEqual(stale["citation"], "unknown")
        self.freeze()
        self.assertEqual(self.check("华东 135 万元 [sales.txt:L1]")["number"], "passed")
        self.assertIn("sales.txt:L1", next(c["detail"] for c in self.checks if c["key"] == "number"))

    def test_only_one_markdown_field_context_bound_and_read_only(self):
        spec = self.freeze()
        self.assertTrue(spec["repairable"])
        wrong = "\ufeff# 摘要\r\n华东本月销售额 100 万元 [sales.txt:L1]\r\n备注保留\r\n"
        self.check(wrong, staged=True)
        self.assertEqual(repair_field(spec, wrong, self.checks), "number")
        self.assertIsNone(repair_field(spec, wrong.replace("摘要", "重写"), self.checks))
        self.assertEqual(self.repair(wrong), wrong.replace("100", "120"))
        self.assertFalse((self.root/"report.md").exists())
        self.assertIsNone(self.repair(wrong.replace("摘要", "重写")))

    def test_wrong_entity_period_missing_claim_and_duplicate_never_repaired(self):
        self.freeze()
        for body in ("华南本月销售额 100 万元", "华东上月销售额 120 万元", "没有金额",
                     "华东 100 万元，华东 100 万元", "华东利润 120 万元", "华东 120 美元"):
            with self.subTest(body=body):
                self.assertNotEqual(self.check(body + " [sales.txt:L1]")["number"], "passed")
                self.assertIsNone(self.repair())
        for source in (SALES + SALES, "华东与华南销售额分别为 120 万元和 100 万元。",
                       "华东本月销售额 120 万元或 100 万元。"):
            self.source.write_text(source)
            self.freeze()
            self.assertEqual(self.check("华东 100 万元 [sales.txt:L1]")["number"], "unknown")
            self.assertIsNone(self.repair())

    def test_ratios_recomputed_independently_missing_fields_and_unproven_cause(self):
        self.source.write_text(HISTORY)
        self.freeze(acceptance="金额、环比、同比")
        self.assertEqual(set(self.check(RATES).values()), {"passed"})
        wrong = RATES.replace("20.0", "25.0")
        self.assertEqual(self.check(wrong)["mom"], "failed")
        self.assertEqual(self.repair(), RATES)
        self.assertEqual(self.check(wrong.replace("，同比增长 50.0%", ""))["yoy"], "failed")
        self.assertIsNone(self.repair())
        self.assertEqual(self.check(wrong + "。促销带来增长。")["causality"], "unknown")
        self.assertIsNone(self.repair())
        self.assertEqual(set(self.check(RATES + "。现有材料无法判断增长是否由促销带来。").values()), {"passed"})

    def test_zero_negative_missing_and_wrong_entity_baseline(self):
        for source in (HISTORY.replace("100", "0"), HISTORY.replace("100", "-1"),
                       HISTORY.replace("上月", "华南上月"), SALES):
            self.source.write_text(source)
            self.freeze(acceptance="金额、环比、同比")
            self.assertEqual(self.check(RATES)["mom"], "unknown", source)
            self.assertIsNone(self.repair())

    def test_csv_composite_key_and_quoted_cell_preserve_bytes(self):
        table = '地区,月份,销售额（万元）,说明\r\n华东,本月,"120","a,b"\r\n华东,上月,100,旧\r\n华南,本月,100,南\r\n'
        (self.root/"source.csv").write_text(table)
        self.freeze("从 source.csv 核对各地区月份销售额，主键「地区、月份」", "report.csv")
        wrong = "\ufeff" + table.replace('"120"', '"100"')
        for staged in (True, False):
            self.assertEqual(self.check(wrong, staged=staged)["number"], "failed")
            self.assertEqual(self.repair(wrong if staged else None), "\ufeff" + table)
            self.assertEqual(set(self.check(table, staged=staged).values()), {"passed"})
        for draft in (wrong.replace("上月", "本月"), wrong.replace("100", "0"), wrong.replace('"100"', '=100'),
                      wrong.replace('a,b','a\nb'), wrong.replace("说明", "销售额（万元）")):
            self.assertNotEqual(set(self.check(draft).values()), {"passed"})
            self.assertIsNone(self.repair())

    def test_explicit_display_unit_and_bad_citation_not_repaired(self):
        spec = self.freeze(acceptance="金额统一用元")
        self.assertEqual(spec["unit"], "元")
        self.assertEqual(self.check("华东 120 万元 [sales.txt:L1]")["number"], "failed")
        self.assertIsNone(self.repair())
        self.assertEqual(self.check("华东 1200000 元\n引用 [sales.txt:L1]")["citation"], "failed")
        self.assertIsNone(self.repair())

    def test_absolute_period_across_year_boundary_with_mixed_units_and_rounding(self):
        (self.root/"source.csv").write_text(
            "地区,月份,销售额,单位\n华东,2026-01,130,万元\n华东,2025-12,1200000,元\n华东,2025-01,80,万元")
        self.freeze("从 source.csv 提取华东2026年1月销售额和环比同比")
        body = "华东本月销售额 130 万元，环比增长 8.3%，同比增长 62.5%"
        self.assertEqual(set(self.check(body).values()), {"passed"})
        self.assertEqual(self.check(body.replace("8.3", "8.2"))["mom"], "failed")

    def test_evidence_text_bound_to_file_and_source_versions(self):
        self.freeze()
        draft = "华东本月销售额 120 万元 [sales.txt:L1]"
        self.check(draft, staged=True)
        self.assertEqual(self.verifier.digest("sales.txt"), hashlib.sha256(SALES.encode()).hexdigest())
        self.assertEqual(self.verifier.digest("../sales.txt"), "")
        self.assertIsNone(self.verifier.evidence_text(self.spec, self.file))
        self.assertIsNone(self.verifier.evidence_text(self.spec, self.file, draft+" "))
        self.assertEqual(self.verifier.evidence_text(self.spec, self.file, draft), (draft, {"sales.txt": SALES}))
        self.check(draft)
        self.assertEqual(self.verifier.evidence_text(self.spec, self.file), (draft, {"sales.txt": SALES}))
        self.source.write_text("改变原文")
        self.assertIsNone(self.verifier.evidence_text(self.spec, self.file))

    def test_transfer_inventory_recomputes_same_warehouse_and_rejects_unit_conflict(self):
        base = "仓库,月份,结存量,单位\n东仓,本月,360,件\n东仓,上月,300,件\n西仓,上月,240,件\n"
        draft = "仓库,月份,结存量,单位,环比(%)\n东仓,本月,360,件,50.0\n"
        path = self.root/"inventory.csv"
        path.write_text(base)
        request = "从 inventory.csv 提取仓库「东仓」本月结存量和环比，主键为仓库和月份"
        self.freeze(request, "inventory-report.csv", "")
        self.assertEqual(self.check(draft)["mom"], "failed")
        corrected = draft.replace("50.0", "20.0")
        self.assertEqual(self.repair(), corrected)
        self.assertEqual(set(self.check(corrected).values()), {"passed"})
        for invalid in (base.replace("300,件", "300,吨"), base.replace("300,件", ",件"),
                        base.replace("300,件", "0,件"), base.replace("西仓", "东仓")):
            path.write_text(invalid)
            self.freeze(request, "inventory-report.csv", "")
            self.assertEqual(self.check(draft)["mom"], "unknown")
            self.assertIsNone(self.repair())

    def test_stale_or_ambiguous_repair_is_rejected_after_first_review(self):
        self.source.write_text(HISTORY)
        self.freeze(acceptance="金额、环比、同比")
        wrong = RATES.replace("20.0", "25.0")
        self.check(wrong)
        self.checks[0]["status"] = "unknown"
        self.assertIsNone(self.repair())
        self.check(wrong)
        self.source.write_text(HISTORY + " ")
        self.assertIsNone(self.repair())
        self.freeze(acceptance="金额、环比、同比")
        self.check(wrong.replace("120", "110"))
        self.assertIsNone(self.repair())

    def test_separate_lines_and_causal_analysis(self):
        self.source.write_text("华东本月销售额 120 万元。\n华东上月销售额 100 万元。\n"
                               "华东上年同月销售额 80 万元。\n促销日期：2026-01-03。")
        self.freeze(acceptance="金额、环比、同比、分析增长原因")
        result = self.check(RATES + "。促销导致增长。")
        self.assertEqual(result["mom"], "passed")
        self.assertEqual(result["yoy"], "passed")
        self.assertEqual(result["causality"], "unknown")
        self.assertIn("sales.txt:L2", next(c["detail"] for c in self.checks if c["key"] == "mom"))
        self.assertIn("sales.txt:L3", next(c["detail"] for c in self.checks if c["key"] == "yoy"))

    def test_more_than_one_entity_with_wrong_numeric_values_cannot_be_repaired(self):
        self.freeze("根据 sales.txt 分别列出华东和华南本月销售额，引用 sales.txt:L1")
        draft = "华东 100 万元，华南 120 万元 [sales.txt:L1]"
        self.assertEqual(self.check(draft)["number"], "failed")
        self.assertIsNone(self.repair())
        self.assertEqual(self.check("华东 120 万元 [sales.txt:L1]")["number"], "failed")
        self.assertIsNone(self.repair())

    def test_wrong_citation_to_another_region_on_another_line(self):
        self.source.write_text(SALES.replace("，", "\n"))
        self.freeze("根据 sales.txt 核对华东本月销售额，引用原文")
        self.assertEqual(self.check("华东 120 万元 [sales.txt:L2]")["citation"], "failed")
        self.assertIsNone(self.repair())

    def test_negative_change_direction_and_half_up(self):
        self.source.write_text("华东本月销售额 799 万元，上月 800 万元。")
        self.freeze(acceptance="金额和环比")
        draft = "华东 799 万元，环比下降 0.1% [sales.txt:L1]"
        self.assertEqual(set(self.check(draft).values()), {"passed"})
        self.assertEqual(self.check(draft.replace("下降", "增长"))["mom"], "failed")
        self.assertIsNone(self.repair())
        self.source.write_text("华东本月销售额 7996 万元，上月 8000 万元。")
        self.freeze(acceptance="金额和环比")
        self.assertEqual(set(self.check(draft.replace("799", "7996")).values()), {"passed"})

    def test_no_assumed_period_and_no_omission_of_requested_comparison_period(self):
        self.source.write_text(HISTORY)
        self.freeze("根据 sales.txt 提取华东本月和上月销售额")
        self.assertNotEqual(set(self.check("华东本月销售额 120 万元").values()), {"passed"})
        self.assertEqual(set(self.check("华东本月销售额 120 万元，上月销售额 100 万元").values()), {"passed"})
        self.freeze("根据 sales.txt 提取华东上月销售额和环比")
        self.assertNotEqual(set(self.check("华东本月销售额 120 万元，环比增长 20%").values()), {"passed"})
        self.source.write_text("华东销售额 120 万元。")
        self.freeze("根据 sales.txt 核对华东2026年2月销售额")
        self.assertEqual(self.check("华东 110 万元")["number"], "unknown")
        self.assertIsNone(self.repair())

    def test_mixed_currencies_never_share_a_baseline(self):
        (self.root/"sales.csv").write_text("地区,月份,销售额（万元）,币种\n华东,本月,120,USD\n华东,上月,100,CNY")
        self.freeze("根据 sales.csv 核对华东本月销售额和环比")
        self.assertEqual(self.check("华东本月销售额 120 万元，环比增长 20%")["mom"], "unknown")
        self.assertIsNone(self.repair())

    def test_unrequested_unverified_claims_and_citations_stop_repair(self):
        self.freeze("根据 sales.txt 写华东本月销售额")
        for extra in (" [sales.txt:L99]", " [sales.txt:L1][sales.txt:L99]", "。同比下降一半。", "。促销提升了销量。"):
            with self.subTest(extra=extra):
                self.assertNotEqual(set(self.check("华东 120 万元"+extra).values()), {"passed"})
                self.check("华东 100 万元"+extra)
                self.assertIsNone(self.repair())

    def test_claim_level_citations_direction_and_metric_cannot_be_patched_around(self):
        self.source.write_text(SALES.replace("，", "\n"))
        self.freeze("根据 sales.txt 写华东和华南本月销售额，引用原文")
        wrong = "华东 110 万元 [sales.txt:L2]，华南 100 万元 [sales.txt:L1]"
        self.assertEqual(self.check(wrong)["citation"], "failed")
        self.assertIsNone(self.repair())
        self.freeze("根据 sales.txt 写华东本月销售额，所有金额必须换算为元")
        self.assertEqual(self.spec["unit"], "元")
        self.assertEqual(self.check("华东 120 万元")["number"], "failed")
        self.freeze("根据 sales.txt 写华东本月销售额")
        self.assertEqual(self.check("华东本月销售额增长率 100 万元")["number"], "unknown")
        self.assertIsNone(self.repair())
        self.source.write_text("华东本月销售额 120 万元，上月销售额 120.01 万元。")
        self.freeze("根据 sales.txt 核对华东本月销售额和环比")
        self.assertEqual(self.check("华东 120 万元，环比增长 0%")["mom"], "failed")
        self.assertIsNone(self.repair())

    def test_compound_requirements_and_disclaimer_do_not_allow_unproven_claims(self):
        self.freeze("根据 sales.txt 提取华东本月销售额和利润")
        self.assertEqual(self.check("华东 120 万元")["review"], "unknown")
        self.freeze("根据 sales.txt 提取华东本月销售额")
        self.assertEqual(self.check("华东 100 万元。无法判断前景，但增长是促销带来的。")["causality"], "unknown")
        self.assertIsNone(self.repair())

    def test_per_row_evidence_retained_on_mixed_results(self):
        table = "地区,月份,销售额（元）\n华东,本月,1\n华南,本月,2\n华北,本月,3\n华西,本月,4\n"
        (self.root/"s.csv").write_text(table)
        self.freeze("根据 s.csv 核对各地区本月销售额", "report.csv")
        draft = table.replace("本月,4", "本月,5")
        self.assertEqual(self.check(draft)["number"], "failed")
        locations = next(c["locations"] for c in self.checks if c["key"] == "number")
        self.assertEqual([c["status"] for c in locations], ["passed"]*3 + ["failed"])
        self.assertEqual(locations[3]["source"], "s.csv:L5")
        self.assertEqual(self.repair(), table)

    def test_secondary_requirements_and_false_attribution(self):
        self.source.write_text(HISTORY)
        for extra in ("和订单量", "和回款额", "及上月销售额"):
            self.freeze("根据 sales.txt 写华东本月销售额"+extra)
            self.assertNotEqual(set(self.check("华东 120 万元").values()), {"passed"})
        for extra in ("增长归功于促销", "无法判断总量但增长由促销带来"):
            self.freeze("根据 sales.txt 写华东本月销售额")
            self.assertEqual(self.check("华东 110 万元。"+extra)["causality"], "unknown")
            self.assertIsNone(self.repair())
