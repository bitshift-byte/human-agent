from __future__ import annotations

import os
import shlex
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceFiles, build_command_sandbox


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "Unix native sandbox")
class NativeSandboxTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.source = WorkspaceFiles(self.workspace)
        self.backend = build_command_sandbox("native")
        available, detail = self.backend.is_available()
        if not available:
            self.skipTest(detail)

    def python(self, code, *, timeout=8, allow_write=False):
        cmd = "python3 -c " + shlex.quote(code)
        return self.backend.execute(self.source, cmd, timeout_s=timeout, allow_write=allow_write)

    def test_native_runs_unittest_with_concrete_exit_code(self):
        (self.workspace / "test_sample.py").write_text(
            "import unittest\nclass Sample(unittest.TestCase):\n"
            "    def test_answer(self):\n        self.assertEqual(6 * 7, 42)\n"
        )
        output, evidence = self.backend.execute(self.source, "python3 -m unittest -v test_sample")
        self.assertTrue(evidence["executed"], output)
        self.assertEqual(evidence["exit_code"], 0, output)
        self.assertEqual(evidence["backend"], "native")
        self.assertIn("Ran 1 test", output)

    def test_native_hides_credentials_and_denies_outside_reads_and_writes(self):
        fake_secret = self.root / ".ssh" / "synthetic"
        fake_secret.parent.mkdir()
        fake_secret.write_text("secret-fixture")
        (self.workspace / ".env").write_text("workspace-secret-fixture")
        destination = self.root / "outside.txt"
        code = (
            "from pathlib import Path\n"
            f"for path in [{str(fake_secret)!r}, '.env']:\n"
            "    try:\n        Path(path).read_text()\n    except OSError: pass\n"
            "    else: raise RuntimeError('read unexpectedly allowed')\n"
            f"for path in [{str(destination)!r}, 'write.txt']:\n"
            "    try:\n        Path(path).write_text('fixture')\n    except OSError: pass\n"
            "    else: raise RuntimeError('write unexpectedly allowed')\n"
            "print('denied by filesystem policy')\n"
        )
        output, evidence = self.python(code)
        self.assertEqual(evidence["exit_code"], 0, output)
        self.assertIn("denied by filesystem policy", output)
        self.assertFalse(destination.exists())
        self.assertFalse((self.workspace / "write.txt").exists())

    def test_native_network_and_timeout_are_restricted(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            code = (
                "import socket\n"
                f"try:\n    socket.create_connection(('127.0.0.1', {listener.getsockname()[1]}), timeout=0.5)\n"
                "except OSError: print('network blocked')\n"
                "else: raise RuntimeError('network unexpectedly allowed')"
            )
            output, evidence = self.python(code)
        self.assertEqual(evidence["exit_code"], 0, output)
        self.assertIn("network blocked", output)
        output, evidence = self.python("while True: pass", timeout=1)
        self.assertTrue(evidence["executed"], output)
        self.assertTrue(evidence["timed_out"], output)

    @unittest.skipUnless(sys.platform == "darwin", "Seatbelt-specific process lifetime policy")
    def test_seatbelt_rejects_starting_any_child_process(self):
        script = (
            "import subprocess\n"
            "try:\n    subprocess.run(['/usr/bin/true'], check=True)\n"
            "except OSError: print('child process denied')\n"
            "else: raise RuntimeError('child process unexpectedly started')"
        )
        output, evidence = self.python(script)
        self.assertEqual(evidence["exit_code"], 0, output)
        self.assertIn("child process denied", output)

    def test_writable_native_snapshot_is_disposable(self):
        output, evidence = self.python(
            "from pathlib import Path; Path('fixture').write_text('ok'); print(Path('fixture').read_text())",
            allow_write=True,
        )
        self.assertEqual(evidence["exit_code"], 0, output)
        self.assertFalse((self.workspace / "fixture").exists())

    def test_native_offline_curl_or_dns_failure_adds_actionable_hint(self):
        output, evidence = self.python(
            "import sys; print('curl: (6) Could not resolve host: ipinfo.io'); sys.exit(6)"
        )
        self.assertEqual(evidence["exit_code"], 6, output)
        self.assertIn("命令沙箱默认断网", output)
        self.assertIn("request_missing_input", output)


class SandboxRouterTest(unittest.TestCase):
    def test_microvm_receipt_has_real_output_and_no_os_bridge(self):
        backend = build_command_sandbox("microvm")
        available, detail = backend.is_available()
        if not available:
            self.skipTest(detail)
        with TemporaryDirectory() as directory:
            workspace = WorkspaceFiles(Path(directory))
            (Path(directory) / "values.json").write_text("[7, 8, 9]")
            script = 'import json; print(sum(json.loads(open("values.json").read())))'
            output, evidence = backend.execute(workspace, "python3 -c " + shlex.quote(script))
            self.assertEqual(evidence["exit_code"], 0, output)
            self.assertEqual(evidence["backend"], "microvm")
            self.assertIn("24", output)
            script = 'print(open("/etc/hosts").read())'
            output, evidence = backend.execute(workspace, "python3 -c " + shlex.quote(script))
            self.assertNotEqual(evidence["exit_code"], 0, output)
            output, evidence = backend.execute(workspace, "python3 -c 'import socket; socket.socket()'")
            self.assertFalse(evidence["executed"], output)

    @unittest.skipUnless(sys.platform == "darwin", "requires real host Python command lookup")
    def test_auto_does_not_translate_versioned_python_or_separate_shell_lines(self):
        backend = build_command_sandbox("auto")
        with TemporaryDirectory() as directory:
            for script in ("python3.99 -c 'print(42)'", "python3\n-c 'print(42)'"):
                with self.subTest(script=script):
                    output, evidence = backend.execute(WorkspaceFiles(Path(directory)), script)
                    self.assertNotEqual(evidence["exit_code"], 0, output)
                    self.assertNotEqual(evidence.get("backend"), "microvm")
    def test_auto_fails_closed_when_native_backend_is_unavailable(self):
        with TemporaryDirectory() as directory, patch("sys.platform", "unsupported"), patch.dict(
            os.environ, {"PATH": ""},
        ):
            output, evidence = build_command_sandbox("auto").execute(WorkspaceFiles(Path(directory)), "touch created")
            self.assertFalse(evidence["executed"], output)
            self.assertFalse((Path(directory) / "created").exists())

    def test_snapshot_excludes_common_build_and_cache_directories(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "build.rs").write_text("fn main() {}", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
            for rel in (
                "desktop/src-tauri/target/release/huge.bin",
                "desktop/src-tauri/engine/python/lib.bin",
                "web/dist/bundle.js",
                ".next/cache/chunk.js",
                "venv/bin/python",
                "build/output.o",
                "coverage/index.html",
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"x" * 1024)
            with WorkspaceFiles(root).snapshot() as snap:
                self.assertTrue((snap / "build.rs").is_file())
                self.assertTrue((snap / "src" / "app.py").is_file())
                self.assertFalse((snap / "desktop" / "src-tauri" / "target").exists())
                self.assertFalse((snap / "desktop" / "src-tauri" / "engine").exists())
                self.assertFalse((snap / "web" / "dist").exists())
                self.assertFalse((snap / ".next").exists())
                self.assertFalse((snap / "venv").exists())
                self.assertFalse((snap / "build").exists())
                self.assertFalse((snap / "coverage").exists())
