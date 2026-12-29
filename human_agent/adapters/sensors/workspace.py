"""Read bounded, configured workspace observations and their local receipts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import subprocess
from collections.abc import Collection, Iterator
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceBoundaryError, WorkspaceFiles
from human_agent.contracts import ObservationEvent, ObservationSourceKind, observation_text


logger = logging.getLogger(__name__)
_ALARM_WORDS = frozenset({"error", "critical", "fatal", "exception", "traceback"})
_NUM_SEPS = frozenset("T:.-+")
_TAIL_BYTES = 8192


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _has_alarm_word(line: str) -> bool:
    lowered = line.lower()
    n = len(lowered)
    i = 0
    while i < n:
        if _is_word_char(lowered[i]):
            start = i
            while i < n and _is_word_char(lowered[i]):
                i += 1
            if lowered[start:i] in _ALARM_WORDS:
                return True
        else:
            i += 1
    return False


def _mask_numeric_tokens(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i].isdecimal() and (i == 0 or not _is_word_char(text[i - 1])):
            j = i
            while j < n and text[j].isdecimal():
                j += 1
            best_end = j if (j == n or not _is_word_char(text[j])) else -1
            while j + 1 < n and text[j] in _NUM_SEPS and text[j + 1].isdecimal():
                j += 1
                while j < n and text[j].isdecimal():
                    j += 1
                if j == n or not _is_word_char(text[j]):
                    best_end = j
            if best_end != -1:
                out.append("#")
                i = best_end
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _iter_git_index_entries(raw: bytes) -> Iterator[tuple[bytes, int, int, int]]:
    pos = 0
    total = len(raw)
    while pos < total:
        nul = raw.find(b"\0", pos)
        if nul == -1:
            break
        path_bytes = raw[pos:nul]
        cur = nul + 1
        lines: list[bytes] = []
        valid = True
        for _ in range(5):
            nl = raw.find(b"\n", cur)
            if nl == -1:
                valid = False
                break
            lines.append(raw[cur:nl])
            cur = nl + 1
        if not valid:
            pos = nul + 1
            continue
        if (
            path_bytes
            and len(lines[0]) > 9
            and lines[0].startswith(b"  ctime: ")
            and lines[1].startswith(b"  mtime: ")
            and len(lines[2]) > 7
            and lines[2].startswith(b"  dev: ")
            and len(lines[3]) > 7
            and lines[3].startswith(b"  uid: ")
            and lines[4].startswith(b"  size: ")
        ):
            sec_b, colon, nsec_b = lines[1][9:].partition(b":")
            size_b, tab_sep, flags_b = lines[4][8:].partition(b"\tflags: ")
            if (
                colon
                and tab_sep
                and flags_b
                and sec_b.isdigit()
                and nsec_b.isdigit()
                and size_b.isdigit()
            ):
                yield path_bytes, int(sec_b), int(nsec_b), int(size_b)
                pos = cur
                continue
        pos = nul + 1


class WorkspaceProbe:
    def __init__(
        self, workspace: Path, protected_paths: Collection[Path] = (), *,
        test_reports: Collection[str] = ("test-results.json",), logs: Collection[str] = ("logs/application.log",),
    ) -> None:
        self._workspace = workspace.resolve()
        self._files = WorkspaceFiles(workspace, protected_paths)
        self._reports = {
            **{f"test:{path}": path for path in test_reports if path and not Path(path).is_absolute()},
            **{f"log:{path}": path for path in logs if path and not Path(path).is_absolute()},
        }
        self._last_value: dict[str, str] = {}

    async def collect(self) -> list[ObservationEvent]:
        return await asyncio.to_thread(self._collect)

    def _collect(self) -> list[ObservationEvent]:
        observations: list[ObservationEvent] = []
        try:
            git_status = self._git_status()
            if git_status and self._changed("git:status", git_status):
                observations.append(ObservationEvent.create(
                    ObservationSourceKind.WORKSPACE_FS, "workspace:git", "Git 工作区变化", git_status,
                    severity_hint=0.30, raw_ref="git:status",
                ))
            elif not git_status:
                self._last_value.pop("git:status", None)
        except (OSError, subprocess.SubprocessError):
            logger.warning("Workspace Git patrol skipped", exc_info=True)
        for ref in self._reports:
            try:
                observation = self._report_observation(ref)
                if observation is not None:
                    observations.append(observation)
            except FileNotFoundError:
                self._last_value.pop(ref, None)
            except (OSError, ValueError):
                logger.warning("Configured workspace receipt could not be read", exc_info=True)
        return observations

    def _git_status(self) -> str | None:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env["GIT_NO_LAZY_FETCH"] = "1"
        git = ["git", "--no-optional-locks", "--no-pager", "-c", "core.fsmonitor=false"]
        options = {"cwd": self._workspace, "env": env, "capture_output": True, "timeout": 3, "check": False}
        staged = subprocess.run([
            *git, "diff", "--cached", "--name-only", "-z", "--no-renames", "--no-ext-diff",
            "--no-textconv", "--ignore-submodules=all", "--",
        ], **options)
        if staged.returncode:
            return None
        index = subprocess.run([*git, "ls-files", "--cached", "--debug", "-z", "--"], **options)
        if index.returncode:
            return None
        changed = 0
        for path_bytes, mtime_sec, mtime_nsec, expected_size in _iter_git_index_entries(index.stdout):
            original = mtime_sec * 1_000_000_000 + mtime_nsec
            if not original:
                continue
            try:
                relative = self._files.relative_path(os.fsdecode(path_bytes))
                path = self._workspace / relative
                if not path.parent.resolve().is_relative_to(self._workspace):
                    continue
                stats = path.lstat()
                changed += int(stats.st_mtime_ns != original or stats.st_size != expected_size)
            except FileNotFoundError:
                changed += 1
            except (OSError, WorkspaceBoundaryError):
                continue
        staged_count = staged.stdout.count(b"\0")
        if staged_count or changed:
            return f"Git 暂存区有 {staged_count} 个路径变动，另有 {changed} 个已跟踪路径的文件元数据与索引不同。"
        return ""

    def _changed(self, ref: str, value: str) -> bool:
        digest = hashlib.sha256(value.encode()).hexdigest()
        changed = self._last_value.get(ref) != digest
        self._last_value[ref] = digest
        return changed

    def _read_tail(self, ref: str) -> str:
        path = self._files.relative_path(self._reports[ref])
        with self._files.open_file(path) as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - _TAIL_BYTES))
            return stream.read(_TAIL_BYTES).decode("utf-8", errors="replace")

    def _report_observation(self, ref: str) -> ObservationEvent | None:
        raw = self._read_tail(ref)
        label = Path(self._reports[ref]).name
        if ref.startswith("test:"):
            if not self._changed(ref, raw):
                return None
            receipt = self._test_receipt(raw)
            if receipt is None or receipt[0] == 0:
                return None
            code, detail = receipt
            return ObservationEvent.create(
                ObservationSourceKind.WORKSPACE_FS, ref, "工作区测试失败",
                f"{label} 记录测试失败，exit_code={code}。{detail}", raw_ref=ref,
                severity_hint=0.92, incident_key=f"{code}:{detail}",
            )
        lines = [line for line in raw.splitlines()[-40:] if _has_alarm_word(line)]
        if not self._changed(ref, "\n".join(lines)) or not lines:
            return None
        last = observation_text(lines[-1], 420)
        signature = _mask_numeric_tokens(last)
        return ObservationEvent.create(
            ObservationSourceKind.LOG_ANOMALY, ref, "工作区日志出现错误",
            f"{label} | {last}", raw_ref=ref, severity_hint=0.94, incident_key=signature,
        )

    @staticmethod
    def _test_receipt(raw: str) -> tuple[int, str] | None:
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(payload, dict) or type(payload.get("exit_code")) is not int:
            return None
        detail = payload.get("summary")
        return payload["exit_code"], observation_text(detail, 450) if isinstance(detail, str) else ""

    def reference(self, path: str) -> str | None:
        """Map external receipt names to files explicitly configured on this host."""
        return next((ref for ref, configured in self._reports.items() if configured == path), None)

    def describe(self) -> dict[str, object]:
        return {
            "kind": "workspace_probe",
            "git_watched": True,
            "logs": sorted(path for key, path in self._reports.items() if key.startswith("log:")),
            "test_reports": sorted(path for key, path in self._reports.items() if key.startswith("test:")),
        }

    async def read(self, observation: ObservationEvent) -> str:
        ref = observation.raw_ref or ""
        if ref == "git:status" and observation.source_kind == ObservationSourceKind.WORKSPACE_FS:
            status = await asyncio.to_thread(self._git_status)
            return "" if status is None else status or "当前 Git 暂存与已跟踪文件的元数据无变化。"
        if ref not in self._reports:
            return ""
        try:
            raw = await asyncio.to_thread(self._read_tail, ref)
        except (OSError, WorkspaceBoundaryError):
            return ""
        if ref.startswith("test:"):
            receipt = self._test_receipt(raw)
            if receipt is not None:
                code, detail = receipt
                return f"当前测试回执 exit_code={code}。{detail}"
            return ""
        return observation_text(raw[-2400:], 1600)
