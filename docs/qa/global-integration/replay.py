"""Offline engine replay for A3 and two B1 branches. Writers and semantic reviews are fixtures."""

import asyncio
import hashlib
import tempfile
from pathlib import Path
from unittest.mock import Mock

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    DocumentReview,
    LimbPlan,
    LimbStepSpec,
    OrganResult,
    OrganTicket,
    VerifiedFile,
)
from human_agent.core.cognition.delivery import GlobalDelivery, as_document
from human_agent.core.orchestration import CerebellumOrchestrator


async def probe(label, body, source=""):
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        db = SQLiteGraphStore(root / "b.db")
        hist = db.open_conversations()
        hist.create_session("test")
        board = db.open_proprioception(root)
        gate = GlobalDelivery(hist, "local", AcceptanceVerifier(root))
        if source:
            (root / "orders.csv").write_text(source)
        (root / "data/artifacts").mkdir(parents=True)
        target = "data/artifacts/test." + ("csv" if source else "md")
        inp = "orders.csv" if source else None
        if label == "multi":
            steps = [
                LimbStepSpec(
                    "writer",
                    "organ_search_eyes",
                    "写入核算结果",
                    scope_paths=[target],
                    source_needed=inp,
                    expected_result="file",
                ),
                LimbStepSpec(
                    "audit",
                    "organ_code_hands",
                    "复验",
                    read_only=True,
                    source_needed=inp,
                    expected_result="inspect",
                    depends_on=["writer"],
                ),
            ]
            plan = LimbPlan("trial", "执行验证", steps, False, "test", "request")
            ticket = OrganTicket(
                "trial",
                "organ_cerebellum",
                "执行验证",
                user_request="写入 " + target,
                limb_plan=plan,
                expected_result="file",
                session_id="test",
                request_id="request",
            )
        else:
            ticket = as_document(
                OrganTicket(
                    "trial",
                    "organ_search_eyes",
                    "写入 " + target,
                    user_request="写入 " + target,
                    scope_paths=[target],
                    source_needed=inp,
                    expected_result="file",
                    session_id="test",
                    request_id="request",
                )
            )
        t = gate.prepare(ticket)

        async def execute(job):
            r = OrganResult(job.task_id, job.organ_id, True, "ok")
            if job.review_paths:
                r.document_review = DocumentReview("pass", "回读完成")
            else:
                (root / target).write_text(body)
                r.artifact_paths = [target]
                r.document_readbacks = (
                    lambda: VerifiedFile(
                        target, hashlib.sha256(body.encode()).hexdigest(), ()
                    ),
                )
            return r

        run = CerebellumOrchestrator(
            Mock(),
            board,
            execute_step=execute,
            authorize=Mock(),
            verify=Mock(),
            on_step=lambda r: None,
            organ_ids=["organ_search_eyes", "organ_code_hands"],
            verifier=gate.verifier,
        )
        result = await run.execute_plan(t.limb_plan)
        audit = gate.finish(t, result, {})
        print(
            label,
            result.one_line_summary[:60],
            audit.get("checks"),
            len(gate.view("test")["roots"]),
            audit.get("repair_count"),
        )
        assert (
            audit["outcome"] == "passed"
            and audit["repair_count"] == 0
            and len(gate.view("test")["roots"]) == 1
        )
        db.close()


if __name__ == "__main__":
    for label in ["multi", "single"]:
        asyncio.run(
            probe(
                label,
                "order_id,amount_yuan\nO1,120\nO2,240\nO3,360\nO4,480",
                "order_id,amount_cents\nO1,12000\nO2,24000\nO3,36000\nO4,48000",
            )
        )
    asyncio.run(
        probe(
            "fourteen",
            "\n".join(
                [
                    "```mermaid",
                    "sequenceDiagram",
                    "autonumber",
                    "alt ok",
                    "%% A->>B: hidden",
                    *["A->>B: hi"] * 7,
                    "else other",
                    *["B-->>A: ok"] * 7,
                    "end",
                    "```",
                    "共 14 条消息",
                    "| 步骤 | 含义 |",
                    "| --- | --- |",
                    "| 1–7 | 发送 |",
                    "| 8–14 | 应答 |",
                ]
            ),
        )
    )
