"""Independent acceptance uses frozen inputs and current bytes, never agent prose."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.contracts import OrganResult, VerifiedFile


CARD = "从 input2.txt 生成两行卡片，第一行写「蓝杉简讯」，第二行只写活动日期。"
CORRECT = "蓝杉简讯\n2026-12-18"
WRONG = "蓝杉简讯\n2026-12-17"


def workbook(*, duplicated=False, formula="SUM(B2:B3)", malicious=False):
    """Small OOXML fixture. The cached sum is deliberately stale."""
    content = io.BytesIO()
    with ZipFile(content, "w") as archive:
        archive.writestr("xl/workbook.xml", '<workbook xmlns:r="rel"><sheets>'
                         '<sheet name="明细" r:id="rId1"/></sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships>'
                         '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        archive.writestr("xl/sharedStrings.xml", '<sst><si><t>编号</t></si></sst>')
        prefix = '<!DOCTYPE doc [<!ENTITY data "unsafe">]>' if malicious else ""
        archive.writestr("xl/worksheets/sheet1.xml", prefix + f"""<worksheet><sheetData>
          <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>值</t></is></c></row>
          <row r="2"><c r="A2"><v>1</v></c><c r="B2"><v>10</v></c></row>
          <row r="3"><c r="A3"><v>{1 if duplicated else 2}</v></c><c r="B3"><v>20</v></c></row>
          <row r="4"><c r="A4" t="inlineStr"><is><t>共计</t></is></c>
            <c r="B4"><f>{formula}</f><v>9999</v></c></row>
        </sheetData></worksheet>""")
    return content.getvalue()


class AcceptanceChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.verifier = AcceptanceVerifier(self.root)
        self.source = self.root / "input2.txt"
        self.source.write_text("内部标记不应入库\n活动日期：2026-12-18")

    def write(self, value, name="card.md"):
        data = value.encode() if isinstance(value, str) else value
        (self.root / name).write_bytes(data)
        return VerifiedFile(name, hashlib.sha256(data).hexdigest(),
                            tuple(value.splitlines()[:2]) if isinstance(value, str) else ())

    def card(self, instruction=CARD):
        return self.verifier.freeze(instruction, "card.md", "蓝杉简讯", "两行，日期与原文一致")

    def states(self, spec, file=None, result=None):
        checks = self.verifier.verify(spec, file, result)
        self.assertEqual([c["key"] for c in checks], spec["required"])
        self.assertTrue(all(c["detail"] for c in checks))
        self.assertEqual(len(checks), len(set(spec["required"])))
        return {c["key"]: c["status"] for c in checks}

    def test_inconclusive_event_dates_never_become_repairs(self):
        for body in ("活动日期待定。报名截止：2026-12-18", "活动已取消。原定日期：2026-12-18",
                     "活动日期：2026-12-18 或 12/19", "报名截止：2026-12-18", "活动日期：2026-12-18，待定"):
            with self.subTest(body=body):
                self.source.write_text(body)
                self.assertEqual(self.states(self.card(), self.write(CORRECT))["date"], "unknown")

    def test_number_comparison_preserves_units_and_grouping(self):
        from human_agent.core.acceptance import compile_requirements, evaluate
        spec = compile_requirements("读取 input2.txt 核对金额和数字", "report.md", "", "")
        for source, output in (("金额 30 万", "金额 30 亿元"), ("数字 1,000", "数字 1")):
            checks = evaluate(spec, path=(True, ""), text=output, sources={"input2.txt": source})
            self.assertFalse(any(c["key"] == "number" and c["status"] == "passed" for c in checks))

    def test_wrong_date_only_suggests_second_line_and_never_writes(self):
        spec = json.loads(json.dumps(self.card()))
        file = self.write(WRONG + "\r\n")
        checks = self.verifier.verify(spec, file)
        self.assertEqual(self.states(spec, file), {
            "path": "passed", "title": "passed", "structure": "passed", "date": "failed"})
        self.assertNotIn("内部标记", json.dumps([spec, checks], ensure_ascii=False))
        self.assertEqual(spec["sources"][0]["digest"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        proposal = self.verifier.repair(spec, file, checks)
        self.assertEqual(proposal, CORRECT + "\r\n")
        self.assertEqual((self.root / "card.md").read_bytes(), (WRONG + "\r\n").encode())
        self.assertTrue(all(c["status"] == "passed" for c in self.verifier.verify_text(spec, proposal)))
        self.assertEqual(set(self.states(spec, self.write(proposal)).values()), {"passed"})

    def test_readback_prefix_cannot_hide_extra_lines_or_spaces(self):
        spec = self.card()
        for value, key in [(CORRECT + "\n\n", "structure"), (CORRECT + "\nextra", "structure"),
                           ("# " + CORRECT, "title"), (CORRECT + " ", "date")]:
            with self.subTest(value=value):
                file = self.write(value)
                self.assertEqual(self.states(spec, file)[key], "failed")
                if key == "structure":
                    self.assertIsNone(self.verifier.repair(spec, file, self.verifier.verify(spec, file)))

    def test_missing_invalid_duplicate_different_and_stale_source_are_unknown(self):
        for source in ("", "2026-02-30", "2026-12-18，2026-12-19", "2026-12-18，2026-12-18",
                       "报名日期：2026-12-18"):
            with self.subTest(source=source):
                self.source.write_text(source)
                spec, file = self.card(), self.write(WRONG)
                self.assertEqual(self.states(spec, file)["date"], "unknown")
                self.assertIsNone(self.verifier.repair(spec, file, self.verifier.verify(spec, file)))
        self.source.unlink()
        missing = self.card()
        self.source.write_text("2026-12-18")
        self.assertEqual(self.states(missing, file)["date"], "unknown")
        fresh = self.card()
        stale_checks = self.verifier.verify(fresh, file)
        self.source.write_text("改过的活动记录 2026-12-18")
        self.assertEqual(self.states(fresh, file)["date"], "unknown")
        self.assertIsNone(self.verifier.repair(fresh, file, stale_checks))

    def test_version_and_path_of_authorized_output_must_match(self):
        spec, file = self.card(), self.write(WRONG)
        stale = self.verifier.verify(spec, file)
        self.write("人工改过")
        self.assertEqual(set(self.states(spec, file).values()), {"unknown"})
        self.assertIsNone(self.verifier.repair(spec, file, stale))
        self.assertEqual(self.states(spec, self.write(CORRECT, "other.md"))["path"], "failed")
        self.assertEqual(set(self.states(spec).values()), {"unknown"})

    def test_source_boundary_and_multiple_candidates(self):
        (self.root / "link.txt").symlink_to(self.source)
        (self.root / "other.txt").write_text("2026-12-17")
        for reference in ("../input2.txt", "/input2.txt", "https://remote/input2.txt",
                          "link.txt", "input2.txt 和 other.txt", "input2.txt 和 missing.txt"):
            spec = self.card(CARD.replace("input2.txt", reference))
            with self.subTest(reference=reference):
                self.assertEqual(self.states(spec, self.write(CORRECT))["date"], "unknown")
        self.verifier = AcceptanceVerifier(self.root, protected_paths=[self.source])
        self.assertEqual(self.states(self.card(), self.write(CORRECT))["date"], "unknown")

    def test_date_only_change_overrides_previous_format_and_no_body_read_as_source(self):
        spec = self.verifier.freeze("从 input2.txt 只给日期，不要标题", "card.md", "", "仅日期一行")
        self.assertEqual(set(self.states(spec, self.write("2026-12-18")).values()), {"passed"})
        self.assertEqual(self.states(spec, self.write(CORRECT))["structure"], "failed")
        spec = self.verifier.freeze("不要读取 input2.txt，只给日期", "card.md", "", "日期一行")
        self.assertFalse(spec["sources"])
        self.assertEqual(self.states(spec, self.write("2026-12-18"))["date"], "unknown")

    def test_document_sections_cited_line_and_exact_numeric_values(self):
        self.source.write_text("预算 300 万\n日期 2026-12-18，预算 30 万")
        spec = self.verifier.freeze("根据 input2.txt 编写报告，包含章节「结论」，引用 input2.txt:2",
                                    "report.md", "", "日期和数字可回指原文")
        doc = "## 结论\n日期 2026-12-18，预算 30 万 [input2.txt:2]"
        self.assertEqual(set(self.states(spec, self.write(doc, "report.md")).values()), {"passed"})
        for text, key in ((doc.replace("30", "300"), "number"), (doc.replace(":2", ":1"), "citation"),
                          (doc.replace("## ", ""), "section"), (doc.replace("18", "17"), "date")):
            with self.subTest(key=key):
                self.assertEqual(self.states(spec, self.write(text, "report.md"))[key], "failed")

    def test_spreadsheet_checks_raw_formula_unique_key_and_recomputed_sum(self):
        spec = self.verifier.freeze("工作表「明细」，数据行数 3，主键「编号」", "items.xlsx", "",
                                    "公式 B4=SUM(B2:B3)，合计 30")
        self.assertEqual(set(self.states(spec, self.write(workbook(), "items.xlsx")).values()), {"passed"})
        for kwargs, key in (({"duplicated": True}, "primary_key"), ({"formula": "SUM(B2:B2)"}, "formula")):
            self.assertEqual(self.states(spec, self.write(workbook(**kwargs), "items.xlsx"))[key], "failed")
        for invalid in (b"not a workbook", workbook(malicious=True)):
            self.assertEqual(self.states(spec, self.write(invalid, "items.xlsx"))["formula"], "unknown")

    def test_csv_no_formula_execution(self):
        spec = self.verifier.freeze("数据行数 2，主键「编号」", "items.csv", "", "公式 B3=SUM(B2:B2)")
        states = self.states(spec, self.write("编号,值\n1,10\n2,=SUM(B2:B2)", "items.csv"))
        self.assertEqual(states["primary_key"], "passed")
        self.assertEqual(states["formula"], "unknown")

    def test_code_results_require_version_scope_and_real_test_exit(self):
        spec = self.verifier.freeze("只修改 app.py，运行测试", "", "", "测试通过")
        result = OrganResult("t", "cli", True, "自称通过")
        self.assertEqual(set(self.states(spec, result=result).values()), {"unknown"})
        result.commit_sha, result.changed_files = "a" * 40, ["app.py"]
        result.verification_passed, result.verification_exit_code = True, 0
        self.assertEqual(set(self.states(spec, result=result).values()), {"passed"})
        result.changed_files.append("secret.py")
        result.verification_exit_code = 1
        states = self.states(spec, result=result)
        self.assertEqual(states["scope"], "failed")
        self.assertEqual(states["tests"], "failed")

    def test_short_phrase_receipt_and_subjective_requirements(self):
        spec = self.verifier.freeze("写 a.md", "a.md", "蓝杉", "首份记录含蓝杉")
        file = VerifiedFile("a.md", "abc", ("蓝杉材料",))
        self.assertEqual(set(self.states(spec, file).values()), {"passed"})
        spec = self.verifier.freeze("写 a.md", "a.md", "蓝杉", "论点充分，文字流畅")
        self.assertIn("unknown", self.states(spec, file).values())

    def test_staged_draft_must_match_writer_digest_and_current_source(self):
        spec = self.card()
        draft = WRONG.replace("\n", "\r\n")
        file = VerifiedFile("card.md", hashlib.sha256(draft.encode()).hexdigest(), tuple(draft.splitlines()))
        checks = self.verifier.verify_text(spec, draft)
        self.assertEqual(self.verifier.repair(spec, file, checks, staged_text=draft), CORRECT.replace("\n", "\r\n"))
        self.assertFalse((self.root / "card.md").exists())
        self.assertIsNone(self.verifier.repair(spec, file, checks, staged_text=WRONG))
        self.source.write_text("2026-12-20")
        self.assertIsNone(self.verifier.repair(spec, file, checks, staged_text=draft))

    def test_missing_required_source_line_is_not_evidence_of_agent_error(self):
        self.source.write_text("合同第一页")
        spec = self.verifier.freeze("根据 input2.txt 写合同，引用 input2.txt:2", "contract.md", "", "核对日期")
        file = self.write("2026-12-18 [input2.txt:2]", "contract.md")
        self.assertEqual(self.states(spec, file)["citation"], "unknown")

    def test_citations_are_scoped_to_each_claim_and_forbid_mixed_sources(self):
        self.source.write_text("实际 300 人\n实际 30 人")
        spec = self.verifier.freeze("根据 input2.txt，引用 input2.txt:2", "report.md", "", "核对数字")
        for output in ("300 人 [input2.txt:2]\n30 人 [input2.txt:1]",
                       "30 人\n附注 [input2.txt:2]"):
            with self.subTest(output=output):
                states = self.states(spec, self.write(output, "report.md"))
                self.assertNotEqual(states["number"], "passed")

    def test_compact_source_references_and_plain_mandatory_lines(self):
        for reference in ("从input2.txt", "按 input2.txt", "使用 input2.txt", "以 input2.txt 为准"):
            with self.subTest(reference=reference):
                spec = self.card(CARD.replace("从 input2.txt", reference))
                self.assertEqual([s["path"] for s in spec["sources"]], ["input2.txt"])
                self.assertEqual(set(self.states(spec, self.write(CORRECT)).values()), {"passed"})

    def test_unrecognized_or_conflicting_criteria_do_not_authorize_repair(self):
        for acceptance in ("两行，日期与原文一致。标题和日期正确", "请人工确认风格", "第二行写日期，首行写日期"):
            with self.subTest(acceptance=acceptance):
                spec = self.verifier.freeze(CARD, "card.md", "蓝杉简讯", acceptance)
                file = self.write(WRONG)
                checks = self.verifier.verify(spec, file)
                if "标题和日期正确" in acceptance:
                    self.assertEqual(self.verifier.repair(spec, file, checks), CORRECT)
                else:
                    self.assertIsNone(self.verifier.repair(spec, file, checks))

    def test_short_phrase_receipt_also_detects_later_edits(self):
        spec = self.verifier.freeze("写 a.md", "a.md", "蓝杉", "首份记录含蓝杉")
        file = self.write("蓝杉", "a.md")
        self.write("改动", "a.md")
        self.assertEqual(set(self.states(spec, file).values()), {"unknown"})

    def test_example_filename_is_not_an_input_or_permission_to_read(self):
        for phrase in ("标题使用「input2.txt」", "仅用作示例 input2.txt", "输出文件 input2.txt"):
            spec = self.verifier.freeze(f"{phrase}，第二行只写日期", "card.md", "", "共两行")
            self.assertFalse(spec["sources"], phrase)
        spec = self.verifier.freeze("读取 input2.txt 生成卡片，标题使用「other.txt」，第二行只写日期",
                                    "card.md", "", "共两行")
        self.assertEqual([s["path"] for s in spec["sources"]], ["input2.txt"])

    def test_iso_date_constraint_never_preserves_wrong_source_format(self):
        self.source.write_text("活动日期：2026/12/18")
        spec = self.verifier.freeze(CARD, "card.md", "", "日期格式为 YYYY-MM-DD")
        file = self.write("蓝杉简讯\n2026/12/18")
        self.assertNotEqual(self.states(spec, file)["date"], "passed")
        self.assertIsNone(self.verifier.repair(spec, file, self.verifier.verify(spec, file)))

    def test_full_date_plus_short_alternative_cannot_pass_as_unique(self):
        self.source.write_text("活动日期：2026-12-18 或 12 月 19 日")
        spec = self.card()
        self.assertEqual(self.states(spec, self.write(CORRECT))["date"], "unknown")

    def test_success_prose_and_old_verification_must_not_mask_execution_failure(self):
        spec = self.verifier.freeze("只修改 app.py，运行测试", "", "", "测试通过")
        for change in ({"exit_code": 1}, {"approval_denied": True}, {"spinal_violation": True}):
            result = OrganResult("t", "cli", True, "完成", commit_sha="a" * 40, changed_files=["app.py"],
                                 verification_exit_code=0, verification_passed=True, **change)
            self.assertNotEqual(set(self.states(spec, result=result).values()), {"passed"})

    def test_sheet_text_numerals_must_not_be_mistaken_for_numeric_cells(self):
        spec = self.verifier.freeze("工作表「明细」", "items.xlsx", "", "公式 B4=SUM(B2:B3)，合计 30")
        altered = io.BytesIO()
        with ZipFile(io.BytesIO(workbook())) as source, ZipFile(altered, "w") as dest:
            for name in source.namelist():
                data = source.read(name).replace(b'<c r="B2"><v>10</v></c>',
                                                 b'<c r="B2" t="inlineStr"><is><t>10</t></is></c>')
                dest.writestr(name, data)
        self.assertEqual(self.states(spec, self.write(altered.getvalue(), "items.xlsx"))["total"], "unknown")

    def test_title_repair_needs_an_explicit_literal_not_a_contains_hint(self):
        for phrase in ("第一行需包含「蓝杉简讯」", "首行使用指定标题", "标题沿用之前的偏好"):
            spec = self.card(CARD.replace("第一行写「蓝杉简讯」", phrase))
            file = self.write("原有标题\n2026-12-18")
            self.assertIsNone(self.verifier.repair(spec, file, self.verifier.verify(spec, file)), phrase)
        spec = self.card(CARD.replace("第一行写", "第一行写入"))
        self.assertEqual(set(self.states(spec, self.write(CORRECT)).values()), {"passed"})
