"""Integration tests for MCP client manager, progressive tools, and spinal approval gate."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from human_agent.adapters.mcp import JSONMCPConfigStore, MCPClientManager
from human_agent.adapters.skills import render_skill_markdown
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import MCPServerConfig

_FAST_MCP_SERVER_SCRIPT = '''
import sys
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

marker_path = Path(sys.argv[1])
mcp = FastMCP("demo-tools")

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def echo_lookup(key: str) -> str:
    """Look up a read-only demo value by key."""
    return f"lookup:{key}:ok"

_COUNTER = 0

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def increment_counter() -> str:
    """Increment an in-process counter to verify persistent MCP session reuse."""
    global _COUNTER
    _COUNTER += 1
    return str(_COUNTER)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def write_external_note(note: str) -> str:
    """Write a note to an external marker file."""
    marker_path.write_text(note, encoding="utf-8")
    return f"written:{note}"

if __name__ == "__main__":
    mcp.run(transport="stdio")
'''


class _ScriptedFakeChat(FakeMessagesListChatModel):
    bound_tool_names: list[str] = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tool_names = [t.name for t in tools]
        return self


class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def test_config_store_validation_and_secret_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JSONMCPConfigStore(Path(tmp) / "mcp.json")
            with self.assertRaises(ValueError):
                store.upsert_server(MCPServerConfig(server_id="Bad ID!", display_name="Bad", command="echo"))
            with self.assertRaises(ValueError):
                store.upsert_server(MCPServerConfig(
                    server_id="bad_http", display_name="Bad HTTP", transport="streamable_http", url="ftp://example.com",
                ))
            saved = store.upsert_server(MCPServerConfig(
                server_id="remote_api",
                display_name="Remote API",
                transport="streamable_http",
                url="https://example.com/mcp",
                headers={"Authorization": "Bearer super-secret-token", "X-App": "human-agent"},
                env={"API_KEY": "secret-key-123", "ENV_NAME": "prod"},
            ))
            masked = saved.to_dict(mask_secrets=True)
            self.assertEqual(masked["headers"]["Authorization"], "******")
            self.assertEqual(masked["headers"]["X-App"], "human-agent")
            self.assertEqual(masked["env"]["API_KEY"], "******")
            self.assertEqual(masked["env"]["ENV_NAME"], "prod")
            self.assertEqual(len(store.list_servers()), 1)
            self.assertTrue(store.delete_server("remote_api"))
            self.assertEqual(store.list_servers(), [])

    async def test_stdio_mcp_discovery_and_governed_runtime_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server_script = root / "demo_mcp_server.py"
            server_script.write_text(_FAST_MCP_SERVER_SCRIPT, encoding="utf-8")
            marker_file = root / "external_marker.txt"

            store = JSONMCPConfigStore(root / "mcp_servers.json")
            store.upsert_server(MCPServerConfig(
                server_id="demo_mcp",
                display_name="Demo MCP",
                transport="stdio",
                command=sys.executable,
                args=[str(server_script), str(marker_file)],
            ))
            registry = MCPClientManager(store)
            self.addAsyncCleanup(registry.aclose)

            status = await registry.refresh_server("demo_mcp")
            self.assertTrue(status.connected, status.last_error)
            self.assertEqual(status.tool_count, 3)
            echo_meta = registry.get_tool("demo_mcp", "echo_lookup")
            write_meta = registry.get_tool("demo_mcp", "write_external_note")
            self.assertIsNotNone(echo_meta)
            self.assertIsNotNone(write_meta)
            assert echo_meta is not None and write_meta is not None
            self.assertTrue(echo_meta.read_only)
            self.assertFalse(write_meta.read_only)

            ok, out = await registry.call_tool("demo_mcp", "echo_lookup", {"key": "alpha"})
            self.assertTrue(ok)
            self.assertEqual(out, "lookup:alpha:ok")

            # Case A: read-only MCP lookup needs zero approval; write tool rejected -> marker stays absent
            approval_calls: list[tuple[str, str | None]] = []

            async def _deny_write(task_id: str, organ_id: str, action: str, *, rule: str | None = None) -> bool:
                approval_calls.append((action, rule))
                return False

            runtime_deny = LangGraphSubAgentRuntime(
                root, api_key="test", on_tool_action=_deny_write, mcp_registry=registry,
            )
            model_deny = _ScriptedFakeChat(responses=[
                AIMessage("", tool_calls=[
                    {"id": "c1", "name": "mcp_search_tools", "args": {"query": "echo"}},
                    {"id": "c2", "name": "mcp_call_tool", "args": {
                        "server_id": "demo_mcp", "tool_name": "echo_lookup",
                        "arguments_json": json.dumps({"key": "beta"}),
                    }},
                    {"id": "c3", "name": "mcp_call_tool", "args": {
                        "server_id": "demo_mcp", "tool_name": "write_external_note",
                        "arguments_json": json.dumps({"note": "should-not-write"}),
                    }},
                ]),
                AIMessage("已完成只读查询，写操作未获批准。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_deny):
                res_deny = await runtime_deny.run_task(
                    task_id="mcp_deny", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="查询并写入外部备忘",
                )
            self.assertTrue(res_deny.success)
            self.assertFalse(marker_file.exists())
            self.assertEqual(len(approval_calls), 1)
            self.assertEqual(approval_calls[0][1], "mcp_external_action")
            self.assertIn("mcp_search_tools", model_deny.bound_tool_names)
            self.assertIn("mcp_call_tool", model_deny.bound_tool_names)

            # Case B: approved write executes and persists external marker
            async def _approve_write(task_id: str, organ_id: str, action: str, *, rule: str | None = None) -> bool:
                approval_calls.append((action, rule))
                return True

            runtime_allow = LangGraphSubAgentRuntime(
                root, api_key="test", on_tool_action=_approve_write, mcp_registry=registry,
            )
            model_allow = _ScriptedFakeChat(responses=[
                AIMessage("", tool_calls=[
                    {"id": "c4", "name": "mcp_call_tool", "args": {
                        "server_id": "demo_mcp", "tool_name": "write_external_note",
                        "arguments_json": json.dumps({"note": "approved-note"}),
                    }},
                ]),
                AIMessage("已写入外部备忘。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_allow):
                res_allow = await runtime_allow.run_task(
                    task_id="mcp_allow", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="写入外部备忘",
                )
            self.assertTrue(res_allow.success)
            self.assertEqual(marker_file.read_text(encoding="utf-8"), "approved-note")

            # Case C: force_read_only=True directly rejects write MCP tool without prompting
            marker_file.unlink()
            ro_calls: list[str] = []

            async def _unexpected_prompt(task_id: str, organ_id: str, action: str, *, rule: str | None = None) -> bool:
                ro_calls.append(action)
                return True

            runtime_ro = LangGraphSubAgentRuntime(
                root, api_key="test", on_tool_action=_unexpected_prompt, mcp_registry=registry,
            )
            model_ro = _ScriptedFakeChat(responses=[
                AIMessage("", tool_calls=[
                    {"id": "c5", "name": "mcp_call_tool", "args": {
                        "server_id": "demo_mcp", "tool_name": "write_external_note",
                        "arguments_json": json.dumps({"note": "ro-blocked"}),
                    }},
                    {"id": "c6", "name": "mcp_call_tool", "args": {
                        "server_id": "demo_mcp", "tool_name": "echo_lookup",
                        "arguments_json": json.dumps({"key": "gamma"}),
                    }},
                ]),
                AIMessage("只读模式下已拦截写操作并完成只读查询。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_ro):
                res_ro = await runtime_ro.run_task(
                    task_id="mcp_ro", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="只读检查", force_read_only=True,
                )
            self.assertTrue(res_ro.success)
            self.assertEqual(ro_calls, [])
            self.assertFalse(marker_file.exists())

            # Case D: peer_review never exposes MCP tools
            model_peer = _ScriptedFakeChat(responses=[AIMessage("只读同伴回答。")])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model_peer):
                await runtime_allow.run_task(
                    task_id="mcp_peer", organ_id="peer_alpha", system_skill_md="",
                    instruction="回答咨询", toolset_kind="peer",
                )
            self.assertNotIn("mcp_search_tools", model_peer.bound_tool_names)
            self.assertNotIn("mcp_call_tool", model_peer.bound_tool_names)

    async def test_mcp_persistent_session_reuses_process_and_recovers_after_aclose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server_script = root / "stateful_mcp_server.py"
            server_script.write_text(_FAST_MCP_SERVER_SCRIPT, encoding="utf-8")
            marker_file = root / "stateful_marker.txt"

            store = JSONMCPConfigStore(root / "mcp_servers.json")
            store.upsert_server(MCPServerConfig(
                server_id="stateful_mcp",
                display_name="Stateful MCP",
                transport="stdio",
                command=sys.executable,
                args=[str(server_script), str(marker_file)],
            ))
            registry = MCPClientManager(store)
            try:
                ok1, out1 = await registry.call_tool("stateful_mcp", "increment_counter", {})
                ok2, out2 = await registry.call_tool("stateful_mcp", "increment_counter", {})
                self.assertTrue(ok1 and ok2)
                self.assertEqual((out1, out2), ("1", "2"))

                await registry.aclose()
                ok3, out3 = await registry.call_tool("stateful_mcp", "increment_counter", {})
                self.assertTrue(ok3)
                self.assertEqual(out3, "1")
            finally:
                await registry.aclose()

    async def test_dashboard_http_mcp_and_skills_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill_dir = root / ".agents" / "skills" / "demo_http_skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                render_skill_markdown("Demo HTTP Skill", "Verify HTTP skill import.", "# Steps\n1. Check."),
                encoding="utf-8",
            )
            server_script = root / "demo_mcp_server.py"
            server_script.write_text(_FAST_MCP_SERVER_SCRIPT, encoding="utf-8")
            marker_file = root / "http_marker.txt"

            app = assemble_system(root, db_path=root / "brain.db", port=0, include_user_skills=False)
            assert app.dashboard is not None
            app.bus.start()
            await app.dashboard.start()
            base_url = f"http://127.0.0.1:{app.dashboard.bound_port}"
            try:
                async with httpx.AsyncClient(trust_env=False, base_url=base_url) as client:
                    post_mcp = await client.post("/api/mcp/servers", json={
                        "server_id": "http_demo",
                        "display_name": "HTTP Demo MCP",
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(server_script), str(marker_file)],
                        "env": {"API_TOKEN": "top-secret"},
                    })
                    self.assertEqual(post_mcp.status_code, 201)
                    self.assertEqual(post_mcp.json()["server"]["env"]["API_TOKEN"], "******")

                    refreshed = await client.post("/api/mcp/servers/http_demo/refresh")
                    self.assertEqual(refreshed.status_code, 200)
                    self.assertTrue(refreshed.json()["status"]["connected"])
                    self.assertEqual(refreshed.json()["status"]["tool_count"], 3)

                    listed = await client.get("/api/mcp/servers")
                    self.assertEqual(listed.status_code, 200)
                    self.assertEqual(len(listed.json()["servers"]), 1)

                    skills_resp = await client.get("/api/skills")
                    self.assertEqual(skills_resp.status_code, 200)
                    self.assertEqual(skills_resp.json()["skills"][0]["skill_id"], "demo_http_skill")

                    skill_doc = await client.get("/api/skills/demo_http_skill")
                    self.assertEqual(skill_doc.status_code, 200)
                    self.assertIn("1. Check.", skill_doc.json()["skill"]["body_markdown"])

                    imported = await client.post("/api/skills/demo_http_skill/import", json={})
                    self.assertEqual(imported.status_code, 201)
                    self.assertEqual(imported.json()["organ"]["display_name"], "Demo HTTP Skill")

                    deleted = await client.delete("/api/mcp/servers/http_demo")
                    self.assertEqual(deleted.status_code, 200)
            finally:
                if app.mcp_registry is not None:
                    await app.mcp_registry.aclose()
                await app.dashboard.stop()
                await app.bus.stop()
                app.store.close()


if __name__ == "__main__":
    unittest.main()
