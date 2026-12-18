import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx

from human_agent.bootstrap import assemble_system


class DecisionHttp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "", "HUMAN_AGENT_ENHANCED": "1"}):
            self.b = assemble_system(Path(scratch.name), port=0)
        self.b.bus.start()
        url = await self.b.dashboard.start()
        self.client = httpx.AsyncClient(base_url=url, trust_env=False)
        self.addAsyncCleanup(self.shutdown)
        await self.client.post("/api/sessions", json={"session_id": "case"})

    async def shutdown(self):
        await self.client.aclose()
        await self.b.dashboard.stop()
        await self.b.bus.stop()
        await self.b.brain.stop()
        self.b.telemetry.close()
        self.b.store.close()

    async def test_state_and_withdrawal(self):
        c = self.client
        url = "/api/decisions"
        suffix = "?session_id=case"
        r = await c.get(url + suffix)
        self.assertEqual(r.status_code, 200)
        gen = r.json()["generation"]
        r = await c.post(
            url + "/settings" + suffix,
            json=dict(generation=gen, request_id="init", enabled=True, training=False),
        )
        self.assertEqual(r.status_code, 200)
        g = (
            await c.post(
                "/api/goals" + suffix,
                json=dict(
                    action="create", title="调查", steps=[dict(instruction="调查", acceptance="先给结论")]
                ),
            )
        ).json()["goals"][0]
        data = dict(generation=gen, plan_revision=g["revision"], goal_id=g["goal_id"])
        p = (await c.post(url + "/preview" + suffix, json=dict(data, minutes=10, request_id="view"))).json()
        data.update(preview_id=p["id"], snapshot_id=p["snapshot_id"])
        self.assertEqual(
            (await c.post(url + "/revoke" + suffix, json=dict(data, request_id="no"))).status_code, 200
        )
        self.assertEqual(
            (await c.post(url + "/confirm" + suffix, json=dict(data, request_id="yes"))).status_code, 410
        )
        self.assertEqual((await c.get(url + suffix)).json()["previews"][0]["status"], "revoked")
        self.assertIn("phase6", (await c.get("/api/evaluation" + suffix)).json())
        self.assertEqual((await c.get(url + "?session_id=unknown")).status_code, 404)
        self.assertEqual((await c.get("/api/sessions/case")).json()["turns"], [])
