"""Claude's synchronous tool gate reuses the application spinal policy."""

import json
import os
import sys
from pathlib import Path


def _unwrap_outer_parens(text: str) -> str:
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        depth = 0
        wraps_all = True
        for idx, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(text) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            text = text[1:-1]
        else:
            break
    return text


def _extract_rule_phrases(spec: object) -> list[str]:
    if isinstance(spec, (list, tuple)):
        return [" ".join(str(item).split()) for item in spec if isinstance(item, str) and item.strip()]
    if not isinstance(spec, str) or not spec:
        return []
    body = _unwrap_outer_parens(spec)
    phrases: list[str] = []
    start = 0
    depth = 0
    for idx, ch in enumerate(body):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "|" and depth == 0:
            phrases.append(body[start:idx])
            start = idx + 1
    phrases.append(body[start:])
    normalized: list[str] = []
    for raw in phrases:
        cleaned = raw.replace("\\s+", " ").replace("\\s*", " ")
        cleaned = " ".join(cleaned.split())
        if cleaned:
            normalized.append(cleaned)
    return normalized


def _rule_matches(command_norm: str, command_folded: str, spec: object, ignore_case: bool) -> bool:
    haystack = command_folded if ignore_case else command_norm
    for phrase in _extract_rule_phrases(spec):
        needle = phrase.casefold() if ignore_case else phrase
        if needle and needle in haystack:
            return True
    return False


def claude_pre_tool_use(rules: list[tuple[str, str, int]]) -> int:
    try:
        event = json.load(sys.stdin)
        command = event["tool_input"]["command"]
        if not isinstance(command, str):
            return 2
        command_norm = " ".join(command.split())
        command_folded = command_norm.casefold()
        rule = None
        for entry in rules:
            if len(entry) == 3:
                name, spec, flags = entry
                ignore_case = bool(flags & 2) if isinstance(flags, int) else True
            elif len(entry) == 2:
                name, spec = entry
                ignore_case = True
            else:
                continue
            if _rule_matches(command_norm, command_folded, spec, ignore_case):
                rule = name
                break
        if rule is None:
            return 0
        with Path(os.environ["HA_CLI_HOOK_LOG"]).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"rule": rule}) + "\n")
        print(f"Human Agent blocked the operation ({rule}).", file=sys.stderr)
    except (ValueError, KeyError, TypeError, OSError):
        print("Human Agent could not validate this tool action.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(claude_pre_tool_use(json.loads(sys.argv[1])))
