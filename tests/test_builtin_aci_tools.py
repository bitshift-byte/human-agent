from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from langchain_core.messages import ToolMessage


class BuiltinACIToolsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.tools = {tool.name: tool for tool in build_workspace_tools(self.root, "engineering")}

    def call(self, name, **args):
        message = self.tools[name].invoke({"type": "tool_call", "id": "aci", "name": name, "args": args})
        self.assertIsInstance(message, ToolMessage)
        return message

    def test_applies_ordered_unique_hunks_and_reports_validated_syntax(self):
        source = self.root / "example.py"
        source.write_bytes(b"def first():\r\n    return 1\r\n\r\ndef second():\r\n    return 2\r\n")
        edit = self.call("apply_patch", rel_path="example.py", hunks=[
            {"old_block": "    return 1", "new_block": "    return 7"},
            {"old_block": "    return 2", "new_block": "    return 8"},
        ])
        self.assertEqual(edit.status, "success", edit.content)
        self.assertIn("Python", edit.text)
        self.assertEqual(source.read_bytes(), b"def first():\r\n    return 7\r\n\r\ndef second():\r\n    return 8\r\n")

    def test_conflict_does_not_apply_an_earlier_hunk(self):
        source = self.root / "example.py"
        original = "first = 1\nsecond = 2\nsecond = 2\n"
        source.write_text(original)
        edit = self.call("apply_patch", rel_path="example.py", hunks=[
            {"old_block": "first = 1", "new_block": "first = 9"},
            {"old_block": "second = 2", "new_block": "second = 8"},
        ])
        self.assertEqual(edit.status, "error")
        self.assertEqual(source.read_text(), original)

    def test_rejects_invalid_python_json_and_typescript_before_writing(self):
        for name, before, after in [
            ("example.py", "return 1", "return (1"),
            ("example.json", '{"answer":1}', '{"answer":}'),
            ("example.ts", "const n: number = 1;", "const n: number = ;"),
        ]:
            with self.subTest(name=name):
                source = self.root / name
                original = f"def func():\n    {before}\n" if source.suffix == ".py" else before
                source.write_text(original)
                edit = self.call("apply_patch", rel_path=name, hunks=[{"old_block": before, "new_block": after}])
                self.assertEqual(edit.status, "error")
                self.assertIn("语法", edit.text)
                self.assertEqual(source.read_text(), original)

    def test_supports_create_and_exact_delete_and_protects_sensitive_paths(self):
        create = self.call("apply_patch", rel_path="src/data.json", operation="create", content='{"value": 1}\n')
        self.assertEqual(create.status, "success", create.content)
        for name, guarded in [("src/data.json", '{"value": 2}\n'), (".env", "fixture")]:
            with self.subTest(name=name):
                reply = self.call("apply_patch", rel_path=name, operation="delete",
                                  hunks=[{"old_block": guarded, "new_block": ""}])
                self.assertEqual(reply.status, "error")
        reply = self.call("apply_patch", rel_path="src/data.json", operation="delete",
                          hunks=[{"old_block": '{"value": 1}\n', "new_block": ""}])
        self.assertEqual(reply.status, "success", reply.content)
        self.assertFalse((self.root / "src/data.json").exists())

    def test_outline_returns_python_definitions_and_markdown_headings(self):
        (self.root / "example.py").write_text("class Example:\n    def method(self):\n        pass\n")
        (self.root / "guide.md").write_text("# Guide\n\n## Setup\n")
        self.assertIn("2: def method", self.call("view_file_outline", rel_path="example.py").text)
        self.assertIn("3: ## Setup", self.call("view_file_outline", rel_path="guide.md").text)

    def test_python_search_fallback_keeps_context_and_file_filter(self):
        for name in ("example.py", "example.txt", ".env.local"):
            (self.root / name).write_text("before\nneedle\nafter\n")
        with patch("shutil.which", return_value=None):
            reply = self.call("rg_search", pattern="needle", file_type="py", context=1)
        self.assertEqual(reply.status, "success", reply.content)
        for word in ("example.py", "before", "needle", "after"):
            self.assertIn(word, reply.text)
        self.assertNotIn("example.txt", reply.text)
        self.assertNotIn(".env", reply.text)
