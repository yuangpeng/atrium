"""Tests for archiving board cards in sync with session archiving, board archive UI rendering, and race protection."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

_STATE = tempfile.TemporaryDirectory(prefix="atrium-archive-tests-")
os.environ.setdefault("ATRIUM_HOME", _STATE.name)

from atrium.board.store import BoardStore
from atrium.board.template import render_board
from atrium.events import Subscriber, hub
from atrium.project import Project
from atrium.sessions import LiveHandle, SessionManager
from atrium.tracker import Tracker


class BoardArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Project("archive-test", self.temp.name)
        self.manager = SessionManager()
        p = patch.object(self.manager, "session_info", AsyncMock(return_value=(self.temp.name, "claude-code")))
        p.start()
        self.addCleanup(p.stop)

    async def test_set_archived_syncs_board_and_renders_archived_section(self):
        sid_keep = "sess-keep"
        sid_arch = "sess-arch"
        self.project.board.update_agent(
            sid_keep, name="Active Agent", status="working", progress=40, doing="Working on task",
            stats={"live": "running", "branch": "main"},
        )
        self.project.board.update_agent(
            sid_arch, name="Old Agent", status="blocked", progress=20, doing="403 auth error",
            stats={"live": "idle", "branch": "HEAD"},
        )
        self.project.board.publish_card(sid_arch, "Report v1", "<p>v1</p>", key="main")
        self.project.board.publish_card(sid_arch, "Report v2", "<p>v2</p>", key="main")
        self.assertEqual(len(self.project.board.agent(sid_arch).get("history") or []), 1)

        sub = Subscriber()
        hub.subscribe(sub, f"project:{self.project.id}")
        self.addCleanup(hub.drop, sub)

        # Before archiving: both are active, no Archived drawer, both tiles have Archive button
        html_before = render_board(self.project.board.snapshot(), "Demo", self.temp.name)
        self.assertIn(f'data-agent="{sid_keep}"', html_before)
        self.assertIn(f'data-agent="{sid_arch}"', html_before)
        self.assertIn(f'data-act="archive" data-sid="{sid_arch}"', html_before)
        self.assertNotIn('id="agents-archived"', html_before)

        # Archive the old session
        await self.manager.set_archived(self.project, sid_arch, True)

        # Session meta and board state stay in sync
        self.assertTrue(self.project.session_meta(sid_arch).get("archived"))
        ba = self.project.board.agent(sid_arch)
        self.assertTrue((ba.get("stats") or {}).get("archived"))
        self.assertIsNone((ba.get("stats") or {}).get("live"))
        self.assertGreater((ba.get("stats") or {}).get("archived_at") or 0, 0)
        self.assertNotIn("history", ba)  # replaced card history pruned on archive
        self.assertIn("main", ba.get("cards") or {})  # latest card preserved for unarchive

        # Broadcasts a board update event
        events = []
        while not sub.queue.empty():
            events.append(sub.queue.get_nowait())
        self.assertTrue(any(e.get("type") == "board" and e.get("session_id") == sid_arch for e in events))

        # Rendered board moves it out of active Agents and into the collapsed Archived drawer
        html_after = self.project.board.html_path.read_text()
        self.assertIn('<h2>Agents <span class="count">1</span></h2>', html_after)
        self.assertIn(f'data-agent="{sid_keep}"', html_after)
        self.assertNotIn(f'data-agent="{sid_arch}"', html_after)
        self.assertIn('<details class="agents-archived" id="agents-archived"><summary>', html_after)
        self.assertIn('Archived <span class="count">1</span></summary>', html_after)
        self.assertIn(f'<div class="arch-tile" data-session="{sid_arch}">', html_after)
        self.assertIn(f'data-act="unarchive" data-sid="{sid_arch}"', html_after)
        self.assertIn(f'data-act="remove-agent" data-sid="{sid_arch}"', html_after)
        # Active agent page also has an Archive button
        self.assertIn(f'class="head-btn" data-act="archive" data-sid="{sid_keep}"', html_after)

        # Unarchive restores the card to active Agents with its latest card intact
        await self.manager.set_archived(self.project, sid_arch, False)
        self.assertFalse(self.project.session_meta(sid_arch).get("archived"))
        ba2 = self.project.board.agent(sid_arch)
        self.assertFalse((ba2.get("stats") or {}).get("archived"))
        self.assertNotIn("archived_at", ba2.get("stats") or {})
        html_restored = self.project.board.html_path.read_text()
        self.assertIn('<h2>Agents <span class="count">2</span></h2>', html_restored)
        self.assertIn(f'data-agent="{sid_arch}"', html_restored)
        self.assertIn("Report v2", html_restored)
        self.assertNotIn('id="agents-archived"', html_restored)

    def test_reconcile_archived_on_board_init(self):
        sid_stale_active = "sess-stale-active"
        sid_stale_arch = "sess-stale-arch"
        # Simulate pre-existing drift between agents.json and board.json
        self.project.set_session_meta(sid_stale_active, name="Archived In Meta", archived=True)
        self.project.set_session_meta(sid_stale_arch, name="Active In Meta", archived=False)
        raw_board = {
            "version": 1,
            "updated_at": time.time(),
            "overview": {"headline": "", "html": "", "updated_at": 0},
            "agents": {
                sid_stale_active: {
                    "session_id": sid_stale_active,
                    "name": "Archived In Meta",
                    "status": "blocked",
                    "progress": 10,
                    "doing": "Old blocked",
                    "summary": "",
                    "updated_at": time.time() - 100,
                    "source": "tracker",
                    "cards": {"main": {"title": "Old", "html": "<p>x</p>", "updated_at": 1}},
                    "history": [{"key": "main", "title": "Older", "html": "<p>0</p>", "updated_at": 0}],
                    "stats": {"live": "idle"},
                },
                sid_stale_arch: {
                    "session_id": sid_stale_arch,
                    "name": "Active In Meta",
                    "status": "working",
                    "progress": 50,
                    "doing": "Active",
                    "summary": "",
                    "updated_at": time.time(),
                    "source": "self",
                    "cards": {},
                    "stats": {"archived": True, "archived_at": 123},
                },
            },
            "timeline": [],
            "todos": [],
            "todo_seq": 0,
        }
        (self.project.state_dir / "board.json").write_text(json.dumps(raw_board))

        reloaded = BoardStore(self.project)
        a1 = reloaded.agent(sid_stale_active)
        a2 = reloaded.agent(sid_stale_arch)
        self.assertTrue((a1.get("stats") or {}).get("archived"))
        self.assertIsNone((a1.get("stats") or {}).get("live"))
        self.assertNotIn("history", a1)
        self.assertFalse((a2.get("stats") or {}).get("archived"))
        self.assertNotIn("archived_at", a2.get("stats") or {})

        html = reloaded.html_path.read_text()
        self.assertIn('<h2>Agents <span class="count">1</span></h2>', html)
        self.assertIn(f'data-agent="{sid_stale_arch}"', html)
        self.assertNotIn(f'data-agent="{sid_stale_active}"', html)
        self.assertIn(f'<div class="arch-tile" data-session="{sid_stale_active}">', html)

    async def test_ensure_and_update_agent_respect_archived_session_meta(self):
        sid = "sess-arch-before-board"
        await self.manager.set_archived(self.project, sid, True)
        # Archiving a session never on the board does not fabricate a ghost card
        self.assertIsNone(self.project.board.agent(sid))

        # A late board write (e.g. concurrent callback) must still keep it archived
        self.project.board.update_agent(sid, name="Late Write", status="working", doing="Late", stats={"live": "running"})
        a = self.project.board.agent(sid)
        self.assertTrue((a.get("stats") or {}).get("archived"))
        self.assertIsNone((a.get("stats") or {}).get("live"))

        html = self.project.board.html_path.read_text()
        self.assertIn('<h2>Agents <span class="count">0</span></h2>', html)
        self.assertNotIn(f'data-agent="{sid}"', html)
        self.assertIn(f'<div class="arch-tile" data-session="{sid}">', html)

    async def test_tracker_skips_session_archived_mid_run(self):
        sid_live = "sess-live-1"
        sid_raced = "sess-raced-arch"
        self.project.board.update_agent(sid_live, name="Live One", status="working", doing="Running")
        self.project.board.update_agent(sid_raced, name="Raced One", status="working", doing="Before archive")

        fake_sessions = [
            {"id": sid_live, "role": "worker", "harness": "claude-code", "cwd": self.temp.name,
             "name": "Live One", "title": "Live One", "live": "running", "updated_at": time.time(),
             "branch": "main", "worktree": False, "transcript": None},
            {"id": sid_raced, "role": "worker", "harness": "claude-code", "cwd": self.temp.name,
             "name": "Raced One", "title": "Raced One", "live": None, "updated_at": time.time(),
             "branch": "main", "worktree": False, "transcript": None},
        ]

        class _FakeHarness:
            id = "fake"

            async def complete_json(self_h, **_kw):
                # User archives sid_raced while the tracker LLM call is in flight
                await self.manager.set_archived(self.project, sid_raced, True)
                return (
                    {
                        "headline": "Summary",
                        "overview_html": "",
                        "agents": [
                            {"session_id": sid_live, "status": "working", "progress": 60, "doing": "Updated live", "summary": "ok"},
                            {"session_id": sid_raced, "status": "blocked", "progress": 10, "doing": "Should be ignored", "summary": "ignored"},
                        ],
                        "timeline": [
                            {"session_id": sid_live, "text": "Live progressed"},
                            {"session_id": sid_raced, "text": "Archived should not log"},
                        ],
                    },
                    {},
                )

        tracker = Tracker(self.project, self.manager)
        with (
            patch.object(self.manager, "list_sessions", new=AsyncMock(return_value=fake_sessions)),
            patch.object(tracker, "_count_files", return_value={sid_live: 1, sid_raced: 2}),
            patch.object(tracker, "_harness", return_value=_FakeHarness()),
        ):
            res = await tracker._run_inner(force=True)

        self.assertEqual(res["updated_agents"], 1)
        self.assertEqual(self.project.board.agent(sid_live)["doing"], "Updated live")
        raced = self.project.board.agent(sid_raced)
        self.assertTrue((raced.get("stats") or {}).get("archived"))
        self.assertEqual(raced["doing"], "Before archive")
        tl_texts = [t["text"] for t in self.project.board.snapshot()["timeline"]]
        self.assertIn("Live progressed", tl_texts)
        self.assertNotIn("Archived should not log", tl_texts)

    async def test_close_does_not_create_board_entry_for_untracked_worker(self):
        sid = "sess-close-untracked"
        handle = LiveHandle(
            sid=sid, project=self.project, harness_id="claude-code", role="worker",
            cwd=self.temp.name, name="Untracked",
        )
        self.manager.live[sid] = handle
        await self.manager.close(sid)
        self.assertIsNone(self.project.board.agent(sid))

    async def test_remove_archived_card_keeps_session_archived(self):
        sid = "sess-remove-archived"
        self.project.board.update_agent(sid, name="Ancient Agent", status="blocked", doing="Old")
        await self.manager.set_archived(self.project, sid, True)
        self.assertIn(sid, self.project.board.snapshot()["agents"])

        self.project.board.remove_agent(sid)
        self.assertIsNone(self.project.board.agent(sid))
        self.assertTrue(self.project.session_meta(sid).get("archived"))
        html = self.project.board.html_path.read_text()
        self.assertNotIn(sid, html)
        self.assertNotIn('id="agents-archived"', html)

    async def test_http_archive_unarchive_and_remove_board_agent(self):
        import httpx
        from atrium import server

        sid = "sess-http-arch"
        self.project.board.update_agent(sid, name="HTTP Agent", status="working", doing="Testing HTTP")
        with (
            patch.object(server, "sessions", self.manager),
            patch.object(server, "P", return_value=self.project),
            patch.object(server.auth, "enabled", False),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1"
            ) as client:
                r1 = await client.patch(f"/api/p/{self.project.id}/sessions/{sid}", json={"archived": True})
                self.assertEqual(r1.status_code, 200)
                html1 = (await client.get(f"/api/p/{self.project.id}/board.html")).text
                self.assertIn('<h2>Agents <span class="count">0</span></h2>', html1)
                self.assertIn(f'<div class="arch-tile" data-session="{sid}">', html1)

                r2 = await client.patch(f"/api/p/{self.project.id}/sessions/{sid}", json={"archived": False})
                self.assertEqual(r2.status_code, 200)
                html2 = (await client.get(f"/api/p/{self.project.id}/board.html")).text
                self.assertIn('<h2>Agents <span class="count">1</span></h2>', html2)
                self.assertIn(f'data-agent="{sid}"', html2)
                self.assertNotIn('id="agents-archived"', html2)

                await client.patch(f"/api/p/{self.project.id}/sessions/{sid}", json={"archived": True})
                r3 = await client.delete(f"/api/p/{self.project.id}/board/agents/{sid}")
                self.assertEqual(r3.status_code, 200)
                html3 = (await client.get(f"/api/p/{self.project.id}/board.html")).text
                self.assertNotIn(sid, html3)


if __name__ == "__main__":
    unittest.main()
