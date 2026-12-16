"""Board tools handed to every session agent (harness-neutral ToolSpecs)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Callable

from ..harness.base import ToolSpec
from .template import _status as effective_status, is_suggestion, worker_state

if TYPE_CHECKING:
    from ..project import Project

BOARD_SERVER = "board"
TODOS_READ = 30  # open TODOs board.read() lists, the human's first
AGENTS_READ_ALL = 15  # default cap on unarchived agents returned in scope="all"
AGENTS_READ_MAX = 50  # hard upper bound for limit in scope="all"
TIMELINE_READ = 8  # recent timeline entries returned in scope="all"
ACTIVE_STATUSES = ("working", "waiting", "blocked")
ACTIVE_LIVE = ("starting", "running", "waiting")
STALE_DETACHED_SECONDS = 24 * 3600  # detached agent stuck in an active status longer than this is treated as stale


def _is_archived(a: dict[str, Any]) -> bool:
    return bool((a.get("stats") or {}).get("archived"))


def _is_archived_sid(sid: str | None, agents: dict[str, Any], meta: dict[str, dict[str, Any]]) -> bool:
    if not sid:
        return False
    a = agents.get(sid)
    if a and _is_archived(a):
        return True
    return bool((meta.get(sid) or {}).get("archived"))


def _is_active(a: dict[str, Any], now: float) -> bool:
    """Whether an unarchived agent is actively working/waiting/blocked (for conflict-avoidance in default board.read)."""
    if _is_archived(a):
        return False
    stats = a.get("stats") or {}
    if stats.get("live") in ACTIVE_LIVE:
        return True
    if a.get("status") not in ACTIVE_STATUSES:
        return False
    last = max(a.get("updated_at") or 0, stats.get("last_active") or 0)
    return not last or (now - last) <= STALE_DETACHED_SECONDS


def board_toolset(project: "Project", session_id: str | Callable[[], str | None],
                  on_status: Callable[[str], None] | None = None) -> list[ToolSpec]:
    """Board tools bound to one session. ``session_id`` may be a callable when the
    harness assigns the id only once the session has started (Codex threads).
    ``on_status`` hears the status the agent reports (done, waiting… — the review trigger)."""
    board = project.board

    def sid() -> str:
        return (session_id() if callable(session_id) else session_id) or ""

    async def status(args: dict[str, Any]) -> str:
        board.update_agent(
            sid(),
            status=args.get("status") or "working",
            progress=args.get("progress"),
            doing=args.get("doing") or "",
            source="self",
        )
        if on_status:
            on_status(args.get("status") or "working")
        return "Status updated on the board."

    async def publish(args: dict[str, Any]) -> str:
        html = args.get("html") or ""
        if not html.strip():
            return "html must not be empty"
        board.publish_card(sid(), args.get("title") or "Result", html, key=args.get("key") or "main")
        return f"Card '{args.get('key') or 'main'}' published to the board."

    async def note(args: dict[str, Any]) -> str:
        board.log(sid(), args.get("text") or "", kind="note", source="self")
        return "Noted on the timeline."

    async def todo_add(args: dict[str, Any]) -> str:
        # an agent doing a TODO only suggests: what it put in the human's list would get an agent of its own, and so on
        mine = bool(args.get("requested")) and not project.session_meta(sid()).get("todo")
        try:
            t = board.add_todo(args.get("text") or "", sid=sid(), why=args.get("why") or "", source="human" if mine else "agent")
        except ValueError as e:
            return str(e)
        return f"TODO {t['id']} is on the board{'' if mine else ' as your suggestion; the human accepts or dismisses it'}."

    async def todo_done(args: dict[str, Any]) -> str:
        tid = str(args.get("id") or "")
        was = next((t for t in board.todos() if t["id"] == tid), None)
        if was is None:
            return f"No TODO {tid!r}: board.read() lists them."
        if was.get("done"):
            return f"TODO {tid} was checked off already."
        me = (board.agent(sid()) or {}).get("name") or project.agent_name(sid()) or "an agent"
        t = board.update_todo(tid, done=True, by=me)
        if t is None:  # deleted in between
            return f"No TODO {tid!r}: board.read() lists them."
        board.log(sid(), f"✓ {t['text']}" + (f" — {args['note']}" if args.get("note") else ""), kind="todo", source="self")
        return f"TODO {t['id']} checked off."

    def _fmt_roadmap(rm: dict[str, Any]) -> str:
        icons = {"done": "✓", "in_progress": "●", "todo": "○", "blocked": "×"}
        nodes = " → ".join(f"{icons.get(s.get('status'), '○')} {s.get('label', '')}" for s in (rm.get("steps") or []))
        goal = rm.get("goal") or ""
        if goal and nodes:
            return f"{goal} [{nodes}]"
        return nodes or goal

    async def roadmap(args: dict[str, Any]) -> str:
        cur_sid = sid()
        if args.get("clear"):
            cleared = board.clear_roadmap(cur_sid)
            if cur_sid not in project.deleted:
                project.set_session_meta(cur_sid, roadmap_auto_disabled=True)
            return "Roadmap cleared." if cleared else "No roadmap was set."
        try:
            rm = board.set_roadmap(
                cur_sid,
                goal=args.get("goal") if "goal" in args else None,
                steps=args.get("steps") if "steps" in args else None,
                append_steps=args.get("append_steps") if "append_steps" in args else None,
                source="agent",
            )
        except ValueError as e:
            return str(e)
        if rm is None:
            return "Session was deleted; roadmap not updated."
        if project.session_meta(cur_sid).get("roadmap_auto_disabled"):
            project.set_session_meta(cur_sid, roadmap_auto_disabled=False)
        steps = rm.get("steps") or []
        done = sum(1 for s in steps if s.get("status") == "done")
        suffix = f" ({done}/{len(steps)} done)" if steps else ""
        return f"Roadmap updated{suffix}: {_fmt_roadmap(rm)}"

    def _fmt_agent(a: dict[str, Any], me_sid: str, now: float, *, detailed: bool) -> str:
        me = " (you)" if me_sid and a.get("session_id") == me_sid else ""
        age = int(max(0, now - (a.get("updated_at") or now)) / 60)
        stats = a.get("stats") or {}
        branch = stats.get("branch")
        gone = ", worktree removed" if stats.get("workspace_gone") else ""
        wt = ", worktree" if stats.get("worktree") and not gone else ""
        rm = a.get("roadmap")
        parts = [
            f"- {a.get('name')}{me}: {effective_status(a)} {a.get('progress', 0)}% — {a.get('doing') or '—'}"
            f"{f' [branch {branch}{wt}{gone}]' if branch else ''} (updated {age}m ago)"
        ]
        if rm:
            parts.append(f"  roadmap: {_fmt_roadmap(rm)}")
        if detailed:
            if a.get("summary"):
                parts.append(f"  summary: {a['summary']}")
            if a.get("cards"):
                parts.append(f"  cards: {', '.join(c.get('title', k) for k, c in (a.get('cards') or {}).items())}")
        return "\n".join(parts)

    async def read(args: dict[str, Any] | None = None) -> str:
        args = args or {}
        raw_scope = str(args.get("scope") or "active").strip().lower()
        scope = "all" if raw_scope == "all" else "active"
        raw_limit = args.get("limit")
        if raw_limit is None or isinstance(raw_limit, bool):
            limit = AGENTS_READ_ALL
        else:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                limit = AGENTS_READ_ALL
        limit = max(1, min(AGENTS_READ_MAX, limit))

        snap = board.snapshot()
        agents = snap.get("agents") or {}
        meta = project.sessions_meta()
        me_sid = sid()
        now = time.time()

        unarchived = [
            a for a in sorted(agents.values(), key=lambda a: -(a.get("updated_at") or 0))
            if not _is_archived(a) and not _is_archived_sid(a.get("session_id"), agents, meta)
        ]
        all_open_todos = sorted(
            (t for t in snap.get("todos") or [] if not t.get("done")),
            key=lambda t: (is_suggestion(t), is_suggestion(t) and _is_archived_sid(t.get("session_id"), agents, meta)),
        )
        lines: list[str] = []

        if scope == "all":
            ov = snap.get("overview") or {}
            if ov.get("headline"):
                ov_age = f" (updated {int(max(0, now - ov['updated_at']) / 60)}m ago)" if ov.get("updated_at") else ""
                lines.append(f"Project headline{ov_age}: {ov['headline']}")
            for a in unarchived[:limit]:
                lines.append(_fmt_agent(a, me_sid, now, detailed=True))
            if len(unarchived) > limit:
                lines.append(f"… and {len(unarchived) - limit} more unarchived sessions (raise limit to see them)")
            if all_open_todos:
                lines.append("Open TODOs (the human's, then agents' suggestions they haven't accepted yet):")
                for t in all_open_todos[:TODOS_READ]:
                    if is_suggestion(t):
                        arch_tag = " [archived session]" if _is_archived_sid(t.get("session_id"), agents, meta) else ""
                        who = f" (suggested by {t.get('agent') or 'an agent'}{arch_tag})"
                    else:
                        who = ""
                    lines.append(f"  · {t['id']}: {t['text']}{who}{_worker(t, agents, me_sid)}")
                if len(all_open_todos) > TODOS_READ:
                    lines.append(f"  · … and {len(all_open_todos) - TODOS_READ} more")
            recent = [t for t in snap.get("timeline") or [] if not _is_archived_sid(t.get("session_id"), agents, meta)][-TIMELINE_READ:]
            if recent:
                lines.append("Recent timeline:")
                lines += [f"  · {t.get('agent') or 'tracker'}: {t.get('text')}" for t in recent]
            if not lines:
                return "The board is empty."
            lines.insert(
                0,
                "Note: summaries, card titles, headline and timeline are secondary snapshots from other sessions "
                "(possibly outdated) — verify claims against current files before treating them as ground truth.",
            )
            return "\n".join(lines)

        shown = [a for a in unarchived if (me_sid and a.get("session_id") == me_sid) or _is_active(a, now)]
        active_sids = {a.get("session_id") for a in shown}
        for a in shown:
            lines.append(_fmt_agent(a, me_sid, now, detailed=False))

        visible_todos = [
            t for t in all_open_todos
            if not is_suggestion(t) or (t.get("session_id") in active_sids and not _is_archived_sid(t.get("session_id"), agents, meta))
        ]
        if visible_todos:
            lines.append("Open TODOs (the human's, plus active agents' suggestions):")
            for t in visible_todos[:TODOS_READ]:
                who = f" (suggested by {t.get('agent') or 'an agent'})" if is_suggestion(t) else ""
                lines.append(f"  · {t['id']}: {t['text']}{who}{_worker(t, agents, me_sid)}")
            if len(visible_todos) > TODOS_READ:
                lines.append(f"  · … and {len(visible_todos) - TODOS_READ} more")

        omitted_agents = len(unarchived) - len(shown)
        omitted_suggestions = len(all_open_todos) - len(visible_todos)
        if not lines and omitted_agents == 0 and omitted_suggestions == 0:
            return "The board is empty."
        if not lines:
            lines.append("No active agents or open human TODOs.")
        if omitted_agents or omitted_suggestions:
            omitted_parts = []
            if omitted_agents:
                omitted_parts.append(f"{omitted_agents} finished/idle session{'s' if omitted_agents != 1 else ''}")
            if omitted_suggestions:
                omitted_parts.append(f"{omitted_suggestions} unaccepted suggestion{'s' if omitted_suggestions != 1 else ''}")
            lines.append(
                f"({', '.join(omitted_parts)} omitted in active view; "
                "pass scope='all' only when you specifically need historical summaries, card titles, suggestions, or timeline.)"
            )
        return "\n".join(lines)

    step_item_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Optional stable step id (e.g. s1, s2)"},
            "label": {"type": "string", "description": "Plain-language verb-object step label (1-3 English words / 3-6 Chinese chars ideal, max 48 chars; no jargon or acronyms)"},
            "status": {"type": "string", "enum": ["done", "in_progress", "todo", "blocked"]},
            "note": {"type": "string", "description": "Optional one-sentence plain-language detail shown on tap/hover (<= 160 chars; no raw paths/IDs)"},
        },
        "required": ["label", "status"],
    }

    return [
        ToolSpec(
            name="status",
            description="Update your status line on the shared project board (status, progress 0-100, what you are doing now).",
            input_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["working", "waiting", "blocked", "done", "idle"]},
                    "progress": {"type": "integer", "minimum": 0, "maximum": 100},
                    "doing": {"type": "string", "description": "Short present-tense phrase, <= 80 chars"},
                },
                "required": ["status", "progress", "doing"],
            },
            handler=status,
        ),
        ToolSpec(
            name="roadmap",
            description=(
                "Set or update the living node-and-line Roadmap pinned under this session's title bar. "
                "Write in plain, everyday human language (no jargon, codenames, ticket IDs, or report-speak) "
                "so the human understands in 2 seconds. Start with whatever natural step count fits (even 1-3 steps), "
                "and freely grow or append steps with append_steps as subtasks emerge. "
                "Update statuses as you work (done = green, in_progress = yellow, todo = uncolored, blocked = red). "
                "Omit goal to keep the current goal, or pass clear=true to remove the roadmap."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "One short plain-language goal (4-9 English words / 8-20 Chinese chars ideal; max 120 chars)"},
                    "steps": {
                        "type": "array",
                        "description": "Full ordered list of roadmap steps (any natural count, grows freely up to 40)",
                        "items": step_item_schema,
                    },
                    "append_steps": {
                        "type": "array",
                        "description": "Append new steps to the end of the existing roadmap without resending earlier steps",
                        "items": step_item_schema,
                    },
                    "clear": {"type": "boolean", "description": "Set true to clear this session's roadmap"},
                },
            },
            handler=roadmap,
        ),
        ToolSpec(
            name="publish",
            description=(
                "Publish or replace a result card (an HTML fragment) on the shared project board. "
                "Use this to present results to the human instead of a long chat answer."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "html": {"type": "string", "description": "HTML fragment; no <html>/<head>/<body>, no external resources"},
                    "key": {"type": "string", "description": "Card id; same key replaces. Default 'main'."},
                },
                "required": ["title", "html"],
            },
            handler=publish,
        ),
        ToolSpec(
            name="note",
            description="Append a one-line milestone to the project timeline on the board.",
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
            handler=note,
        ),
        ToolSpec(
            name="todo_add",
            description=(
                "Add a TODO to the board's TODO list. By default it is your suggestion, which the human accepts "
                "or dismisses: follow-up work you recommend but didn't do. With requested=true it goes straight "
                "into the human's own list: only when they asked you to note it down."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "The TODO itself: short, actionable, <= 120 chars"},
                    "why": {"type": "string", "description": "One sentence: why it matters (shown under it)"},
                    "requested": {"type": "boolean", "description": "true only when the human asked you to add it"},
                },
                "required": ["text"],
            },
            handler=todo_add,
        ),
        ToolSpec(
            name="todo_done",
            description=(
                "Check off a TODO on the board (the human's or a suggestion) that you have finished. "
                "board.read() lists open human TODOs; board.read(scope='all') lists suggestions too."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The TODO's id, e.g. t12"},
                    "note": {"type": "string", "description": "Optional: one line on how it was done, for the timeline"},
                },
                "required": ["id"],
            },
            handler=todo_done,
        ),
        ToolSpec(
            name="read",
            description=(
                "Read the shared board. Defaults to scope='active': currently active agents (status, branch, doing — "
                "no summaries or card titles) and open human TODOs, to avoid duplicate work and file conflicts without "
                "stale context. Pass scope='all' only when you explicitly need finished/idle sessions, summaries, "
                "card titles, unaccepted suggestions, or recent timeline."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["active", "all"],
                        "default": "active",
                        "description": (
                            "'active' (default): active agents and open human TODOs only; "
                            "'all': include finished/idle sessions, summaries, card titles, suggestions, headline, and timeline."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": AGENTS_READ_MAX,
                        "default": AGENTS_READ_ALL,
                        "description": f"Maximum unarchived sessions to return when scope='all' (default {AGENTS_READ_ALL}, max {AGENTS_READ_MAX}).",
                    },
                },
            },
            handler=read,
            read_only=True,
        ),
    ]


def _worker(t: dict[str, Any], agents: dict[str, Any], me: str) -> str:
    """What board.read() says of the agent Atrium started for a TODO (todo_agent.py), so that no other takes it on."""
    st = worker_state(t, agents)
    w = t.get("worker") or {}
    if st in ("starting", "working", "approval"):
        return " [you are doing it]" if w.get("session") == me else f" [{w.get('name') or 'an agent'} is doing it]"
    if st in ("waiting", "reopened"):
        return f" [{w.get('name') or 'its agent'} waits for the human on it]"
    return ""
