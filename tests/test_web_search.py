"""Tests for built-in web_search backends, URL allowlist linkage, and SSRF guardrails."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools, search_public_web


def _mock_response(*, text: str = "", json_data: dict | None = None, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_data or {}
    resp.raise_for_status = MagicMock()
    return resp


class WebSearchTests(unittest.TestCase):
    def test_duckduckgo_tavily_brave_and_network_error(self) -> None:
        ddg_html = """
        <html><body>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fguide">Example Guide</a>
            <a class="result__snippet">Official guide snippet here.</a>
          </div>
          <div class="result">
            <a class="result__a" href="http://127.0.0.1:8080/internal">Internal Port Rejected</a>
            <a class="result__snippet">Should be filtered out by port rule.</a>
          </div>
        </body></html>
        """
        with patch.dict(os.environ, {}, clear=True):
            client_inst = MagicMock()
            client_inst.get.return_value = _mock_response(text=ddg_html)
            with patch("human_agent.adapters.subagent_runtime.builtin_tools.web_search.httpx.Client") as client_cls:
                client_cls.return_value.__enter__.return_value = client_inst
                results = search_public_web("human agent guide")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].url, "https://example.org/guide")
        self.assertEqual(results[0].title, "Example Guide")
        self.assertIn("Official guide", results[0].snippet)

        with patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}, clear=True):
            client_inst = MagicMock()
            client_inst.post.return_value = _mock_response(json_data={
                "results": [{"title": "Tavily Hit", "url": "https://docs.python.org/3/", "content": "Python docs"}]
            })
            with patch("human_agent.adapters.subagent_runtime.builtin_tools.web_search.httpx.Client") as client_cls:
                client_cls.return_value.__enter__.return_value = client_inst
                tv = search_public_web("python docs")
        self.assertEqual(tv[0].url, "https://docs.python.org/3/")

        with patch.dict(os.environ, {"BRAVE_API_KEY": "brave-test"}, clear=True):
            client_inst = MagicMock()
            client_inst.get.return_value = _mock_response(json_data={
                "web": {"results": [{"title": "Brave Hit", "url": "https://pypi.org/", "description": "PyPI"}]}
            })
            with patch("human_agent.adapters.subagent_runtime.builtin_tools.web_search.httpx.Client") as client_cls:
                client_cls.return_value.__enter__.return_value = client_inst
                br = search_public_web("pypi")
        self.assertEqual(br[0].url, "https://pypi.org/")

        with patch.dict(os.environ, {}, clear=True):
            client_inst = MagicMock()
            client_inst.get.side_effect = httpx.ConnectTimeout("timeout")
            with patch("human_agent.adapters.subagent_runtime.builtin_tools.web_search.httpx.Client") as client_cls:
                client_cls.return_value.__enter__.return_value = client_inst
                with self.assertRaises(Exception) as ctx:
                    search_public_web("offline check")
                self.assertIn("联网搜索暂时不可用", str(ctx.exception))

    def test_web_search_unlocks_fetch_for_results_while_keeping_ssrf_and_peer_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            peer_tools = {t.name for t in build_workspace_tools(root, "peer")}
            self.assertNotIn("web_search", peer_tools)

            tools = {t.name: t for t in build_workspace_tools(root, "research")}
            self.assertIn("web_search", tools)

            # Unsearched arbitrary URL remains blocked
            denied = tools["fetch_webpage_text"].invoke({"url": "https://example.org/unsearched"})
            self.assertIn("明确提供", str(denied))

            # Searching unlocks only the returned URLs, still enforcing SSRF public address checks
            with patch(
                "human_agent.adapters.subagent_runtime.builtin_tools.toolset.search_public_web",
                return_value=[
                    type("R", (), {"title": "Public", "url": "https://example.org/article", "snippet": "summary"})(),
                    type("R", (), {"title": "Private", "url": "https://127.0.0.1/admin", "snippet": "local"})(),
                ],
            ):
                out = tools["web_search"].invoke({"query": "example article"})
            self.assertIn("https://example.org/article", str(out))

            with patch(
                "human_agent.adapters.subagent_runtime.builtin_tools.web_reader.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("127.0.0.1", 443))],
            ):
                ssrf_blocked = tools["fetch_webpage_text"].invoke({"url": "https://127.0.0.1/admin"})
                self.assertIn("受保护的网络范围", str(ssrf_blocked))

            with patch(
                "human_agent.adapters.subagent_runtime.builtin_tools.web_reader.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
            ):
                fake_stream = MagicMock()
                fake_stream.__enter__.return_value.is_redirect = False
                fake_stream.__enter__.return_value.headers = {"content-encoding": "identity"}
                fake_stream.__enter__.return_value.encoding = "utf-8"
                fake_stream.__enter__.return_value.iter_bytes.return_value = [b"<html><body>Hello Public</body></html>"]
                fake_client = MagicMock()
                fake_client.__enter__.return_value.stream.return_value = fake_stream
                with patch("human_agent.adapters.subagent_runtime.builtin_tools.web_reader.httpx.Client", return_value=fake_client):
                    fetched = tools["fetch_webpage_text"].invoke({"url": "https://example.org/article"})
                self.assertIn("Hello Public", str(fetched))


if __name__ == "__main__":
    unittest.main()
