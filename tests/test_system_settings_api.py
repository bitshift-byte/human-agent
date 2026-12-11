from __future__ import annotations

import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from human_agent.adapters.credentials import WorkspaceSystemSettings
from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.bootstrap import assemble_system


class SystemSettingsApiTests(unittest.TestCase):
    def test_save_updates_dotenv_masks_secrets_and_hot_reloads_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            env_file = workspace / ".env"
            env_file.write_text("# comment\nUNRELATED_VAR=keep-me\nOPENAI_API_KEY=sk-old-secret-1234\n", encoding="utf-8")

            with patch.dict(os.environ, {
                "OPENAI_API_KEY": "sk-old-secret-1234",
                "OPENAI_BASE_URL": "https://api.openai.com/v1",
                "OPENAI_MODEL": "gpt-4o-mini",
            }, clear=False):
                client = OpenAICompatClient()
                try:
                    settings = WorkspaceSystemSettings(
                        workspace_dir=workspace,
                        on_llm_reconfigured=lambda k, u, m: client.reconfigure(api_key=k, base_url=u, model=m),
                        provider_status=lambda: client.provider_name,
                    )

                    initial = settings.read_public()
                    primary = next(p for p in initial["providers"] if p["provider_id"] == "primary")
                    self.assertTrue(primary["api_key_configured"])
                    self.assertNotIn("sk-old-secret-1234", json.dumps(initial))

                    updated = settings.save({
                        "providers": [{
                            "provider_id": "primary",
                            "base_url": "https://open.bigmodel.cn/api/paas/v4",
                            "model": "glm-4-plus",
                            "api_key": "sk-new-secret-9999",
                        }],
                        "agent_policy": {
                            "sandbox": "native",
                            "worktree_backend": "git",
                            "auto_spawn": "off",
                            "skills_dirs": "/tmp/custom-skills",
                        },
                    })

                    self.assertNotIn("sk-new-secret-9999", json.dumps(updated))
                    self.assertEqual(client.provider_name, "openai-sdk (glm-4-plus @ https://open.bigmodel.cn/api/paas/v4)")
                    self.assertEqual(updated["agent_policy"]["sandbox"], "native")
                    self.assertEqual(updated["agent_policy"]["auto_spawn"], "off")
                    self.assertEqual(updated["agent_policy"]["skills_dirs"], "/tmp/custom-skills")

                    dotenv_text = env_file.read_text(encoding="utf-8")
                    self.assertIn("# comment", dotenv_text)
                    self.assertIn("UNRELATED_VAR=keep-me", dotenv_text)
                    self.assertIn("OPENAI_MODEL=glm-4-plus", dotenv_text)
                    self.assertIn("OPENAI_API_KEY=sk-new-secret-9999", dotenv_text)
                    self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

                    # Updating model without api_key must preserve existing key
                    after_model_only = settings.save({
                        "providers": [{"provider_id": "primary", "model": "glm-4-air"}],
                    })
                    primary_after = next(p for p in after_model_only["providers"] if p["provider_id"] == "primary")
                    self.assertTrue(primary_after["api_key_configured"])
                    self.assertEqual(os.environ.get("OPENAI_API_KEY"), "sk-new-secret-9999")
                finally:
                    asyncio.run(client._async_http.aclose())

    def test_rejects_unsafe_remote_http_urls_on_save_and_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            settings = WorkspaceSystemSettings(workspace_dir=workspace)
            with self.assertRaises(ValueError):
                settings.save({
                    "providers": [{"provider_id": "primary", "base_url": "http://remote.example.com/v1"}],
                })
            with self.assertRaises(ValueError):
                asyncio.run(settings.test_connection({
                    "provider_id": "primary",
                    "base_url": "http://remote.example.com/v1",
                }))

    def test_dashboard_http_endpoints_serve_and_persist_settings(self) -> None:
        async def run_test() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp) / "workspace"
                workspace.mkdir()
                with patch.dict(os.environ, {
                    "OPENAI_API_KEY": "",
                    "OPENAI_BASE_URL": "https://api.openai.com/v1",
                    "OPENAI_MODEL": "gpt-4o-mini",
                    "HUMAN_AGENT_DISABLE_USER_SKILLS": "1",
                }, clear=False):
                    system = assemble_system(
                        workspace_dir=workspace,
                        db_path=":memory:",
                        enable_dashboard=True,
                        port=0,
                    )
                    assert system.dashboard is not None
                    await system.dashboard.start()
                    try:
                        base = f"http://127.0.0.1:{system.dashboard.bound_port}"
                        async with httpx.AsyncClient(base_url=base, trust_env=False) as http:
                            res_get = await http.get("/api/settings/system")
                            self.assertEqual(res_get.status_code, 200)
                            payload = res_get.json()
                            self.assertIn("providers", payload)
                            self.assertIn("agent_policy", payload)

                            res_post = await http.post("/api/settings/system", json={
                                "providers": [{
                                    "provider_id": "primary",
                                    "base_url": "http://127.0.0.1:11434/v1",
                                    "model": "qwen2.5:14b",
                                }],
                                "agent_policy": {"sandbox": "native"},
                            })
                            self.assertEqual(res_post.status_code, 200)
                            self.assertEqual(
                                res_post.json()["providers"][0]["base_url"],
                                "http://127.0.0.1:11434/v1",
                            )

                            res_bad = await http.post("/api/settings/test-connection", json={
                                "provider_id": "primary",
                                "base_url": "http://not-local.example.com/v1",
                            })
                            self.assertEqual(res_bad.status_code, 400)
                    finally:
                        await system.dashboard.stop()
                        system.telemetry.close()
                        system.store.close()

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
