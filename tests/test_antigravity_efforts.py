"""Tests for Antigravity xhigh thinking level and per-model effort configuration."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from atrium.events import hub
from atrium.harness import antigravity as ag
from atrium.harness.base import LiveSpec
from atrium.project import Project
from atrium.sessions import LiveHandle, SessionManager


def _write_cli_settings(home: Path, data: dict[str, Any]) -> Path:
    path = home / ".gemini" / "antigravity-cli" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    ag._cli_cache.clear()
    return path


class AntigravityEffortsUnitTests(unittest.IsolatedAsyncioTestCase):
    _tmp: tempfile.TemporaryDirectory[str] | None = None
    home: Path = Path()
    _old_home: str | None = None

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)
        ag._cli_cache.clear()

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_home
        ag._cli_cache.clear()
        if self._tmp is not None:
            self._tmp.cleanup()

    def test_normalize_and_model_efforts(self) -> None:
        self.assertIsNone(ag._normalize_effort(None))
        self.assertIsNone(ag._normalize_effort("   "))
        self.assertEqual(ag._normalize_effort("extra_high"), "xhigh")
        self.assertEqual(ag._normalize_effort(" EXTRA_HIGH "), "xhigh")
        self.assertEqual(ag._normalize_effort("High"), "high")

        # Default: all five levels including xhigh
        self.assertEqual(ag._model_efforts({}), ("minimal", "low", "medium", "high", "xhigh"))
        # Custom list: normalizes extra_high, deduplicates, drops invalid values
        self.assertEqual(
            ag._model_efforts({"efforts": ["low", "extra_high", "xhigh", "bogus", "high"]}),
            ("low", "xhigh", "high"),
        )
        # Empty / all-invalid list falls back to EFFORTS
        self.assertEqual(ag._model_efforts({"efforts": ["bogus"]}), tuple(ag.EFFORTS))
        # supportsThinking: false returns empty tuple even if efforts list is present
        self.assertEqual(
            ag._model_efforts({"efforts": ["low", "high"], "modelFeatures": {"supportsThinking": False}}),
            (),
        )

    async def test_catalog_and_model_targets(self) -> None:
        from google.antigravity import types

        _write_cli_settings(
            self.home,
            {
                "modelProvider": "gemini",
                "model": "neon",
                "customModelsConfig": {
                    "customModels": {
                        "neon": {
                            "label": "Gemini 4 Neon",
                            "modelName": "gemini-api://http://127.0.0.1:9999/gemini/models/gemini-4-neon",
                            "efforts": ["low", "medium", "high", "extra_high"],
                        },
                        "flash-capped": {
                            "label": "Flash Capped",
                            "modelName": "gemini-api://http://127.0.0.1:9999/gemini/models/gemini-flash-capped",
                            "efforts": ["low", "medium", "high"],
                        },
                        "plain": {
                            "label": "No Thinking",
                            "modelName": "gemini-api://http://127.0.0.1:9999/gemini/models/gemini-plain",
                            "modelFeatures": {"supportsThinking": False},
                        },
                    }
                },
                "env": {"GEMINI_API_KEY": "test-key"},
            },
        )

        harness = ag.AntigravityHarness()
        cat = await harness.catalog()
        by_id = {m["id"]: m for m in cat["models"]}

        # Default inherits the active custom model's efforts and resolves_to
        self.assertEqual(by_id[""]["resolves_to"], "gemini-4-neon")
        self.assertEqual(by_id[""]["efforts"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(by_id["neon"]["resolves_to"], "gemini-4-neon")
        self.assertEqual(by_id["neon"]["efforts"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(by_id["flash-capped"]["resolves_to"], "gemini-flash-capped")
        self.assertEqual(by_id["flash-capped"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(by_id["plain"]["resolves_to"], "gemini-plain")
        self.assertEqual(by_id["plain"]["efforts"], [])

        # xhigh and extra_high map to ThinkingLevel.EXTRA_HIGH
        for lvl in ("xhigh", "extra_high"):
            targets = ag.model_targets("neon", lvl)
            self.assertEqual(targets[0].endpoint.options.thinking_level, types.ThinkingLevel.EXTRA_HIGH)

        # Effort not in a custom model's efforts list is omitted
        targets = ag.model_targets("flash-capped", "xhigh")
        self.assertIsNone(targets[0].endpoint.options)

        # supportsThinking: false always omits thinking options
        targets = ag.model_targets("plain", "high")
        self.assertIsNone(targets[0].endpoint.options)

    async def test_live_session_clamping_and_session_manager_sync(self) -> None:
        _write_cli_settings(
            self.home,
            {
                "modelProvider": "gemini",
                "model": "neon",
                "customModelsConfig": {
                    "customModels": {
                        "neon": {
                            "label": "Gemini 4 Neon",
                            "modelName": "gemini-api://http://127.0.0.1:9999/gemini/models/gemini-4-neon",
                            "efforts": ["low", "medium", "high", "xhigh"],
                        },
                        "capped": {
                            "label": "Capped",
                            "modelName": "gemini-api://http://127.0.0.1:9999/gemini/models/gemini-capped",
                            "efforts": ["low", "medium", "high"],
                        },
                        "plain": {
                            "label": "Plain",
                            "modelName": "gemini-api://http://127.0.0.1:9999/gemini/models/gemini-plain",
                            "modelFeatures": {"supportsThinking": False},
                        },
                    }
                },
                "env": {"GEMINI_API_KEY": "test-key"},
            },
        )

        emitted: list[dict[str, Any]] = []
        harness = ag.AntigravityHarness()
        sid = "a" * 32
        spec = LiveSpec(
            session_id=sid,
            resume=False,
            cwd=str(self.home),
            name="test",
            role="worker",
            permission_mode="always-proceed",
            model="neon",
            effort="extra_high",
        )
        sess = ag.AntigravityLiveSession(harness, spec, emitted.append)
        self.assertEqual(sess.effort, "xhigh")

        # SessionManager syncs normalized effort and clamped/cleared effort to meta + hub
        with tempfile.TemporaryDirectory() as proj_dir:
            proj = Project("p1", proj_dir)
            mgr = SessionManager()
            handle = LiveHandle(
                sid=sid,
                project=proj,
                harness_id="antigravity",
                role="worker",
                cwd=proj_dir,
                name="test",
                model="neon",
                effort="xhigh",
                mode="always-proceed",
                session=sess,
            )
            mgr.live[sid] = handle

            events: list[dict[str, Any]] = []
            with patch.object(hub, "publish", side_effect=lambda ch, ev: events.append(ev)):
                # set_effort normalizes extra_high -> xhigh
                await mgr.set_effort(proj, sid, "extra_high")
                self.assertEqual(sess.effort, "xhigh")
                self.assertEqual(handle.effort, "xhigh")
                self.assertEqual(proj.session_meta(sid).get("effort"), "xhigh")

                # Switching from neon (xhigh) to capped (max high) clamps effort to high
                await mgr.set_model(proj, sid, "capped")
                self.assertEqual(sess.effort, "high")
                self.assertEqual(handle.effort, "high")
                self.assertEqual(proj.session_meta(sid).get("effort"), "high")
                self.assertEqual(events[-1]["settings"]["effort"], "high")

                # Switching from minimal to neon (min low) clamps effort to low
                await mgr.set_effort(proj, sid, "minimal")
                await mgr.set_model(proj, sid, "neon")
                self.assertEqual(sess.effort, "low")
                self.assertEqual(handle.effort, "low")
                self.assertEqual(proj.session_meta(sid).get("effort"), "low")

                # Switching to non-thinking model clears effort to None / ""
                await mgr.set_model(proj, sid, "plain")
                self.assertIsNone(sess.effort)
                self.assertIsNone(handle.effort)
                self.assertEqual(proj.session_meta(sid).get("effort"), "")
                self.assertEqual(events[-1]["settings"]["effort"], "")

                # _connected omits effort when model doesn't support thinking
                sess._choice = ag.resolve_model("plain")
                sess.effort = "high"
                emitted.clear()
                sess._connected("Connected")
                self.assertIsNone(emitted[-1]["effort"])
                self.assertNotIn("effort ", emitted[-1]["text"])


class AntigravityXhighWireTest(unittest.IsolatedAsyncioTestCase):
    async def test_xhigh_sent_over_wire_and_disabled_model_omits_thinking(self) -> None:
        captured: list[tuple[str, dict[str, Any]]] = []

        class FakeGeminiHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                captured.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "ok"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12},
                }
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
                self.wfile.flush()

        server = HTTPServer(("127.0.0.1", 0), FakeGeminiHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        old_home = os.environ.get("HOME")
        old_atrium = os.environ.get("ATRIUM_HOME")
        with tempfile.TemporaryDirectory() as home_str, tempfile.TemporaryDirectory() as atrium_str, tempfile.TemporaryDirectory() as cwd:
            home = Path(home_str)
            os.environ["HOME"] = home_str
            os.environ["ATRIUM_HOME"] = atrium_str
            _write_cli_settings(
                home,
                {
                    "modelProvider": "gemini",
                    "model": "neon",
                    "customModelsConfig": {
                        "customModels": {
                            "neon": {
                                "label": "Gemini 4 Neon",
                                "modelName": f"gemini-api://http://127.0.0.1:{port}/models/fake-neon",
                                "efforts": ["low", "medium", "high", "xhigh"],
                            },
                            "plain": {
                                "label": "No Thinking",
                                "modelName": f"gemini-api://http://127.0.0.1:{port}/models/fake-plain",
                                "modelFeatures": {"supportsThinking": False},
                            },
                        }
                    },
                    "env": {"GEMINI_API_KEY": "fake"},
                },
            )
            done = asyncio.Event()
            items: list[dict[str, Any]] = []

            def emit(it: dict[str, Any]) -> None:
                items.append(it)
                if it.get("kind") == "result":
                    done.set()

            harness = ag.AntigravityHarness()
            spec = LiveSpec(
                session_id=None,
                resume=False,
                cwd=cwd,
                name="wire-test",
                role="worker",
                permission_mode="always-proceed",
                model="neon",
                effort="xhigh",
            )
            sess = ag.AntigravityLiveSession(harness, spec, emit)
            with patch.object(ag, "ATRIUM_HOME", Path(atrium_str)):
                try:
                    await sess.start()
                    await sess.send("say ok")
                    await asyncio.wait_for(done.wait(), timeout=30)
                    self.assertTrue(captured, "expected a request to the fake Gemini endpoint")
                    path1, body1 = captured[-1]
                    self.assertIn("fake-neon", path1)
                    tc1 = (body1.get("generationConfig") or {}).get("thinkingConfig") or {}
                    self.assertEqual(str(tc1.get("thinkingLevel", "")).lower(), "extra_high")

                    # Switch to non-thinking model; next turn must omit thinkingLevel
                    done.clear()
                    await sess.set_model("plain")
                    self.assertIsNone(sess.effort)
                    await sess.send("say ok again")
                    await asyncio.wait_for(done.wait(), timeout=30)
                    path2, body2 = captured[-1]
                    self.assertIn("fake-plain", path2)
                    tc2 = (body2.get("generationConfig") or {}).get("thinkingConfig") or {}
                    self.assertNotIn("thinkingLevel", tc2)
                finally:
                    await sess.close()
                    if old_home is None:
                        os.environ.pop("HOME", None)
                    else:
                        os.environ["HOME"] = old_home
                    if old_atrium is None:
                        os.environ.pop("ATRIUM_HOME", None)
                    else:
                        os.environ["ATRIUM_HOME"] = old_atrium
                    ag._cli_cache.clear()
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()
