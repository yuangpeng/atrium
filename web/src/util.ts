// Small shared helpers.
import type { EditAt, ForkAt, WorktreeTidy } from "./api";

export function timeAgo(ts?: number | null): string {
  if (!ts) return "";
  const s = Date.now() / 1000 - ts;
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m`;
  if (s < 86400) return `${Math.round(s / 3600)}h`;
  if (s < 86400 * 30) return `${Math.round(s / 86400)}d`;
  return new Date(ts * 1000).toLocaleDateString();
}

// made once: toLocaleTimeString and the like build a formatter on every call, and a long chat formats hundreds of times
const CLOCK = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
const DAY = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const DAY_YEAR = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric" });

/** When a message was sent: the time of day; the date before it on another day (and the year, in another year). */
export function fmtClock(ts: number): string {
  const d = new Date(ts * 1000);
  const now = new Date();
  const time = CLOCK.format(d);
  if (d.toDateString() === now.toDateString()) return time;
  return `${(d.getFullYear() === now.getFullYear() ? DAY : DAY_YEAR).format(d)} ${time}`;
}

export function fmtDuration(ms?: number | null): string {
  if (!ms) return "";
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)}s`;
  const totalSec = Math.round(s);
  const m = Math.floor(totalSec / 60);
  const sec = totalSec % 60;
  if (m < 60) return sec ? `${m}m ${sec}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const rem = m % 60;
  return rem ? `${h}h ${rem}m` : `${h}h`;
}

export function basename(p: string): string {
  const parts = p.split("/").filter(Boolean);
  return parts[parts.length - 1] || p;
}

export function relTo(root: string, p: string): string {
  if (p === root) return ".";
  return p.startsWith(root + "/") ? p.slice(root.length + 1) : p;
}

export function shortPath(p: string): string {
  const home = p.match(/^\/Users\/[^/]+/)?.[0];
  return home ? "~" + p.slice(home.length) : p;
}

// Stable warm accent per agent, derived from its id.
const AGENT_HUES = [18, 32, 145, 200, 265, 330, 50, 175];
export function agentColor(id: string): string {
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) >>> 0;
  return `hsl(${AGENT_HUES[h % AGENT_HUES.length]} 45% 52%)`;
}

export function displayName(s: { name: string | null; title: string }): string {
  return s.name || s.title || "Untitled";
}

const EXT_LANG: Record<string, string> = {
  ts: "typescript", tsx: "typescript", js: "javascript", jsx: "javascript", mjs: "javascript", cjs: "javascript",
  py: "python", pyi: "python", rs: "rust", go: "go", java: "java", kt: "kotlin", c: "c", h: "c", cc: "cpp", cpp: "cpp", hpp: "cpp",
  cs: "csharp", rb: "ruby", php: "php", swift: "swift", scala: "scala", sh: "shell", bash: "shell", zsh: "shell",
  json: "json", jsonc: "json", yaml: "yaml", yml: "yaml", toml: "ini", ini: "ini", md: "markdown", markdown: "markdown",
  html: "html", htm: "html", css: "css", scss: "scss", less: "less", sql: "sql", xml: "xml", svg: "xml",
  dockerfile: "dockerfile", lua: "lua", r: "r", dart: "dart", vue: "html", proto: "protobuf", graphql: "graphql", ipynb: "json",
};

/** How the Files panel shows a file as itself (FilePreview), not as text. */
export type PreviewKind = "markdown" | "html" | "svg" | "csv" | "notebook" | "image" | "pdf" | "video" | "audio";
const EXT_PREVIEW: Record<string, PreviewKind> = {
  md: "markdown", markdown: "markdown", html: "html", htm: "html", svg: "svg", csv: "csv", tsv: "csv", ipynb: "notebook",
  png: "image", jpg: "image", jpeg: "image", gif: "image", webp: "image", avif: "image", bmp: "image", ico: "image",
  pdf: "pdf", mp4: "video", webm: "video", mov: "video", m4v: "video", mp3: "audio", wav: "audio", ogg: "audio", m4a: "audio", flac: "audio",
};
/** the kinds that have no text to edit: they are only ever shown as themselves */
export const MEDIA_KINDS: ReadonlySet<PreviewKind> = new Set(["image", "pdf", "video", "audio"]);

export function previewKind(path: string): PreviewKind | null {
  const name = basename(path).toLowerCase();
  return EXT_PREVIEW[name.includes(".") ? name.split(".").pop()! : ""] ?? null;
}

export function languageFor(path: string): string {
  const name = basename(path).toLowerCase();
  if (name === "dockerfile") return "dockerfile";
  if (name === "makefile") return "makefile";
  const ext = name.includes(".") ? name.split(".").pop()! : "";
  return EXT_LANG[ext] ?? "plaintext";
}

export function clsx(...xs: (string | false | null | undefined)[]): string {
  return xs.filter(Boolean).join(" ");
}

/** macOS: ⌘ is the app's modifier; Ctrl keys are the text fields' Emacs bindings there (Ctrl+K: delete to the line's end). */
export const isMac = /mac/i.test((navigator as Navigator & { userAgentData?: { platform: string } }).userAgentData?.platform ?? navigator.platform);

export function throttle<T extends (...a: any[]) => void>(fn: T, ms: number): T {
  let last = 0;
  let timer: number | null = null;
  return ((...args: any[]) => {
    const now = Date.now();
    const run = () => {
      last = Date.now();
      timer = null;
      fn(...args);
    };
    if (now - last >= ms) run();
    else if (timer === null) timer = window.setTimeout(run, ms - (now - last));
  }) as T;
}

/** Whether two fork or edit points are the same point: they are worked out again for every change of the conversation. */
export function samePoint(a?: ForkAt | EditAt | null, b?: ForkAt | EditAt | null): boolean {
  if (a === b) return true;
  if (!a || !b || a.anchor !== b.anchor || a.user_index !== b.user_index) return false;
  return ("after" in a && !!a.after) === ("after" in b && !!b.after) && ("item" in a ? a.item : null) === ("item" in b ? b.item : null);
}

/** What archiving an agent did to its worktree, for a toast (null: it had none). */
export function tidyNote(w: WorktreeTidy | null | undefined): [string, "ok" | "info"] | null {
  if (!w) return null;
  const name = w.branch ? `⎇ ${w.branch}` : "its worktree";
  return w.removed
    ? [`Archived. Its work is merged, so ${name} was removed${w.branch_deleted ? " (branch deleted too)" : ""}.`, "ok"]
    : [`Archived. Kept ${name}: ${w.reason}.`, "info"];
}
