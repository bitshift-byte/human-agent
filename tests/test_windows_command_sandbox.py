"""Windows LPAC integration checks and a cross-platform fail-closed regression."""

from __future__ import annotations

import socket
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from human_agent.adapters.subagent_runtime.command_sandbox import windows_native


class WindowsNativeAvailabilityTests(unittest.TestCase):
    def test_acl_setup_error_refuses_command_and_cleans_staging(self):
        with tempfile.TemporaryDirectory() as base:
            root = Path(base)
            snapshot = root / "snapshot"
            snapshot.mkdir()
            scratch = root / "scratch"
            scratch.mkdir()
            (snapshot / "input.txt").write_text("fixture", encoding="utf-8")
            with (
                patch.object(windows_native, "availability", return_value=(True, "")),
                patch.object(windows_native, "_windows"),
                patch.object(windows_native, "_system_directory", return_value=root),
                patch.object(windows_native, "_profile", return_value=nullcontext((None, "test", root))),
                patch.object(windows_native, "_stage_python"),
                patch.object(windows_native, "_grant", side_effect=OSError("fixture ACL error")),
                patch.object(windows_native, "_launch") as launch,
            ):
                output, receipt = windows_native.run(snapshot, scratch, "echo blocked", allow_write=False, timeout_s=1)
            self.assertFalse(receipt["executed"], output)
            launch.assert_not_called()
            self.assertEqual(list(scratch.iterdir()), [])
            self.assertEqual((snapshot / "input.txt").read_text(encoding="utf-8"), "fixture")

    @unittest.skipIf(sys.platform == "win32", "non-Windows refusal")
    def test_unsupported_host_does_not_run_command(self):
        with tempfile.TemporaryDirectory() as base:
            root = Path(base)
            snapshot = root / "snapshot"
            snapshot.mkdir()
            scratch = root / "scratch"
            scratch.mkdir()
            output, receipt = windows_native.run(snapshot, scratch, "echo unexpected", allow_write=False, timeout_s=1)
            self.assertFalse(windows_native.availability()[0])
            self.assertFalse(receipt["executed"])
            self.assertEqual(list(scratch.iterdir()), [], output)


@unittest.skipUnless(sys.platform == "win32", "requires the Windows kernel")
class WindowsNativeSandboxTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.snapshot = self.root / "snapshot"
        self.snapshot.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        available, detail = windows_native.availability()
        self.assertTrue(available, detail)

    def execute(self, command: str, *, allow_write: bool = False, timeout: int = 10):
        output, receipt = windows_native.run(
            self.snapshot, self.scratch, command, allow_write=allow_write, timeout_s=timeout,
        )
        self.assertTrue(receipt["executed"], output)
        return output, receipt

    def python(self, code: str, *, allow_write: bool = False, timeout: int = 10):
        (self.snapshot / "probe.py").write_text(code, encoding="utf-8")
        return self.execute("python probe.py", allow_write=allow_write, timeout=timeout)

    def test_command_receipt_preserves_output_and_exit_code(self):
        output, receipt = self.execute("echo windows-sandbox& exit /b 7")
        self.assertIn("windows-sandbox", output)
        self.assertEqual(receipt["exit_code"], 7)

    def test_read_only_snapshot_and_private_temp_are_separate(self):
        sentinel = self.root / "private.txt"
        sentinel.write_text("private-host-fixture", encoding="utf-8")
        output, receipt = self.python(
            "import tempfile\n"
            "from pathlib import Path\n"
            f"for operation in [lambda: Path({str(sentinel)!r}).read_text(), "
            "lambda: Path('unapproved.txt').write_text('blocked')]:\n"
            "    try:\n        operation()\n"
            "    except OSError:\n        pass\n"
            "    else:\n        raise RuntimeError('unexpected filesystem access')\n"
            "with tempfile.TemporaryFile() as stream:\n"
            "    stream.write(b'private scratch')\n"
            "print('file access restricted')\n"
        )
        self.assertEqual(receipt["exit_code"], 0, output)
        self.assertIn("file access restricted", output)
        self.assertFalse((self.snapshot / "unapproved.txt").exists())

    def test_explicit_snapshot_write_is_permitted(self):
        output, receipt = self.python(
            "from pathlib import Path\n"
            "Path('allowed.txt').write_text('fixture')\n"
            "print(Path('allowed.txt').read_text())\n",
            allow_write=True,
        )
        self.assertEqual(receipt["exit_code"], 0, output)
        self.assertIn("fixture", output)
        self.assertFalse((self.snapshot / "allowed.txt").exists())

    def test_network_is_denied_and_timeout_is_reported(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            output, receipt = self.python(
                "import socket\n"
                "try:\n"
                f"    socket.create_connection(('127.0.0.1', {listener.getsockname()[1]}), timeout=1)\n"
                "except OSError:\n"
                "    print('network access denied')\n"
                "else:\n"
                "    raise RuntimeError('unexpected socket access')\n"
            )
        self.assertEqual(receipt["exit_code"], 0, output)
        self.assertIn("network access denied", output)
        output, receipt = self.python("import time\ntime.sleep(15)\n", timeout=1)
        self.assertTrue(receipt["timed_out"], output)
        self.assertIsNone(receipt["exit_code"])


if __name__ == "__main__":
    unittest.main()
