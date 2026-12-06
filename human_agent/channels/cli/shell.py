"""Interactive CLI channel over NerveBus."""

from __future__ import annotations

import asyncio

from human_agent.contracts import EventKind, NeuralEvent, SignalLamp
from human_agent.core.bus import NerveBus


async def run_cli_loop(bus: NerveBus) -> None:
    pending: set[str] = set()

    def _printer(ev: NeuralEvent) -> None:
        if ev.kind == EventKind.BRAIN_REPLY:
            print(f"\n{ev.payload['text']}\n> ", end="", flush=True)
        elif ev.kind == EventKind.ORGAN_PROGRESS:
            task = ev.payload["task"]
            print(f"\n{task['organ_name']} · {task['one_line_status']}\n> ", end="", flush=True)
        elif ev.kind == EventKind.SPINAL_HOLD:
            hold = ev.payload
            task_id = hold["task_id"]
            pending.add(task_id)
            print(
                f"\n{hold['organ_name']} · {hold['reason']}\n{hold['instruction']}\n"
                f"批准输入 /approve {task_id}，拒绝输入 /reject {task_id}\n> ", end="", flush=True,
            )
        elif ev.kind == EventKind.SPINAL_RELEASED:
            pending.discard(ev.payload["task_id"])

    unsub = bus.tap(_printer)
    print("Human Agent · 输入 exit 退出")
    try:
        while True:
            line = await asyncio.to_thread(input, "> ")
            text = line.strip()
            if text.lower() in {"exit", "quit"}:
                break
            if not text:
                continue
            command, _, task_id = text.partition(" ")
            if command in {"/approve", "/reject"}:
                if task_id not in pending:
                    print("找不到这项待审批的任务。")
                    continue
                pending.remove(task_id)
                await bus.publish(NeuralEvent(
                    EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "cli",
                    {"task_id": task_id, "approved": command == "/approve"},
                ))
                continue
            await bus.publish(
                NeuralEvent(
                    kind=EventKind.USER_MESSAGE,
                    lamp=SignalLamp.YELLOW,
                    source="cli",
                    payload={"text": text},
                )
            )
    finally:
        unsub()
