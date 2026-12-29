"""Layer 2: explicit VerificationContract & schema assertion evaluation."""

from __future__ import annotations

import json
from collections.abc import Callable
from hashlib import sha256

from human_agent.contracts import (
    AssertionRule,
    CriterionSpec,
    CriterionVerdict,
    OrganResult,
    OrganTicket,
    VerificationContract,
)

from .packs import VerifierPackRegistry, evaluate_contract

_CONTRACT_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_IDENT_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_IDENT_REST = _IDENT_FIRST | frozenset("0123456789")
_FIELD_REST = _IDENT_REST | frozenset(".-")
_JSON_TRIGGERS = ("包含键", "包含字段", "必须有键", "必须有字段", "必填键", "必填字段")
_CSV_TRIGGERS = ("包含列", "包含表头", "包含字段", "必须有列", "必须有表头", "必须有字段", "表头列", "表头字段")
_PY_TRIGGERS = ("定义函数或类", "包含函数或类", "定义函数", "定义类", "定义符号", "包含函数", "包含类", "包含符号")
_LIST_STOP_CHARS = frozenset("\n。；;")
_LIST_SEPARATORS = frozenset(",，、/")


def _is_field_identifier(value: str, *, allow_dot_dash: bool) -> bool:
    if not (1 <= len(value) <= 64) or value[0] not in _IDENT_FIRST:
        return False
    allowed = _FIELD_REST if allow_dot_dash else _IDENT_REST
    return all(ch in allowed for ch in value[1:])


def _extract_clause_after_triggers(text: str, triggers: tuple[str, ...]) -> str | None:
    best_idx = -1
    best_end = -1
    for trigger in triggers:
        idx = text.find(trigger)
        if idx != -1 and (best_idx == -1 or idx < best_idx or (idx == best_idx and len(trigger) > best_end - best_idx)):
            best_idx = idx
            best_end = idx + len(trigger)
    if best_idx == -1:
        return None
    pos = best_end
    length = len(text)
    while pos < length and (text[pos] in "：:" or text[pos].isspace()):
        pos += 1
    end = pos
    while end < length and text[end] not in _LIST_STOP_CHARS:
        end += 1
    return text[pos:end] if end > pos else None


def _split_identifier_clause(clause: str, *, strip_chars: str, allow_dot_dash: bool) -> list[str]:
    tokens: list[str] = []
    start = -1
    for i, ch in enumerate(clause):
        if ch in _LIST_SEPARATORS or ch.isspace():
            if start != -1:
                tokens.append(clause[start:i])
                start = -1
        elif start == -1:
            start = i
    if start != -1:
        tokens.append(clause[start:])
    cleaned = [tok.strip(strip_chars) for tok in tokens]
    return list(dict.fromkeys(tok for tok in cleaned if tok and _is_field_identifier(tok, allow_dot_dash=allow_dot_dash)))


def _compile_schema_criterion(spec: CriterionSpec, artifact_path: str) -> AssertionRule | None:
    expr = (spec.check_expr or "").strip()
    if not expr:
        return None
    if expr.startswith("json_keys:"):
        keys = [k.strip() for k in expr.removeprefix("json_keys:").split(",") if k.strip()]
        if keys:
            return AssertionRule(
                key=spec.id, kind="json_keys", target=artifact_path, expected=keys,
                required=(spec.severity == "hard"), description=spec.description,
            )
    if expr.startswith("csv_columns:"):
        cols = [c.strip() for c in expr.removeprefix("csv_columns:").split(",") if c.strip()]
        if cols:
            return AssertionRule(
                key=spec.id, kind="csv_schema", target=artifact_path, expected={"columns": cols},
                required=(spec.severity == "hard"), description=spec.description,
            )
    if expr.startswith("python_symbols:"):
        syms = [s.strip() for s in expr.removeprefix("python_symbols:").split(",") if s.strip()]
        if syms:
            return AssertionRule(
                key=spec.id, kind="python_ast_symbols", target=artifact_path, expected=syms,
                required=(spec.severity == "hard"), description=spec.description,
            )
    if expr.startswith("regex:"):
        pat = expr.removeprefix("regex:")
        if pat:
            return AssertionRule.from_dict({
                "key": spec.id,
                "kind": "regex_match",
                "target": artifact_path,
                "pattern": pat,
                "required": spec.severity == "hard",
                "description": spec.description,
            })
    if expr.startswith("forbid:"):
        pat = expr.removeprefix("forbid:")
        if pat:
            return AssertionRule.from_dict({
                "key": spec.id,
                "kind": "regex_forbid",
                "target": artifact_path,
                "pattern": pat,
                "required": spec.severity == "hard",
                "description": spec.description,
            })
    if expr.startswith("json_contract:") or expr.startswith("{"):
        raw = expr.removeprefix("json_contract:").strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(payload, dict) and payload.get("kind"):
            return AssertionRule.from_dict({
                "key": spec.id,
                "required": spec.severity == "hard",
                "description": spec.description,
                **payload,
            })
    return None


def _resolve_contract(ticket: OrganTicket, result: OrganResult) -> VerificationContract | None:
    raw_contract = ticket.routing.get("verification_contract")
    if isinstance(raw_contract, VerificationContract):
        return raw_contract
    if isinstance(raw_contract, dict) and raw_contract.get("rules"):
        try:
            return VerificationContract.from_dict(raw_contract)
        except (KeyError, TypeError, ValueError):
            return None

    schema_specs = [c for c in ticket.acceptance_criteria if c.mode == "schema" and c.check_expr]
    if not schema_specs:
        return None
    artifact = (result.artifact_paths[0] if result.artifact_paths else "")
    rules = tuple(
        rule for spec in schema_specs if (rule := _compile_schema_criterion(spec, artifact)) is not None
    )
    if not rules:
        return None
    safe_task_id = "".join(ch for ch in ticket.task_id if ch in _CONTRACT_ID_CHARS)[:24]
    return VerificationContract(
        contract_id=f"vc_{safe_task_id}",
        version=1,
        artifact=artifact,
        rules=rules,
    )


def evaluate_explicit_contracts(
    ticket: OrganTicket,
    result: OrganResult,
    *,
    read_text: Callable[[str], str | None],
    packs: VerifierPackRegistry | None = None,
) -> list[CriterionVerdict]:
    """Evaluate only explicitly declared contracts and schema assertions (Layer 2)."""
    contract = _resolve_contract(ticket, result)
    if contract is None:
        return []
    target_path = contract.artifact or (result.artifact_paths[0] if result.artifact_paths else "")
    text = read_text(target_path) if target_path else None
    sources = {p: txt for p in contract.sources if (txt := read_text(p)) is not None} if contract.sources else None
    severity_by_key = {r.key: ("hard" if r.required else "soft") for r in contract.rules}

    raw_checks = evaluate_contract(contract, text=text, sources=sources, result=result)
    verdicts: list[CriterionVerdict] = []
    for item in raw_checks:
        key = str(item.get("key") or "contract")
        status = str(item.get("status") or "unknown")
        if status not in ("passed", "failed", "unknown"):
            status = "unknown"
        verdicts.append(CriterionVerdict(
            criterion_id=key,
            layer="contract",
            status=status,  # type: ignore[arg-type]
            severity=severity_by_key.get(key, "hard"),  # type: ignore[arg-type]
            detail=str(item.get("detail") or ""),
            evidence=target_path if status != "passed" else "",
        ))
    return verdicts


def compile_contract_from_text(instruction: str, artifact: str, acceptance: str = "") -> VerificationContract | None:
    """Compile explicit JSON/CSV/Python-AST requirements into a VerificationContract."""
    text = f"{instruction}\n{acceptance}"
    lower = artifact.lower()
    rules: list[AssertionRule] = []
    if lower.endswith(".json"):
        clause = _extract_clause_after_triggers(text, _JSON_TRIGGERS)
        if clause:
            keys = _split_identifier_clause(clause, strip_chars=" `\"'「」“”", allow_dot_dash=True)
            if keys:
                rules.append(AssertionRule(key="json_keys", kind="json_keys", expected=keys))
    elif lower.endswith(".csv"):
        clause = _extract_clause_after_triggers(text, _CSV_TRIGGERS)
        if clause:
            cols = _split_identifier_clause(clause, strip_chars=" `\"'「」“”", allow_dot_dash=True)
            if cols:
                rules.append(
                    AssertionRule(key="csv_schema", kind="csv_schema", expected={"columns": cols})
                )
    elif lower.endswith(".py"):
        clause = _extract_clause_after_triggers(text, _PY_TRIGGERS)
        if clause:
            syms = _split_identifier_clause(clause, strip_chars=" `\"'「」“”()", allow_dot_dash=False)
            if syms:
                rules.append(
                    AssertionRule(key="python_ast_symbols", kind="python_ast_symbols", expected=syms)
                )
    if not rules:
        return None
    cid = "vc_" + sha256(f"{artifact}\n{text}".encode("utf-8")).hexdigest()[:12]
    return VerificationContract(contract_id=cid, version=1, artifact=artifact, rules=tuple(rules))
