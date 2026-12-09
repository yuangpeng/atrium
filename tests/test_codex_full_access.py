"""Regression tests for Codex Full access permission sync, mid-turn mode switching, and session settings broadcasts."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

_STATE = tempfile.TemporaryDirectory(prefix="atrium-codex-full-access-tests-")
os.environ.setdefault("ATRIUM_HOME", _STATE.name)

from atrium.events import Subscriber, hub
from atrium.harness.base import LiveSpec
from atrium.harness.codex import CodexHarness, CodexLiveSession, _policy_matches, _turn_policy
from atrium.harness.codex_rpc import AppServerClient, RpcError, bundled_codex
from atrium.project import Project
from atrium.sessions import LiveHandle, SessionManager


class FakeClient:
    """In-memory stub of AppServerClient for unit testing CodexLiveSession."""

    def __init__(self, *, resume_response: dict[str, Any] | None = None, update_error: Exception | None = None,
                 interrupt_error: Exception | None = None, update_notification: dict[str, Any] | None = None):
        self.alive = True
        self.stderr_tail: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.resume_response = resume_response
        self.update_error = update_error
        self.interrupt_error = interrupt_error
        self.update_notification = update_notification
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
            return {
                "thread": {"id": "th-new", "model": "gpt-test"},
                "model": "gpt-test",
                "approvalPolicy": p.get("approvalPolicy", "on-request"),
                "sandbox": {"type": "dangerFullAccess"} if p.get("sandbox") == "danger-full-access" else {"type": "workspaceWrite"},
                "approvalsReviewer": p.get("approvalsReviewer", "user"),
            }
        if method == "thread/resume":
            if self.resume_response is not None:
                return self.resume_response
            return {
                "thread": {"id": p["threadId"], "model": "gpt-test"},
                "model": "gpt-test",
                "approvalPolicy": p.get("approvalPolicy", "on-request"),
                "sandbox": {"type": "dangerFullAccess"} if p.get("sandbox") == "danger-full-access" else {"type": "workspaceWrite"},
                "approvalsReviewer": p.get("approvalsReviewer", "user"),
            }
        if method == "thread/settings/update":
            if self.update_error is not None:
                raise self.update_error
            if self.update_notification is not None and p["threadId"] in self._listeners:
                self._listeners[p["threadId"]]("thread/settings/updated", self.update_notification)
            return {}
        if method == "turn/start":
            return {"turn": {"id": f"turn-{len(self.calls)}"}}
        if method == "turn/interrupt":
            if self.interrupt_error is not None:
                raise self.interrupt_error
            return {}
        if method == "thread/goal/get":
            return {"goal": None}
        if method == "thread/unsubscribe":
            return {"status": "unsubscribed"}
        if method == "review/start":
            return {"turn": {"id": "turn-review"}}
        if method == "config/read":
            return {"config": {}}
        return {}


class FakeHarness:
    def __init__(self, client: FakeClient):
        self.client = client
        self.live_threads: set[str] = set()

    async def _read_thread(self, tid: str) -> dict[str, Any] | None:
        return {}

    async def skills(self, cwd: str) -> list[dict[str, Any]]:
        return []


def _make_session(client: FakeClient, *, resume: bool = False, mode: str = "full-access", sid: str | None = None) -> tuple[CodexLiveSession, list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    spec = LiveSpec(session_id=sid, resume=resume, cwd="/tmp", name="test", role="worker", permission_mode=mode)
    sess = CodexLiveSession(FakeHarness(client), spec, items.append)  # type: ignore[arg-type]
    return sess, items


class CodexFullAccessTests(unittest.IsolatedAsyncioTestCase):
    def test_policy_helpers(self):
        self.assertEqual(
            _turn_policy("full-access"),
            {"approvalPolicy": "never", "sandboxPolicy": {"type": "dangerFullAccess"}, "approvalsReviewer": "user"},
        )
        self.assertTrue(_policy_matches({"approvalPolicy": "never", "sandbox": {"type": "dangerFullAccess"}, "approvalsReviewer": "user"}, "full-access"))
        self.assertFalse(_policy_matches({"approvalPolicy": "on-request", "sandbox": {"type": "workspaceWrite"}, "approvalsReviewer": "user"}, "full-access"))
        self.assertFalse(_policy_matches({"approvalPolicy": "on-request", "sandbox": {"type": "workspaceWrite"}, "approvalsReviewer": "user"}, "auto-review"))
        self.assertTrue(_policy_matches({"approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}, "approvalsReviewer": "auto_review"}, "auto-review"))

    async def test_resume_rejoining_loaded_thread_syncs_policy(self):
        """When thread/resume ignores approvalPolicy/sandbox (already-loaded thread), Atrium syncs via thread/settings/update and enforces full-access on turn/start."""
        stale_resume = {
            "thread": {"id": "th-1", "model": "gpt-test"},
            "model": "gpt-test",
            "approvalPolicy": "on-request",
            "sandbox": {"type": "workspaceWrite"},
            "approvalsReviewer": "user",
        }
        client = FakeClient(resume_response=stale_resume)
        sess, _ = _make_session(client, resume=True, mode="full-access", sid="th-1")
        await sess.start()

        update_calls = [p for m, p in client.calls if m == "thread/settings/update"]
        self.assertEqual(len(update_calls), 1)
        self.assertEqual(update_calls[0]["approvalPolicy"], "never")
        self.assertEqual(update_calls[0]["sandboxPolicy"], {"type": "dangerFullAccess"})

        await sess.send("run command")
        turn_calls = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(len(turn_calls), 1)
        self.assertEqual(turn_calls[0]["approvalPolicy"], "never")
        self.assertEqual(turn_calls[0]["sandboxPolicy"], {"type": "dangerFullAccess"})

    async def test_auto_mode_does_not_clobber_workspace_write_config_on_turn_start(self):
        """Normal turns in auto mode omit sandboxPolicy so config.toml workspace-write sub-options are preserved."""
        client = FakeClient()
        sess, _ = _make_session(client, resume=False, mode="auto")
        await sess.start()
        await sess.send("normal turn")
        turn_calls = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(len(turn_calls), 1)
        self.assertNotIn("sandboxPolicy", turn_calls[0])

    async def test_mid_turn_switch_to_full_access_unblocks_pending_and_auto_approves_rest(self):
        """Switching to Full access mid-turn resolves pending Bash/Patch/Permissions cards (not AskUserQuestion) and auto-approves further requests in that turn."""
        client = FakeClient()
        sess, items = _make_session(client, resume=False, mode="auto")
        await sess.start()
        await sess.send("start work")

        bash_task = asyncio.create_task(sess._on_request(
            "item/commandExecution/requestApproval",
            {"itemId": "cmd-1", "command": "bash script.sh", "cwd": "/tmp", "reason": "Allow?"},
        ))
        ask_task = asyncio.create_task(sess._on_request(
            "item/tool/requestUserInput",
            {"itemId": "ask-1", "questions": [{"id": "q1", "question": "Which option?", "header": "Pick", "options": []}]},
        ))
        await asyncio.sleep(0)
        self.assertEqual(len(sess._pending), 2)

        await sess.set_permission_mode("full-access")
        self.assertEqual(await bash_task, {"decision": "accept"})
        self.assertFalse(ask_task.done())

        before = sum(1 for it in items if it.get("kind") == "permission")
        self.assertEqual(await sess._on_request("item/commandExecution/requestApproval", {"itemId": "cmd-2", "command": "bash b.sh"}), {"decision": "accept"})
        self.assertEqual(await sess._on_request("item/fileChange/requestApproval", {"itemId": "fc-1"}), {"decision": "accept"})
        self.assertEqual(
            await sess._on_request("item/permissions/requestApproval", {"itemId": "p-1", "permissions": {"network": True}}),
            {"permissions": {"network": True}, "scope": "session"},
        )
        self.assertEqual(sum(1 for it in items if it.get("kind") == "permission"), before)

        self.assertTrue(sess.resolve_permission("ask-1", {"behavior": "allow", "answers": {"Which option?": "A"}}))
        self.assertEqual(await ask_task, {"answers": {"q1": {"answers": ["A"]}}})

    async def test_full_access_blocked_by_codex_does_not_bypass(self):
        """If Codex explicitly clamps full-access (e.g. enterprise requirements.toml), Atrium does not silently auto-approve."""
        client = FakeClient(update_notification={
            "threadId": "th-new",
            "threadSettings": {"approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}, "approvalsReviewer": "user"},
        })
        sess, items = _make_session(client, resume=False, mode="auto")
        await sess.start()
        await sess.set_permission_mode("full-access")
        self.assertTrue(sess._full_access_blocked)

        req_task = asyncio.create_task(sess._on_request("item/commandExecution/requestApproval", {"itemId": "cmd-blocked", "command": "bash x.sh"}))
        await asyncio.sleep(0)
        self.assertFalse(req_task.done())
        self.assertTrue(any(it.get("kind") == "permission" and it.get("id") == "cmd-blocked" for it in items))
        self.assertTrue(sess.resolve_permission("cmd-blocked", {"behavior": "allow"}))
        self.assertEqual(await req_task, {"decision": "accept"})

    async def test_close_still_unsubscribes_when_interrupt_fails(self):
        """A failing/timed-out turn/interrupt in close() must not skip thread/unsubscribe."""
        client = FakeClient(interrupt_error=TimeoutError("interrupt timed out"))
        sess, _ = _make_session(client, resume=False, mode="auto")
        await sess.start()
        sess.turn_id = "turn-1"
        await sess.close()
        methods = [m for m, _ in client.calls]
        self.assertIn("turn/interrupt", methods)
        self.assertIn("thread/unsubscribe", methods)

    async def test_older_app_server_without_settings_update_falls_back_to_turn_start(self):
        """If an older Codex app-server returns -32601 for thread/settings/update, Atrium still applies the mode on turn/start."""
        client = FakeClient(update_error=RpcError({"code": -32601, "message": "Method not found"}))
        sess, _ = _make_session(client, resume=False, mode="auto")
        await sess.start()
        await sess.set_permission_mode("full-access")
        self.assertTrue(sess._mode_dirty)
        self.assertFalse(sess._full_access_blocked)
        await sess.send("next turn")
        turn_calls = [p for m, p in client.calls if m == "turn/start"]
        self.assertEqual(turn_calls[-1]["approvalPolicy"], "never")
        self.assertEqual(turn_calls[-1]["sandboxPolicy"], {"type": "dangerFullAccess"})

    async def test_session_manager_set_mode_broadcasts_settings(self):
        """SessionManager.set_mode publishes settings over WS so all tabs stay aligned with h.mode."""
        with tempfile.TemporaryDirectory() as td:
            project = Project("mode-test", td)
            mgr = SessionManager()
            client = FakeClient()
            sess, _ = _make_session(client, resume=False, mode="auto")
            await sess.start()
            sid = sess.session_id
            h = LiveHandle(sid=sid, project=project, harness_id="codex", role="worker", cwd=td, name="t", mode="auto", session=sess, state="idle")
            mgr.live[sid] = h

            sub = Subscriber()
            hub.subscribe(sub, f"session:{sid}")
            try:
                await mgr.set_mode(project, sid, "full-access")
                ev = await asyncio.wait_for(sub.queue.get(), timeout=2)
                self.assertEqual(ev["type"], "settings")
                self.assertEqual(ev["settings"]["mode"], "full-access")
                self.assertEqual(project.session_meta(sid).get("mode"), "full-access")
            finally:
                hub.unsubscribe(sub, f"session:{sid}")

    @unittest.skipIf(bundled_codex() is None, "bundled codex binary not installed")
    async def test_real_codex_app_server_loaded_resume_and_mid_turn_full_access(self):
        """End-to-end verification against the real bundled codex app-server using a local mock Responses API."""

        class MockResponsesHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n).decode())
                inp = body.get("input", [])
                last_user = max((i for i, x in enumerate(inp) if isinstance(x, dict) and x.get("role") == "user"), default=-1)
                after = inp[last_user + 1 :] if last_user >= 0 else inp
                outputs = [x for x in after if isinstance(x, dict) and x.get("type") == "function_call_output"]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()

                def ev(obj: dict[str, Any]):
                    self.wfile.write(f"event: {obj['type']}\ndata: {json.dumps(obj)}\n\n".encode())
                    self.wfile.flush()

                ev({"type": "response.created", "response": {"id": "r1", "status": "in_progress", "output": []}})
                if len(outputs) < 2:
                    k = len(outputs)
                    args = {"cmd": f"bash -c 'echo step_{k}'", "sandbox_permissions": "require_escalated", "justification": f"Allow step {k}?"}
                    fc = {"type": "function_call", "id": f"fc_{len(inp)}_{k}", "call_id": f"call_{len(inp)}_{k}",
                          "name": "exec_command", "arguments": json.dumps(args), "status": "completed"}
                    ev({"type": "response.output_item.added", "output_index": 0, "item": {**fc, "arguments": "", "status": "in_progress"}})
                    ev({"type": "response.function_call_arguments.delta", "item_id": fc["id"], "output_index": 0, "delta": fc["arguments"]})
                    ev({"type": "response.output_item.done", "output_index": 0, "item": fc})
                    ev({"type": "response.completed", "response": {"id": "r1", "status": "completed", "output": [fc],
                                                                  "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20}}})
                else:
                    msg = {"type": "message", "id": f"msg_{len(inp)}", "role": "assistant", "status": "completed",
                           "content": [{"type": "output_text", "text": "Done!"}]}
                    ev({"type": "response.output_item.added", "output_index": 0, "item": {**msg, "content": [], "status": "in_progress"}})
                    ev({"type": "response.output_text.delta", "item_id": msg["id"], "output_index": 0, "content_index": 0, "delta": "Done!"})
                    ev({"type": "response.output_item.done", "output_index": 0, "item": msg})
                    ev({"type": "response.completed", "response": {"id": "r2", "status": "completed", "output": [msg],
                                                                  "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20}}})

        server = HTTPServer(("127.0.0.1", 0), MockResponsesHandler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        prev_codex_home = os.environ.get("CODEX_HOME")
        try:
            with tempfile.TemporaryDirectory() as td:
                codex_home = os.path.join(td, "codex_home")
                os.makedirs(codex_home)
                cwd = os.path.join(td, "proj")
                os.makedirs(cwd)
                with open(os.path.join(codex_home, "config.toml"), "w") as f:
                    f.write(
                        f'model = "fake-model"\nmodel_provider = "mock"\n'
                        f'approval_policy = "on-request"\nsandbox_mode = "workspace-write"\n'
                        f'[model_providers.mock]\nname = "mock"\nbase_url = "http://127.0.0.1:{port}/v1"\n'
                        f'wire_api = "responses"\nrequires_openai_auth = false\n'
                    )
                os.environ["CODEX_HOME"] = codex_home
                harness = CodexHarness()
                harness._client = AppServerClient("")
                try:
                    # 1) Create a thread in auto mode and deliberately leave it loaded in app-server
                    r = await harness.client.request("thread/start", {
                        "cwd": cwd, "approvalPolicy": "on-request", "sandbox": "workspace-write", "approvalsReviewer": "user",
                    })
                    tid = r["thread"]["id"]
                    done1 = asyncio.Event()

                    async def auto_accept(method: str, params: dict[str, Any]):
                        return {"decision": "accept"}

                    def on_ev1(method: str, params: dict[str, Any]):
                        if method == "turn/completed":
                            done1.set()

                    harness.client.add_thread(tid, on_ev1, auto_accept)
                    await harness.client.request("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "t1", "text_elements": []}]})
                    await asyncio.wait_for(done1.wait(), timeout=15)
                    harness.client.remove_thread(tid)

                    # 2) Resume that already-loaded thread via CodexLiveSession in full-access mode
                    emitted: list[dict[str, Any]] = []
                    done2 = asyncio.Event()

                    def emit2(it: dict[str, Any]):
                        emitted.append(it)
                        if it.get("kind") == "result":
                            done2.set()

                    sess = CodexLiveSession(harness, LiveSpec(session_id=tid, resume=True, cwd=cwd, name="t", role="worker", permission_mode="full-access"), emit2)
                    await sess.start()
                    await sess.send("t2")
                    await asyncio.wait_for(done2.wait(), timeout=15)
                    self.assertFalse(any(it.get("kind") == "permission" for it in emitted))
                    await sess.close()

                    # 3) Mid-turn switch: start in auto mode, get first approval, switch to full-access -> unblocks 1st & auto-approves 2nd
                    emitted3: list[dict[str, Any]] = []
                    first_perm = asyncio.Event()
                    done3 = asyncio.Event()

                    def emit3(it: dict[str, Any]):
                        emitted3.append(it)
                        if it.get("kind") == "permission":
                            first_perm.set()
                        if it.get("kind") == "result":
                            done3.set()

                    sess3 = CodexLiveSession(harness, LiveSpec(session_id=None, resume=False, cwd=cwd, name="t3", role="worker", permission_mode="auto"), emit3)
                    await sess3.start()
                    await sess3.send("t3")
                    await asyncio.wait_for(first_perm.wait(), timeout=15)
                    await sess3.set_permission_mode("full-access")
                    await asyncio.wait_for(done3.wait(), timeout=15)
                    self.assertEqual(sum(1 for it in emitted3 if it.get("kind") == "permission"), 1)
                    self.assertEqual(sum(1 for it in emitted3 if it.get("kind") == "permission_resolved" and it.get("decision") == "allow"), 1)
                    await sess3.close()
                finally:
                    await harness.shutdown()
                    await asyncio.sleep(0.05)  # let subprocess pipes finalize before loop teardown
        finally:
            if prev_codex_home is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = prev_codex_home
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
