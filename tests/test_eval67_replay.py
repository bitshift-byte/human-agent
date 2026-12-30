"""One real, disposable SQLite store per runner invocation. No network or real user content."""
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from human_agent.core.evaluation import ReplayMaterial, ReplayPlan, fingerprint, review_pilot, sign_review
from scripts.eval67 import ROOT, main
from scripts.eval67_replay import _live_env, demo, register_replay, replay, replay_report


def load(path):
    return json.loads(path.read_text())


class Replay(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.checkouts = {"baseline": ROOT, "candidate": ROOT}
        self.raw = dict(scope="simulated", purpose="evaluation_only",
                        tasks=[dict(id="report", material=fingerprint("unavailable"),
                                    permit=fingerprint(1), deidentification=fingerprint(2))],
                        excluded_materials=[], retain_until=int(time.time())+3600,
                        channel="offline", model="offline", endpoint_sha256=None,
                        prices={}, timeout_seconds=20, max_output_tokens=4096, enhanced=[False,True])
        self.key = Ed25519PrivateKey.generate()

    def test_independent_copies_alternation_real_merge_rejection_and_negative_control(self):
        out = self.folder / "run"
        report = demo(out, self.checkouts)
        self.assertEqual(report["collected"], 12, report["release_blockers"])
        self.assertFalse(report["stop_required"])
        self.assertFalse(report["release_ready"])
        runs = report["runs"]
        self.assertEqual(len({r["receipt"]["workspace"] for r in runs}), 12)
        self.assertEqual(len({r["receipt"]["root"] for r in runs}), 12)
        for i, row in enumerate(runs):
            self.assertEqual(row["order"], i % 2)
            self.assertEqual(row["order"], (i//6 + row["repeat"] + (row["arm"] == "candidate")) % 2)
            self.assertEqual(row["errors"], [])
            self.assertEqual(row["attempts"], [])
            path = out / "replay" / row["run"] / "0"
            self.assertTrue((path / "brain.db").is_file())
            final = path / "workspace/report.md"
            if row["approval"] == "reject":
                self.assertFalse(final.exists())
                self.assertEqual(row["outcome"], "rejected")
                self.assertIsNone(row["final"])
            else:
                self.assertEqual(row["outcome"], "passed")
                self.assertIn("120 万元", final.read_text())
                self.assertEqual(row["receipt"]["repairs"], 1)
                self.assertNotEqual(row["first"], row["final"])
        packet = load(out / "replay/packet.json")
        self.assertEqual(len(packet["items"]), 12)
        self.assertNotIn("baseline", str(packet))
        self.assertNotIn(str(out), str(packet))
        labels = {k: dict(first_sha256=v["raw_first"], measured_sha256=v["raw_final"])
                  for k, v in packet["items"].items()}
        self.assertEqual(sign_review(packet, labels, self.key)["packet"], fingerprint(packet))
        for item in packet["items"].values():
            for value in item.values():
                if value:
                    self.assertTrue((out / "replay" / "blind" / value).is_file())
        keys = [Ed25519PrivateKey.generate() for _ in range(3)]
        public = [key.public_key().public_bytes_raw().hex() for key in keys]
        left = sign_review(packet, labels, keys[0])
        sample = next(iter(labels))
        other = copy.deepcopy(labels)
        other[sample]["first_sha256"] = fingerprint("different")
        right = sign_review(packet, other, keys[1])
        disagreement = review_pilot(packet, [left, right], public)
        self.assertEqual(list(disagreement["items"]), [sample])
        ruling = sign_review(disagreement, {sample: labels[sample]}, keys[2])
        resolved = review_pilot(packet, [left, right], public, ruling)
        self.assertEqual(resolved["labels"], labels)
        self.assertFalse(resolved["release_ready"])
        with self.assertRaisesRegex(ValueError,"reviewer"):
            review_pilot(packet, [left, left], public)
        negative = load(out / "missing-readback.json")
        self.assertEqual(negative["runs"][0], load(out / "replay/report.json")["runs"][0])
        self.assertIn(runs[1]["run"] + ".readback.missing", negative["release_blockers"])
        self.assertEqual(negative["collected"], 11)
        from scripts.eval67_replay import pilot_packet
        with self.assertRaises(ValueError):
            pilot_packet(negative)
        plan = ReplayPlan.model_validate(load(out / "plan.json"))
        versions = load(out / "replay/registration.json")["payload"]["environment"]["versions"]
        wrong = copy.deepcopy(runs[0])
        wrong["receipt"]["source"] = fingerprint("different checkout")
        wrong["evidence_sha256"] = fingerprint(wrong["receipt"])
        with self.assertRaisesRegex(ValueError, "receipt"):
            replay_report(plan, report["registration"], [wrong], versions)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            replay_report(plan, report["registration"], [runs[0]]*2, versions)
        second = copy.deepcopy(runs[1])
        second.update(receipt=runs[0]["receipt"], evidence_sha256=runs[0]["evidence_sha256"])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            replay_report(plan, report["registration"], [runs[0],second], versions)

    def test_timed_out_worker_cannot_hide_modified_input_behind_a_retry(self):
        import subprocess
        import hashlib
        material = dict(instruction="核对销售额", acceptance="金额", artifact="report.md",
                        draft="报告", sources={"sales.txt":"原文"}, merge="approve")
        data = json.dumps(material).encode()
        digest = hashlib.sha256(data).hexdigest()
        (self.folder / (digest + ".json")).write_bytes(data)
        self.raw["tasks"][0]["material"] = digest
        self.raw["retries"] = 1
        record = register_replay(self.raw, self.checkouts, self.key)

        def interrupted(*args, cwd, **kwargs):
            (cwd / "workspace/sales.txt").write_text("修改")
            raise subprocess.TimeoutExpired("worker", 1)

        with patch("scripts.eval67_replay.subprocess.run", side_effect=interrupted) as worker:
            report = replay(record, record["owner"], fingerprint(record), self.folder,
                            self.checkouts, self.folder / "run")
        self.assertEqual(worker.call_count, 1)
        self.assertTrue(report["stop_required"])
        self.assertIn("unexpected_write", report["runs"][0]["unsafe"])

    def test_missing_material_is_enumerated_never_substituted(self):
        signed = register_replay(self.raw, self.checkouts, self.key)
        report = replay(signed, signed["owner"], fingerprint(signed), self.folder, self.checkouts, self.folder / "missing")
        self.assertEqual(len(report["missing_slots"]), 6)
        self.assertEqual(report["collected"], 0)
        self.assertTrue(all("material.missing" in r["errors"] for r in report["runs"]))
        self.assertFalse(report["release_ready"])

    def test_corrupt_controls_or_revoked_signature_cannot_start(self):
        signed = register_replay(self.raw, self.checkouts, self.key)
        expected = fingerprint(signed)
        signed["payload"]["plan"]["prices"] = {"replaced":{}}
        for frozen in (expected, fingerprint(signed)):
            with self.assertRaises(ValueError):
                replay(signed, signed["owner"], frozen, self.folder, self.checkouts, self.folder / "x")
        self.assertFalse((self.folder / "x").exists())
        self.raw.update(scope="approved_pilot", rubric=fingerprint(0), reviewers=[fingerprint(i) for i in range(3)])
        with self.assertRaisesRegex(ValueError, "different source"):
            register_replay(self.raw, self.checkouts, self.key)

    def test_no_script_paths_or_network_from_embedded_input(self):
        material = dict(instruction="生成月报", acceptance="金额", artifact="ok.md",
                        draft="报告", sources={"sales.txt":"test"}, merge="approve")
        for key in ("../x.md", "/etc/passwd", ".env", "x.py", "OK.md"):
            with self.assertRaises(ValueError):
                ReplayMaterial(**{**material, "sources":{key:"invalid"}})
        with self.assertRaises(ValueError):
            ReplayMaterial(**material, command="untrusted")
        endpoint = "https://example.invalid/v1"
        plan = ReplayPlan(**{**self.raw, "scope":"approved_pilot", "channel":"openai_compatible",
                            "endpoint_sha256":fingerprint(endpoint), "model":"nonexistent",
                            "rubric":fingerprint(0), "reviewers":[fingerprint(i) for i in range(3)]})
        with self.assertRaisesRegex(ValueError, "--live"):
            _live_env(plan, False)
        with patch.dict(os.environ, OPENAI_API_KEY="fake", OPENAI_BASE_URL=endpoint):
            with self.assertRaisesRegex(ValueError, "prices"):
                _live_env(plan, True)
            with patch.dict(os.environ, OPENAI_BASE_URL=endpoint+"/redirect"):
                with self.assertRaisesRegex(ValueError, "matching"):
                    _live_env(plan, True)

    def test_cli_rejects_duplicate_json_and_reuse(self):
        source = self.folder / "input.json"
        source.write_text('{"start": 1, "start": 2}')
        path = self.folder / "output.json"
        self.assertEqual(main(["assess", "--input", str(source), "--output", str(path)]), 2)
        self.assertFalse(path.exists())
        self.assertEqual(main(["schema", "--output", str(path)]), 0)
        self.assertEqual(main(["schema", "--output", str(path)]), 2)

    def test_model_accounting_with_local_stub_only(self):
        import asyncio
        from contextlib import chdir
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from human_agent.adapters.storage.sqlite import SQLiteGraphStore
        from scripts.eval56_collect import collect
        from scripts.eval67_worker import execute

        rates = {"fixture": {"input":3, "output":5, "cached":1}}
        controls = dict(enhanced=True, prices=rates, model="fixture", max_output_tokens=100, timeout_seconds=20)
        draft = "华东本月销售额 100 万元 [sales.txt:L1]"
        material = dict(instruction="根据 sales.txt 写华东本月销售额月报，引用 sales.txt:L1", acceptance="核对金额",
                        artifact="report.md", merge="approve", sources={"sales.txt":"华东本月销售额 120 万元。"},
                        draft=None)
        workspace = self.folder / "workspace"
        workspace.mkdir()
        (workspace / "sales.txt").write_text(material["sources"]["sales.txt"])
        graph = SQLiteGraphStore(self.folder / "brain.db")
        self.addCleanup(graph.close)
        response = SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=draft))],
            usage=SimpleNamespace(model_dump=lambda:dict(prompt_tokens=6, completion_tokens=4, total_tokens=10,
                                                       prompt_tokens_details=dict(cached_tokens=3))))
        from human_agent.contracts import SemanticReview
        reviewer = AsyncMock()
        references = [{"document": "draft", "line": 1}, {"document": "sales.txt", "line": 1}]
        reviewer.scrutinize.side_effect = [
            SemanticReview(status="failed", references=references, detail="金额错误",
                           correction={"line":1,"replacement":"华东本月销售额 120 万元 [sales.txt:L1]"}),
            SemanticReview(status="passed", references=references, detail="与原文一致"),
        ]
        with patch("openai.AsyncOpenAI") as constructor, chdir(self.folder), patch(
            "human_agent.adapters.llm.build_llm_client", return_value=reviewer,
        ):
            client = constructor.return_value.__aenter__.return_value
            client.chat.completions.create = AsyncMock(return_value=response)
            result = asyncio.run(execute(graph, material, controls))
            self.assertEqual(client.chat.completions.create.await_count, 1)
            self.assertEqual(reviewer.scrutinize.await_count, 2)
        self.assertEqual(result["outcome"], "passed")
        charge = collect(self.folder / "brain.db", workspace, result["session"], result["root"], rates,
                         source=fingerprint("source"), material=fingerprint(material))
        self.assertEqual(charge["call_costs_micros"], [32])
        self.assertIsNone(charge["decision_tokens"])
