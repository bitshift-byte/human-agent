"""Fixed Docker trials. There are no host mounts, free-form commands or runtime downloads."""

import json
import re
import shutil
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from threading import Lock

from human_agent.adapters.subagent_runtime.command_sandbox import (
    DOCKER_IMAGE,
    DOCKER_PROXIES,
    docker_query,
    docker_ready,
    remove_container,
)

from .templates import SCRIPT, SCRIPT_DIGEST

_UNAVAILABLE = "请启动本机 Linux Docker、准备 python:3.13-slim 镜像后重新生成实验单，或先复算已有数据。"
_LABEL = "human-agent.trial"


def _name(trial):
    if not re.fullmatch("[a-f0-9]{32}", trial["id"]):
        raise ValueError("实验编号无效。")
    return "human-agent-trial-" + trial["id"]


def _arguments(docker, trial):
    return [
        docker,
        "create",
        "-i",
        "--rm",
        "--name",
        _name(trial),
        "--pull=never",
        "--init",
        "--label",
        f"{_LABEL}={trial['snapshot_id']}",
        "--network=none",
        "--ipc=none",
        "--cgroupns=private",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges=true",
        "--no-healthcheck",
        "--cpus=1",
        "--memory=128m",
        "--memory-swap=128m",
        "--pids-limit=32",
        "--ulimit",
        "nofile=128:128",
        "--ulimit",
        "core=0:0",
        "--log-driver=none",
        "--tmpfs",
        "/tmp:rw,nodev,nosuid,noexec,size=8m,mode=1777",
        "--workdir=/tmp",
        "--env",
        "HOME=/tmp",
        *(arg for key in DOCKER_PROXIES for arg in ("--env", f"{key}=")),
        "--entrypoint=/usr/bin/timeout",
        trial["image"],
        "-k",
        "1s",
        f"{trial['max_seconds']}s",
        "/usr/local/bin/python",
        "-I",
        "-B",
        "-c",
        SCRIPT,
    ]


def _engine(docker):
    engine = docker_query(docker, "info", "--format", "{{.ID}}")
    if engine.returncode or not engine.stdout.strip():
        raise ValueError(_UNAVAILABLE)
    return sha256(engine.stdout.strip().encode()).hexdigest()


class DockerTrials:
    def __init__(self, workspace: Path | None = None):
        self.workspace = workspace.resolve() if workspace else None
        # Serialize create with cleanup, so a concurrent cancel cannot report absence
        # while the engine is still registering the container.
        self._creation = Lock()

    def _cli(self):
        docker = shutil.which("docker")
        if not docker or (self.workspace and Path(docker).resolve().is_relative_to(self.workspace)):
            return None
        return str(Path(docker).absolute())  # OrbStack dispatches by the symlink name.

    def environment(self):
        try:
            docker = self._cli()
            if docker and docker_ready(docker):
                image = docker_query(docker, "image", "inspect", "--format", "{{.Id}}", DOCKER_IMAGE)
                if not image.returncode and re.fullmatch("sha256:[a-f0-9]{64}", image.stdout.strip()):
                    return {
                        "image": image.stdout.strip(),
                        "engine": _engine(docker),
                        "script_digest": SCRIPT_DIGEST,
                        "cpu_limit": 1,
                        "memory_mb": 128,
                        "tmpfs_mb": 8,
                        "network": False,
                    }
        except (OSError, subprocess.TimeoutExpired):
            pass
        raise ValueError(_UNAVAILABLE)

    def run(self, trial, inputs, authorized):
        # The owner calls cleanup even after a timeout or a malformed response.
        start = time.monotonic()
        docker = self._cli()
        if not docker or self.environment() != trial["environment"]:
            raise ValueError("镜像或模板已变更，请重新生成实验单。")
        with self._creation:
            if not authorized():
                return {"rounds": [], "reason": "许可已撤回或已取消。"}
            try:
                created = docker_query(*_arguments(docker, trial))
            except subprocess.TimeoutExpired as exc:
                raise ValueError(_UNAVAILABLE) from exc
        identifier = created.stdout.strip()
        if created.returncode or not re.fullmatch("[0-9a-f]{64}", identifier):
            raise ValueError(_UNAVAILABLE)
        if not authorized():
            return {"rounds": [], "reason": "许可已撤回或已取消。"}
        timeout = trial["max_seconds"] - (time.monotonic() - start)
        if timeout <= 0:
            return {"rounds": [], "reason": "准备环境超时。"}
        try:
            result = subprocess.run(
                [docker, "start", "--attach", "--interactive", identifier],
                input=json.dumps(inputs, allow_nan=False).encode(),
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            output = result.stdout
            reason = "" if result.returncode == 0 else "容器未正常结束。"
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or b""
            reason = "实验超时。"
        rounds = []
        for line in output.splitlines():
            try:
                rounds.append(json.loads(line))
            except ValueError:
                reason = "回执不完整。"
                break
        return {"rounds": rounds, "reason": reason}

    def cleanup(self, trial):
        """On recovery remove only the container belonging to this exact approval."""
        with self._creation:
            return self._remove(trial)

    def _remove(self, trial):
        try:
            docker = self._cli()
            if not docker or not docker_ready(docker) or _engine(docker) != trial["environment"]["engine"]:
                return False
            name = _name(trial)
            found = docker_query(
                docker,
                "container",
                "inspect",
                "--format",
                '{{.Id}} {{index .Config.Labels "human-agent.trial"}}',
                name,
            )
            if found.returncode:
                return (
                    "no such container" in found.stderr.casefold()
                    or "no such object" in found.stderr.casefold()
                )
            identifier, label = found.stdout.strip().split()
            return bool(
                re.fullmatch("[a-f0-9]{64}", identifier)
                and label == trial["snapshot_id"]
                and remove_container(docker, identifier)
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False


__all__ = ["DockerTrials"]
