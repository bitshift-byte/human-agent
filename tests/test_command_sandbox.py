from __future__ import annotations

import os
import shlex
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools


def invoke(tools, name: str, **args):
    return tools[name].invoke({"type": "tool_call", "id": "test-call", "name": name, "args": args})


class WorkspaceToolBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)

    def tools(self, kind: str = "engineering", **kwargs):
        return {tool.name: tool for tool in build_workspace_tools(self.workspace, kind, **kwargs)}

    def test_no_docker_refuses_without_running_the_command(self) -> None:
        marker = self.workspace / "host-marker.txt"
        command = f"printf 'ordinary temporary test file' > {shlex.quote(str(marker))}"
        with patch("shutil.which", return_value=None):
            result = invoke(self.tools(), "run_workspace_command", command=command)
        self.assertEqual(result.artifact, {"executed": False, "exit_code": None, "command": command})
        self.assertFalse(marker.exists())

    def test_unavailable_docker_engine_refuses_before_launch(self) -> None:
        docker_module = "human_agent.adapters.subagent_runtime.command_sandbox.docker"
        with patch("shutil.which", return_value="/usr/local/bin/docker"), patch(
            docker_module + "._docker_ready", side_effect=subprocess.TimeoutExpired("docker info", 5),
        ), patch(docker_module + "._read_output") as launch:
            result = invoke(self.tools(), "run_workspace_command", command="printf 'hello'")
        launch.assert_not_called()
        self.assertEqual(result.artifact, {"executed": False, "exit_code": None, "command": "printf 'hello'"})

    def test_tool_reports_authorizer_denial_before_starting_docker(self) -> None:
        with patch("shutil.which") as which:
            result = invoke(
                self.tools(can_run_command=lambda command: "请先批准本次命令"),
                "run_workspace_command",
                command="printf 'hello'",
            )
        which.assert_not_called()
        self.assertIn("请先批准本次命令", result.content)
        self.assertFalse(result.artifact["executed"])

    def test_protected_state_is_unavailable_to_list_search_read_and_write(self) -> None:
        hidden = (
            ".env", "nested/.env.local", ".git/config", "data/brain.db", "data/brain.db-wal",
            "data/logs/supervisor.log", "data/logs/neural_events.jsonl", "data/logs/.sleep_cursor",
            "data/logs/task_a_react_trace.json", "data/special.store-shm",
        )
        for filename in hidden:
            path = self.workspace / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("internal fixture", encoding="utf-8")
        tools = self.tools(protected_paths=(self.workspace / "data/special.store",))
        for rel_path in hidden:
            with self.subTest(rel_path=rel_path):
                read = invoke(tools, "read_file_slice", rel_path=rel_path)
                self.assertEqual(read.status, "error")
                search = invoke(tools, "rg_search", pattern="internal fixture", rel_path=rel_path)
                self.assertEqual(search.status, "error")
                listed = invoke(tools, "list_workspace_dir", rel_path=str(Path(rel_path).parent))
                self.assertNotIn(Path(rel_path).name, listed.content)
                written = invoke(tools, "write_workspace_file", rel_path=rel_path, content="replace fixture")
                self.assertEqual(written.status, "error")
                self.assertEqual((self.workspace / rel_path).read_text(encoding="utf-8"), "internal fixture")
        self.assertNotIn("internal fixture", invoke(tools, "rg_search", pattern="internal fixtur[e]").content)
        with patch("shutil.which", return_value=None):
            self.assertNotIn("internal fixture", invoke(tools, "rg_search", pattern="internal fixtur[e]").content)

    def test_normal_source_and_report_paths_remain_accessible(self) -> None:
        tools = self.tools()
        for rel_path in ("src/程序.py", "data/logs/task_a_report.md"):
            with self.subTest(rel_path=rel_path):
                written = invoke(tools, "write_workspace_file", rel_path=rel_path, content="工作区样例")
                self.assertEqual(written.status, "success")
                read = invoke(tools, "read_file_slice", rel_path=rel_path)
                self.assertEqual(read.status, "success")
                self.assertIn("工作区样例", read.content)
                search = invoke(tools, "rg_search", pattern="工作区样例")
                self.assertIn(rel_path, search.content)

    def test_application_workspace_write_root_only_allows_artifacts(self) -> None:
        app = self.workspace / "app"
        app.mkdir()
        (app / "index.html").write_text("Dashboard fixture", encoding="utf-8")
        (self.workspace / "output-alias").symlink_to(app, target_is_directory=True)
        tools = self.tools(write_roots=(Path("artifacts"), Path("output-alias")))
        self.assertEqual(invoke(tools, "read_file_slice", rel_path="app/index.html").status, "success")
        for path in ("app/index.html", "output-alias/index.html"):
            result = invoke(tools, "write_workspace_file", rel_path=path, content="Test report")
            self.assertEqual(result.status, "error")
        self.assertEqual((app / "index.html").read_text(encoding="utf-8"), "Dashboard fixture")
        self.assertEqual(
            invoke(tools, "write_workspace_file", rel_path="artifacts/report.md", content="Test report").status,
            "success",
        )

    def test_workspace_uses_regular_files_without_link_aliases(self) -> None:
        state = self.workspace / ".env"
        state.write_text("internal fixture", encoding="utf-8")
        (self.workspace / "alias.txt").symlink_to(state)
        (self.workspace / "same-file.txt").hardlink_to(state)
        tools = self.tools()
        for rel_path in ("alias.txt", "same-file.txt"):
            with self.subTest(rel_path=rel_path):
                self.assertEqual(invoke(tools, "read_file_slice", rel_path=rel_path).status, "error")
                self.assertEqual(
                    invoke(tools, "write_workspace_file", rel_path=rel_path, content="changed").status,
                    "error",
                )
                self.assertNotIn(rel_path, invoke(tools, "list_workspace_dir").content)
        self.assertEqual(state.read_text(encoding="utf-8"), "internal fixture")

    def test_web_read_requires_explicit_public_url(self) -> None:
        url = "https://example.org/source"
        tools = self.tools("research", allowed_web_urls=(url,))
        with patch("socket.getaddrinfo", return_value=[]) as resolve:
            self.assertEqual(invoke(tools, "fetch_webpage_text", url="https://example.org/other").status, "error")
            resolve.assert_not_called()
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with patch("socket.getaddrinfo", return_value=private), patch("httpx.Client") as client:
            self.assertEqual(invoke(tools, "fetch_webpage_text", url=url).status, "error")
            client.assert_not_called()

    def test_web_read_pins_approved_address_and_declines_redirect(self) -> None:
        url = "https://example.org/source"
        address = "93.184.215.14"
        tools = self.tools("research", allowed_web_urls=(url,))
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        real_client = httpx.Client
        for status in (200, 302):
            requests: list[httpx.Request] = []

            def respond(request: httpx.Request) -> httpx.Response:
                requests.append(request)
                return httpx.Response(status, text="<p>Approved reference</p>", headers={"Location": "/other"})

            def client_for_test(**kwargs) -> httpx.Client:
                return real_client(transport=httpx.MockTransport(respond), **kwargs)

            with self.subTest(status=status), patch("socket.getaddrinfo", return_value=records), patch(
                "httpx.Client", side_effect=client_for_test,
            ):
                result = invoke(tools, "fetch_webpage_text", url=url)
                self.assertEqual(result.status, "success" if status == 200 else "error")
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0].url.host, address)
                self.assertEqual(requests[0].headers["Host"], "example.org")
                self.assertEqual(requests[0].extensions["sni_hostname"], "example.org")
                if status == 200:
                    self.assertEqual(result.content, "Approved reference")


@unittest.skipUnless(os.environ.get("HUMAN_AGENT_TEST_DOCKER") == "1", "live Docker smoke test")
class LiveCommandSandboxTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        self.tools = {tool.name: tool for tool in build_workspace_tools(self.workspace, "engineering")}
        self.prefix = f"human-agent-test-{uuid4().hex[:10]}-"

    def run_command(self, command: str):
        with patch("human_agent.adapters.subagent_runtime.command_sandbox.docker.NAME_PREFIX", self.prefix):
            return invoke(self.tools, "run_workspace_command", command=command)

    def assert_no_containers(self) -> None:
        containers = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"name={self.prefix}"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(containers.stdout.strip(), "")

    def test_live_container_reads_snapshot_with_restricted_resources(self) -> None:
        source = self.workspace / "source.txt"
        source.write_text("source fixture", encoding="utf-8")
        (self.workspace / ".env").write_text("internal fixture", encoding="utf-8")
        (self.workspace / ".git").mkdir()
        (self.workspace / "data").mkdir()
        (self.workspace / "data" / "brain.db").touch()
        program = """
import errno, os, socket
from pathlib import Path
assert os.getuid() != 0
assert set(name for _, name in socket.if_nameindex()) == {"lo"}
status = Path("/proc/self/status").read_text()
assert next(line for line in status.splitlines() if line.startswith("NoNewPrivs:")).split()[-1] == "1"
assert int(next(line for line in status.splitlines() if line.startswith("CapEff:")).split()[-1], 16) == 0
assert "ro" in next(line for line in Path("/proc/mounts").read_text().splitlines() if line.split()[1] == "/").split()[3].split(",")
limits = Path("/sys/fs/cgroup")
if (limits / "pids.max").is_file():
    assert (limits / "pids.max").read_text().strip() == "64"
    assert (limits / "memory.max").read_text().strip() == str(256 * 1024 ** 2)
    quota, period = (limits / "cpu.max").read_text().split()
    assert int(quota) == int(period)
assert not any(Path(name).exists() for name in (".env", ".git", "data/brain.db"))
assert "HUMAN_AGENT_TEST_HOST_SECRET" not in os.environ
assert Path("source.txt").read_text() == "source fixture"
try:
    Path("source.txt").write_text("container temporary change")
except OSError as exc:
    assert exc.errno == errno.EROFS
else:
    raise AssertionError("snapshot is writable")
Path("/tmp/container-fixture.txt").write_text("scratch fixture")
print("sandbox checks completed")
"""
        with patch.dict(os.environ, {"HUMAN_AGENT_TEST_HOST_SECRET": "temporary fixture"}):
            result = self.run_command(f"python -c {shlex.quote(program)}")
        self.assertTrue(result.artifact["executed"], result.content)
        self.assertEqual(result.artifact["exit_code"], 0, result.content)
        self.assertIn("sandbox checks completed", result.content)
        self.assertEqual(source.read_text(encoding="utf-8"), "source fixture")
        self.assert_no_containers()

    def test_live_container_reports_nonzero_exit_and_keeps_original_command(self) -> None:
        command = "  printf 'command fixture\\n' >&2\nexit 7  "
        result = self.run_command(command)
        self.assertEqual(result.artifact, {"executed": True, "exit_code": 7, "command": command}, result.content)
        self.assertIn("command fixture", result.content)
        self.assert_no_containers()

    def test_live_container_cleans_up_after_timeout(self) -> None:
        with patch("human_agent.adapters.subagent_runtime.command_sandbox.docker.COMMAND_TIMEOUT", 1):
            result = self.run_command("sleep 5")
        self.assertTrue(result.artifact["executed"], result.content)
        self.assertEqual(result.artifact["exit_code"], 124, result.content)
        self.assert_no_containers()


if __name__ == "__main__":
    unittest.main()
