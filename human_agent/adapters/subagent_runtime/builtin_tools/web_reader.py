"""Bounded, read-only retrieval of explicit public source URLs."""

from __future__ import annotations

import ipaddress
import socket
import time
from collections.abc import Collection
from html.parser import HTMLParser

import httpx
from langchain_core.tools import ToolException

_MAX_BODY_BYTES = 512 * 1024
_TIMEOUT = 10.0


class _PageText(HTMLParser):
    _OMIT = {"script", "style"}

    def __init__(self) -> None:
        super().__init__()
        self._ignored = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._OMIT:
            self._ignored += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._OMIT:
            self._ignored = max(0, self._ignored - 1)

    def handle_data(self, data: str) -> None:
        if not self._ignored:
            self.chunks.append(data)


def _parse_url(value: str) -> httpx.URL:
    if len(value) > 8000:
        raise ToolException("该网页地址超过长度限制。")
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise ToolException("该网页地址无效。") from exc
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.port is not None:
        raise ToolException("网页读取只接受不带身份信息的标准 HTTP(S) 地址。")
    return url.copy_with(fragment=None)


def explicit_web_urls(values: Collection[str]) -> frozenset[httpx.URL]:
    allowed = set()
    for value in values:
        try:
            allowed.add(_parse_url(value))
        except ToolException:
            continue
    return frozenset(allowed)


def _public_address(url: httpx.URL) -> str:
    try:
        answers = socket.getaddrinfo(
            url.raw_host.decode("ascii"), 443 if url.scheme == "https" else 80, type=socket.SOCK_STREAM,
        )
        addresses = {ipaddress.ip_address(answer[4][0]) for answer in answers}
    except (OSError, ValueError) as exc:
        raise ToolException("无法解析用户提供的网页地址。") from exc
    if not addresses or any(
        not address.is_global or address.is_multicast or address.is_reserved
        or (isinstance(address, ipaddress.IPv6Address) and address.is_site_local)
        for address in addresses
    ):
        raise ToolException("该网页地址解析到受保护的网络范围。")
    # Dial the checked numeric address while retaining the original TLS identity and HTTP Host.
    return str(min(addresses, key=lambda address: (address.version, int(address))))


def read_public_webpage(value: str, allowed_urls: Collection[httpx.URL]) -> str:
    url = _parse_url(value)
    if url not in allowed_urls:
        raise ToolException("请使用用户在本工单明确提供的网页链接。")
    pinned_url = url.copy_with(host=_public_address(url))
    headers = {"Host": url.netloc.decode("ascii"), "User-Agent": "HumanAgent/2.0", "Accept-Encoding": "identity"}
    deadline = time.monotonic() + _TIMEOUT
    body = bytearray()
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=_TIMEOUT) as client, client.stream(
            "GET", pinned_url, headers=headers, extensions={"sni_hostname": url.raw_host.decode("ascii")},
        ) as response:
            if response.is_redirect:
                raise ToolException("网页返回了重定向。请用户提供最终网页链接。")
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ToolException("该网页使用了当前读取工具不支持的内容编码。")
            for chunk in response.iter_bytes(chunk_size=16 * 1024):
                if time.monotonic() > deadline:
                    raise ToolException("读取网页超时。")
                body.extend(chunk[:_MAX_BODY_BYTES - len(body)])
                if len(body) >= _MAX_BODY_BYTES:
                    break
            raw = body.decode(response.encoding or "utf-8", errors="replace")
    except httpx.HTTPError as exc:
        raise ToolException("无法读取用户提供的网页。") from exc

    parser = _PageText()
    parser.feed(raw)
    parser.close()
    return " ".join(" ".join(parser.chunks).split())[:3500]
