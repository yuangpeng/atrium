"""Tests for board.read() default active scoping, opt-in scope='all', limit, and archived-session filtering."""
from __future__ import annotations

import os
import tempfile
import time
import unittest

_STATE = tempfile.TemporaryDirectory(prefix="atrium-board-read-tests-")
os.environ.setdefault("ATRIUM_HOME", _STATE.name)

from atrium.board.prompts import SESSION_AGENT_APPEND
from atrium.board.tools import (
    AGENTS_READ_ALL,
    AGENTS_READ_MAX,
    STALE_DETACHED_SECONDS,
    board_toolset,
)
from atrium.project import Project


class BoardReadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Project("board-read-test", self.temp.name)

    def _read_tool(self, sid: str = "sess-caller"):
        tools = {t.name: t for t in board_toolset(self.project, sid)}
        return tools["read"]

    async def test_default_active_scope_omits_finished_idle_summaries_cards_headline_timeline(self):
        b = self.project.board
        b.set_overview("Old global headline from yesterday", "<p>overview</p>")
        b.update_agent(
            "sess-active",
            name="Active Peer",
            status="working",
            progress=40,
            doing="Editing parser.py",
            summary="Active peer second-hand summary should stay hidden in active view",
            stats={"live": "running", "branch": "feat/parser", "worktree": True},
        )
        b.publish_card("sess-active", "Active Peer Card Title", "<p>card</p>")
        b.set_roadmap(
            "sess-active",
            goal="Refactor parser",
            steps=[{"label": "Update AST", "status": "in_progress"}],
        )

        b.update_agent(
            "sess-done",
            name="Old Review Agent",
            status="done",
            progress=100,
            doing="Finished old review",
            summary="Old conclusion: v3.0.1 is final truth",
            stats={"branch": "main"},
        )
        b.publish_card("sess-done", "L3 Audit Page v5 Final Shipped", "<p>old</p>")

        b.update_agent(
            "sess-idle",
            name="Idle Agent",
            status="idle",
            progress=10,
            doing="Stopped mid-way",
            summary="Idle half-baked notes",
            stats={"branch": "main"},
        )
        b.publish_card("sess-idle", "Idle Draft Card", "<p>draft</p>")

        b.update_agent(
            "sess-archived",
            name="Archived Agent",
            status="working",
            progress=80,
            doing="Archived task",
            summary="Should never appear",
            stats={"archived": True},
        )
        b.log("sess-done", "Shipped v5 milestone")

        out = await self._read_tool("sess-new").handler({})

        # Active peer conflict info is kept, without secondary summary / card titles
        self.assertIn("Active Peer: working 40% — Editing parser.py [branch feat/parser, worktree]", out)
        self.assertIn("roadmap: Refactor parser", out)
        self.assertNotIn("Active peer second-hand summary", out)
        self.assertNotIn("Active Peer Card Title", out)

        # Finished, idle, and archived sessions + headline + timeline are omitted
        self.assertNotIn("Old Review Agent", out)
        self.assertNotIn("v3.0.1 is final truth", out)
        self.assertNotIn("L3 Audit Page v5 Final Shipped", out)
        self.assertNotIn("Idle Agent", out)
        self.assertNotIn("Idle Draft Card", out)
        self.assertNotIn("Archived Agent", out)
        self.assertNotIn("Old global headline", out)
        self.assertNotIn("Shipped v5 milestone", out)

        # Omitted count reflects only unarchived non-active sessions (done + idle = 2, not archived)
        self.assertIn("2 finished/idle sessions omitted in active view", out)
        self.assertIn("scope='all'", out)

    async def test_stale_detached_working_agent_excluded_but_live_process_included(self):
        b = self.project.board
        now = time.time()

        # Detached session stuck in "working" >24h ago
        b.update_agent("sess-stale", name="Crashed Agent", status="working", progress=30, doing="Stuck job")
        with b._lock:
            b.state["agents"]["sess-stale"]["updated_at"] = now - (STALE_DETACHED_SECONDS + 3600)
            b.state["agents"]["sess-stale"]["stats"] = {"live": None, "last_active": now - (STALE_DETACHED_SECONDS + 3600)}

        # Resumed session: status still says "done", but live process is running
        b.update_agent(
            "sess-live",
            name="Resumed Agent",
            status="done",
            progress=100,
            doing="Starting follow-up",
            stats={"live": "running", "branch": "main"},
        )
        with b._lock:
            b.state["agents"]["sess-live"]["updated_at"] = now - (STALE_DETACHED_SECONDS + 3600)

        active_out = await self._read_tool("sess-caller").handler({})
        self.assertNotIn("Crashed Agent", active_out)
        self.assertIn("Resumed Agent: working 100%", active_out)
        self.assertIn("1 finished/idle session omitted", active_out)

        all_out = await self._read_tool("sess-caller").handler({"scope": "all"})
        self.assertIn("Crashed Agent", all_out)
        self.assertIn("Resumed Agent", all_out)

    async def test_calling_session_always_visible_with_roadmap_even_when_idle(self):
        b = self.project.board
        b.update_agent(
            "sess-me",
            name="My Agent",
            status="idle",
            progress=0,
            doing="Just opened",
            summary="Own summary omitted in active view",
        )
        b.publish_card("sess-me", "Own Card Omitted", "<p>x</p>")
        b.set_roadmap("sess-me", goal="Check board", steps=[{"label": "Inspect", "status": "in_progress"}])

        out = await self._read_tool("sess-me").handler({})
        self.assertIn("My Agent (you): idle 0%", out)
        self.assertIn("roadmap: Check board [● Inspect]", out)
        self.assertNotIn("Own summary omitted", out)
        self.assertNotIn("Own Card Omitted", out)

    async def test_todos_filtering_in_active_and_all_scopes(self):
        b = self.project.board
        b.update_agent("sess-active", name="Live Peer", status="working", doing="Coding", stats={"live": "running"})
        b.update_agent("sess-done", name="Done Peer", status="done", doing="Finished")
        b.update_agent("sess-arch", name="Archived Peer", status="done", doing="Old")
        self.project.set_session_meta("sess-arch", archived=True)
        b.set_archived("sess-arch", True)

        t_human = b.add_todo("Human direct TODO", source="human")
        t_accepted = b.add_todo("Accepted from archived session", sid="sess-arch", source="agent")
        b.update_todo(t_accepted["id"], accept=True)
        t_active_sug = b.add_todo("Suggestion from live peer", sid="sess-active", source="agent")
        t_done_sug = b.add_todo("Suggestion from done peer", sid="sess-done", source="agent")
        t_arch_sug = b.add_todo("Ghost suggestion from archived peer", sid="sess-arch", source="agent")

        active_out = await self._read_tool("sess-new").handler({})
        self.assertIn(f"{t_human['id']}: Human direct TODO", active_out)
        self.assertIn(f"{t_accepted['id']}: Accepted from archived session", active_out)
        self.assertIn(f"{t_active_sug['id']}: Suggestion from live peer", active_out)
        self.assertNotIn(t_done_sug["text"], active_out)
        self.assertNotIn(t_arch_sug["text"], active_out)
        self.assertIn("2 unaccepted suggestions omitted", active_out)

        all_out = await self._read_tool("sess-new").handler({"scope": "all"})
        self.assertIn(t_human["text"], all_out)
        self.assertIn(t_accepted["text"], all_out)
        self.assertIn(t_active_sug["text"], all_out)
        self.assertIn(t_done_sug["text"], all_out)
        self.assertIn(f"{t_arch_sug['id']}: {t_arch_sug['text']} (suggested by Archived Peer [archived session])", all_out)
        # Human/accepted TODOs appear before unarchived suggestions, which appear before archived suggestions
        self.assertLess(all_out.index(t_human["text"]), all_out.index(t_done_sug["text"]))
        self.assertLess(all_out.index(t_done_sug["text"]), all_out.index(t_arch_sug["text"]))

    async def test_all_scope_returns_disclaimer_details_limit_and_filters_archived_timeline(self):
        b = self.project.board
        b.set_overview("Project-wide summary headline", "<p>ov</p>")
        now = time.time()
        for i in range(4):
            sid = f"sess-{i}"
            b.update_agent(
                sid,
                name=f"Agent {i}",
                status="done",
                progress=100,
                doing=f"Task {i}",
                summary=f"Summary {i}",
            )
            b.publish_card(sid, f"Card {i}", f"<p>{i}</p>")
            with b._lock:
                b.state["agents"][sid]["updated_at"] = now - (4 - i) * 60

        b.update_agent("sess-arch-tl", name="Archived TL", status="done", doing="Old")
        b.log("sess-arch-tl", "Archived timeline entry should be hidden")
        self.project.set_session_meta("sess-arch-tl", archived=True)
        b.set_archived("sess-arch-tl", True)
        b.log("sess-3", "Unarchived timeline milestone")
        b.log(None, "Project-level timeline note")

        out = await self._read_tool("sess-caller").handler({"scope": "all", "limit": 2})
        self.assertTrue(out.startswith("Note: summaries, card titles, headline and timeline are secondary snapshots"))
        self.assertIn("Project headline (updated", out)
        self.assertIn("Project-wide summary headline", out)
        # Most recent 2 unarchived agents included with summary and cards
        self.assertIn("Agent 3", out)
        self.assertIn("Summary 3", out)
        self.assertIn("cards: Card 3", out)
        self.assertIn("Agent 2", out)
        self.assertNotIn("Agent 1", out)
        self.assertIn("… and 2 more unarchived sessions", out)

        # Archived session timeline filtered out, non-archived & project-level preserved
        self.assertNotIn("Archived timeline entry should be hidden", out)
        self.assertIn("Unarchived timeline milestone", out)
        self.assertIn("Project-level timeline note", out)

        # Invalid/extreme limits degrade gracefully without raising
        for bad in (0, -3, 9999, "bad", True, None):
            res = await self._read_tool("sess-caller").handler({"scope": "all", "limit": bad})
            self.assertIn("Agent 3", res)

    async def test_empty_board_and_only_inactive_sessions_messages(self):
        # Truly empty board
        self.assertEqual(await self._read_tool("sess-new").handler({}), "The board is empty.")
        self.assertEqual(await self._read_tool("sess-new").handler({"scope": "all"}), "The board is empty.")

        # Only archived session on the board -> still empty
        self.project.board.update_agent("sess-arch", name="Arch", status="done", stats={"archived": True})
        self.assertEqual(await self._read_tool("sess-new").handler({}), "The board is empty.")
        self.assertEqual(await self._read_tool("sess-new").handler({"scope": "all"}), "The board is empty.")

        # Only finished unarchived session -> explicit active-empty message with omitted footer
        self.project.board.update_agent("sess-done", name="Old", status="done", summary="Old summary")
        out = await self._read_tool("sess-new").handler({})
        self.assertIn("No active agents or open human TODOs.", out)
        self.assertIn("1 finished/idle session omitted in active view", out)

    def test_tool_schema_and_prompt_document_scope_and_limit(self):
        spec = self._read_tool()
        schema = spec.input_schema
        self.assertEqual(schema["type"], "object")
        self.assertNotIn("required", schema)
        props = schema["properties"]
        self.assertEqual(props["scope"]["enum"], ["active", "all"])
        self.assertEqual(props["scope"]["default"], "active")
        self.assertEqual(props["limit"]["default"], AGENTS_READ_ALL)
        self.assertEqual(props["limit"]["maximum"], AGENTS_READ_MAX)
        self.assertIn('scope="active"', SESSION_AGENT_APPEND)
        self.assertIn('scope="all"', SESSION_AGENT_APPEND)


if __name__ == "__main__":
    unittest.main()
