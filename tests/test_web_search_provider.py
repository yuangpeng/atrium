"""Tests for web.search's backend choice (web.search_provider: Serper by default, Keenable opt-in)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

_STATE = tempfile.TemporaryDirectory(prefix="atrium-web-tests-")
os.environ.setdefault("ATRIUM_HOME", _STATE.name)

import httpx

from atrium.mcp import web
from atrium.mcp.web import search_key, search_provider, web_toolset

_AsyncClient = httpx.AsyncClient


class WebSearchProviderTests(unittest.IsolatedAsyncioTestCase):
    requests: list[httpx.Request]

    def setUp(self):
        self.requests = []

    def _mock(self, body: dict[str, Any], status: int = 200):
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(status, json=body)

        transport = httpx.MockTransport(handler)
        return patch.object(web.httpx, "AsyncClient", lambda **kw: _AsyncClient(transport=transport, **kw))

    def _search(self, settings: dict[str, Any]):
        return next(t for t in web_toolset(settings) if t.name == "search")

    def test_provider_defaults_to_serper(self):
        self.assertEqual(search_provider({}), "serper")
        self.assertEqual(search_provider({"search_provider": "Keenable"}), "keenable")
        self.assertEqual(search_provider({"search_provider": "nope"}), "serper")

    def test_search_key_follows_the_provider(self):
        both = {"serper_api_key": "s", "keenable_api_key": "k"}
        self.assertEqual(search_key(both), "s")
        self.assertEqual(search_key({**both, "search_provider": "keenable"}), "k")
        self.assertEqual(search_key({"keenable_api_key": "k"}), "")  # a Keenable key alone doesn't switch the backend

    async def test_serper_is_still_used_by_default(self):
        tool = self._search({"serper_api_key": "s", "keenable_api_key": "k"})
        with self._mock({"organic": [{"title": "T", "link": "https://a.example", "snippet": "S"}]}):
            out = await tool.handler({"query": "q", "num": 3})
        self.assertEqual(str(self.requests[0].url), "https://google.serper.dev/search")
        self.assertEqual(self.requests[0].headers["X-API-KEY"], "s")
        self.assertIn("https://a.example", out)

    async def test_keenable_request_and_format(self):
        tool = self._search({"search_provider": "keenable", "keenable_api_key": "k", "serper_api_key": "s"})
        body = {"results": [{"title": "T", "url": "https://b.example", "snippet": "S", "published_at": "2026-12-01"}]}
        with self._mock(body):
            out = await tool.handler({"query": "q", "num": 50, "tbs": "qdr:w", "gl": "us"})
        req = self.requests[0]
        self.assertEqual(str(req.url), "https://api.keenable.ai/v1/search")
        self.assertEqual(req.headers["X-API-Key"], "k")
        self.assertEqual(json.loads(req.content), {"query": "q", "max_results": 20, "published_after": "7d"})
        self.assertEqual(out, "1. **T**\n   https://b.example\n   2026-12-01\n   S")
        self.assertIn("Keenable", tool.description)

    async def test_keenable_without_key_or_with_unsupported_type(self):
        out = await self._search({"search_provider": "keenable"}).handler({"query": "q"})
        assert isinstance(out, dict)
        self.assertTrue(out["is_error"])
        self.assertIn("KEENABLE_API_KEY", out["text"])
        out = await self._search({"search_provider": "keenable", "keenable_api_key": "k"}).handler({"query": "q", "type": "news"})
        assert isinstance(out, dict)
        self.assertTrue(out["is_error"])
        self.assertEqual(self.requests, [])

    async def test_keenable_error_status(self):
        tool = self._search({"search_provider": "keenable", "keenable_api_key": "k"})
        with self._mock({"detail": "bad key"}, status=401):
            out = await tool.handler({"query": "q"})
        assert isinstance(out, dict)
        self.assertTrue(out["is_error"])
        self.assertIn("Keenable error 401", out["text"])


if __name__ == "__main__":
    unittest.main()
