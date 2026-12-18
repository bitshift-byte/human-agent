from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import tomllib
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from human_agent.adapters.credentials import RuntimeSettingsStore
from human_agent.bootstrap import assemble_system
from human_agent.bootstrap.paths import DesktopPaths


class Credentials:
    def __init__(self):
        self.values = {}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        if value is None:
            self.values.pop(name, None)
        else:
            self.values[name] = value


class DesktopSettingsTest(unittest.TestCase):
    def test_workspace_only_setup_survives_restart_and_accepts_a_model_later(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = DesktopPaths.open(root / "app")
            workspace = root / "project"
            workspace.mkdir()
            credentials = Credentials()
            store = RuntimeSettingsStore(data.configuration, credentials)
            self.assertFalse(store.read_public()["configured"])
            with self.assertRaisesRegex(ValueError, "分开"):
                store.save({"workspace": str(data.root)})

            saved = store.save({"workspace": str(workspace), "peer_mode": "disabled"})
            self.assertTrue(saved["configured"])
            self.assertTrue(saved["restart_required"])
            self.assertEqual(saved["model"], "")
            self.assertFalse(saved["api_key_configured"])
            self.assertEqual(credentials.values, {})

            reopened = RuntimeSettingsStore(data.configuration, credentials)
            self.assertTrue(reopened.read_public()["configured"])
            self.assertIsNone(reopened.active()[1])
            self.assertEqual(reopened.save({"sandbox": "native"})["sandbox"], "native")
            with self.assertRaisesRegex(ValueError, "模型名称"):
                reopened.save({"base_url": "http://127.0.0.1:11434/v1", "model": " "})
            with self.assertRaisesRegex(ValueError, "API Key"):
                reopened.save({"base_url": "https://example.test/v1", "model": "demo"})
            self.assertTrue(reopened.read_public()["configured"])
            updated = reopened.save({
                "base_url": "https://example.test/v1", "model": "demo", "api_key": "later-secret",
            })
            self.assertTrue(updated["api_key_configured"])
            self.assertEqual(updated["workspace"], str(workspace.resolve()))
            self.assertEqual(updated["peer_mode"], "disabled")
            self.assertEqual(reopened.active()[1], "later-secret")
            self.assertNotIn("later-secret", data.configuration.read_text())
            self.assertTrue(reopened.save({"clear_api_key": True})["configured"])
            self.assertIsNone(reopened.active()[1])

    def test_deferring_model_does_not_reactivate_a_key_left_by_an_old_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = DesktopPaths.open(root / "app")
            workspace = root / "project"
            workspace.mkdir()
            credentials = Credentials()
            store = RuntimeSettingsStore(data.configuration, credentials)
            store.save({"workspace": str(workspace), "api_key": "previous-secret"})
            data.configuration.unlink()
            self.assertIsNone(store.active()[1])
            store.save({"workspace": str(workspace)})
            self.assertIsNone(store.active()[1])
            self.assertIn("previous-secret", credentials.values.values())
            local = store.save({"base_url": "http://127.0.0.1:11434/v1", "model": "local-demo"})
            self.assertTrue(local["configured"])
            self.assertTrue(store.is_local_model(store.active()[0]))
            self.assertFalse(local["api_key_configured"])

    def test_returning_to_a_saved_provider_after_clearing_another_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = DesktopPaths.open(root / "app")
            workspace = root / "project"
            workspace.mkdir()
            store = RuntimeSettingsStore(data.configuration, Credentials())
            first = store.save({"workspace": str(workspace), "api_key": "first-key"})
            store.save({"base_url": "https://second.test/v1", "api_key": "second-key"})
            store.save({"clear_api_key": True})
            store.save({"base_url": first["base_url"]})
            self.assertEqual(store.active()[1], "first-key")

    def test_desktop_lock_covers_runtime_and_bundled_extras(self):
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        lock = (root / "desktop/scripts/requirements.lock").read_text(encoding="utf-8")
        pinned = {}
        for line in lock.splitlines():
            if line and line[0].isalnum() and "==" in line:
                name, version = line.split()[0].split("==")
                pinned[canonicalize_name(name)] = version.rstrip(";")
        extras = project["optional-dependencies"]
        for raw in project["dependencies"] + extras["desktop"] + extras["microvm"]:
            requirement = Requirement(raw)
            with self.subTest(package=requirement.name):
                version = pinned.get(canonicalize_name(requirement.name))
                self.assertIsNotNone(version, f"Desktop lock missing {requirement.name}")
                self.assertIn(version, requirement.specifier)

    def test_configuration_is_atomic_and_credentials_are_absent_from_disk_and_responses(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            workspace = temp / "project"
            workspace.mkdir()
            data = DesktopPaths.open(temp / "app")
            credentials = Credentials()
            store = RuntimeSettingsStore(data.configuration, credentials)
            saved = store.save({
                "workspace": str(workspace), "base_url": "https://example.test/v1", "model": "fixture",
                "api_key": "synthetic-for-keyring", "sandbox": "native", "peer_mode": "disabled",
            })
            self.assertTrue(saved["configured"])
            self.assertTrue(saved["restart_required"])
            self.assertNotIn("synthetic-for-keyring", json.dumps(saved))
            self.assertNotIn("synthetic-for-keyring", data.configuration.read_text())
            self.assertEqual(store.active()[1], "synthetic-for-keyring")
            before = data.configuration.read_bytes()
            with self.assertRaises(ValueError):
                store.save({"base_url": "http://remote.example.test/v1", "api_key": "other"})
            self.assertEqual(data.configuration.read_bytes(), before)
            with self.assertRaisesRegex(ValueError, "服务地址已变更"):
                store.save({"base_url": "https://new-fixture.test/v1"})
            self.assertEqual(store.active()[1], "synthetic-for-keyring")

    def test_interrupted_provider_switch_does_not_send_new_secret_to_previous_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = DesktopPaths.open(root / "app")
            workspace = root / "project"
            workspace.mkdir()
            store = RuntimeSettingsStore(data.configuration, Credentials())
            store.save({"workspace": str(workspace), "base_url": "https://first.test/v1", "api_key": "fixture-one"})
            with patch.object(store, "_write_config", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                store.save({"base_url": "https://second.test/v1", "api_key": "fixture-two"})
            config, key, _ = store.active()
            self.assertEqual(config.base_url, "https://first.test/v1")
            self.assertEqual(key, "fixture-one")

    def test_setup_never_exposes_subdirectories_of_app_data_or_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = DesktopPaths.open(root / "private")
            nested = data.root / "private-keys"
            installed = root / "installation"
            nested.mkdir()
            installed.mkdir()
            (installed / "application").mkdir()
            (installed / "python").mkdir()
            store = RuntimeSettingsStore(data.configuration, Credentials(), installed_app=installed)
            for forbidden in (root, data.root, nested, installed, installed / "application", installed / "python"):
                with self.subTest(forbidden=forbidden), self.assertRaisesRegex(ValueError, "分开"):
                    store.save({"workspace": str(forbidden), "base_url": "http://127.0.0.1:11434/v1"})
            data.configuration.write_text(json.dumps({
                "workspace": str(installed / "python"), "base_url": "http://127.0.0.1:11434/v1", "model": "fixture",
            }), encoding="utf-8")
            self.assertFalse(store.read_public()["configured"])
            self.assertIsNone(store.configured_workspace(store.active()[0]))
            fallback = data.root / "workspace"
            fallback.symlink_to(installed, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "符号链接"):
                _ = data.workspace_during_setup


class DesktopHTTPTest(unittest.IsolatedAsyncioTestCase):
    async def test_embedded_engine_exits_when_the_desktop_shell_pipe_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            data = DesktopPaths.open(Path(directory) / "app")
            root = Path(__file__).resolve().parents[1]
            env = {key: value for key, value in os.environ.items() if not key.startswith("HUMAN_AGENT_")}
            env.update({
                "HUMAN_AGENT_DESKTOP": "1", "HUMAN_AGENT_DESKTOP_DATA_DIR": str(data.root),
                "HUMAN_AGENT_AUTH_TOKEN": "7b" * 32, "HUMAN_AGENT_DESKTOP_PARENT_PIPE": "1",
            })
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-u", str(root / "run.py"), cwd=root, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                ready = await asyncio.wait_for(child.stdout.readline(), 25)
                self.assertTrue(ready.startswith(b"HA_DESKTOP_READY "), ready)
                reader, writer = await asyncio.open_connection("127.0.0.1", int(ready.split()[-1]))
                try:
                    writer.write(b"GET /api/state HTTP/1.1\r\n")
                    await writer.drain()
                    with self.assertRaises(TimeoutError):
                        await asyncio.wait_for(reader.read(1), 0.15)
                    child.stdin.close()
                    await asyncio.wait_for(child.wait(), 10)
                    self.assertEqual(await asyncio.wait_for(reader.read(1), 1), b"")
                finally:
                    writer.close()
                    await writer.wait_closed()
                self.assertEqual(child.returncode, 0, await child.stderr.read())
                with closing(sqlite3.connect(data.brain)) as connection:
                    self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                wal = data.brain.with_suffix(".db-wal")
                self.assertTrue(not wal.exists() or wal.stat().st_size == 0)
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.wait()

    async def test_token_covers_json_events_artifacts_settings_and_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            data = DesktopPaths.open(temp / "app")
            workspace = temp / "work"
            workspace.mkdir()
            token = "7a" * 32
            stop = asyncio.Event()
            settings = RuntimeSettingsStore(data.configuration, Credentials())
            with patch.dict("os.environ", {"HUMAN_AGENT_ENABLE_CLI_ORGANS": "0", "HUMAN_AGENT_SPACE_MODE": "disabled"}):
                bundle = assemble_system(workspace, db_path=data.brain, port=0,
                                         desktop_paths=data, runtime_settings=settings, auth_token=token, shutdown=stop.set)
            self.addCleanup(bundle.telemetry.close)
            self.addCleanup(bundle.store.close)
            url = await bundle.dashboard.start()
            try:
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=5) as client:
                    for endpoint in (
                        "/api/state", "/api/events", "/api/workspace/events", "/api/task-files/fixture/0",
                        "/api/settings/runtime", "/api/system/notifications",
                    ):
                        response = await client.get(endpoint)
                        self.assertEqual(response.status_code, 401, endpoint)
                    response = await client.get("/api/state", headers={"X-HA-Desktop-Token": "incorrect"})
                    self.assertEqual(response.status_code, 401)
                    headers = {"X-HA-Desktop-Token": token}
                    settings_response = await client.get("/api/settings/runtime", headers=headers)
                    self.assertEqual(settings_response.status_code, 200)
                    async with client.stream("GET", "/api/workspace/events", headers=headers) as response:
                        self.assertEqual(response.status_code, 200)
                        self.assertIn("snapshot", await anext(response.aiter_lines()))
                    with (workspace / "report.bin").open("wb") as artifact:
                        artifact.truncate(64 * 1024 * 1024 + 1)
                    with patch.object(bundle.brain, "get_task_artifact", return_value="report.bin"):
                        response = await client.get("/api/task-files/fixture/0", headers=headers)
                        self.assertEqual(response.status_code, 413)
                    response = await client.post("/api/system/shutdown")
                    self.assertEqual(response.status_code, 401)
                    self.assertFalse(stop.is_set())
                    response = await client.post("/api/system/shutdown", headers=headers)
                    self.assertEqual(response.status_code, 200)
                    await asyncio.wait_for(stop.wait(), 1)
                self.assertTrue(data.brain.is_file())
                self.assertFalse((workspace / "data").exists())
            finally:
                await bundle.dashboard.stop()
