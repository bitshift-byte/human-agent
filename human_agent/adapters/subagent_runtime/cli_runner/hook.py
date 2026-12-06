"""Claude's synchronous tool gate reuses the application spinal policy."""

import json
import os
import re
import sys
from pathlib import Path

def claude_pre_tool_use(rules: list[tuple[str, str, int]]) -> int:
    try:
        event = json.load(sys.stdin)
        command = event["tool_input"]["command"]
        if not isinstance(command, str):
            return 2
        rule = next((name for name, pattern, flags in rules if re.search(pattern, command, flags)), None)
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
