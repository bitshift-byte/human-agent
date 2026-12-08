"""Integration coverage for the Bubblewrap filesystem and network namespaces."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from human_agent.adapters.subagent_runtime.command_sandbox import linux_native


class BubblewrapSandboxTests(unittest.TestCase):
    def test_executable_selection_ignores_untrusted_path(self):
        with TemporaryDirectory() as temp:
            candidate = Path(temp) / "bwrap"
            candidate.write_text("#!/bin/sh\nexit 0\n")
            candidate.chmod(0o755)
            with patch.dict(os.environ, {"PATH": temp}), patch.object(
                linux_native, "_PACKAGED_BWRAP", Path(temp) / "absent",
            ), patch.object(linux_native, "_SYSTEM_BWRAP", ()):
                self.assertEqual(list(linux_native._trusted_bwraps()), [])

    def test_uses_system_bwrap_when_packaged_probe_is_blocked(self):
        packaged, system = Path("/bundle/bin/bwrap"), Path("/usr/bin/bwrap")
        probe_results = [
            subprocess.CompletedProcess([str(packaged)], 1, stderr=b"User namespace denied"),
            subprocess.CompletedProcess([str(system)], 0, stderr=b""),
        ]
        with (
            patch.object(sys, "platform", "linux"),
            patch.object(os, "geteuid", return_value=501, create=True),
            patch.object(linux_native, "_trusted_bwraps", return_value=iter((packaged, system))),
            patch.object(linux_native, "command_line", side_effect=lambda binary, *args, **kwargs: [str(binary)]),
            patch.object(subprocess, "run", side_effect=probe_results) as run,
        ):
            self.assertEqual(linux_native.select_bwrap(), (system, "Linux Bubblewrap"))
            self.assertEqual([call.args[0] for call in run.call_args_list], [[str(packaged)], [str(system)]])

    @unittest.skipUnless(sys.platform == "linux", "Requires Linux namespaces")
    def test_host_fixtures_are_inaccessible_and_temporary_writes_are_private(self):
        binary, reason = linux_native.select_bwrap()
        if binary is None:
            self.skipTest(reason)
        with TemporaryDirectory() as temp, socket.socket() as host_server:
            root = Path(temp)
            snapshot = root / "snapshot"
            scratch = root / "scratch"
            snapshot.mkdir()
            scratch.mkdir()
            (snapshot / "fixture.txt").write_text("workspace fixture")
            private = root / ".env"
            private.write_text("PRIVATE_FIXTURE=not visible")
            host_server.bind(("127.0.0.1", 0))
            host_server.listen(1)
            port = host_server.getsockname()[1]
            script = (
                "from pathlib import Path\n"
                "import os, socket\n"
                "assert Path('fixture.txt').read_text() == 'workspace fixture'\n"
                f"assert not Path({str(private)!r}).exists()\n"
                "assert not Path('readonly.txt').exists()\n"
                "try:\n    Path('readonly.txt').write_text('fixture')\n"
                "except OSError: pass\n"
                "else: raise AssertionError('workspace unexpectedly writable')\n"
                "Path('/tmp/ha-test.txt').write_text('scratch fixture')\n"
                f"try:\n    socket.create_connection(('127.0.0.1', {port}), timeout=0.25)\n"
                "except OSError: pass\n"
                "else: raise AssertionError('host loopback was accessible')\n"
                "assert os.environ.get('HA_TEST_SECRET') is None\n"
                "status = Path('/proc/self/status').read_text()\n"
                "assert 'CapEff:\\t0000000000000000' in status\n"
                "assert 'NoNewPrivs:\\t1' in status\n"
                "print('isolated')\n"
            )
            result = subprocess.run(
                linux_native.command_line(binary, snapshot, scratch, ["python3", "-c", script], allow_write=False),
                capture_output=True, text=True, timeout=10, env={"HA_TEST_SECRET": "synthetic"},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.strip(), "isolated")
            self.assertEqual(list(scratch.iterdir()), [])
            self.assertFalse((snapshot / "readonly.txt").exists())
