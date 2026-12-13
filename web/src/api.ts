// REST client + shared types for the Atrium backend.

export interface HarnessModel {
  id: string; // a model provider's: "@<provider>/<model id>"
  label: string;
  resolves_to?: string;
  description?: string | null;
  efforts?: string[];
  default_effort?: string | null;
  provider?: string; // the model provider it comes from (Settings → Model providers), else the harness's own
  model?: string; // a provider's model, as the provider names it
  unlabelled?: boolean; // a provider's model offered for want of the gateway's labels: not known to work with this harness
}

/** A model provider as /api/meta sums it up: how many models it gave, what went wrong asking. */
export interface ProviderSummary {
  name: string;
  count: number;
  error: string | null;
  loading: boolean;
}

/** A model provider in the settings form (no key: whether one is set, and its end). */
export interface ProviderInfo {
  name: string;
  base_url: string;
  gemini_base_url?: string | null;
  key_set: boolean;
  key_hint: string;
  overrides?: Record<string, string[]>; // model id → the harnesses it goes to, set by hand (an older server: none)
  models: ProviderModel[];
  counts: Record<string, number>; // models per harness id
  fetched_at: number | null;
  error: string | null;
  loading: boolean;
}

export interface ProviderModel {
  id: string;
  label: string;
  apis: string[]; // what the gateway says the model takes (support_apis)
  harnesses: string[]; // where it goes
  labelled?: boolean; // the gateway says which APIs it takes, in names Atrium knows
  auto?: string[]; // where its labels (or their absence: every harness) send it, unless set by hand
  hand?: boolean; // set by hand (the provider's overrides)
}

/** A provider as the settings form sends it: no api_key keeps the saved key of `key_from` (its name before an edit). */
export interface ProviderInput {
  name: string;
  base_url: string;
  api_key?: string;
  key_from?: string;
  gemini_base_url?: string | null;
  models?: Record<string, string[]>; // model id → the harnesses it goes to, set by hand
}

export interface Harness {
  id: string;
  label: string;
  available: boolean;
  unavailable_reason?: string | null;
  catalog_error?: string;
  permission_modes: { id: string; label: string }[];
  models: HarnessModel[];
  efforts: string[];
  // what a session gets when Atrium doesn't pick: from ~/.claude/settings.json / config.toml (or the CLI's own default)
  config_model?: string | null;
  config_effort?: string | null;
  can_fork?: boolean; // false: its sessions can't be forked
  can_edit?: boolean; // a message already sent can be changed, the conversation going back to it (Claude Code, Codex)
  steer_in_turn?: boolean; // a message sent while a turn runs stays part of it: no going back to it (Claude Code)
}

/** A slash command the composer offers: the harness's built-ins, custom commands, skills… or Atrium's own. */
export interface SlashCommand {
  name: string; // without the prefix
  description: string;
  argument_hint: string;
  aliases: string[];
  source: string | null; // where a custom one is defined (project, user, a plugin, skill, Atrium); null = built in
  prefix: string; // "/", or "$" for Codex skills (mentioned anywhere in a message)
}

export interface HarnessDefaults {
  permission_mode?: string;
  model?: string;
  effort?: string;
  enabled?: boolean;
  binary?: string;
}

/** An edit of the human's in a file, as the next edit's model and the inline completion's get it: lines changed from
 *  `line`, what they were and what they are (editor/nextEdit.ts). */
export interface EditEvent {
  line: number;
  old: string;
  new: string;
}

/** ~/.atrium/settings.json (secrets reduced to booleans). Edited as a raw file in Settings. */
export interface Settings {
  defaults: { harness: string };
  harnesses: Record<string, HarnessDefaults>;
  sessions: { idle_close_minutes: number };
  tracker: { enabled: boolean; harness: string; model: string; effort: string; interval_seconds: number; after_turn_seconds: number };
  git_agent: { harness: string; model: string };
  review_agent?: { auto: boolean; chats: boolean; harness: string; model: string; effort: string; language: string; delay_seconds: number; max_concurrent: number };
  web: { serper_api_key: boolean; jina_api_key: boolean; replace_builtin_web_tools: boolean };
  // the composer's mic (chat/Voice.tsx): on once base_url and asr_model are set
  voice?: { base_url: string; api_key: boolean; asr_model: string; refine_model: string; refine_effort: string };
  // the Files editor's inline completion (editor/completion.ts): there once a model is set; next_edit: its next edits too
  completion?: { model: string; base_url: string; api_key: boolean; effort: string; max_per_minute?: number; next_edit?: boolean };
  // auto_save: the Files editor saves by itself (FilesPanel), as it is told by the toggle in its bar; completion: its
  // inline completion on (the switch beside it); steer: a message sent while the agent works goes into its turn (the
  // composer's toggle), false: it waits for the turn to end
  ui: { theme: "system" | "light" | "dark"; auto_save?: boolean; completion?: boolean; steer?: boolean };
  _error?: string | null;
}

export interface ConfigFileInfo {
  id: string;
  label: string;
  path: string;
  language: "json" | "toml";
  scope: "user" | "project" | "local";
  harness: string;
  hint: string;
  exists: boolean;
}

export interface ConfigFileData extends ConfigFileInfo {
  content: string;
  sha: string | null;
  backup?: string | null;
}

export interface Attachment {
  name: string;
  mime: string;
  path?: string;
  url?: string | null;
}

export interface Upload {
  id: string;
  name: string;
  path: string;
  mime: string;
  size: number;
  url: string;
}

export interface Meta {
  version: string;
  harnesses: Harness[];
  settings: Settings;
  lsp: Record<string, { server: string }>; // Monaco language id -> language server on this machine
  terminal: boolean; // the Terminal panel is on (terminal.enabled, on a Unix server)
  auth: boolean; // the login page is on (off: `atrium --no-auth`)
  // model calls recorded (capture.enabled; its proxy started); megabytes stored, and of them kept apart from capture.max_mb
  capture: { enabled: boolean; running: boolean; mb: number; kept_mb: number };
  features?: string[]; // what an older server didn't do: "quiet_subscriptions" (ws.ts), "provider_models" (a provider's models set by hand)
  providers?: ProviderSummary[]; // the model providers (an older server: none)
}

// ---- model calls the capture recorded (capture.py) ----
export interface CaptureUsage {
  input?: number; // every prompt token, cached ones included
  cached?: number;
  cache_write?: number;
  output?: number;
  reasoning?: number;
}

export interface CaptureSummary {
  api: "anthropic" | "openai" | "gemini" | "other";
  model?: string | null;
  // the agent's loop, a subagent's, a call with no tools (titles…), token counting, the harness having the model summarize
  // the conversation (compaction)
  kind?: "agent" | "sub" | "aux" | "count" | "compact";
  messages?: number;
  tools?: number;
  system?: number; // characters of system prompt
  first?: string | null; // the system prompt's telling line
  stream?: boolean;
  thread?: string; // Codex: the sub-agent thread it was for
  usage?: CaptureUsage;
  stop?: string;
  output?: string; // the start of the answer's text
  calls?: string[]; // the tools it called
  api_error?: string;
}

export interface CaptureRow {
  id: string;
  state: "pending" | "streaming" | "done" | "error" | "cancelled" | "interrupted";
  harness: string;
  session: string;
  method: string;
  path: string;
  host: string;
  started: number;
  ttfb?: number; // seconds to the answer's headers
  duration?: number;
  status?: number;
  req_bytes?: number;
  resp_bytes?: number;
  turn?: { id: string; text: string; ts: number } | null; // the user message its turn answers
  error?: string;
  summary?: CaptureSummary;
  narrowed?: string; // the Accept-Encoding the harness sent, when the proxy narrowed it
  keep?: "compact" | "before-compact"; // left by pruning: a compaction, or the agent's last call before one
  conv?: string; // the conversation it is a call of: until a compaction, every call repeats its first message
}

export interface CaptureBody {
  bytes: number;
  text?: string;
  base64?: string; // not text: what couldn't be decoded (encoding) or isn't UTF-8
  encoding?: string | null;
}

export interface CaptureDetail extends CaptureRow {
  url: string;
  req_headers: [string, string][];
  resp_headers: [string, string][];
  marks: [number, number][]; // [ms after the request, bytes of the answer by then]
  request: CaptureBody;
  response: CaptureBody;
}

export interface Project {
  id: string;
  path: string;
  name: string;
  chat?: boolean; // made by New chat, in ~/.atrium/chats
  exists?: boolean;
  last_opened?: number;
}

export interface Worktree {
  path: string;
  branch: string | null;
  head: string | null;
  detached: boolean;
  locked: boolean | string;
  prunable: boolean | string;
  bare: boolean;
  main: boolean;
}

export interface ProjectInfo extends Project {
  is_git: boolean;
  worktrees: Worktree[];
}

export type LiveState = "starting" | "running" | "idle" | "waiting" | "closed" | "error";
export type AgentStatus = "working" | "waiting" | "blocked" | "done" | "idle";
export type SubagentStatus = "running" | "done" | "failed" | "stopped";

/** An agent spawned by a session (Claude's Agent tool, a Codex sub-agent thread); read-only. */
export interface SubagentRow {
  id: string;
  agent_type: string | null;
  description: string;
  status: SubagentStatus;
  updated_at: number;
  created_at: number | null;
  name: string | null; // Codex nickname
  tool_use_id: string | null; // the parent's tool call that spawned it (Claude)
  model: string | null;
  depth: number;
}

/** A compaction of an agent's context: the conversation before it opens read-only, like a subagent. */
export interface CompactionRow {
  id: string;
  at: number | null; // when it happened
  started_at: number | null; // when the part it closed began
  trigger: "manual" | "auto" | null; // asked for, or the context filled up (Claude)
  tokens: number | null; // the context's size just before
  first_prompt: string; // the first message sent in the part it closed
}

export type RoadmapStepStatus = "done" | "in_progress" | "todo" | "blocked";

export interface RoadmapStep {
  id: string;
  label: string;
  status: RoadmapStepStatus;
  note?: string;
}

export interface SessionRoadmap {
  goal: string;
  steps: RoadmapStep[];
  updated_at?: number;
  source?: "agent" | "user" | "tracker" | "auto";
}

export interface SessionRow {
  id: string;
  harness: string;
  name: string | null;
  title: string;
  role: "worker" | "git" | "review";
  reviews: string | null; // a Code Review Agent's: the agent it reviews
  cwd: string;
  worktree: boolean;
  branch: string | null;
  workspace_gone: boolean; // its directory no longer exists (worktree removed): it continues once moved
  created_at: number | null;
  updated_at: number;
  live: LiveState | null;
  pending: number;
  status: AgentStatus | null;
  progress: number | null;
  doing: string | null;
  roadmap?: SessionRoadmap | null;
  first_prompt: string;
  archived: boolean;
  created_by: "atrium" | "external";
  effort: string;
  subagents: SubagentRow[]; // oldest first, nested ones included
  compactions: CompactionRow[]; // oldest first; the chat shows the conversation since the last
  forked_from: { session: string; name: string | null; exists: boolean } | null;
  todo: string | null; // the board TODO Atrium started it for: the rail puts it in a section of its own
}

/** An agent on the home page: what its status dot, line and avatar need from its session row. */
export type AgentBrief = Pick<
  SessionRow, "id" | "harness" | "name" | "title" | "live" | "pending" | "status" | "progress" | "doing" | "created_at" | "updated_at"
>;

/** A project on the home page. Archived and missing ones come without headline, git and agents. */
export interface HomeProject {
  id: string;
  path: string;
  name: string;
  exists: boolean;
  chat: boolean; // made by New chat, in ~/.atrium/chats
  last_opened: number | null;
  open_count: number | null; // times the human opened it (Frequent)
  pinned_at: number | null;
  archived_at: number | null;
  headline?: string; // the Tracker's one-liner
  git?: { branch: string | null; changed: number } | null;
  agents?: AgentBrief[]; // workers, not archived
  error?: string;
}

/** Fork before a user message: keep everything up to the turn holding chat item `anchor`
 *  (the last harness item shown before it); `user_index` is the message's position among user messages.
 *  With `after`: fork after the agent's item `anchor` instead — keep the model step holding it (its reply and what
 *  its tools returned), in the middle of a turn too; `user_index` is then the message that turn answers. */
export interface ForkAt {
  anchor: string | null;
  user_index: number;
  after?: boolean;
}

/** A message to change (api.editMessage): its item id, and as for a fork the last harness item shown before it
 *  (null: nothing, it opens the conversation) and its position among the user's messages. */
export interface EditAt {
  item: string;
  anchor: string | null;
  user_index: number;
}

export type ForkWorkspace = { kind: "same" } | { kind: "worktree"; path: string } | { kind: "new"; branch: string };

/** Where an agent moves to (after its worktree was removed): the project directory, a worktree, a new one. */
export type MoveWorkspace = { kind: "root" } | { kind: "worktree"; path: string } | { kind: "new"; branch: string; base?: string };

/** What archiving an agent did to its worktree: removed (it was the last agent there, its work merged and committed), or why not. */
export type WorktreeTidy = { removed: true; path: string; branch: string | null; branch_deleted: boolean } | { removed: false; path: string; branch: string | null; reason: string };

/** What a forked worktree's files are: as at the fork point, as when the turn it is in began with the agent's edits up
 *  to it made again (a point in the middle of a turn), the source's current files, or just the commit. */
export type ForkFiles = "fork-point" | "turn" | "current" | "committed";

/** A chat item; `ts`: when it was sent or made (epoch seconds), when known (Codex records it per turn only). */
export type Item = (
  // command: a slash command, not a prompt; steer: sent into a running turn, which keeps it (nothing to go back to or fork from)
  | { kind: "user"; id: string; text: string; attachments?: Attachment[]; command?: boolean; steer?: boolean }
  | { kind: "text"; id: string; text: string }
  | { kind: "command_output"; id: string; text: string } // what a slash command printed
  | { kind: "thinking"; id: string; text: string; parent?: string }
  | { kind: "tool"; id: string; name: string; input: Record<string, any>; parent?: string }
  | { kind: "tool_result"; id: string; content: string; is_error: boolean; attachments?: Attachment[]; parent?: string }
  | {
      kind: "permission";
      id: string;
      tool: string;
      input: Record<string, any>;
      title?: string | null;
      display_name?: string | null;
      description?: string | null;
      reason?: string | null;
      blocked_path?: string | null;
      can_remember: boolean;
    }
  | { kind: "permission_resolved"; id: string; decision: string }
  | {
      kind: "result";
      id: string;
      subtype: string;
      is_error: boolean;
      duration_ms: number;
      cost_usd: number | null;
      turns: number;
      text?: string | null;
      terminal_reason?: string | null;
      goal_active?: boolean; // the thread's goal is still pursued: Codex starts its next turn itself
    }
  | {
      kind: "system";
      id: string;
      subtype: string;
      text: string;
      detail?: string; // more text, shown folded (a compaction's summary)
      compaction?: string; // a compaction (subtype compact): the part before opens read-only
      goal?: string; // subtype goal: what happened to the thread's goal (set, paused, complete…, "turn": a turn it started)
      model?: string;
      effort?: string | null;
      permission_mode?: string;
      tool_use_id?: string | null;
      agent_id?: string | null;
    }
  | { kind: "error"; id: string; text: string }
  | { kind: "delta"; text: string; replay?: boolean } // replay: the reply so far, for a chat shown midway (it replaces)
  | { kind: "state"; state: LiveState }
  | { kind: "usage"; id: string; used: number | null; max: number | null } // context window gauge, latest wins
  | { kind: "queue"; id: string; queued: Queued[] } // the messages waiting for the turn to end (steering off), latest wins
  | { kind: "goal"; id: string; goal: Goal | null } // the thread's goal (Codex's /goal), latest wins
) & { ts?: number };

/** A message sent with steering off: it waits for the turn to end, then goes (sessions.send's queue). */
export interface Queued { id: string; text: string; ts: number; attachments?: Attachment[]; error?: string; held?: boolean } // held: stopped, it goes with the next message

/** What a Codex thread is told to keep working toward, turn after turn, and how far it got. */
export interface Goal {
  objective: string;
  status: "active" | "paused" | "blocked" | "usage_limited" | "budget_limited" | "complete";
  tokens_used: number;
  token_budget: number | null;
  time_used: number; // seconds spent on it, in its turns
  created_at?: number | null;
}

export interface BoardAgent {
  session_id: string;
  name: string;
  status: AgentStatus;
  progress: number;
  doing: string;
  summary: string;
  updated_at: number;
  source: string;
  cards: Record<string, { title: string; html: string; updated_at: number }>;
  stats: Record<string, any>;
}

export interface Snapshot {
  live: boolean;
  state: LiveState | null;
  items: Item[];
  pending: string[];
  settings: SessionSettings;
  session: SessionRow | null;
  board: BoardAgent | null;
  queued?: Queued[];
}

export interface SessionSettings {
  model: string;
  effort: string;
  mode: string;
}

export interface TrackerRun {
  ts: number;
  reason: string;
  sessions?: number;
  events?: number;
  skipped?: string;
  error?: string;
  cost_usd?: number;
  duration_ms?: number;
  updated_agents?: number;
  harness?: string;
}

/** An HTML file in the project or one of its worktrees (``root``), which the Board panel can show. */
export interface BoardPage {
  root: string;
  path: string; // relative to root
  mtime: number;
  size: number;
}

export interface TrackerStatus {
  enabled: boolean;
  interval: number;
  harness: string;
  running: boolean;
  next_run: number;
  runs: TrackerRun[];
}

/** A shell on the server (atrium/terminal.py); its bytes go over /ws/terminal/<pid>/<id>. */
export interface TerminalInfo {
  id: string;
  root: string; // the project directory or a worktree it started in
  shell: string; // e.g. "zsh"
  cols: number;
  rows: number;
  created_at: number;
  exit_code: number | null; // set once its shell ended (negative: killed by that signal); an `exit` 0 removes it
}

export interface DirEntry {
  name: string;
  path: string;
  type: "dir" | "file";
  size?: number;
  git?: string;
}

export interface FileData {
  root: string; // "" outside the project
  path: string; // relative to root; absolute outside the project
  abs: string;
  external?: boolean; // outside the project (an agent's report in /tmp, a download): read-only
  size: number;
  mtime: number;
  binary: boolean;
  too_large?: boolean;
  content: string | null;
  sha: string | null;
}

// Find in Files (search.py): matching lines by file, a line's matches as [start, end) in its text as sent
export interface SearchResults {
  files: { path: string; matches: { line: number; col: number; text: string; ranges: number[][] }[]; more: number }[];
  total: number; // lines sent
  more: number; // matching lines past the first 200 of a file: counted, not sent
  truncated: boolean; // stopped at the limit (or the time limit: error says so)
  engine: string;
  elapsed: number;
  error: string | null; // a bad regular expression, a search that ran out of time
}

export interface ChangeFile {
  path: string;
  rel: string;
  status: "created" | "modified" | "deleted" | "created+deleted";
  edits: number;
  tools: string[];
  added: number;
  removed: number;
  unchanged: boolean;
  drift: boolean;
  reviewed: boolean;
  last_ts: number | null;
  baseline_source: "snapshot" | "transcript" | "head" | "unknown";
  detected: boolean;
  gone: boolean; // its checkout was removed: the file as the agent left it, read-only
}

export interface ChangeDetail {
  path: string;
  rel: string;
  baseline: string | null;
  baseline_source: "snapshot" | "transcript" | "head" | "unknown";
  agent_final: string | null;
  current: string | null;
  exists: boolean;
  sha: string | null;
  gone: boolean;
}

export interface AgentChanges {
  session: SessionRow;
  files: number;
  unreviewed: number;
  added: number;
  removed: number;
}

/** A Code Review Agent finding: the human adopts or dismisses it; adopted ones are sent to the agent. */
export interface ReviewFinding {
  id: string; // "1", "2"… within its round
  severity: "P0" | "P1" | "P2" | "P3";
  title: string;
  file: string; // relative to the agent's directory
  line: number | null;
  end_line: number | null;
  problem: string;
  suggestion: string;
  status: "open" | "adopted" | "dismissed" | "sent";
}

export interface ReviewRound {
  n: number;
  state: "queued" | "running" | "done" | "stopped" | "failed";
  trigger: "auto" | "manual" | "chat";
  reason: string;
  scope?: "new" | "all";
  files?: { rel: string; status: string; added: number; removed: number }[];
  summary: string;
  findings: ReviewFinding[];
  created_at: number;
  started_at?: number;
  ended_at?: number;
  error?: string;
}

/** A message for the agent drafted by the reviewer: nothing is sent until the human presses Send. */
export interface ReviewDraft {
  id: number;
  text: string;
  at: number;
  status: "pending" | "sent" | "cancelled" | "replaced";
  round: number | null;
  sent_text?: string;
}

export interface ReviewView {
  worker: string;
  session: string | null; // the review session (role "review")
  auto: boolean;
  auto_own: boolean | null; // this agent's own choice; null = the setting
  rounds: ReviewRound[]; // oldest first
  drafts: ReviewDraft[];
  outbox: { text: string; at: number } | null; // waiting for the agent's turn to end
}

/** Per agent, for the review inbox. */
export interface ReviewSummary {
  session: string | null;
  state: ReviewRound["state"] | null;
  round: number;
  open: number; // findings of the last round still to send (open or adopted)
  findings: number;
  outbox: boolean;
  auto: boolean;
}

export interface Commit {
  sha: string;
  parents: string[];
  refs: string[];
  author: string;
  time: number;
  subject: string;
}

export interface GitView {
  branches: string[];
  highlight: string[];
  note: string;
  source: string;
  updated_at: number;
}

export interface Branch {
  ref: string;
  name: string;
  remote: boolean;
  sha: string;
  upstream: string | null;
  track: string | null;
  date: number;
  subject: string;
  head: boolean;
}

export interface GitStatusFile {
  path: string;
  orig?: string;
  index: string;
  worktree: string;
}

export interface GitSummary {
  is_repo: boolean;
  root?: string;
  status?: { branch: string | null; upstream: string | null; ahead: number; behind: number; files: GitStatusFile[] };
  branches?: Branch[];
  worktrees?: Worktree[];
  view?: GitView | null;
}

export interface CommitFile {
  path: string;
  orig: string | null; // renames / copies: the path in the parent
  status: "A" | "M" | "D" | "R" | "C" | "T";
  added: number;
  removed: number;
  binary: boolean;
}

export interface CommitDetail {
  sha: string;
  parents: string[];
  author: string;
  email: string;
  time: number;
  refs: string;
  message: string;
  files: CommitFile[]; // against the first parent
}

export class ApiError extends Error {
  status: number;
  body: any;
  constructor(status: number, body: any) {
    super(body?.error || body?.detail || `HTTP ${status}`);
    this.status = status;
    this.body = body;
  }
}

/** The login page, coming back here afterwards. */
export const loginUrl = () => `/login?next=${encodeURIComponent(location.pathname + location.search)}`;

// A request found the login gone (it expired, or the password changed). Until the app has loaded, go to the
// login page; then the store shows a notice instead, as leaving the page could lose unsaved edits.
let loggedOut = () => location.assign(loginUrl());
export const onLoggedOut = (f: () => void) => void (loggedOut = f);
const checkLogin = (res: Response, data: any) => res.status === 401 && data?.code === "auth_required" && loggedOut();

// A request found its project gone (removed from another page, a chat discarded there): the store leaves it, and
// says why, which is also the request's error (whoever shows that shows the same words).
let projectGone: (pid: string) => string | undefined = () => undefined;
export const onProjectGone = (f: (pid: string) => string | undefined) => void (projectGone = f);
const whyGone = (res: Response, data: any, url: string) => {
  const pid = res.status === 404 && String(data?.error).startsWith("unknown project") && /^\/api\/p\/([^/?]+)/.exec(url)?.[1];
  return pid ? projectGone(pid) : undefined;
};

// what a request may carry to outlive the page: browsers take 64 KiB, in bytes, for all such requests on their way
const KEEPALIVE_MAX = 60_000;

/** keepalive: the request outlives the page (a save as it goes away). A body too large for that (counted in bytes:
 *  Chinese takes 3 a character), or one the browser refuses so (others on their way take the room), goes as a usual
 *  request, which a page only hidden still sees through. */
async function req<T>(method: string, url: string, body?: unknown, signal?: AbortSignal, keepalive?: boolean): Promise<T> {
  const payload = body !== undefined ? JSON.stringify(body) : undefined;
  const init: RequestInit = { method, headers: body !== undefined ? { "content-type": "application/json" } : undefined, body: payload, signal };
  const keep = !!keepalive && new Blob([payload ?? ""]).size <= KEEPALIVE_MAX;
  let res: Response;
  try {
    res = await fetch(url, { ...init, keepalive: keep });
  } catch (e) {
    if (!keep) throw e;
    res = await fetch(url, init);
  }
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { error: text };
  }
  checkLogin(res, data);
  const why = whyGone(res, data, url);
  if (!res.ok) throw new ApiError(res.status, why ? { ...data, error: why } : data);
  return data as T;
}

const q = (params: Record<string, string | number | boolean | null | undefined>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") s.set(k, String(v));
  const str = s.toString();
  return str ? `?${str}` : "";
};

export const api = {
  meta: () => req<Meta>("GET", "/api/meta"),
  providers: (refresh = false) => req<{ providers: ProviderInfo[] }>("GET", `/api/providers${refresh ? "?refresh=true" : ""}`),
  saveProviders: (providers: ProviderInput[]) => req<{ providers: ProviderInfo[] }>("PUT", "/api/providers", { providers }),
  testProvider: (p: ProviderInput) => req<{ count: number; counts: Record<string, number>; models: ProviderModel[] }>("POST", "/api/providers/test", p),
  settings: () => req<Settings>("GET", "/api/settings"),
  patchSetting: (path: string, value: unknown) => req<Settings>("PATCH", "/api/settings", { path, value }),
  logout: () => fetch("/logout", { method: "POST", redirect: "manual" }),
  configFiles: (pid?: string) => req<ConfigFileInfo[]>("GET", `/api/config-files${q({ pid })}`),
  configFile: (id: string, pid?: string) => req<ConfigFileData>("GET", `/api/config-files/${id}${q({ pid })}`),
  saveConfigFile: (id: string, body: { content: string; base_sha: string | null; pid?: string }) =>
    req<ConfigFileData>("PUT", `/api/config-files/${id}`, body),
  upload: async (file: File | Blob, name: string): Promise<Upload> => {
    const res = await fetch(`/api/uploads${q({ name })}`, {
      method: "PUT",
      headers: { "content-type": file.type || "application/octet-stream" },
      body: file,
    });
    const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
    checkLogin(res, data);
    if (!res.ok) throw new ApiError(res.status, data);
    return data as Upload;
  },
  /** Voice input: a recording → its text, as the server's speech-to-text model heard it… */
  transcribe: async (audio: Blob, name: string, signal?: AbortSignal): Promise<{ text: string }> => {
    const res = await fetch(`/api/voice/transcribe${q({ name })}`, {
      method: "POST",
      headers: { "content-type": audio.type || "application/octet-stream" },
      body: audio,
      signal,
    });
    const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
    checkLogin(res, data);
    if (!res.ok) throw new ApiError(res.status, data);
    return data;
  },
  /** …then the message it was meant to be, in the context of an agent (`sid`) or of a new one (`cwd`). `refined`:
   *  false when it comes back as heard (no refine model set). */
  refineVoice: (pid: string, body: { text: string; sid?: string; cwd?: string; draft?: string }, signal?: AbortSignal) =>
    req<{ text: string; refined: boolean }>("POST", `/api/p/${pid}/voice/refine`, body, signal),
  projects: () => req<Project[]>("GET", "/api/projects"),
  /** `create`: make the folder first (its parent must exist), git-initialised when `git`. */
  addProject: (path: string, create?: { git: boolean }) =>
    req<Project>("POST", "/api/projects", create ? { path, create: true, git: create.git } : { path }),
  /** A chat: a project in a new folder of its own in ~/.atrium/chats, named for the time. */
  newChat: () => req<Project>("POST", "/api/chats"),
  /** A chat left as it came: it goes, folder and all, unless the server finds an agent or a file in it, or another
   *  page than `page` (the one leaving it) has it open. */
  discardChat: (pid: string, page: string) => req<{ discarded: boolean }>("DELETE", `/api/chats/${pid}${q({ page })}`),
  removeProject: (pid: string) => req("DELETE", `/api/projects/${pid}`),
  markProject: (pid: string, body: { pinned?: boolean; archived?: boolean }) => req("PATCH", `/api/projects/${pid}`, body),
  home: () => req<HomeProject[]>("GET", "/api/home"),
  browse: (path?: string) =>
    req<{ path: string; parent: string | null; git: boolean; dirs: { name: string; path: string; git: boolean }[] }>(
      "GET",
      `/api/browse${q({ path })}`,
    ),
  /** `opened`: the human opened it (counted for the home page's Frequent). */
  project: (pid: string, opened = false) => req<ProjectInfo>("GET", `/api/p/${pid}${q({ opened: opened || undefined })}`),

  sessions: (pid: string, archived = false) => req<SessionRow[]>("GET", `/api/p/${pid}/sessions${q({ archived })}`),
  createSession: (
    pid: string,
    body: {
      name: string;
      prompt?: string;
      harness?: string;
      cwd?: string;
      model?: string;
      effort?: string;
      mode?: string;
      attachments?: string[];
      worktree?: { branch: string; base?: string; create?: boolean };
    },
  ) => req<{ id: string; cwd: string }>("POST", `/api/p/${pid}/sessions`, body),
  session: (pid: string, sid: string, signal?: AbortSignal) => req<Snapshot>("GET", `/api/p/${pid}/sessions/${sid}`, undefined, signal),
  subagent: (pid: string, sid: string, aid: string) =>
    req<{ subagent: SubagentRow; items: Item[] }>("GET", `/api/p/${pid}/sessions/${sid}/subagents/${encodeURIComponent(aid)}`),
  compaction: (pid: string, sid: string, cid: string) =>
    req<{ compaction: CompactionRow & { index: number }; items: Item[] }>("GET", `/api/p/${pid}/sessions/${sid}/compactions/${encodeURIComponent(cid)}`),
  patchSession: (pid: string, sid: string, body: { name?: string; archived?: boolean }) =>
    req<{ ok: boolean; worktree?: WorktreeTidy | null }>("PATCH", `/api/p/${pid}/sessions/${sid}`, body),
  setRoadmap: (
    pid: string,
    sid: string,
    body: {
      goal?: string;
      steps?: { id?: string; label: string; status: RoadmapStepStatus; note?: string }[];
      append_steps?: { id?: string; label: string; status: RoadmapStepStatus; note?: string }[];
      clear?: boolean;
    },
  ) => req<{ ok: boolean; roadmap: SessionRoadmap | null }>("PUT", `/api/p/${pid}/sessions/${sid}/roadmap`, body),
  clearRoadmap: (pid: string, sid: string) =>
    req<{ ok: boolean; roadmap: null }>("DELETE", `/api/p/${pid}/sessions/${sid}/roadmap`),
  inferRoadmap: (pid: string, sid: string, body?: { auto?: boolean; force?: boolean }) =>
    req<{ ok: boolean; inferring: boolean; roadmap?: SessionRoadmap | null; skipped?: string }>(
      "POST",
      `/api/p/${pid}/sessions/${sid}/roadmap/infer`,
      body ?? { auto: true },
    ),
  moveSession: (pid: string, sid: string, workspace: MoveWorkspace) =>
    req<{ cwd: string; branch: string | null; worktree: { path: string; branch: string } | null }>("POST", `/api/p/${pid}/sessions/${sid}/workspace`, workspace),
  deleteSession: (pid: string, sid: string) => req<{ ok: boolean; backup: string | null }>("DELETE", `/api/p/${pid}/sessions/${sid}`),
  forkSession: (
    pid: string,
    sid: string,
    body: { at: ForkAt | null; workspace: ForkWorkspace; carry: boolean; name: string; prompt: string; archive_source: boolean },
  ) =>
    req<{ id: string; cwd: string; files: ForkFiles | null; missed?: string[]; worktree: { path: string; branch: string } | null; error?: string }>(
      "POST",
      `/api/p/${pid}/sessions/${sid}/fork`,
      body,
    ),
  commands: (pid: string, where: { sid?: string; harness?: string; cwd?: string }) => req<SlashCommand[]>("GET", `/api/p/${pid}/commands${q(where)}`),
  /** `id`: the chat item's id the message gets (outbox), else the server makes one; the answer's is the one it got.
   *  `queue`: it waits for the running turn to end instead of steering it (settings ui.steer off); the answer's
   *  `queued`: it waits (one was waiting ahead of it, or `queue`), listed with the queued messages. */
  send: (pid: string, sid: string, text: string, attachments: string[] = [], id?: string, queue?: boolean) =>
    req<{ ok: boolean; id?: string; queued?: boolean }>("POST", `/api/p/${pid}/sessions/${sid}/send`, { text, attachments, id, queue }),
  /** Take a queued message off the queue before the agent gets it: what it was comes back, to write again. */
  unqueue: (pid: string, sid: string, id: string) =>
    req<{ ok: boolean; text: string; attachments: Attachment[] }>("DELETE", `/api/p/${pid}/sessions/${sid}/queue/${encodeURIComponent(id)}`),
  /** Change a message already sent: the conversation goes back to just before it and carries on with this one. `back`:
   *  the messages that were queued, taken off the queue (written for what is dropped: back to the reply box). */
  editMessage: (pid: string, sid: string, at: EditAt, text: string, attachments: string[] = [], id?: string) =>
    req<{ ok: boolean; id?: string; back?: Queued[] }>("POST", `/api/p/${pid}/sessions/${sid}/edit`, { at, text, attachments, id }),
  attach: (pid: string, sid: string) => req("POST", `/api/p/${pid}/sessions/${sid}/attach`, {}),
  /** Stop the turn; `back`: the messages that waited for its end, taken off the queue (back to the reply box). */
  interrupt: (pid: string, sid: string) => req<{ ok: boolean; back?: Queued[] }>("POST", `/api/p/${pid}/sessions/${sid}/interrupt`),
  setMode: (pid: string, sid: string, mode: string) => req("POST", `/api/p/${pid}/sessions/${sid}/mode`, { mode }),
  setModel: (pid: string, sid: string, model: string) => req("POST", `/api/p/${pid}/sessions/${sid}/model`, { model }),
  setEffort: (pid: string, sid: string, effort: string) => req("POST", `/api/p/${pid}/sessions/${sid}/effort`, { effort }),
  permission: (pid: string, sid: string, body: Record<string, unknown>) =>
    req("POST", `/api/p/${pid}/sessions/${sid}/permission`, body),
  closeSession: (pid: string, sid: string) => req("POST", `/api/p/${pid}/sessions/${sid}/close`),

  requests: (pid: string, sid: string) =>
    req<{ enabled: boolean; running: boolean; rows: CaptureRow[] }>("GET", `/api/p/${pid}/sessions/${sid}/requests`),
  requestDetail: (pid: string, rid: string) => req<CaptureDetail>("GET", `/api/p/${pid}/requests/${rid}`),
  // the same without the request body, which doesn't change: for an answer still coming
  requestAnswer: (pid: string, rid: string) => req<Omit<CaptureDetail, "request">>("GET", `/api/p/${pid}/requests/${rid}${q({ part: "response" })}`),
  clearRequests: (pid: string, sid: string) => req<{ ok: boolean }>("DELETE", `/api/p/${pid}/sessions/${sid}/requests`),
  changes: (pid: string, sid: string) =>
    req<{ session_id: string; cwd: string; files: ChangeFile[]; snapshots: number }>("GET", `/api/p/${pid}/sessions/${sid}/changes`),
  changeFile: (pid: string, sid: string, path: string) =>
    req<ChangeDetail>("GET", `/api/p/${pid}/sessions/${sid}/changes/file${q({ path })}`),
  revertChange: (pid: string, sid: string, path: string) => req("POST", `/api/p/${pid}/sessions/${sid}/changes/revert`, { path }),
  reviewChange: (pid: string, sid: string, path: string, reviewed: boolean) =>
    req("POST", `/api/p/${pid}/sessions/${sid}/changes/review`, { path, reviewed }),
  projectChanges: (pid: string) => req<AgentChanges[]>("GET", `/api/p/${pid}/changes`),

  reviews: (pid: string) => req<Record<string, ReviewSummary>>("GET", `/api/p/${pid}/reviews`),
  review: (pid: string, wsid: string) => req<ReviewView>("GET", `/api/p/${pid}/reviews/${wsid}`),
  reviewRun: (pid: string, wsid: string) => req<ReviewRound | { skipped: string }>("POST", `/api/p/${pid}/reviews/${wsid}/run`),
  reviewFindings: (pid: string, wsid: string, round: number, ids: string[], status: "open" | "adopted" | "dismissed") =>
    req("POST", `/api/p/${pid}/reviews/${wsid}/findings`, { round, ids, status }),
  reviewSend: (pid: string, wsid: string, body: { text: string; round?: number | null; draft?: number | null }) =>
    req<{ queued: boolean }>("POST", `/api/p/${pid}/reviews/${wsid}/send`, body),
  reviewCancelDraft: (pid: string, wsid: string, did: number) => req("POST", `/api/p/${pid}/reviews/${wsid}/drafts/${did}/cancel`),
  reviewDeliver: (pid: string, wsid: string) => req("POST", `/api/p/${pid}/reviews/${wsid}/outbox`),
  reviewCancelOutbox: (pid: string, wsid: string) => req("DELETE", `/api/p/${pid}/reviews/${wsid}/outbox`),
  reviewAuto: (pid: string, wsid: string, auto: boolean | null) => req("POST", `/api/p/${pid}/reviews/${wsid}/auto`, { auto }),

  board: (pid: string) => req<{ agents: Record<string, BoardAgent> }>("GET", `/api/p/${pid}/board`),
  boardHtmlUrl: (pid: string) => `/api/p/${pid}/board.html`,
  deleteCard: (pid: string, sid: string, key: string) => req("DELETE", `/api/p/${pid}/board/agents/${sid}/cards/${key}`),
  deleteBoardAgent: (pid: string, sid: string) => req("DELETE", `/api/p/${pid}/board/agents/${encodeURIComponent(sid)}`),
  boardPages: (pid: string) => req<{ pages: BoardPage[]; truncated: boolean }>("GET", `/api/p/${pid}/board/pages`),
  addTodo: (pid: string, text: string) => req("POST", `/api/p/${pid}/board/todos`, { text }),
  updateTodo: (pid: string, tid: string, change: { done?: boolean; accept?: boolean; text?: string }) =>
    req("PATCH", `/api/p/${pid}/board/todos/${encodeURIComponent(tid)}`, change),
  deleteTodo: (pid: string, tid: string) => req("DELETE", `/api/p/${pid}/board/todos/${encodeURIComponent(tid)}`),
  /** An agent does the TODO now: its own carries on, else a new one starts (the board's ▶ / ↻). */
  runTodo: (pid: string, tid: string) => req("POST", `/api/p/${pid}/board/todos/${encodeURIComponent(tid)}/run`),
  /** Agents do the human's TODOs in this project (null: as the settings say). */
  setTodoAuto: (pid: string, auto: boolean | null): Promise<{ auto: boolean }> => req("POST", `/api/p/${pid}/board/todo-auto`, { auto }),
  tracker: (pid: string) => req<TrackerStatus>("GET", `/api/p/${pid}/tracker`),
  runTracker: (pid: string) => req("POST", `/api/p/${pid}/tracker/run`),

  files: (pid: string, path: string, root?: string, hidden = false) =>
    req<{ root: string; path: string; entries: DirEntry[] }>("GET", `/api/p/${pid}/files${q({ path, root, hidden })}`),
  file: (pid: string, path: string, root?: string) => req<FileData>("GET", `/api/p/${pid}/file${q({ path, root })}`),
  /** the file as itself (an image, a PDF); `v` changes the URL when the file does */
  rawFileUrl: (pid: string, path: string, root?: string, v?: string | null) => `/api/p/${pid}/file/raw${q({ path, root, v })}`,
  /** where an HTML file is served for its preview, so that what it loads by a relative URL resolves beside it */
  fileSite: (pid: string, path: string, root?: string) => req<{ url: string }>("GET", `/api/p/${pid}/file/site${q({ path, root })}`),
  /** which of `paths`, as an agent working in `cwd` wrote them, are files, and where (null: none; `root` "": outside
   *  the project, `path` absolute) */
  resolvePaths: (pid: string, cwd: string, paths: string[], fresh = false) =>
    req<{ files: Record<string, { root: string; path: string } | null> }>("POST", `/api/p/${pid}/file/resolve`, { cwd, paths, fresh }),
  writeFile: (pid: string, body: { root?: string; path: string; content: string; base_sha?: string | null; force?: boolean }, keepalive = false) =>
    req<{ path: string; sha: string; mtime: number; size: number }>("PUT", `/api/p/${pid}/file`, body, undefined, keepalive),
  /** Inline completion at the cursor (complete.py). 204 (no body): the page went before the answer came. */
  complete: (
    pid: string,
    body: {
      path: string;
      label: string;
      language: string;
      before: string;
      after: string;
      speculative?: boolean;
      whole?: boolean;
      events?: EditEvent[];
      related?: { label: string; text: string }[];
    },
    signal?: AbortSignal,
  ) => req<{ text: string; partial?: boolean; cached?: boolean; queued?: boolean; ms?: number } | null>("POST", `/api/p/${pid}/complete`, body, signal),
  /** The edits that follow the recent ones (next_edit.py): lines `start` to `end` (excluded) become `text`. 204: given up. */
  completeNext: (
    pid: string,
    body: { path: string; label: string; language: string; region: string; start: number; cursor: number; events: EditEvent[]; problems?: string[] },
    signal?: AbortSignal,
  ) => req<{ edits: { start: number; end: number; old: string; text: string }[]; ms?: number } | null>("POST", `/api/p/${pid}/complete/next`, body, signal),
  completeWarm: (pid: string) => req<{ ok: boolean }>("POST", `/api/p/${pid}/complete/warm`),
  /** a checkout's files, for quick open (search.list_files) */
  allFiles: (pid: string, root?: string) => req<{ root: string; files: string[]; truncated: boolean }>("GET", `/api/p/${pid}/files/all${q({ root })}`),
  /** Find in Files; `page`: this page's id, whose previous search the server stops */
  search: (
    pid: string,
    body: { root?: string; query: string; case?: boolean; word?: boolean; regex?: boolean; include?: string; exclude?: string; ignored?: boolean; limit?: number; page?: string },
  ) => req<SearchResults>("POST", `/api/p/${pid}/search`, body),
  /** size and modification time of open files (null: gone), to see changes the file watch doesn't (fs.stat_files) */
  fileStats: (pid: string, files: { root?: string; path: string }[]) =>
    req<{ stats: ({ size: number; mtime: number } | null)[] }>("POST", `/api/p/${pid}/file/stat`, { files }),
  createFile: (pid: string, body: { root?: string; path: string; kind: "file" | "dir" }) => req("POST", `/api/p/${pid}/file/create`, body),
  renameFile: (pid: string, body: { root?: string; src: string; dst: string }) => req("POST", `/api/p/${pid}/file/rename`, body),
  deleteFile: (pid: string, body: { root?: string; path: string }) => req("POST", `/api/p/${pid}/file/delete`, body),

  gitSummary: (pid: string, root?: string) => req<GitSummary>("GET", `/api/p/${pid}/git/summary${q({ root })}`),
  gitGraph: (pid: string, mode: string, refs?: string[]) =>
    req<{ commits: Commit[]; head: string | null; refs: string[]; mode: string; view: GitView | null }>(
      "GET",
      `/api/p/${pid}/git/graph${q({ mode, refs: refs?.join(",") })}`,
    ),
  gitCommit: (pid: string, sha: string) => req<CommitDetail>("GET", `/api/p/${pid}/git/commit/${sha}`),
  gitCommitFile: (pid: string, sha: string, path: string, orig?: string | null) =>
    req<{ path: string; parent: string | null; original: string; modified: string }>(
      "GET",
      `/api/p/${pid}/git/commit/${sha}/file${q({ path, orig })}`,
    ),
  /** `sha`: the working tree's file as read (null when staged, or there is none), a save's base */
  gitDiff: (pid: string, path: string, root?: string, staged = false) =>
    req<{ path: string; original: string; current: string; editable: boolean; sha?: string | null }>(
      "GET",
      `/api/p/${pid}/git/diff${q({ path, root, staged })}`,
    ),
  gitInit: (pid: string) => req("POST", `/api/p/${pid}/git/init`),
  gitStage: (pid: string, paths: string[], root?: string) => req("POST", `/api/p/${pid}/git/stage`, { paths, root }),
  gitUnstage: (pid: string, paths: string[], root?: string) => req("POST", `/api/p/${pid}/git/unstage`, { paths, root }),
  gitDiscard: (pid: string, paths: string[], root?: string) => req("POST", `/api/p/${pid}/git/discard`, { paths, root }),
  gitCommitCreate: (pid: string, message: string, root?: string, amend = false) =>
    req<{ ok: boolean; output: string }>("POST", `/api/p/${pid}/git/commit`, { message, root, amend }),
  gitCheckout: (pid: string, branch: string, root?: string) => req("POST", `/api/p/${pid}/git/checkout`, { branch, root }),
  gitAddWorktree: (pid: string, body: { branch: string; base?: string; create?: boolean; path?: string }) =>
    req<{ path: string; branch: string }>("POST", `/api/p/${pid}/git/worktrees`, body),
  gitRemoveWorktree: (pid: string, path: string, force = false) =>
    req("POST", `/api/p/${pid}/git/worktrees/remove`, { path, force }),
  gitSetView: (pid: string, body: { branches: string[]; highlight?: string[]; note?: string }) =>
    req<GitView>("POST", `/api/p/${pid}/git/view`, body),
  gitResetView: (pid: string) => req("DELETE", `/api/p/${pid}/git/view`),
  gitAgent: (pid: string) => req<{ id: string }>("POST", `/api/p/${pid}/git/agent`),
  terminals: (pid: string) => req<TerminalInfo[]>("GET", `/api/p/${pid}/terminals`),
  createTerminal: (pid: string, body: { root?: string; cols?: number; rows?: number }) => req<TerminalInfo>("POST", `/api/p/${pid}/terminals`, body),
  /** 409 `terminal_busy` (body.command) while a command runs in it, unless `force`. */
  closeTerminal: (pid: string, tid: string, force = false) => req("DELETE", `/api/p/${pid}/terminals/${tid}${q({ force: force || undefined })}`),
};
