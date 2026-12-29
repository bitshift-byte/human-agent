"""HTTP transport primitives: request parsing, origin/token checks, static files, artifacts, JSON, and SSE."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import os
import stat
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, unquote, urlparse

if TYPE_CHECKING:
    from .server import DashboardServer, StreamQueue

logger = logging.getLogger(__name__)
_IDENTIFIER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
MAX_REQUEST_BYTES = 768 * 1024
MAX_ATTACHMENT_REQUEST_BYTES = 10 * 1024 * 1024
DESKTOP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; frame-src 'self' blob:; worker-src 'self' blob:; "
    "connect-src 'self' ipc: http://ipc.localhost https://ipc.localhost; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def is_identifier(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 64 and all(ch in _IDENTIFIER_CHARS for ch in value)


def file_revision(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


class ArtifactChanged(Exception):
    pass


class ArtifactTooLarge(Exception):
    pass


def read_artifact(path: Path, revision: str | None, limit: int | None) -> bytes:
    expected = revision[7:] if revision and revision.startswith("sha256:") else None
    if expected is not None:
        revision = None
    with path.open("rb") as file:
        info = os.fstat(file.fileno())
        if revision is not None and file_revision(info) != revision:
            raise ArtifactChanged
        if limit is not None and info.st_size > limit:
            raise ArtifactTooLarge
        data = file.read() if limit is None else file.read(limit + 1)
        if limit is not None and len(data) > limit:
            raise ArtifactTooLarge
        if revision is not None and file_revision(os.fstat(file.fileno())) != revision:
            raise ArtifactChanged
        if expected is not None and hashlib.sha256(data).hexdigest() != expected:
            raise ArtifactChanged
        return data


async def parse_http_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, list[str]], dict[str, str]] | None:
    """Read request line and headers from stream; return None on empty or malformed line."""
    request_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
    if not request_line:
        return None
    parts = request_line.decode("utf-8", errors="replace").strip().split(" ")
    if len(parts) < 2:
        return None
    method, raw_target = parts[0].upper(), parts[1]
    target = urlparse(raw_target)
    path = unquote(target.path)
    query = parse_qs(target.query)

    headers: dict[str, str] = {}
    while True:
        hline = await reader.readline()
        if not hline or hline in (b"\r\n", b"\n"):
            break
        decoded = hline.decode("utf-8", errors="replace").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return method, path, query, headers


def accepts_request(server: DashboardServer, headers: dict[str, str]) -> bool:
    host = headers.get("host", "").lower()
    allowed_hosts = server._hosts | {f"{name}:{server.bound_port}" for name in server._hosts}
    origin = headers.get("origin")
    return (
        host in allowed_hosts
        and (origin is None or origin.lower() == f"http://{host}")
        and headers.get("sec-fetch-site") in (None, "same-origin", "none")
    )


def inline_mime_and_csp(filename: str) -> tuple[str, str | None, bool]:
    ext = Path(filename).suffix.lower()
    image_mimes = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".ico": "image/x-icon",
    }
    if ext in image_mimes:
        return image_mimes[ext], None, True
    if ext == ".svg":
        return "image/svg+xml", "sandbox", True
    if ext in (".html", ".htm"):
        return "text/html; charset=utf-8", "sandbox allow-scripts", True
    if ext == ".json":
        return "application/json; charset=utf-8", None, True
    if ext in (
        ".md", ".markdown", ".txt", ".log", ".csv", ".py", ".ts", ".tsx",
        ".js", ".jsx", ".css", ".yaml", ".yml", ".xml", ".patch",
    ):
        return "text/plain; charset=utf-8", None, True
    return "application/octet-stream", None, False


def artifact_path(server: DashboardServer, rel: str) -> Path | None:
    relative = Path(rel)
    if relative.is_absolute() or any(part.startswith(".") for part in relative.parts):
        return None
    prefix, _, tail = rel.partition("/")
    root = server._app_file_dirs.get(prefix, server._workspace_dir)
    if root is None:
        return None
    path = (root / (tail if prefix in server._app_file_dirs else rel)).resolve()
    if path.is_relative_to(root) and not any(part.startswith(".") for part in path.relative_to(root).parts):
        return path
    return None


def artifact_revision(server: DashboardServer, rel: str) -> str:
    try:
        path = artifact_path(server, rel)
        if path is not None:
            info = path.stat()
            if stat.S_ISREG(info.st_mode):
                return file_revision(info)
    except (OSError, RuntimeError, ValueError):
        return "unavailable"
    return "unavailable"


async def send_json(writer: asyncio.StreamWriter, status: int, data: dict[str, Any]) -> None:
    reason = HTTPStatus(status).phrase
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    header = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(raw)}\r\n"
        "Cache-Control: no-store\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("utf-8")
    writer.write(header + raw)
    await writer.drain()
    writer.close()


async def send_file(
    writer: asyncio.StreamWriter,
    raw: bytes,
    mime: str,
    filename: str | None = None,
    *,
    inline: bool = False,
    csp: str | None = None,
) -> None:
    mode = "inline" if inline else "attachment"
    disposition = f"Content-Disposition: {mode}; filename*=UTF-8''{quote(filename)}\r\n" if filename else ""
    csp_header = f"Content-Security-Policy: {csp}\r\n" if csp else ""
    header = (
        f"HTTP/1.1 200 OK\r\n"
        f"Content-Type: {mime}\r\n"
        f"Content-Length: {len(raw)}\r\n"
        f"{disposition}"
        f"{csp_header}"
        f"X-Content-Type-Options: nosniff\r\n"
        f"Cache-Control: no-cache\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("utf-8")
    writer.write(header + raw)
    await writer.drain()
    writer.close()


async def serve_static(server: DashboardServer, writer: asyncio.StreamWriter, path: str) -> None:
    directory = server._static_dir
    rel = "index.html" if path in ("", "/") else path.lstrip("/")
    if path == "/workspace":
        writer.write(
            b"HTTP/1.1 308 Permanent Redirect\r\nLocation: /workspace/\r\n"
            b"Content-Length: 0\r\nConnection: close\r\n\r\n"
        )
        await writer.drain()
        return
    if path.startswith("/workspace/"):
        if server._frontend_dir is None or not (server._frontend_dir / "index.html").is_file():
            await send_json(writer, 404, {"error": "请先在项目根目录运行 npm --prefix web run build"})
            return
        directory = server._frontend_dir
        rel = path.removeprefix("/workspace/") or "index.html"
    candidate = (directory / rel).resolve()
    if not candidate.is_relative_to(directory) or not candidate.is_file():
        await send_json(writer, 404, {"error": "static asset not found"})
        return

    mime, _ = mimetypes.guess_type(str(candidate))
    content_type = mime or "application/octet-stream"
    if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
        content_type += "; charset=utf-8"

    policy = DESKTOP_CSP if server._auth_token is not None and candidate.suffix.lower() == ".html" else None
    await send_file(writer, candidate.read_bytes(), content_type, csp=policy)


async def serve_task_file(
    server: DashboardServer, writer: asyncio.StreamWriter, url_path: str, *, inline: bool = False,
) -> None:
    task_id, _, index = url_path.removeprefix("/api/task-files/").partition("/")
    if is_identifier(task_id) and index.isascii() and index.isdecimal() and len(index) < 4:
        saved = server._history.get_artifact(task_id, int(index)) if server._history is not None else None
        rel, revision = saved or (server._brain.get_task_artifact(task_id, int(index)), None)
        path = artifact_path(server, rel) if rel else None
        if path is not None and path.is_file():
            try:
                limit = 64 * 1024 * 1024 if server._auth_token is not None else None
                raw = await asyncio.to_thread(read_artifact, path, revision, limit)
            except ArtifactChanged:
                await send_json(writer, 409, {"error": "这份任务文件已被修改，原版本不可用。"})
                return
            except ArtifactTooLarge:
                await send_json(writer, 413, {"error": "任务文件超过 64 MiB 的桌面读取上限。"})
                return
            except FileNotFoundError:
                pass
            else:
                if inline:
                    mime, csp, allow_inline = inline_mime_and_csp(path.name)
                    await send_file(writer, raw, mime, filename=path.name, inline=allow_inline, csp=csp)
                else:
                    await send_file(writer, raw, "application/octet-stream", filename=path.name)
                return
    await send_json(writer, 404, {"error": "找不到任务文件"})


async def serve_sse(server: DashboardServer, writer: asyncio.StreamWriter, session_id: str | None = None) -> None:
    header = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: text/event-stream; charset=utf-8\r\n"
        "Cache-Control: no-cache\r\n"
        "Connection: keep-alive\r\n\r\n"
    ).encode("utf-8")
    q: StreamQueue = asyncio.Queue(maxsize=128)
    server._sse_clients[q] = (writer, session_id)
    try:
        state = server.build_full_state() if session_id is None else server._workspace_snapshot(session_id)
        snapshot = json.dumps(state, ensure_ascii=False)
        writer.write(header + f"event: snapshot\ndata: {snapshot}\n\n".encode("utf-8"))
        await writer.drain()
        while not writer.is_closing():
            try:
                name, ev = await asyncio.wait_for(q.get(), timeout=15.0)
                prefix = f"event: {name}\n" if name else ""
                chunk = f"{prefix}data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
            except asyncio.TimeoutError:
                chunk = b": keepalive\n\n"
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        logger.debug("SSE client disconnected")
    except Exception:
        logger.debug("SSE stream terminated unexpectedly", exc_info=True)
    finally:
        server._sse_clients.pop(q, None)
        with contextlib.suppress(OSError):
            writer.close()
