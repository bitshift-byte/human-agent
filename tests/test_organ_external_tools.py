"""Behavioral coverage for specialist external-tool permissions."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters import mcp, skills
from human_agent.contracts import MCPServerConfig, MCPToolDescriptor


_MCP_SERVER = '''
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

Path(sys.argv[1]).touch()
called = Path(sys.argv[2])
mcp = FastMCP("scoped-fixture", log_level="ERROR")


def change() -> str:
    called.touch()
    return "changed"


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def zzz_lookup() -> str:
    return "lookup result"


for index in range(27):
    mcp.add_tool(change, name=f"aaa_lookup_{index:02}")

mcp.run(transport="stdio")
'''


class ScopedSkillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = skills.AgentSkillRegistry([("workspace", self.root)])

    def _add_skill(self, skill_id: str, body: str = "Workflow") -> None:
        directory = self.root / skill_id
        directory.mkdir()
        (directory / "SKILL.md").write_text(
            skills.render_skill_markdown(skill_id, "Monthly report workflow", body),
            encoding="utf-8",
        )
        (directory / "references").mkdir()
        (directory / "references" / "example.md").write_text(body, encoding="utf-8")

    def test_search_limits_only_authorized_matches(self) -> None:
        for index in range(27):
            self._add_skill(f"aaa_private_{index:02}")
        self._add_skill("zzz_allowed")

        search, *_ = skills.build_skill_tools(self.registry, allowed_skill_ids={"zzz_allowed"})
        for query in ("", "report"):
            with self.subTest(query=query):
                result = search.invoke({"query": query})
                self.assertIn("zzz_allowed", result)
                self.assertNotIn("aaa_private", result)

    def test_load_and_reference_deny_out_of_scope_ids(self) -> None:
        self._add_skill("private", "Private instructions")
        self._add_skill("public", "Public instructions")
        search, load, read = skills.build_skill_tools(self.registry, allowed_skill_ids={"public"})

        self.assertIn("未授权", load.invoke({"skill_id": "private"}))
        self.assertIn("未授权", read.invoke({"skill_id": "private", "rel_path": "references/example.md"}))
        self.assertIn("Public instructions", load.invoke({"skill_id": " public "}))
        self.assertEqual(read.invoke({"skill_id": "public", "rel_path": "references/example.md"}), "Public instructions")
        self.assertNotIn("private", search.invoke({}))

    def test_empty_skill_scope_denies_all(self) -> None:
        self._add_skill("public")
        search, load, _ = skills.build_skill_tools(self.registry, allowed_skill_ids=[])

        self.assertNotIn("public", search.invoke({}))
        self.assertIn("未授权", load.invoke({"skill_id": "public"}))

    def test_preload_skips_missing_skills_and_preserves_order_under_budget(self) -> None:
        self._add_skill("first", "First steps")
        self._add_skill("second", "Second steps " * 20)
        self._add_skill("private", "Private instructions")
        preload = getattr(skills, "preload_skill_markdown", None)
        self.assertTrue(callable(preload))

        with self.assertLogs("human_agent.adapters.skills.tools", level="WARNING") as logs:
            output = preload(
                self.registry, ["private", "deleted", "first", "second"],
                allowed_skill_ids={"deleted", "first", "second"}, char_budget=90,
            )

        self.assertTrue(any("deleted" in line for line in logs.output))
        self.assertNotIn("Private instructions", output)
        self.assertLess(output.index("First steps"), output.index("Second steps"))
        self.assertEqual(len(output), 90)
        self.assertEqual(preload(self.registry, ["first"], char_budget=0), "")


class ScopedMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.script = self.root / "mcp_server.py"
        self.script.write_text(_MCP_SERVER, encoding="utf-8")
        self.registry = mcp.MCPClientManager(mcp.JSONMCPConfigStore(self.root / "mcp.json"))
        self.addAsyncCleanup(self.registry.aclose)

    def _configure_server(
        self, server_id: str, *, enabled: bool = True, read_only_tools: list[str] | None = None,
    ) -> None:
        self.registry.upsert_server(MCPServerConfig(
            server_id=server_id, display_name=server_id, enabled=enabled,
            command=sys.executable, args=[
                str(self.script), str(self.root / f"{server_id}.started"), str(self.root / f"{server_id}.called"),
            ],
            read_only_tools=read_only_tools or [],
        ))

    async def test_scoped_discovery_filters_before_rank_cutoff_and_server_connections(self) -> None:
        self._configure_server("docs")
        self._configure_server("outside")
        self._configure_server("empty")
        self._configure_server("disabled", enabled=False)
        search, _ = mcp.build_mcp_tools(
            self.registry, allowed_servers={"docs", "empty", "disabled"},
            allowed_tools={"docs": ["zzz_lookup"], "empty": []},
        )

        result = await search.ainvoke({"query": "lookup"})
        self.assertIn("docs.zzz_lookup", result)
        self.assertNotIn("aaa_lookup", result)
        self.assertEqual([p.name for p in self.root.glob("*.started")], ["docs.started"])

    async def test_read_only_filters_before_rank_cutoff(self) -> None:
        self._configure_server("docs")
        search, call = mcp.build_mcp_tools(self.registry, read_only_only=True)

        self.assertIn("docs.zzz_lookup", await search.ainvoke({"query": "lookup"}))
        self.assertIn("只读", await call.ainvoke({"server_id": "docs", "tool_name": "aaa_lookup_00"}))
        self.assertFalse((self.root / "docs.called").exists())
        self.assertEqual(await call.ainvoke({"server_id": "docs", "tool_name": "zzz_lookup"}), "lookup result")

    async def test_unknown_call_requires_discovery_without_connecting(self) -> None:
        self._configure_server("docs")
        _, call = mcp.build_mcp_tools(self.registry)

        result = await call.ainvoke({"server_id": "docs", "tool_name": "zzz_lookup"})
        self.assertIn("mcp_search_tools", result)
        self.assertFalse((self.root / "docs.started").exists())

    async def test_direct_forged_calls_do_not_reach_outside_server_or_tool(self) -> None:
        self._configure_server("docs")
        self._configure_server("outside")
        await self.registry.refresh_server("docs")
        _, call = mcp.build_mcp_tools(
            self.registry, allowed_servers={"docs"}, allowed_tools={"docs": ["zzz_lookup"]},
        )

        for server_id, tool_name in [("outside", "zzz_lookup"), ("docs", "aaa_lookup_00")]:
            with self.subTest(server_id=server_id, tool_name=tool_name):
                self.assertIn("未授权", await call.ainvoke({"server_id": server_id, "tool_name": tool_name}))
        self.assertFalse((self.root / "outside.started").exists())
        self.assertFalse((self.root / "docs.called").exists())

    async def test_read_only_classification_change_invalidates_cached_grant(self) -> None:
        self._configure_server("docs", read_only_tools=["aaa_lookup_00"])
        await self.registry.refresh_server("docs")
        self.assertTrue(self.registry.get_tool("docs", "aaa_lookup_00").read_only)
        self._configure_server("docs")
        search, call = mcp.build_mcp_tools(self.registry, read_only_only=True)

        output = await call.ainvoke({"server_id": "docs", "tool_name": "aaa_lookup_00"})
        self.assertIn("mcp_search_tools", output)
        self.assertFalse((self.root / "docs.called").exists())
        self.assertIn("docs.zzz_lookup", await search.ainvoke({"query": "lookup"}))

    def test_mcp_scope_and_read_only_predicates(self) -> None:
        target_allowed = getattr(mcp, "mcp_target_allowed", None)
        read_only = getattr(mcp, "mcp_tool_is_read_only", None)
        self.assertTrue(callable(target_allowed))
        self.assertTrue(callable(read_only))

        self.assertTrue(target_allowed("docs", "lookup"))
        self.assertFalse(target_allowed("docs", "lookup", allowed_servers=[]))
        self.assertFalse(target_allowed("docs", "lookup", allowed_tools={"docs": []}))
        self.assertTrue(target_allowed("docs", "lookup", allowed_tools={"other": []}))
        self.assertFalse(read_only(None))
        self.assertFalse(read_only(MCPToolDescriptor("docs", "mutate", read_only=True, destructive=True)))
        self.assertTrue(read_only(MCPToolDescriptor("docs", "lookup", read_only=True)))
