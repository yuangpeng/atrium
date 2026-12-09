"""Board state store: ``board.json`` is the source of truth, ``board.html`` is rendered from it."""

from __future__ import annotations

import copy
import json
import logging
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

from ..config import config
from ..events import hub
from .template import is_suggestion, render_board

if TYPE_CHECKING:
    from ..project import Project

STATUSES = ("working", "waiting", "blocked", "done", "idle")
ROADMAP_STATUSES = ("done", "in_progress", "todo", "blocked")
_ROADMAP_STATUS_ALIASES = {
    "done": "done",
    "complete": "done",
    "completed": "done",
    "finished": "done",
    "in_progress": "in_progress",
    "in-progress": "in_progress",
    "in progress": "in_progress",
    "progress": "in_progress",
    "working": "in_progress",
    "active": "in_progress",
    "doing": "in_progress",
    "running": "in_progress",
    "current": "in_progress",
    "todo": "todo",
    "pending": "todo",
    "open": "todo",
    "not_started": "todo",
    "not started": "todo",
    "blocked": "blocked",
    "failed": "blocked",
    "error": "blocked",
}
ROADMAP_MAX_STEPS = 40
TIMELINE_MAX = 200
TODO_DONE_MAX = 100  # done TODOs kept, the latest; open ones are all kept
TODO_SUGGESTED_MAX = 50  # open suggestions an agent can't add to: the human has a backlog to go through first
CARD_HISTORY_MAX = 20  # an agent's cards that one published again under their key replaced, the latest (‹ › on the board)
CARD_HISTORY_SIZE = 100_000  # … and of their HTML no more than this (characters), the oldest going first


def _clean_line(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def normalize_roadmap(
    *,
    goal: str | None = None,
    steps: list[dict[str, Any]] | None = None,
    append_steps: list[dict[str, Any]] | None = None,
    existing: dict[str, Any] | None = None,
    source: str = "agent",
) -> dict[str, Any]:
    """Validate and normalize a session roadmap payload."""
    prev = existing if isinstance(existing, dict) else {}
    norm_goal = _clean_line(prev.get("goal") if goal is None else goal, 120)

    if steps is None:
        raw_steps = list(prev.get("steps")) if isinstance(prev.get("steps"), list) else []
    else:
        if not isinstance(steps, list):
            raise ValueError("steps must be a list")
        raw_steps = list(steps)

    if append_steps is not None:
        if not isinstance(append_steps, list):
            raise ValueError("append_steps must be a list")
        raw_steps = [*raw_steps, *append_steps]

    norm_steps: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for item in raw_steps:
        if len(norm_steps) >= ROADMAP_MAX_STEPS:
            break
        if isinstance(item, str):
            item = {"label": item, "status": "todo"}
        if not isinstance(item, dict):
            continue
        label = _clean_line(item.get("label") or item.get("title") or item.get("name"), 48)
        if not label:
            continue
        raw_status = _clean_line(item.get("status") or "todo", 32).lower()
        status = _ROADMAP_STATUS_ALIASES.get(raw_status, "todo")
        raw_id = _clean_line(item.get("id"), 24)
        n = len(norm_steps) + 1
        sid_step = raw_id if raw_id and raw_id not in used_ids else f"s{n}"
        while sid_step in used_ids:
            n += 1
            sid_step = f"s{n}"
        used_ids.add(sid_step)
        note = _clean_line(item.get("note"), 160)
        step: dict[str, Any] = {"id": sid_step, "label": label, "status": status}
        if note:
            step["note"] = note
        norm_steps.append(step)

    if not norm_goal and not norm_steps:
        raise ValueError("roadmap requires a goal or at least one step")

    return {
        "goal": norm_goal,
        "steps": norm_steps,
        "updated_at": time.time(),
        "source": source if source in ("user", "agent", "tracker", "auto") else "agent",
    }


def _empty() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0,
        "overview": {"headline": "", "html": "", "updated_at": 0},
        "agents": {},
        "timeline": [],
        # source human: the human's own (added on the board, or by an agent they asked to); agent: suggested by
        # an agent, until the human accepts it into their list. worker: the agent Atrium started for it (todo_agent.py)
        "todos": [],
        "todo_seq": 0,
        "todo_auto": None,  # agents do the human's TODOs here: the board's switch; None = todo_agent.auto
        "todo_auto_since": 0,  # … those that got into their list from then on (template.due_for_agent)
    }


class BoardStore:
    def __init__(self, project: "Project"):
        self.project = project
        self.json_path = project.state_dir / "board.json"
        self.html_path = project.state_dir / "board.html"
        self._lock = threading.RLock()
        self.on_todo: Callable[[], None] | None = None  # a TODO was added, changed or removed (not its worker)
        self.removed_todos: set[str] = set()  # deleted since Atrium started (not the done ones dropped as too many)
        try:
            self.state = json.loads(self.json_path.read_text())
        except (OSError, json.JSONDecodeError):
            self.state = _empty()
        if "todo_auto_since" not in self.state and self.state.get("todos"):  # TODOs from before agents did them: on ▶ only
            self.state["todo_auto_since"] = time.time()
        for k, v in _empty().items():
            self.state.setdefault(k, v)
        reconciled = self._sync_archived()
        if not self.json_path.exists() or reconciled:
            self._write()
        else:
            self._write_html()  # the template may have changed since it was last written (a new Atrium)

    def _sync_archived(self) -> bool:
        """Align board agents' archived flag with ``agents.json`` so archived sessions never linger on the board."""
        meta = self.project.sessions_meta()
        changed = False
        for sid, a in self.state["agents"].items():
            m = meta.get(sid)
            if m is None:
                continue
            want = bool(m.get("archived"))
            stats = a.get("stats") or {}
            if bool(stats.get("archived")) != want:
                merged = {**stats, "archived": want}
                if want:
                    merged["live"] = None
                    merged.setdefault("archived_at", time.time())
                    a.pop("history", None)
                else:
                    merged.pop("archived_at", None)
                a["stats"] = merged
                changed = True
        return changed

    # ---- read --------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.state)

    def agent(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            a = self.state["agents"].get(sid)
            return copy.deepcopy(a) if a else None

    def agent_states(self) -> dict[str, dict[str, Any]]:
        """What session rows show of each agent (status, progress, doing, roadmap, stats), without copying the cards."""
        with self._lock:
            return {
                sid: {
                    "status": a.get("status"),
                    "progress": a.get("progress"),
                    "doing": a.get("doing"),
                    "roadmap": copy.deepcopy(a.get("roadmap")) if a.get("roadmap") else None,
                    "stats": dict(a["stats"]) if "stats" in a else None,
                }
                for sid, a in self.state["agents"].items()
            }

    def headline(self) -> str:
        with self._lock:
            return self.state["overview"].get("headline") or ""

    def todos(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.state["todos"])

    def todo_auto(self) -> bool:
        """Whether agents do the human's TODOs here: the board's switch, else ``todo_agent.auto`` (in a chat, and
        ``todo_agent.chats``)."""
        own = self.state.get("todo_auto")
        if own is not None:
            return bool(own)
        return bool(config.get("todo_agent.auto")) and (not self.project.chat or bool(config.get("todo_agent.chats")))

    def todo_auto_since(self) -> float:
        return self.state.get("todo_auto_since") or 0

    # ---- write -------------------------------------------------------------
    def _write(self) -> None:
        self.json_path.write_text(json.dumps(self.state, indent=1, ensure_ascii=False))
        self._write_html()

    def _write_html(self) -> None:
        html = render_board(self.state, self.project.name, self.project.path, todo_auto=self.todo_auto())
        tmp = self.html_path.with_suffix(".html.tmp")
        tmp.write_text(html)
        tmp.replace(self.html_path)

    def _commit(self, change: str, sid: str | None = None) -> None:
        self.state["updated_at"] = time.time()
        self._write()
        hub.publish(f"project:{self.project.id}", {"type": "board", "change": change, "session_id": sid, "updated_at": self.state["updated_at"]})

    def _ensure(self, sid: str) -> dict[str, Any]:
        agents = self.state["agents"]
        if sid not in agents:
            archived = bool(self.project.session_meta(sid).get("archived"))
            agents[sid] = {
                "session_id": sid,
                "name": self.project.agent_name(sid) or "Agent",
                "status": "idle",
                "progress": 0,
                "doing": "",
                "summary": "",
                "updated_at": time.time(),
                "source": "",
                "cards": {},
                "stats": {"archived": True, "archived_at": time.time()} if archived else {},
            }
        return agents[sid]

    def update_agent(
        self,
        sid: str,
        *,
        name: str | None = None,
        status: str | None = None,
        progress: int | float | None = None,
        doing: str | None = None,
        summary: str | None = None,
        source: str = "self",
        stats: dict[str, Any] | None = None,
        quiet: bool = False,
    ) -> dict[str, Any]:
        if sid in self.project.deleted:  # e.g. a tracker run that started before the delete
            return {}
        with self._lock:
            a = self._ensure(sid)
            if name:
                a["name"] = name
            if status:
                a["status"] = status if status in STATUSES else "working"
            if progress is not None:
                a["progress"] = max(0, min(100, int(progress)))
            if doing is not None:
                a["doing"] = doing[:200]
            if summary is not None:
                a["summary"] = summary[:1200]
            if stats is not None:
                merged = {**a.get("stats", {}), **stats}
                if "archived" not in stats and self.project.session_meta(sid).get("archived"):
                    merged["archived"] = True
                if merged.get("archived"):  # off the board: what its cards replaced would only weigh on every write of it
                    merged["live"] = None
                    merged.setdefault("archived_at", time.time())
                    a.pop("history", None)
                else:
                    merged.pop("archived_at", None)
                a["stats"] = merged
            elif self.project.session_meta(sid).get("archived"):
                cur = a.setdefault("stats", {})
                cur["archived"] = True
                cur["live"] = None
                cur.setdefault("archived_at", time.time())
                a.pop("history", None)
            if any(v is not None for v in (status, progress, doing, summary)):
                a["updated_at"] = time.time()
                a["source"] = source
            if not quiet:  # quiet: caller batches updates and calls rerender() once
                self._commit("agent", sid)
            return copy.deepcopy(a)

    def set_archived(self, sid: str, archived: bool) -> bool:
        """Archive or unarchive an agent's card on the board. Returns True if the agent was on the board."""
        with self._lock:
            a = self.state["agents"].get(sid)
            if not a:
                return False
            stats = {**(a.get("stats") or {}), "archived": bool(archived)}
            if archived:
                stats["live"] = None
                stats["archived_at"] = time.time()
                a.pop("history", None)
            else:
                stats.pop("archived_at", None)
            a["stats"] = stats
            self._commit("agent", sid)
            return True

    def set_roadmap(
        self,
        sid: str,
        *,
        goal: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        append_steps: list[dict[str, Any]] | None = None,
        source: str = "agent",
        name: str | None = None,
        last_active: float | None = None,
        quiet: bool = False,
    ) -> dict[str, Any] | None:
        if not sid:
            raise ValueError("session_id is required")
        if sid in self.project.deleted:
            return None
        with self._lock:
            existing_agent = self.state["agents"].get(sid)
            existed = isinstance(existing_agent, dict)
            existing_rm = existing_agent.get("roadmap") if existed else None
            rm = normalize_roadmap(
                goal=goal,
                steps=steps,
                append_steps=append_steps,
                existing=existing_rm,
                source=source,
            )
            a = self._ensure(sid)
            if name and (not existed or a.get("name") in (None, "", "Agent")):
                a["name"] = name[:60]
            if self.project.session_meta(sid).get("archived"):
                a.setdefault("stats", {})["archived"] = True
            a["roadmap"] = rm
            if source == "agent":
                a["updated_at"] = rm["updated_at"]
            elif not existed and last_active:
                a["updated_at"] = last_active
                a.setdefault("stats", {}).setdefault("last_active", last_active)
            elif not a.get("updated_at"):
                a["updated_at"] = last_active or rm["updated_at"]
            if not quiet:
                self._commit("roadmap", sid)
            snapshot = copy.deepcopy(rm)
            hub.publish(f"project:{self.project.id}", {"type": "session_roadmap", "session_id": sid, "roadmap": snapshot})
            return snapshot

    def clear_roadmap(self, sid: str) -> bool:
        if not sid or sid in self.project.deleted:
            return False
        with self._lock:
            a = self.state["agents"].get(sid)
            if not a or not a.get("roadmap"):
                return False
            a.pop("roadmap", None)
            self._commit("roadmap", sid)
            hub.publish(f"project:{self.project.id}", {"type": "session_roadmap", "session_id": sid, "roadmap": None})
            return True

    def publish_card(self, sid: str, title: str, html: str, key: str = "main") -> None:
        """A card under ``key``: one published there before goes to the agent's ``history`` (unless it is the same), where
        the board still shows it, earlier in the agent's cards; archiving the agent drops it."""
        key = key or "main"
        title = title[:200]
        with self._lock:
            a = self._ensure(sid)
            was = a["cards"].get(key)
            if was and (was.get("title"), was.get("html")) != (title, html) and not (a.get("stats") or {}).get("archived"):
                history = [*a.get("history", []), {"key": key, **was}][-CARD_HISTORY_MAX:]
                while len(history) > 1 and sum(len(h.get("html") or "") for h in history) > CARD_HISTORY_SIZE:
                    history.pop(0)
                a["history"] = history
            a["cards"][key] = {"title": title, "html": html, "updated_at": time.time()}
            a["updated_at"] = time.time()
            self._commit("card", sid)

    def remove_card(self, sid: str, key: str) -> bool:
        """The card under ``key``, and what it replaced."""
        with self._lock:
            a = self.state["agents"].get(sid)
            if not a or key not in a.get("cards", {}):
                return False
            del a["cards"][key]
            if a.get("history"):
                a["history"] = [h for h in a["history"] if h.get("key") != key]
            self._commit("card", sid)
            return True

    def log(self, sid: str | None, text: str, kind: str = "note", source: str = "self", quiet: bool = False) -> None:
        if sid and sid in self.project.deleted:
            return
        with self._lock:
            name = (self.state["agents"].get(sid) or {}).get("name") if sid else None
            self.state["timeline"].append({"ts": time.time(), "session_id": sid, "agent": name or "", "text": text[:400], "kind": kind, "source": source})
            self.state["timeline"] = self.state["timeline"][-TIMELINE_MAX:]
            if not quiet:
                self._commit("timeline", sid)

    def set_overview(self, headline: str | None, html: str | None, quiet: bool = False) -> None:
        with self._lock:
            ov = self.state["overview"]
            if headline:
                ov["headline"] = headline[:400]
            if html:
                ov["html"] = html
            ov["updated_at"] = time.time()
            if not quiet:
                self._commit("overview")

    # ---- TODOs -------------------------------------------------------------
    def add_todo(self, text: str, *, sid: str | None = None, why: str = "", source: str = "human") -> dict[str, Any]:
        """A new open TODO; the open one with the same text instead, if there is one. Raises ValueError when there is
        nothing to add, or an agent's suggestion would go past ``TODO_SUGGESTED_MAX``."""
        text = " ".join(text.split())[:300]
        if not text:
            raise ValueError("text must not be empty")
        with self._lock:
            todos = self.state["todos"]
            same = next((t for t in todos if not t.get("done") and t["text"].casefold() == text.casefold()), None)
            if same:
                return copy.deepcopy(same)
            if source == "agent" and sum(1 for t in todos if is_suggestion(t)) >= TODO_SUGGESTED_MAX:
                raise ValueError(f"{TODO_SUGGESTED_MAX} suggestions are waiting for the human already: suggest more once they have gone through them")
            self.state["todo_seq"] = self.state.get("todo_seq", 0) + 1
            name = (self.state["agents"].get(sid) or {}).get("name") or self.project.agent_name(sid) if sid else None
            now = time.time()
            t = {"id": f"t{self.state['todo_seq']}", "text": text, "why": " ".join(why.split())[:400], "source": "agent" if source == "agent" else "human",
                 "session_id": sid, "agent": name or "", "accepted": False, "done": False, "done_by": "", "created_at": now, "updated_at": now}
            todos.append(t)
            self._commit("todo", sid)
            out = copy.deepcopy(t)
        self._todo_changed()
        return out

    def update_todo(self, tid: str, *, done: bool | None = None, accept: bool | None = None, text: str | None = None,
                    by: str = "") -> dict[str, Any] | None:
        """Check a TODO off (``by``: the agent who did it, "" for the human) or open it again, accept a suggestion
        into the human's list, or reword it. None if there is no such TODO."""
        with self._lock:
            t = next((t for t in self.state["todos"] if t["id"] == tid), None)
            if t is None:
                return None
            if text is not None and " ".join(text.split()):
                t["text"] = " ".join(text.split())[:300]
            if accept is not None and t["source"] == "agent":
                if accept and not t["accepted"]:
                    t["accepted_at"] = time.time()  # in the human's list from then on: when its agent may start
                t["accepted"] = accept
            if done is not None and done != t["done"]:
                t["done"], t["done_by"], t["done_at"] = done, by if done else "", time.time()
                done_ = [x for x in self.state["todos"] if x["done"]]
                if len(done_) > TODO_DONE_MAX:  # the oldest done go first
                    drop = {x["id"] for x in sorted(done_, key=lambda x: x.get("done_at") or 0)[: len(done_) - TODO_DONE_MAX]}
                    self.state["todos"] = [x for x in self.state["todos"] if x["id"] not in drop]
            t["updated_at"] = time.time()
            self._commit("todo")
            out = copy.deepcopy(t)
        self._todo_changed()
        return out

    def remove_todo(self, tid: str) -> bool:
        with self._lock:
            before = len(self.state["todos"])
            self.state["todos"] = [t for t in self.state["todos"] if t["id"] != tid]
            if len(self.state["todos"]) == before:
                return False
            self.removed_todos.add(tid)
            self._commit("todo")
        self._todo_changed()
        return True

    def set_todo_worker(self, tid: str, worker: dict[str, Any], quiet: bool = False) -> dict[str, Any] | None:
        """The agent doing a TODO, and where it stands (``todo_agent.py``). None if there is no such TODO."""
        with self._lock:
            t = next((t for t in self.state["todos"] if t["id"] == tid), None)
            if t is None:
                return None
            t["worker"] = {k: v for k, v in worker.items() if v is not None}
            if not quiet:
                self._commit("todo")
            return copy.deepcopy(t)

    def set_todo_auto(self, on: bool | None) -> None:
        """The board's switch. Turned on, it is for every open TODO of the human's, older ones too."""
        with self._lock:
            self.state["todo_auto"] = None if on is None else bool(on)
            if on:
                self.state["todo_auto_since"] = 0
            self._commit("todo")
        self._todo_changed()

    def _todo_changed(self) -> None:
        if self.on_todo:
            try:
                self.on_todo()
            except Exception:
                logging.getLogger("atrium.board").exception("TODO hook failed")

    def rename_agent(self, sid: str, name: str) -> None:
        with self._lock:
            if sid in self.state["agents"]:
                self.state["agents"][sid]["name"] = name
                self._commit("agent", sid)

    def remove_agent(self, sid: str, timeline: bool = False) -> None:
        """Remove an agent's tile (and with ``timeline``, its timeline entries too)."""
        with self._lock:
            removed = self.state["agents"].pop(sid, None) is not None
            if timeline:
                before = len(self.state["timeline"])
                self.state["timeline"] = [t for t in self.state["timeline"] if t.get("session_id") != sid]
                removed = removed or len(self.state["timeline"]) != before
            if removed:
                self._commit("agent", sid)

    def rerender(self) -> None:
        with self._lock:
            self._commit("render")
