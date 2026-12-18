from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.contracts import VerifiedFile
from test_acceptance_checks import workbook


class DocumentReview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.verifier = AcceptanceVerifier(self.root, enhanced=True)

    def check(self, spec, text):
        return {c["key"]: c for c in self.verifier.verify_text(spec, text)}

    def test_technical_claims_need_same_line_source_symbol_route_and_test(self):
        source = self.root / "api.py"
        source.write_text('VERSION = "2.1"\n@app.get("/v2/users")\ndef lookup(user_id: int): pass\n'
                          'def test_lookup(): pass\n')
        spec = self.verifier.freeze("根据 api.py 写技术文档，核对接口路径、版本、参数、代码符号和对应测试", "doc.md", "", "")
        doc = ("版本 2.1 [api.py:L1]\n接口 GET /v2/users [api.py:L2]\n"
               "参数 user_id，符号 lookup [api.py:L3]\n测试 test_lookup [api.py:L4]")
        self.assertEqual(set(c["status"] for c in self.check(spec, doc).values()), {"passed"})
        for wrong, key in ((doc.replace("2.1", "1.0"), "version"), (doc.replace("GET", "POST"), "endpoint"),
                           (doc.replace("user_id", "name"), "parameter"), (doc.replace("符号 lookup", "符号 search"), "symbol"),
                           (doc.replace("L4", "L3"), "test"), (doc.split("\n测试")[0], "test")):
            with self.subTest(key=key):
                self.assertNotEqual(self.check(spec, wrong)[key]["status"], "passed")
        self.assertEqual(self.check(spec, doc + "\n兼容所有旧版本 [api.py:L1]")["assertions"]["status"], "unknown")
        source.write_text(source.read_text().replace("2.1", "2.2"))
        self.assertEqual(self.check(spec, doc)["version"]["status"], "unknown")

    def test_research_preserves_limitations_and_detects_extra_claims(self):
        paper = "样本 80 人，条件 仅限华东，指标 转化率 20%，局限 单中心。"
        (self.root / "paper.txt").write_text(paper + "\n样本 20 人。")
        spec = self.verifier.freeze("根据 paper.txt 写研究报告，包含样本、实验条件、指标、局限", "research.md", "", "")
        doc = paper + " [paper.txt:L1]"
        self.assertEqual(set(c["status"] for c in self.check(spec, doc).values()), {"passed"})
        wrong = doc.replace("，局限 单中心", "") + "\n全国所有人均有效 [paper.txt:L1]"
        checks = self.check(spec, wrong)
        self.assertEqual(checks["limitations"]["status"], "failed")
        self.assertEqual(checks["assertions"]["status"], "unknown")
        for bad in (doc.replace("80", "20"), doc.replace("L1", "L2"), doc.replace("仅限华东", "所有地区"),
                    doc + "\n作者认为样本充足", doc + "\n转化率 30% [paper.txt:L1]"):
            self.assertNotEqual({c["status"] for c in self.check(spec, bad).values()}, {"passed"})

    def test_version_requires_a_declaration_belonging_to_the_same_implementation(self):
        instruction = "根据 api.py 和 other.py 写技术文档，核对接口路径、版本、参数、代码符号和对应测试"
        (self.root / "other.py").write_text('__version__ = "9"\n')
        source = self.root / "api.py"
        body = ('@app.get("/v2/users")\ndef lookup(user_id: int): pass\n'
                'def test_lookup(): pass\nMAX_RETRIES = 9\n')
        handlers = ("\n接口 GET /v2/users [api.py:L2]\n参数 user_id，符号 lookup [api.py:L3]\n"
                    "测试 test_lookup [api.py:L4]")
        for declaration in ('VERSION = "2.1"', "__version__ = '2.1'", 'API_VERSION: str = "2.1"'):
            source.write_text(declaration + "\n" + body)
            spec = self.verifier.freeze(instruction, "doc.md", "", "")
            self.assertEqual({c["status"] for c in self.check(spec, "版本 2.1 [api.py:L1]" + handlers).values()},
                             {"passed"})
            for wrong in ("版本 9 [api.py:L5]", "版本 9 [other.py:L1]"):
                with self.subTest(declaration=declaration, wrong=wrong):
                    checks = self.check(spec, wrong + handlers)
                    self.assertNotEqual(checks["version"]["status"], "passed")
                    self.assertEqual(checks["assertions"]["status"], "unknown")
        source.write_text('VERSION = "2.1"\n' + body + 'VERSION = "9"\n')
        spec = self.verifier.freeze(instruction, "doc.md", "", "")
        self.assertEqual(self.check(spec, "版本 2.1 [api.py:L1]" + handlers)["version"]["status"], "unknown")

    def test_version_labels_bind_the_value_in_a_text_source(self):
        (self.root / "api.txt").write_text("版本号：v2.1\n错误重试次数 9\n")
        spec = self.verifier.freeze("根据 api.txt 写技术文档，核对版本", "api.md", "", "")
        self.assertEqual(self.check(spec, "版本 2.1 [api.txt:L1]")["version"]["status"], "passed")
        self.assertNotEqual(self.check(spec, "版本 9 [api.txt:L2]")["version"]["status"], "passed")

    def test_unsupported_causality_generates_review_only_proposal_even_when_yoy_omitted(self):
        (self.root / "sales.txt").write_text("华东本月销售额 120 万元，上月 100 万元，上年同月 80 万元。")
        spec = self.verifier.freeze("根据 sales.txt 写华东本月销售额，引用 sales.txt:L1", "report.md", "", "环比和同比")
        text = "华东本月销售额 120 万元，环比增长 20.0%，主要由促销带动 [sales.txt:L1]"
        checks = self.check(spec, text)
        self.assertEqual(checks["yoy"]["status"], "failed")
        self.assertEqual(checks["causality"]["status"], "unknown")
        proposal = checks["causality"]["proposal"]
        self.assertTrue(proposal["review_required"])
        self.assertIn("促销", proposal["original"])
        self.assertIn("待核实", proposal["suggestion"])
        self.assertIn("[sales.txt:L1]", proposal["suggestion"])

    def test_separate_experiment_metrics_cannot_be_combined_with_other_sample_conditions(self):
        (self.root / "paper.txt").write_text(
            "样本 80 人，条件 仅限华东，指标 转化率 20%，局限 单中心。\n"
            "样本 20 人，条件 仅限华南，指标 转化率 95%，局限 单中心。")
        spec = self.verifier.freeze("根据 paper.txt 写研究报告，含样本、实验条件、指标、局限", "paper.md", "", "")
        mixed = ("样本 80 人，条件 仅限华东，局限 单中心 [paper.txt:L1]\n"
                 "指标 转化率 95% [paper.txt:L2]")
        checks = self.check(spec, mixed)
        self.assertEqual(checks["assertions"]["status"], "unknown")
        self.assertEqual(checks["indicator"]["status"], "unknown")
        single = mixed.replace("95%", "20%").replace("L2", "L1")
        self.assertEqual({c["status"] for c in self.check(spec, single).values()}, {"passed"})

    def test_endpoint_parameter_symbol_and_test_must_belong_to_one_handler(self):
        (self.root / "api.py").write_text(
            'VERSION = "2.1"\n@app.get("/v2/users")\ndef lookup(user_id): pass\n'
            'def remove(item): pass\ndef test_unrelated(): pass\ndef test_lookup(): pass\n')
        spec = self.verifier.freeze("根据 api.py 写技术文档，核对接口路径、版本、参数、代码符号和对应测试", "doc.md", "", "")
        header = "版本 2.1 [api.py:L1]\n接口 GET /v2/users [api.py:L2]\n"
        correct = "参数 user_id，符号 lookup [api.py:L3]\n测试 test_lookup [api.py:L6]"
        for draft in ("参数 item，符号 remove [api.py:L4]\n测试 test_unrelated [api.py:L5]",
                      "参数 item [api.py:L4]\n符号 lookup [api.py:L3]\n测试 test_lookup [api.py:L6]",
                      "参数 user_id，符号 lookup [api.py:L3]\n测试 test_unrelated [api.py:L5]"):
            with self.subTest(draft=draft):
                self.assertEqual(self.check(spec, header + draft)["assertions"]["status"], "unknown")
        self.assertEqual({c["status"] for c in self.check(spec, header + correct).values()}, {"passed"})

    def test_one_source_line_can_contain_two_distinct_experiments(self):
        east = "样本 80 人，条件 仅限华东，指标 转化率 20%，局限 单中心"
        south = "样本 20 人，条件 仅限华南，指标 转化率 95%，局限 单中心"
        for separator in ("。 ", "；", "，"):
            with self.subTest(separator=separator):
                (self.root / "paper.txt").write_text(east + separator + south + "。")
                spec = self.verifier.freeze("根据 paper.txt 写研究报告，含样本、实验条件、指标、局限", "paper.md", "", "")
                doc = east + " [paper.txt:L1]"
                checks = self.check(spec, doc.replace("20%", "95%"))
                self.assertEqual(checks["assertions"]["status"], "unknown")
                self.assertEqual(checks["indicator"]["status"], "unknown")
                self.assertEqual({c["status"] for c in self.check(spec, doc).values()}, {"passed"})

    def sheet_checks(self, data, acceptance="公式 B4=SUM(B2:B3)，合计 30", instruction=""):
        spec = self.verifier.freeze(instruction + "工作表「明细」，主键「编号」", "out.xlsx", "", acceptance)
        path = self.root / "out.xlsx"
        path.write_bytes(data)
        file = VerifiedFile("out.xlsx", sha256(data).hexdigest(), ())
        checks = self.verifier.verify(spec, file)
        self.assertIsNone(self.verifier.repair(spec, file, checks))
        self.assertEqual(path.read_bytes(), data)
        return {c["key"]: c for c in checks}

    def test_excel_keyed_csv_differences_and_formula_dependencies_are_read_only(self):
        (self.root / "items.csv").write_text("编号,值\n2,25\n1,10\n")
        checks = self.sheet_checks(workbook(), instruction="根据 items.csv 逐项核对，")
        self.assertEqual(checks["cells"]["status"], "failed")
        self.assertEqual(checks["cells"]["differences"], [
            dict(sheet="明细", cell="B3", old="20", value="25", source="items.csv:L2", affected=["B4"])
        ])
        (self.root / "items.csv").write_text("编号,值\n2,20\n1,10\n")
        self.assertEqual({c["status"] for c in self.sheet_checks(workbook(), instruction="根据 items.csv 核对，").values()},
                         {"passed"})
        self.assertEqual(self.sheet_checks(workbook(duplicated=True))["primary_key"]["rows"], [2, 3])
        diff = self.sheet_checks(workbook(formula="SUM(B2:B2)"))["formula"]["differences"][0]
        self.assertEqual((diff["cell"], diff["old"], diff["value"]), ("B4", "SUM(B2:B2)", "SUM(B2:B3)"))

    def test_excel_macros_external_links_merged_or_unsupported_formulas_are_unknown(self):
        for kind in ("macro", "external", "merged", "untrusted"):
            output = BytesIO()
            with ZipFile(BytesIO(workbook())) as src, ZipFile(output, "w") as dst:
                for name in src.namelist():
                    content = src.read(name)
                    if kind == "merged":
                        content = content.replace(b"</worksheet>", b"<mergeCells/></worksheet>")
                    if kind == "untrusted":
                        content = content.replace(b"SUM(B2:B3)", b"OTHER(B2:B3)")
                    dst.writestr(name, content)
                if kind == "macro":
                    dst.writestr("xl/vbaProject.bin", "mock")
                if kind == "external":
                    dst.writestr("xl/externalLinks/externalLink1.xml", "mock")
            self.assertEqual(self.sheet_checks(output.getvalue(), "")["workbook"]["status"], "unknown")

    def test_excel_total_must_cover_each_source_row_without_an_explicit_formula_rule(self):
        (self.root / "items.csv").write_text("编号,值\n2,20\n1,10\n")
        instruction = "根据 items.csv 逐项核对，"
        for formula in ("SUM(B2:B2)", "SUM(B3:B3)", "SUM(A2:A3)"):
            with self.subTest(formula=formula):
                checks = self.sheet_checks(workbook(formula=formula), "", instruction)
                self.assertEqual(checks["workbook"]["status"], "unknown")
                self.assertIn("B4", checks["workbook"]["detail"])
        self.assertEqual({c["status"] for c in self.sheet_checks(workbook(), "", instruction).values()}, {"passed"})
