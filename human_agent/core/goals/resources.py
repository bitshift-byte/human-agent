"""Task-local admission at model boundaries. Missing usage is not a free call."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import time
from uuid import uuid4

from human_agent.ports import ConversationStore


class BudgetStop(RuntimeError):
    pass


def limits(data):
    if (
        not isinstance(data, dict)
        or data.keys() - {"calls", "tokens", "seconds", "cents"}
        or any(type(v) is not int or not 0 <= v <= 100000000 for v in data.values())
    ):
        raise ValueError("请用非负整数设置模型调用次数、秒数、费用（分）和 Token 上限。")
    return data


def quote(model, usage, rates):
    """CNY per million tokens. Unknown caching or inconsistent counters cannot be priced."""
    try:
        row = rates[model]
        p, o, c = (usage.get(k) for k in ("prompt_tokens", "completion_tokens", "cached_tokens"))
        if c is None and row.get("cached", row["input"]) == row["input"]:
            c = 0
        if any(type(v) is not int or v < 0 for v in (p, o, c)) or c > p or p + o != usage.get("total_tokens"):
            return None
        prices = [Decimal(str(v)) for v in (row["input"], row["output"], row.get("cached", row["input"]))]
        if not all(v.is_finite() and 0 <= v <= 1000000 for v in prices):
            return None
        amount = round(sum(k * v for k, v in zip((p - c, o, c), prices)))
        return sha256(json.dumps(rates, sort_keys=True).encode()).hexdigest(), amount
    except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError):
        return None


@dataclass(frozen=True)
class Account:
    store: ConversationStore
    project: str
    session: str
    generation: str
    goal: str
    request: str
    budget: dict
    rates: dict


_current: ContextVar[Account | None] = ContextVar("model_account", default=None)


@contextmanager
def accounting(account):
    token = _current.set(account)
    try:
        yield
    finally:
        _current.reset(token)


def metered():
    return _current.get() is not None


async def model_call(role, model, call, extract):
    account = _current.get()
    if not account:
        return await call()
    store, budget = account.store, account.budget
    row = account.rates.get(model, {})
    reserve = row.get("max_call_tokens", 0) if isinstance(row, dict) else 0
    if type(reserve) is not int or not 0 < reserve <= 100000000:
        reserve = 0
    # A model rate alone cannot establish a server-enforced context bound.
    if ("tokens" in budget or "cents" in budget) and (not reserve or row.get("enforced_context_limit") is not True):
        raise BudgetStop("该模型未配置可信的单次 Token 上界，硬预算下已暂停。")
    if "cents" in budget:
        prices = [quote(model,dict(prompt_tokens=p,completion_tokens=reserve-p,cached_tokens=c,
                                  total_tokens=reserve),account.rates)
                  for p,c in ((reserve,0),(reserve,reserve),(0,0))]
        if not all(prices):
            raise BudgetStop("缺少有效的模型价格，硬费用预算下已暂停。")
        budget = dict(budget,reserved_micros=max(price[1] for price in prices),rate_version=prices[0][0])
    key = uuid4().hex
    if not store.reserve_model(
        account.project,
        account.session,
        account.generation,
        account.goal,
        account.request,
        key,
        role,
        model,
        reserve,
        budget,
    ):
        raise BudgetStop("模型预算不足或会话已变化，请核对后再继续。")
    start, usage = time.monotonic(), {}
    try:
        if "seconds" in budget:
            spent = store.model_usage(account.project, account.session, account.goal)["elapsed_ms"]
            try:
                async with asyncio.timeout(max(0, budget["seconds"] - spent / 1000)):
                    response = await call()
            except TimeoutError as exc:
                raise BudgetStop("本次模型调用超时，已暂停推进。") from exc
        else:
            response = await call()
        usage = extract(response) or {}
        if "cents" in budget:
            charged = quote(model,usage,account.rates)
            if not charged or charged[1]>budget["reserved_micros"] or usage["total_tokens"]>reserve:
                raise BudgetStop("费用回执缺失或超出预留，已暂停推进。")
        if "tokens" in budget and (usage.get("total_tokens") or 0) > reserve:
            raise BudgetStop("模型用量超出配置的单次上界，已停止执行。")
        return response
    finally:
        store.settle_model(
            key, usage, round((time.monotonic() - start) * 1000), quote(model, usage, account.rates)
        )
