"""Specialist callbacks project visible prose and safe tool receipts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk

from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.adapters.subagent_runtime.langgraph_runner.runner import _TaskProgress


class ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class SpecialistRuntimeStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_staging_can_confirm_source_then_return_unpublished_receipt(self):
        from human_agent.adapters.verified_delivery import StagedDelivery

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            (workspace / "input2.txt").write_text("活动日期为 2026-12-18。")
            delivery = StagedDelivery(workspace)
            runtime = LangGraphSubAgentRuntime(workspace, api_key="fixture")
            ops = [
                ("read_file_slice", {"rel_path": "input2.txt"}),
                ("confirm_task_source", {"source": "input2.txt", "excerpt": "活动日期为 2026-12-18。"}),
                ("write_workspace_file", {"rel_path": "card.md", "content": "蓝杉简讯\n2026-12-18"}),
            ]
            model = ScriptedModel(responses=[
                *(AIMessage("", tool_calls=[{"id": name, "name": name, "args": args}]) for name, args in ops),
                AIMessage("", tool_calls=[{"id": "repeat", "name": "write_workspace_file",
                                           "args": {"rel_path": "card.md", "content": "重复写入"}}]),
                AIMessage("已暂存。"),
            ])
            with delivery.scope({"artifact": "card.md"}), patch(
                "human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model,
            ):
                result = await runtime.run_task(
                    task_id="fixture_task", organ_id="fixture", system_skill_md="", instruction="读取并生成卡片",
                    source_needed="input2.txt", user_request="读取 input2.txt，生成文件 card.md。", expected_result="file",
                )
            self.assertTrue(result.success, result.one_line_summary)
            self.assertEqual(result.artifact_paths, ["card.md"])
            self.assertEqual(result.file_readback().lines, ("蓝杉简讯", "2026-12-18"))
            self.assertFalse((workspace / "card.md").exists())

    async def test_callbacks_split_visible_text_and_thinking_and_reset_the_draft_on_a_new_model_call(self):
        with tempfile.TemporaryDirectory() as directory:
            stream = []
            progress = _TaskProgress(Path(directory), lambda _text: None, None, "", stream.append)
            await progress.on_chat_model_start({}, [])
            for content in ("Visible <thi", "nk>private reasoning</think> prose"):
                chunk = ChatGenerationChunk(message=AIMessageChunk(content))
                await progress.on_llm_new_token(content, chunk=chunk)
            await progress.on_chat_model_start({}, [])
            chunk = ChatGenerationChunk(message=AIMessageChunk([
                {"type": "reasoning", "reasoning": "private reasoning block"},
                {"type": "text", "text": "Next draft"},
            ]))
            await progress.on_llm_new_token(chunk.message.content, chunk=chunk)
            await progress.on_llm_end(None)

            think_deltas = [e for e in stream if e["kind"] == "thinking_delta"]
            think_finals = [e for e in stream if e["kind"] == "thinking"]
            self.assertEqual(len(think_deltas), 2)
            self.assertTrue(think_deltas[0].get("id"))
            self.assertTrue(think_deltas[1].get("id"))
            self.assertNotEqual(think_deltas[0]["id"], think_deltas[1]["id"])
            self.assertEqual([e["text"] for e in think_finals], ["private reasoning", "private reasoning block"])
            self.assertEqual([e["id"] for e in think_finals], [e["id"] for e in think_deltas])
            self.assertEqual(
                [(e["kind"], e["delta"], e.get("reset", False)) for e in stream if e["kind"] in {"text_delta", "thinking_delta"}],
                [
                    ("text_delta", "Visible ", False),
                    ("thinking_delta", "private reasoning", False),
                    ("text_delta", " prose", False),
                    ("text_delta", "", True),
                    ("thinking_delta", "private reasoning block", False),
                    ("text_delta", "Next draft", False),
                ],
            )

    async def test_tool_callback_projects_only_scoped_paths_and_executable_names(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            stream, labels = [], []
            progress = _TaskProgress(workspace, labels.append, None, "", stream.append)
            calls = [
                ("read_file_slice", {"rel_path": str(workspace / "docs" / "proposal.md")}),
                ("write_workspace_file", {"rel_path": "/private/other/workspace.md", "content": "private write"}),
                ("rg_search", {"pattern": "private query", "rel_path": "."}),
                ("fetch_webpage_text", {"url": "https://example.invalid/?key=private"}),
                ("confirm_task_source", {"source": "https://example.invalid/?key=private", "excerpt": "private quote"}),
                ("run_workspace_command", {"command": "python3 -c 'print(\"private value\")'"}),
            ]
            for tool, args in calls:
                run_id = uuid4()
                await progress.on_tool_start({"name": tool}, "private raw input", run_id=run_id, inputs=args)
                artifact = {"executed": True, "exit_code": 2} if tool == "run_workspace_command" else None
                output = ToolMessage("private response", name=tool, tool_call_id="call", artifact=artifact)
                await progress.on_tool_end(output, run_id=run_id)
            self.assertEqual([entry["detail"] for entry in stream[::2]], ["docs/proposal.md", "", ".", "", "", "python3"])
            self.assertEqual([entry["id"] for entry in stream[::2]], [entry["id"] for entry in stream[1::2]])
            self.assertEqual(stream[-1]["status"], "error")
            self.assertIn("rel_path: docs/proposal.md", stream[0]["input"])
            self.assertIn("[工作区外路径已隐藏]", stream[2]["input"])
            self.assertIn("[已脱敏]", stream[6]["input"])
            self.assertIn("[退出码 2]", stream[-1]["output"])
            self.assertNotIn("example.invalid", str(labels))
            self.assertNotIn("private", str(labels))

    async def test_only_verified_final_prose_is_published_as_a_message(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "note.txt").write_text("Actual contents.", encoding="utf-8")
            for path, expected in (("note.txt", ["Review completed."]), ("missing.txt", [])):
                with self.subTest(path=path):
                    stream = []
                    runtime = LangGraphSubAgentRuntime(workspace, api_key="fixture", on_stream=lambda *event: stream.append(event))
                    model = ScriptedModel(responses=[
                        AIMessage("", tool_calls=[
                            {"id": "read", "name": "read_file_slice", "args": {"rel_path": path}},
                        ]),
                        AIMessage("<think>private final analysis</think>Review completed."),
                    ])
                    with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                        output = await runtime.run_task(
                            task_id="fixture_task", organ_id="fixture", system_skill_md="", instruction="Read note",
                        )
                    self.assertEqual(output.success, bool(expected))
                    self.assertEqual([entry["text"] for _, _, entry in stream if entry["kind"] == "message"], expected)

    async def test_collab_note_acknowledgement_preserves_prior_substantive_table(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            board = workspace / "board.md"
            note = workspace / "note.txt"
            board.write_text("# board\n", encoding="utf-8")
            note.write_text("", encoding="utf-8")
            table_report = (
                "统计完成（只读，未修改任何文件）。以下是当前工作区的结构统计：\n\n"
                "| 目录 | 文件数 | 说明 |\n| --- | --- | --- |\n"
                "| `human_agent/` | 179 | 核心 Python 包 |\n"
                "| `tests/` | 48 | 测试套件 |\n"
                "| `web/` | 46 | React 前端 |\n"
                "| **合计** | **325** | 工作区总计 |"
            )
            stream = []
            runtime = LangGraphSubAgentRuntime(workspace, api_key="fixture", on_stream=lambda *event: stream.append(event))
            model = ScriptedModel(responses=[
                AIMessage(table_report, tool_calls=[
                    {"id": "note_1", "name": "post_collab_note", "args": {"note": "工作区共 325 个文件"}},
                ]),
                AIMessage("", tool_calls=[{"id": "check_board", "name": "read_collab_board", "args": {}}]),
                AIMessage("统计结果已发布到协作看板，供 summarize 步骤引用。任务完成，全程只读，未修改任何文件。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                output = await runtime.run_task(
                    task_id="survey_structure_task", organ_id="organ_code_hands", system_skill_md="",
                    instruction="统计工作区目录", board_path=str(board), notes_path=str(note),
                )
            self.assertTrue(output.success)
            self.assertEqual(note.read_text(encoding="utf-8"), "工作区共 325 个文件\n")
            self.assertIn("| `human_agent/` | 179 | 核心 Python 包 |", output.deliverable_text)
            self.assertIn("| `human_agent/` | 179 | 核心 Python 包 |", output.one_line_summary)
            self.assertEqual(
                [entry["text"] for _, _, entry in stream if entry["kind"] == "message"],
                [table_report],
            )

    async def test_a_corrected_short_conclusion_survives_an_earlier_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "counts.txt").write_text("复核结果：173 个文件。", encoding="utf-8")
            board = workspace / "board.md"
            board.write_text("# board\n", encoding="utf-8")
            note = workspace / "note.txt"
            draft = "# 初步统计\n\n| 范围 | 文件数 |\n| --- | --- |\n| 核心目录 | 179 |\n\n" + "尚待核实。" * 70
            for case, tool_call, final, note_exists in (
                ("read", {"name": "read_file_slice", "args": {"rel_path": "counts.txt"}},
                 "最终核对为 173 个文件，初稿统计有误。", True),
                ("posted", {"name": "post_collab_note", "args": {"note": "初步报告待核实"}},
                 "最终计数修正为 173，统计口径见上文。", True),
                ("failed", {"name": "post_collab_note", "args": {"note": "初步报告待核实"}},
                 "报告见上文。", False),
            ):
                with self.subTest(case=case):
                    if note_exists:
                        note.write_text("", encoding="utf-8")
                    else:
                        note.unlink()
                    stream = []
                    runtime = LangGraphSubAgentRuntime(workspace, api_key="fixture", on_stream=lambda *event: stream.append(event))
                    model = ScriptedModel(responses=[
                        AIMessage("", tool_calls=[{"id": "read_source", "name": "read_file_slice", "args": {"rel_path": "counts.txt"}}]),
                        AIMessage(draft, tool_calls=[{"id": "check", **tool_call}]),
                        AIMessage(final),
                    ])
                    with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                        output = await runtime.run_task(
                            task_id=f"corrected_{case}", organ_id="fixture", system_skill_md="",
                            instruction="核对文件数", board_path=str(board), notes_path=str(note),
                        )
                    self.assertTrue(output.success)
                    self.assertEqual(output.deliverable_text, final)
                    self.assertEqual([entry["text"] for _, _, entry in stream if entry["kind"] == "message"], [final])

    async def test_short_report_is_kept_after_confirmed_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            note = workspace / "note.txt"
            note.touch()
            report = "工作区有 42 个文件，其中 13 个是测试文件。"
            model = ScriptedModel(responses=[
                AIMessage(report, tool_calls=[{"id": "post", "name": "post_collab_note", "args": {"note": report}}]),
                AIMessage("The full report is above."),
            ])
            runtime = LangGraphSubAgentRuntime(workspace, api_key="fixture")
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                output = await runtime.run_task(
                    task_id="short_report", organ_id="fixture", system_skill_md="",
                    instruction="报告文件统计", notes_path=str(note),
                )
            self.assertTrue(output.success)
            self.assertEqual(output.deliverable_text, report)

    async def test_thinking_filter_splits_chunks_and_emits_thinking_delta(self):
        from types import SimpleNamespace
        from human_agent.contracts import ActiveTaskItem, TaskTextFilter

        flt = TaskTextFilter()
        vis_parts, think_parts = [], []
        for chunk in ("前文<thi", "nk>先分析", "第一步</thi", "nk>结论。"):
            v, t = flt.feed_parts(chunk)
            vis_parts.append(v)
            think_parts.append(t)
        vis_parts.append(flt.finish())
        self.assertEqual("".join(vis_parts), "前文结论。")
        self.assertEqual("".join(think_parts), "先分析第一步")

        # Legacy ActiveTaskItem JSON without thinking fields still deserializes cleanly.
        legacy = ActiveTaskItem(task_id="t1", organ_id="o1", organ_name="专员", one_line_status="完成")
        self.assertEqual(legacy.thinking_text, "")
        self.assertEqual(legacy.step_thinking, {})

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            stream = []
            progress = _TaskProgress(workspace, lambda _: None, None, "", stream.append)
            await progress.on_llm_new_token(
                "",
                chunk=SimpleNamespace(
                    message=AIMessage(
                        content="<think>检查路径</think>已开始处理",
                        additional_kwargs={"reasoning_content": "先确认目标。"},
                    )
                ),
            )
            thinking_out = "".join(e["delta"] for e in stream if e["kind"] == "thinking_delta")
            text_out = "".join(e["delta"] for e in stream if e["kind"] == "text_delta")
            self.assertEqual(thinking_out, "先确认目标。检查路径")
            self.assertEqual(text_out, "已开始处理")

    async def test_intermediate_specialist_prose_is_flushed_as_note_before_tool_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            stream = []
            progress = _TaskProgress(workspace, lambda _text: None, None, "", stream.append)
            await progress.on_chat_model_start({}, [])
            chunk = ChatGenerationChunk(message=AIMessageChunk("<think>hidden</think>我先查看工作区结构。"))
            await progress.on_llm_new_token("", chunk=chunk)
            await progress.on_tool_start({"name": "list_workspace_dir"}, "", run_id=uuid4(), inputs={"rel_path": "."})
            await progress.on_tool_start({"name": "rg_search"}, "", run_id=uuid4(), inputs={"pattern": "abc", "rel_path": "."})

            notes = [e for e in stream if e["kind"] == "note"]
            self.assertEqual(len(notes), 1)
            self.assertEqual(notes[0]["text"], "我先查看工作区结构。")
            note_idx = stream.index(notes[0])
            first_tool_idx = next(i for i, e in enumerate(stream) if e["kind"] == "tool_start")
            self.assertLess(note_idx, first_tool_idx)
            self.assertEqual(stream[note_idx + 1], {"kind": "text_delta", "delta": "", "reset": True})

    async def test_chat_openai_preserves_reasoning_content_and_reasoning_in_stream_chunks(self):
        from human_agent.adapters.subagent_runtime.langgraph_runner.runner import ChatOpenAI

        # This tests local stream decoding. Never discover host proxy settings.
        import httpx
        with httpx.Client(trust_env=False) as sync:
            async with httpx.AsyncClient(trust_env=False) as http:
                llm = ChatOpenAI(model="test-model", api_key="test-key", http_client=sync, http_async_client=http)
        with tempfile.TemporaryDirectory() as directory:
            stream = []
            progress = _TaskProgress(Path(directory), lambda _: None, None, "", stream.append)
            for delta in (
                {"role": "assistant", "content": None, "reasoning_content": "先检查目录。"},
                {"role": "assistant", "content": None, "reasoning": "再核对文件。"},
                {"role": "assistant", "content": "结论已整理。"},
            ):
                raw_chunk = {
                    "id": "chatcmpl-1",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "test-model",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
                gen_chunk = llm._convert_chunk_to_generation_chunk(raw_chunk, AIMessageChunk, {})
                self.assertIsNotNone(gen_chunk)
                await progress.on_llm_new_token(gen_chunk.text, chunk=gen_chunk)
            thinking_out = "".join(e["delta"] for e in stream if e["kind"] == "thinking_delta")
            text_out = "".join(e["delta"] for e in stream if e["kind"] == "text_delta")
            self.assertEqual(thinking_out, "先检查目录。再核对文件。")
            self.assertEqual(text_out, "结论已整理。")
