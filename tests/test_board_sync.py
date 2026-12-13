"""Tests for Chat <-> Board bidirectional selection sync template rendering and behavior."""
from __future__ import annotations

import os
import tempfile
import unittest

_STATE = tempfile.TemporaryDirectory(prefix="atrium-board-sync-tests-")
os.environ.setdefault("ATRIUM_HOME", _STATE.name)

from atrium.board.template import render_board
from atrium.project import Project


class BoardSyncTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Project("sync-test", self.temp.name)

    def test_rendered_board_includes_bidirectional_sync_hooks_and_styles(self):
        self.project.board.update_agent("sess-a", name="Alpha", status="working", progress=30, doing="Working A")
        self.project.board.publish_card("sess-a", "Card A1", "<p>A1</p>", key="main")
        self.project.board.update_agent("sess-b", name="Beta", status="done", progress=100, doing="Done B")
        self.project.board.publish_card("sess-b", "Card B1", "<p>B1</p>", key="main")

        html = render_board(self.project.board.snapshot(), "SyncDemo", self.temp.name)
        # Active tile highlight CSS
        self.assertIn(".tile.active{", html)
        self.assertIn(".arch-tile.active{", html)
        # Host -> Board sync listener & handler
        self.assertIn("d.type === 'atrium:sync-session'", html)
        self.assertIn("function syncSession(sid, navigate)", html)
        self.assertIn("function markActive()", html)
        # Board -> Host selection notification (guarded by notify && embedded)
        self.assertIn("if(notify && embedded) window.parent.postMessage({type:'atrium:board-select', sessionId: sid}, '*')", html)
        # User-initiated entry points pass notify=true
        self.assertIn("openPage(sel.value, false, true)", html)
        self.assertIn("openPage(e.target.getAttribute('data-agent'), false, true)", html)
        self.assertIn("openPage(ag.getAttribute('data-agent'), false, true)", html)
        # Host-driven / refresh calls do NOT pass notify=true
        self.assertIn("if(openPage(activeSid)){ pendingNav = null; }", html)
        self.assertIn("if(openPage(pendingNav)) pendingNav = null;", html)
        self.assertIn("if(!p){ openPage(view, true); window.scrollTo(0, y || 0); return; }", html)

    def test_existing_agent_pages_and_tiles_intact(self):
        self.project.board.update_agent("sess-a", name="Alpha", status="working", progress=40, doing="Doing A")
        self.project.board.publish_card("sess-a", "First", "<p>1</p>", key="k1")
        self.project.board.publish_card("sess-a", "Second", "<p>2</p>", key="k2")
        html = render_board(self.project.board.snapshot(), "SyncDemo", self.temp.name)
        self.assertIn('data-agent="sess-a"', html)
        self.assertIn("2 / 2", html)
        self.assertIn('data-nav="-1"', html)
        self.assertIn('data-nav="1"', html)


if __name__ == "__main__":
    unittest.main()
