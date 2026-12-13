import { create } from "zustand";
import { useShallow } from "zustand/react/shallow";
import { api, ForkAt, Meta, onLoggedOut, onProjectGone, Project, ProjectInfo, SessionRoadmap, SessionRow } from "./api";
import { socket } from "./ws";
import { EMPTY_DRAFT, hasContent, useDrafts } from "./drafts";
import { throttle } from "./util";
import { syncThemeColor } from "./layout";

export type Panel = "board" | "files" | "changes" | "git" | "terminal" | "requests";
/** What a single-screen layout shows (layout.ts): the chat column or the workspace; wider ones show both. */
export type Pane = "chat" | "workspace";
const PANELS: Panel[] = ["board", "files", "changes", "git", "terminal", "requests"];
export type Theme = "light" | "dark" | "system";

/** Where to put the cursor when a file opens; `external` = read-only, outside the project. */
export interface FileTarget {
  line?: number;
  column?: number;
  endColumn?: number; // on the same line: what is between is selected (a search match)
  external?: boolean;
  content?: string;
}

/** Where "View on board" in the chat goes: card `card` of the first of `sessions` that has one (the agent, then the
 *  one it was forked from…), of a key published again the version published nearest `at` (epoch seconds; the newest
 *  without), or with `nth` (a call with no time of its own) the key's nth published between `at` and `until`. Or a
 *  TODO, by its id when known, else by its text. */
export type BoardTarget = { card: string; sessions: string[]; at?: number; nth?: number; until?: number } | { todo: string | null; text: string };

/** The fork dialog: fork session `sid` from the latest point (`at` null), before a user message or after one of
 *  the agent's steps (`at.after`). */
export interface ForkRequest {
  sid: string;
  at: ForkAt | null;
  text?: string; // the message forked before, offered as the fork's first message
  step?: string; // the step forked after, in a few words
}

interface Toast {
  id: number;
  text: string;
  kind: "info" | "error" | "ok";
}

interface AppState {
  meta: Meta | null;
  projects: Project[];
  project: ProjectInfo | null;
  sessions: SessionRow[];
  sessionId: string | null;
  sessionSelectNonce: number; // bumped on explicit chat selection (so re-clicking the open agent in the rail re-syncs the board)
  subagentId: string | null; // a subagent of the selected session, shown read-only in the chat column
  compactionId: string | null; // ... or the part of its conversation a compaction closed, also read-only
  panel: Panel; // the workspace tab (left, always shown)
  chatOpen: boolean; // the chat column (right)
  boardLink: boolean; // two-way selection sync between chat and board
  pane: Pane; // the one on screen when they take turns (phones); picking an agent shows the chat, a panel the workspace
  railOpen: boolean; // the rail as a drawer over the panes (single layout); going anywhere closes it
  chatWidth: number;
  chatFloor: number; // the chat column's least width that keeps its composer's bar on one line (useChatFloor); 0 without one
  theme: Theme;
  showArchived: boolean;
  pickerOpen: false | "open" | "create"; // the folder dialog: open one, or make a new one
  homeFocus: number; // ⌘K: the home page focuses its search when this changes (0: don't)
  unsaved: string[]; // files with unsaved edits in the editor (FilesPanel): leaving the project asks first
  settingsOpen: boolean | string; // a string: open on that page (a config file's id, or "providers")
  forkRequest: ForkRequest | null;
  // cross-panel requests / change counters
  fileRequest: ({ root?: string; path: string; nonce: number } & FileTarget) | null;
  boardRequest: (BoardTarget & { nonce: number }) | null;
  changesSession: string | null;
  boardVersion: number;
  trackerVersion: number;
  gitVersion: number;
  fsVersion: number;
  reviewVersion: number; // the Code Review Agent's rounds / findings changed
  terminalVersion: number; // a terminal was opened, closed or ended
  fsPaths: string[];
  toasts: Toast[];
  loggedOut: boolean; // a request found the login gone: the page offers to log in again
  roadmapInferring: Record<string, boolean>;

  init: () => Promise<void>;
  refreshMeta: () => Promise<void>;
  loadProjects: () => Promise<void>;
  openProject: (pid: string | null, opened?: boolean) => Promise<boolean>; // false: stayed (unsaved edits kept)
  addProject: (path: string, create?: { git: boolean }) => Promise<void>;
  newChat: () => Promise<void>; // a project in a new folder of its own, opened at a new agent
  goHome: (search?: boolean) => Promise<void>;
  refreshProject: () => Promise<void>;
  refreshSessions: () => Promise<void>;
  setSessionRoadmap: (sid: string, roadmap: SessionRoadmap | null) => void;
  setRoadmapInferring: (sid: string, inferring: boolean, ifNotEndedSince?: number) => void;
  selectSession: (sid: string | null) => void;
  syncSession: (sid: string) => boolean; // board → chat sync: switches session without changing pane or forcing chat open
  selectSubagent: (sid: string, aid: string) => void;
  selectCompaction: (sid: string, cid: string) => void;
  setPanel: (p: Panel) => void;
  setChatOpen: (v: boolean) => void;
  setBoardLink: (v: boolean) => void;
  setPane: (p: Pane) => void;
  setRailOpen: (v: boolean) => void;
  setChatWidth: (w: number) => void;
  setChatFloor: (w: number) => void;
  setTheme: (t: Theme) => void;
  setAutoSave: (on: boolean) => void; // the Files editor's auto-save (settings.json ui.auto_save)
  setCompletion: (on: boolean) => void; // the Files editor's inline completion (settings.json ui.completion)
  setSteer: (on: boolean) => void; // a message sent while the agent works goes into its turn (settings.json ui.steer)
  setShowArchived: (v: boolean) => void;
  setPickerOpen: (v: false | "open" | "create") => void;
  setUnsaved: (names: string[]) => void;
  setSettingsOpen: (v: boolean | string) => void;
  setForkRequest: (r: ForkRequest | null) => void;
  openFile: (path: string, root?: string, target?: FileTarget) => void;
  showOnBoard: (target: BoardTarget) => void;
  reviewChanges: (sid: string | null) => void;
  toast: (text: string, kind?: Toast["kind"]) => void;
}

let unsubProject: (() => void) | null = null;
let gone: string | null = null; // the project found gone, being left (several requests find it at once)
let toastId = 0;
let sessionsAsked = 0; // session-list requests sent
let sessionsShown = 0; // the one whose answer is in the store
const inferTimers = new Map<string, number>();
const inferEndedAt = new Map<string, number>();
const INFER_SAFETY_MS = 60_000;

function clearInferTimer(sid: string) {
  const t = inferTimers.get(sid);
  if (t !== undefined) {
    window.clearTimeout(t);
    inferTimers.delete(sid);
  }
}

function clearAllInferTimers() {
  for (const t of inferTimers.values()) window.clearTimeout(t);
  inferTimers.clear();
  inferEndedAt.clear();
}

/** These fields of the store, rendering again only when one of them changes (a bare useApp() renders on every change:
 *  a session list refreshed, a file written, a toast). */
export function useAppState<K extends keyof AppState>(...keys: K[]): Pick<AppState, K> {
  return useApp(useShallow((s) => Object.fromEntries(keys.map((k) => [k, s[k]])) as Pick<AppState, K>));
}

/** The fresh session list, keeping the rows that didn't change (and the list, if none did): what shows one only
 *  renders again when it changes. */
function keepRows(prev: SessionRow[], next: SessionRow[]): SessionRow[] {
  const old = new Map(prev.map((r) => [r.id, r]));
  const rows = next.map((r) => {
    const o = old.get(r.id);
    return o && JSON.stringify(o) === JSON.stringify(r) ? o : r;
  });
  return rows.length === prev.length && rows.every((r, i) => r === prev[i]) ? prev : rows;
}

function syncUrl(pid: string | null, sid: string | null, aid: string | null = null, cid: string | null = null) {
  const u = new URL(location.href);
  pid ? u.searchParams.set("project", pid) : u.searchParams.delete("project");
  sid ? u.searchParams.set("session", sid) : u.searchParams.delete("session");
  aid ? u.searchParams.set("agent", aid) : u.searchParams.delete("agent");
  cid ? u.searchParams.set("compaction", cid) : u.searchParams.delete("compaction");
  history.replaceState(null, "", u.toString());
}

function applyTheme(t: Theme) {
  const dark = t === "dark" || (t === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  syncThemeColor();
}

export function resolvedTheme(): "light" | "dark" {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export const useApp = create<AppState>((set, get) => {
  const refreshSessionsThrottled = throttle(() => void get().refreshSessions(), 800);
  const refreshProjectThrottled = throttle(() => void get().refreshProject(), 800);

  return {
    meta: null,
    projects: [],
    project: null,
    sessions: [],
    sessionId: null,
    sessionSelectNonce: 0,
    subagentId: null,
    compactionId: null,
    panel: PANELS.find((p) => p === localStorage.getItem("atrium.panel")) ?? "board",
    chatOpen: localStorage.getItem("atrium.chatOpen") !== "0",
    boardLink: localStorage.getItem("atrium.boardLink") !== "0",
    pane: "chat",
    railOpen: false,
    chatWidth: Number(localStorage.getItem("atrium.chatWidth")) || Math.round(Math.min(520, Math.max(400, window.innerWidth * 0.3))),
    chatFloor: 0,
    theme: (localStorage.getItem("atrium.theme") as Theme) || "system",
    showArchived: false,
    pickerOpen: false,
    homeFocus: 0,
    unsaved: [],
    settingsOpen: false,
    forkRequest: null,
    fileRequest: null,
    boardRequest: null,
    changesSession: null,
    boardVersion: 0,
    trackerVersion: 0,
    gitVersion: 0,
    fsVersion: 0,
    reviewVersion: 0,
    terminalVersion: 0,
    fsPaths: [],
    toasts: [],
    loggedOut: false,
    roadmapInferring: {},

    init: async () => {
      applyTheme(get().theme);
      matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(get().theme));
      const [meta] = await Promise.all([api.meta(), get().loadProjects()]);
      set({ meta });
      onLoggedOut(() => set({ loggedOut: true }));
      onProjectGone((pid) => {
        const p = get().project;
        if (p?.id !== pid) return undefined;
        const why = `${p.chat ? "This chat" : "This project"} was removed elsewhere`;
        if (gone !== pid) {
          gone = pid;
          get().toast(why, "error");
          void get().openProject(null).finally(() => (gone = null));
        }
        return why;
      });
      const params = new URLSearchParams(location.search);
      const pid = params.get("project"); // none: the home page
      if (pid && get().projects.some((p) => p.id === pid)) {
        await get().openProject(pid);
        const sid = params.get("session");
        const aid = params.get("agent");
        const cid = params.get("compaction");
        if (sid && aid) get().selectSubagent(sid, aid);
        else if (sid && cid) get().selectCompaction(sid, cid);
        else if (sid) get().selectSession(sid);
      } else if (pid) {
        syncUrl(null, null); // a project that isn't in the list (any more)
      }
      socket.onReconnect(() => {
        clearAllInferTimers();
        void get().refreshSessions();
        get().refreshProject().catch(() => undefined); // its worktrees: one added or removed while the socket was down went unheard
        set((s) => ({ roadmapInferring: {}, boardVersion: s.boardVersion + 1, gitVersion: s.gitVersion + 1, trackerVersion: s.trackerVersion + 1, terminalVersion: s.terminalVersion + 1 }));
      });
      // the composer's toggle changed on another page (its PATCH tells every page): this one's shows it too
      socket.subscribe("ui", (msg) => {
        if (msg.type !== "ui" || !get().meta) return;
        const key = String(msg.path || "").replace(/^ui\./, "");
        set((s) => ({ meta: { ...s.meta!, settings: { ...s.meta!.settings, ui: { ...s.meta!.settings.ui, [key]: msg.value } } } }));
      });
    },

    refreshMeta: async () => {
      set({ meta: await api.meta() });
    },

    loadProjects: async () => {
      set({ projects: await api.projects() });
    },

    openProject: async (pid, opened = false) => {
      const { project: current, unsaved } = get();
      // the editor's open files live in FilesPanel, which goes with the project: same question as closing a tab
      if (pid !== (current?.id ?? null) && unsaved.length && !confirm(`Discard unsaved changes to ${unsaved.length === 1 ? unsaved[0] : `${unsaved.length} files`}?`))
        return false;
      // a chat left as it came (no agent, nothing typed): it goes, folder and all, unless the server finds something
      // in it. Before the home page asks for its list, which would still have it
      if (current?.chat && pid !== current.id && !get().sessionId && !get().sessions.length && !hasContent(useDrafts.getState().byProject[current.id])) {
        if (await api.discardChat(current.id, socket.page).then((r) => r.discarded, () => false)) {
          useDrafts.getState().update(current.id, () => EMPTY_DRAFT); // the harness picked there, say
          void get().loadProjects();
        }
      }
      unsubProject?.();
      unsubProject = null;
      clearAllInferTimers();
      set({ railOpen: false });
      if (!pid) {
        set({ project: null, sessions: [], sessionId: null, sessionSelectNonce: 0, subagentId: null, compactionId: null, homeFocus: 0, roadmapInferring: {} });
        syncUrl(null, null);
        return true;
      }
      const project = await api.project(pid, opened);
      set({ project, sessions: [], sessionId: null, sessionSelectNonce: 0, subagentId: null, compactionId: null, changesSession: null, fileRequest: null, boardRequest: null, forkRequest: null, roadmapInferring: {} });
      syncUrl(pid, null);
      const open = socket.subscribe(`open:${pid}`, () => undefined); // no events: tells the server this page has it open
      const events = socket.subscribe(`project:${pid}`, (msg) => {
        switch (msg.type) {
          case "sessions_changed":
          case "session_state":
            refreshSessionsThrottled();
            break;
          case "board":
            set((s) => ({ boardVersion: s.boardVersion + 1 }));
            break;
          case "session_roadmap":
            if (typeof msg.session_id === "string") get().setSessionRoadmap(msg.session_id, msg.roadmap ?? null);
            break;
          case "session_roadmap_inferring":
            if (typeof msg.session_id === "string") get().setRoadmapInferring(msg.session_id, !!msg.inferring);
            break;
          case "tracker":
            set((s) => ({ trackerVersion: s.trackerVersion + 1 }));
            if (msg.run?.updated_agents) refreshSessionsThrottled();
            break;
          case "fs":
            set((s) => ({ fsVersion: s.fsVersion + 1, fsPaths: msg.paths || [] }));
            break;
          case "review":
            set((s) => ({ reviewVersion: s.reviewVersion + 1 }));
            break;
          case "terminals_changed":
            set((s) => ({ terminalVersion: s.terminalVersion + 1 }));
            break;
          case "git_changed":
          case "git_view":
            set((s) => ({ gitVersion: s.gitVersion + 1 }));
            // `git init` in a plain directory: is_git / worktrees were captured when the project opened
            if (msg.type === "git_changed" && !get().project?.is_git) refreshProjectThrottled();
            break;
          case "worktrees_changed": // the worktree pickers, and agents whose worktree went away
            refreshProjectThrottled();
            refreshSessionsThrottled();
            break;
        }
      });
      unsubProject = () => (open(), events());
      await get().refreshSessions();
      void get().loadProjects();
      return true;
    },

    addProject: async (path, create) => {
      const p = await api.addProject(path, create);
      await get().loadProjects();
      await get().openProject(p.id, true);
      set({ pickerOpen: false });
    },

    newChat: async () => {
      const p = await api.newChat();
      await get().loadProjects();
      if (await get().openProject(p.id, true)) get().selectSession(null); // on one screen: the chat, not the workspace
    },

    goHome: async (search = false) => {
      if (await get().openProject(null)) set({ pickerOpen: false, homeFocus: search ? Date.now() : 0 });
    },

    refreshProject: async () => {
      const p = get().project;
      if (!p) return;
      const fresh = await api.project(p.id);
      if (get().project?.id === p.id) set({ project: fresh });
    },

    refreshSessions: async () => {
      const p = get().project;
      if (!p) return;
      const seq = ++sessionsAsked;
      const archived = get().showArchived;
      try {
        const sessions = await api.sessions(p.id, archived);
        // answers can overtake each other: never go back to an older list, nor show one from before Archived was toggled
        if (seq < sessionsShown || archived !== get().showArchived || get().project?.id !== p.id) return;
        sessionsShown = seq;
        const kept = keepRows(get().sessions, sessions);
        if (kept !== get().sessions) set({ sessions: kept });
      } catch {
        /* transient */
      }
    },

    setSessionRoadmap: (sid, roadmap) => {
      clearInferTimer(sid);
      inferEndedAt.set(sid, Date.now());
      set((s) => {
        const sessions = s.sessions.map((row) => (row.id === sid ? { ...row, roadmap } : row));
        if (!s.roadmapInferring[sid]) return { sessions };
        const next = { ...s.roadmapInferring };
        delete next[sid];
        return { sessions, roadmapInferring: next };
      });
    },
    setRoadmapInferring: (sid, inferring, ifNotEndedSince) => {
      if (inferring) {
        if (ifNotEndedSince !== undefined && (inferEndedAt.get(sid) ?? 0) >= ifNotEndedSince) return;
        clearInferTimer(sid);
        inferTimers.set(
          sid,
          window.setTimeout(() => {
            inferTimers.delete(sid);
            inferEndedAt.set(sid, Date.now());
            set((s) => {
              if (!s.roadmapInferring[sid]) return s;
              const next = { ...s.roadmapInferring };
              delete next[sid];
              return { roadmapInferring: next };
            });
          }, INFER_SAFETY_MS),
        );
      } else {
        clearInferTimer(sid);
        inferEndedAt.set(sid, Date.now());
      }
      set((s) => {
        const cur = !!s.roadmapInferring[sid];
        if (cur === inferring) return s;
        const next = { ...s.roadmapInferring };
        if (inferring) next[sid] = true;
        else delete next[sid];
        return { roadmapInferring: next };
      });
    },

    selectSession: (sid) => {
      get().setChatOpen(true);
      set((s) => ({ sessionId: sid, subagentId: null, compactionId: null, pane: "chat", railOpen: false, sessionSelectNonce: s.sessionSelectNonce + 1 }));
      syncUrl(get().project?.id ?? null, sid);
    },
    syncSession: (sid) => {
      const s = get();
      if (!sid || !s.sessions.some((x) => x.id === sid)) return false;
      if (s.sessionId === sid) return false;
      set({ sessionId: sid, subagentId: null, compactionId: null });
      syncUrl(s.project?.id ?? null, sid);
      return true;
    },
    selectSubagent: (sid, aid) => {
      get().setChatOpen(true);
      set((s) => ({ sessionId: sid, subagentId: aid, compactionId: null, pane: "chat", railOpen: false, sessionSelectNonce: s.sessionSelectNonce + 1 }));
      syncUrl(get().project?.id ?? null, sid, aid);
    },
    selectCompaction: (sid, cid) => {
      get().setChatOpen(true);
      set((s) => ({ sessionId: sid, subagentId: null, compactionId: cid, pane: "chat", railOpen: false, sessionSelectNonce: s.sessionSelectNonce + 1 }));
      syncUrl(get().project?.id ?? null, sid, null, cid);
    },

    setPanel: (p) => {
      localStorage.setItem("atrium.panel", p);
      set({ panel: p, pane: "workspace", railOpen: false });
    },
    setChatOpen: (v) => {
      localStorage.setItem("atrium.chatOpen", v ? "1" : "0");
      set({ chatOpen: v });
    },
    setBoardLink: (v) => {
      localStorage.setItem("atrium.boardLink", v ? "1" : "0");
      set({ boardLink: v });
    },
    setPane: (p) => set({ pane: p }),
    setRailOpen: (v) => set({ railOpen: v }),
    setChatWidth: (w) => {
      localStorage.setItem("atrium.chatWidth", String(Math.round(w)));
      set({ chatWidth: w });
    },
    // measured on every resize of the bar: only a change re-renders those that read the whole store
    setChatFloor: (w) => {
      if (get().chatFloor !== w) set({ chatFloor: w });
    },
    setTheme: (t) => {
      localStorage.setItem("atrium.theme", t);
      applyTheme(t);
      set({ theme: t, boardVersion: get().boardVersion + 1 });
    },
    setAutoSave: (on) => {
      // shown at once; the settings file follows (every page reads it when it loads)
      const put = (v: boolean) => set((s) => (s.meta ? { meta: { ...s.meta, settings: { ...s.meta.settings, ui: { ...s.meta.settings.ui, auto_save: v } } } } : {}));
      put(on);
      api.patchSetting("ui.auto_save", on).catch((e: Error) => {
        put(!on);
        get().toast(e.message, "error");
      });
    },
    setCompletion: (on) => {
      const put = (v: boolean) => set((s) => (s.meta ? { meta: { ...s.meta, settings: { ...s.meta.settings, ui: { ...s.meta.settings.ui, completion: v } } } } : {}));
      put(on);
      api.patchSetting("ui.completion", on).catch((e: Error) => {
        put(!on);
        get().toast(e.message, "error");
      });
    },
    setSteer: (on) => {
      const put = (v: boolean) => set((s) => (s.meta ? { meta: { ...s.meta, settings: { ...s.meta.settings, ui: { ...s.meta.settings.ui, steer: v } } } } : {}));
      put(on);
      api.patchSetting("ui.steer", on).catch((e: Error) => {
        put(!on);
        get().toast(e.message, "error");
      });
    },
    setShowArchived: (v) => {
      set((s) => ({ showArchived: v, sessions: v ? s.sessions : s.sessions.filter((r) => !r.archived) })); // hiding them needs no request
      void get().refreshSessions();
    },
    setPickerOpen: (v) => set({ pickerOpen: v }),
    setUnsaved: (names) => {
      if (names.join("\n") !== get().unsaved.join("\n")) set({ unsaved: names }); // FilesPanel reports on every keystroke
    },
    setSettingsOpen: (v) => set({ settingsOpen: v, railOpen: false }),
    setForkRequest: (r) => set({ forkRequest: r }),
    openFile: (path, root, target) => {
      set({ fileRequest: { path, root, ...target, nonce: Date.now() } });
      get().setPanel("files");
    },
    showOnBoard: (target) => {
      set({ boardRequest: { ...target, nonce: Date.now() } });
      get().setPanel("board");
    },
    reviewChanges: (sid) => {
      set({ changesSession: sid });
      get().setPanel("changes");
    },
    toast: (text, kind = "info") => {
      if (get().toasts.some((t) => t.text === text)) return; // showing already
      const id = ++toastId;
      set((s) => ({ toasts: [...s.toasts, { id, text, kind }] }));
      setTimeout(() => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })), kind === "error" ? 7000 : 3500);
    },
  };
});
