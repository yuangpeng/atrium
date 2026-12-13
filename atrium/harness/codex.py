"""Codex harness, built on ``codex app-server`` (JSON-RPC over stdio).

One app-server process serves every Codex session (thread) Atrium runs — see
``codex_rpc.py``. Atrium's tools are handed to Codex as *dynamic tools* in
namespaces (``board.status``, ``web.search``, ``graph.set_view``) and come back
as ``item/tool/call`` requests. Items are normalized to the same chat items as
Claude Code (``Bash``, ``mcp__board__status``…); patches become ``Patch``.

Sessions are discovered with ``thread/list`` (filtered by the project's
directories); transcripts are the rollout files under ``~/.codex/sessions``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .. import providers
from ..config import config
from .base import (
    Attachment, Compaction, Emit, FileEdit, ForkPoint, Harness, Item, LiveSession, LiveSpec, Rewind, SessionSummary, SlashCommand, SubagentSummary,
    ToolSpec,
)
from .codex_rpc import AppServerClient, RpcError, bundled_codex
from .util import TailScan, attachment_note, clip, hhmm, iso_to_epoch, parse_json_loose, short, short_tail, split_attachment_note, strict_schema, tail_scan, upload_url

log = logging.getLogger("atrium.codex")

# The Codex app's three choices. "auto" and "full-access" are Codex's own approval presets;
# "auto-review" is "auto" with approval requests routed to Codex's auto-reviewer instead of the user.
PERMISSION_MODES = [
    {"id": "auto", "label": "Ask for approval"},
    {"id": "auto-review", "label": "Approve for me"},
    {"id": "full-access", "label": "Full access"},
]
# mode -> (approvalPolicy, sandbox mode, approvalsReviewer); any other mode sends nothing and lets
# config.toml decide. "read-only" isn't offered in the picker: it's the Git agent's mode.
MODE_POLICY = {
    "auto": ("on-request", "workspace-write", "user"),
    "auto-review": ("on-request", "workspace-write", "auto_review"),
    "full-access": ("never", "danger-full-access", "user"),
    "read-only": ("on-request", "read-only", "user"),
}
SANDBOX_POLICY = {
    "workspace-write": {"type": "workspaceWrite"},
    "read-only": {"type": "readOnly"},
    "danger-full-access": {"type": "dangerFullAccess"},
}
AUTO_APPROVE_TOOLS = frozenset({"Bash", "Patch", "Permissions"})


def _turn_policy(mode: str) -> dict[str, Any]:
    """Turn/thread-settings override params for an Atrium permission mode."""
    if mode not in MODE_POLICY:
        return {}
    approval, sandbox, reviewer = MODE_POLICY[mode]
    return {"approvalPolicy": approval, "sandboxPolicy": SANDBOX_POLICY[sandbox], "approvalsReviewer": reviewer}


def _policy_matches(res: dict[str, Any], mode: str) -> bool:
    """Whether Codex's reported approvalPolicy/sandbox/approvalsReviewer matches ``mode``."""
    if mode not in MODE_POLICY:
        return True
    if "approvalPolicy" not in res and "sandbox" not in res and "sandboxPolicy" not in res:
        return True
    approval, sandbox, reviewer = MODE_POLICY[mode]
    actual_sandbox = res.get("sandbox")
    if actual_sandbox is None:
        actual_sandbox = res.get("sandboxPolicy")
    actual_type = actual_sandbox.get("type") if isinstance(actual_sandbox, dict) else actual_sandbox
    expected_type = SANDBOX_POLICY[sandbox]["type"]
    if res.get("approvalPolicy") != approval or actual_type not in (expected_type, sandbox):
        return False
    actual_reviewer = res.get("approvalsReviewer")
    return actual_reviewer is None or actual_reviewer == reviewer
SOURCE_KINDS = ["cli", "vscode", "exec", "appServer", "unknown"]
SUBAGENT_STATUS = {"active": "running", "systemError": "failed"}  # thread status -> subagent status (else done)
# subAgentActivity kind -> subagent status
SUBAGENT_ACTIVITY_STATUS = {"started": "running", "interacted": "running", "interrupted": "stopped", "completed": "done"}
# Atrium namespace -> Codex dynamic-tool namespace ("web" is reserved by the Responses API)
NS_ALIAS = {"web": "internet"}
NS_UNALIAS = {v: k for k, v in NS_ALIAS.items()}
DEFAULT_EFFORTS = ["low", "medium", "high", "xhigh"]
PERSISTENT_EFFORT = "persistent"
SKIP_DIGEST_ACTIONS = {"read", "listFiles", "search", "list_files"}
# The Codex TUI's slash commands that Atrium runs through the app-server, in the TUI's words. The TUI
# handles slash commands itself; sent to a thread as text they'd only reach the model.
COMMANDS = [
    SlashCommand("init", "create an AGENTS.md file with instructions for Codex"),
    SlashCommand("compact", "summarize conversation to prevent hitting the context limit"),
    SlashCommand("review", "review my current changes and find issues", argument_hint="[instructions]"),
    SlashCommand("persistent", "turn on persistent mode for long-running work (GPT-6.3 Astra)", argument_hint="[off|<prompt>]"),
    SlashCommand("goal", "set or view the goal for a long-running task", argument_hint="[<objective>|pause|resume|clear]"),
    SlashCommand("status", "show current session configuration and token usage"),
    SlashCommand("mcp", "list configured MCP tools"),
    SlashCommand("skills", "list skills; mention one with $name to use it"),
]
LOCAL_COMMANDS = {"status", "mcp", "skills", "goal"}  # answered by Atrium, no turn (a goal's turns are Codex's own)
TURN_COMMANDS = {"compact", "review"}  # turns of their own, started by their own app-server methods
SLASH_RE = re.compile(r"/([^\s/]+)(?:\s+(.*))?", re.S)
SKILL_RE = re.compile(r"(?<![\w$])\$([A-Za-z0-9][\w.:-]*)")  # "$name" mentions a skill
SKILLS_TTL = 60  # seconds a skills/list answer is reused
STEER_EDIT = "That message steered a turn already running, and Codex can only go back to where a turn starts: edit the message that started it"
FORKS_READ_IT = "Forks of this conversation still read its history: delete them first, or archive this one instead"
# the prompt Codex records for a review of uncommitted changes (a turn of its own, beside the review's)
REVIEW_UNCOMMITTED = "Review the current code changes (staged, unstaged, and untracked files) and provide prioritized findings."
# What the TUI's /init sends (codex-cli 0.177.4)
INIT_PROMPT = """Generate a file named AGENTS.md that serves as a contributor guide for this repository.
Before writing, check whether AGENTS.md already exists in the current working directory. If it does, do not overwrite or modify it.
Your goal is to produce a clear, concise, and well-structured document with descriptive headings and actionable explanations for each section.
Follow the outline below, but adapt as needed — add sections if relevant, and omit those that do not apply to this project.

Document Requirements

- Title the document "Repository Guidelines".
- Use Markdown headings (#, ##, etc.) for structure.
- Keep the document concise. 200-400 words is optimal.
- Keep explanations short, direct, and specific to this repository.
- Provide examples where helpful (commands, directory paths, naming patterns).
- Maintain a professional, instructional tone.

Recommended Sections

Project Structure & Module Organization

- Outline the project structure, including where the source code, tests, and assets are located.

Build, Test, and Development Commands

- List key commands for building, testing, and running locally (e.g., npm test, make build).
- Briefly explain what each command does.

Coding Style & Naming Conventions

- Specify indentation rules, language-specific style preferences, and naming patterns.
- Include any formatting or linting tools used.

Testing Guidelines

- Identify testing frameworks and coverage requirements.
- State test naming conventions and how to run tests.

Commit & Pull Request Guidelines

- Summarize commit message conventions found in the project’s Git history.
- Outline pull request requirements (descriptions, linked issues, screenshots, etc.).

(Optional) Add other sections if relevant, such as Security & Configuration Tips, Architecture Overview, or Agent-Specific Instructions."""


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def unwrap_command(cmd: Any) -> str:
    """``/bin/zsh -lc 'cat x'`` → ``cat x`` (Codex runs every command through a login shell)."""
    argv = cmd if isinstance(cmd, list) else None
    if argv is None:
        try:
            argv = shlex.split(cmd or "")
        except ValueError:
            return str(cmd or "")
    if len(argv) == 3 and argv[1] in ("-lc", "-c") and argv[0].rsplit("/", 1)[-1] in ("sh", "bash", "zsh", "fish"):
        return argv[2]
    return " ".join(shlex.quote(a) for a in argv) if isinstance(cmd, list) else str(cmd)


def _kind(k: Any) -> str:
    return (k.get("type") if isinstance(k, dict) else k) or "update"


def _changes(raw: Any) -> list[dict[str, Any]]:
    out = []
    for c in raw or []:
        k = c.get("kind")
        out.append({"path": c.get("path"), "kind": _kind(k), "move_path": k.get("move_path") if isinstance(k, dict) else None, "diff": c.get("diff") or ""})
    return out


def _text_of(parts: Any) -> str:
    if isinstance(parts, str):
        return parts
    out = []
    for p in parts or []:
        if isinstance(p, str):
            out.append(p)
        elif isinstance(p, dict):
            out.append(p.get("text") or "")
    return "\n".join(x for x in out if x)


def _attachment(path: str | None) -> dict[str, Any]:
    att: dict[str, Any] = {"name": os.path.basename(path or "image"), "path": path, "mime": mimetypes.guess_type(path or "")[0] or "image/png"}
    url = upload_url(path)
    if url:
        att["url"] = url
    return att


def _skill_summary(skill: dict[str, Any]) -> str:
    return (skill.get("interface") or {}).get("shortDescription") or skill.get("shortDescription") or skill.get("description") or ""


def _tokens(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{round(n / 1e3)}k" if n >= 1e3 else str(n)


def _fmt_ms(ms: int) -> str:
    """Human-readable duration for ``clock.sleep`` items: ``500ms``, ``12s``, ``5m 30s``, ``1h 30m``."""
    ms = max(0, int(ms))
    if ms < 1000:
        return f"{ms}ms"
    s = round(ms / 1000)
    if s < 60:
        return f"{s}s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m}m {sec}s" if sec else f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h {m}m" if m else f"{h}h"


# --------------------------------------------------------------------------
# Item normalization (app-server v2 items, shared by live events and history)
# --------------------------------------------------------------------------


def user_item(item: dict[str, Any]) -> Item:
    texts, atts, refs = [], [], []
    for c in item.get("content") or []:
        t = c.get("type")
        if t == "text":
            texts.append(c.get("text") or "")
        elif t == "localImage":
            atts.append(_attachment(c.get("path")))
        elif t == "image":
            atts.append({"name": "image", "mime": "image/*", "url": c.get("url")})
        elif t in ("mention", "skill"):
            refs.append(f"{'$' if t == 'skill' else '@'}{c.get('name') or c.get('path')}")
    # skills and files the text doesn't name already ("$skill" mentions do)
    text, files = split_attachment_note("\n".join(texts + [r for r in refs if not any(r in x for x in texts)]))
    if text.startswith(INIT_PROMPT):  # sent by /init
        text = f"/init {text[len(INIT_PROMPT):].strip()}".strip()
    it: Item = {"kind": "user", "id": item["id"], "text": text}
    if atts or files:
        it["attachments"] = atts + files
    return it


def tool_item(item: dict[str, Any]) -> Item | None:
    t, iid = item.get("type"), item.get("id")
    if t == "commandExecution":
        return {"kind": "tool", "id": iid, "name": "Bash", "input": {"command": unwrap_command(item.get("command")), "cwd": item.get("cwd")}}
    if t == "fileChange":
        return {"kind": "tool", "id": iid, "name": "Patch", "input": {"changes": _changes(item.get("changes"))}}
    if t == "mcpToolCall":
        return {"kind": "tool", "id": iid, "name": f"mcp__{item.get('server')}__{item.get('tool')}", "input": item.get("arguments") or {}}
    if t == "dynamicToolCall":
        ns = NS_UNALIAS.get(item.get("namespace") or "", item.get("namespace"))
        name = f"mcp__{ns}__{item.get('tool')}" if ns else str(item.get("tool"))
        return {"kind": "tool", "id": iid, "name": name, "input": item.get("arguments") or {}}
    if t == "webSearch":
        action = item.get("action") or {}
        inp = {"query": item.get("query") or action.get("query") or ""}
        if action.get("url"):
            inp["url"] = action["url"]
        return {"kind": "tool", "id": iid, "name": "WebSearch", "input": inp}
    if t == "imageView":
        return {"kind": "tool", "id": iid, "name": "ViewImage", "input": {"file_path": item.get("path")}}
    if t == "sleep":
        inp: dict[str, Any] = {"duration_ms": int(item.get("durationMs") or 0)}
        if item.get("startedAtMs") is not None:
            inp["started_at_ms"] = item["startedAtMs"]
        if item.get("completedAtMs") is not None:
            inp["completed_at_ms"] = item["completedAtMs"]
        return {"kind": "tool", "id": iid, "name": "Sleep", "input": inp}
    if t == "collabAgentToolCall":
        receivers = item.get("receiverThreadIds") or []
        desc = short(item.get("prompt") or "", 200) or ("for sub-agents" if item.get("tool") == "wait" and not receivers else "")
        return {"kind": "tool", "id": iid, "name": "Agent", "input": {"description": desc, "subagent_type": item.get("tool"), "agent_ids": receivers}}
    if t == "imageGeneration":
        return {"kind": "tool", "id": iid, "name": "ImageGen", "input": {"prompt": item.get("revisedPrompt") or "", "file_path": item.get("savedPath")}}
    return None


def result_item(item: dict[str, Any], *, completed: bool = False) -> Item | None:
    t, st = item.get("type"), item.get("status")
    if st == "inProgress":
        return None
    if t == "sleep":
        if not completed and item.get("completedAtMs") is None:
            return None
        planned = int(item.get("durationMs") or 0)
        started_ms, ended_ms = item.get("startedAtMs"), item.get("completedAtMs")
        actual = max(0, int(ended_ms) - int(started_ms)) if isinstance(started_ms, (int, float)) and isinstance(ended_ms, (int, float)) else None
        if actual is not None and planned >= 2000 and actual + 1000 < planned:
            content = f"Woke early after {_fmt_ms(actual)} (planned {_fmt_ms(planned)})."
        else:
            content = f"Rested for {_fmt_ms(actual if actual is not None else planned)}."
        return {"kind": "tool_result", "id": item.get("id"), "content": content, "is_error": False}
    err = st in ("failed", "declined")
    content = ""
    if t == "commandExecution":
        content = item.get("aggregatedOutput") or ""
        code = item.get("exitCode")
        if code not in (0, None):
            err = True
            content += f"\n[exit code {code}]"
        if st == "declined":
            content = "Declined by the user."
    elif t == "fileChange":
        content = {"completed": "Patch applied.", "declined": "Patch declined by the user.", "failed": "Patch failed."}.get(st or "", "")
    elif t == "mcpToolCall":
        if item.get("error"):
            content, err = (item["error"] or {}).get("message") or "error", True
        else:
            content = _text_of(((item.get("result") or {}).get("content")))
    elif t == "dynamicToolCall":
        content = _text_of(item.get("contentItems"))
        err = err or item.get("success") is False
    elif t == "webSearch":
        results = item.get("results") or []
        content = "\n".join(f"- {r.get('title') or ''} {r.get('url') or ''}".strip() for r in results if isinstance(r, dict)) or "Searched."
    elif t in ("imageView", "collabAgentToolCall", "imageGeneration"):
        content = "Done." if not err else "Failed."
    else:
        return None
    return {"kind": "tool_result", "id": item.get("id"), "content": clip(content), "is_error": err}


def message_items(item: dict[str, Any]) -> list[Item]:
    """Non-tool items (assistant text, reasoning, plans, compaction)."""
    t, iid = item.get("type"), item.get("id")
    if t == "agentMessage":
        text = item.get("text") or ""
        return [{"kind": "text", "id": iid, "text": text}] if text.strip() else []
    if t == "reasoning":
        text = _text_of(item.get("summary")) or _text_of(item.get("content"))
        return [{"kind": "thinking", "id": iid, "text": text}] if text.strip() else []
    if t == "plan":
        return [{"kind": "text", "id": iid, "text": item.get("text") or ""}]
    if t == "contextCompaction":
        return [{"kind": "system", "id": iid, "subtype": "compact", "text": "Conversation compacted", "compaction": iid}]
    if t == "enteredReviewMode":
        return [{"kind": "system", "id": iid, "subtype": t, "text": f"Reviewing {item.get('review') or 'changes'}"}]
    if t == "exitedReviewMode":  # the review itself also comes as an agent message
        return [{"kind": "system", "id": iid, "subtype": t, "text": "Exited review mode"}]
    return []


def plan_items(turn_id: str, plan: list[dict[str, Any]]) -> list[Item]:
    status = {"inProgress": "in_progress", "completed": "completed"}
    todos = [{"content": p.get("step") or "", "status": status.get(p.get("status") or "", "pending")} for p in plan]
    tid = f"plan-{turn_id}"
    return [{"kind": "tool", "id": tid, "name": "TodoWrite", "input": {"todos": todos}}, {"kind": "tool_result", "id": tid, "content": "", "is_error": False}]


def review_prompts(turns: list[dict[str, Any]]) -> set[int]:
    """Turns that only hold a review's prompt, which Codex records beside the review's turn: the /review
    that asked for it, not a prompt of the user's."""
    def reviewing(i: int) -> bool:
        return 0 <= i < len(turns) and any(it.get("type") == "enteredReviewMode" for it in turns[i].get("items") or [])

    return {i for i, t in enumerate(turns) if [it.get("type") for it in t.get("items") or []] == ["userMessage"] and (reviewing(i - 1) or reviewing(i + 1))}


def _prompted(turn: dict[str, Any]) -> bool:
    """A message opens the turn (a user's, a review's prompt), as opposed to a compaction or the thread's goal."""
    return any(it.get("type") == "userMessage" for it in turn.get("items") or [])


def _turns_items(turns: list[dict[str, Any]], goal_turns: set[str] | frozenset[str] = frozenset(),
                 goal_said: list[tuple[str | None, dict[str, Any]]] | None = None) -> list[Item]:
    """The chat items of ``turns``. ``goal_turns``: those the thread's goal started; ``goal_said``: what the rollout says
    the goal became (set, paused, achieved…), each with the turn it came in or after (None: before them all), where a
    line says so."""
    reviews = review_prompts(turns)
    said: dict[str | None, list[tuple[int, dict[str, Any]]]] = {}
    for n, (turn, g) in enumerate(goal_said or []):
        said.setdefault(turn, []).append((n, g))
    prev: list[dict[str, Any] | None] = [None]

    def lines(turn: str | None) -> list[Item]:
        out = []
        for n, g in said.get(turn, []):
            line = goal_line(prev[0], g, f"goal-{turn or 'start'}-{n}")
            prev[0] = g
            if line:
                out.append(line)
        return out

    out = lines(None)
    for i, t in enumerate(turns):
        out += turn_items(t, i in reviews, t.get("id") in goal_turns and not _prompted(t))
        out += lines(t.get("id"))
    return out


def turn_items(turn: dict[str, Any], review: bool = False, goal: bool = False) -> list[Item]:
    """``review``: the turn holds a review's prompt only (``review_prompts``), shown as the /review command. ``goal``:
    the thread's goal started it (its input is hidden), shown by a line.
    Thread items have no time of their own: the prompt gets when the turn started, its last item when it ended."""
    started, ended = _epoch(turn.get("startedAt")), _epoch(turn.get("completedAt"))
    if review:
        it = user_item(turn["items"][0])
        text = it["text"].strip()
        return [{**it, "text": "/review" if text == REVIEW_UNCOMMITTED else f"/review {text}", "command": True, "ts": started}]
    out: list[Item] = [goal_turn_line(turn["id"], started)] if goal and turn.get("id") else []
    for it in turn.get("items") or []:
        if it.get("type") == "userMessage":
            out.append(user_item(it))
            continue
        out += message_items(it)
        out += subagent_items(it)
        tool = tool_item(it)
        if tool:
            out.append(tool)
            res = result_item(it, completed=(turn.get("status") != "inProgress"))
            if res:
                out.append(res)
    st = turn.get("status")
    if st in ("failed", "interrupted"):
        err = turn.get("error") or {}
        out.append({"kind": "system", "id": f"turn-{turn.get('id')}", "subtype": "interrupted" if st == "interrupted" else "error",
                    "text": "Interrupted" if st == "interrupted" else f"Turn failed: {err.get('message') or 'unknown error'}"})
    first = next((it for it in out if it["kind"] == "user"), None)
    if first and started and first is out[0]:  # (a steer, later in the turn, has no time)
        first["ts"] = started
    last = next((it for it in reversed(out) if it["kind"] in ("text", "system", "error") and it.get("goal") != "turn"), None)
    if last and ended and last is not first:
        last["ts"] = ended
    return out


def _task_name(agent_path: str | None) -> str:
    """``/root/inspect_calc`` → ``inspect_calc`` (the task name the parent gave its sub-agent)."""
    return (agent_path or "").rstrip("/").rsplit("/", 1)[-1] or "sub-agent"


def subagent_items(item: dict[str, Any]) -> list[Item]:
    """A ``subAgentActivity`` item: spawning a sub-agent or messaging it is shown like an Agent call,
    its end as a line; both link to the sub-agent (``agent_ids`` / ``agent_id`` = its thread)."""
    if item.get("type") != "subAgentActivity":
        return []
    iid, kind, aid, name = item.get("id"), item.get("kind"), item.get("agentThreadId"), _task_name(item.get("agentPath"))
    if kind in ("started", "interacted"):
        spawn = kind == "started"
        return [
            {"kind": "tool", "id": iid, "name": "Agent", "input": {"description": name, "subagent_type": "spawn" if spawn else "message", "agent_ids": [aid]}},
            {"kind": "tool_result", "id": iid, "content": "Started." if spawn else "Sent.", "is_error": False},
        ]
    text = "Sub-agent interrupted" if kind == "interrupted" else "Sub-agent finished"
    return [{"kind": "system", "id": iid, "subtype": "task_done", "text": f"{text}: {name}", "agent_id": aid}]


def subagent_task(item: dict[str, Any]) -> Item | None:
    """The live ``task`` item for a ``subAgentActivity`` (the sub-agent's status, ahead of discovery)."""
    status = SUBAGENT_ACTIVITY_STATUS.get(item.get("kind") or "")
    if item.get("type") != "subAgentActivity" or not status or not item.get("agentThreadId"):
        return None
    spawn = item.get("kind") == "started"
    return {"kind": "task", "task_id": item["agentThreadId"], "tool_use_id": item.get("id") if spawn else None, "status": status,
            "description": _task_name(item.get("agentPath"))}


# --------------------------------------------------------------------------
# Thread goals (/goal)
# --------------------------------------------------------------------------
# A thread can have a goal. While it is active, Codex starts a turn of its own each time the thread goes idle (its input
# is hidden: no user message opens it), until the model reports the goal achieved, or it is paused, blocked, or out of
# budget. The chat gets a ``goal`` item (latest wins: what it is, how far it got) and a line where the goal changes.

GOAL_TOOLS = ("create_goal", "update_goal")  # the model's own goal tools: Codex lists no thread item for their calls
GOAL_INPUT = b'"goal.internal_context"'  # in a rollout: the hidden input of a turn the goal started
GOAL_STATUS = {"usageLimited": "usage_limited", "budgetLimited": "budget_limited"}  # app-server status -> Atrium's
GOAL_WORD = {"active": "being pursued", "paused": "paused", "blocked": "blocked", "usage_limited": "stopped at the usage limit",
             "budget_limited": "stopped: its token budget is used up", "complete": "achieved"}
GOAL_LINE = {  # status -> the chat's line when a goal gets there
    "active": "Goal resumed",
    "paused": "Goal paused",
    "blocked": "Goal blocked: the agent can't get further without you",
    "usage_limited": "Goal stopped: usage limit reached",
    "budget_limited": "Goal stopped: its token budget is used up",
    "complete": "Goal achieved",
}
GOAL_TURN = "Working toward the goal"  # the line opening a turn the goal started
GOAL_HELP = ("`/goal <objective>` sets one: Codex then keeps working on it, turn after turn, until it's achieved. "
             "`/goal pause`, `/goal resume` and `/goal clear` stop it, carry on and drop it.")


def goal_state(g: Any) -> dict[str, Any] | None:
    """An app-server ThreadGoal (a notification's, thread/goal/get's, a goal tool's answer) as the chat has it."""
    if not isinstance(g, dict) or not g.get("objective"):
        return None
    status = g.get("status") or "active"
    return {"objective": g["objective"], "status": GOAL_STATUS.get(status, status), "tokens_used": int(g.get("tokensUsed") or 0),
            "token_budget": g.get("tokenBudget"), "time_used": int(g.get("timeUsedSeconds") or 0), "created_at": g.get("createdAt")}


async def read_goal(client: AppServerClient, thread_id: str) -> dict[str, Any] | None:
    """The thread's goal as Codex has it now (``goal_state``), loaded or not; raises if Codex can't say (goals switched
    off in config.toml)."""
    return goal_state((await client.request("thread/goal/get", {"threadId": thread_id}, timeout=30)).get("goal"))


def _elapsed(s: int) -> str:
    """12s, 5m, 1h 30m, 2d 3h 0m: a goal's time, counted as Codex's TUI does."""
    if s < 60:
        return f"{s}s"
    h, m = divmod(s // 60, 60)
    if not h:
        return f"{m}m"
    return f"{h // 24}d {h % 24}h {m}m" if h >= 24 else f"{h}h {m}m" if m else f"{h}h"


def goal_usage(g: dict[str, Any]) -> str:
    budget = f" of {_tokens(g['token_budget'])}" if g.get("token_budget") else ""
    return f"{_elapsed(g['time_used'])} · {_tokens(g['tokens_used'])}{budget} tokens"


def goal_line(prev: dict[str, Any] | None, cur: dict[str, Any] | None, iid: str) -> Item | None:
    """The chat's line for a thread's goal going from ``prev`` to ``cur`` (``goal_state``s), if that is news: set (or
    another in its place), its objective changed, its status; cleared."""
    line: Item = {"kind": "system", "id": iid, "subtype": "goal"}
    if cur is None:
        return {**line, "goal": "cleared", "text": "Goal cleared"} if prev else None
    # the same goal (its objective edited, as the TUI's /goal edit does), or another in its place: times are whole
    # seconds, but another one starts its count over, and an achieved one is only ever replaced
    same = (prev is not None and prev.get("created_at") == cur.get("created_at") and cur["tokens_used"] >= prev["tokens_used"]
            and prev["status"] != "complete")
    if not same or prev["objective"] != cur["objective"]:
        verb = "Goal changed" if same else "Goal set"
        text = f"{verb}: {short(cur['objective'], 120)}"
        return {**line, "goal": "set", "text": text, **({"detail": cur["objective"]} if text != f"{verb}: {cur['objective']}" else {})}
    if prev["status"] == cur["status"]:
        return None
    text = GOAL_LINE.get(cur["status"], f"Goal {cur['status']}")
    if cur["status"] in ("complete", "budget_limited"):
        text += f" · {goal_usage(cur)}"
    return {**line, "goal": cur["status"], "text": text}


def goal_summary(g: dict[str, Any] | None) -> str:
    """What /goal answers on its own (markdown): the goal, how far it got, and what can be done with it."""
    if not g:
        return f"No goal is set. {GOAL_HELP}"
    st = g["status"]
    then = ("`/goal pause` stops it after this turn" if st == "active" else "`/goal resume` carries on" if st in ("paused", "blocked", "usage_limited")
            else "`/goal <objective>` sets a new one")
    quote = "\n".join(f"> {x}" for x in g["objective"].splitlines())
    return f"**Goal**, {GOAL_WORD.get(st, st)}: {goal_usage(g)}\n\n{quote}\n\n{then} · `/goal clear` drops it"


def goal_turn_line(turn_id: str, ts: float | None = None) -> Item:
    it: Item = {"kind": "system", "id": f"goal-turn-{turn_id}", "subtype": "goal", "goal": "turn", "text": GOAL_TURN}
    if ts:
        it["ts"] = ts
    return it


async def capture_config(client: AppServerClient, capture: Any, cwd: str, session: str | None) -> dict[str, Any]:
    """Config overrides sending a thread's model calls through Atrium's capture proxy (capture.py; ``capture``: the
    agent's ``CaptureContext``): its model provider's base_url, for this thread alone. A thread keeps the config it was
    loaded with, so this reaches one that is started, or resumed after it was unloaded. Nothing for a built-in provider
    (OpenAI's, whose address depends on the login) or one on WebSockets."""
    if not capture:
        return {}
    try:
        cfg = (await client.request("config/read", {"cwd": cwd}, timeout=30)).get("config") or {}
    except Exception as e:
        log.warning("not capturing this Codex thread: config/read failed: %s", e)
        return {}
    pid = cfg.get("model_provider") or "openai"
    provider = (cfg.get("model_providers") or {}).get(pid) or {}
    if not provider.get("base_url") or provider.get("supports_websockets"):
        return {}
    headers = [*(provider.get("http_headers") or {}), *(provider.get("env_http_headers") or {})]  # blanked like credentials
    url = capture.base_url("codex", provider["base_url"], session=session, secret=headers)
    return {"model_providers": {pid: {"base_url": url}}} if url else {}


PROVIDER_PREFIX = "atrium-"  # a model provider of Atrium's (providers.py), as a thread on one of its models records it


def _provider_name(model: str | None) -> str | None:
    ref = providers.parse_ref(model)
    return ref[0] if ref else None


def provider_params(pick: providers.Pick, capture: Any, session: str | None) -> dict[str, Any]:
    """thread/start's (and resume's) params for a provider's model: the model by its own id, and the provider, defined in
    the thread's config alone (never in config.toml), its calls through the capture proxy. The key goes as a Bearer token
    and as x-api-key, whichever the gateway reads; the rollout records neither."""
    p = pick.provider
    url = p.openai_url
    if capture:
        url = capture.base_url("codex", url, session=session, secret=["x-api-key"]) or url
    cfg: dict[str, Any] = {"name": p.name, "base_url": url, "wire_api": "responses", "requires_openai_auth": False}
    if p.api_key:
        cfg["experimental_bearer_token"], cfg["http_headers"] = p.api_key, {"x-api-key": p.api_key}
    pid = PROVIDER_PREFIX + p.name
    return {"model": pick.model, "modelProvider": pid, "config": {"model_providers": {pid: cfg}}}


async def model_params(client: AppServerClient, capture: Any, cwd: str, session: str | None, model: str | None,
                       back: bool = False) -> dict[str, Any]:
    """thread/start's params for ``model``: a provider's (``provider_params``), else the model as given (none: the
    config's) with the capture's overrides. ``back``: the thread was on a provider's model, which it keeps unless told
    otherwise: the config's provider is named, and its model unless another one is given."""
    pick = providers.resolve(model)
    if pick:
        return provider_params(pick, capture, session)
    out: dict[str, Any] = {}
    overrides = await capture_config(client, capture, cwd, session)
    if overrides:
        out["config"] = overrides
    if back:
        cfg = (await client.request("config/read", {"cwd": cwd}, timeout=30)).get("config") or {}
        out["modelProvider"] = cfg.get("model_provider") or "openai"
        model = model or cfg.get("model")
    if model:
        out["model"] = model
    return out


# --------------------------------------------------------------------------
# Live session
# --------------------------------------------------------------------------


class CodexLiveSession(LiveSession):
    def __init__(self, harness: "CodexHarness", spec: LiveSpec, emit: Emit):
        self.harness = harness
        self.client = harness.client
        self.spec = spec
        self.emit = emit
        self.session_id = spec.session_id or ""
        self.state = "starting"
        self.model = spec.model or None
        self.effort = spec.effort or None
        self._config_effort: str | None = None  # the thread's effort reported on start/resume
        self._thread_effort: str | None = None  # the live thread's current reasoningEffort in Codex
        self._told_effort = False  # we pushed an effort to this thread (resetting to Default must send an explicit default)
        self._effort_dirty = False
        self._thread_model: str | None = None  # the model the thread started with
        self._usage: dict[str, Any] = {}  # the last context-window reading (used, max)
        self.mode = spec.permission_mode or "full-access"
        self._mode_dirty = False
        self._full_access_blocked = False  # True only if Codex explicitly rejects/clamps full-access (e.g. requirements.toml)
        self._on: str | None = None  # the model provider of Atrium's the thread was loaded with (None: config.toml's)
        self._told = False  # the thread was told a model (it keeps it for the turns after; going back to the config's is said)
        self.turn_id: str | None = None
        self._turn_started = 0.0
        self._own_turns = 0  # turns Atrium asked for that haven't started yet: any other is one the goal started
        self._goal: dict[str, Any] | None = None  # the thread's goal as last heard (goal_state)
        self._goal_known = False  # heard at all: the first word on it is how things stand, not news
        self._pending: dict[str, asyncio.Future] = {}
        self._pending_tools: dict[str, str] = {}
        self._file_changes: dict[str, Any] = {}
        self._tools: dict[tuple[str, str], ToolSpec] = {(ns, t.name): t for ns, specs in spec.toolsets.items() for t in specs}
        self._closed = False

    # ---- public API --------------------------------------------------------
    async def start(self) -> None:
        spec = self.spec
        params: dict[str, Any] = {"cwd": spec.cwd, "developerInstructions": spec.system_append or None}
        back = False
        if spec.resume and not providers.parse_ref(self.model):  # recorded under a provider of Atrium's, which Codex resumes it on
            back = str((await self.harness._read_thread(self.session_id) or {}).get("modelProvider") or "").startswith(PROVIDER_PREFIX)
        params.update(await model_params(self.client, spec.capture, spec.cwd, self.session_id or None, self.model, back=back))
        self._told = "model" in params
        if self.mode in MODE_POLICY:
            params["approvalPolicy"], params["sandbox"], params["approvalsReviewer"] = MODE_POLICY[self.mode]
        try:
            if spec.resume:
                res = await self.client.request("thread/resume", {"threadId": self.session_id, "excludeTurns": True, **params})
            else:
                res = await self.client.request("thread/start", {**params, "dynamicTools": self._dynamic_tools(), "serviceName": "atrium"})
        except Exception as e:
            self._set_state("error")
            raise RuntimeError(f"Codex could not start the thread: {e}") from e
        thread = res.get("thread") or {}
        self.session_id = thread["id"]
        self.client.add_thread(self.session_id, self._on_event, self._on_request)
        self.harness.live_threads.add(self.session_id)
        if self.mode in MODE_POLICY and not _policy_matches(res, self.mode):
            # Rejoining an already-loaded thread ignores thread/resume's approvalPolicy/sandbox:
            # push the requested mode via thread/settings/update (and fall back to turn/start if needed).
            log.warning("Codex %s for %s returned %s/%s instead of %s; syncing thread settings",
                        "thread/resume" if spec.resume else "thread/start", self.session_id,
                        res.get("approvalPolicy"), res.get("sandbox"), self.mode)
            if spec.resume:
                await self._sync_mode()
            else:
                if self.mode == "full-access":
                    self._full_access_blocked = True
                self._mode_dirty = True
        self._on = _provider_name(self.model)
        model = res.get("model") or thread.get("model") or "?"
        self._thread_model = model if model != "?" else None
        effort = self._config_effort = self._thread_effort = res.get("reasoningEffort") or thread.get("reasoningEffort")
        if self.effort:
            self._told_effort = True
            if self.effort != effort:
                await self._sync_effort()
        shown_effort = self.effort or effort
        mode = next((m["label"] for m in PERMISSION_MODES if m["id"] == self.mode), self.mode)
        self.emit({
            "kind": "system", "id": f"init-{self.session_id}-{int(time.time())}", "subtype": "init",
            "text": f"Connected · Codex · model {model}" + (f" · effort {shown_effort}" if shown_effort else "") + f" · {mode}",
            "model": self.model or (model if model != "?" else ""), "effort": effort, "permission_mode": self.mode,
        })
        if spec.resume:
            await self._read_goal()
        else:
            self._goal_known = True  # a new thread has none
        self._set_state("idle")

    async def send(self, text: str, attachments: list[Attachment] | None = None) -> None:
        attachments = attachments or []
        cmd = SLASH_RE.fullmatch(text.strip())
        name, args = (cmd.group(1), (cmd.group(2) or "").strip()) if cmd else ("", "")
        if name in LOCAL_COMMANDS:
            out = await self._local_command(name, args)
            if out:  # (what /goal changes, the chat says as Codex reports it)
                self.emit({"kind": "command_output", "id": f"cmd-{uuid.uuid4().hex[:12]}", "text": out})
            return
        if name in TURN_COMMANDS:
            await self._turn_command(name, args)
            return
        if name == "persistent":
            prompt = await self._persistent_command(args)
            if prompt is None:
                return
            text = prompt
        if name == "init":
            text = f"{INIT_PROMPT}\n\n{args}" if args else INIT_PROMPT
        files = [a for a in attachments if not a.is_image]
        inp: list[dict[str, Any]] = [{"type": "text", "text": text + attachment_note(files), "text_elements": []}]
        inp += [{"type": "localImage", "path": a.path} for a in attachments if a.is_image]
        inp += await self._skill_inputs(text)
        if self.turn_id and self.state in ("running", "waiting"):
            try:  # mid-turn messages steer the running turn
                await self.client.request("turn/steer", {"threadId": self.session_id, "expectedTurnId": self.turn_id, "input": inp})
                return
            except RpcError as e:
                log.debug("steer failed (%s); starting a new turn", e)
        if _provider_name(self.model) != self._on:
            await self._reload()
        params: dict[str, Any] = {"threadId": self.session_id, "input": inp}
        model = await self._turn_model()
        if model:
            params["model"] = model
        # a turn's effort sticks to the turns after it (including "persistent"), so going back to default must be explicit
        effort = await self._turn_effort(model)
        if effort:
            params["effort"] = effort
            self._thread_effort = effort
            self._effort_dirty = False
            if self.effort is None:
                self._told_effort = False
        # Always assert full-access on turn/start (dangerFullAccess has no config sub-fields to clobber and
        # Codex deduplicates identical policies across turns), preventing policy drift after resume/reconnect.
        if self.mode in MODE_POLICY and (self._mode_dirty or self.mode == "full-access"):
            params.update(_turn_policy(self.mode))
            self._mode_dirty = False
        self._set_state("running")
        self._own_turns += 1
        try:
            res = await self.client.request("turn/start", params)
        except Exception:
            self._own_turns = max(0, self._own_turns - 1)
            self._set_state("idle")
            raise
        self.turn_id = (res.get("turn") or {}).get("id") or self.turn_id
        self._turn_started = time.time()

    async def interrupt(self) -> None:
        if self.turn_id:
            await self.client.request("turn/interrupt", {"threadId": self.session_id, "turnId": self.turn_id})
        await self._pause_goal()  # as Codex's TUI does: stopping the turn stops the goal from starting the next one

    async def set_permission_mode(self, mode: str) -> None:
        self.mode = mode
        self._mode_dirty = True
        if self.session_id:
            await self._sync_mode()
        if self.mode == "full-access" and not self._full_access_blocked:
            self._auto_approve_pending()

    async def _sync_mode(self) -> None:
        """Push ``self.mode`` to the live thread now so future turns (including /goal and /review) take it."""
        policy = _turn_policy(self.mode)
        if not policy or not self.session_id or not self.client.alive:
            self._mode_dirty = True
            return
        self._full_access_blocked = False
        try:
            await self.client.request("thread/settings/update", {"threadId": self.session_id, **policy}, timeout=30)
            self._mode_dirty = False
        except RpcError as e:
            if e.code == -32601 or "unknown" in str(e).lower() or "not found" in str(e).lower():
                self._mode_dirty = True  # older app-server without thread/settings/update: applied on turn/start
                return
            if self.mode == "full-access":
                self._full_access_blocked = True
            log.warning("thread/settings/update failed for %s (mode=%s): %s", self.session_id, self.mode, e)
            self._mode_dirty = True
        except Exception as e:
            log.warning("thread/settings/update failed for %s (mode=%s): %s", self.session_id, self.mode, e)
            self._mode_dirty = True

    def _auto_approve_pending(self) -> None:
        """Unblock already-waiting tool approval cards when Full access is switched on mid-turn (never user questions)."""
        for rid, fut in list(self._pending.items()):
            tool = self._pending_tools.get(rid)
            if not fut.done() and tool in AUTO_APPROVE_TOOLS:
                fut.set_result({"behavior": "allow", **({"remember": True} if tool == "Permissions" else {})})

    async def set_model(self, model: str | None) -> None:
        providers.resolve(model)  # (a provider that is gone says so now)
        self.model = model or None  # applied with the next turn (on another provider, the thread is loaded again first)
        self._effort_dirty = True

    async def set_effort(self, effort: str | None) -> None:
        self.effort = effort or None
        if self.effort:
            self._told_effort = True
        self._effort_dirty = True
        if self.session_id:
            await self._sync_effort()

    async def _effective_model(self, model: str | None = None) -> str | None:
        if model:
            return model
        try:
            pick = providers.resolve(self.model)
        except Exception:
            pick = None
        return (pick.model if pick else self.model) or self._thread_model

    async def _model_entry(self, model: str | None = None) -> dict[str, Any] | None:
        target = await self._effective_model(model)
        if not target or not hasattr(self.harness, "_model_list"):
            return None
        try:
            models = await self.harness._model_list()
        except Exception as e:
            log.debug("model/list lookup failed for %s: %s", target, e)
            return None
        return providers.match_catalog_model(models, target)

    async def _supports_persistent(self, model: str | None = None) -> tuple[bool, str | None]:
        """Whether ``model`` (or the session's active model) supports persistent mode according to Codex's catalog.
        Unknown models outside the catalog are allowed so custom/future models aren't blocked."""
        target = await self._effective_model(model)
        entry = await self._model_entry(target)
        if not entry:
            return True, target
        return PERSISTENT_EFFORT in (entry.get("efforts") or []), entry.get("id") or target

    async def _default_effort(self, model: str | None = None, *, allow_persistent: bool = True) -> str | None:
        """What an unset effort resolves to: config.toml's ``model_reasoning_effort``, else the model's catalog default."""
        try:
            cfg = (await self.client.request("config/read", {"cwd": self.spec.cwd}, timeout=30)).get("config") or {}
        except Exception:
            cfg = {}
        cfg_effort = cfg.get("model_reasoning_effort") or None
        if cfg_effort and (allow_persistent or cfg_effort != PERSISTENT_EFFORT):
            return cfg_effort
        entry = await self._model_entry(model or cfg.get("model"))
        if entry:
            default = entry.get("default_effort")
            if default and (allow_persistent or default != PERSISTENT_EFFORT):
                return default
            if not allow_persistent:
                for cand in entry.get("efforts") or []:
                    if cand != PERSISTENT_EFFORT:
                        return cand
        if self._config_effort and (allow_persistent or self._config_effort != PERSISTENT_EFFORT):
            return self._config_effort
        return None if allow_persistent else "low"

    async def _turn_effort(self, model: str | None = None) -> str | None:
        """The effort to send on ``turn/start`` or ``thread/settings/update``. Codex keeps the last turn's effort
        sticky (and treats null as unchanged), so exiting persistent mode or resetting to Default sends an explicit level."""
        if self.effort:
            if self.effort == PERSISTENT_EFFORT:
                ok, mid = await self._supports_persistent(model)
                if not ok:
                    fallback = await self._default_effort(model, allow_persistent=False)
                    log.warning("Codex model %s does not support persistent effort; using %s instead", mid, fallback)
                    return fallback
            self._told_effort = True
            return self.effort
        if self._told_effort or self._effort_dirty:
            return await self._default_effort(model)
        return self._config_effort

    async def _sync_effort(self) -> None:
        """Push ``self.effort`` to the live thread now so thread/read and future turns reflect it."""
        if not self.session_id or not self.client.alive:
            self._effort_dirty = True
            return
        effort = await self._turn_effort()
        if not effort:
            self._effort_dirty = False
            return
        try:
            await self.client.request("thread/settings/update", {"threadId": self.session_id, "effort": effort}, timeout=30)
            self._thread_effort = effort
            self._effort_dirty = False
            if self.effort is None:
                self._told_effort = False
        except RpcError as e:
            if e.code == -32601 or "unknown" in str(e).lower() or "not found" in str(e).lower():
                self._effort_dirty = True  # older app-server without thread/settings/update: applied on turn/start
                return
            log.warning("thread/settings/update failed for %s (effort=%s): %s", self.session_id, effort, e)
            self._effort_dirty = True
        except Exception as e:
            log.warning("thread/settings/update failed for %s (effort=%s): %s", self.session_id, effort, e)
            self._effort_dirty = True

    async def _persistent_command(self, args: str) -> str | None:
        """``/persistent``: enable persistent mode (or ``off`` to exit, or ``/persistent <prompt>`` to enable and run)."""
        word = args.lower()
        if word == "off":
            active = (self.effort or self._thread_effort or self._config_effort) == PERSISTENT_EFFORT
            if not active:
                self.emit({"kind": "command_output", "id": f"cmd-{uuid.uuid4().hex[:12]}", "text": "Persistent mode is already off."})
                return None
            default = await self._default_effort(allow_persistent=True)
            if default == PERSISTENT_EFFORT:
                fallback = await self._default_effort(allow_persistent=False) or "low"
                await self.set_effort(fallback)
                self.emit({"kind": "settings", "effort": fallback})
                shown = fallback
            else:
                await self.set_effort(None)
                self.emit({"kind": "settings", "effort": ""})
                shown = default or "default"
            self.emit({"kind": "command_output", "id": f"cmd-{uuid.uuid4().hex[:12]}",
                       "text": f"Persistent mode is off (effort: `{shown}`)."})
            return None
        ok, model_id = await self._supports_persistent()
        if not ok:
            self.emit({"kind": "command_output", "id": f"cmd-{uuid.uuid4().hex[:12]}",
                       "text": f"`{model_id}` does not support persistent mode. Switch to a model that does (such as `gpt-6.3-astra`) first."})
            return None
        await self.set_effort(PERSISTENT_EFFORT)
        self.emit({"kind": "settings", "effort": PERSISTENT_EFFORT})
        if not args or word == "on":
            self.emit({"kind": "command_output", "id": f"cmd-{uuid.uuid4().hex[:12]}",
                       "text": "Persistent mode is on (`effort: persistent`). Codex will keep working on your task without waiting for repeated prompts. Use `/persistent off` to turn it off."})
            return None
        return args

    async def _turn_model(self) -> str | None:
        """The model turn/start names: the one picked (a provider's by its own id), else the config's once the thread
        was told another one (it keeps a turn's model for the turns after it)."""
        pick = providers.resolve(self.model)
        model = pick.model if pick else self.model
        if model:
            self._told = True
            return model
        if not self._told:
            return None
        cfg = (await self.client.request("config/read", {"cwd": self.spec.cwd}, timeout=30)).get("config") or {}
        return cfg.get("model") or None

    async def _reload(self) -> None:
        """The thread on another model provider (or back on config.toml's): Codex keeps the provider a thread was loaded
        with, which a resume after unsubscribing replaces."""
        spec = self.spec
        params: dict[str, Any] = {"cwd": spec.cwd, "developerInstructions": spec.system_append or None}
        params.update(await model_params(self.client, spec.capture, spec.cwd, self.session_id, self.model, back=self._on is not None))
        if self.mode in MODE_POLICY:
            params["approvalPolicy"], params["sandbox"], params["approvalsReviewer"] = MODE_POLICY[self.mode]
            self._mode_dirty = False
        await self.client.request("thread/unsubscribe", {"threadId": self.session_id}, timeout=30)
        res = await self.client.request("thread/resume", {"threadId": self.session_id, "excludeTurns": True, **params})
        if self.mode in MODE_POLICY and not _policy_matches(res, self.mode):
            log.warning("Codex reload for %s returned %s/%s instead of %s; syncing thread settings",
                        self.session_id, res.get("approvalPolicy"), res.get("sandbox"), self.mode)
            await self._sync_mode()
        self._on, self._told = _provider_name(self.model), "model" in params
        thread = res.get("thread") or {}
        model = res.get("model") or thread.get("model") or "?"
        self._thread_model = model if model != "?" else None
        res_effort = res.get("reasoningEffort") or thread.get("reasoningEffort")
        self._thread_effort = res_effort
        self._config_effort = res_effort or self._config_effort
        where = f" · {self._on}" if self._on else ""
        self.emit({"kind": "system", "id": f"init-{self.session_id}-{int(time.time())}", "subtype": "init",
                   "text": f"Reconnected · Codex · model {model}{where}", "model": self.model or "", "effort": self.effort, "permission_mode": self.mode})

    def resolve_permission(self, request_id: str, decision: dict[str, Any]) -> bool:
        fut = self._pending.get(request_id)
        if not fut or fut.done():
            return False
        fut.set_result(decision)
        return True

    def is_command(self, text: str) -> bool:
        m = SLASH_RE.fullmatch(text.strip())
        if not m:
            return False
        name, args = m.group(1), (m.group(2) or "").strip()
        if name == "persistent":
            return args.lower() in ("", "on", "off")
        return name in LOCAL_COMMANDS | TURN_COMMANDS  # /init and /persistent <prompt> are prompts

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for fut in self._pending.values():
            if not fut.done():
                fut.set_result({"behavior": "deny", "interrupt": True})
        self.client.remove_thread(self.session_id)
        self.harness.live_threads.discard(self.session_id)
        if self.client.alive and self.session_id:
            if self.turn_id:
                try:
                    await self.client.request("turn/interrupt", {"threadId": self.session_id, "turnId": self.turn_id}, timeout=5)
                except Exception:
                    pass
            await self._pause_goal(timeout=5)  # (else it carries on by itself after the next message, unasked)
            try:
                await self.client.request("thread/unsubscribe", {"threadId": self.session_id}, timeout=5)
            except Exception as e:
                log.warning("thread/unsubscribe failed closing %s: %s", self.session_id, e)
        self._set_state("closed")

    # ---- internals ---------------------------------------------------------
    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.emit({"kind": "state", "state": state})

    async def _turn_command(self, name: str, args: str) -> None:
        """/compact and /review: turns of their own, started by their app-server methods."""
        if self.turn_id and self.state in ("running", "waiting"):
            raise RuntimeError(f"/{name} has to wait until the current turn ends (or stop it)")
        if self._mode_dirty:
            await self._sync_mode()
        self._set_state("running")
        self._own_turns += 1
        try:
            if name == "compact":
                await self.client.request("thread/compact/start", {"threadId": self.session_id})
            else:  # the TUI's review presets, short of a picker: uncommitted changes, or what the arguments ask for
                target = {"type": "custom", "instructions": args} if args else {"type": "uncommittedChanges"}
                res = await self.client.request("review/start", {"threadId": self.session_id, "target": target, "delivery": "inline"})
                self.turn_id = (res.get("turn") or {}).get("id") or self.turn_id
        except Exception:
            self._own_turns = max(0, self._own_turns - 1)
            self._set_state("idle")
            raise
        self._turn_started = time.time()

    async def _local_command(self, name: str, args: str = "") -> str | None:
        """/status, /mcp, /skills and /goal, answered from what Atrium and the app-server know (markdown)."""
        if name == "goal":
            return await self._goal_command(args)
        if name == "status":
            mode = next((m["label"] for m in PERMISSION_MODES if m["id"] == self.mode), self.mode)
            effort = self.effort or self._thread_effort or self._config_effort
            effort_note = " · persistent mode (∞)" if effort == PERSISTENT_EFFORT else (f" · reasoning effort {effort}" if effort else "")
            note = " (restricted by Codex policy)" if self._full_access_blocked else " (from the next turn)" if self._mode_dirty else ""
            lines = [
                f"Model: `{self.model or self._thread_model or 'default'}`{effort_note}",
                f"Permissions: {mode}{note}",
                f"Directory: `{self.spec.cwd}`",
                f"Thread: `{self.session_id}`",
            ]
            used, mx = self._usage.get("used"), self._usage.get("max")
            if used and mx:
                lines.append(f"Context window: {round(100 * used / mx)}% used ({_tokens(used)} / {_tokens(mx)} tokens)")
            if self._goal:
                lines.append(f"Goal: {GOAL_WORD.get(self._goal['status'], self._goal['status'])} · {goal_usage(self._goal)}")
            return "\n".join(f"- {x}" for x in lines)
        if name == "mcp":
            servers: list[dict[str, Any]] = []
            cursor = None
            for _ in range(10):
                res = await self.client.request("mcpServerStatus/list", {"threadId": self.session_id, "detail": "toolsAndAuthOnly", "cursor": cursor}, timeout=60)
                servers += res.get("data") or []
                cursor = res.get("nextCursor")
                if not cursor:
                    break
            if not servers:
                return "No MCP servers are configured. Add them under `[mcp_servers.<name>]` in `~/.codex/config.toml`."
            out = []
            for sv in servers:
                tools = sorted(sv.get("tools") or {})
                line = f"- **{sv.get('name')}** · {sv.get('runtimeStatus') or 'not started'}"
                line += f" · {len(tools)} tool{'s' if len(tools) != 1 else ''}" + (f": {', '.join(f'`{t}`' for t in tools)}" if tools else "")
                if sv.get("toolsError"):
                    line += f" · error: {sv['toolsError']}"
                out.append(line)
            return "\n".join(out)
        skills = await self.harness.skills(self.spec.cwd)
        if not skills:
            return "No skills found. Codex looks for `SKILL.md` files in `~/.codex/skills`, `~/.agents/skills` and the repository's `.agents/skills`."
        rows = [f"- **${sk['name']}** — {_skill_summary(sk)}" + (f" ({sk['scope']})" if sk.get("scope") else "") for sk in skills]
        return "Mention a skill with `$name` in a message to use it.\n\n" + "\n".join(rows)

    # ---- the thread's goal ---------------------------------------------------
    async def _goal_command(self, args: str) -> str | None:
        """/goal: what it is; /goal <objective> sets one (in place of any other, as the TUI's "replace" does); pause,
        resume, clear. What changes shows as Codex reports it (``_on_goal``): only a refusal is answered here."""
        word = args.lower()
        try:
            if not args:
                await self._read_goal()
                return goal_summary(self._goal)
            if word == "clear":
                res = await self.client.request("thread/goal/clear", {"threadId": self.session_id}, timeout=30)
                return None if res.get("cleared") else f"There was no goal to clear. {GOAL_HELP}"
            if word in ("pause", "resume"):
                await self._read_goal()
                if not self._goal:
                    return f"No goal is set. {GOAL_HELP}"
                if word == "resume" and self._goal["status"] in ("complete", "budget_limited"):
                    return "That goal is over: " + ("achieved." if self._goal["status"] == "complete" else "its token budget is used up.") + " `/goal <objective>` sets a new one."
                await self._set_goal(status="paused" if word == "pause" else "active")
                return None
            await self._read_goal()
            if self._goal:  # replaced: the earlier goal's own line says what it was
                await self.client.request("thread/goal/clear", {"threadId": self.session_id}, timeout=30)
            await self._set_goal(objective=args, status="active")
        except RpcError as e:
            return f"Codex refused: {e}"
        return None

    async def _set_goal(self, timeout: float = 30, **changes: Any) -> None:
        await self.client.request("thread/goal/set", {"threadId": self.session_id, **changes}, timeout=timeout)

    async def _read_goal(self) -> None:
        """Catch up with the thread's goal (on resume, Codex also announces it, possibly before this session listens)."""
        try:
            goal = await read_goal(self.client, self.session_id)
        except Exception as e:  # goals switched off, or an app-server that doesn't know them
            log.debug("thread/goal/get %s failed: %s", self.session_id, e)
            return
        self._on_goal(goal)

    async def _pause_goal(self, timeout: float = 30) -> None:
        """Pause the goal if it is being pursued (no turn of its own after this)."""
        if (self._goal or {}).get("status") == "active":
            try:
                await self._set_goal(timeout, status="paused")
            except Exception as e:
                log.warning("couldn't pause the goal of %s: %s", self.session_id, e)

    def _on_goal(self, goal: dict[str, Any] | None) -> None:
        """The thread's goal as Codex reports it now: the chat's ``goal`` item, and a line if this is news."""
        prev, known = self._goal, self._goal_known
        self._goal, self._goal_known = goal, True
        if known and prev != goal:
            line = goal_line(prev, goal, f"goal-{uuid.uuid4().hex[:10]}")
            if line:
                self.emit(line)
        if not known or prev != goal:
            self.emit({"kind": "goal", "id": "goal", "goal": goal})

    async def _skill_inputs(self, text: str) -> list[dict[str, Any]]:
        """The skills a message mentions ("$name"), as the input items Codex loads them from."""
        names = set(SKILL_RE.findall(text))
        if not names:
            return []
        try:
            skills = await self.harness.skills(self.spec.cwd)
        except Exception as e:
            log.debug("skills/list failed: %s", e)
            return []
        return [{"type": "skill", "name": sk["name"], "path": sk["path"]} for sk in skills if sk.get("name") in names and sk.get("path")]

    def _dynamic_tools(self) -> list[dict[str, Any]]:
        out = []
        for ns, specs in self.spec.toolsets.items():
            out.append({
                "type": "namespace",
                "name": NS_ALIAS.get(ns, ns),
                "description": {"board": "Atrium's shared project board", "web": "Web search (Serper or Keenable) and page fetch (Jina Reader)",
                                "graph": "Atrium's commit-graph view", "review": "Atrium's code review: findings and drafts for the human"}.get(ns, ns),
                "tools": [{"type": "function", "name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in specs],
            })
        return out

    def _on_event(self, method: str, params: dict[str, Any]) -> None:
        if self._closed:
            return
        if method == "turn/started":
            turn = params.get("turn") or {}
            if self._own_turns:
                self._own_turns -= 1
            elif (self._goal or {}).get("status") == "active" and turn.get("id"):  # Codex carries on toward the goal
                self.emit(goal_turn_line(turn["id"]))
            self.turn_id = turn.get("id") or self.turn_id
            self._turn_started = self._turn_started or time.time()
            self._set_state("waiting" if self._pending else "running")
        elif method == "thread/goal/updated":
            self._on_goal(goal_state(params.get("goal")))
        elif method == "thread/goal/cleared":
            self._on_goal(None)
        elif method == "thread/settings/updated":
            ts = params.get("threadSettings") or {}
            if "effort" in ts:
                self._thread_effort = ts.get("effort")
            if self.mode == "full-access" and ts:
                self._full_access_blocked = not _policy_matches(ts, "full-access")
        elif method == "item/agentMessage/delta":
            self.emit({"kind": "delta", "text": params.get("delta") or ""})
        elif method == "item/started":
            item = params.get("item") or {}
            if item.get("type") == "fileChange":
                self._file_changes[item.get("id")] = item.get("changes")
            tool = tool_item(item)
            if tool:
                self.emit(tool)
        elif method == "item/completed":
            item = params.get("item") or {}
            if item.get("type") == "userMessage":
                return  # Atrium emitted the user item when it was sent
            for it in message_items(item) + subagent_items(item):
                self.emit(it)
            task = subagent_task(item)
            if task:
                self.emit(task)
            tool = tool_item(item)
            if tool:
                self.emit(tool)  # upsert: inputs such as the web query are final only now
                res = result_item(item, completed=True)
                if res:
                    self.emit(res)
        elif method == "turn/plan/updated":
            for it in plan_items(params.get("turnId") or "turn", params.get("plan") or []):
                self.emit(it)
        elif method == "thread/tokenUsage/updated":
            u = params.get("tokenUsage") or {}
            self._usage = {"used": (u.get("last") or {}).get("totalTokens"), "max": u.get("modelContextWindow")}
            self.emit({"kind": "usage", "id": "usage", **self._usage})
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            st = turn.get("status")
            err = turn.get("error") or {}
            dur = turn.get("durationMs") or (int((time.time() - self._turn_started) * 1000) if self._turn_started else None)
            self.emit({
                "kind": "result", "id": f"result-{turn.get('id') or uuid.uuid4().hex[:8]}", "subtype": st or "completed",
                "is_error": st == "failed", "duration_ms": dur, "cost_usd": None, "turns": None,
                "text": err.get("message") if st == "failed" else None, "terminal_reason": st,
                # Codex starts the next turn itself (said before the turn ends, so this is up to date)
                "goal_active": st == "completed" and (self._goal or {}).get("status") == "active",
            })
            self.turn_id = None
            self._turn_started = 0.0
            self._set_state("waiting" if self._pending else "idle")
        elif method == "error":
            if not params.get("willRetry"):
                err = params.get("error") or {}
                self.emit({"kind": "error", "id": f"err-{uuid.uuid4().hex[:8]}", "text": err.get("message") or json.dumps(err)[:500]})
        elif method == "model/rerouted":
            self.emit({"kind": "system", "id": f"reroute-{uuid.uuid4().hex[:8]}", "subtype": "model", "text": f"Model rerouted: {short(params, 200)}"})
        elif method == "atrium/disconnected":
            why = params.get("reason") or "Codex app-server exited." + (f" {self.client.stderr_tail[-1]}" if self.client.stderr_tail else "")
            self.emit({"kind": "error", "id": f"err-{uuid.uuid4().hex[:8]}", "text": why})
            self.harness.live_threads.discard(self.session_id)
            self._set_state("error")

    async def _on_request(self, method: str, params: dict[str, Any]) -> Any:
        if method == "item/tool/call":
            return await self._call_tool(params)
        auto = self.mode == "full-access" and not self._full_access_blocked
        if method == "item/commandExecution/requestApproval":
            if auto:
                return {"decision": "accept"}
            d = await self._ask(params, "Bash", {"command": unwrap_command(params.get("command")), "cwd": params.get("cwd")})
            return {"decision": self._decision(d)}
        if method == "item/fileChange/requestApproval":
            if auto:
                return {"decision": "accept"}
            changes = _changes(self._file_changes.get(params.get("itemId")))
            d = await self._ask(params, "Patch", {"changes": changes}, blocked_path=params.get("grantRoot"))
            return {"decision": self._decision(d)}
        if method == "item/permissions/requestApproval":
            if auto:
                return {"permissions": params.get("permissions") or {}, "scope": "session"}
            d = await self._ask(params, "Permissions", params.get("permissions") or {})
            if d.get("behavior") == "allow":
                return {"permissions": params.get("permissions") or {}, "scope": "session" if d.get("remember") else "turn"}
            return {"permissions": {}}
        if method == "item/tool/requestUserInput":
            qs = params.get("questions") or []
            ask = [{"question": q.get("question"), "header": q.get("header"), "options": q.get("options") or [], "multiSelect": False} for q in qs]
            d = await self._ask(params, "AskUserQuestion", {"questions": ask}, can_remember=False)
            answers = d.get("answers") or {}
            return {"answers": {q.get("id"): {"answers": [answers[q.get("question")]] if answers.get(q.get("question")) else []} for q in qs}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}
        raise RuntimeError(f"Atrium does not handle {method}")

    async def _ask(self, params: dict[str, Any], tool: str, inp: dict[str, Any], *, blocked_path: str | None = None, can_remember: bool = True) -> dict[str, Any]:
        rid = params.get("itemId") or f"perm-{uuid.uuid4().hex[:10]}"
        while rid in self._pending:
            rid = f"{rid}+"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._pending_tools[rid] = tool
        self.emit({"kind": "permission", "id": rid, "tool": tool, "input": inp, "reason": params.get("reason"),
                   "blocked_path": blocked_path, "can_remember": can_remember})
        self._set_state("waiting")
        try:
            decision = await fut
        finally:
            self._pending.pop(rid, None)
            self._pending_tools.pop(rid, None)
        self.emit({"kind": "permission_resolved", "id": rid, "decision": decision.get("behavior", "deny")})
        if self.state == "waiting" and not self._pending:
            self._set_state("running" if self.turn_id else "idle")
        if decision.get("behavior") != "allow" and decision.get("message") and not decision.get("interrupt"):
            asyncio.create_task(self._steer_text(decision["message"]))
        return decision

    @staticmethod
    def _decision(d: dict[str, Any]) -> str:
        if d.get("behavior") == "allow":
            return "acceptForSession" if d.get("remember") else "accept"
        return "cancel" if d.get("interrupt") else "decline"

    async def _steer_text(self, text: str) -> None:
        await asyncio.sleep(0.2)
        if self.turn_id:
            try:
                await self.client.request("turn/steer", {"threadId": self.session_id, "expectedTurnId": self.turn_id,
                                                         "input": [{"type": "text", "text": text, "text_elements": []}]})
            except Exception as e:
                log.debug("steer after decline failed: %s", e)

    async def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        ns, name = params.get("namespace") or "", params.get("tool") or ""
        ns = NS_UNALIAS.get(ns, ns)
        spec = self._tools.get((ns, name)) or next((t for (n, tn), t in self._tools.items() if tn == name and not ns), None)
        if spec is None:
            return {"contentItems": [{"type": "inputText", "text": f"Unknown tool {ns}.{name}"}], "success": False}
        try:
            out = await spec.handler(params.get("arguments") or {})
        except Exception as e:  # report to the model instead of failing the turn
            return {"contentItems": [{"type": "inputText", "text": f"Error: {e}"}], "success": False}
        if isinstance(out, dict):
            return {"contentItems": [{"type": "inputText", "text": out.get("text", "")}], "success": not out.get("is_error")}
        return {"contentItems": [{"type": "inputText", "text": str(out)}], "success": True}


# --------------------------------------------------------------------------
# Harness
# --------------------------------------------------------------------------


class CodexHarness(Harness):
    id = "codex"
    label = "Codex"
    permission_modes = PERMISSION_MODES
    git_agent_mode = "read-only"
    review_agent_mode = "read-only"
    models = [{"id": "", "label": "Default"}]
    efforts = DEFAULT_EFFORTS
    can_edit = True

    def __init__(self) -> None:
        self._client: AppServerClient | None = None
        self.live_threads: set[str] = set()
        self._paths: dict[str, str] = {}
        self._rollout_cache: dict[str, tuple[str, list[Path]]] = {}  # thread -> (its newest rollout, all of them)
        self._cwd_cache: dict[str, str | None] = {}
        self._models: tuple[float, list[dict[str, Any]]] | None = None
        self._config_provider: tuple[float, str] | None = None  # (when, config.toml's model_provider)
        self._list_warned = False
        self._scanned: dict[str, list[dict[str, Any]] | None] = {}  # project -> the threads only a scan of every rollout found (None: scanning)
        self._scan_lock = asyncio.Lock()
        self._spawns_cache: dict[str, _SpawnScan] = {}  # rollout -> what's read of it
        self._spawns_lock = threading.Lock()
        self._thread_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}  # thread/read, briefly
        self._compaction_cache: dict[str, _CompactionScan] = {}  # rollout path -> what's read of it
        self._compaction_lock = threading.Lock()
        self._skills_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}  # cwd -> (when, skills/list)
        self._cli_versions: dict[tuple[str, int, int], str | None] = {}  # (path, mtime, size) -> `codex --version`

    @property
    def client(self) -> AppServerClient:
        binary = config.get("harnesses.codex.binary") or ""
        if self._client is None or (self._client.binary != binary and not self._client.alive):
            self._client = AppServerClient(binary)
        return self._client

    def available(self) -> tuple[bool, str | None]:
        if not config.get("harnesses.codex.enabled", True):
            return False, "Disabled in Atrium settings (harnesses.codex.enabled)."
        if not self.client.resolve_binary():
            return False, self.client.not_found()
        return True, None

    async def shutdown(self) -> None:
        if self._client:
            await self._client.close()

    # ---- settings ----------------------------------------------------------
    def config_files(self, project_dir: str | None) -> list[Any]:
        from ..configfiles import ConfigFile

        files = [
            ConfigFile(
                id="codex-user", label="Codex", path=str(codex_home() / "config.toml"), language="toml", scope="user", harness=self.id,
                hint="Model, provider, approval/sandbox defaults, MCP servers, profiles… Applies to Codex sessions started afterwards.",
            )
        ]
        if project_dir:
            files.append(ConfigFile(
                id="codex-project", label="Codex · project", path=os.path.join(project_dir, ".codex", "config.toml"), language="toml",
                scope="project", harness=self.id, hint="Project overrides (read when the project is trusted in ~/.codex/config.toml).",
            ))
        return files

    def on_config_saved(self, file_id: str) -> None:
        self._models = None
        self._config_provider = None
        self._skills_cache.clear()
        if self._client and self._client.alive and not self.live_threads:
            asyncio.get_running_loop().create_task(self._client.close())  # restarted with the new config on next use

    async def catalog(self) -> dict[str, Any]:
        d = self.describe()
        if d["available"]:
            try:
                d["models"] = await self._model_list()
                # what a thread gets when Atrium doesn't pick: config.toml, else the default model and its effort
                cfg = (await self.client.request("config/read", {}, timeout=30)).get("config") or {}
                model = cfg.get("model") or d["models"][0].get("resolves_to")
                entry = providers.match_catalog_model(d["models"][1:], model) or {}
                d["config_model"], d["config_effort"] = model, cfg.get("model_reasoning_effort") or entry.get("default_effort")
            except Exception as e:
                d["catalog_error"] = str(e)
        d["cli"] = await self._cli()
        return d

    async def _cli(self) -> dict[str, Any]:
        """Which Codex CLI runs the threads: the app-server's, else the one it would start; its version, and
        whether it is the bundled one."""
        c = self.client
        path = c.path if c.alive else c.resolve_binary()
        version = None
        if path:
            try:
                st = os.stat(path)
                key = (path, st.st_mtime_ns, st.st_size)
                if key not in self._cli_versions:
                    self._cli_versions[key] = None  # asked once per binary, even when that fails
                    out = await asyncio.to_thread(subprocess.run, [path, "--version"], capture_output=True, text=True, errors="replace", timeout=10)
                    self._cli_versions[key] = (out.stdout.split() or [None])[-1]  # "codex-cli 0.177.4"
                version = self._cli_versions[key]
            except (OSError, subprocess.SubprocessError):
                pass
        bundled = bundled_codex()
        return {"path": path, "version": version, "bundled": bool(path and bundled and path == bundled[0])}

    async def skills(self, cwd: str) -> list[dict[str, Any]]:
        """The enabled skills a thread in ``cwd`` can use (``skills/list``), briefly cached."""
        hit = self._skills_cache.get(cwd)
        if hit and time.time() - hit[0] < SKILLS_TTL:
            return hit[1]
        res = await self.client.request("skills/list", {"cwds": [cwd]}, timeout=30)
        skills = [sk for e in res.get("data") or [] for sk in e.get("skills") or [] if sk.get("enabled", True)]
        self._skills_cache[cwd] = (time.time(), skills)
        return skills

    async def slash_commands(self, cwd: str, live: LiveSession | None = None) -> list[SlashCommand]:
        skills: list[dict[str, Any]] = []
        if self.available()[0]:
            try:
                skills = await self.skills(cwd)
            except Exception as e:
                log.debug("skills/list failed: %s", e)
        return COMMANDS + [SlashCommand(sk["name"], _skill_summary(sk), source="skill", prefix="$") for sk in skills if sk.get("name")]

    async def _model_list(self) -> list[dict[str, Any]]:
        if self._models and time.time() - self._models[0] < 600:
            return self._models[1]
        res = await self.client.request("model/list", {"limit": 100}, timeout=30)
        models: list[dict[str, Any]] = []
        default = None
        for m in res.get("data") or []:
            if m.get("hidden"):
                continue
            entry = {
                "id": m.get("model") or m.get("id"),
                "label": m.get("displayName") or m.get("model") or m.get("id"),
                "description": m.get("description"),
                "efforts": [e.get("reasoningEffort") for e in m.get("supportedReasoningEfforts") or [] if e.get("reasoningEffort")],
                "default_effort": m.get("defaultReasoningEffort"),
            }
            if m.get("isDefault"):
                default = entry
            models.append(entry)
        head = {"id": "", "label": f"Default ({default['label']})" if default else "Default", "resolves_to": (default or {}).get("id"),
                "efforts": (default or {}).get("efforts") or DEFAULT_EFFORTS, "default_effort": (default or {}).get("default_effort")}
        self._models = (time.time(), [head] + models)
        return self._models[1]

    # ---- discovery ---------------------------------------------------------
    async def _list_threads(self, cwds: list[str], scan: bool = False) -> list[dict[str, Any]]:
        """Every page of thread/list for ``cwds``, from Codex's SQLite index (milliseconds). ``scan``: Codex reads the
        start of every rollout under ~/.codex/sessions instead, seconds where there are thousands, and finds those the
        index doesn't list: an older Codex's threads (no preview there), rollouts another program put there. Raises if
        thread/list fails."""
        threads: list[dict[str, Any]] = []
        cursor = None
        mine = await self._listed_provider()
        for _ in range(10):
            params: dict[str, Any] = {"cwd": cwds, "sourceKinds": SOURCE_KINDS, "limit": 100, "useStateDbOnly": not scan, "modelProviders": []}
            if cursor:
                params["cursor"] = cursor
            res = await self.client.request("thread/list", params, timeout=120 if scan else 30)
            threads += [t for t in res.get("data") or [] if mine(t)]
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return threads

    async def _listed_provider(self) -> Callable[[dict[str, Any]], bool]:
        """Which threads Atrium lists, by their model provider: config.toml's (what thread/list gives when not told), and
        those of Atrium's model providers (providers.py), which config.toml doesn't name."""
        if self._config_provider is None or time.time() - self._config_provider[0] > 60:
            cfg = (await self.client.request("config/read", {}, timeout=30)).get("config") or {}
            self._config_provider = (time.time(), cfg.get("model_provider") or "openai")
        default = self._config_provider[1]
        return lambda t: t.get("modelProvider") == default or str(t.get("modelProvider") or "").startswith(PROVIDER_PREFIX)

    async def _scan_rollouts(self, project_dir: str, cwds: list[str]) -> None:
        try:
            async with self._scan_lock:  # one at a time: each reads every rollout
                found = await self._list_threads(cwds, scan=True)
            listed = {t["id"] for t in await self._list_threads(cwds)}
        except Exception as e:
            log.warning("codex: reading every rollout for %s failed (again in a minute): %s", project_dir, e)
            await asyncio.sleep(60)
            self._scanned.pop(project_dir, None)  # the next listing starts another
            return
        self._scanned[project_dir] = [t for t in found if t["id"] not in listed]
        if self._scanned[project_dir] and self.on_listing_changed:  # the listings since lacked them
            self.on_listing_changed(project_dir)

    def listing_incomplete(self, project_dir: str) -> bool:
        return self.available()[0] and self._scanned.get(project_dir) is None

    async def list_sessions(self, project_dir: str, roots: list[str]) -> list[SessionSummary]:
        if not self.available()[0]:
            return []
        cwds = _thread_cwds(roots)
        if project_dir not in self._scanned:  # what only a scan finds was written before Atrium started: one scan, in the background
            self._scanned[project_dir] = None
            asyncio.get_running_loop().create_task(self._scan_rollouts(project_dir, cwds))
        try:
            threads = await self._list_threads(cwds)
        except Exception as e:
            if not self._list_warned:
                log.warning("codex thread/list failed: %s", e)
                self._list_warned = True
            threads = []
        listed = {t["id"] for t in threads}
        threads += [t for t in self._scanned.get(project_dir) or [] if t["id"] not in listed and _on_disk(t)]  # (not deleted since)
        # thread/revert (an edit) carries a thread on in a new rollout: the index gives the thread as made then, a scan
        # lists each rollout. One row, the newest's, made when its id was (the first rollout's time)
        by_id: dict[str, dict[str, Any]] = {}
        for t in sorted(threads, key=lambda t: t.get("updatedAt") or 0):
            created = [x for x in (t.get("createdAt"), by_id.get(t["id"], {}).get("createdAt"), _id_time(t["id"])) if x]
            by_id[t["id"]] = {**t, "createdAt": min(created) if created else None}
        return [self._summary(t) for t in by_id.values()]

    async def has_sessions(self, directory: str) -> bool | None:
        # list_sessions gives [] when thread/list fails: that's "can't tell", not "none"
        if not self.available()[0]:
            return False  # none that Atrium would list
        params = {"cwd": _thread_cwds([directory]), "sourceKinds": SOURCE_KINDS, "limit": 20, "useStateDbOnly": True, "modelProviders": []}
        try:
            mine = await self._listed_provider()
            res = await self.client.request("thread/list", params, timeout=30)
        except Exception:
            return None
        # asked of a chat as it is left (the page waits for the answer): a folder Atrium made, where an older Codex's
        # threads can't be. So the index, and what a listing's scan found there, not seconds of reading every rollout
        return any(mine(t) for t in res.get("data") or []) or bool(self._scanned.get(directory))

    async def list_subagents(self, sessions: list[SessionSummary], roots: list[str]) -> dict[str, list[SubagentSummary]]:
        # thread/list doesn't return sub-agent threads: follow each thread's own spawn events instead
        mine = [s for s in sessions if s.harness == self.id]
        if not mine or not self.available()[0]:
            return {}
        out: dict[str, list[SubagentSummary]] = {}
        for s in mine:
            path = s.transcript or str(self.transcript_path(s.id, s.cwd or "") or "")
            subs = await self._subagents_of(path, 1, set())
            if subs:
                out[s.id] = subs
        return out

    async def _subagents_of(self, rollout: str | None, depth: int, seen: set[str]) -> list[SubagentSummary]:
        """The sub-agents a thread spawned, then theirs (nested ones are listed under the top-level session)."""
        out: list[SubagentSummary] = []
        for aid, spawn_id in await asyncio.to_thread(self._spawns, rollout) if rollout else []:
            if aid in seen or len(seen) >= 200:
                continue
            seen.add(aid)
            t = await self._read_thread(aid)
            if not t:
                continue
            out.append(_subagent_summary(t, depth, spawn_id))
            if depth < 16:
                out += await self._subagents_of(t.get("path"), depth + 1, seen)
        return out

    def _spawns(self, path: str) -> list[tuple[str, str]]:
        """(sub-agent thread, spawning call) for each sub-agent a rollout started, in order: read on from where the last
        listing stopped (a running thread's rollout grows between any two)."""
        with self._spawns_lock:
            scan = tail_scan(self._spawns_cache, Path(path), _SpawnScan)
            return list(scan.found) if scan else []

    async def _read_thread(self, thread_id: str) -> dict[str, Any] | None:
        hit = self._thread_cache.get(thread_id)
        if hit and time.time() - hit[0] < 2:
            return hit[1]
        try:
            t = (await self.client.request("thread/read", {"threadId": thread_id}, timeout=15)).get("thread")
        except Exception as e:
            log.debug("codex thread/read %s failed: %s", thread_id, e)
            t = None
        if t and t.get("path"):
            self._paths[thread_id] = t["path"]
        self._thread_cache[thread_id] = (time.time(), t)
        return t

    async def load_subagent_history(self, session_id: str, agent_id: str, cwd: str) -> list[Item]:
        return await self._thread_items(agent_id)  # a sub-agent is a thread of its own, shown whole

    # ---- compactions: "compacted" rollout entries, each followed by its contextCompaction item
    async def list_compactions(self, sessions: list[SessionSummary]) -> dict[str, list[Compaction]]:
        def scan() -> dict[str, list[Compaction]]:
            found = {s.id: self._compactions(Path(s.transcript)) for s in sessions if s.harness == self.id and s.transcript}
            return {sid: cs for sid, cs in found.items() if cs}

        return await asyncio.to_thread(scan)

    def _compactions(self, path: Path) -> list[Compaction]:
        return self._scan(path)[0]

    def _scan(self, path: Path) -> tuple[list[Compaction], set[str], list[tuple[str | None, dict[str, Any]]]]:
        """What the rollout says the thread/turns API doesn't: its compactions, the turns its goal started, and what
        became of the goal."""
        with self._compaction_lock:
            scan = tail_scan(self._compaction_cache, path, _CompactionScan)
            return (scan.compactions(), set(scan.goal_turns), list(scan.goal_said)) if scan else ([], set(), [])

    def _rollout_facts(self, path: Path) -> tuple[list[Compaction], list[str], set[str], list[tuple[str | None, dict[str, Any]]]]:
        listed, goal_turns, goal_said = self._scan(path)
        return listed, _compaction_summaries(path) if listed else [], goal_turns, goal_said

    async def _parts(self, session_id: str, cwd: str) -> tuple[list[Item], list[int]]:
        """A thread's whole conversation and where its compactions are in it: each with its id as listed
        (``compaction``), and followed by its summary when the rollout has it. What became of the thread's goal,
        and the turns it started, get a line each."""
        turns = await self._turns(session_id)
        path = self.transcript_path(session_id, cwd)
        listed, summaries, goal_turns, goal_said = await asyncio.to_thread(self._rollout_facts, path) if path else ([], [], set(), [])
        items = _turns_items(turns, goal_turns, goal_said)
        count = sum(1 for it in items if _is_compact(it))
        out: list[Item] = []
        marks: list[int] = []
        for it in items:
            out.append(it)
            if not _is_compact(it):
                continue
            n = len(marks)
            marks.append(len(out) - 1)
            if len(listed) == count:  # by position: an older rollout's compactions have no item ids
                it["compaction"] = listed[n].id
            if len(summaries) == count and summaries[n]:  # a remote compaction leaves nothing readable
                out.append({"kind": "system", "id": f"{it['id']}:summary", "subtype": "compact_summary", "text": "Summary of the earlier conversation", "detail": summaries[n]})
        return out, marks

    async def load_compacted_history(self, session_id: str, compaction_id: str, cwd: str) -> list[Item]:
        items, marks = await self._parts(session_id, cwd)
        at = next((n for n, i in enumerate(marks) if items[i].get("compaction") == compaction_id), None)
        if at is None:
            raise FileNotFoundError(f"no compaction {compaction_id} in session {session_id}")
        return items[marks[at - 1] if at else 0 : marks[at]]

    def _summary(self, t: dict[str, Any]) -> SessionSummary:
        if t.get("path"):
            self._paths[t["id"]] = t["path"]
        preview = t.get("preview") or ""
        return SessionSummary(
            id=t["id"],
            harness=self.id,
            title=t.get("name") or short(preview, 80) or "Untitled",
            updated_at=float(t.get("updatedAt") or t.get("createdAt") or 0),
            created_at=float(t["createdAt"]) if t.get("createdAt") else None,
            first_prompt=preview,
            cwd=t.get("cwd"),
            git_branch=(t.get("gitInfo") or {}).get("branch"),
            transcript=t.get("path"),
        )

    def transcript_path(self, session_id: str, cwd: str) -> Path | None:
        known = self._paths.get(session_id)
        if known and os.path.exists(known):
            return Path(known)
        found = _rollouts(session_id)
        if found:
            self._paths[session_id] = str(found[-1])
            return found[-1]
        return None

    def _rollouts(self, session_id: str) -> list[Path]:
        """``_rollouts``, looked for again only once the thread's newest rollout (as listed) changed."""
        newest = self._paths.get(session_id)
        hit = self._rollout_cache.get(session_id)
        if newest and hit and hit[0] == newest:
            return hit[1]
        found = _rollouts(session_id)
        if found:
            self._rollout_cache[session_id] = (str(found[-1]), found)
        return found

    def watch_roots(self) -> list[Path]:
        p = codex_home() / "sessions"
        return [p] if p.is_dir() else []

    def transcript_cwd(self, path: str) -> str | None:
        if not path.endswith(".jsonl"):
            return None
        if path in self._cwd_cache:
            return self._cwd_cache[path]
        cwd = None
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                head = json.loads(f.readline() or "{}")
            cwd = (head.get("payload") or {}).get("cwd") if head.get("type") == "session_meta" else None
        except (OSError, json.JSONDecodeError):
            return None  # not written yet; retry next time
        self._cwd_cache[path] = cwd
        return cwd

    async def delete_session(self, session_id: str, cwd: str) -> None:
        # a fork reads the start of its history from this thread's rollout; Codex knows its own forks, not those Atrium
        # wrote (a fork in the middle of a turn, see fork_session)
        if await asyncio.to_thread(_history_readers, session_id):
            raise ValueError(FORKS_READ_IT)
        try:
            await self.client.request("thread/delete", {"threadId": session_id}, timeout=30)
        except RpcError as e:
            if "forked history" in str(e):
                raise ValueError(FORKS_READ_IT) from e
            raise
        self._paths.pop(session_id, None)

    async def rename_session(self, session_id: str, title: str, cwd: str) -> None:
        try:
            await self.client.request("thread/name/set", {"threadId": session_id, "name": title}, timeout=15)
        except Exception as e:
            log.debug("thread/name/set(%s) failed: %s", session_id, e)

    # ---- forks -------------------------------------------------------------
    async def fork_point(self, session_id: str, cwd: str, anchor: str | None, user_index: int | None, *, after: bool = False) -> ForkPoint:
        turns = await self._turns(session_id)
        at = _turn_of(turns, anchor) if anchor else None
        if at is None and user_index and not after:
            reviews = review_prompts(turns)  # shown as commands, which don't count
            starts = [i for i, t in enumerate(turns) if i not in reviews and any(it.get("type") == "userMessage" for it in t.get("items") or [])]
            if user_index < len(starts):
                at = starts[user_index] - 1
        if at is None and after and turns and turns[-1].get("status") == "inProgress":  # its items are listed once done
            raise ValueError("That step is still running: wait for its tools to finish, or fork from an earlier one")
        if at is None or at < 0:
            raise ValueError("Couldn't find that point of the conversation in the thread")
        if after and anchor:
            point = await asyncio.to_thread(self._step_point, session_id, turns[at], anchor)
            if point:
                point.cut = turns[at - 1].get("id") if at else None
                return point  # cut in the middle of the turn; else the step ends it: the turn is kept whole
        if turns[at].get("status") == "inProgress":
            raise ValueError("That turn is still running")
        nxt = turns[at + 1] if at + 1 < len(turns) else None
        return ForkPoint(cut=turns[at].get("id"), cut_ts=_epoch(turns[at].get("completedAt")), next_ts=_epoch((nxt or {}).get("startedAt")))

    def _step_point(self, session_id: str, turn: dict[str, Any], anchor: str) -> ForkPoint | None:
        """Where "fork after ``anchor``" cuts ``turn``: after the model response holding it and what its tool
        calls returned. None if that ends the turn. ``part``: the turn's rollout lines up to there."""
        lines = self._turn_lines(session_id, turn["id"])
        if lines is None:
            raise ValueError("This Codex conversation can only be forked between turns (its history has no item records)")
        found = _step_end(lines, anchor)
        if found is None:
            raise ValueError("That step is still running: wait for its tools to finish, or fork from an earlier one")
        end, called = found
        if end < 0:  # one of the turn's own items (its plan, its end): after the turn
            return None
        rest = lines[end + 1:]
        # a step that called tools doesn't end its turn, whether what came next is recorded yet or not (it may still run)
        if not called and not any(d.get("type") == "response_item" or (d.get("payload") or {}).get("type") == "item_completed" for d in rest):
            return None
        return ForkPoint(cut_ts=iso_to_epoch(lines[end].get("timestamp")), next_ts=iso_to_epoch(rest[0].get("timestamp")) if rest else None,
                         turn_ts=_epoch(turn.get("startedAt")), part={"turn": turn["id"], "lines": lines[: end + 1]})

    def _turn_lines(self, session_id: str, turn_id: str, seen: frozenset[str] = frozenset()) -> list[dict[str, Any]] | None:
        """A turn's rollout lines (parsed), from its start: in the thread's rollouts, else in those of the thread
        it was forked from (which hold the turns a fork inherited). None if it isn't found or the rollout has no
        item records (a thread from before Codex kept them)."""
        files = self._rollouts(session_id)
        for path in reversed(files):
            out: list[dict[str, Any]] | None = None
            for d in _rollout_lines(path):
                p = d.get("payload") or {}
                if out is None:
                    if d.get("type") == "event_msg" and p.get("type") == "task_started" and p.get("turn_id") == turn_id:
                        out = [d]
                    continue
                if d.get("type") == "event_msg" and p.get("type") in ("task_complete", "turn_aborted", "task_started"):
                    break  # its end, or the next turn's start
                out.append(d)
            if out is not None:
                return out if any((d.get("payload") or {}).get("type") == "item_completed" for d in out) else None
        head = next(iter(_rollout_lines(files[-1])), {}) if files else {}
        base = ((head.get("payload") or {}).get("history_base") or {}).get("thread_id")
        if base and base != session_id and base not in seen:
            return self._turn_lines(base, turn_id, seen | {session_id})
        return None

    async def fork_edits(self, session_id: str, cwd: str, point: ForkPoint) -> list[FileEdit] | None:
        return _rollout_edits(json.dumps(d) for d in point.part["lines"]) if point.part else None

    async def fork_session(self, session_id: str, cwd: str, point: ForkPoint, *, target_cwd: str, title: str, note: str = "") -> str:
        params: dict[str, Any] = {"threadId": session_id, "cwd": target_cwd, "excludeTurns": True}
        if point.part:  # the turns before the one cut in the middle; what is kept of it is added to the fork's rollout
            params["beforeTurnId"] = point.part["turn"]
        elif point.cut:
            params["lastTurnId"] = point.cut
        res = await self.client.request("thread/fork", params, timeout=60)
        thread = res.get("thread") or {}
        tid = thread["id"]
        if thread.get("path"):
            self._paths[tid] = thread["path"]
        if point.part:
            # Codex forks between turns only. What is kept of the turn cut in the middle goes into a copy of that
            # fork's rollout under a new id: the app-server keeps a thread it loaded (and its count of the lines
            # it wrote), so the thread it made can't be added to; it is deleted, and the copy loaded instead.
            made, path, copy = tid, thread.get("path") or str(self.transcript_path(tid, target_cwd) or ""), None
            try:
                if not path:
                    raise RuntimeError(f"the fork's rollout (thread {made}) wasn't found")
                await self.client.request("thread/unsubscribe", {"threadId": made}, timeout=5)
                await _settled(Path(path))
                tid = _uuid7()
                copy = await asyncio.to_thread(_rollout_with_turn, Path(path), made, tid, point.part)
                self._paths[tid] = str(copy)
                # (its last turn ran in the original's directory: say where it works now, as a move does)
                await self.client.request("thread/resume", {"threadId": tid, "cwd": target_cwd, "excludeTurns": True}, timeout=60)
            except BaseException:
                if copy:  # nothing is left of the fork
                    with contextlib.suppress(Exception):
                        await self.client.request("thread/unsubscribe", {"threadId": tid}, timeout=5)
                    copy.unlink(missing_ok=True)
                    self._paths.pop(tid, None)
                raise
            finally:
                try:
                    await self.client.request("thread/delete", {"threadId": made}, timeout=30)
                except Exception as e:
                    log.warning("couldn't delete thread %s, made for a fork: %s", made, e)
                self._paths.pop(made, None)
        if note:  # thread/resume doesn't show the model changed developerInstructions, so the note goes into the history
            item = {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": note}]}
            try:
                await self.client.request("thread/inject_items", {"threadId": tid, "items": [item]}, timeout=15)
            except Exception as e:
                log.warning("couldn't add the fork note to thread %s: %s", tid, e)
        try:  # loaded again (thread/resume) when the fork is first used
            await self.client.request("thread/unsubscribe", {"threadId": tid}, timeout=15)
        except Exception as e:
            log.warning("thread/unsubscribe failed after fork %s: %s", tid, e)
        await self.rename_session(tid, title, target_cwd)
        return tid


    # ---- edits: thread/revert drops turns (from the edited message's on) from the thread's history
    async def edit_point(self, session_id: str, cwd: str, item: str | None, anchor: str | None, user_index: int) -> ForkPoint:
        turns = await self._turns(session_id)
        reviews = review_prompts(turns)
        starts = [i for i, t in enumerate(turns) if i not in reviews and any(it.get("type") == "userMessage" for it in t.get("items") or [])]
        at: int | None = None  # the turn the message opens
        for i, t in enumerate(turns):
            kinds = [(it.get("type"), it.get("id")) for it in t.get("items") or []]
            if ("userMessage", item) in kinds:
                if kinds.index(("userMessage", item)) > 0:
                    raise ValueError(STEER_EDIT)
                at = i
        if at is None and anchor:
            held = _turn_of(turns, anchor)
            if held is not None:
                ids = [it.get("id") for it in turns[held].get("items") or []]
                later = ids[ids.index(anchor) + 1 :] if anchor in ids else []
                if any(it.get("type") == "userMessage" and it.get("id") in later for it in turns[held].get("items") or []):
                    raise ValueError(STEER_EDIT)  # the message came in during the anchor's turn
                at = held + 1
        elif at is None and user_index < len(starts):  # nothing before it to find it by (0: the thread's first)
            at = starts[user_index]
        if at is None or at >= len(turns):
            raise ValueError("Couldn't find that message in the thread")
        prev = turns[at - 1] if at else None
        return ForkPoint(cut=prev.get("id") if prev else None, cut_ts=_epoch((prev or {}).get("completedAt")),
                         next_ts=_epoch(turns[at].get("startedAt")), drop=turns[at].get("id"))

    async def rewind_session(self, session_id: str, cwd: str, point: ForkPoint, backup: Path) -> Rewind:
        # Codex's own rewind (nothing for ``backup``)
        if not point.drop:
            raise ValueError("Nothing to go back to in the thread")
        await self.client.request("thread/resume", {"threadId": session_id, "excludeTurns": True}, timeout=60)
        try:
            await self.client.request("thread/revert", {"threadId": session_id, "beforeTurnId": point.drop}, timeout=60)
        finally:
            try:
                await self.client.request("thread/unsubscribe", {"threadId": session_id}, timeout=15)
            except Exception as e:
                log.warning("thread/unsubscribe failed after rewind %s: %s", session_id, e)
        return Rewind()

    async def move_session(self, session_id: str, cwd: str, target_cwd: str, note: str = "") -> None:
        # the thread takes the new cwd when it resumes; loading it here records it now and carries the note
        await self.client.request("thread/resume", {"threadId": session_id, "cwd": target_cwd, "excludeTurns": True}, timeout=60)
        try:
            if note:  # as for forks: a changed developerInstructions isn't shown to the model on resume
                item = {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": note}]}
                try:
                    await self.client.request("thread/inject_items", {"threadId": session_id, "items": [item]}, timeout=15)
                except Exception as e:
                    log.warning("couldn't add the move note to thread %s: %s", session_id, e)
        finally:
            try:
                await self.client.request("thread/unsubscribe", {"threadId": session_id}, timeout=15)
            except Exception as e:
                log.warning("thread/unsubscribe failed after move %s: %s", session_id, e)

    # ---- content -----------------------------------------------------------
    async def _turns(self, session_id: str) -> list[dict[str, Any]]:
        turns: list[dict[str, Any]] = []
        cursor = None
        for _ in range(100):
            params: dict[str, Any] = {"threadId": session_id, "itemsView": "full", "sortDirection": "asc", "limit": 50}
            if cursor:
                params["cursor"] = cursor
            res = await self.client.request("thread/turns/list", params, timeout=60)
            turns += res.get("data") or []
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return turns

    async def _thread_items(self, session_id: str) -> list[Item]:
        return _turns_items(await self._turns(session_id))

    async def load_history(self, session_id: str, cwd: str) -> list[Item]:
        items, marks = await self._parts(session_id, cwd)
        items = items[marks[-1] :] if marks else items
        try:  # the goal as it stands (Codex keeps it outside the rollout)
            goal = await read_goal(self.client, session_id)
        except Exception as e:
            log.debug("thread/goal/get %s failed: %s", session_id, e)
            goal = None
        return [*items, {"kind": "goal", "id": "goal", "goal": goal}] if goal else items

    def digest_lines(self, lines: list[str]) -> list[str]:
        out: list[str] = []
        for line in lines:
            try:
                d = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if d.get("type") != "event_msg":
                continue
            p = d.get("payload") or {}
            ts = hhmm(d.get("timestamp"))
            pre = f"[{ts}] " if ts else ""
            pt = p.get("type")
            if pt == "item_completed":
                out += [pre + e for e in _digest_item(p.get("item") or {})]
            elif pt == "user_message" and p.get("message"):  # older rollouts
                out.append(f"{pre}USER: {short(p['message'], 600)}")
            elif pt == "agent_message" and p.get("message"):
                out.append(f"{pre}AGENT: {short(p['message'], 700)}")
            elif pt == "turn_aborted":
                out.append(f"{pre}(turn interrupted)")
        return out

    def file_edits(self, session_id: str, cwd: str, since: float | None = None) -> list[FileEdit]:
        edits: list[FileEdit] = []
        for path in self._rollouts(session_id):  # those of the turns an edit dropped too: the files kept the changes
            try:
                fh = path.open(encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:
                edits += _rollout_edits(fh)
        return edits

    # ---- execution ---------------------------------------------------------
    def create_live(self, spec: LiveSpec, emit: Emit) -> LiveSession:
        return CodexLiveSession(self, spec, emit)

    async def complete_json(self, *, system, prompt, schema, model, effort, cwd, capture=None):
        started = time.time()
        params: dict[str, Any] = {"cwd": cwd, "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only",
                                  "developerInstructions": system, "serviceName": "atrium"}
        params.update(await model_params(self.client, capture, cwd, capture and capture.session(), model))
        res = await self.client.request("thread/start", params)
        tid = res["thread"]["id"]
        done: asyncio.Future = asyncio.get_running_loop().create_future()
        texts: list[str] = []
        usage: dict[str, Any] = {}

        def on_event(method: str, p: dict[str, Any]) -> None:
            if method == "item/completed" and (p.get("item") or {}).get("type") == "agentMessage":
                texts.append(p["item"].get("text") or "")
            elif method == "thread/tokenUsage/updated":
                usage.update(p.get("tokenUsage") or {})
            elif method == "turn/completed" and not done.done():
                done.set_result(p.get("turn") or {})
            elif method == "atrium/disconnected" and not done.done():
                done.set_exception(RuntimeError(p.get("reason") or "codex app-server exited"))

        async def on_request(method: str, p: dict[str, Any]) -> Any:
            if "requestApproval" in method:
                return {"decision": "decline"} if "permissions" not in method else {"permissions": {}}
            raise RuntimeError("tools are disabled for this call")

        self.client.add_thread(tid, on_event, on_request)
        try:
            turn_params: dict[str, Any] = {"threadId": tid, "input": [{"type": "text", "text": prompt, "text_elements": []}],
                                           "outputSchema": strict_schema(schema)}
            if effort:
                turn_params["effort"] = effort
            await self.client.request("turn/start", turn_params)
            turn = await asyncio.wait_for(done, timeout=600)
        finally:
            self.client.remove_thread(tid)
            try:
                await self.client.request("thread/unsubscribe", {"threadId": tid}, timeout=5)
            except Exception:
                pass
        if turn.get("status") == "failed":
            raise RuntimeError((turn.get("error") or {}).get("message") or "Codex turn failed")
        if not texts:
            raise RuntimeError("no answer from Codex")
        data = parse_json_loose(texts[-1])
        total = (usage.get("total") or {}) if isinstance(usage.get("total"), dict) else {}
        return data, {"cost_usd": None, "duration_ms": int((time.time() - started) * 1000), "turns": 1,
                      "tokens": total.get("totalTokens") or total.get("total_tokens")}


def _rollout_edits(lines: Any) -> list[FileEdit]:
    """The file changes a rollout records (``lines``: its lines)."""
    edits: list[FileEdit] = []
    for line in lines:
        if '"FileChange"' not in line and '"patch_apply_end"' not in line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        p = d.get("payload") or {}
        item = p.get("item") if p.get("type") == "item_completed" else p if p.get("type") == "patch_apply_end" else None
        if not item or (item.get("type") == "FileChange" and item.get("status") != "completed"):
            continue
        if p.get("type") == "patch_apply_end" and not item.get("success", True):
            continue
        for fp, c in (item.get("changes") or {}).items():
            edits += _edits_from_change(fp, c, d.get("timestamp"))
    return edits


def _rollouts(thread_id: str) -> list[Path]:
    """A thread's rollouts, oldest first: thread/revert (an edit) carries the thread on in a new one."""
    found: list[Path] = []
    for base in (codex_home() / "sessions", codex_home() / "archived_sessions"):
        found += [p for p in base.glob(f"**/rollout-*-{thread_id}*.jsonl") if p.stem.endswith(thread_id) or f"-{thread_id}_" in p.name]
    return sorted(found, key=lambda p: p.name)


def _history_readers(thread_id: str) -> list[str]:
    """Threads whose history starts with this thread's (``history_base`` in their rollout's first line): its forks."""
    found: list[str] = []
    key = thread_id.encode()
    for base in (codex_home() / "sessions", codex_home() / "archived_sessions"):
        for p in base.rglob("rollout-*.jsonl") if base.is_dir() else []:
            if thread_id in p.name:  # its own
                continue
            try:
                with p.open("rb") as fh:
                    if key not in fh.read(1024):  # (forked_from_id comes first)
                        continue
                    fh.seek(0)
                    meta = (_loads(fh.readline()) or {}).get("payload") or {}
            except OSError:
                continue
            if isinstance(meta, dict) and (meta.get("history_base") or {}).get("thread_id") == thread_id:
                found.append(str(meta.get("id") or p.name))
    return found


def _rollout_lines(path: Path):
    """A rollout's lines, parsed (unreadable ones skipped)."""
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for line in fh:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(d, dict):
                yield d


# model output that is answered by an "<type>_output" item with the same call_id
_CALL_ITEMS = ("function_call", "custom_tool_call", "local_shell_call", "tool_search_call")


def _step_end(lines: list[dict[str, Any]], anchor: str) -> tuple[int, bool] | None:
    """In a turn's rollout lines, the last line of the model step that holds chat item ``anchor`` — the model's
    response (it ends with Codex's token_usage_record) and the outputs of the tools it called — and whether it called
    any. None if it isn't complete yet; (-1, False) if the anchor isn't in these lines."""
    def holds(d: dict[str, Any]) -> bool:
        p = d.get("payload") or {}
        if d.get("type") == "event_msg" and p.get("type") == "item_completed":
            return (p.get("item") or {}).get("id") == anchor
        return d.get("type") == "response_item" and anchor in (p.get("id"), p.get("call_id"))

    at = next((i for i, d in enumerate(lines) if holds(d)), None)
    if at is None:
        return -1, False
    marks = [i for i, d in enumerate(lines) if d.get("type") == "token_usage_record"]
    start = max((i for i in marks if i < at), default=-1) + 1
    end = next((i for i in marks if i >= at), None)
    if end is None:
        return None
    pending = {p.get("call_id") for d in lines[start:end] if d.get("type") == "response_item"
               and (p := d.get("payload") or {}).get("type") in _CALL_ITEMS and p.get("call_id")}
    called = bool(pending)
    last, i = end, end + 1
    while pending and i < len(lines):
        p = lines[i].get("payload") or {}
        if lines[i].get("type") == "response_item" and str(p.get("type") or "").endswith("_output"):
            pending.discard(p.get("call_id"))
        last, i = i, i + 1
    if pending:
        return None
    while i < len(lines) and lines[i].get("type") == "event_msg" and (lines[i].get("payload") or {}).get("type") == "token_count":
        last, i = i, i + 1
    return last, called


def _rollout_with_turn(path: Path, made: str, thread_id: str, part: dict[str, Any]) -> Path:
    """The rollout of a mid-turn fork: that of thread ``made`` (Codex's fork before the turn), as thread ``thread_id``,
    then what the fork keeps of the turn (``ForkPoint.part``: its lines up to the cut, renumbered after the rollout's
    own and recorded as this thread's), then the turn's end there (as completed: it wasn't interrupted, it was cut;
    the model sees the same either way). Written beside it."""
    lines = [d for d in (_loads(raw) for raw in path.read_bytes().splitlines()) if d]
    if not lines or lines[0].get("type") != "session_meta":
        raise ValueError(f"the rollout of thread {made} has a format Atrium doesn't know")

    def own(d: dict[str, Any], recorder: str) -> dict[str, Any]:
        d = json.loads(json.dumps(d))
        p = d.get("payload")
        if isinstance(p, dict):
            for key in ("id", "session_id", "thread_id"):
                if p.get(key) == recorder and (key != "id" or d.get("type") == "session_meta"):
                    p[key] = thread_id
        return d

    out = [own(d, made) for d in lines]
    ordinal = int(out[-1].get("ordinal") or 0) + 1
    for d in part["lines"]:  # recorded by the source, or by a thread it was forked from
        d = own(d, (d.get("payload") or {}).get("thread_id") or "")
        d["ordinal"], ordinal = ordinal, ordinal + 1
        out.append(d)
    end = {"type": "task_complete", "turn_id": part["turn"], "last_agent_message": None}
    out.append({"timestamp": part["lines"][-1].get("timestamp"), "ordinal": ordinal, "type": "event_msg", "payload": end})
    dest = path.with_name(path.name.replace(made, thread_id))
    tmp = dest.with_name(f".{dest.name}.tmp")
    tmp.write_text("".join(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n" for d in out), encoding="utf-8")
    os.replace(tmp, dest)
    return dest


def _uuid7() -> str:
    """A UUID version 7 (time-ordered), the kind Codex gives its threads."""
    b = bytearray(int(time.time() * 1000).to_bytes(6, "big") + os.urandom(10))
    b[6] = 0x70 | (b[6] & 0x0F)
    b[8] = 0x80 | (b[8] & 0x3F)
    return str(uuid.UUID(bytes=bytes(b)))


def _id_time(thread_id: str) -> float | None:
    """When a UUID version 7 id was made (``_uuid7``); None for another kind."""
    if len(thread_id) != 36 or thread_id[14] != "7":
        return None
    try:
        return int(thread_id[:8] + thread_id[9:13], 16) / 1000
    except ValueError:
        return None


def _on_disk(t: dict[str, Any]) -> bool:
    """Whether a listed thread's rollout is there, or compressed next to where it was (Codex lists the .jsonl then)."""
    p = t.get("path")
    return not p or os.path.exists(p) or os.path.exists(p + ".zst")


async def _settled(path: Path) -> None:
    """Wait until a rollout is there and stops growing (what Codex had to write about a thread it just made is written)."""
    size = None
    for _ in range(50):
        now = path.stat().st_size if path.exists() else None
        if now is not None and now == size:
            return
        size = now
        await asyncio.sleep(0.1)
    raise RuntimeError(f"Codex didn't finish writing {path.name}" if size is not None else f"Codex didn't write {path.name}")


def _loads(line: bytes) -> dict[str, Any] | None:
    try:
        d = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) else None


def _thread_cwds(roots: list[str]) -> list[str]:
    cwds: set[str] = set()
    for r in roots:
        cwds.add(r)
        if r.startswith("/private/"):  # macOS: /tmp → /private/tmp; threads record whichever the shell used
            cwds.add(r[len("/private"):])
    return sorted(cwds)


def _subagent_summary(t: dict[str, Any], depth: int, tool_use_id: str | None = None) -> SubagentSummary:
    source = t.get("source")
    spawn = source.get("subAgent") if isinstance(source, dict) else None
    spawn = (spawn.get("thread_spawn") if isinstance(spawn, dict) else None) or {}
    return SubagentSummary(
        id=t["id"],
        agent_type=t.get("agentRole") or spawn.get("agent_role"),
        name=t.get("agentNickname") or spawn.get("agent_nickname") or t.get("name"),
        description=short(t.get("preview") or "", 120) or (_task_name(spawn["agent_path"]) if spawn.get("agent_path") else t.get("name") or "Sub-agent"),
        status=SUBAGENT_STATUS.get((t.get("status") or {}).get("type") or "", "done"),
        updated_at=float(t.get("updatedAt") or t.get("createdAt") or 0),
        created_at=float(t["createdAt"]) if t.get("createdAt") else None,
        tool_use_id=tool_use_id or None,
        model=t.get("model"),
        depth=int(spawn.get("depth") or depth),
    )


def _epoch(v: Any) -> float | None:
    try:
        return float(v) if v else None
    except (TypeError, ValueError):
        return None


def _is_compact(it: Item) -> bool:
    return it["kind"] == "system" and it.get("subtype") == "compact"


class _SpawnScan(TailScan):
    """The sub-agents a rollout started, in order: (their thread, the spawning call)."""

    def __init__(self, ino: int):
        super().__init__(ino)
        self.found: list[tuple[str, str]] = []

    def needle(self) -> bytes | None:
        return b'"SubAgentActivity"'

    def line(self, raw: bytes) -> None:
        try:
            it = (json.loads(raw).get("payload") or {}).get("item") or {}
        except (ValueError, AttributeError):
            return
        if it.get("type") == "SubAgentActivity" and it.get("kind") == "started" and it.get("agent_thread_id"):
            self.found.append((it["agent_thread_id"], it.get("id") or ""))


class _CompactionScan(TailScan):
    """A rollout's compactions ("compacted" entries, named by the contextCompaction item that follows
    each), with when each part began, its first prompt and the context's size before; and the turns the
    thread's goal started (the hidden input that opens them is Codex's goal continuation)."""

    def __init__(self, ino: int):
        super().__init__(ino)
        self.thread: str | None = None  # the rollout's own thread (others' items show up in it too)
        self.started: float | None = None  # when the part being read began
        self.prompt: str | None = None  # its first prompt, once read
        self.tokens: int | None = None  # the context sent with the last model call
        self.found: list[Compaction] = []
        self.named = 0  # how many of them have their item id
        self.turn: str | None = None  # the turn being read
        self.goal_turns: set[str] = set()
        self.goal_said: list[tuple[str | None, dict[str, Any]]] = []  # what was said of the goal, with the turn it came after
        self.goal_calls: set[str] = set()  # the model's goal tool calls, until their answers

    def line(self, raw: bytes) -> None:
        wanted = (b'"compacted"', b'"ContextCompaction"', b'"token_count"', b'"task_started"', GOAL_INPUT, b'"thread_goal_updated"', b'_goal"')
        wanted += (b'"UserMessage"', b'"user_message"') if self.prompt is None else ()
        wanted += (b'"function_call_output"',) if self.goal_calls else ()
        if self.started is not None and not any(w in raw for w in wanted):
            return
        try:
            d = json.loads(raw)
        except ValueError:
            return
        p = d.get("payload") if isinstance(d, dict) else None
        if not isinstance(p, dict):
            return
        ts = iso_to_epoch(d.get("timestamp"))
        if self.started is None:
            self.started = ts
        item = p.get("item")
        item = item if isinstance(item, dict) else {}
        own = not self.thread or p.get("thread_id") in (None, self.thread)
        if d.get("type") == "session_meta":
            self.thread = p.get("id")
        elif p.get("type") == "task_started":
            self.turn = p.get("turn_id")
        elif d.get("type") == "response_item" and GOAL_INPUT in raw:
            if self.turn and "Continue working toward the active thread goal" in _text_of(p.get("content"))[:200]:
                self.goal_turns.add(self.turn)  # (other goal inputs come mid-turn: its objective changed, its budget ran out)
        elif p.get("type") == "thread_goal_updated" and p.get("threadId") in (None, self.thread):  # set from outside: Atrium's /goal, the TUI's
            self._goal(p.get("goal"))
        elif d.get("type") == "response_item" and p.get("type") == "function_call" and p.get("name") in GOAL_TOOLS:
            self.goal_calls.add(p.get("call_id") or "")
        elif d.get("type") == "response_item" and p.get("type") == "function_call_output" and p.get("call_id") in self.goal_calls:
            self.goal_calls.discard(p["call_id"])  # the model's own: what the goal is after its call
            out = p.get("output")
            with contextlib.suppress(ValueError, TypeError):
                out = json.loads(out) if isinstance(out, str) else out
            self._goal(out.get("goal") if isinstance(out, dict) else None)
        elif d.get("type") == "compacted":
            self.found.append(Compaction(id="", at=ts, started_at=self.started, tokens=self.tokens, first_prompt=self.prompt or ""))
            self.started, self.prompt = ts, None
        elif p.get("type") == "item_completed" and item.get("type") == "ContextCompaction" and own:
            if self.named < len(self.found):
                self.found[self.named].id = item.get("id") or ""
                self.named += 1
        elif p.get("type") == "token_count":
            self.tokens = ((p.get("info") or {}).get("last_token_usage") or {}).get("input_tokens") or self.tokens
        elif self.prompt is None and own:
            text = None
            if p.get("type") == "item_completed" and item.get("type") == "UserMessage":
                text = "\n".join(c.get("text") or "" for c in item.get("content") or [] if isinstance(c, dict) and c.get("type") == "text")
            elif p.get("type") == "user_message":  # older rollouts
                text = p.get("message")
            if isinstance(text, str) and text.strip():
                self.prompt = short(split_attachment_note(text)[0], 300)

    def _goal(self, g: Any) -> None:
        state = goal_state(g)
        if state:
            self.goal_said.append((self.turn, state))

    def compactions(self) -> list[Compaction]:
        """As listed: an older rollout's compactions (no item ids) are numbered."""
        return [c if c.id else replace(c, id=f"compaction-{n}") for n, c in enumerate(self.found, 1)]


def _compaction_summaries(path: Path) -> list[str]:
    """What each compaction in a rollout left the model, in order ("" for a remote compaction's, which
    isn't readable)."""
    out: list[str] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"type":"compacted"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("type") == "compacted":
                out.append(((d.get("payload") or {}).get("message") or "").strip())
    return out


def _turn_of(turns: list[dict[str, Any]], anchor: str) -> int | None:
    """Index of the turn holding chat item ``anchor``: a thread item id, or one of the per-turn ids
    Atrium makes up (``result-<turn>``, ``turn-<turn>``, ``plan-<turn>``)."""
    for i, t in enumerate(turns):
        if anchor in (f"result-{t.get('id')}", f"turn-{t.get('id')}", f"plan-{t.get('id')}"):
            return i
        if any(it.get("id") == anchor for it in t.get("items") or []):
            return i
    return None


def _digest_item(it: dict[str, Any]) -> list[str]:
    t = it.get("type")
    if t == "UserMessage":
        text = _text_of([c for c in it.get("content") or [] if isinstance(c, dict) and c.get("type") in ("text", "Text")])
        text = split_attachment_note(text)[0]
        return [f"USER: {short(text, 600)}"] if text.strip() else []
    if t == "AgentMessage":
        text = _text_of(it.get("content"))
        return [f"AGENT: {short(text, 700)}"] if text.strip() else []
    if t == "Reasoning":  # its summary: what the model has worked out, between the messages it writes
        text = _text_of(it.get("summary_text"))
        return [f"THINKING: {short(text.replace('**', ''), 400)}"] if text.strip() else []
    if t == "CommandExecution":
        actions = {a.get("type") for a in it.get("parsed_cmd") or [] if isinstance(a, dict)}
        if actions and actions <= SKIP_DIGEST_ACTIONS:
            return []  # reads / searches are too noisy to matter for progress tracking
        cmd = unwrap_command(it.get("command"))
        line = f"TOOL Bash: {short(cmd, 180)}"
        if it.get("exit_code") not in (0, None):  # its end is what it found, or why it failed
            line += f" → exit {it.get('exit_code')}: {short_tail(it.get('aggregated_output') or '', 200)}"
        elif (it.get("aggregated_output") or "").strip():
            line += f" → {short_tail(it['aggregated_output'], 200)}"
        return [line]
    if t == "FileChange":
        out = []
        for fp, c in (it.get("changes") or {}).items():
            kind = c.get("type")
            if kind == "add":
                out.append(f"created {fp} (+{len((c.get('content') or '').splitlines())})")
            elif kind == "delete":
                out.append(f"deleted {fp}")
            else:
                diff = c.get("unified_diff") or ""
                a = sum(1 for x in diff.splitlines() if x.startswith("+") and not x.startswith("+++"))
                r = sum(1 for x in diff.splitlines() if x.startswith("-") and not x.startswith("---"))
                out.append(f"edited {fp} (+{a} -{r})")
        return out
    if t == "DynamicToolCall":
        args = {k: v for k, v in (it.get("arguments") or {}).items() if k != "html"}
        return [f"TOOL {it.get('namespace') or ''}.{it.get('tool')}: {short(args, 200)}"]
    if t == "McpToolCall":
        return [f"TOOL {it.get('server')}.{it.get('tool')}: {short(it.get('arguments') or {}, 160)}"]
    if t == "WebSearch":
        return [f"TOOL WebSearch: {short(it.get('query') or '', 160)}"]
    if t == "Extension" and it.get("kind") == "clock.sleep":
        return [f"TOOL Sleep: {_fmt_ms(int(it.get('durationMs') or 0))}"]
    return []


def _edits_from_change(fp: str, c: dict[str, Any], ts: str | None) -> list[FileEdit]:
    kind = c.get("type")
    if kind == "add":
        content = c.get("content")
        if content is None and c.get("unified_diff"):
            content = "".join(x[1:] + "\n" for x in c["unified_diff"].splitlines() if x.startswith("+") and not x.startswith("+++"))
        return [FileEdit(path=fp, tool="Patch", ts=ts, before=None, after=content, kind="create")]
    if kind == "delete":
        return [FileEdit(path=fp, tool="Patch", ts=ts, before=c.get("content"), after=None, kind="delete")]
    move = c.get("move_path")
    edits = [FileEdit(path=fp, tool="Patch", ts=ts, before=None, after=None, kind="update", patch=c.get("unified_diff") or "", moved_to=move or None)]
    if move:
        edits.append(FileEdit(path=move, tool="Patch", ts=ts, before=None, after=None, kind="update", patch=c.get("unified_diff") or ""))
    return edits
