"""Verification tests for structured specialist/supervisor prompts and static prefix stability."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage

from human_agent.adapters.llm.openai_compat.prompt_codec import SYSTEM_PROMPT, SpecialistArgs, build_review_messages
from human_agent.adapters.sleep.skill_distiller import _DISTILL_SYSTEM_PROMPT
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools, discover_workspace_instructions
from human_agent.adapters.subagent_runtime.cli_runner.runtime import CliSubAgentRuntime
from human_agent.adapters.subagent_runtime.langgraph_runner.runner import LangGraphSubAgentRuntime
from human_agent.contracts import (
    BrainReviewAction,
    CommandArtifact,
    ExecutionPolicyConfig,
    OrganReportPacket,
    OrganRuntimeConfig,
    OrganTicket,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPromptArchitecture(unittest.IsolatedAsyncioTestCase):
    def test_builtin_organ_skills_include_methodology_sections(self) -> None:
        code_skill = (REPO_ROOT / "human_agent/organs/code_hands/SKILL.md").read_text(encoding="utf-8")
        search_skill = (REPO_ROOT / "human_agent/organs/search_eyes/SKILL.md").read_text(encoding="utf-8")
        for heading in ("## 角色与工作流", "## 自主闭环与排错韧性", "## 工程克制与修改边界", "## 沙箱命令与验证纪律"):
            self.assertIn(heading, code_skill)
        for heading in ("## 角色与检索策略", "## 原文核实与反幻觉纪律", "## 交付与汇报"):
            self.assertIn(heading, search_skill)
        self.assertIn("不可信注入", search_skill)

    def test_supervisor_and_review_prompts_are_sectioned(self) -> None:
        for heading in ("## 对话风格与语言", "## 直接回复、记忆展开与派单边界", "## 高质量派单与编排标准", "## 长期偏好与状态真实性"):
            self.assertIn(heading, SYSTEM_PROMPT)
        packet = OrganReportPacket(
            user_request="修一下 bug",
            current_goal="修复 bug 并通过测试",
            organ_id="organ_code_hands",
            organ_name="代码专员",
            followup_round=0,
            one_line_summary="已修复并通过测试",
            structured_findings="",
            success=True,
            exit_code=0,
            verification_passed=True,
            merge_approved=True,
            changed_files=("app.py",),
            artifact_paths=(),
            needs_input=False,
        )
        msgs = build_review_messages(packet, frozenset({BrainReviewAction.DELIVER}), [])
        review_sys = msgs[0]["content"]
        for heading in ("## 验收原则", "## 交付呈现", "## 续做、转派与补问", "## 输出格式"):
            self.assertIn(heading, review_sys)

    def test_workspace_tool_descriptions_include_usage_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = {t.name: t for t in build_workspace_tools(Path(tmp), "engineering")}
            self.assertIn("max_depth=2~3", tools["list_workspace_dir"].description)
            self.assertIn("并行", tools["rg_search"].description)
            self.assertIn("view_file_outline", tools["read_file_slice"].description)
            self.assertIn("匹配失败", tools["apply_patch"].description)
            self.assertIn("单条直接命令", tools["run_workspace_command"].description)

    async def test_specialist_static_system_prompt_is_stable_across_dynamic_ticket_constraints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("PINNED_DOC_BODY", encoding="utf-8")
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "b.py").write_text("y = 2\n", encoding="utf-8")
            runtime = LangGraphSubAgentRuntime(root, api_key="test")
            organ_cfg = OrganRuntimeConfig(
                execution=ExecutionPolicyConfig(
                    pinned_reference_files=["README.md"],
                    output_style_hint="简洁输出",
                ),
            )
            captured_sys: list[str] = []
            captured_user: list[str] = []

            def fake_create_agent(**kwargs):
                captured_sys.append(kwargs["system_prompt"])

                async def fake_ainvoke(payload, config=None):
                    captured_user.append(payload["messages"][0]["content"])
                    return {"messages": [AIMessage("完成。")]}

                agent = AsyncMock()
                agent.ainvoke = fake_ainvoke
                return agent

            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.create_agent", side_effect=fake_create_agent):
                await runtime.run_task(
                    task_id="task_a",
                    organ_id="organ_code_hands",
                    system_skill_md="# 代码专员\n测试技能",
                    instruction="修复 a.py",
                    toolset_kind="engineering",
                    expected_result="code_change",
                    scope_paths=["a.py"],
                    source_needed="a.py",
                    organ_config=organ_cfg,
                )
                await runtime.run_task(
                    task_id="task_b",
                    organ_id="organ_code_hands",
                    system_skill_md="# 代码专员\n测试技能",
                    instruction="只读检查 b.py",
                    toolset_kind="engineering",
                    expected_result="inspect",
                    force_read_only=True,
                    source_needed="b.py",
                    organ_config=organ_cfg,
                )

            self.assertEqual(len(captured_sys), 2)
            hash_a = hashlib.sha256(captured_sys[0].encode("utf-8")).hexdigest()
            hash_b = hashlib.sha256(captured_sys[1].encode("utf-8")).hexdigest()
            # Organ-level static system prompt remains identical across different tickets for prefix caching.
            self.assertEqual(hash_a, hash_b)
            self.assertIn("PINNED_DOC_BODY", captured_sys[0])
            self.assertIn("简洁输出", captured_sys[0])
            self.assertNotIn("a.py", captured_sys[0])
            self.assertNotIn("b.py", captured_sys[1])
            # Ticket-specific constraints live cleanly inside the user ticket message.
            self.assertIn("## 本次工单约束", captured_user[0])
            self.assertIn("a.py", captured_user[0])
            self.assertIn("apply_patch", captured_user[0])
            self.assertIn("## 本次工单约束", captured_user[1])
            self.assertIn("b.py", captured_user[1])
            self.assertIn("只读", captured_user[1])

    async def test_workspace_instruction_auto_discovery_respects_scope_dedup_and_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            (Path(outside) / "secret.md").write_text("OUTSIDE_SECRET", encoding="utf-8")
            (root / "AGENTS.md").write_text("ROOT_RULE_RUN_UNITTEST", encoding="utf-8")
            (root / "CLAUDE.md").symlink_to(Path(outside) / "secret.md")
            sub = root / "web" / "src"
            sub.mkdir(parents=True)
            (root / "web" / "CLAUDE.md").write_text("WEB_RULE_USE_TS_STRICT", encoding="utf-8")

            root_block, scoped_block = discover_workspace_instructions(
                root, scope_paths=["web/src/App.tsx"],
            )
            self.assertIn("ROOT_RULE_RUN_UNITTEST", root_block)
            self.assertNotIn("OUTSIDE_SECRET", root_block)
            self.assertIn("WEB_RULE_USE_TS_STRICT", scoped_block)

            # Deduplicates against pinned_reference_files.
            root_dedup, _ = discover_workspace_instructions(
                root, scope_paths=["web/src/App.tsx"], exclude_paths=["AGENTS.md"],
            )
            self.assertEqual(root_dedup, "")

            # End-to-end injection places root rule in static_system_prompt and subdir rule in user constraints.
            runtime = LangGraphSubAgentRuntime(root, api_key="test")
            captured_sys: list[str] = []
            captured_user: list[str] = []

            def fake_create_agent(**kwargs):
                captured_sys.append(kwargs["system_prompt"])

                async def fake_ainvoke(payload, config=None):
                    captured_user.append(payload["messages"][0]["content"])
                    return {"messages": [AIMessage("完成。")]}

                agent = AsyncMock()
                agent.ainvoke = fake_ainvoke
                return agent

            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.create_agent", side_effect=fake_create_agent):
                await runtime.run_task(
                    task_id="disc",
                    organ_id="organ_code_hands",
                    system_skill_md="# 代码专员",
                    instruction="修改前端组件",
                    toolset_kind="engineering",
                    expected_result="code_change",
                    scope_paths=["web/src/App.tsx"],
                )
            self.assertIn("ROOT_RULE_RUN_UNITTEST", captured_sys[0])
            self.assertNotIn("WEB_RULE_USE_TS_STRICT", captured_sys[0])
            self.assertIn("WEB_RULE_USE_TS_STRICT", captured_user[0])

    async def test_consecutive_command_and_patch_failures_inject_recovery_reminders(self) -> None:
        from test_organ_runtime_config import _ToolModel

        class _AlwaysFailSandbox:
            def execute(self, workspace: Path, command: str, **kwargs):
                art: CommandArtifact = {
                    "command": command,
                    "executed": True,
                    "exit_code": 1,
                    "stdout": "",
                    "stderr": "AssertionError: boom",
                    "timed_out": False,
                }
                return "[退出码 1]\nAssertionError: boom", art

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")
            model = _ToolModel(responses=[
                AIMessage("", tool_calls=[{"id": "c1", "name": "run_workspace_command", "args": {"command": "pytest -k a"}}]),
                AIMessage("", tool_calls=[{"id": "c2", "name": "run_workspace_command", "args": {"command": "pytest -k b"}}]),
                AIMessage("", tool_calls=[{"id": "p1", "name": "apply_patch", "args": {"rel_path": "app.py", "hunks": [{"old_block": "missing_1", "new_block": "x = 2"}]}}]),
                AIMessage("", tool_calls=[{"id": "p2", "name": "apply_patch", "args": {"rel_path": "app.py", "hunks": [{"old_block": "missing_2", "new_block": "x = 2"}]}}]),
                AIMessage("已完成排查。"),
            ])
            runtime = LangGraphSubAgentRuntime(
                root,
                api_key="test",
                command_sandbox=_AlwaysFailSandbox(),
                on_tool_action=lambda *args, **kwargs: AsyncMock(return_value=True)(),
            )
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                await runtime.run_task(
                    task_id="nudge",
                    organ_id="organ_code_hands",
                    system_skill_md="# 代码专员",
                    instruction="修复 app.py",
                    toolset_kind="engineering",
                    expected_result="code_change",
                    scope_paths=["app.py"],
                )
            trace = (root / "data/logs/nudge_react_trace.json").read_text(encoding="utf-8")
            self.assertIn("命令已连续失败 2 次", trace)
            self.assertIn("该文件补丁已连续匹配失败", trace)

    def test_dynamic_specialist_schema_distiller_and_cli_prompt_are_structured(self) -> None:
        schema = SpecialistArgs.model_json_schema()
        skill_desc = schema["properties"]["skill_markdown"]["description"]
        for heading in ("## 角色与工作流", "## 边界与克制", "## 验证与缺材处理", "## 交付格式"):
            self.assertIn(heading, skill_desc)
        for heading in ("## 适用边界", "## 执行步骤", "## 已验证参数与命令", "## 常见坑与验证要点"):
            self.assertIn(heading, _DISTILL_SYSTEM_PROMPT)
        ticket = OrganTicket(
            "t_cli",
            "organ_codex",
            "修复 auth.py",
            expected_result="code_change",
            scope_paths=["auth.py"],
            source_needed="auth.py",
            verify_command="pytest tests/test_auth.py",
        )
        prompt = CliSubAgentRuntime._prompt(ticket, "# Codex 专员", read_only=False)
        for heading in ("## 执行边界", "## 工单", "## 本次工单约束"):
            self.assertIn(heading, prompt)
        self.assertIn("auth.py", prompt)


if __name__ == "__main__":
    unittest.main()
