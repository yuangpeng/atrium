"""Unit and real codex-cli 0.177.4 integration tests for GPT-6.3 Astra & Codex persistent mode."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

_STATE = tempfile.TemporaryDirectory(prefix="atrium-codex-persistent-tests-")
os.environ.setdefault("ATRIUM_HOME", _STATE.name)

from atrium import providers
from atrium.events import Subscriber, hub
from atrium.harness.base import LiveSpec
from atrium.harness.codex import (
    CodexHarness,
    CodexLiveSession,
    PERSISTENT_EFFORT,
    _digest_item,
    _fmt_ms,
    result_item,
    tool_item,
    turn_items,
)
from atrium.harness.codex_rpc import AppServerClient, bundled_codex
from atrium.project import Project
from atrium.sessions import LiveHandle, SessionManager


CATALOG_MODELS = [
    {"id": "", "label": "Default (GPT-6.3-Astra)", "resolves_to": "gpt-6.3-astra",
     "efforts": ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"], "default_effort": "low"},
    {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra",
     "efforts": ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"], "default_effort": "low"},
    {"id": "gpt-6.2-sol", "label": "GPT-6.2-Sol",
     "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"], "default_effort": "low"},
]


class FakeClient:
    def __init__(self, *, model: str = "gpt-6.3-astra", resume_effort: str | None = None, config_effort: str | None = None):
        self.alive = True
        self.stderr_tail: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.model = model
        self.resume_effort = resume_effort
        self.config_effort = config_effort
        self._listeners: dict[str, Any] = {}
        self._handlers: dict[str, Any] = {}

    def add_thread(self, tid: str, listener: Any, handler: Any) -> None:
        self._listeners[tid] = listener
        self._handlers[tid] = handler

    def remove_thread(self, tid: str) -> None:
        self._listeners.pop(tid, None)
        self._handlers.pop(tid, None)

    async def request(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = 120) -> Any:
        p = dict(params or {})
        self.calls.append((method, p))
        if method == "thread/start":
            m = p.get("model") or self.model
            return {
                "thread": {"id": "th-persist", "model": m, "reasoningEffort": self.config_effort},
                "model": m,
                "reasoningEffort": self.config_effort,
                "approvalPolicy": p.get("approvalPolicy", "never"),
                "sandbox": {"type": "dangerFullAccess"},
                "approvalsReviewer": "user",
            }
        if method == "thread/resume":
            m = p.get("model") or self.model
            return {
                "thread": {"id": p["threadId"], "model": m, "reasoningEffort": self.resume_effort},
                "model": m,
                "reasoningEffort": self.resume_effort,
                "approvalPolicy": p.get("approvalPolicy", "never"),
                "sandbox": {"type": "dangerFullAccess"},
                "approvalsReviewer": "user",
            }
        if method == "thread/settings/update":
            return {}
        if method == "turn/start":
            return {"turn": {"id": f"turn-{len(self.calls)}"}}
        if method == "config/read":
            cfg: dict[str, Any] = {"model": self.model}
            if self.config_effort:
                cfg["model_reasoning_effort"] = self.config_effort
            return {"config": cfg}
        if method == "thread/goal/get":
            return {"goal": None}
        if method == "thread/unsubscribe":
            return {"status": "unsubscribed"}
        return {}


class FakeHarness:
    def __init__(self, client: FakeClient):
        self.client = client
        self.live_threads: set[str] = set()

    async def _read_thread(self, tid: str) -> dict[str, Any] | None:
        return {}

    async def skills(self, cwd: str) -> list[dict[str, Any]]:
        return []

    async def _model_list(self) -> list[dict[str, Any]]:
        return list(CATALOG_MODELS)


def _make_session(client: FakeClient, *, model: str | None = None, effort: str | None = None, resume: bool = False,
                  sid: str | None = None) -> tuple[CodexLiveSession, list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    spec = LiveSpec(session_id=sid, resume=resume, cwd="/tmp", name="test", role="worker",
                    permission_mode="full-access", model=model, effort=effort)
    sess = CodexLiveSession(FakeHarness(client), spec, items.append)  # type: ignore[arg-type]
    return sess, items


class CodexPersistentUnitTests(unittest.IsolatedAsyncioTestCase):
    def test_provider_catalog_matching_for_gpt63_astra(self):
        p = providers.Provider("mp", "https://gateway.example.com", "sk-test")
        for mid in ("gpt-6.3-astra", "gpt-6.3-astra:route", "openai/gpt-6.3-astra", "gpt-6.3-astra-2026-12-11"):
            entry = providers.catalog_entry(p, providers.ProviderModel(mid, mid, ("responses",)), "codex", CATALOG_MODELS)
            self.assertIn(PERSISTENT_EFFORT, entry.get("efforts") or [], f"expected persistent on {mid}")
            self.assertEqual(entry.get("default_effort"), "low")

        sol = providers.catalog_entry(p, providers.ProviderModel("gpt-6.2-sol:route", "gpt-6.2-sol", ("responses",)), "codex", CATALOG_MODELS)
        self.assertNotIn(PERSISTENT_EFFORT, sol.get("efforts") or [])
        self.assertIn("ultra", sol.get("efforts") or [])

        unknown = providers.catalog_entry(p, providers.ProviderModel("custom-model", "custom-model", ("responses",)), "codex", CATALOG_MODELS)
        self.assertNotIn("efforts", unknown)

    def test_sleep_item_normalization_and_digest(self):
        self.assertEqual(_fmt_ms(500), "500ms")
        self.assertEqual(_fmt_ms(12000), "12s")
        self.assertEqual(_fmt_ms(300000), "5m")
        self.assertEqual(_fmt_ms(5400000), "1h 30m")

        running_sleep = {"type": "sleep", "id": "sl-1", "durationMs": 60000, "startedAtMs": 1000, "completedAtMs": None}
        t_item = tool_item(running_sleep)
        self.assertEqual(t_item, {"kind": "tool", "id": "sl-1", "name": "Sleep", "input": {"duration_ms": 60000, "started_at_ms": 1000}})
        self.assertIsNone(result_item(running_sleep))

        done_sleep = {"type": "sleep", "id": "sl-1", "durationMs": 60000, "startedAtMs": 1000, "completedAtMs": 61000}
        r_done = result_item(done_sleep)
        self.assertEqual(r_done, {"kind": "tool_result", "id": "sl-1", "content": "Rested for 1m.", "is_error": False})

        early_sleep = {"type": "sleep", "id": "sl-2", "durationMs": 60000, "startedAtMs": 1000, "completedAtMs": 6000}
        r_early = result_item(early_sleep)
        self.assertEqual(r_early, {"kind": "tool_result", "id": "sl-2", "content": "Woke early after 5s (planned 1m).", "is_error": False})

        # In-progress turn keeps unfinished sleep without a tool_result; completed turn marks it done.
        live_turn = turn_items({"id": "t1", "status": "inProgress", "items": [running_sleep]})
        self.assertEqual([it["kind"] for it in live_turn], ["tool"])
        done_turn = turn_items({"id": "t1", "status": "completed", "items": [running_sleep]})
        self.assertEqual([it["kind"] for it in done_turn], ["tool", "tool_result"])

        self.assertEqual(_digest_item({"type": "Extension", "kind": "clock.sleep", "durationMs": 120000}), ["TOOL Sleep: 2m"])

    async def test_persistent_sticky_effort_reset_sends_explicit_default(self):
        client = FakeClient(model="gpt-6.3-astra", config_effort=None)
        sess, items = _make_session(client, model="gpt-6.3-astra", effort="persistent")
        await sess.start()

        # Starting with effort=persistent syncs immediately and shows it in init line
        updates = [p for m, p in client.calls if m == "thread/settings/update"]
        self.assertEqual(updates[-1]["effort"], "persistent")
        self.assertIn("effort persistent", items[0]["text"])

        await sess.send("run long task")
        turns = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(turns[-1]["effort"], "persistent")

        # Turn finishes, then user turns off persistent (resets to Default)
        sess.turn_id = None
        sess.state = "idle"
        await sess.set_effort(None)
        updates = [p for m, p in client.calls if m == "thread/settings/update"]
        self.assertEqual(updates[-1]["effort"], "low")

        # Even if thread/settings/update fails/is unavailable, turn/start falls back to sending explicit "low"
        sess._effort_dirty = True
        await sess.send("normal follow-up")
        turns = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[-1]["effort"], "low")

    async def test_resumed_persistent_thread_preserves_until_changed(self):
        client = FakeClient(model="gpt-6.3-astra", resume_effort="persistent", config_effort=None)
        sess, _ = _make_session(client, resume=True, sid="th-existing")
        await sess.start()
        await sess.send("keep going")
        turns = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(turns[-1]["effort"], "persistent")

    async def test_non_persistent_model_guards_against_persistent_effort(self):
        client = FakeClient(model="gpt-6.2-sol")
        sess, _ = _make_session(client, model="gpt-6.2-sol", effort="persistent")
        await sess.start()
        await sess.send("hello")
        turns = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(turns[-1]["effort"], "low")

    async def test_slash_persistent_command_and_session_manager_sync(self):
        with tempfile.TemporaryDirectory() as td:
            project = Project("persist-test", td)
            mgr = SessionManager()
            client = FakeClient(model="gpt-6.3-astra")
            sess, _ = _make_session(client, model="gpt-6.3-astra")
            h = LiveHandle(sid="th-persist", project=project, harness_id="codex", role="worker",
                           cwd=td, name="t", mode="full-access", model="gpt-6.3-astra", session=sess, state="idle")
            sess.emit = mgr._emitter(h)
            await sess.start()
            mgr.live[sess.session_id] = h

            self.assertTrue(sess.is_command("/persistent"))
            self.assertTrue(sess.is_command("/persistent on"))
            self.assertTrue(sess.is_command("/persistent off"))
            self.assertFalse(sess.is_command("/persistent build the app"))

            sub = Subscriber()
            topic = f"session:{sess.session_id}"
            hub.subscribe(sub, topic)
            try:
                # /persistent with prompt enables persistent mode, syncs settings, and starts a turn
                await sess.send("/persistent build the app")
                self.assertEqual(sess.effort, "persistent")
                self.assertEqual(h.effort, "persistent")
                self.assertEqual(project.session_meta(sess.session_id).get("effort"), "persistent")
                turns = [p for m, p in client.calls if m == "turn/start"]
                self.assertEqual(turns[-1]["effort"], "persistent")
                self.assertEqual(turns[-1]["input"][0]["text"], "build the app")

                # /status mentions persistent mode (∞)
                status = await sess._local_command("status")
                self.assertIn("persistent mode (∞)", status or "")

                # /persistent off resets effort and syncs settings
                sess.turn_id = None
                sess.state = "idle"
                await sess.send("/persistent off")
                self.assertIsNone(sess.effort)
                self.assertIsNone(h.effort)
                self.assertEqual(project.session_meta(sess.session_id).get("effort"), "")

                # Collect broadcast settings events
                events = []
                while not sub.queue.empty():
                    events.append(sub.queue.get_nowait())
                settings_efforts = [e["settings"]["effort"] for e in events if e.get("type") == "settings"]
                self.assertEqual(settings_efforts, ["persistent", ""])
            finally:
                hub.unsubscribe(sub, topic)

    async def test_slash_persistent_rejected_on_unsupported_model(self):
        client = FakeClient(model="gpt-6.2-sol")
        sess, items = _make_session(client, model="gpt-6.2-sol")
        await sess.start()
        await sess.send("/persistent build the app")
        self.assertIsNone(sess.effort)
        self.assertEqual([m for m, _ in client.calls if m == "turn/start"], [])
        self.assertTrue(any(it.get("kind") == "command_output" and "does not support persistent mode" in it.get("text", "") for it in items))


class RealCodex0177IntegrationTests(unittest.IsolatedAsyncioTestCase):
    """End-to-end integration tests against the real bundled codex-cli 0.177.4 app-server + fake Responses API."""

    async def test_real_codex_persistent_sleep_reset_fork_and_revert(self):
        bundled = bundled_codex()
        self.assertIsNotNone(bundled, "openai-codex-cli-bin should be installed in .venv")
        codex_bin = bundled[0]
        ver = subprocess.check_output([codex_bin, "--version"], text=True).strip()
        self.assertIn("0.177.4", ver)

        captured_bodies: list[dict[str, Any]] = []
        call_idx = 0

        class FakeResponsesHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                nonlocal call_idx
                call_idx += 1
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw)
                captured_bodies.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                n = call_idx
                if n == 1:
                    # Turn 1 step 1 (persistent): call clock.sleep for 150ms
                    events = [
                        {"type": "response.created", "response": {"id": f"resp_{n}", "status": "in_progress", "output": []}},
                        {"type": "response.output_item.added", "output_index": 0,
                         "item": {"type": "function_call", "id": "fc_sleep", "call_id": "call_sleep_1",
                                  "name": "sleep", "namespace": "clock", "arguments": '{"duration_ms": 150}'}},
                        {"type": "response.output_item.done", "output_index": 0,
                         "item": {"type": "function_call", "id": "fc_sleep", "call_id": "call_sleep_1",
                                  "name": "sleep", "namespace": "clock", "arguments": '{"duration_ms": 150}'}},
                        {"type": "response.completed", "response": {
                            "id": f"resp_{n}", "status": "completed",
                            "usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
                            "output": [{"type": "function_call", "id": "fc_sleep", "call_id": "call_sleep_1",
                                        "name": "sleep", "namespace": "clock", "arguments": '{"duration_ms": 150}'}],
                        }},
                    ]
                else:
                    events = [
                        {"type": "response.created", "response": {"id": f"resp_{n}", "status": "in_progress", "output": []}},
                        {"type": "response.output_item.added", "output_index": 0,
                         "item": {"type": "message", "id": f"msg_{n}", "role": "assistant", "status": "in_progress", "content": []}},
                        {"type": "response.output_item.done", "output_index": 0,
                         "item": {"type": "message", "id": f"msg_{n}", "role": "assistant", "status": "completed",
                                  "content": [{"type": "output_text", "text": f"reply-{n}"}]}},
                        {"type": "response.completed", "response": {
                            "id": f"resp_{n}", "status": "completed",
                            "usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
                            "output": [{"type": "message", "id": f"msg_{n}", "role": "assistant", "status": "completed",
                                        "content": [{"type": "output_text", "text": f"reply-{n}"}]}],
                        }},
                    ]
                for ev in events:
                    self.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
                    self.wfile.flush()

        server = HTTPServer(("127.0.0.1", 0), FakeResponsesHandler)
        port = server.server_address[1]
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        old_codex_home = os.environ.get("CODEX_HOME")
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as cwd:
            Path(home, "config.toml").write_text(
                f'model_provider = "fake"\nmodel = "gpt-6.3-astra"\n'
                f'[model_providers.fake]\nname = "fake"\nbase_url = "http://127.0.0.1:{port}/v1"\n'
                f'wire_api = "responses"\nrequires_openai_auth = false\n'
                f'[features]\nenable_request_compression = false\n',
                encoding="utf-8",
            )
            os.environ["CODEX_HOME"] = home
            harness = CodexHarness()
            harness._client = AppServerClient(codex_bin)
            try:
                # 1) Catalog exposes gpt-6.3-astra with persistent effort
                cat = await harness.catalog()
                astra = next((m for m in cat["models"] if m.get("id") == "gpt-6.3-astra"), None)
                self.assertIsNotNone(astra, f"gpt-6.3-astra missing from catalog: {cat['models']}")
                self.assertIn("persistent", astra["efforts"])
                self.assertEqual(cat["cli"]["version"], "0.177.4")

                # 2) Start live session with effort="persistent", run Turn 1 (which calls clock.sleep!)
                items: list[dict[str, Any]] = []
                done_ev = asyncio.Event()

                def emit(it: dict[str, Any]) -> None:
                    items.append(it)
                    if it.get("kind") == "result":
                        done_ev.set()

                spec = LiveSpec(session_id=None, resume=False, cwd=cwd, name="persist", role="worker",
                                permission_mode="full-access", model="gpt-6.3-astra", effort="persistent")
                sess = CodexLiveSession(harness, spec, emit)
                await sess.start()
                tid = sess.session_id

                await sess.send("check status and sleep")
                await asyncio.wait_for(done_ev.wait(), timeout=20)

                # Verify real HTTP request received persistent mode instructions + deadline
                self.assertGreaterEqual(len(captured_bodies), 2)
                req1 = captured_bodies[0]
                self.assertEqual(req1["model"], "gpt-6.3-astra")
                self.assertEqual((req1.get("reasoning") or {}).get("effort"), "disabled")
                req1_text = json.dumps(req1.get("input") or [])
                self.assertIn("Be extremely persistent", req1_text)
                self.assertIn("The task deadline is", req1_text)

                # Verify Sleep tool item + tool_result were emitted live
                sleep_tools = [it for it in items if it.get("kind") == "tool" and it.get("name") == "Sleep"]
                sleep_results = [it for it in items if it.get("kind") == "tool_result" and it.get("id") == "call_sleep_1"]
                self.assertTrue(sleep_tools, f"expected Sleep tool item in {items}")
                self.assertTrue(sleep_results, f"expected Sleep tool_result in {items}")
                self.assertIn("Rested for", sleep_results[0]["content"])

                # 3) Reset effort to Default (None) -> must ACTUALLY exit persistent mode on Turn 2!
                done_ev.clear()
                await sess.set_effort(None)
                await sess.send("now run normal")
                await asyncio.wait_for(done_ev.wait(), timeout=20)
                req3 = captured_bodies[-1]
                self.assertEqual((req3.get("reasoning") or {}).get("effort"), "low")

                # 4) Enable via /persistent <prompt> on Turn 3
                done_ev.clear()
                await sess.send("/persistent deep dive again")
                await asyncio.wait_for(done_ev.wait(), timeout=20)
                req4 = captured_bodies[-1]
                self.assertEqual((req4.get("reasoning") or {}).get("effort"), "disabled")
                self.assertEqual(sess.effort, "persistent")

                await sess.close()

                # 5) load_history reads Sleep item back cleanly
                history = await harness.load_history(tid, cwd)
                self.assertTrue(any(it.get("kind") == "tool" and it.get("name") == "Sleep" for it in history))
                self.assertTrue(any(it.get("kind") == "tool_result" and it.get("id") == "call_sleep_1" for it in history))

                # 6) Verify mid-turn fork & rewind still work cleanly on codex 0.177.4
                fp = await harness.fork_point(tid, cwd, "call_sleep_1", 0, after=True)
                self.assertIsNotNone(fp.part, "expected mid-turn ForkPoint after clock.sleep step")
                forked_id = await harness.fork_session(tid, cwd, fp, target_cwd=cwd, title="Forked after sleep")
                forked_hist = await harness.load_history(forked_id, cwd)
                self.assertTrue(any(it.get("kind") == "tool" and it.get("name") == "Sleep" for it in forked_hist))
                self.assertFalse(any(it.get("kind") == "text" and "reply-2" in it.get("text", "") for it in forked_hist))

                ep = await harness.edit_point(tid, cwd, None, None, 1)
                await harness.rewind_session(tid, cwd, ep, Path(cwd) / "unused")
                rewound_hist = await harness.load_history(tid, cwd)
                self.assertTrue(any(it.get("kind") == "text" and "reply-2" in it.get("text", "") for it in rewound_hist))
                self.assertFalse(any(it.get("kind") == "text" and "reply-3" in it.get("text", "") for it in rewound_hist))
            finally:
                await harness.shutdown()
                if old_codex_home is None:
                    os.environ.pop("CODEX_HOME", None)
                else:
                    os.environ["CODEX_HOME"] = old_codex_home
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
