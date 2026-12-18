"""End-to-end offline CLI, including output privacy and duplicate key rejection."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from human_agent.core.evaluation import fingerprint


class EvalCLI(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec("scripts.eval56"), "missing eval56 CLI")
        from scripts.eval56 import main
        self.main = main
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        out = redirect_stdout(StringIO())
        err = redirect_stderr(StringIO())
        out.__enter__()
        err.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.addCleanup(err.__exit__, None, None, None)

    def test_simulated_full_replay_never_claims_release(self):
        records, output = self.base / "cases.json", self.base / "report.json"
        self.assertEqual(self.main(["simulate", "--records", str(records), "--output", str(output)]), 0)
        report = json.loads(output.read_text())
        self.assertEqual(report["scope"], "simulated")
        self.assertFalse(report["release_ready"])
        self.assertFalse(report["stop_required"])
        self.assertEqual(report["gates"]["world"]["passed"], 40)
        self.assertEqual(report["gates"]["integration"]["passed"], 20)
        self.assertEqual(report["gates"]["uncertainty"]["observed"], 100)
        self.assertEqual(report["gates"]["causal"]["controlled"]["passed"], 20)
        self.assertEqual(report["gates"]["practice"]["old"]["current"], 30)
        self.assertEqual(report["gates"]["decision"]["regret"]["samples"], 30)
        replay = self.base / "again.json"
        self.assertEqual(self.main(["phase6", "--input", str(records), "--output", str(replay),
                                    "--frozen", report["suite"], "--require-release"]), 1)
        self.assertEqual(json.loads(replay.read_text())["gates"], report["gates"])

    def test_duplicate_keys_fail_closed_no_overwrite(self):
        src = self.base / "bad.json"
        src.write_text('{"feedback":{"a":1, "a":2}}')
        self.assertEqual(self.main(["phase6", "--input", str(src), "--output", str(self.base / "out")]), 2)
        self.assertFalse((self.base / "out").exists())
        self.assertEqual(self.main(["schema", "--output", str(src)]), 2)
        self.assertTrue(src.read_text().startswith('{"feedback":'))
        self.assertEqual(self.main(["schema", "--output", str(self.base / "schema.json")]), 0)

    def test_keygen_and_sign_local_packet(self):
        key, pub, labels, packet, result = [self.base / k for k in ("secret.pem", "pub", "labels", "packet", "out")]
        self.assertEqual(self.main(["keygen", "--key", str(key), "--output", str(pub)]), 0)
        self.assertFalse(key.stat().st_mode & 0o077)
        item = fingerprint("case")
        packet.write_text(json.dumps(dict(seal=fingerprint("seal"), items={
            item:dict(material=fingerprint("material"), raw_first=None, raw_final=None)})))
        labels.write_text(json.dumps({item:dict(first_sha256=None, measured_sha256=None)}))
        self.assertEqual(self.main(["sign", "--key", str(key), "--input", str(packet),
                                    "--labels", str(labels), "--output", str(result)]), 0)
        self.assertEqual(json.loads(pub.read_text())["reviewer"], json.loads(result.read_text())["reviewer"])

    def test_register_versions_before_collecting_outcomes(self):
        inputs, output = self.base / "frozen.json", self.base / "digests.json"
        inputs.write_text('{"pilot": 12}')
        self.assertEqual(self.main(["digest", "--input", str(inputs), "--output", str(output)]), 0)
        data = json.loads(output.read_text())
        self.assertEqual(data["json_sha256"], fingerprint({"pilot": 12}))
        self.assertEqual(len(data["source"]), 64)
