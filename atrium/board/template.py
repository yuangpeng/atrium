"""Render the self-contained ``board.html``.

The page has no external dependencies so it can be opened straight from disk,
embedded in Atrium (sandboxed iframe), or shared as a file. Agent-authored card
HTML is inserted as-is; the stylesheet below is the "design system" agents are
told about in their system prompt (see ``prompts.py``).
"""

from __future__ import annotations

import hashlib
import html
import time
from typing import Any

STATUS_LABEL = {"working": "Working", "waiting": "Needs you", "blocked": "Blocked", "done": "Done", "idle": "Idle"}
LIVE_LABEL = {"running": "running", "waiting": "waiting for approval", "idle": "attached", "starting": "starting"}

CSS = r"""
:root{
  --bg:#FAF9F5; --bg2:#F5F4ED; --panel:#FFFFFF; --line:#E8E6DC; --line2:#DEDCD1;
  --text:#141413; --text2:#3D3D3A; --muted:#73726C; --faint:#A3A199;
  --accent:#D97757; --accent2:#C6613F; --accent-bg:#F9EDE7;
  --ok:#3F7D58; --ok-bg:#E7F1EA; --warn:#A86B12; --warn-bg:#FBF0DC; --err:#B5443A; --err-bg:#F8E5E2; --info:#3B6FA8; --info-bg:#E5EDF7;
  --serif:"Tiempos Headline","Iowan Old Style","Charter","Georgia",ui-serif,serif;
  --sans:ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI","Helvetica Neue","PingFang SC","Hiragino Sans GB",sans-serif;
  --mono:ui-monospace,"SF Mono","JetBrains Mono",Menlo,Consolas,monospace;
}
[data-theme=dark]{
  --bg:#262624; --bg2:#1F1E1D; --panel:#30302E; --line:#3E3E3A; --line2:#4A4944;
  --text:#FAF9F5; --text2:#E5E4DF; --muted:#A6A39A; --faint:#78766F;
  --accent:#D97757; --accent2:#E08A6D; --accent-bg:#3D2E28;
  --ok:#7DBB91; --ok-bg:#25342A; --warn:#E0B060; --warn-bg:#3A3122; --err:#E8857A; --err-bg:#3D2724; --info:#86AEDD; --info-bg:#243142;
}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 var(--sans);-webkit-font-smoothing:antialiased}
/* else Safari enlarges the text of a block wider than the phone's screen: most of the board on the iPhone Duo's inner
   screen, or in landscape. The app's own rule (web/src/responsive.css) doesn't reach into this iframe. */
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
/* a path or a URL with nowhere to break (an agent is named after its first prompt) breaks at the edge it meets, not
   runs past it and widens the board */
body{overflow-wrap:break-word}
a{color:var(--accent2)}
.wrap{max-width:1180px;margin:0 auto;padding:28px 28px 64px}
header.top{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;padding-bottom:18px;border-bottom:1px solid var(--line)}
.eyebrow{font:600 11px/1 var(--sans);letter-spacing:.12em;text-transform:uppercase;color:var(--accent2);margin-bottom:10px}
h1{font:500 30px/1.15 var(--serif);margin:0;letter-spacing:-.01em}
.headline{font:400 17px/1.5 var(--serif);color:var(--text2);margin:10px 0 0;max-width:760px}
.meta{color:var(--muted);font-size:12.5px;text-align:right;white-space:nowrap}
.meta b{color:var(--text2);font-weight:600}
h2{font:500 19px/1.3 var(--serif);margin:34px 0 14px;display:flex;align-items:center;gap:10px}
h2 .count{font:500 12px var(--sans);color:var(--muted);background:var(--bg2);border:1px solid var(--line);border-radius:99px;padding:1px 8px}
.overview{margin-top:18px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 20px;overflow-x:auto} /* a wide table scrolls in it, as in a card */
.overview:empty{display:none}
.overview ul{margin:4px 0;padding-left:20px}
.agents{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px 12px;display:flex;flex-direction:column;gap:8px;cursor:pointer;transition:border-color .15s, box-shadow .15s;position:relative}
.tile:hover{border-color:var(--line2);box-shadow:0 2px 10px rgba(0,0,0,.05)}
.tile.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent),0 2px 10px rgba(217,119,87,.14)}
.tile.active:hover{border-color:var(--accent)}
.tile .row{display:flex;align-items:center;gap:8px}
.tile .name{font:600 14.5px/1.3 var(--sans);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile .doing{color:var(--text2);font-size:13.5px;min-height:20px}
.tile .summary{color:var(--muted);font-size:12.5px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.tile .foot{display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap;color:var(--faint);font-size:11.5px;margin-top:auto;padding-top:2px}
.tile .foot span{overflow-wrap:anywhere} /* not nowrap: a long branch would run out of the tile and widen a phone's board */
.tile-act{margin-left:auto;flex:none;width:24px;height:24px;padding:0;border:0;border-radius:7px;background:none;color:var(--faint);display:grid;place-items:center;cursor:pointer;transition:opacity .12s,background .12s,color .12s}
.tile-act:hover{background:var(--bg2);color:var(--text)}
.tile.pending,.arch-tile.pending,.agent-head.pending{opacity:.5;pointer-events:none}
details.agents-archived{border:0;border-radius:0;padding:0;margin:14px 0 0}
.agents-archived summary{display:flex;align-items:center;gap:6px;font:600 11px/1 var(--sans);letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin-bottom:8px;list-style:none;width:fit-content}
.agents-archived summary::-webkit-details-marker{display:none}
.agents-archived summary .chev{flex:none;transition:transform .12s}
.agents-archived[open] summary .chev{transform:rotate(90deg)}
.agents-archived summary .count{font:500 11px var(--sans);letter-spacing:0;text-transform:none;color:var(--muted);background:var(--bg2);border:1px solid var(--line);border-radius:99px;padding:1px 7px}
.archived-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:10px}
.arch-tile{display:flex;align-items:center;gap:8px;min-width:0;background:var(--bg2);border:1px dashed var(--line2);border-radius:12px;padding:9px 10px 9px 12px;transition:border-color .15s,background .15s}
.arch-tile[data-session]{cursor:pointer}
.arch-tile.active{border-color:var(--accent);border-style:solid;background:var(--panel)}
@media (hover:hover){.arch-tile:hover{background:var(--panel)}}
.arch-main{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
.arch-row{display:flex;align-items:center;gap:6px;min-width:0}
.arch-name{font:600 13px/1.3 var(--sans);color:var(--text2);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.arch-meta{flex:none;color:var(--faint);font-size:11px;white-space:nowrap}
.arch-sub{color:var(--muted);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.arch-acts{display:flex;align-items:center;gap:2px;flex:none}
.arch-acts button{flex:none;width:26px;height:26px;padding:0;border:0;border-radius:7px;background:none;color:var(--faint);display:grid;place-items:center;cursor:pointer;font:400 16px/1 var(--sans)}
.arch-acts button:hover{background:var(--line);color:var(--text)}
.arch-acts .unarch:hover{color:var(--accent2)}
.dot{width:8px;height:8px;border-radius:50%;background:var(--faint);flex:none}
.st-working .dot{background:var(--accent);box-shadow:0 0 0 3px var(--accent-bg);animation:pulse 1.6s ease-in-out infinite}
.st-waiting .dot{background:var(--warn);box-shadow:0 0 0 3px var(--warn-bg)}
.st-blocked .dot{background:var(--err)}
.st-done .dot{background:var(--ok)}
@keyframes pulse{50%{opacity:.45}}
.pill{font:600 10.5px/1 var(--sans);letter-spacing:.04em;text-transform:uppercase;padding:4px 7px;border-radius:99px;background:var(--bg2);color:var(--muted);border:1px solid var(--line)}
.st-working .pill{background:var(--accent-bg);color:var(--accent2);border-color:transparent}
.st-waiting .pill{background:var(--warn-bg);color:var(--warn);border-color:transparent}
.st-blocked .pill{background:var(--err-bg);color:var(--err);border-color:transparent}
.st-done .pill{background:var(--ok-bg);color:var(--ok);border-color:transparent}
.progress{height:5px;background:var(--bg2);border-radius:99px;overflow:hidden;border:1px solid var(--line)}
.progress>span{display:block;height:100%;background:var(--accent);border-radius:99px;transition:width .4s}
.st-done .progress>span{background:var(--ok)}
.rm-tile{display:flex;flex-direction:column;gap:5px;padding:7px 9px;border-radius:9px;background:var(--bg2);border:1px solid var(--line);min-width:0}
.rm-tile-head{display:flex;align-items:center;gap:6px;font-size:11.5px;color:var(--text2);min-width:0}
.rm-tile-goal{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500}
.rm-tile-count{flex:none;font-size:10.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.rm-tile-track{display:flex;align-items:flex-start;width:100%;min-width:0}
.rm-tile-node{flex:1 1 0;min-width:0;display:flex;flex-direction:column;align-items:center;gap:3px}
.rm-tile-rail{display:flex;align-items:center;width:100%;height:12px}
.rm-tile-line{flex:1;height:2px;background:var(--line2)}
.rm-tile-line.rm-st-done{background:var(--ok)}
.rm-tile-line.rm-st-none{background:transparent}
.rm-tile-dot{width:8px;height:8px;border-radius:50%;flex:none;border:1.5px solid var(--line2);background:var(--panel)}
.rm-tile-dot.rm-st-done{background:var(--ok);border-color:var(--ok)}
.rm-tile-dot.rm-st-in_progress{background:#E0A100;border-color:#E0A100;box-shadow:0 0 0 2.5px rgba(224,161,0,.25)}
[data-theme=dark] .rm-tile-dot.rm-st-in_progress{background:#F0BE48;border-color:#F0BE48;box-shadow:0 0 0 2.5px rgba(240,190,72,.28)}
.rm-tile-dot.rm-st-blocked{background:var(--err);border-color:var(--err)}
.rm-tile-lbl{width:100%;text-align:center;font-size:10px;line-height:1.2;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:0 2px}
.rm-tile-lbl.rm-st-in_progress{color:var(--text);font-weight:600}
.rm-tile-lbl.rm-st-done{color:var(--text2)}
.rm-tile-lbl.rm-st-blocked{color:var(--err)}
.rm-tile-fold{flex:0 0 auto;min-width:26px;display:flex;flex-direction:column;align-items:center;gap:3px}
.rm-tile-chip{flex:none;font:600 9px/1 var(--sans);padding:1.5px 4px;border-radius:99px;background:var(--panel);border:1px solid var(--line2);color:var(--muted);font-variant-numeric:tabular-nums}
.rm-tile-chip.rm-st-done{background:var(--ok-bg);border-color:transparent;color:var(--ok)}
/* ---- the board has two kinds of page: its home (the agents, the TODO list, the timeline), and one per agent (where it
   stands, its cards, its timeline), which a tap on the agent opens. Only the agent's page being read is in the document:
   the others wait in <template>s, so an id in an agent's card (an SVG's) is never there twice. The board's own parts
   only (body>.wrap>…): an agent's card, or the Tracker's overview, may use the same class names ---- */
html[data-view=agent] body>.wrap>.home{display:none}
html:not([data-view=agent]) body>.wrap>.agent-view{display:none}
html[data-view=agent] body>.wrap{padding-top:0}
.tile .latest{display:flex;align-items:center;gap:6px;min-width:0;color:var(--text2);font-size:12.5px}
.tile .latest svg{flex:none;color:var(--muted)}
.tile .latest .t{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile .latest .n{flex:none;color:var(--faint);font-size:11.5px;white-space:nowrap}
/* an agent's page: its bar (back to the home, the agent with a list of them all behind its name, ‹ › and the count over
   a list of its cards) stays at the top down a long card; it runs over the page's side padding, so nothing shows past it */
.agent-view>.agent-page>.page-bar{--row:28px;position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:6px;margin:0 -28px;padding:10px 22px;background:var(--bg);border-bottom:1px solid var(--line)}
.agent-view>.agent-page>.page-bar .back{flex:none;display:inline-flex;align-items:center;justify-content:center;gap:2px;min-width:var(--row);height:var(--row);padding:0 10px 0 4px;border:0;border-radius:8px;background:none;color:var(--text2);font:500 13px var(--sans);cursor:pointer}
.agent-view>.agent-page>.page-bar .pick{position:relative;display:flex;align-items:center;gap:4px;min-width:0;height:var(--row);padding:0 6px 0 8px;border-radius:8px;font-weight:600;font-size:13.5px}
.agent-view>.agent-page>.page-bar .pick .name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.agent-view>.agent-page>.page-bar .pick svg{flex:none;color:var(--muted)}
.agent-view>.agent-page>.page-bar select{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer;font-size:16px} /* 16px: iOS zooms into a smaller field */
.agent-view>.agent-page>.page-bar :is(.pick,.pager-pos):has(select:focus-visible){outline:2px solid var(--accent);outline-offset:-2px}
.agent-view>.agent-page>.page-bar .pager{display:flex;align-items:center;flex:none;margin-left:auto}
.agent-view>.agent-page>.page-bar .pager button{position:relative;width:var(--row);height:var(--row);display:grid;place-items:center;padding:0;border:0;border-radius:7px;background:none;color:var(--muted);cursor:pointer}
.agent-view>.agent-page>.page-bar .pager button:disabled{opacity:.35;cursor:default}
.agent-view>.agent-page>.page-bar .pager-pos{position:relative;display:grid;place-items:center;height:var(--row);min-width:4.6em;padding:0 6px;border-radius:7px;color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
@media (hover:hover){.agent-view>.agent-page>.page-bar :is(.back,.pick,.pager-pos,.pager button:not(:disabled)):hover{background:var(--line);color:var(--text)}}
/* a newer card came while an earlier one is showing */
.agent-view>.agent-page.fresh>.page-bar [data-nav="1"]::after{content:"";position:absolute;top:3px;right:3px;width:6px;height:6px;border-radius:50%;background:var(--accent)}
.agent-view>.agent-page>.agent-head{display:flex;flex-direction:column;gap:8px;margin-top:20px}
.agent-head .row{display:flex;align-items:center;gap:10px}
.agent-head .name{flex:1;min-width:0;margin:0;font:500 24px/1.25 var(--serif)}
.agent-head .doing{color:var(--text2);font-size:14px}
.agent-head .summary{color:var(--muted);font-size:13px;white-space:pre-line} /* all of it: the tile shows three lines */
.agent-head .foot{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;color:var(--faint);font-size:12px}
.agent-head .foot span{overflow-wrap:anywhere}
.agent-head .head-acts{margin-left:auto;display:inline-flex;align-items:center;gap:6px}
.agent-head .foot>.open-chat{margin-left:auto}
.agent-head :is(.open-chat,.head-btn){height:28px;padding:0 12px;border:1px solid var(--line);border-radius:99px;background:var(--panel);color:var(--text2);font:500 12.5px var(--sans);cursor:pointer;display:inline-flex;align-items:center;gap:5px}
@media (hover:hover){.agent-head :is(.open-chat,.head-btn):hover{border-color:var(--line2);color:var(--text)}}
html:not(.embedded) .agent-head :is(.open-chat,.head-acts){display:none} /* opened on its own the board has no chat to open */
.agent-view>.agent-page>.slot{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:clip}
.agent-view>.agent-page>.slot.none{background:none;border:0}
.card>header{display:flex;align-items:baseline;gap:10px;padding:14px 20px 0}
.card>header .title{font:500 16px/1.35 var(--serif);flex:1;min-width:0}
.card>header .when{color:var(--faint);font-size:11.5px;white-space:nowrap}
.card-body{padding:10px 20px 16px;overflow-x:auto}
.card-body>*:first-child{margin-top:0}.card-body>*:last-child{margin-bottom:0}
.card-body h1,.card-body h2,.card-body h3,.card-body h4{font-family:var(--serif);font-weight:500;margin:1.1em 0 .45em;display:block}
.card-body h1{font-size:21px}.card-body h2{font-size:18px}.card-body h3{font-size:15.5px}.card-body h4{font-size:14px}
/* "View on board" in Atrium's chat: the card or TODO it points at lights up for a moment */
@keyframes board-flash{0%,55%{box-shadow:0 0 0 2px var(--accent)}100%{box-shadow:0 0 0 2px transparent}}
.agent-view>.agent-page>.slot.flash,.todo.flash{animation:board-flash 2.4s ease-out}
.timeline{list-style:none;margin:0;padding:0;border-left:2px solid var(--line);margin-left:6px}
.timeline li{position:relative;padding:4px 0 10px 18px;font-size:13px;color:var(--text2)}
.timeline li::before{content:"";position:absolute;left:-6px;top:10px;width:10px;height:10px;border-radius:50%;background:var(--panel);border:2px solid var(--line2)}
.timeline li.k-tracker::before{border-color:var(--info)}
.timeline li.k-note::before{border-color:var(--accent)}
.timeline li.k-todo::before{border-color:var(--ok)}
.timeline .who{font-weight:600;color:var(--text);cursor:pointer}
.timeline .when{color:var(--faint);font-size:11.5px;margin-left:6px}
.empty{color:var(--muted);background:var(--panel);border:1px dashed var(--line2);border-radius:14px;padding:26px;text-align:center}
/* the TODO list and the timeline side by side; minmax(0,…), not 1fr: a 1fr column is never narrower than the longest
   word in it (a path in a TODO), and that made the whole board wider than a phone */
.cols{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:0 28px;align-items:start}
/* one column: the TODO first */
@media (max-width:900px){.cols{grid-template-columns:minmax(0,1fr)}}
/* ---- TODO: the human's own, then what agents suggest. Only the board in Atrium (html.embedded) edits it: it asks the
   host, which holds the login; opened on its own the list is read-only ---- */
.todo-add{display:flex;gap:6px;margin:0 0 10px}
.todo-add input{flex:1;min-width:0;font:inherit;font-size:13px;color:var(--text);background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:6px 10px;outline:none}
.todo-add input:focus{border-color:var(--accent)}
.todo-add input::placeholder{color:var(--faint)}
.todo-add button{flex:none;width:32px;border-radius:10px;border:1px solid var(--line);background:var(--bg2);color:var(--text2);font:400 18px/1 var(--sans);cursor:pointer}
.todo-add button:hover{border-color:var(--line2);color:var(--text)}
.todos{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}
.todo{display:flex;align-items:flex-start;gap:4px;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:4px 4px 4px 2px}
.todo-main{flex:1;min-width:0;padding:3px 0}
.todo-text{font-size:13px;line-height:1.45}
.todo-why{font-size:12px;color:var(--muted);margin-top:2px}
.todo-meta{font-size:11.5px;color:var(--faint);margin-top:2px}
.todo-meta .who{color:var(--muted);font-weight:600;cursor:pointer}
.todo button{flex:none;border:0;background:none;padding:0;cursor:pointer;width:26px;height:26px;border-radius:7px;display:grid;place-items:center;color:var(--faint);font:400 16px/1 var(--sans)}
.todo-box::before{content:"";width:15px;height:15px;border:1.5px solid var(--line2);border-radius:5px;display:grid;place-items:center;font:700 11px/1 var(--sans);color:var(--panel)}
.todo-box:hover::before{border-color:var(--accent)}
.todo.done .todo-box::before{content:"✓";background:var(--ok);border-color:var(--ok)}
.todo.done .todo-text{text-decoration:line-through;color:var(--muted)}
.todo-acts{display:flex;flex:none}
.todo-acts button:hover{background:var(--bg2);color:var(--text)}
.todo-acts .accept{color:var(--ok);font-weight:700;font-size:14px}
.todos.sug .todo{border-style:dashed;background:transparent;padding-left:10px} /* tentative until accepted */
.todo-group{display:flex;align-items:center;gap:8px;margin:14px 0 8px;font:600 11px/1 var(--sans);letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.todo-group .count,.todo-done summary .count{font:500 11px var(--sans);letter-spacing:0;text-transform:none;color:var(--muted);background:var(--bg2);border:1px solid var(--line);border-radius:99px;padding:1px 7px}
details.todo-done{border:0;border-radius:0;padding:0;margin:14px 0 0}
.todo-done summary{display:flex;align-items:center;gap:8px;font:600 11px/1 var(--sans);letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
.todo-empty{color:var(--muted);font-size:12.5px;margin:2px 0}
.todo.pending,.todo-auto.pending{opacity:.5;pointer-events:none}
/* the agent Atrium started for a TODO (todo_agent.py): where it stands; a tap opens its chat */
.todo-run{display:flex;align-items:baseline;gap:6px;font-size:12px;color:var(--muted);margin-top:3px;cursor:pointer}
.todo-run .dot{width:7px;height:7px;align-self:center}
.todo-run .txt{min-width:0}
.todo-run .when{color:var(--faint);font-size:11.5px;white-space:nowrap}
.todo-run.st-working,.todo-run.st-starting{color:var(--accent2)}
.todo-run.st-starting .dot{background:var(--accent);animation:pulse 1.6s ease-in-out infinite}
.todo-run.st-waiting,.todo-run.st-approval{color:var(--warn)}
.todo-run.st-approval .dot{background:var(--warn);box-shadow:0 0 0 3px var(--warn-bg)}
.todo-run.st-stopped,.todo-run.st-failed{color:var(--err)}
.todo-run.st-stopped .dot,.todo-run.st-failed .dot{background:var(--err)}
.todo-run:is(.st-queued,.st-deleted){color:var(--faint);cursor:default}
.todo-run.st-reopened .dot{background:var(--ok)}
.todo-acts .run{color:var(--accent2);font-size:12px}
/* the TODO heading's switch: agents do these TODOs, or only when one's ▶ is pressed */
.todo-auto{margin-left:auto;display:inline-flex;align-items:center;gap:6px;font:600 11px/1 var(--sans);letter-spacing:.02em;color:var(--muted);background:var(--bg2);border:1px solid var(--line);border-radius:99px;padding:5px 10px 5px 8px;cursor:pointer}
.todo-auto::before{content:"";width:8px;height:8px;border-radius:50%;border:1.5px solid var(--faint);box-sizing:border-box}
.todo-auto.on{color:var(--accent2);background:var(--accent-bg);border-color:transparent}
.todo-auto.on::before{background:var(--accent);border-color:var(--accent)}
html:not(.embedded) :is(.todo-add,.todo-acts,.todo-auto,.tile-act,.arch-acts){display:none}
html:not(.embedded) .todo-box{pointer-events:none}
/* a mouse brings the action buttons with it; a finger has them showing */
@media (hover:hover){.todos:not(.sug) .todo-acts,.tile .tile-act{opacity:0}.todo:hover .todo-acts,.todo:focus-within .todo-acts,.tile:hover .tile-act,.tile:focus-within .tile-act{opacity:1}}
@media (pointer:coarse){.todo button{width:30px;height:30px}.todo-add button{width:36px}.todo-add input{min-height:34px}.todo-auto{min-height:30px}.agent-view>.agent-page>.page-bar{--row:30px}.agent-head :is(.open-chat,.head-btn){height:30px}.tile-act,.arch-acts button{width:30px;height:30px}.agents-archived summary{min-height:30px}}
/* ---- design system for agent-authored cards ---- */
table{border-collapse:collapse;width:100%;font-size:13px;margin:.6em 0}
th,td{border-bottom:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
th{font-weight:600;color:var(--muted);font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;background:var(--bg2)}
code{font:12.5px var(--mono);background:var(--bg2);border:1px solid var(--line);border-radius:5px;padding:1px 5px}
pre{font:12.5px/1.5 var(--mono);background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:12px 14px;overflow:auto}
pre code{background:none;border:0;padding:0}
details{border:1px solid var(--line);border-radius:10px;padding:8px 12px;margin:.6em 0}
summary{cursor:pointer;font-weight:600}
blockquote{margin:.6em 0;padding:2px 14px;border-left:3px solid var(--line2);color:var(--text2)}
.muted{color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:.6em 0}
.kpi{background:var(--bg2);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.kpi .value{font:500 24px/1.1 var(--serif)}
.kpi .label{color:var(--muted);font-size:12px;margin-top:4px}
.badge{display:inline-block;font:600 11px/1 var(--sans);padding:4px 8px;border-radius:99px;background:var(--bg2);color:var(--text2);border:1px solid var(--line);vertical-align:middle}
.badge.ok{background:var(--ok-bg);color:var(--ok);border-color:transparent}
.badge.warn{background:var(--warn-bg);color:var(--warn);border-color:transparent}
.badge.err{background:var(--err-bg);color:var(--err);border-color:transparent}
.badge.info{background:var(--info-bg);color:var(--info);border-color:transparent}
.callout{border-radius:10px;padding:10px 14px;margin:.6em 0;background:var(--bg2);border:1px solid var(--line)}
.callout.ok{background:var(--ok-bg);border-color:transparent}
.callout.warn{background:var(--warn-bg);border-color:transparent}
.callout.err{background:var(--err-bg);border-color:transparent}
.callout.info{background:var(--info-bg);border-color:transparent}
ul.files{list-style:none;padding:0;margin:.5em 0}
ul.files li{font:12.5px var(--mono);padding:3px 0;border-bottom:1px dashed var(--line)}
.add{color:var(--ok)}.del{color:var(--err)}
/* ---- a narrow board: a phone, or a panel beside the chat. Type a size down (the app's is set by --fs in
   web/src/responsive.css), the header stacked so the headline gets the width ---- */
@media (max-width:700px){
html,body{font-size:12px}
.wrap{padding:16px 14px 40px}
header.top{flex-direction:column;align-items:flex-start;gap:8px;padding-bottom:12px}
.meta{text-align:left;white-space:normal;font-size:11px}
.eyebrow{font-size:10px;margin-bottom:6px}
h1{font-size:20px}
.headline{font-size:13px;margin-top:6px}
h2{font-size:15px;margin:22px 0 10px}
.overview{padding:10px 14px;margin-top:12px}
.agents{grid-template-columns:minmax(0,1fr);gap:10px} /* 0: a long name ellipsizes, not widens every tile past the screen */
.archived-list{grid-template-columns:minmax(0,1fr);gap:8px}
.tile{padding:10px 12px;gap:6px}
.tile .name{font-size:13px}.tile .doing{font-size:12px}.tile .summary{font-size:11.5px}
.arch-tile{padding:8px 8px 8px 10px}
.arch-name{font-size:12px}.arch-sub{font-size:11.5px}.arch-meta{font-size:10.5px}
.agent-view>.agent-page>.page-bar{margin:0 -14px;padding:6px 8px}
.agent-view>.agent-page>.agent-head{margin-top:14px}
.agent-head .name{font-size:18px}.agent-head .doing{font-size:12.5px}.agent-head .summary{font-size:12px}.agent-head .foot{font-size:11px}
.card>header{padding:10px 14px 0}.card>header .title{font-size:14px}
.card-body{padding:8px 14px 12px}
.card-body h1{font-size:17px}.card-body h2{font-size:15px}.card-body h3{font-size:13.5px}.card-body h4{font-size:12.5px}
table{font-size:11.5px}code,pre{font-size:11px}
.kpi .value{font-size:19px}
.timeline li{font-size:12px}
.cols{column-gap:18px}
.todo-text,.todo-add input{font-size:12px}.todo-why{font-size:11.5px}.todo-meta{font-size:11px}
.todo-run{font-size:11.5px}.todo-run .when{font-size:11px}
.tile .latest{font-size:11.5px}
}
/* a phone's narrow screen: the way back is its arrow alone, and the agent's name gets the room */
@media (max-width:480px){.agent-view>.agent-page>.page-bar .back{padding:0}.agent-view>.agent-page>.page-bar .back .lbl{display:none}}
"""

JS = r"""
(function(){
  var q = new URLSearchParams(location.search), theme = q.get('theme');
  if(!theme || theme==='system'){ theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'; }
  document.documentElement.setAttribute('data-theme', theme);
  function rel(ts){ var s=(Date.now()/1000-ts); if(s<45) return 'just now'; if(s<3600) return Math.round(s/60)+'m ago';
    if(s<86400) return Math.round(s/3600)+'h ago'; return Math.round(s/86400)+'d ago'; }
  function tick(){ document.querySelectorAll('[data-ts]').forEach(function(el){ var t=+el.getAttribute('data-ts'); if(t) el.textContent=rel(t); }); }
  var embedded = window.parent !== window;
  if(embedded) document.documentElement.classList.add('embedded');
  // What the server last sent: each region's HTML (a region that comes again the same is left as it is, its open
  // <details> too, and nothing is laid out again), and what is round them. Read before tick() rewrites the times, and
  // kept as it came: the page itself may differ from it (the browser's own attributes on a field being typed in). The
  // agents' pages are compared template by template instead (syncPages): they are most of the board.
  var last, skeleton;
  // the board's own regions: not one inside another (the Tracker's overview may hold anything) or in the open agent's page
  function regions(root){ return [].slice.call(root.querySelectorAll('[data-region]')).filter(function(r){ return !r.parentElement.closest('[data-region], .agent-view'); }); }
  function remember(wrap){
    last = {};
    regions(wrap).forEach(function(r){ var n = r.getAttribute('data-region'); if(n !== 'pages') last[n] = r.innerHTML; });
    skeleton = emptied(wrap);
  }
  function emptied(wrap){  // the board without what is in its regions: copied without it, not copied whole and emptied
    function copy(n){
      var c = n.cloneNode(n.nodeName === 'TEMPLATE');
      if(!(n.nodeType === 1 && n.hasAttribute('data-region')) && n.nodeName !== 'TEMPLATE')
        for(var k = n.firstChild; k; k = k.nextSibling) c.appendChild(copy(k));
      return c;
    }
    return copy(wrap).innerHTML;
  }
  // the agents' pages as the server sent them: a template whose content is the same (data-v) stays the same node, in
  // the order they came
  function syncPages(mine, next){
    var have = {};
    [].slice.call(mine.children).forEach(function(t){ have[t.getAttribute('data-agent')] = t; });
    var want = [].slice.call(next.children).map(function(t){
      var old = have[t.getAttribute('data-agent')];
      return old && old.getAttribute('data-v') === t.getAttribute('data-v') ? old : document.importNode(t, true);
    });
    var at = mine.firstElementChild;  // what is before it is in place
    want.forEach(function(t){ if(t === at) at = at.nextElementSibling; else mine.insertBefore(t, at); });
    while(at){ var gone = at; at = at.nextElementSibling; gone.remove(); }
  }
  remember(document.querySelector('.wrap'));
  tick(); setInterval(tick, 30000);
  // An agent's page, opened from its tile or its name: a copy of its <template> (only the page being read is in the
  // document), and a push brings in just the parts of it that changed. Its cards come in the order they came, the newest
  // showing; ‹ › and the list behind the count bring in another from its template. One picked there stays while the page
  // is open, and a dot on › then says that a newer one came
  var view = null, homeY = 0, built = {}, picked = {}, listed = '', activeSid = null, pendingNav = null;
  // the board's own parts, from its top: an agent's card (or the Tracker's overview) may use the same names
  function views(){ return document.querySelector('body > .wrap > .agent-view'); }
  function tpls(){ return [].slice.call(document.querySelectorAll('body > .wrap > [data-region="pages"] > template')); }
  function tpl(sid){ return tpls().filter(function(t){ return t.getAttribute('data-agent') === sid; })[0]; }
  function page(){ var v = views(); return v && [].slice.call(v.children).filter(function(c){ return c.classList.contains('agent-page'); })[0]; }
  function part(root, name){ return root ? [].slice.call(root.children).filter(function(c){ return c.getAttribute('data-part') === name; })[0] : null; }
  function slot(){ return part(page(), 'results'); }
  function bar(){ return part(page(), 'bar'); }
  function own(el){ var b = el && el.closest('.page-bar'); return b && b === bar() ? b : null; }  // the page's bar, not one an agent drew in its card
  function shown(s){ return [].slice.call(s.children).filter(function(c){ return c.classList.contains('card'); })[0]; }
  function vers(s){
    var kept = [].slice.call(s.children).filter(function(c){ return c.tagName === 'TEMPLATE'; });
    return kept.length ? kept : [shown(s)].filter(Boolean);
  }
  function vid(el){ return el.getAttribute('data-key') + '@' + el.getAttribute('data-at'); }
  function index(){ var s = slot(), cur = s && shown(s); return cur ? vers(s).map(vid).indexOf(vid(cur)) : -1; }
  function show(i){
    var s = slot(), vs = s ? vers(s) : [], n = vs.length, cur = s && shown(s), pager = bar() && bar().querySelector('.pager');
    if(!pager || !vs[i]) return;
    if(vid(cur) !== vid(vs[i])){ cur.replaceWith(vs[i].content.firstElementChild.cloneNode(true)); tick(); }
    pager.querySelector('[data-nav="-1"]').disabled = i === 0;
    pager.querySelector('[data-nav="1"]').disabled = i === n - 1;
    pager.querySelector('.pager-n').textContent = (i + 1) + ' / ' + n;
    pager.querySelector('select').selectedIndex = i;
    if(i === n - 1){ delete picked[view]; page().classList.remove('fresh'); }
    else picked[view] = {v: vid(vs[i]), newest: picked[view] ? picked[view].newest : vid(vs[n - 1])};
  }
  function covered(){ var b = bar(); return b ? b.offsetHeight : 0; }  // what the bar covers at the top of the window
  function go(i){  // read from its start: down a long card the bar stays in view, the card's top doesn't
    var s = slot();
    if(!s || !vers(s)[i]) return;
    show(i);
    var top = s.getBoundingClientRect().top - covered();
    if(top < 0) window.scrollBy(0, top - 8);
  }
  function repick(){
    var s = slot(), p = view && picked[view], vs = s ? vers(s) : [], i = p ? vs.map(vid).indexOf(p.v) : -1;
    if(!p) return;
    if(i < 0){ delete picked[view]; page().classList.remove('fresh'); return; }  // gone (removed, or past the history's cap): the newest shows
    show(i);
    page().classList.toggle('fresh', !!picked[view] && vid(vs[vs.length - 1]) !== p.newest);
  }
  function parts(root){ var o = {}; [].slice.call(root.children).forEach(function(c){ var n = c.getAttribute('data-part'); if(n) o[n] = c.outerHTML; }); return o; }
  // the list behind the name: every agent with a page, in the order they came (the rail's). Made here, not in each page:
  // a list in each would make the board grow with the square of its agents
  function listAgents(){
    var sel = bar() && bar().querySelector('.pick select');
    if(!sel) return;
    var all = tpls().map(function(t){ return [t.getAttribute('data-agent'), t.getAttribute('data-name')]; }), key = JSON.stringify([view, all]);
    if(key === listed && sel.options.length) return;
    sel.textContent = '';
    all.forEach(function(a){ sel.appendChild(new Option(a[1], a[0], false, a[0] === view)); });
    listed = key;
  }
  function markActive(){
    document.querySelectorAll('.agents > .tile[data-agent]').forEach(function(el){
      var on = !!activeSid && el.getAttribute('data-agent') === activeSid;
      el.classList.toggle('active', on);
      if(on) el.setAttribute('aria-current', 'true'); else el.removeAttribute('aria-current');
    });
    document.querySelectorAll('.archived-list > .arch-tile[data-session]').forEach(function(el){
      var on = !!activeSid && el.getAttribute('data-session') === activeSid;
      el.classList.toggle('active', on);
      if(on) el.setAttribute('aria-current', 'true'); else el.removeAttribute('aria-current');
    });
  }
  function openPage(sid, again, notify){  // again: the page that was showing, made again (a reload, a new layout) as it was read
    var t = tpl(sid), v = views();
    if(!t || !v) return false;
    if(!view) homeY = window.pageYOffset;
    if(!again) delete picked[sid];  // opened anew: its newest card
    v.innerHTML = '';
    v.appendChild(t.content.cloneNode(true));
    built = parts(t.content.firstElementChild);
    view = sid; listed = '';
    document.documentElement.setAttribute('data-view', 'agent');
    listAgents(); tick(); repick();
    if(!again) window.scrollTo(0, 0);
    if(notify && embedded) window.parent.postMessage({type:'atrium:board-select', sessionId: sid}, '*');
    return true;
  }
  function goHome(){
    if(!view) return;
    view = null;
    document.documentElement.removeAttribute('data-view');
    views().innerHTML = '';
    window.scrollTo(0, homeY);
  }
  // Host → board sync: highlight the open chat's tile on board home, and when navigate is true, follow it onto its
  // page (or back to board home if the chat is new/archived/not on the board yet, so another agent's page never stays up).
  function syncSession(sid, navigate){
    activeSid = sid || null;
    markActive();
    if(!navigate){ pendingNav = null; return; }
    if(!activeSid){ pendingNav = null; goHome(); return; }
    if(view === activeSid){ pendingNav = null; return; }
    if(openPage(activeSid)){ pendingNav = null; }
    else {
      if(view) goHome();
      pendingNav = activeSid;
    }
  }
  // after a push: the open page takes in the parts of it that changed, and the card picked in it stays; an agent that
  // left the board (archived) leaves the board's home showing. y: where it was read, when the push emptied the page
  function refresh(y){
    if(!view) return;
    var t = tpl(view), p = page();
    if(!t){ goHome(); return; }
    if(!p){ openPage(view, true); window.scrollTo(0, y || 0); return; }
    var next = t.content.firstElementChild, now = parts(next), changed = false;
    Object.keys(now).forEach(function(n){
      var mine = part(p, n);
      if(!mine || (now[n] === built[n] && !mine.classList.contains('pending') && !mine.querySelector('.pending'))) return;
      mine.replaceWith(part(next, n).cloneNode(true));
      changed = true;
    });
    built = now;
    if(changed){ tick(); repick(); }
    listAgents();  // a bar that came again comes with an empty list; an agent came or went
  }
  document.addEventListener('change', function(e){
    var sel = e.target;
    if(sel.tagName !== 'SELECT' || !own(sel)) return;
    if(sel.closest('.pager')) go(sel.selectedIndex);
    else if(sel.value && sel.value !== view){ pendingNav = null; openPage(sel.value, false, true); }  // the list of agents behind the name
  });
  document.addEventListener('focusin', function(e){
    if(e.target && e.target.id === 'todo-input') pendingNav = null;
  });
  // board mutations are done by the host (Atrium), which holds the login; the board it pushes back shows the result
  function todo(msg){ msg.type = 'atrium:todo'; window.parent.postMessage(msg, '*'); }
  function agentAct(msg){ msg.type = 'atrium:agent'; window.parent.postMessage(msg, '*'); }
  function addTodo(){
    var i = document.getElementById('todo-input'), t = i && i.value.trim();
    if(t){ todo({action:'add', text:t}); i.value = ''; }
  }
  // no <form>: a sandbox without allow-forms drops a form's submit before its submit event
  document.addEventListener('keydown', function(e){
    if(e.target.id === 'todo-input' && e.key === 'Enter' && !e.isComposing && e.keyCode !== 229){ e.preventDefault(); addTodo(); }
    if(e.key === 'Enter' && e.target.matches && e.target.matches('.agents > .tile[data-agent]')){ pendingNav = null; openPage(e.target.getAttribute('data-agent'), false, true); }
    // ← → on a page's ‹ ›, as on them
    var nav = (e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !(e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) && e.target.closest && e.target.closest('.pager button');
    if(own(nav)){
      e.preventDefault(); go(index() + (e.key === 'ArrowLeft' ? -1 : 1));
      if(nav.disabled) bar().querySelector('.pager button:not(:disabled)').focus();  // at an end: the other one, for the way back
    }
  });
  document.addEventListener('click', function(e){
    pendingNav = null;
    var t = e.target, nav = t.closest('.pager button');
    if(own(nav)){ go(index() + +nav.getAttribute('data-nav')); return; }
    if(own(t.closest('[data-go="home"]'))){ goHome(); return; }
    if(t.closest('.card-body')) return;  // what an agent drew in its card is its own
    var act = t.closest('[data-act]');
    if(act){
      if(embedded){
        var a = act.getAttribute('data-act'), li = act.closest('[data-todo]'), sid = act.getAttribute('data-sid');
        if(a === 'add') addTodo();
        else if(a === 'auto'){ act.classList.add('pending'); todo({action:'auto', on: act.getAttribute('aria-pressed') !== 'true'}); }
        else if(li){ li.classList.add('pending'); todo({action:a, id:li.getAttribute('data-todo')}); }
        else if(sid){
          var host = act.closest('.tile, .arch-tile, .agent-head') || act;
          host.classList.add('pending');
          agentAct({action:a, sessionId:sid});
        }
      }
      return;
    }
    if(t.closest('a,summary')) return;
    var ag = t.closest('[data-agent]');  // an agent's tile or name: its page
    if(ag){ openPage(ag.getAttribute('data-agent'), false, true); return; }
    var el = t.closest('[data-session]');  // its chat (Open chat, a TODO's agent, an agent no longer on the board)
    if(!el || (t.closest('button') && !t.closest('button[data-session]'))) return;
    if(embedded) window.parent.postMessage({type:'atrium:open-session', sessionId: el.getAttribute('data-session')}, '*');
  });
  // "View on board" in Atrium's chat: a card (the first of these sessions' that has it: the agent, then the one it was
  // forked from; of a key published again, the version published at the call's time) on its agent's page, or a TODO (by
  // its id, else by its text) on the board's home, unfolded, shown, scrolled to and lit up; the host hears when it isn't
  // on the board (its agent archived, the TODO dismissed)
  function words(s){ return String(s || '').split(/\s+/).filter(Boolean).join(' ').toLowerCase(); }
  function focusOn(f){
    pendingNav = null;
    var el = null, best = null;
    if(f.card){
      // at: when the chat's call was made, a moment before its card: the key's version nearest it, of those not
      // published well before it (one published again unchanged has the later time). With nth (a Codex turn read back
      // has times at its ends alone), at and until are the times round the call, which was the key's nth publish after
      // at: the first of the sessions with versions in between has it. Without at, or with no such version, the newest
      // of the first of the sessions that has the key
      var near = null;
      (f.sessions || []).forEach(function(sid, rank){
        var t = tpl(sid), s = t && part(t.content.firstElementChild, 'results'), within = [];
        (s ? vers(s) : []).forEach(function(v, i){
          if(v.getAttribute('data-key') !== f.card) return;
          var at = +v.getAttribute('data-at'), d = at - (f.at || Infinity), off = f.nth == null && d >= -5 ? Math.abs(d) : 1e12 + rank * 1e6 - i;
          if(f.nth != null && d >= 0 && !(at > f.until + 2)) within.push({sid: sid, i: i});
          if(!best || off < best.off) best = {sid: sid, i: i, off: off};
        });
        if(!near && within.length) near = within[Math.min(f.nth, within.length - 1)];
      });
      best = near || best;
      if(best && (best.sid === view || openPage(best.sid))){ show(best.i); el = slot(); }
    } else {
      goHome();  // the TODO list is there
      var todos = [].slice.call(document.querySelectorAll('[data-todo]')), text = words(f.text).slice(0, 300);
      el = todos.filter(function(li){ return f.todo && li.getAttribute('data-todo') === f.todo; })[0] ||
        todos.filter(function(li){ var t = li.querySelector('.todo-text'); return text && t && words(t.textContent) === text; })[0] || null;
    }
    if(!el){ window.parent.postMessage({type:'atrium:not-on-board', todo: !f.card}, '*'); return; }
    var fold = el.closest('details'); if(fold) fold.open = true;
    // at once: lit when it is there; on an agent's page, below its bar
    window.scrollTo(0, Math.max(0, el.getBoundingClientRect().top + window.pageYOffset - 16 - (view ? covered() : 0)));
    el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
  }
  // The board as the server has it now, swapped in where it differs (the scroll stays). Embedded in Atrium the host
  // pushes it; opened on its own the page fetches it.
  function take(html, focus){
    var doc = new DOMParser().parseFromString(html, 'text/html');
    // From a newer Atrium than this page (the host pushes right after a restart): its stylesheet comes in too, or an
    // open board keeps the old layout, the Home Screen app's until it is closed. A new script can't come in that way:
    // the page loads again, at the theme it shows, on the agent's page it shows, and with what it was to scroll to.
    var js = doc.getElementById('board-js'), css = doc.getElementById('board-css'), own = document.getElementById('board-css');
    if(js && js.textContent !== document.getElementById('board-js').textContent){
      if(!embedded){ location.reload(); return; }  // on its own: what it was showing is kept as it goes (pagehide)
      location.replace(location.pathname + '?theme=' + document.documentElement.getAttribute('data-theme') +
        (view ? '&view=' + encodeURIComponent(view) : '') + (focus ? '&focus=' + encodeURIComponent(JSON.stringify(focus)) : ''));
      return;
    }
    if(css && css.textContent !== own.textContent) own.textContent = css.textContent;
    var next = doc.querySelector('.wrap'), cur = document.querySelector('.wrap');
    if(!next || !cur) return;
    if(emptied(next) === skeleton){
      // region by region: what is between them, the TODO's input, stays, with what is being typed in it and the
      // phone's keyboard up
      var open = {}, mine = {};
      cur.querySelectorAll('details[id]').forEach(function(d){ open[d.id] = d.open; });
      regions(cur).forEach(function(r){ mine[r.getAttribute('data-region')] = r; });
      regions(next).forEach(function(r){
        var name = r.getAttribute('data-region'), m = mine[name];
        if(!m) return;
        if(name === 'pages') syncPages(m, r);
        else if(r.innerHTML !== last[name] || m.querySelector('.pending')) m.innerHTML = r.innerHTML;
      });
      cur.querySelectorAll('details[id]').forEach(function(d){ if(d.id in open) d.open = open[d.id]; });
    } else {  // laid out differently (a new Atrium): all of it, but for the field being typed in
      var field = document.getElementById('todo-input'), typing = document.activeElement === field, y = window.pageYOffset;
      cur.innerHTML = next.innerHTML;  // an agent's page with it: where it was read, before the page went short
      var fresh = document.getElementById('todo-input');
      if(field && fresh){ fresh.replaceWith(field); if(typing) field.focus(); }
    }
    remember(next);
    refresh(y);
    tick();
    markActive();
    if(focus){ pendingNav = null; focusOn(focus); }
    else if(pendingNav && pendingNav === activeSid && tpl(pendingNav) && document.activeElement !== document.getElementById('todo-input')){
      if(openPage(pendingNav)) pendingNav = null;
    }
  }
  window.addEventListener('message', function(e){
    var d = e.data || {};
    if(d.type === 'atrium:board-html' && d.html) take(d.html, d.focus);
    if(d.type === 'atrium:theme' && d.theme){ document.documentElement.setAttribute('data-theme', d.theme); }
    if(d.type === 'atrium:sync-session') syncSession(d.sessionId, !!d.navigate);
  });
  if(q.get('view')) openPage(q.get('view'), true);
  if(embedded && q.get('focus')){
    window.addEventListener('load', function(){ try { focusOn(JSON.parse(q.get('focus'))); } catch(err){} });
  }
  // Opened on its own: what changed comes in every 20 s, and at once when the page shows again. Loaded whole instead, the
  // page went blank and back every 20 s, which on a phone is a page that keeps reloading. The file itself (no server)
  // can't be fetched, so that one still loads again. Its agent's page, the card picked in it and where it was read are
  // kept whenever it goes out of sight, for the load that brings it back (a phone may throw a page away out of sight).
  if(window.top === window){
    var mark = 'atrium-board-picked:' + location.pathname, kept = {};
    if('scrollRestoration' in history) history.scrollRestoration = 'manual';  // an agent's page is made after the load
    try { kept = JSON.parse(sessionStorage.getItem(mark)) || {}; } catch(err){}
    picked = kept.picked || {};
    if(kept.view && openPage(kept.view, true)){ homeY = kept.homeY || 0; window.scrollTo(0, kept.y || 0); }
    else window.scrollTo(0, (kept.view ? kept.homeY : kept.y) || 0);  // its agent gone (archived): the home, where it was
    var keep = function(){
      try { sessionStorage.setItem(mark, JSON.stringify({view: view, picked: picked, y: window.pageYOffset, homeY: homeY})); } catch(err){}
    };
    window.addEventListener('pagehide', keep);
    document.addEventListener('visibilitychange', function(){ if(document.hidden) keep(); });
    if(location.protocol === 'file:') setTimeout(function(){ location.reload(); }, 20000);
    else {
      // got: what the last pull brought. The same again (an idle board, most of the time) is not parsed again: on a phone
      // that is the whole page on the main thread every 20 s. Nothing here waits on it (a TODO's .pending is embedded only)
      var pulling = false, got = null, pull = function(){
        if(pulling || document.hidden) return;
        pulling = true;
        fetch(location.href, {cache: 'no-store'}).then(function(r){
          // logged out: the login page, which comes back here (as the app does); the server away: as it is until it answers
          if(r.status === 401) location.assign('/login?next=' + encodeURIComponent(location.pathname + location.search));
          return r.ok ? r.text() : null;
        }).then(function(html){
          if(html && html !== got && html.indexOf('id="board-js"') >= 0){ got = html; take(html); }
        }).catch(function(){}).then(function(){ pulling = false; });
      };
      setInterval(pull, 20000);
      document.addEventListener('visibilitychange', pull);
    }
  }
})();
"""


def _e(s: Any) -> str:
    return html.escape(str(s or ""), quote=True)


def _ts(t: float | None) -> str:
    if not t:
        return ""
    return f'<span data-ts="{t:.0f}">{time.strftime("%m-%d %H:%M", time.localtime(t))}</span>'


def _agent_order(a: dict[str, Any]) -> tuple[int, float]:
    rank = {"waiting": 0, "blocked": 1, "working": 2, "done": 3, "idle": 4}.get(a.get("status", "idle"), 5)
    live = (a.get("stats") or {}).get("live")
    if live in ("running", "waiting"):
        rank = min(rank, 0 if live == "waiting" else 2)
    return (rank, -(a.get("updated_at") or 0))


def _status(a: dict[str, Any]) -> str:
    """The status an agent shows: its own, unless its process says otherwise (it waits for an approval, it runs)."""
    st = a.get("status") or "idle"
    live = (a.get("stats") or {}).get("live")
    if live == "waiting":
        return "waiting"
    if live == "running" and st in ("idle", "done"):
        return "working"
    return st


def _foot(a: dict[str, Any]) -> str:
    stats = a.get("stats") or {}
    live = stats.get("live")
    foot = []
    if live:
        foot.append(f"<span>● {_e(LIVE_LABEL.get(live, live))}</span>")
    if stats.get("harness") and stats["harness"] != "claude-code":
        foot.append(f"<span>◆ {_e(stats['harness'])}</span>")
    if stats.get("branch") and stats.get("workspace_gone"):  # its worktree was removed; it continues once moved
        foot.append(f"<span>⎇ <s>{_e(stats['branch'])}</s> ({'worktree ' if stats.get('worktree') else ''}removed)</span>")
    elif stats.get("branch"):
        foot.append(f"<span>⎇ {_e(stats['branch'])}{' (worktree)' if stats.get('worktree') else ''}</span>")
    if stats.get("files_changed"):
        n = int(stats["files_changed"])
        foot.append(f"<span>{n} file{'' if n == 1 else 's'} changed</span>")
    last = stats.get("last_active") or a.get("updated_at")
    if last:
        foot.append(f"<span>{_ts(last)}</span>")
    return "".join(foot)


def _versions(a: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """An agent's cards in the order they came (``history``: what a card published again replaced), as (key, card)."""
    return sorted([(h.get("key") or "main", h) for h in a.get("history") or []] + list((a.get("cards") or {}).items()),
                  key=lambda kc: kc[1].get("updated_at") or 0)


CARDS = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h10M7 13h6"/></svg>'


def _roadmap_window(steps: list[dict[str, Any]], cap: int = 6) -> tuple[int, int]:
    """Return [start, end) slice centered on the active step so narrow cards stay readable."""
    n = len(steps)
    if n <= cap:
        return (0, n)
    focus = next((i for i, s in enumerate(steps) if s.get("status") == "in_progress"), None)
    if focus is None:
        focus = next((i for i, s in enumerate(steps) if s.get("status") == "blocked"), None)
    if focus is None:
        focus = next((i for i, s in enumerate(steps) if s.get("status") == "todo"), None)
    if focus is None:
        focus = n - 1
    half = (cap - 1) // 2
    if focus <= half:
        return (0, cap - 1)
    if focus >= n - 1 - half:
        return (n - (cap - 1), n)
    mid = cap - 2
    start = focus - mid // 2
    end = start + mid
    if start == 1:
        return (0, cap - 1)
    if end == n - 1:
        return (n - (cap - 1), n)
    return (start, end)


def _tile_roadmap(rm: dict[str, Any] | None) -> str:
    if not isinstance(rm, dict):
        return ""
    goal = rm.get("goal") or ""
    raw_steps = rm.get("steps")
    steps = [s for s in (raw_steps if isinstance(raw_steps, list) else []) if isinstance(s, dict) and s.get("label")]
    if not goal and not steps:
        return ""
    done = sum(1 for s in steps if s.get("status") == "done")
    count = f"{done}/{len(steps)}" if steps else ""
    start, end = _roadmap_window(steps, cap=6)
    left_hidden = start
    right_hidden = len(steps) - end
    nodes = []
    if left_hidden > 0:
        left_all_done = all(s.get("status") == "done" for s in steps[:start])
        chip_cls = "rm-st-done" if left_all_done else ""
        line_cls = "rm-st-done" if steps[start - 1].get("status") == "done" else ""
        chip_txt = f"✓{left_hidden}" if left_all_done else f"+{left_hidden}"
        tip = _e(f"{left_hidden} earlier step{'s' if left_hidden != 1 else ''}")
        nodes.append(
            f'<div class="rm-tile-fold" title="{tip}">'
            f'<div class="rm-tile-rail"><span class="rm-tile-line rm-st-none"></span>'
            f'<span class="rm-tile-chip {chip_cls}">{chip_txt}</span>'
            f'<span class="rm-tile-line {line_cls}"></span></div>'
            f'<span class="rm-tile-lbl">&nbsp;</span></div>'
        )
    for i in range(start, end):
        s = steps[i]
        st = s.get("status") or "todo"
        left_cls = "rm-st-none" if i == 0 else ("rm-st-done" if steps[i - 1].get("status") == "done" else "")
        right_cls = "rm-st-none" if i == len(steps) - 1 else ("rm-st-done" if st == "done" else "")
        tip = _e(f"{s['label']}" + (f" — {s['note']}" if s.get("note") else ""))
        st_cls = f"rm-st-{_e(st)}"
        nodes.append(
            f'<div class="rm-tile-node" title="{tip}">'
            f'<div class="rm-tile-rail"><span class="rm-tile-line {left_cls}"></span>'
            f'<span class="rm-tile-dot {st_cls}"></span>'
            f'<span class="rm-tile-line {right_cls}"></span></div>'
            f'<span class="rm-tile-lbl {st_cls}">{_e(s["label"])}</span></div>'
        )
    if right_hidden > 0:
        line_cls = "rm-st-done" if steps[end - 1].get("status") == "done" else ""
        tip = _e(f"{right_hidden} more step{'s' if right_hidden != 1 else ''}")
        nodes.append(
            f'<div class="rm-tile-fold" title="{tip}">'
            f'<div class="rm-tile-rail"><span class="rm-tile-line {line_cls}"></span>'
            f'<span class="rm-tile-chip">+{right_hidden}</span>'
            f'<span class="rm-tile-line rm-st-none"></span></div>'
            f'<span class="rm-tile-lbl">&nbsp;</span></div>'
        )
    track = f'<div class="rm-tile-track">{"".join(nodes)}</div>' if nodes else ""
    count_html = f'<span class="rm-tile-count">{count}</span>' if count else ""
    head = (
        f'<div class="rm-tile-head"><span class="rm-tile-goal" title="{_e(goal)}">{_e(goal or "Roadmap")}</span>'
        f"{count_html}</div>"
    )
    return f'<div class="rm-tile">{head}{track}</div>'


ARCHIVE = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></svg>'
UNARCHIVE = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h2"/><path d="M20 8v11a2 2 0 0 1-2 2h-2"/><path d="m9 15 3-3 3 3"/><path d="M12 12v9"/></svg>'
CHEV = '<svg class="chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>'
PREV = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>'
NEXT = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>'
BACK = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M12 19l-7-7 7-7"/></svg>'
DOWN = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>'


def _tile(a: dict[str, Any]) -> str:
    """An agent on the board's home; a tap opens its page."""
    sid, st, name, versions = _e(a.get("session_id")), _status(a), a.get("name") or "Agent", _versions(a)
    prog = int(a.get("progress") or 0)
    rm_html = _tile_roadmap(a.get("roadmap"))
    latest = ""
    if versions:  # what its page opens on
        n = len(versions)
        latest = (f'<div class="latest">{CARDS}<span class="t">{_e(versions[-1][1].get("title"))}</span>'
                  f'{f"<span class=n>{n} cards</span>" if n > 1 else ""}</div>')
    arch_btn = f'<button type="button" class="tile-act" data-act="archive" data-sid="{sid}" aria-label="Archive agent" title="Archive">{ARCHIVE}</button>'
    return f"""
<div class="tile st-{_e(st)}" data-agent="{sid}" tabindex="0" role="link" aria-label="{_e(name)}: its page">
  <div class="row"><span class="dot"></span><span class="name" title="{_e(name)}">{_e(name)}</span><span class="pill">{_e(STATUS_LABEL.get(st, st))}</span></div>
  <div class="progress" title="{prog}%"><span style="width:{prog}%"></span></div>
  {rm_html}
  <div class="doing">{_e(a.get('doing')) or '<span class="muted">—</span>'}</div>
  {f'<div class="summary">{_e(a.get("summary"))}</div>' if a.get('summary') else ''}
  {latest}
  <div class="foot">{_foot(a)}{arch_btn}</div>
</div>"""


def _archived_order(a: dict[str, Any]) -> float:
    stats = a.get("stats") or {}
    return -(stats.get("archived_at") or stats.get("last_active") or a.get("updated_at") or 0)


def _archived_tile(a: dict[str, Any]) -> str:
    """An archived agent card inside the folded Archived section; a tap opens its chat, buttons restore or remove it."""
    sid = _e(a.get("session_id"))
    name = a.get("name") or "Agent"
    stats = a.get("stats") or {}
    when = stats.get("archived_at") or stats.get("last_active") or a.get("updated_at")
    sub = a.get("doing") or a.get("summary") or ""
    n_cards = len(_versions(a))
    meta_parts = []
    if n_cards:
        meta_parts.append(f"{n_cards} card{'' if n_cards == 1 else 's'}")
    if when:
        meta_parts.append(_ts(when))
    meta = f'<span class="arch-meta">{" · ".join(meta_parts)}</span>' if meta_parts else ""
    acts = (f'<span class="arch-acts">'
            f'<button type="button" class="unarch" data-act="unarchive" data-sid="{sid}" aria-label="Unarchive agent" title="Unarchive">{UNARCHIVE}</button>'
            f'<button type="button" data-act="remove-agent" data-sid="{sid}" aria-label="Remove card from board" title="Remove from board">×</button>'
            f'</span>')
    return f"""
<div class="arch-tile" data-session="{sid}">
  <div class="arch-main">
    <div class="arch-row"><span class="dot"></span><span class="arch-name" title="{_e(name)}">{_e(name)}</span>{meta}</div>
    {f'<div class="arch-sub">{_e(sub)}</div>' if sub else ''}
  </div>{acts}
</div>"""


def _card(key: str, c: dict[str, Any]) -> str:
    return f"""<article class="card" data-key="{_e(key)}" data-at="{c.get('updated_at') or 0:.3f}">
  <header><span class="title">{_e(c.get('title'))}</span><span class="when">{_ts(c.get('updated_at'))}</span></header>
  <div class="card-body">{c.get('html') or ''}</div>
</article>"""


def _agent_page(a: dict[str, Any], entries: list[dict[str, Any]]) -> str:
    """An agent's page, in a template until it is opened: its bar (back to the home, the agent over a list of them all,
    ‹ › and the count over a list of its cards), where it stands, its cards and its timeline. The cards come in the order
    they came, the newest showing; each is in a template too, for ‹ › and the list to bring in: only the one showing is in
    the page, so the ids of a diagram in it are its own. The parts (``data-part``) are what a push replaces one by one;
    the list of agents is filled in when the page opens, from the templates' names."""
    sid, name, st = _e(a.get("session_id")), _e(a.get("name") or "Agent"), _status(a)
    versions = _versions(a)
    cards = [_card(k, c) for k, c in versions]
    n, pager, kept = len(cards), "", ""
    if n > 1:
        options = "".join(f'<option{" selected" if i == n - 1 else ""}>{i + 1}. {_e(c.get("title"))} · '
                          f'{time.strftime("%m-%d %H:%M", time.localtime(c.get("updated_at") or 0))}</option>' for i, (_, c) in enumerate(versions))
        pager = (f'<span class="pager"><button type="button" data-nav="-1" aria-label="Earlier card" title="Earlier card">{PREV}</button>'
                 f'<span class="pager-pos"><span class="pager-n">{n} / {n}</span><select aria-label="All cards of {name}">{options}</select></span>'
                 f'<button type="button" data-nav="1" aria-label="Later card" title="Later card" disabled>{NEXT}</button></span>')
        kept = "".join(f'<template data-key="{_e(k)}" data-at="{c.get("updated_at") or 0:.3f}">{card}</template>' for (k, c), card in zip(versions, cards))
    bar = (f'<div class="page-bar" data-part="bar"><button type="button" class="back" data-go="home" aria-label="Back to the board" title="Back to the board">'
           f'{BACK}<span class="lbl">Board</span></button><span class="pick"><span class="name">{name}</span>{DOWN}'
           f'<select aria-label="Another agent\'s page"></select></span>{pager}</div>')
    prog = int(a.get("progress") or 0)
    rm_html = _tile_roadmap(a.get("roadmap"))
    head_acts = (f'<span class="head-acts">'
                 f'<button type="button" class="head-btn" data-act="archive" data-sid="{sid}" aria-label="Archive agent" title="Archive">{ARCHIVE}<span>Archive</span></button>'
                 f'<button type="button" class="open-chat" data-session="{sid}">Open chat</button>'
                 f'</span>')
    head = f"""<header class="agent-head st-{_e(st)}" data-part="head">
  <div class="row"><span class="dot"></span><h1 class="name">{name}</h1><span class="pill">{_e(STATUS_LABEL.get(st, st))}</span></div>
  <div class="progress" title="{prog}%"><span style="width:{prog}%"></span></div>
  {rm_html}
  <div class="doing">{_e(a.get('doing')) or '<span class="muted">—</span>'}</div>
  {f'<div class="summary">{_e(a.get("summary"))}</div>' if a.get('summary') else ''}
  <div class="foot">{_foot(a)}{head_acts}</div>
</header>"""
    results = (f'<div class="slot" data-part="results">{cards[-1]}{kept}</div>' if n else
               '<div class="slot none" data-part="results"><div class="empty">No results yet: the cards this agent publishes show here.</div></div>')
    tl = "".join(_entry(t) for t in entries) or '<li class="muted">Nothing yet.</li>'
    inner = (f'<section class="agent-page">{bar}{head}<h2>Results</h2>{results}'
             f'<h2>Timeline</h2><ul class="timeline" data-part="timeline">{tl}</ul></section>')
    v = hashlib.blake2b(f"{sid}\n{name}\n{inner}".encode(), digest_size=8).hexdigest()  # what a push compares
    return f'<template data-agent="{sid}" data-name="{name}" data-v="{v}">{inner}</template>'


def _opens(sid: str | None, agents: dict[str, Any]) -> str:
    """What a tap on an agent's name opens: its page, or its chat once it has none (archived)."""
    a = agents.get(sid or "")
    return f'data-agent="{_e(sid)}"' if a and not (a.get("stats") or {}).get("archived") else f'data-session="{_e(sid)}"'


def _entry(t: dict[str, Any], agents: dict[str, Any] | None = None) -> str:
    """A line of a timeline: the board's (``agents``: whose name it starts with), or an agent's own page's."""
    who = f'<span class="who" {_opens(t.get("session_id"), agents)}>{_e(t.get("agent"))}</span> ' if agents is not None and t.get("agent") else ""
    return f"""<li class="k-{_e(t.get('kind'))}">{who}{_e(t.get('text'))}<span class="when">{_ts(t.get('ts'))}</span></li>"""


def is_suggestion(t: dict[str, Any]) -> bool:
    """An agent's suggestion the human hasn't accepted (nor has anyone done it)."""
    return t.get("source") == "agent" and not t.get("accepted") and not t.get("done")


def in_list_since(t: dict[str, Any]) -> float:
    """When a TODO got into the human's list: added there, or accepted."""
    if t.get("source") == "agent":
        return t.get("accepted_at") or t.get("updated_at") or t.get("created_at") or 0
    return t.get("created_at") or 0


def due_for_agent(t: dict[str, Any], since: float) -> bool:
    """An open TODO of the human's that an agent takes on by itself while the board's switch is on: one with none yet,
    which got into their list after ``since`` (``todo_auto_since``)."""
    return not t.get("done") and not is_suggestion(t) and not t.get("worker") and in_list_since(t) >= since


def _who(t: dict[str, Any], agents: dict[str, Any]) -> str:
    return f'<span class="who" {_opens(t.get("session_id"), agents)}>{_e(t.get("agent") or "Agent")}</span>' if t.get("session_id") else _e(t.get("agent"))


# the line a TODO's agent (todo_agent.py) gets under it, by where it stands
WORKER_LABEL = {
    "queued": "Queued for an agent",
    "starting": "An agent is starting on it",
    "working": "Agent working",
    "approval": "Agent waits for your approval",
    "waiting": "Agent needs you",
    "stopped": "Agent stopped",
    "failed": "No agent could start",
    "deleted": "Its agent was deleted",
    "reopened": "Reopened: tell its agent what is missing",
}
RUN_AGAIN = {"stopped": "Continue", "failed": "Try again", "deleted": "Start a new agent"}  # ↻ on the TODO


def worker_state(t: dict[str, Any], agents: dict[str, Any]) -> str | None:
    """Where the agent doing an open TODO stands: its ``worker.state``, or what its process does now (the human
    answered it, it asks for an approval). None: it has none."""
    w = t.get("worker")
    if not w or t.get("done"):
        return None
    st = w.get("state") or "working"
    live = ((agents.get(w.get("session") or "") or {}).get("stats") or {}).get("live")
    if st == "starting":
        return st
    if live == "waiting":
        return "approval"
    if live in ("starting", "running"):
        return "working"
    return "reopened" if st == "done" else st


def _todo(t: dict[str, Any], agents: dict[str, Any], auto: bool, since: float) -> str:
    sug, done = is_suggestion(t), bool(t.get("done"))
    w = t.get("worker") or {}
    run = ""
    if done:
        who = _e(t["done_by"])
        if w.get("session") and w.get("name") == t.get("done_by"):  # its agent: a tap opens its page, as any agent's name
            who = f'<span class="who" {_opens(w["session"], agents)}>{who}</span>'
        meta = f"done by {who} · " if t.get("done_by") else "done "
        meta += _ts(t.get("done_at"))
    else:
        meta = ("" if sug else "from " if t.get("source") == "agent" else "via ") + _who(t, agents) + " · " if t.get("agent") else ""
        meta += _ts(t.get("created_at"))
        st = None if sug else worker_state(t, agents) or ("queued" if auto and due_for_agent(t, since) else None)
        if st:
            label = WORKER_LABEL[st] + (f": {w['error']}" if st in ("stopped", "failed") and w.get("error") else "")
            opens = f' data-session="{_e(w["session"])}"' if w.get("session") and st not in ("queued", "deleted") else ""
            when = f' <span class="when">{_ts(w.get("at"))}</span>' if st not in ("queued", "deleted") and w.get("at") else ""
            run = f'<div class="todo-run st-{st}"{opens}><span class="dot"></span><span class="txt">{_e(label)}</span>{when}</div>'
    box = "" if sug else (f'<button class="todo-box" data-act="{"reopen" if done else "done"}" aria-label="{"Not done" if done else "Done"}" '
                          f'title="{"Not done" if done else "Done"}"></button>')
    if sug:
        acts = ('<button class="accept" data-act="accept" aria-label="Add to my TODOs" title="Add to my TODOs">✓</button>'
                '<button data-act="remove" aria-label="Dismiss" title="Dismiss">×</button>')
    else:
        acts = '<button data-act="remove" aria-label="Delete" title="Delete">×</button>'
        st = worker_state(t, agents)
        if not done and st is None:
            acts = '<button class="run" data-act="run" aria-label="Have an agent do it now" title="Have an agent do it now">▶</button>' + acts
        elif not done and st in RUN_AGAIN:
            acts = f'<button class="run" data-act="run" aria-label="{RUN_AGAIN[st]}" title="{RUN_AGAIN[st]}">↻</button>' + acts
    return f"""<li class="todo{' done' if done else ''}" data-todo="{_e(t.get('id'))}">{box}<div class="todo-main">
<div class="todo-text">{_e(t.get('text'))}</div>{f'<div class="todo-why">{_e(t.get("why"))}</div>' if t.get('why') and not done else ''}
{run}<div class="todo-meta">{meta}</div></div><span class="todo-acts">{acts}</span></li>"""


def _todos(todos: list[dict[str, Any]], agents: dict[str, Any], auto: bool, since: float) -> tuple[int, str]:
    """How many of the human's are open, and the list: theirs, agents' suggestions, done (folded)."""
    mine = sorted((t for t in todos if not t.get("done") and not is_suggestion(t)), key=lambda t: -(t.get("created_at") or 0))
    sug = sorted((t for t in todos if is_suggestion(t)), key=lambda t: -(t.get("created_at") or 0))
    done = sorted((t for t in todos if t.get("done")), key=lambda t: -(t.get("done_at") or 0))

    def items(ts: list[dict[str, Any]]) -> str:
        return "".join(_todo(t, agents, auto, since) for t in ts)

    out = f'<ul class="todos">{items(mine)}</ul>' if mine else '<p class="todo-empty">Nothing open.</p>'
    if sug:
        out += f'<div class="todo-group">Suggested by agents <span class="count">{len(sug)}</span></div><ul class="todos sug">{items(sug)}</ul>'
    if done:
        out += f'<details class="todo-done" id="todo-done"><summary>Done <span class="count">{len(done)}</span></summary><ul class="todos">{items(done)}</ul></details>'
    return len(mine), out


def render_board(state: dict[str, Any], project_name: str, project_path: str, todo_auto: bool = False) -> str:
    everyone = state.get("agents") or {}
    shown = [a for a in everyone.values() if not (a.get("stats") or {}).get("archived")]
    archived = sorted((a for a in everyone.values() if (a.get("stats") or {}).get("archived")), key=_archived_order)
    agents = sorted(shown, key=_agent_order)
    active = sum(1 for a in agents if a.get("status") in ("working", "waiting", "blocked") or (a.get("stats") or {}).get("live") in ("running", "waiting"))
    ov = state.get("overview") or {}

    empty_agents = (
        '<div class="empty">No active agents. Start one from Atrium, or restore an archived one below.</div>'
        if archived else
        '<div class="empty">No agents yet. Start one from Atrium — it will appear here.</div>'
    )
    tiles = "".join(_tile(a) for a in agents) or empty_agents
    archived_html = (
        f'<details class="agents-archived" id="agents-archived"><summary>{CHEV}Archived <span class="count">{len(archived)}</span></summary>'
        f'<section class="archived-list">{"".join(_archived_tile(a) for a in archived)}</section></details>'
        if archived else ""
    )

    timeline = list(reversed(state.get("timeline") or []))
    tl_html = "".join(_entry(t, everyone) for t in timeline[:60]) or '<li class="muted">Nothing yet.</li>'
    # a page per agent, in the order they came to the board (the rail's): a new one goes last
    pages = "".join(_agent_page(a, [t for t in timeline if t.get("session_id") == a.get("session_id")][:60]) for a in shown)

    n_todo, todo_html = _todos(state.get("todos") or [], everyone, todo_auto, state.get("todo_auto_since") or 0)
    auto_tip = "Agents do these TODOs: on. Click to turn it off" if todo_auto else "Agents do these TODOs: off (▶ on one starts its agent). Click to turn it on"

    updated = state.get("updated_at") or time.time()
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(project_name)} · Atrium Board</title>
<style id="board-css">{CSS}</style></head>
<body><div class="wrap">
<div class="home">
<header class="top" data-region="top">
  <div>
    <div class="eyebrow">Atrium Board</div>
    <h1>{_e(project_name)}</h1>
    {f'<p class="headline">{_e(ov.get("headline"))}</p>' if ov.get('headline') else ''}
  </div>
  <div class="meta"><b>{len(agents)}</b> agents · <b>{active}</b> active<br>updated {_ts(updated)}<br><span title="{_e(project_path)}">{_e(project_path)}</span></div>
</header>
<section class="overview" data-region="overview">{ov.get('html') or ''}</section>
<div data-region="agents"><h2>Agents <span class="count">{len(agents)}</span></h2>
<section class="agents">{tiles}</section>{archived_html}</div>
<div class="cols">
  <div class="c-todo">
    <h2 data-region="todo-head">TODO <span class="count">{n_todo}</span><button class="todo-auto{' on' if todo_auto else ''}" data-act="auto" aria-pressed="{'true' if todo_auto else 'false'}" aria-label="Agents do these TODOs" title="{auto_tip}">Auto</button></h2>
    <div class="todo-add"><input id="todo-input" type="text" placeholder="Add a TODO…" maxlength="300" enterkeyhint="done" autocomplete="off" aria-label="New TODO"><button data-act="add" aria-label="Add" title="Add">+</button></div>
    <div data-region="todos">{todo_html}</div>
  </div>
  <div class="c-timeline" data-region="timeline"><h2>Timeline</h2><ul class="timeline">{tl_html}</ul></div>
</div>
</div>
<div class="agent-view"></div>
<div data-region="pages">{pages}</div>
</div>
<script id="board-js">{JS}</script>
</body></html>
"""
