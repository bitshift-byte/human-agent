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
    async def test_callbacks_emit_only_visible_text_and_reset_the_draft_on_a_new_model_call(self):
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
            self.assertEqual(stream, [
                {"kind": "text_delta", "delta": "Visible "},
                {"kind": "text_delta", "delta": " prose"},
                {"kind": "text_delta", "delta": "", "reset": True},
                {"kind": "text_delta", "delta": "Next draft"},
            ])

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
            self.assertNotIn("private", str((stream, labels)))
            self.assertNotIn("example.invalid", str((stream, labels)))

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
