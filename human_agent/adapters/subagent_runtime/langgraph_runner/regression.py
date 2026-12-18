"""Host-side assertions on values returned from immutable, offline Docker snapshots."""

import hashlib
import json
from pathlib import Path
import re
import shlex
import time

from ..command_sandbox import WorkspaceFiles, execute_workspace_command


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


class RegressionSuite:
    def __init__(self, path, scope, workspace):
        if not path or len(scope) != 1:
            raise ValueError(
                "请配置工作区外的 HUMAN_AGENT_REGRESSION_SUITE 并明确一个允许修改的 Python 文件。"
            )
        suite = Path(path).resolve(strict=True)
        if suite.is_relative_to(workspace.resolve()) or not suite.is_file() or suite.stat().st_size > 32768:
            raise ValueError("请将独立测试放在项目外并控制在 32 KB 内。")
        data = json.loads(suite.read_bytes())
        if not isinstance(data, dict) or set(data) != {"file", "function", "target", "regression", "hidden"}:
            raise ValueError("请提供目标、回归和独立反例。")
        if (
            scope != [data["file"]]
            or not re.fullmatch(r"(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", scope[0])
            or not re.fullmatch(r"[A-Za-z]\w*", str(data["function"]))
            or re.search(r"(^|/)(tests?/|test_|conftest\.py|setup\.py)|_test\.py$", scope[0])
        ):
            raise ValueError("测试与已批准的变更范围不符。")
        known = set()
        for group in ("target", "regression", "hidden"):
            rows = data[group]
            if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
                raise ValueError("独立测试每组需要 1 到 32 条。")
            for row in rows:
                if not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], list):
                    raise ValueError("每条测试需提供入参列表和预期输出。")
                key = canonical(row[0])
                if key in known:
                    raise ValueError("三组测试需要独立输入。")
                known.add(key)
        self.data = data
        self.digest = hashlib.sha256(canonical(data).encode()).hexdigest()

    def run(self, trees, snapshot, group, protected, timeout):
        inputs, expected = zip(*self.data[group])
        # Expected results stay outside the container. Test inputs never go in the model prompt.
        script = (
            "import runpy,json,sys; sys.path.insert(0,'.'); f=runpy.run_path(sys.argv[1])[sys.argv[2]]; "
            "print(json.dumps([f(*a) for a in json.loads(sys.argv[3])],allow_nan=False))"
        )
        command = shlex.join(
            ["python", "-I", "-B", "-c", script, self.data["file"], self.data["function"], canonical(inputs)]
        )
        begin = time.monotonic()
        with trees.snapshot_commit(snapshot) as root:
            output, evidence = execute_workspace_command(
                WorkspaceFiles(root, protected), command, timeout_s=timeout, pin_image=True
            )
        if not evidence["executed"] or evidence["exit_code"] != 0:
            raise ValueError("独立测试未正常运行。请检查 Docker、python:3.13-slim 镜像和函数入口。")
        if not evidence.get("image") or evidence["image"] != getattr(self, "image", evidence["image"]):
            raise ValueError("隔离镜像已变化。")
        self.image = evidence["image"]
        values = json.loads(output.partition("\n")[2])
        if not isinstance(values, list) or len(values) != len(expected):
            raise ValueError("独立断言缺少结果。")
        failures = [
            i
            for i, (value, answer) in enumerate(zip(values, expected))
            if canonical(value) != canonical(answer)
        ]
        return dict(
            snapshot=snapshot,
            command="docker-python:" + hashlib.sha256(command.encode()).hexdigest(),
            assertion=self.digest + ":" + group,
            count=len(inputs),
            skipped=0,
            failures=failures,
            process_exit_code=0,
            exit_code=int(bool(failures)),
            duration_ms=int(1000 * (time.monotonic() - begin)),
        )
