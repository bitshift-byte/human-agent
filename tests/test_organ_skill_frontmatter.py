"""Specialist skill transport, validation, and file rollback."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from human_agent.bootstrap import assemble_system

SKILL = """\
---
name: Documentation reviewer
description: Review audience and technical details
topic_key: documentation_review
trigger_cues: [docs, structure, guide, audience, review]
capability_profile: workspace_inspect
skills: [docs, examples]
mcp_servers: [search]
model: review-model
max_steps: 16
extra: {group: 文档}
---
# Review
Check documentation.
""".rstrip()


class SpecialistSkillFrontmatterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = assemble_system(root, db_path=root / "brain.db", port=0)
        self.addCleanup(self.app.store.close)
        self.manager = self.app.brain.dynamic_organs

    async def test_live_port_import_patch_and_export(self):
        dashboard = self.app.dashboard
        await dashboard.start()
        self.addAsyncCleanup(dashboard.stop)

        async def request(method, path, data=None):
            reader, writer = await asyncio.open_connection("127.0.0.1", dashboard.bound_port)
            body = json.dumps(data).encode() if data is not None else b""
            writer.write(
                f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body,
            )
            await writer.drain()
            raw = await reader.read()
            writer.close()
            await writer.wait_closed()
            head, payload = raw.split(b"\r\n\r\n", 1)
            return int(head.split()[1]), json.loads(payload)

        status, spec = await request("POST", "/api/organs", {
            "skill_markdown": SKILL,
            "display_name": "Document specialist",
            "config": {"execution": {"max_steps": 24}, "model": {"temperature": 0.25}},
        })
        self.assertEqual(status, 201)
        self.assertEqual(spec["display_name"], "Document specialist")
        self.assertEqual(spec["config"]["skills"]["allowed_skills"], ["docs", "examples"])
        self.assertEqual(spec["config"]["mcp"]["allowed_servers"], ["search"])
        self.assertEqual(spec["config"]["model"]["model"], "review-model")
        self.assertEqual(spec["config"]["model"]["temperature"], 0.25)
        self.assertEqual(spec["config"]["execution"]["max_steps"], 24)

        url = f"/api/organs/{spec['organ_id']}"
        path = Path(spec["skill_doc_path"])
        header_url = url + "/skill-frontmatter"
        status, exported = await request("GET", header_url)
        self.assertEqual(status, 200)
        self.assertEqual(exported["skill_markdown"], path.read_text())
        path.write_text(path.read_text().replace("max_steps: 24", "max_steps: !invalid 90"))
        self.assertEqual(await request("GET", header_url), (200, exported))
        self.assertEqual(await request("GET", url + "/skill"), (200, {"skill_markdown": "# Review\nCheck documentation."}))

        status, edited = await request("PATCH", url, {
            "skill_markdown": "---\nmax_steps: 19\n---\n# Updated",
            "config": {"execution": {"timeout_sec": 30}},
        })
        self.assertEqual(status, 200)
        self.assertEqual(edited["config"]["execution"]["max_steps"], 19)
        self.assertEqual(edited["config"]["execution"]["timeout_sec"], 30)
        self.assertEqual(edited["config"]["extra"], {"group": "文档"})
        self.assertEqual(await request("GET", url + "/skill"), (200, {"skill_markdown": "# Updated"}))
        self.assertEqual((await request("GET", header_url))[1]["skill_markdown"], path.read_text())

    def test_invalid_import_is_rejected_before_json_overrides(self):
        spec = self.manager.create_manual({"skill_markdown": SKILL})
        path = Path(spec.skill_doc_path)
        original = path.read_bytes()
        for header in (
            "extra: {nested: {api_key: placeholder}}",
            "model: {temperature: 3}",
            "model: {temperature: 0.1, temperature: 0.2}",
            "model: &shared {temperature: 0.1}",
            "model: *shared",
            "model: !invalid {temperature: 0.1}",
            "model: !!timestamp incorrect",
            "execution: {max_steps: 20}\nmax_steps: 20",
            "description: [invalid, description]",
            "extra: {number: .nan}",
            "[model, memory]",
        ):
            with self.subTest(header=header), self.assertRaises(ValueError):
                self.manager.edit(spec.organ_id, {
                    "skill_markdown": f"---\n{header}\n---\n# Invalid",
                    "core_summary": "Valid override",
                    "config": {"model": {"temperature": 0.5}, "extra": {}},
                })
        self.assertEqual(self.manager.get_spec(spec.organ_id), spec)
        self.assertEqual(path.read_bytes(), original)

    def test_rolls_back_sql_and_skill_after_failed_file_replacement(self):
        spec = self.manager.create_manual({"skill_markdown": SKILL})
        path = Path(spec.skill_doc_path)
        original = path.read_bytes()
        storage = self.manager.store
        replace = storage._replace_document

        def fail_after_replace(path, data):
            replace(path, data)
            if data and b"# Updated" in data:
                raise OSError("Interrupted file write")

        with patch.object(storage, "_replace_document", side_effect=fail_after_replace), self.assertRaises(OSError):
            self.manager.edit(spec.organ_id, {
                "skill_markdown": "---\nmax_steps: 20\n---\n# Updated",
                "display_name": "New name",
            })
        self.assertEqual(self.manager.get_spec(spec.organ_id), spec)
        self.assertEqual(path.read_bytes(), original)
