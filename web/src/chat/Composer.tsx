// Composer building blocks shared by the chat view and the new-agent page:
// attachments (paste / drop / pick → uploaded to ~/.atrium/uploads), the icon-only harness / permission-mode
// pickers, the workspace menu, the model picker (read-only where the model can't change, as a started agent's harness
// and workspace), the reasoning-effort slider and the context gauge.
import type { CSSProperties, DependencyList, RefObject } from "react";
import { Fragment, useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { LucideIcon } from "lucide-react";
import {
  Check, ChevronDown, ClipboardList, FilePen, FileText, FolderGit2, GitBranchPlus, Hand, Infinity as InfinityIcon, Paperclip, RotateCcw, Search, Settings2, Shield, ShieldAlert, ShieldCheck, X,
  createLucideIcon,
} from "lucide-react";
import { api, Attachment, Harness, HarnessModel, ProjectInfo, SessionRow, Upload } from "../api";
import type { Workspace } from "../drafts";
import { useApp } from "../store";
import { clsx, relTo, shortPath } from "../util";
import { ImageViewer, Popover, Spinner, useTip } from "../components/ui";
import { ChatVideo } from "../components/ChatMedia";
import { HarnessIcon, ModelIcon } from "../components/BrandIcons";

export interface PendingUpload {
  key: string;
  name: string;
  mime: string;
  preview?: string; // object URL for local image previews (the upload's URL once restored from a saved draft)
  upload?: Upload;
  error?: string;
}

type SetItems = (fn: (xs: PendingUpload[]) => PendingUpload[]) => void;

/** Pending attachments, held by the component unless `state` keeps them elsewhere (the new-agent draft). */
export function useAttachments(state?: [PendingUpload[], SetItems]) {
  const toast = useApp((s) => s.toast);
  const local = useState<PendingUpload[]>([]);
  const [items, setItems]: [PendingUpload[], SetItems] = state ?? local;
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const add = useCallback(
    (files: FileList | File[]) => {
      for (const file of Array.from(files)) {
        const key = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
        const name = file.name && file.name !== "image.png" ? file.name : `pasted-${new Date().toISOString().slice(11, 19).replace(/:/g, "")}.${(file.type.split("/")[1] || "png").replace("jpeg", "jpg")}`;
        const preview = file.type.startsWith("image/") ? URL.createObjectURL(file) : undefined;
        setItems((xs) => [...xs, { key, name, mime: file.type, preview }]);
        api
          .upload(file, name)
          .then((upload) => setItems((xs) => xs.map((x) => (x.key === key ? { ...x, upload } : x))))
          .catch((e) => {
            toast(`Upload failed: ${e.message || e}`, "error");
            setItems((xs) => xs.filter((x) => x.key !== key));
          });
      }
    },
    [toast, setItems],
  );

  const remove = (key: string) =>
    setItems((xs) => {
      const x = xs.find((i) => i.key === key);
      if (x?.preview) URL.revokeObjectURL(x.preview);
      return xs.filter((i) => i.key !== key);
    });
  const clear = () => {
    items.forEach((x) => x.preview && URL.revokeObjectURL(x.preview));
    setItems(() => []);
  };

  const onPaste = (e: React.ClipboardEvent) => {
    const files = Array.from(e.clipboardData.files);
    if (files.length) {
      e.preventDefault();
      add(files);
    }
  };
  const dropProps = {
    onDragOver: (e: React.DragEvent) => {
      if (Array.from(e.dataTransfer.types).includes("Files")) {
        e.preventDefault();
        setDragging(true);
      }
    },
    onDragLeave: (e: React.DragEvent) => {
      if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node)) setDragging(false);
    },
    onDrop: (e: React.DragEvent) => {
      if (e.dataTransfer.files.length) {
        e.preventDefault();
        add(e.dataTransfer.files);
      }
      setDragging(false);
    },
  };
  const uploading = items.some((x) => !x.upload);
  const ids = items.filter((x) => x.upload).map((x) => x.upload!.id);

  const picker = (
    <input
      ref={inputRef}
      type="file"
      multiple
      hidden
      onChange={(e) => {
        if (e.target.files) add(e.target.files);
        e.target.value = "";
      }}
    />
  );
  const open = () => inputRef.current?.click();
  return { items, add, remove, clear, onPaste, dropProps, dragging, uploading, ids, picker, open };
}

export function AttachmentTray({ items, onRemove }: { items: PendingUpload[]; onRemove: (key: string) => void }) {
  if (!items.length) return null;
  return (
    <div className="attach-tray">
      {items.map((x) => (
        <div key={x.key} className={clsx("attach-chip", x.preview && "image")} title={x.upload?.path ?? x.name}>
          {x.preview ? <img src={x.preview} alt={x.name} /> : <FileText size={14} />}
          {!x.preview && <span className="ellipsis">{x.name}</span>}
          {!x.upload && <span className="attach-busy"><Spinner /></span>}
          <button className="attach-x" onClick={() => onRemove(x.key)} title="Remove">
            <X size={11} />
          </button>
        </div>
      ))}
    </div>
  );
}

export function AttachButton({ onClick }: { onClick: () => void }) {
  const [tipProps, tip] = useTip(
    <>
      <div>Attach files or images</div>
      <div className="k">or paste / drop them</div>
    </>,
  );
  return (
    <button className="icon-btn composer-icon" onClick={onClick} aria-label="Attach files or images" {...tipProps}>
      <Paperclip size={16} />
      {tip}
    </button>
  );
}

/** Attachments shown inside a sent user message: an image opens over the page, a video plays where it is. */
export function MessageAttachments({ items }: { items: Attachment[] }) {
  const [viewing, setViewing] = useState<Attachment | null>(null);
  const videos = items.filter((a) => a.mime?.startsWith("video") && a.url);
  const rest = items.filter((a) => !(a.mime?.startsWith("video") && a.url));
  return (
    <div className="msg-attachments">
      {viewing?.url && <ImageViewer src={viewing.url} alt={viewing.name} onClose={() => setViewing(null)} />}
      {videos.length > 0 && (
        <div className="msg-attach-videos">
          {videos.map((a, i) => (
            <ChatVideo key={i} src={a.url!} name={a.name} />
          ))}
        </div>
      )}
      {rest.map((a, i) =>
        a.mime?.startsWith("image") && a.url ? (
          <button key={i} className="msg-attach-img" onClick={() => setViewing(a)} aria-label={`View ${a.name}`} data-tip={a.path || a.name}>
            <img src={a.url} alt={a.name} />
          </button>
        ) : (
          <span key={i} className="msg-attach-file" title={a.path || a.name}>
            <FileText size={13} /> {a.name}
          </span>
        ),
      )}
    </div>
  );
}

/** A model provider's model ("@<provider>/<model id>", Settings → Model providers): the provider, and the model as it
 *  names it; null for any other model. */
export function providerRef(id: string | null | undefined): { provider: string; model: string } | null {
  const m = /^@([A-Za-z0-9][A-Za-z0-9._-]*)\/([\s\S]+)$/.exec(id ?? "");
  return m ? { provider: m[1]!, model: m[2]! } : null;
}

/** Match a raw model id (stripping routing tags, "[1m]", provider prefix, or dated suffix) against the harness's own catalog. */
function matchOwnModel(harness: Harness, raw: string) {
  const own = harness.models.filter((m) => m.id && !m.provider);
  const base = raw.split(/[:[]/)[0]!;
  const leaf = raw.includes("/") ? raw.slice(raw.lastIndexOf("/") + 1) : raw;
  const leafBase = leaf.split(/[:[]/)[0]!;
  const cands = [raw, base, leaf, leafBase];
  for (const c of cands) {
    const hit = own.find((m) => m.id === c || m.resolves_to === c);
    if (hit) return hit;
  }
  for (const c of cands) {
    const undated = c.replace(/-\d{4}-\d{2}-\d{2}$/, "");
    if (undated !== c) {
      const hit = own.find((m) => m.id === undated || m.resolves_to === undated);
      if (hit) return hit;
    }
  }
  return undefined;
}

/** The catalog entry for a model id, also when the id carries a routing tag or "[1m]" ("gpt-6.1-sol:tag"). */
function catalogModel(harness: Harness | undefined, id: string | null | undefined) {
  if (!harness || !id) return undefined;
  const base = id.split(/[:[]/)[0];
  return (
    harness.models.find((m) => m.id && m.id === id) ??
    harness.models.find((m) => m.id && m.id === base) ??
    harness.models.find((m) => m.id && m.resolves_to === id)
  );
}

/** Effort levels for a model: its own list from the catalog (matching a provider's underlying model too), else the harness's. */
export function effortOptions(harness: Harness | undefined, model: string | null | undefined): string[] {
  if (!harness) return [];
  const m = catalogModel(harness, model);
  if (m?.efforts !== undefined) return m.efforts;
  const ref = providerRef(model);
  const underlying = ref ? matchOwnModel(harness, ref.model) : undefined;
  if (underlying?.efforts !== undefined) return underlying.efforts;
  const head = !m ? harness.models.find((x) => x.id === "") : undefined;
  return head?.efforts !== undefined ? head.efforts : harness.efforts;
}

const PERSISTENT = "persistent";
const EFFORT_LABEL: Record<string, string> = {
  low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max", ultra: "Ultra", persistent: "Persistent", minimal: "Minimal", none: "None",
};
export const effortLabel = (e: string) => EFFORT_LABEL[e] ?? e;

/** Effort as bars filled up to the level: one size for every level (the name is in the tooltip and the menu). */
function EffortBars({ level, levels }: { level: number; levels: number }) {
  const n = Math.max(levels, 2);
  const w = Math.min(2.4, 14 / (n * 1.6));
  const gap = (14 - n * w) / (n - 1);
  return (
    <svg className="effort-bars" width="16" height="16" viewBox="0 0 16 16" aria-hidden>
      {Array.from({ length: n }, (_, i) => {
        const h = 4 + (9 * i) / (n - 1);
        return <rect key={i} className={i <= level ? "on" : undefined} x={1 + i * (w + gap)} y={14 - h} width={w} height={h} rx={w / 2} />;
      })}
    </svg>
  );
}

/** Reasoning effort as a slider (after Codex's), plus an infinity (∞) toggle beside it when the model supports
 *  Persistent mode (e.g. GPT-6.3 Astra). `value` "" = no pick: `base` (from the config files) applies. */
export function EffortPicker({ efforts, value, base, onChange, within = ".composer-box" }: { efforts: string[]; value: string; base?: string | null; onChange: (v: string) => void; within?: string }) {
  const [drag, setDrag] = useState<number | null>(null); // stop under the pointer while dragging
  const track = useRef<HTMLDivElement>(null);
  const prevEffort = useRef<string>(""); // last non-persistent effort, restored when ∞ is toggled off
  const hasPersistent = efforts.includes(PERSISTENT);
  const sliderEfforts = useMemo(() => (hasPersistent ? efforts.filter((e) => e !== PERSISTENT) : efforts), [efforts, hasPersistent]);
  const shown = value || base || "";
  const isPersistent = hasPersistent && shown === PERSISTENT;
  if (shown && shown !== PERSISTENT) prevEffort.current = shown;
  const [tipProps, tip] = useTip(
    <>
      <div>
        <span className="k">Reasoning effort:</span> {shown ? effortLabel(shown) : "Default"}
      </div>
      {isPersistent && <div className="k">Keeps working on long-running tasks (uses more tokens)</div>}
      <div className="k">{value ? "custom" : "from config"}</div>
    </>,
  );
  if (!efforts.length) return null;
  const sliderIdx = drag ?? (isPersistent ? -1 : sliderEfforts.indexOf(shown));
  const last = Math.max(sliderEfforts.length - 1, 0);
  const frac = (i: number) => (last ? i / last : 0);
  const stopAt = (x: number) => {
    const r = track.current!.getBoundingClientRect();
    const pad = r.height / 2; // stops run between the centres of the rounded ends
    return Math.max(0, Math.min(last, Math.round(((x - r.left - pad) / (r.width - 2 * pad)) * last)));
  };
  const pick = (e: string) => e !== shown && onChange(e === base ? "" : e); // picking the config's level drops the override
  const togglePersistent = () => {
    if (!isPersistent) {
      pick(PERSISTENT);
      return;
    }
    const target =
      (prevEffort.current && sliderEfforts.includes(prevEffort.current) ? prevEffort.current : "") ||
      (base && base !== PERSISTENT ? base : "") ||
      sliderEfforts[0] ||
      "";
    if (!target) onChange("");
    else pick(target);
  };
  const showingPersistent = isPersistent && drag === null;
  const title = showingPersistent ? effortLabel(PERSISTENT) : sliderIdx >= 0 ? effortLabel(sliderEfforts[sliderIdx]!) : shown ? effortLabel(shown) : "Effort";
  return (
    <Popover
      up
      align="right"
      within={within}
      width={hasPersistent ? 284 : 264}
      trigger={(open, toggle) => (
        <button className={clsx("chip effort-chip", isPersistent && "persistent", open && "open")} onClick={toggle} aria-label={`Reasoning effort: ${title}`} {...tipProps}>
          {isPersistent ? <InfinityIcon size={15} className="effort-inf" aria-hidden /> : <EffortBars level={sliderEfforts.indexOf(shown)} levels={sliderEfforts.length} />}
          <ChevronDown size={12} />
          {tip}
        </button>
      )}
    >
      {() => (
        <div className="effort-pop">
          <div className={clsx("effort-title", showingPersistent && "persistent")}>
            {showingPersistent ? <InfinityIcon size={16} aria-hidden /> : <EffortBars level={sliderIdx} levels={sliderEfforts.length} />}
            {title}
          </div>
          <div className="effort-sub">
            {showingPersistent
              ? value
                ? "Long-running mode · uses more tokens"
                : "Default (from config) · uses more tokens"
              : value
                ? "Custom"
                : "Default (from config)"}
          </div>
          <button
            className="icon-btn sm effort-reset"
            disabled={!value}
            onClick={() => onChange("")}
            aria-label={base ? `Reset to ${effortLabel(base)} (from config)` : "Reset"}
            data-tip={base ? `Reset to ${effortLabel(base)} (from config)` : "Reset"}
          >
            <RotateCcw size={14} />
          </button>
          <div className="effort-controls">
            {sliderEfforts.length > 0 && (
              <div
                ref={track}
                className={clsx("effort-track", showingPersistent && "dimmed")}
                role="slider"
                tabIndex={0}
                aria-label="Reasoning effort"
                aria-valuemin={0}
                aria-valuemax={last}
                aria-valuenow={Math.max(sliderIdx, 0)}
                aria-valuetext={showingPersistent ? "Fixed in Persistent mode" : title}
                style={{ "--p": frac(Math.max(sliderIdx, 0)) } as CSSProperties}
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  setDrag(stopAt(e.clientX));
                }}
                onPointerMove={(e) => drag !== null && setDrag(stopAt(e.clientX))}
                onPointerUp={(e) => {
                  if (drag === null) return;
                  setDrag(null);
                  pick(sliderEfforts[stopAt(e.clientX)]!);
                }}
                onPointerCancel={() => setDrag(null)}
                onKeyDown={(e) => {
                  const d = e.key === "ArrowRight" || e.key === "ArrowUp" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowDown" ? -1 : 0;
                  if (!d) return;
                  e.preventDefault();
                  pick(sliderEfforts[Math.max(0, Math.min(last, (sliderIdx < 0 ? 0 : sliderIdx) + d))]!);
                }}
              >
                {sliderIdx >= 0 && <span className="effort-fill" />}
                {sliderEfforts.map((e, i) => (
                  <span key={e} className={clsx("effort-stop", sliderIdx >= 0 && i <= sliderIdx && "on")} style={{ "--p": frac(i) } as CSSProperties} />
                ))}
                {sliderIdx >= 0 && <span className="effort-thumb" />}
              </div>
            )}
            {hasPersistent && (
              <button
                className={clsx("effort-persistent-btn", showingPersistent && "on")}
                aria-pressed={showingPersistent}
                aria-label={showingPersistent ? "Turn off Persistent mode" : "Turn on Persistent mode"}
                data-tip={
                  showingPersistent
                    ? "Persistent mode on — tap to return to a fixed reasoning effort"
                    : "Persistent mode: keep working uninterrupted on long-running tasks (uses more tokens)"
                }
                onClick={togglePersistent}
              >
                <InfinityIcon size={16} aria-hidden />
              </button>
            )}
          </div>
        </div>
      )}
    </Popover>
  );
}

/** Short model name: the catalog's label, else e.g. "claude-opus-5-5:tag" → "Opus 5.5". */
export function modelName(harness: Harness | undefined, id: string | null | undefined): string {
  if (!id) return "Default model";
  const ref = providerRef(id); // a provider's: its label is the whole id, which says the route; the chip says the model
  const label = ref ? null : catalogModel(harness, id)?.label;
  if (label) return label;
  const base = (ref?.model ?? id).split(/[:[]/)[0]!; // drop routing tags and "[1m]"
  const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
  let m = base.match(/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/); // claude-opus-4-1-20250805
  if (m) return `${cap(m[1]!)} ${m[2]}${m[3] ? `.${m[3]}` : ""}`;
  m = base.match(/^claude-(\d+)(?:-(\d{1,2}))?-([a-z]+)(?:-\d{8})?$/); // claude-3-5-sonnet-20241022
  if (m) return `${cap(m[3]!)} ${m[1]}${m[2] ? `.${m[2]}` : ""}`;
  m = base.match(/^gemini-(\d+(?:\.\d+)?)-([a-z-]+)$/); // gemini-3.8-flash
  if (m) return `Gemini ${m[1]} ${m[2]!.split("-").map(cap).join(" ")}`;
  return /^[a-z]+$/.test(base) ? cap(base) : base.replace(/^gpt/, "GPT");
}

/** Whether a folding chip of the composer's chips (`data-fold`, holding a hidden `.measure` copy of itself at
 *  full width) shows its words: only while all the folding chips fit on one line at full width. Else they fold to
 *  their icons together (the words on hover), so none takes the room another one just gave up. */
function useRoomy(ref: RefObject<HTMLElement | null>, deps: DependencyList): boolean {
  const [roomy, setRoomy] = useState(true);
  useLayoutEffect(() => {
    const row = ref.current?.closest<HTMLElement>(".bar-chips");
    if (!row) return;
    // fractional widths, and a pixel to spare: offsetWidth and clientWidth round, and on the phone chips that fitted
    // by their rounded sum still wrapped onto a second line
    const full = (c: HTMLElement) => {
      const fold = c.matches("[data-fold]") ? c : c.querySelector<HTMLElement>(":scope > [data-fold]"); // a picker sits in its popover's box
      return (fold?.querySelector<HTMLElement>(":scope > .measure") ?? c).getBoundingClientRect().width;
    };
    const fit = () => {
      const kids = [...row.children] as HTMLElement[];
      const gaps = (parseFloat(getComputedStyle(row).columnGap) || 0) * (kids.length - 1);
      setRoomy(row.getBoundingClientRect().width >= kids.reduce((w, c) => w + full(c), 0) + gaps + 1);
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(row);
    for (const c of row.children) ro.observe(c);
    return () => ro.disconnect();
  }, deps);
  return roomy;
}

/** A ref for the composer's bar (`.composer-bar`) that keeps the chat column from getting narrower than the bar on one
 *  line (`chatFloor`, App.tsx): the folding chips folded to their icons, the end of the bar as it is now (a running
 *  agent's stop button, the context ring). `spare`: room for one more button at the end, one that comes and goes with
 *  what is typed (a running agent's queue button), so that typing doesn't move the column. A composer in a panel leaves
 *  the column alone. */
export function useChatFloor(spare = false) {
  const setChatFloor = useApp((s) => s.setChatFloor);
  const spareRef = useRef(spare);
  const fitRef = useRef<() => void>(undefined);
  useLayoutEffect(() => {
    spareRef.current = spare;
    fitRef.current?.();
  }, [spare]);
  return useCallback(
    (bar: HTMLElement | null) => {
      const col = bar?.closest<HTMLElement>(".chatcol");
      const chips = bar?.querySelector<HTMLElement>(":scope > .bar-chips");
      const end = bar?.querySelector<HTMLElement>(":scope > .bar-end");
      const box = bar?.parentElement, composer = box?.parentElement; // .composer-box in .composer
      if (!bar || !col || !chips || !end || !box || !composer) return;
      const px = (el: Element, ...props: string[]) => {
        const cs = getComputedStyle(el);
        return props.reduce((sum, p) => sum + (parseFloat(cs.getPropertyValue(p)) || 0), 0);
      };
      const width = (el: Element) => el.getBoundingClientRect().width;
      const fit = () => {
        const icon = px(bar, "--icon-chip"); // what a folding chip is folded
        const kids = [...chips.children] as HTMLElement[];
        const folds = (c: HTMLElement) => c.matches("[data-fold]") || !!c.querySelector(":scope > [data-fold]"); // a picker sits in its popover's box
        const row = kids.reduce((w, c) => w + (folds(c) ? icon : width(c)), 0) + px(chips, "column-gap") * (kids.length - 1) + px(bar, "column-gap") + width(end);
        const last = end.lastElementChild; // the send or stop button: the spare one is as wide
        const room = spareRef.current && last ? width(last) + px(end, "column-gap") : 0;
        // around the bar: the column's border and insets, the composer's padding, the box's padding and border
        const around = width(col) - width(composer) + px(composer, "padding-left", "padding-right") + px(box, "padding-left", "padding-right", "border-left-width", "border-right-width");
        setChatFloor(Math.ceil(row + room + around));
      };
      fitRef.current = fit;
      fit();
      const ro = new ResizeObserver(fit);
      const watch = () => {
        ro.disconnect();
        for (const el of [bar, end, ...chips.children]) ro.observe(el);
      };
      watch();
      const mo = new MutationObserver(() => (watch(), fit())); // a chip came or went
      mo.observe(chips, { childList: true });
      return () => {
        ro.disconnect();
        mo.disconnect();
        fitRef.current = undefined;
        setChatFloor(0);
      };
    },
    [setChatFloor],
  );
}

/** What the maker's mark is told of a model: the model itself (a provider's as it names it), else the maker of the
 *  harness's default model. */
const makerOf = (harness: Harness, model: string | null | undefined) =>
  providerRef(model)?.model || model || ({ "claude-code": "claude", antigravity: "gemini", grok: "grok" } as Record<string, string>)[harness.id] || null;

/** The model, read-only: its maker's mark + name while the chip row has room, else the mark (name on hover). */
export function ModelChip({ harness, model, faded }: { harness: Harness; model: string | null | undefined; faded?: boolean }) {
  const name = modelName(harness, model);
  const maker = makerOf(harness, model);
  const ref = useRef<HTMLSpanElement>(null);
  const roomy = useRoomy(ref, [name]);
  const [tipProps, tip] = useTip(
    <>
      <div>
        <span className="k">Model:</span> {name}
      </div>
      {model && model !== name && <div className="k mono">{model}</div>}
    </>,
    { tap: true }, // shown, not picked: a tap only has this to give
  );
  return (
    <span ref={ref} data-fold className={clsx("chip model-chip fixed", !roomy && "icon-chip", faded && "faded")} aria-label={`Model: ${name}`} {...tipProps}>
      <ModelIcon model={maker} />
      {roomy && <span>{name}</span>}
      <span className="chip model-chip measure" aria-hidden>
        <ModelIcon model={maker} />
        <span>{name}</span>
      </span>
      {tip}
    </span>
  );
}

/** The model, picked (a new agent's, an agent's as it works): its maker's mark + name while the chip row has room, else the
 *  mark (the name on hover). The menu has the config's default, the harness's own models, then each model provider's
 *  (Settings → Model providers), with a search once there are many. `value` "" = no pick: `base` (the config's) applies. */
export function ModelPicker({ harness, value, base, onChange, faded }: {
  harness: Harness; value: string; base?: string | null; onChange: (model: string) => void; faded?: boolean;
}) {
  const shown = value || base || "";
  const name = modelName(harness, shown || null);
  const ref = providerRef(value);
  const maker = makerOf(harness, shown);
  const chip = useRef<HTMLButtonElement>(null);
  const roomy = useRoomy(chip, [name]);
  const setSettingsOpen = useApp((s) => s.setSettingsOpen);
  const [tipProps, tip] = useTip(
    <>
      <div>
        <span className="k">Model:</span> {name}
      </div>
      {shown && (ref?.model ?? shown) !== name && <div className="k mono">{ref?.model ?? shown}</div>}
      <div className="k">{ref ? `from ${ref.provider}` : value ? "picked" : "from config"}</div>
    </>,
  );
  return (
    <Popover
      up
      fitHeight
      within=".composer-box"
      width={340}
      trigger={(open, toggle) => (
        <button ref={chip} data-fold className={clsx("chip model-chip", !roomy && "icon-chip", open && "open", faded && "faded")} onClick={toggle} aria-label={`Model: ${name}`} {...tipProps}>
          <ModelIcon model={maker} />
          {roomy && <span>{name}</span>}
          <span className="chip model-chip measure" aria-hidden>
            <ModelIcon model={maker} />
            <span>{name}</span>
          </span>
          {tip}
        </button>
      )}
    >
      {(close) => (
        <ModelMenu
          harness={harness} value={value} base={base}
          onPick={(m) => (close(), m !== value && onChange(m))}
          onManage={() => (close(), setSettingsOpen("providers"))}
        />
      )}
    </Popover>
  );
}

/** ModelPicker's menu. The search keeps to the top as the list scrolls under it; Enter takes the first model it shows. */
function ModelMenu({ harness, value, base, onPick, onManage }: {
  harness: Harness; value: string; base?: string | null; onPick: (model: string) => void; onManage: () => void;
}) {
  const providers = useApp((s) => s.meta?.providers) ?? [];
  const [query, setQuery] = useState("");
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const match = (m: HarnessModel) => words.every((w) => `${m.label} ${m.id}`.toLowerCase().includes(w));
  const own = harness.models.filter((m) => !m.provider && m.id);
  const listed = harness.models.filter((m) => m.provider);
  const groups = [...providers.map((p) => p.name), ...listed.map((m) => m.provider!).filter((n) => !providers.some((p) => p.name === n))]
    .filter((n, i, all) => all.indexOf(n) === i);
  const head = { id: "", label: base ? `Default (${modelName(harness, base)})` : "Default" };
  const shown = [...(match(head) ? [head] : []), ...own.filter(match), ...groups.flatMap((g) => listed.filter((m) => m.provider === g && match(m)))];
  const row = (m: HarnessModel, d?: string) => (
    <button key={m.id || "default"} className={clsx("menu-item pick-item model-item", m.provider && "provided")} onClick={() => onPick(m.id)}>
      <ModelIcon model={makerOf(harness, m.id || base)} />
      <div className="grow">
        <div className="model-label">{m.label}</div>
        {d && <div className="d">{d}</div>}
      </div>
      {m.id === value && <Check size={15} />}
    </button>
  );
  return (
    <div className="model-menu">
      {harness.models.length >= 8 && (
        <label className="model-search">
          <Search size={13} />
          <input
            autoFocus={matchMedia("(hover: hover)").matches} // (a finger's tap would bring up the keyboard over the list)
            placeholder="Search models"
            aria-label="Search models"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && shown[0] && onPick(shown[0].id)}
          />
        </label>
      )}
      {match(head) && row(head, "from the config files")}
      {own.filter(match).map((m) => row(m, m.description || undefined))}
      {groups.map((g) => {
        const info = providers.find((p) => p.name === g);
        const all = listed.filter((m) => m.provider === g);
        const models = all.filter(match);
        if (!models.length && (words.length || !info?.error)) return null;
        // offered for want of the gateway's labels: said once for a gateway that labels none, else on each such model
        const unlabelled = all.length > 0 && all.every((m) => m.unlabelled);
        return (
          <Fragment key={g}>
            <div className="pick-head model-group">
              <span className="ellipsis">{g}</span>
              {info?.loading ? <Spinner /> : <span className="n">{all.length}</span>}
            </div>
            {info?.error && !words.length && <div className="model-error">{info.error}</div>}
            {unlabelled && <div className="model-note">The gateway doesn't say which APIs these take: some may not work with {harness.label}</div>}
            {models.map((m) => row(m, m.unlabelled && !unlabelled ? `Not labelled by the gateway: may not work with ${harness.label}` : undefined))}
          </Fragment>
        );
      })}
      {!shown.length && <div className="model-none">No model matches “{query}”</div>}
      <div className="menu-sep" />
      <button className="menu-item pick-item" onClick={onManage}>
        <Settings2 size={15} />
        <div className="grow">{groups.length ? "Model providers…" : "Add a model provider…"}</div>
      </button>
    </div>
  );
}

export const fmtTokens = (n: number) => (n >= 1e6 ? `${+(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n));

/** How full the context window is, as a ring (after Codex's); the numbers on hover. */
export function ContextRing({ used, max }: { used?: number | null; max?: number | null }) {
  const f = used && max ? Math.min(1, used / max) : 0;
  const pct = Math.round(f * 100);
  const [tipProps, tip] = useTip(
    <>
      <div className="k">Context window:</div>
      <div>
        {pct}% used ({100 - pct}% left)
      </div>
      <div>
        {fmtTokens(used ?? 0)} / {fmtTokens(max ?? 0)} tokens used
      </div>
    </>,
    { tap: true },
  );
  if (!used || !max) return null;
  const c = 2 * Math.PI * 6.5;
  return (
    <span className={clsx("ctx-ring", f >= 0.9 ? "full" : f >= 0.75 && "high")} aria-label={`Context window: ${pct}% used`} {...tipProps}>
      {tip}
      <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden>
        <circle className="track" cx="9" cy="9" r="6.5" />
        <circle className="arc" cx="9" cy="9" r="6.5" strokeDasharray={`${f * c} ${c}`} transform="rotate(-90 9 9)" />
      </svg>
    </span>
  );
}

/** Harness picker: only the harness's mark in the composer; the menu names each one. */
export function HarnessPicker({ harnesses, value, onChange, disabled = false, hint }: { harnesses: Harness[]; value: string; onChange: (id: string) => void; disabled?: boolean; hint?: string }) {
  const cur = harnesses.find((h) => h.id === value) ?? harnesses[0];
  const [tipProps, tip] = useTip(
    cur && (
      <>
        <div>
          <span className="k">Harness:</span> {cur.label}
        </div>
        {!cur.available && <div className="k">{cur.unavailable_reason || "unavailable"}</div>}
        {hint && <div className="k">{hint}</div>}
      </>
    ),
  );
  if (!cur) return null;
  return (
    <Popover
      up
      fitHeight
      within=".composer-box"
      width={220}
      trigger={(open, toggle) => (
        <button className={clsx("chip icon-chip", open && "open")} onClick={toggle} aria-label={`Harness: ${cur.label}`} aria-disabled={disabled} {...tipProps}>
          <HarnessIcon id={cur.id} />
          {tip}
        </button>
      )}
    >
      {(close) => <>
        {hint && <div className="pick-head">{hint}</div>}
        {harnesses.map((h) => (
          <button key={h.id} className="menu-item pick-item" disabled={disabled || !h.available} onClick={() => (onChange(h.id), close())}>
            <HarnessIcon id={h.id} />
            <div className="grow">
              <div>{h.label}</div>
              {!h.available && <div className="d">{h.unavailable_reason || "Unavailable"}</div>}
            </div>
            {h.id === cur.id && <Check size={15} />}
          </button>
        ))}
      </>}
    </Popover>
  );
}

/** A started agent's harness, read-only: what the picker showed when it started. */
export function HarnessChip({ harness }: { harness: Harness }) {
  const [tipProps, tip] = useTip(
    <>
      <div>
        <span className="k">Harness:</span> {harness.label}
      </div>
      <div className="k">set when the agent started</div>
    </>,
    { tap: true },
  );
  return (
    <span className="chip icon-chip fixed" aria-label={`Harness: ${harness.label}`} {...tipProps}>
      <HarnessIcon id={harness.id} />
      {tip}
    </span>
  );
}

const mainBranch = (project: ProjectInfo) => project.worktrees.find((w) => w.main)?.branch || "HEAD";

/** A workspace as the composer's chip names it: the project's branch, ⎇ a worktree's, or + a new one. */
export function workspaceLabel(project: ProjectInfo, ws: Workspace): string {
  return ws.kind === "root" ? mainBranch(project) : ws.kind === "worktree" ? `⎇ ${ws.branch ?? relTo(project.path, ws.path)}` : `+ ${ws.branch || "new worktree"}`;
}

/** Where an agent can work: the project directory (on its current branch), one of its worktrees, or a new one. */
export function WorkspaceMenu({ project, value, onPick }: { project: ProjectInfo; value: Workspace | null; onPick: (ws: Workspace) => void }) {
  const worktrees = project.worktrees.filter((w) => !w.main && !w.bare && !w.prunable);
  const root = (
    <button className={clsx("menu-item", value?.kind === "root" && "on")} onClick={() => onPick({ kind: "root" })}>
      <div>
        <div>Project directory</div>
        <div className="d">{project.is_git ? `${mainBranch(project)} · shares the working tree` : shortPath(project.path)}</div>
      </div>
    </button>
  );
  if (!project.is_git) return root;
  return (
    <>
      {root}
      {worktrees.map((w) => (
        <button
          key={w.path}
          className={clsx("menu-item", value?.kind === "worktree" && value.path === w.path && "on")}
          onClick={() => onPick({ kind: "worktree", path: w.path, branch: w.branch })}
        >
          <div>
            <div>⎇ {w.branch ?? "(detached)"}</div>
            <div className="d mono">{relTo(project.path, w.path)}</div>
          </div>
        </button>
      ))}
      <div className="menu-sep" />
      <button className={clsx("menu-item", value?.kind === "new" && "on")} onClick={() => onPick({ kind: "new", branch: "", base: "" })}>
        <GitBranchPlus size={14} />
        <div>
          <div>New worktree…</div>
          <div className="d">Isolated checkout on a new branch</div>
        </div>
      </button>
    </>
  );
}

/** A new worktree's branch and base, under the composer's input while "New worktree…" is picked. */
export function NewWorktreeFields({ project, ws, onChange }: { project: ProjectInfo; ws: Extract<Workspace, { kind: "new" }>; onChange: (ws: Workspace) => void }) {
  return (
    <div className="row" style={{ marginTop: 8 }}>
      <input className="input" style={{ height: 30 }} placeholder="new branch, e.g. feature/auth" value={ws.branch} onChange={(e) => onChange({ ...ws, branch: e.target.value })} />
      <span className="muted" style={{ fontSize: 12.5 }}>from</span>
      <input className="input" style={{ height: 30, width: 160 }} placeholder={mainBranch(project)} value={ws.base} onChange={(e) => onChange({ ...ws, base: e.target.value })} />
    </div>
  );
}

/** The new-agent page's workspace picker: its label folds away with the model's when the chips are short of room. */
export function WorkspacePickChip({ label, onClick }: { label: string; onClick: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  const roomy = useRoomy(ref, [label]);
  return (
    <button ref={ref} data-fold className={clsx("chip", !roomy && "icon-chip")} onClick={onClick} title={roomy ? "Where the agent works" : `Where the agent works: ${label}`}>
      <FolderGit2 size={13} />
      {roomy && <span className="ellipsis" style={{ maxWidth: 160 }}>{label}</span>}
      <span className="chip measure" aria-hidden>
        <FolderGit2 size={13} />
        <span className="ellipsis" style={{ maxWidth: 160 }}>{label}</span>
      </span>
    </button>
  );
}

/** The new-agent page's workspace outside git, where there is nothing to pick: the project directory, named like the
 *  picker and folding with it, so that no project name widens the bar (useChatFloor). */
export function ProjectDirChip({ project }: { project: ProjectInfo }) {
  const ref = useRef<HTMLSpanElement>(null);
  const roomy = useRoomy(ref, [project.name]);
  const [tipProps, tip] = useTip(
    <>
      <div>
        <span className="k">Works in:</span> Project directory
      </div>
      <div className="k mono">{shortPath(project.path)}</div>
    </>,
    { tap: true }, // shown, not picked: a tap only has this to give
  );
  return (
    <span ref={ref} data-fold className={clsx("chip", !roomy && "icon-chip")} style={{ cursor: "default" }} aria-label={`Works in: ${project.name}`} {...tipProps}>
      <FolderGit2 size={13} />
      {roomy && <span className="ellipsis" style={{ maxWidth: 160 }}>{project.name}</span>}
      <span className="chip measure" aria-hidden>
        <FolderGit2 size={13} />
        <span className="ellipsis" style={{ maxWidth: 160 }}>{project.name}</span>
      </span>
      {tip}
    </span>
  );
}

/** Where a started agent works, labelled like the new-agent page's picker: the branch, or ⎇ a worktree's.
 *  Read-only — until that directory is gone (its worktree was removed): then it shows struck through, and
 *  picks where the agent carries on (`pick`, applied when the next message is sent). */
export function WorkspaceChip({ project, session, pick, onPick }: { project: ProjectInfo; session: SessionRow; pick?: Workspace | null; onPick?: (ws: Workspace) => void }) {
  const gone = session.workspace_gone && !!onPick;
  const worktree = project.is_git && session.worktree;
  const branch = session.branch || mainBranch(project);
  const label = !project.is_git ? project.name : worktree ? `⎇ ${session.branch ?? relTo(project.path, session.cwd)}` : branch;
  const ref = useRef<HTMLSpanElement>(null);
  const roomy = useRoomy(ref, [label, gone]);
  const [tipProps, tip] = useTip(
    gone ? (
      <>
        <div>
          <span className="k">Worked in:</span> {worktree ? "Worktree" : "Directory"} <span className="k">— removed</span>
        </div>
        <div className="k mono">{relTo(project.path, session.cwd)}</div>
        <div className="k">{pick ? `continues in ${workspaceLabel(project, pick)} once you send` : "pick where it continues"}</div>
      </>
    ) : (
      <>
        <div>
          <span className="k">Works in:</span> {worktree ? `Worktree ${label}` : "Project directory"}
        </div>
        {worktree ? (
          <div className="k mono">{relTo(project.path, session.cwd)}</div>
        ) : project.is_git ? (
          <div className="k">{branch} · shares the working tree</div>
        ) : (
          <div className="k mono">{shortPath(project.path)}</div>
        )}
        <div className="k">set when the agent started</div>
      </>
    ),
    { tap: !gone },
  );
  if (!gone)
    return (
      <span ref={ref} data-fold className={clsx("chip fixed", !roomy && "icon-chip")} aria-label={`Works in: ${label}`} {...tipProps}>
        <FolderGit2 size={13} />
        {roomy && <span className="ellipsis" style={{ maxWidth: 160 }}>{label}</span>}
        <span className="chip measure" aria-hidden>
          <FolderGit2 size={13} />
          <span className="ellipsis" style={{ maxWidth: 160 }}>{label}</span>
        </span>
        {tip}
      </span>
    );
  return (
    <Popover
      up
      within=".composer-box"
      width={300}
      trigger={(open, toggle) => (
        <button className={clsx("chip", open && "open", !pick && "gone")} onClick={toggle} aria-label={`Worked in ${label}, removed: pick where it continues`} {...tipProps}>
          <FolderGit2 size={13} />
          {pick ? (
            <span className="ellipsis" style={{ maxWidth: 160 }}>{workspaceLabel(project, pick)}</span>
          ) : (
            <s className="ellipsis" style={{ maxWidth: 160 }}>{label}</s>
          )}
          <ChevronDown size={12} />
          {tip}
        </button>
      )}
    >
      {(close) => (
        <>
          <div className="pick-head">
            <span className="grow">{label} was removed. Where should the agent continue?</span>
          </div>
          <WorkspaceMenu project={project} value={pick ?? null} onPick={(ws) => (onPick(ws), close())} />
        </>
      )}
    </Popover>
  );
}

// Codex's "Approve for me" mark: a terminal prompt in lucide's shield
const ShieldTerminal = createLucideIcon("ShieldTerminal", [
  ["path", { d: "M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z", key: "shield" }],
  ["path", { d: "m9 9.5 2.5 2.5L9 14.5", key: "chevron" }],
  ["path", { d: "M13 14.5h2.5", key: "cursor" }],
]);

// Per harness and mode: the menu icon, a one-line summary, and whether the mode drops every guard rail
// (tinted, like Codex's "Full access"). Modes missing here get a plain shield and no summary.
const MODE_INFO: Record<string, Record<string, { icon: LucideIcon; desc: string; danger?: boolean }>> = {
  "claude-code": {
    default: { icon: Hand, desc: "Ask before editing files or running commands" },
    acceptEdits: { icon: FilePen, desc: "Edit files without asking; ask for commands" },
    plan: { icon: ClipboardList, desc: "Explore and plan; no edits until you approve" },
    auto: { icon: ShieldCheck, desc: "No prompts; a classifier blocks risky actions" },
    bypassPermissions: { icon: ShieldAlert, desc: "Unrestricted access to any file and command", danger: true },
  },
  // the Codex app's wording
  codex: {
    auto: { icon: Hand, desc: "Always ask to edit external files and use the internet" },
    "auto-review": { icon: ShieldTerminal, desc: "Only ask for actions detected as potentially unsafe" },
    "full-access": { icon: ShieldAlert, desc: "Unrestricted access to the internet and any file on your computer", danger: true },
  },
  // the Antigravity CLI's presets
  antigravity: {
    "request-review": { icon: Hand, desc: "Ask before editing files, running commands, or using the web and MCP tools" },
    "accept-edits": { icon: FilePen, desc: "Edit files in the workspace without asking; ask for the rest" },
    "always-proceed": { icon: ShieldAlert, desc: "Run every tool without asking", danger: true },
  },
  // Grok Build's own modes
  grok: {
    ask: { icon: Hand, desc: "Ask before edits and commands not known to be safe" },
    auto: { icon: ShieldCheck, desc: "A classifier approves safe actions; ask for risky ones" },
    "always-approve": { icon: ShieldAlert, desc: "Ask only where an ask rule or a hook says to", danger: true },
  },
};
const MODE_DOCS: Record<string, string> = {
  "claude-code": "https://code.claude.com/docs/en/permission-modes",
  codex: "https://developers.openai.com/codex/permissions",
  antigravity: "https://antigravity.google/docs/permissions",
  grok: "https://docs.x.ai/build/features/permissions",
};

/** Permission mode: only the mode's icon in the composer; the menu (after Codex's) explains each mode. */
export function PermissionPicker({ harness, value, onChange, detached, within = ".composer-box" }: { harness: Harness; value: string; onChange: (mode: string) => void; detached?: boolean; within?: string }) {
  const info = MODE_INFO[harness.id] ?? {};
  const label = harness.permission_modes.find((m) => m.id === value)?.label ?? value;
  const Icon = info[value]?.icon ?? Shield;
  const docs = MODE_DOCS[harness.id];
  const [tipProps, tip] = useTip(
    <>
      <div>
        <span className="k">Permissions:</span> {label || "Not set"}
      </div>
      {detached && <div className="k">applies when the session is attached</div>}
    </>,
  );
  return (
    <Popover
      up
      within={within}
      width="max-content"
      trigger={(open, toggle) => (
        <button
          className={clsx("chip icon-chip", open && "open", detached && "faded", info[value]?.danger && "danger")}
          onClick={toggle}
          aria-label={`Permissions: ${label}`}
          {...tipProps}
        >
          <Icon size={15} />
          {tip}
        </button>
      )}
    >
      {(close) => (
        <>
          <div className="pick-head">
            <span className="grow">How should {harness.label} actions be approved?</span>
            {docs && (
              <a href={docs} target="_blank" rel="noreferrer">
                Learn more
              </a>
            )}
          </div>
          {harness.permission_modes.map((m) => {
            const mi = info[m.id];
            const MIcon = mi?.icon ?? Shield;
            return (
              <button key={m.id} className={clsx("menu-item pick-item", mi?.danger && "danger")} onClick={() => (onChange(m.id), close())}>
                <MIcon size={16} />
                <div className="grow">
                  <div>{m.label}</div>
                  {mi && <div className="d">{mi.desc}</div>}
                </div>
                {m.id === value && <Check size={15} />}
              </button>
            );
          })}
        </>
      )}
    </Popover>
  );
}
