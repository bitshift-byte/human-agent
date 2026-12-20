"""Read-only acceptance adapter sharing the authorized writer's workspace boundary."""

from collections.abc import Collection
import asyncio
from threading import Lock
from hashlib import sha256
from pathlib import Path

from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceBoundaryError, WorkspaceFiles
from human_agent.contracts import OrganResult, VerifiedFile
from human_agent.core.acceptance import VerifierPackRegistry, compile_requirements, evaluate, suggest_repair

from .spreadsheets import read_sheet
from .diagrams import render_diagrams
import re


def _text(data: bytes | None) -> str | None:
    if data is not None and b"\0" not in data:
        try:
            return data.decode("utf-8-sig")
        except UnicodeError:
            return None
    return None


class AcceptanceVerifier:
    def __init__(self, workspace: Path, protected_paths: Collection[Path] = (), *, enhanced: bool = False,
                 artifacts_dir: Path | None = None, packs: VerifierPackRegistry | None = None):
        self.artifacts = WorkspaceFiles(artifacts_dir, (), write_roots=[]) if artifacts_dir else None
        self._rendered = {}
        self._render_lock = Lock()
        self.enhanced = enhanced
        self.packs = packs
        self.files = WorkspaceFiles(workspace, protected_paths, write_roots=[])

    def _read(self, path: str) -> bytes | None:
        if (not path or any(p in ("", ".", "..") for p in path.split("/"))
                or any(c in path for c in "\\:\0\n\r")):
            return None
        try:
            files = self.files
            if path.startswith("app-artifacts/"):
                if not self.artifacts:
                    return None
                files, path = self.artifacts, path.removeprefix("app-artifacts/")
            with files.open_file(files.relative_path(path)) as stream:
                data = stream.read(1_048_577)
            return data if len(data) <= 1_048_576 else None
        except (OSError, WorkspaceBoundaryError):
            return None

    def render(self, text):
        blocks = re.findall(r"(?ims)^[ \t]*```mermaid[ \t]*\n(.*?)^[ \t]*```[ \t]*$",text)
        if not blocks:
            return None
        # Store only a bounded set of validated diagram digests, never document text.
        key = sha256(repr(blocks).encode()).digest()
        with self._render_lock:
            outcome = self._rendered.get(key)
        if outcome is None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                outcome = render_diagrams(blocks)
                if outcome is not None:
                    with self._render_lock:
                        if len(self._rendered) >= 64:
                            self._rendered.pop(next(iter(self._rendered)))
                        self._rendered[key] = outcome
            else:
                return dict(key="render", status="unknown", detail="当前版本尚无图表渲染回执，请重新核对。")
        if outcome is None:
            return dict(key="render",status="unknown",detail="缺少本地浏览器或受信 Mermaid 版本，暂未确认显示。")
        return dict(key="render",status="passed" if outcome else "failed",
                    detail=f"已本地渲染 {len(blocks)} 张图。" if outcome else "图表无法渲染，请检查 Mermaid 语法。")

    def digest(self, path: str) -> str:
        data = self._read(path)
        return sha256(data).hexdigest() if data is not None else ""

    def matches(self, path: str, digest: str) -> bool:
        return bool(digest) and self.digest(path) == digest

    def freeze(self, instruction: str, artifact: str, contains: str, acceptance: str) -> dict:
        spec = compile_requirements(instruction, artifact, contains, acceptance, enhanced=self.enhanced)
        for source in spec["sources"]:
            source["digest"] = self.digest(source["path"])
        return spec

    def _sources(self, spec: dict) -> dict[str, str] | None:
        sources = {}
        for source in spec["sources"]:
            if not source["digest"]:
                return None
            data = self._read(source["path"])
            if data is None or sha256(data).hexdigest() != source["digest"]:
                return None
            value = _text(data)
            if value is None:
                return None
            sources[source["path"]] = value
        return sources

    def evidence_text(self, spec: dict, file: VerifiedFile,
                      staged: str | None = None) -> tuple[str, dict[str, str]] | None:
        if not file or not file.digest or not file.path or file.path != spec["artifact"]:
            return None
        data = self._read(file.path) if staged is None else staged.encode()
        if data is None or len(data) > 1_048_576 or sha256(data).hexdigest() != file.digest:
            return None
        text = _text(data)
        if text is None:
            return None
        sources = self._sources(spec)
        return (text, sources) if sources is not None else None

    def verify(self, spec: dict, file: VerifiedFile | None, result: OrganResult | None = None) -> list[dict]:
        if not spec["artifact"] or not file or not file.digest:
            return evaluate(spec, result=result, packs=self.packs)
        if file.path != spec["artifact"]:
            return evaluate(spec, path=(False, "写入回执的路径与指定产物不一致。"), packs=self.packs)
        path = (True, "指定产物与写入回执一致。")
        if len(file.digest) != 64 and set(spec["required"]) <= {"path", "contains", "review"}:
            # Legacy receipt providers expose an opaque id and only the verified prefix.
            return evaluate(spec, path=path, text="\n".join(file.lines), packs=self.packs)
        data = self._read(file.path)
        if data is None or sha256(data).hexdigest() != file.digest:
            return evaluate(spec, path=(None, "无法回读同一版本的产物，请核对文件。"), packs=self.packs)
        return self._verify_bytes(spec, data, path, self._sources(spec), result)

    def _verify_bytes(self, spec, data, path, sources, result=None):
        if len(data) > 1_048_576:
            return evaluate(spec, path=(None, "文件超过可验收大小。"), packs=self.packs)
        sheet = read_sheet(data, spec) if spec["kind"] == "spreadsheet" else None
        text = None if spec["artifact"].lower().endswith(".xlsx") else _text(data)
        return evaluate(spec, path=path, text=text, sheet=sheet, sources=sources, result=result, packs=self.packs)

    def verify_text(self, spec: dict, text: str) -> list[dict]:
        return self._verify_bytes(spec, text.encode(), (True, "临时副本使用指定产物路径。"), self._sources(spec))

    def repair(self, spec: dict, file: VerifiedFile, checks: list[dict], *,
               staged_text: str | None = None) -> str | None:
        if not spec.get("repairable", spec["kind"] == "card") or file.path != spec["artifact"]:
            return None
        if spec.get("enhanced") and not self.enhanced:
            return None
        data = self._read(file.path) if staged_text is None else staged_text.encode()
        if data is None or sha256(data).hexdigest() != file.digest or (text := _text(data)) is None:
            return None
        sources = self._sources(spec)
        path = (True, "指定产物与写入回执一致。" if staged_text is None else "临时副本使用指定产物路径。")
        current = self._verify_bytes(spec, data, path, sources)
        if current != checks:
            return None
        proposal = suggest_repair(spec, text, sources, current)
        if proposal:
            candidate = ("\ufeff" if data.startswith(b"\xef\xbb\xbf") else "") + proposal
            if all(c["status"] == "passed" for c in self.verify_text(spec, candidate)):
                return candidate
        return None
