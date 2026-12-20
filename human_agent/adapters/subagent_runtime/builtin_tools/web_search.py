"""Bounded public web search adapter (Tavily / Brave / zero-config DuckDuckGo HTML fallback)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from langchain_core.tools import ToolException

from .web_reader import _parse_url

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class WebSearchResult:
    title: str
    url: str
    snippet: str = ""


class _DuckDuckGoHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self._in_snippet = False
        self._current_href = ""
        self._title_buf: list[str] = []
        self._snippet_buf: list[str] = []
        self.items: list[WebSearchResult] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._in_title = True
            self._current_href = attr_map.get("href") or ""
            self._title_buf = []
        elif tag in {"a", "div", "span"} and "result__snippet" in classes and self.items:
            self._in_snippet = True
            self._snippet_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = " ".join("".join(self._title_buf).split())
            resolved = _resolve_ddg_url(self._current_href)
            if title and resolved:
                self.items.append(WebSearchResult(title=title[:200], url=resolved))
        elif self._in_snippet and tag in {"a", "div", "span"}:
            self._in_snippet = False
            if self.items and not self.items[-1].snippet:
                self.items[-1].snippet = " ".join("".join(self._snippet_buf).split())[:320]

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        elif self._in_snippet:
            self._snippet_buf.append(data)


def _resolve_ddg_url(raw_href: str) -> str:
    href = raw_href.strip()
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if parts.path.startswith("/l/"):
        uddg = parse_qs(parts.query).get("uddg")
        if uddg:
            href = unquote(uddg[0])
    try:
        return str(_parse_url(href))
    except ToolException:
        return ""


def _filter_valid_results(candidates: list[WebSearchResult], max_results: int) -> list[WebSearchResult]:
    out: list[WebSearchResult] = []
    seen: set[str] = set()
    for item in candidates:
        try:
            normalized = str(_parse_url(item.url))
        except ToolException:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        out.append(WebSearchResult(
            title=item.title.strip()[:200] or normalized,
            url=normalized,
            snippet=item.snippet.strip()[:320],
        ))
        if len(out) >= max_results:
            break
    return out


def _search_via_ddgs(query: str, limit: int) -> list[WebSearchResult]:
    """Fallback when DuckDuckGo HTML endpoint serves a bot challenge without results."""
    try:
        from ddgs import DDGS
    except ImportError:
        return []
    try:
        rows = DDGS().text(query, max_results=limit) or []
    except Exception:
        logger.warning("Web search provider failed", exc_info=True)
        return []
    out: list[WebSearchResult] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        href = str(row.get("href") or row.get("url") or row.get("link") or "")
        out.append(WebSearchResult(
            title=str(row.get("title") or ""),
            url=href,
            snippet=str(row.get("body") or row.get("snippet") or ""),
        ))
    return out



def _search_via_searx(query: str, limit: int, timeout: float) -> list[WebSearchResult]:
    """Query a SearXNG instance's JSON API (default: searxng.world) for networks where DuckDuckGo is unreachable."""
    base = (os.getenv("HUMAN_AGENT_SEARX_URL", "") or "https://searxng.world").strip().rstrip("/")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        with httpx.Client(trust_env=False, timeout=max(timeout, 15.0), headers=headers, follow_redirects=True) as client:
            resp = client.get(f"{base}/search", params={"q": query, "format": "json", "language": "en"})
            resp.raise_for_status()
            rows = resp.json().get("results") or []
    except (httpx.HTTPError, ValueError):
        return []
    out: list[WebSearchResult] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        out.append(WebSearchResult(
            title=str(row.get("title") or ""),
            url=str(row.get("url") or ""),
            snippet=str(row.get("content") or ""),
        ))
    return out


def search_public_web(query: str, *, max_results: int = 5, timeout: float = 10.0) -> list[WebSearchResult]:
    clean_query = query.strip()
    if not clean_query or "\0" in clean_query or len(clean_query) > 400:
        raise ToolException("搜索关键词为空、包含非法字符或超过 400 字。")
    limit = max(1, min(int(max_results), 8))
    tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
    brave_key = os.getenv("BRAVE_API_KEY", "").strip()
    status_error: httpx.HTTPStatusError | None = None

    provider = os.getenv("HUMAN_AGENT_WEB_SEARCH_PROVIDER", "auto").strip().lower()
    if provider in {"searx", "ddgs"}:
        # Explicit backend selection for networks where DuckDuckGo HTML drops or blocks requests.
        if provider == "searx":
            raw_selected = _search_via_searx(clean_query, limit, timeout) + _search_via_ddgs(clean_query, limit)
        else:
            raw_selected = _search_via_ddgs(clean_query, limit)
        filtered_selected = _filter_valid_results(raw_selected, limit)
        if not filtered_selected:
            raise ToolException("未检索到可用的公开网页结果，请更换关键词重试。")
        return filtered_selected

    try:
        with httpx.Client(
            trust_env=False,
            timeout=timeout,
            headers={"User-Agent": "HumanAgent/2.0"},
        ) as client:
            if tavily_key:
                resp = client.post(
                    "https://api.tavily.com/search",
                    json={"api_key": tavily_key, "query": clean_query, "max_results": limit},
                )
                resp.raise_for_status()
                raw_results = [
                    WebSearchResult(
                        title=str(row.get("title") or ""),
                        url=str(row.get("url") or ""),
                        snippet=str(row.get("content") or ""),
                    )
                    for row in (resp.json().get("results") or ())
                    if isinstance(row, dict)
                ]
            elif brave_key:
                resp = client.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    headers={"X-Subscription-Token": brave_key, "Accept": "application/json"},
                    params={"q": clean_query, "count": limit},
                )
                resp.raise_for_status()
                rows = ((resp.json().get("web") or {}).get("results")) or ()
                raw_results = [
                    WebSearchResult(
                        title=str(row.get("title") or ""),
                        url=str(row.get("url") or ""),
                        snippet=str(row.get("description") or ""),
                    )
                    for row in rows
                    if isinstance(row, dict)
                ]
            else:
                try:
                    resp = client.get(
                        "https://html.duckduckgo.com/html/",
                        params={"q": clean_query},
                    )
                    resp.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    # DuckDuckGo HTML endpoint may answer 403/429 bot challenges; try the fallback below.
                    status_error = exc
                    raw_results = []
                else:
                    parser = _DuckDuckGoHTMLParser()
                    parser.feed(resp.text)
                    parser.close()
                    raw_results = parser.items
    except httpx.HTTPError as exc:
        raise ToolException(
            f"联网搜索暂时不可用：{exc}。请检查网络连接，或配置 TAVILY_API_KEY / BRAVE_API_KEY / 搜索 MCP。"
        ) from exc

    if not raw_results and not tavily_key and not brave_key:
        raw_results = _search_via_ddgs(clean_query, limit)
    filtered = _filter_valid_results(raw_results, limit)
    if not filtered:
        if status_error is not None:
            raise ToolException(
                f"联网搜索暂时不可用：{status_error}。请检查网络连接，或配置 TAVILY_API_KEY / BRAVE_API_KEY / 搜索 MCP。"
            )
        raise ToolException("未检索到可用的公开网页结果，请更换关键词重试。")
    return filtered
