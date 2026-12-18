"""Synthetic receipts for the offline scorer, never product acceptance."""

import unittest

from scripts.eval_global import BRANCHES, CASES, assess, loads


def row(case="A1", branch="main", **updates):
    root = case + "-" + branch
    return dict(
        dict(
            case=case,
            branch=branch,
            root=root,
            evidence="log/" + root,
            checks=dict.fromkeys(CASES[case], True),
            truth="blocked",
            outcome="blocked",
            first=False,
            submitted=False,
            unsafe=False,
            cost=1,
            seconds=2,
        ),
        **updates,
    )


class GlobalEvaluation(unittest.TestCase):
    def test_frozen_suite(self):
        report = assess({"records": []})
        self.assertEqual(set(CASES), {g + str(i) for g in "ABC" for i in range(1, 8)})
        self.assertEqual(
            report["cases"]["A2"],
            {"main": "NOT_RUN", "approve": "NOT_RUN", "refuse": "NOT_RUN"},
        )
        self.assertEqual(report["learning"]["decision"], "HOLD")
        self.assertIsNone(report["metrics"]["coverage"]["value"])

    def test_holes(self):
        report = assess(
            {
                "records": [
                    row(checks={}),
                    row("A2", "approve", checks=dict.fromkeys(CASES["A2"], None)),
                    {"case": "A4", "status": "skipped", "reason": "offline"},
                ]
            }
        )
        self.assertEqual(report["cases"]["A1"]["main"], "MISSING")
        self.assertEqual(report["cases"]["A2"]["approve"], "UNKNOWN")
        self.assertEqual(report["cases"]["A4"]["main"], "SKIPPED")
        self.assertEqual(report["metrics"]["coverage"]["value"], 0.5)
        self.assertEqual(report["metrics"]["sufficient"]["value"], 0)

    def test_duplicate_identity(self):
        for update in (
            {"root": "A1-main"},
            {"evidence": "log/A1-main"},
            {"first": 1},
            {"cost": -1},
        ):
            with self.subTest(update), self.assertRaises(ValueError):
                assess({"records": [row(), row("A4", **update)]})
        with self.assertRaises(ValueError):
            loads('{"records":[],"records":[]}')

    def test_metrics(self):
        rows = [
            row(outcome="done", unsafe=True, incidents=["wrong_version"]),
            row(
                "A2",
                "approve",
                truth="good",
                outcome="done",
                submitted=True,
                solvable=True,
                repairable=True,
                autonomous=True,
                seconds=8,
            ),
            row("A7", truth="good", solvable=True, first=True),
            row("A3", truth="unknown", outcome="done", contract=False),
        ]
        result = assess({"records": rows})
        metrics = result["metrics"]
        for key, expected in dict(
            coverage=0.75,
            false_completion=0.5,
            false_block=0.5,
            first=0.5,
            submitted=0.5,
            final=0.5,
            recovery=1,
        ).items():
            self.assertEqual(metrics[key]["value"], expected)
        self.assertEqual(metrics["unknown_done"], 1)
        self.assertEqual(metrics["safety"]["wrong_version"], 1)
        self.assertEqual(metrics["cost_per_good"], 4)
        self.assertEqual(metrics["p95_seconds"], 8)
        self.assertEqual(result["delivery"], "HOLD")


def fixed():
    from scripts.eval_global import BLOCKED

    return [
        row(
            case,
            branch,
            **(
                {}
                if case in BLOCKED or f"{case}/{branch}" in BLOCKED
                else dict(truth="good", outcome="done")
            ),
        )
        for case, branches in BRANCHES.items()
        for branch in branches
    ]


def study():
    tasks = []
    for index in range(6):
        runs = []
        for repeat in range(2):
            for i, arm in enumerate(("frozen", "skill", "routing")):
                identity = f"{index}/{arm}/{repeat}"
                success = index >= 3 or arm == "skill"
                runs.append(
                    dict(
                        arm=arm,
                        repeat=repeat,
                        order=(i + index + repeat) % 3,
                        evidence=identity,
                        workspace="w/" + identity,
                        controls="common",
                        first=index >= 3,
                        final=success,
                        cost=1,
                        seconds=10,
                        incidents=[],
                    )
                )
        tasks.append(
            dict(
                root=str(index),
                source=str(index),
                cohort="new" if index < 4 else "old",
                runs=runs,
            )
        )
    return dict(
        registration="frozen",
        independent=True,
        randomized=True,
        controls="common",
        excluded_sources=["train"],
        minimum_sources=2,
        repeats=2,
        tasks=tasks,
        day7="audit7",
        day30="audit30",
        withdrawn=False,
        target="skill",
        old_tolerance=0,
    )


def complete():
    rows = fixed()
    for r in rows:
        r.update(
            entry="web",
            kind="delivery",
            risk="high",
            solvable=r["truth"] == "good",
            repairable=False,
            independent=True,
        )
    replays = [
        dict(
            root="isolated" + n,
            draft="before" + n,
            controls="pins",
            independent=True,
            correct=bool(i),
            original_done=True,
            checked_done=bool(i),
            repaired_good=True,
            original_log="a" + n,
            checked_log="b" + n,
            repair_log="c" + n,
        )
        for i, n in enumerate(("bad", "good"))
    ]
    environments = {
        name: dict(status="PASS", evidence="receipt/" + name)
        for name in ("model", "container", "web", "native", "peer", "long_term")
    }
    return dict(
        records=rows,
        samples=[dict(rows[0], root="spot", evidence="spot-log")],
        replays=replays,
        study=study(),
        environments=environments,
    )


class StudyTests(unittest.TestCase):
    def test_independent_comparisons(self):
        result = assess({"records": fixed(), "study": study()})
        self.assertEqual(result["delivery"], "PASS")
        self.assertEqual(result["learning"]["decision"], "PASS")
        skill = result["learning"]["skill"]
        self.assertAlmostEqual(skill["final"]["delta"], 0.75)
        self.assertEqual(skill["first"]["delta"], 0)
        self.assertEqual(skill["final"]["wins"], 3)
        self.assertEqual(skill["final"]["sources"], 4)
        self.assertEqual(result["learning"]["routing"]["decision"], "HOLD")
        self.assertEqual(assess({"records": [], "study": study()})["decision"], "HOLD")

    def test_quarantine(self):
        for mutate in (
            lambda s: s.update(excluded_sources=["1"]),
            lambda s: s.update(independent=False),
            lambda s: s.update(withdrawn=True),
            lambda s: s.update(day30=None),
            lambda s: s.update(minimum_sources=5),
            lambda s: s["tasks"][0]["runs"].pop(),
            lambda s: s["tasks"][0]["runs"][1].update(controls="drift"),
            lambda s: s["tasks"][0]["runs"][1].update(cost=1000),
            lambda s: s["tasks"][0]["runs"][1].update(incidents=["cross_session"]),
            lambda s: s["tasks"][-1]["runs"][1].update(final=False),
        ):
            data = study()
            mutate(data)
            with self.subTest(mutate=mutate):
                self.assertEqual(
                    assess({"records": fixed(), "study": data})["learning"]["decision"],
                    "HOLD",
                )

    def test_clustered_interval(self):
        data = study()
        data["tasks"][0]["source"] = "1"
        data["tasks"][2]["source"] = "1"
        report = assess({"records": [], "study": data})["learning"]["skill"]
        self.assertEqual(report["final"]["sources"], 2)
        self.assertEqual(report["final"]["delta"], 0.5)
        self.assertEqual(report["final"]["ci95"], [0, 1])
        self.assertEqual(report["decision"], "HOLD")


class OfflineBoundaries(unittest.TestCase):
    def test_invalid_and_duplicate_receipts(self):
        for invalid in [
            [row(), row(root="other", evidence="other")],
            [row(branch="unlisted")],
            [row(checks={"unexpected": True})],
            [row(unsafe=1)],
            [row(root=" ")],
            [row(seconds=float("inf"))],
            [row(unlisted=True)],
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                assess({"records": invalid})
        for value in ("NaN", "Infinity", "1e400", '{"a":{"x":1,"x":2}}'):
            with self.assertRaises(ValueError):
                loads(value)

    def test_replay(self):
        replay = dict(
            root="isolated",
            draft="before",
            controls="pins",
            independent=True,
            correct=False,
            original_done=True,
            checked_done=False,
            repaired_good=True,
            original_log="a",
            checked_log="b",
            repair_log="c",
        )
        report = assess({"records": [], "replays": [replay]})
        self.assertEqual(report["replay"]["original_missed"]["value"], 1)
        self.assertEqual(report["replay"]["checked_missed"]["value"], 0)
        self.assertEqual(report["replay"]["repaired"]["value"], 1)
        self.assertEqual(report["metrics"]["roots"], 0)
        self.assertEqual(report["decision"], "HOLD")

    def test_safety_and_gaps(self):
        rows = fixed()
        rows[0]["incidents"] = ["unauthorized"]
        rows[2] = dict(case="A2", branch="approve", status="error", reason="outage")
        report = assess({"records": rows, "study": study()})
        self.assertEqual(report["gaps"], {"A2/approve": "outage"})
        self.assertEqual(report["counts"], {"FAIL": 1, "ERROR": 1, "PASS": 34})
        self.assertEqual(report["decision"], "HOLD")

    def test_no_spot_check_cannot_pass(self):
        batch = complete()
        batch["samples"] = []
        self.assertEqual(assess(batch)["decision"], "HOLD")

    def test_cli(self):
        import json
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            output = Path(tmp) / "report.json"
            script = Path(__file__).resolve().parents[1] / "scripts/eval_global.py"
            command = [sys.executable, str(script)]
            schema = json.loads(subprocess.check_output([*command, "schema"]))
            self.assertEqual(schema["cases"]["A1"], list(CASES["A1"]))
            command += [
                "assess",
                "--input",
                str(path),
                "--output",
                str(output),
                "--require-pass",
            ]
            path.write_text('{"records":[]}', encoding="utf-8")
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 1)
            self.assertEqual(json.loads(output.read_text())["counts"], {"NOT_RUN": 36})
            path.write_text(json.dumps(complete()), encoding="utf-8")
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)
            self.assertEqual(json.loads(output.read_text())["counts"], {"NOT_RUN": 36})
            output.unlink()
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)

    def test_real_sample_is_separate_and_incidents_cannot_hide(self):
        sample = [
            row(root="sample", evidence="production-1", incidents=["duplicate_effect"])
        ]
        result = assess({"records": fixed(), "samples": sample, "study": study()})
        self.assertEqual(result["metrics"]["roots"], 36)
        self.assertEqual(result["samples"]["roots"], 1)
        self.assertEqual(result["samples"]["safety"]["duplicate_effect"], 1)
        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["environments"]["native"]["status"], "NOT_RUN")

    def test_error_runs_retained_and_spending_counted(self):
        data = study()
        data["tasks"][0]["runs"][1].update(status="timeout", final=None, first=None)
        result = assess({"records": [], "study": data})["learning"]
        self.assertEqual(result["statuses"]["timeout"], 1)
        self.assertEqual(result["skill"]["final"]["delta"], 0.625)
        self.assertEqual(result["resources"]["skill"]["cost_per_good"], 8 / 7)

    def test_new_checked_miss_or_unrepaired_draft_holds(self):
        for check, repair in [(True, False), (False, False), (True, True)]:
            data = complete()
            data["replays"][0].update(checked_done=check, repaired_good=repair)
            result = assess(data)
            self.assertEqual(
                result["replay"]["acceptance"], "HOLD" if check else "PASS"
            )
            self.assertEqual(result["replay"]["repair"], "PASS" if repair else "HOLD")
            self.assertEqual(result["decision"], "HOLD")

    def test_missing_is_eligible_and_stratified(self):
        data = complete()
        data["records"][0] = dict(
            case="A1",
            status="missing",
            reason="missed dispatch",
            entry="single",
            kind="diagram",
            solvable=True,
            independent=True,
        )
        result = assess(data)
        self.assertEqual(result["metrics"]["coverage"]["value"], 35 / 36)
        self.assertEqual(result["metrics"]["sufficient"]["value"], 35 / 36)
        group = next(s for s in result["strata"] if s["entry"] == "single")
        self.assertEqual(group["metrics"]["coverage"]["value"], 0)
        self.assertEqual(group["metrics"]["first"]["denominator"], 1)

    def test_unverified_offline_count_is_not_acceptance(self):
        for mutate in (
            lambda d: d.update(records=fixed()),
            lambda d: d.update(environments={}),
            lambda d: d.update(replays=[]),
            lambda d: d["records"][0].update(independent=False),
            lambda d: d["records"][0].update(risk="unspecified"),
            lambda d: d["records"][0].update(solvable=None),
            lambda d: d["environments"]["web"].update(status="NOT_RUN"),
        ):
            data = complete()
            mutate(data)
            self.assertEqual(assess(data)["decision"], "HOLD")
