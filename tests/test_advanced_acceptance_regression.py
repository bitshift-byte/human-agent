"""The code specialist's narrative and a green exit code cannot prove a regression fix."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.contracts import OrganResult
from human_agent.core.acceptance import compile_requirements


class Regression(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.verifier = AcceptanceVerifier(Path(tmp.name), enhanced=True)
        self.spec = self.verifier.freeze("只修改 app.py，修复环比缺陷，运行测试", "", "", "")
        base, candidate = "a" * 40, "b" * 40
        run = dict(snapshot=candidate, command="python -m unittest test_target", count=1, skipped=0,
                   exit_code=0, assertion="test_target.test_rate", duration_ms=50, process_exit_code=0, failures=[])
        before = dict(run, snapshot=base, exit_code=1, failures=[0])
        self.data = dict(base=base, candidate=candidate, changed_files=["app.py"], isolated=True,
                         network_disabled=True, grading_unchanged=True, dependencies_unchanged=True,
                         image="sha256:" + "a" * 64, before=[before, before.copy()], after=run,
                         regression=dict(run, command="test suite", assertion="test_suite", count=8),
                         hidden=dict(run, command="test hidden", assertion="test_zero", count=3))

        class Receipt(OrganResult):
            pass

        self.result = Receipt("t", "cli", True, "声称通过", commit_sha=candidate, changed_files=["app.py"],
                              verification_passed=True, verification_exit_code=0, structured_findings="all passed")

    def grades(self):
        return {c["key"]: c["status"] for c in self.verifier.verify(self.spec, None, self.result)}

    def test_green_exit_code_only_cannot_prove_fix(self):
        self.assertIn("regression", self.spec["required"])
        self.assertEqual(self.grades()["regression"], "unknown")
        self.result.regression_readback = lambda: self.data
        self.assertEqual(set(self.grades().values()), {"passed"})
        self.result.regression_readback = lambda: 1 / 0
        self.assertEqual(self.grades()["regression"], "unknown")

    def test_direct_repair_request_requires_regression_without_test_keywords(self):
        for prompt, path in (("修复 number.py 计算错误", "number.py"), ("请修正「src/number.py」环比缺陷", "src/number.py"),
                             ("Fix number.py calculation bug", "number.py")):
            with self.subTest(prompt=prompt):
                self.spec = self.verifier.freeze(prompt, "", "", "")
                self.assertEqual(self.spec["kind"], "code")
                self.assertEqual(self.spec["scope"], [path])
                self.assertTrue(self.spec["regression_required"])
                self.assertEqual(self.grades()["regression"], "unknown")
        self.assertEqual(compile_requirements("修复 number.py 计算错误", "", "", "")["kind"], "review")
        self.assertNotEqual(self.verifier.freeze("修复报告中的错误", "report.md", "", "")["kind"], "code")

    def test_ambiguous_missing_or_forbidden_scope_never_grants_code_access(self):
        self.result.regression_readback = lambda: self.data
        for prompt in ("修复环比计算错误", "修复 app.py 和 number.py 的错误", "不要修复 app.py 的错误",
                       "分析 app.py 的错误", "修复 ../app.py 错误", "修复 /app.py 错误",
                       "修复 src/../app.py 错误", "不要修改 app.py，只修改 app.py，修复计算错误",
                       "修复计算错误，例如修复 app.py", "修复 app.py.txt 错误", "修复 app.py 或其他文件",
                       "修复 app.py 和 data.txt 计算错误", "修复 app.py 以及相关文件"):
            with self.subTest(prompt=prompt):
                self.spec = self.verifier.freeze(prompt, "", "", "")
                self.assertEqual(self.spec["kind"], "code")
                self.assertTrue(self.spec["regression_required"])
                self.assertEqual(self.spec["scope"], [])
                self.assertEqual(self.grades()["scope"], "unknown")
                self.assertEqual(self.grades()["regression"], "unknown")

    def test_failed_outcome_retains_complete_regression_failure_receipt(self):
        self.spec = self.verifier.freeze("修复 app.py 计算错误", "", "", "")
        self.result.success = False
        self.result.exit_code = self.result.verification_exit_code = 1
        self.result.verification_passed = False
        self.data["hidden"].update(exit_code=1, failures=[1])
        self.result.regression_readback = lambda: self.data
        checks = {c["key"]: c for c in self.verifier.verify(self.spec, None, self.result)}
        self.assertIn("regression", checks)
        self.assertEqual(checks["tests"]["status"], "failed")
        self.assertEqual(checks["regression"]["status"], "failed")
        self.assertEqual(checks["regression"]["runs"][-1]["failures"], [1])

    def test_reproduced_and_independent_runs_must_be_pinned(self):
        for section, field, value in (("before", "assertion", "infra"), ("before", "exit_code", 0),
                                      ("after", "command", "echo OK"), ("after", "count", 2),
                                      ("regression", "skipped", 1), ("hidden", "count", 0),
                                      ("hidden", "snapshot", self.data["base"]), ("hidden", "exit_code", 1),
                                      ("hidden", "assertion", ""), ("hidden", "count", True)):
            with self.subTest(section=section, field=field, value=value):
                data = copy.deepcopy(self.data)
                item = data[section][1] if section == "before" else data[section]
                item[field] = value
                self.result.regression_readback = lambda: data
                self.assertNotEqual(self.grades().get("regression", "passed"), "passed")

    def test_fix_synonyms_cannot_bypass_reproduction_via_a_success_flag(self):
        for request in ("修正环比计算错误", "纠正分母取值", "改正算法", "解决零基数异常", "修补计算逻辑"):
            with self.subTest(request=request):
                self.spec = self.verifier.freeze(f"只修改 app.py，{request}并运行测试", "", "", "")
                self.assertTrue(self.spec.get("regression_required"))
                self.assertEqual(self.grades()["tests"], "unknown")
                self.assertEqual(self.grades()["regression"], "unknown")
        self.result.regression_readback = lambda: self.data
        self.assertEqual(set(self.grades().values()), {"passed"})

    def test_scope_grade_and_isolation_cannot_be_relaxed(self):
        for key, value in (("candidate", "c" * 40), ("changed_files", ["tests/test_app.py"]),
                           ("network_disabled", False), ("grading_unchanged", False),
                           ("isolated", False), ("dependencies_unchanged", False), ("image", ""),
                           ("before", self.data["before"][:1]), ("hidden", self.data["after"])):
            with self.subTest(key=key):
                self.result.regression_readback = lambda: {**self.data, key: value}
                self.assertNotEqual(self.grades().get("regression", "passed"), "passed")
        self.spec = self.verifier.freeze("只修改 app.py，运行测试", "", "", "")
        self.result.regression_readback = lambda: None
        self.assertEqual(self.grades().get("regression"), "unknown")

    def test_inconsistent_process_exit_or_failure_indices_are_not_verification(self):
        for change in ({"process_exit_code": 1}, {"failures": [1]}, {"process_exit_code": 1, "failures": [1]},
                       {"failures": [True]}, {"failures": [3]}, {"failures": [1, 1]}):
            with self.subTest(change=change):
                data = copy.deepcopy(self.data)
                data["hidden"].update(change)
                self.result.regression_readback = lambda: data
                self.assertEqual(self.grades()["regression"], "unknown")
        for key in ("process_exit_code", "failures"):
            with self.subTest(key=key):
                data = copy.deepcopy(self.data)
                del data["after"][key]
                self.result.regression_readback = lambda: data
                self.assertEqual(self.grades()["regression"], "unknown")

    def test_only_the_immutable_docker_image_id_is_a_valid_run_binding(self):
        for image in ("python:3.13-slim", "sha256:" + "f" * 63, "sha256:" + "g" * 64,
                      "python@" + self.data["image"], "a" * 64):
            with self.subTest(image=image):
                self.result.regression_readback = lambda: {**self.data, "image": image}
                self.assertEqual(self.grades()["regression"], "unknown")

    def test_baseline_must_fail_the_same_cases_and_real_candidate_failure_is_failed(self):
        for run in [*self.data["before"], self.data["after"]]:
            run["count"] = 2
        self.result.regression_readback = lambda: self.data
        self.data["before"][1]["failures"] = [1]
        self.assertEqual(self.grades()["regression"], "unknown")
        self.data["before"][1]["failures"] = [0]
        self.data["after"].update(exit_code=1, failures=[0])
        self.assertEqual(self.grades()["regression"], "failed")
