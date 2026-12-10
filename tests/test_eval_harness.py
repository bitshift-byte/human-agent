"""Tests for scripts/eval_harness.py (15-case offline suite and baseline regression detection)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.eval_harness import check_regression, main as eval_main

REPO_ROOT = Path(__file__).resolve().parent.parent


class EvalHarnessTests(unittest.TestCase):
    def test_offline_suite_passes_all_15_cases_and_meets_latency_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "latest.json"
            exit_code = eval_main(["--mode", "offline", "--output", str(out_file)])
            self.assertEqual(exit_code, 0)
            self.assertTrue(out_file.is_file())
            report = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(report["total"], 24)
            self.assertEqual(report["passed"], 24)
            self.assertEqual(report["pass_rate"], 1.0)
            self.assertLess(report["max_context_assembly_ms"], 80.0)
            self.assertEqual(len(report["cases"]), 24)

    def test_baseline_regression_gate_exits_nonzero_on_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_file = tmp_dir / "current.json"
            exit_code = eval_main(["--mode", "offline", "--output", str(out_file)])
            self.assertEqual(exit_code, 0)
            current = json.loads(out_file.read_text(encoding="utf-8"))

            degraded = dict(current)
            degraded["pass_rate"] = 0.8
            degraded["passed"] = 12
            degraded["cases"] = [
                {**c, "passed": False, "detail": "simulated failure"} if i == 0 else c
                for i, c in enumerate(current["cases"])
            ]
            regressions = check_regression(degraded, current)
            self.assertTrue(any("pass_rate dropped" in r for r in regressions))
            self.assertTrue(any("regressed from PASS to FAIL" in r for r in regressions))

            # CLI integration: if baseline requires higher pass_rate (or a passing case fails), exit non-zero
            fake_baseline = tmp_dir / "fake_baseline.json"
            higher_baseline = dict(current)
            higher_baseline["pass_rate"] = 1.01
            fake_baseline.write_text(json.dumps(higher_baseline, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "eval_harness.py"),
                 "--mode", "offline", "--output", str(out_file), "--baseline", str(fake_baseline)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("REGRESSION", proc.stderr)


if __name__ == "__main__":
    unittest.main()
