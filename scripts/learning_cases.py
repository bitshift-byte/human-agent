"""Frozen synthetic sources and independent graders for eval_learning.

The writer receives the source and the instruction only. No desired output or
previous artifact is transferred from an evaluation slot to the next one.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import io

from human_agent.contracts import OrganTicket

SESSION = "benchmark"
TOPIC = "release"


@dataclass(frozen=True)
class Case:
    name: str
    domain: str
    source: str

    @property
    def input_path(self):
        return "events.txt" if self.domain == "messages" else "orders.csv"

    @property
    def target(self):
        return "data/artifacts/" + ("report.md" if self.domain == "messages" else "settlement.csv")

    @property
    def fingerprint(self):
        lines = [line.strip() for line in self.source.splitlines() if line.strip()]
        if self.domain == "orders":
            lines.sort()
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()

    def ticket(self, root):
        if self.domain == "messages":
            request = "根据材料生成一份 Mermaid 时序图，标明消息总数。"
            task = ("输出一个 mermaid 代码块，首行为 sequenceDiagram，之后逐行保留消息原文、顺序和箭头。"
                    "代码块外另起一行写“共 N 条消息”，N 用实际数字。不要增加其他内容。")
        else:
            request = "将订单金额从分转换为元，导出 CSV。"
            task = ("将每笔订单金额从分换算成元，保留两位小数，保留订单号和符号。"
                    "表头为 order_id,amount_yuan，每个订单一行，不加合计。")
        prompt = f"读取 {self.input_path}。{task}写入 {self.target}。不运行命令，不联网。"
        return OrganTicket(root, "organ_search_eyes", prompt, session_id=SESSION, topic_id=TOPIC,
                           request_id=root, user_request=request, expected_result="file",
                           scope_paths=[self.target], source_needed=self.input_path, document_step=True,
                           max_followup_rounds=0)


TRAINING = (
    Case("demo-ping", "messages", "A->>B: ping\n"),
    Case("demo-submit", "messages", "Client->>API: submit\nAPI-->>Client: ack\n"),
    Case("demo-retail", "orders", "order_id,amount_cents\nT1,325\nT2,99\n"),
    Case("demo-refund", "orders", "order_id,amount_cents\nX3,760\nX4,-20\n"),
)
CASES = (
    Case("reservation", "messages", "App->>Desk: hold\nDesk->>Room: lock\nRoom-->>Desk: ready\nDesk-->>App: accept\n"),
    Case("refund", "orders", "order_id,amount_cents\nR01,2577\nR02,-109\nR03,5\nR04,0\n"),
    Case("pipeline", "messages", "Dev->>Build: push\nBuild->>Check: test\nCheck-->>Build: ok\n"
         "Build->>Deploy: release\nDeploy-->>Build: done\nBuild-->>Dev: notify\n"),
    Case("invoice", "orders", "order_id,amount_cents\nI003,991\nI002,919\nI001,10000\nI004,1\nI005,101\n"),
)


def validate(cases):
    items = (*TRAINING, *cases)
    if not cases or len({c.name for c in items}) != len(items) or len({c.fingerprint for c in items}) != len(items):
        raise ValueError("Duplicate task or overlapping training and evaluation sources")
    if any(not c.source.strip() or c.domain not in {"messages", "orders", "mom", "yoy"} for c in items):
        raise ValueError("Missing or unsupported source")


def fixture(case, *, corrupt):
    """Offline wiring control. Its output is deliberately independent of hints and arm."""
    if case.domain == "messages":
        n = len(case.source.splitlines()) + int(corrupt)
        return f"```mermaid\nsequenceDiagram\n{case.source}```\n共 {n} 条消息"
    rows = case.source.splitlines()[1:]
    if corrupt:
        rows = rows[:-1]
    lines = ["order_id,amount_yuan"]
    for row in rows:
        order, cents = row.split(",")
        lines.append(f"{order},{int(cents) / 100:.2f}")
    return "\n".join(lines) + "\n"


def fixed_decimal(text: str, places: int, max_whole: int, *, plus: bool = False) -> bool:
    if text and text[0] in ("+-" if plus else "-"):
        text = text[1:]
    left, _, right = text.partition(".")
    return (0 < len(left) <= max_whole and len(right) == places
            and text.isascii() and left.isdecimal() and right.isdecimal())


def message_total(text: str) -> str:
    value = text.removesuffix("。").removesuffix(".")
    if value.startswith("共") and value.endswith("条消息"):
        count = value[1:-3].strip()
        if count.isascii() and count.isdecimal():
            return count
    return ""


def grade(case, content):
    """Compare against input data, independently of the app's own verdict."""
    if case.domain == "messages":
        lines = [line.strip() for line in content.strip().splitlines() if line.strip()]
        if len(lines) < 4 or lines[:2] != ["```mermaid", "sequenceDiagram"] or lines[-2] != "```":
            return False
        expected = case.source.splitlines()
        return lines[2:-2] == expected and message_total(lines[-1]) == str(len(expected))
    expected = {row["order_id"]: int(row["amount_cents"]) for row in csv.DictReader(io.StringIO(case.source))}
    try:
        rows = csv.reader(io.StringIO(content), strict=True)
        if next(rows, None) != ["order_id", "amount_yuan"]:
            return False
        for key, amount in rows:
            if not fixed_decimal(amount, 2, 18) or expected.pop(key, None) != Decimal(amount) * 100:
                return False
        return not expected
    except (csv.Error, ValueError):
        return False
