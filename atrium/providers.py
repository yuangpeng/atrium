"""Model providers: gateways given to Atrium by their address and key (``providers`` in settings.json), whose models
the composer's model picker offers to every harness that can talk to them.

A provider's models come from ``<base_url>/v1/models``, asked with its key as ``x-api-key`` and as a Bearer token, and
are kept for CACHE_TTL (older, they are fetched again while the old list still serves). A gateway that says which APIs
each model takes (``support_apis``, as StepFun's models-proxy does) has them offered where they work:

    claude_native      /v1/messages                    Claude Code; Grok Build (its ``messages`` backend)
    responses          /v1/responses                   Codex; Grok Build (``responses``)
    chat               /v1/chat/completions            Grok Build (``chat_completions``)
    generate_content   the Gemini API (<base>/gemini)  Antigravity

A model the gateway doesn't label (OpenAI's, Anthropic's and most gateways' lists don't) is offered to every harness, and
the picker says it may not work there: a name says nothing of the APIs a gateway serves a model on, so Atrium doesn't
guess. Only a model that is plainly no chat model (an embedding, reranker, moderation, text-to-speech, transcription or
DALL·E model, by its name) goes nowhere. Where a model goes can be set by hand, in the provider's ``models`` (Settings → Model providers → Models):
``{"<model id>": ["claude-code", "grok"]}``, in place of what its labels, or their absence, give.

A model picked from a provider is a ref, ``@<provider>/<model id>``: what an agent's model, a harness's default model
(``harnesses.<id>.model``) and the Tracker's, the Review and the Git Agent's hold. Each harness resolves it when a
session starts (``resolve``) and talks to that provider for that session alone, in place of what its own config files
say: the address and the key go to the CLI, never into its files.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import config

log = logging.getLogger("atrium.providers")

CACHE_TTL = 600  # seconds a fetched list is used as it is
COLD_WAIT = 3.0  # how long the page's model lists wait for a provider never asked before; it comes with the next ones
TIMEOUT = httpx.Timeout(15.0, connect=8.0)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
REF = re.compile(r"@([A-Za-z0-9][A-Za-z0-9._-]{0,39})/(.+)", re.S)
# what a gateway says a model takes → the harnesses that speak it
API_HARNESSES: dict[str, tuple[str, ...]] = {
    "claude_native": ("claude-code", "grok"),
    "responses": ("codex", "grok"),
    "chat": ("grok",),
    "generate_content": ("antigravity",),
}
HARNESS_ORDER = ("claude-code", "codex", "antigravity", "grok")
# an unlabelled model that is plainly no chat model: nowhere (a chat model with "image" or "audio" in its name isn't one)
NOT_CHAT = re.compile(r"embedding|(^|[-_/.:])(embed|whisper|tts|transcribe|dall-e|moderation|rerank)", re.I)
REASONING = re.compile(r"(^|/)(gpt-5|gpt-6|gpt-7|o\d|codex|grok)", re.I)  # take a reasoning effort


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str  # the gateway's root, without a trailing /v1
    api_key: str = field(default="", repr=False)
    gemini_base_url: str | None = None  # its Gemini API, when not at <base_url>/gemini
    # model id → the harnesses it is offered to, set by hand (settings.json's ``models``), in place of ``harnesses()``
    overrides: dict[str, tuple[str, ...]] = field(default_factory=dict, compare=False, hash=False, repr=False)

    @property
    def anthropic_url(self) -> str:
        """Where Claude Code's calls go (it adds /v1/messages)."""
        return self.base_url

    @property
    def openai_url(self) -> str:
        """Where Codex's and Grok Build's go (they add /responses, /chat/completions…)."""
        return self.base_url + "/v1"

    @property
    def gemini_url(self) -> str:
        """Where Antigravity's go (the runtime adds /v1beta/models/<model>:streamGenerateContent)."""
        return self.gemini_base_url or self.base_url + "/gemini"

    @property
    def host(self) -> str:
        return urllib.parse.urlsplit(self.base_url).hostname or ""

    def headers(self) -> dict[str, str]:
        """The key both ways a gateway may ask for it."""
        return {"x-api-key": self.api_key, "Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def signature(self) -> tuple[str, str, int]:
        """What its model list depends on: the list follows the key."""
        return self.base_url, self.gemini_url, hash(self.api_key)

    def harnesses_of(self, m: ProviderModel) -> tuple[str, ...]:
        """Where its model is offered: where it was set by hand, else where the gateway's labels say (``m.harnesses()``)."""
        hand = self.overrides.get(m.id)
        return hand if hand is not None else m.harnesses()

    def told(self, m: ProviderModel) -> bool:
        """Whether where its model goes is known (its labels, or set by hand), not every harness for want of labels."""
        return m.id in self.overrides or m.labelled


@dataclass(frozen=True)
class ProviderModel:
    id: str
    label: str
    apis: tuple[str, ...] = ()  # the gateway's support_apis ids; () when it doesn't say

    @property
    def labelled(self) -> bool:
        """Whether the gateway says which APIs it takes, in names Atrium knows."""
        return any(a in API_HARNESSES for a in self.apis)

    def harnesses(self) -> tuple[str, ...]:
        """The harnesses that speak the APIs the gateway says it takes. Unlabelled, every harness: which one it works
        with can't be told from its name, so it is left to whoever picks it (the picker says so) or to the provider's
        ``models``. One plainly no chat model, none."""
        if self.labelled:
            found = {h for a in self.apis for h in API_HARNESSES.get(a, ())}
            return tuple(h for h in HARNESS_ORDER if h in found)
        return () if NOT_CHAT.search(self.id) else HARNESS_ORDER

    def grok_backend(self) -> str:
        """The API Grok Build talks to it over: Responses over chat completions where both work (GPT models refuse tools
        with reasoning on chat completions behind some gateways), Messages for Claude."""
        if self.apis:
            for api, backend in (("responses", "responses"), ("claude_native", "messages"), ("chat", "chat_completions")):
                if api in self.apis:
                    return backend
        return "chat_completions"


@dataclass(frozen=True)
class Pick:
    """A ref resolved: the provider and the model, as its gateway names it."""

    provider: Provider
    model: str
    info: ProviderModel | None = None  # from its list, when that was fetched

    @property
    def ref(self) -> str:
        return make_ref(self.provider.name, self.model)

    def grok_backend(self) -> str:
        return (self.info or ProviderModel(self.model, self.model)).grok_backend()


def make_ref(provider: str, model: str) -> str:
    return f"@{provider}/{model}"


def parse_ref(model: str | None) -> tuple[str, str] | None:
    """``@<provider>/<model id>`` → (provider, model id); None for any other model."""
    m = REF.fullmatch(model or "")
    return (m.group(1), m.group(2)) if m and m.group(2).strip() else None


def normalize_url(url: Any) -> str:
    """A gateway's root: no spaces, no trailing slashes, no trailing /v1. Raises ValueError unless http(s)."""
    u = str(url or "").strip().rstrip("/")
    if u.endswith("/v1"):
        u = u[:-3].rstrip("/")
    parts = urllib.parse.urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"not an http(s) URL: {url!r}")
    return u


_warned: set[str] = set()


def _warn(msg: str) -> None:
    if msg not in _warned:  # (once: the settings are read again on every page load)
        _warned.add(msg)
        log.warning("%s", msg)


def overrides_of(raw: Any) -> dict[str, tuple[str, ...]]:
    """A provider's ``models`` (model id → the harnesses it goes to) as Provider keeps it: the harness ids Atrium knows, in
    its order. Raises ValueError when it isn't that shape."""
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("models maps a model id to the harnesses it goes to")
    out: dict[str, tuple[str, ...]] = {}
    for mid, hs in raw.items():
        if not isinstance(mid, str) or not mid.strip() or not isinstance(hs, list) or not all(isinstance(h, str) for h in hs):
            raise ValueError(f"models: {mid!r} isn't a model id with a list of harnesses")
        out[mid.strip()] = tuple(h for h in HARNESS_ORDER if h in hs)
    return out


def configured() -> list[Provider]:
    """The providers in settings.json, in their order; a malformed entry is left out, a malformed ``models`` taken as none
    (each logged once)."""
    raw = config.get("providers") or []
    out: list[Provider] = []
    seen: set[str] = set()
    for i, p in enumerate(raw if isinstance(raw, list) else []):
        try:
            if not isinstance(p, dict):
                raise ValueError("not an object")
            name = str(p.get("name") or "").strip()
            if not NAME.fullmatch(name):
                raise ValueError(f"name {name!r}: letters, digits, '.', '_' and '-' only (up to 40)")
            if name in seen:
                raise ValueError(f"a second provider named {name}")
            gemini = p.get("gemini_base_url")
            try:
                hand = overrides_of(p.get("models"))
            except ValueError as e:
                _warn(f"providers[{i}] ({name}): {e}; where its models go is left to their labels")
                hand = {}
            out.append(Provider(name, normalize_url(p.get("base_url")), str(p.get("api_key") or "").strip(),
                                normalize_url(gemini) if gemini else None, hand))
            seen.add(name)
        except ValueError as e:
            _warn(f"providers[{i}] left out: {e}")
    return out


def get(name: str) -> Provider | None:
    return next((p for p in configured() if p.name == name), None)


def resolve(model: str | None) -> Pick | None:
    """The provider and model a ref names (None: not a ref, a model of the harness's own). Raises ProviderError when
    the provider isn't in settings.json any more."""
    ref = parse_ref(model)
    if not ref:
        return None
    provider = get(ref[0])
    if provider is None:
        raise ProviderError(f"Model {model}: there is no model provider named “{ref[0]}” in Atrium's settings any more. "
                            "Pick another model, or add the provider again (Settings → Model providers).")
    info = next((m for m in cached(provider) if m.id == ref[1]), None)
    return Pick(provider, ref[1], info)


# --------------------------------------------------------------------------
# Model lists
# --------------------------------------------------------------------------


def parse_listing(data: Any) -> list[ProviderModel]:
    """A ``/v1/models`` answer (OpenAI's shape and Anthropic's: ``data``; Gemini's: ``models``) → its models."""
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        items = data.get("models") if isinstance(data, dict) else data if isinstance(data, list) else None
    out: list[ProviderModel] = []
    seen: set[str] = set()
    for m in items if isinstance(items, list) else ():
        if isinstance(m, str):
            m = {"id": m}
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("name") or "").strip()
        if mid.startswith("models/"):  # Gemini's names
            mid = mid[len("models/"):]
        if not mid or mid in seen:
            continue
        seen.add(mid)
        apis = tuple(str(a.get("id") if isinstance(a, dict) else a) for a in m.get("support_apis") or [] if a)
        label = str(m.get("display_name") or m.get("displayName") or "").strip() or mid
        out.append(ProviderModel(mid, label, apis))
    return out


async def fetch_models(provider: Provider) -> list[ProviderModel]:
    """The provider's models, asked now. Raises ProviderError saying what went wrong."""
    url = provider.openai_url + "/models"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            r = await client.get(url, headers={**provider.headers(), "Accept": "application/json"})
    except httpx.TimeoutException:
        raise ProviderError(f"{url} didn't answer in time") from None
    except httpx.HTTPError as e:
        raise ProviderError(f"can't reach {url}: {e}") from None
    if r.status_code >= 400:
        body = " ".join(r.text.split())[:200]
        raise ProviderError(f"{url} answered {r.status_code}" + (f": {body}" if body else ""))
    try:
        data = r.json()
    except ValueError:
        raise ProviderError(f"{url} didn't answer with JSON: {' '.join(r.text.split())[:120]}") from None
    return parse_listing(data)


@dataclass
class _Entry:
    signature: tuple[str, str, int]
    models: list[ProviderModel] = field(default_factory=list)
    fetched_at: float = 0.0  # when the models were (0: never)
    error: str | None = None  # what went wrong the last time it was asked
    asked_at: float = 0.0
    task: asyncio.Task[None] | None = None


_cache: dict[str, _Entry] = {}


def _entry(provider: Provider) -> _Entry:
    e = _cache.get(provider.name)
    if e is None or e.signature != provider.signature():
        e = _cache[provider.name] = _Entry(provider.signature())
    return e


def cached(provider: Provider) -> list[ProviderModel]:
    """The provider's models as last fetched (none yet: [])."""
    e = _cache.get(provider.name)
    return e.models if e and e.signature == provider.signature() else []



async def fetched(wait: float = COLD_WAIT) -> None:
    """Every provider's list, once fetched (``wait`` seconds at most for one never fetched): for a process that is told
    the models as it starts (Grok Build's)."""
    await asyncio.gather(*(models(p, wait=wait) for p in configured()))


def _refresh(provider: Provider) -> asyncio.Task[None]:
    """The provider's list being fetched: the fetch already on its way, else a new one."""
    e = _entry(provider)
    if e.task is None or e.task.done():
        async def run() -> None:
            e.asked_at = time.time()
            try:
                e.models, e.fetched_at, e.error = await fetch_models(provider), time.time(), None
            except ProviderError as err:
                e.error = str(err)
            except Exception as err:  # whatever it is, the page says so rather than fail
                log.exception("fetching the models of provider %s", provider.name)
                e.error = f"{type(err).__name__}: {err}"

        e.task = asyncio.create_task(run(), name=f"provider-models-{provider.name}")
    return e.task


async def models(provider: Provider, *, refresh: bool = False, wait: float | None = None) -> _Entry:
    """The provider's list. A fresh one is used as it is; a stale one too while a new one is fetched; one never fetched
    (or ``refresh``) is waited for, ``wait`` seconds at most (None: until it is there)."""
    e = _entry(provider)
    fresh = e.fetched_at and time.time() - e.fetched_at < CACHE_TTL
    if fresh and not refresh:
        return e
    retried = e.error and time.time() - e.asked_at < 30  # a failing gateway isn't asked on every page load
    if retried and not refresh:
        return e
    task = _refresh(provider)
    if e.fetched_at and not refresh:
        return e  # the stale list meanwhile
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(task), timeout=wait)
    return e


def warm() -> None:
    """Fetch every provider's list in the background (at startup, and after the settings change)."""
    for p in configured():
        e = _entry(p)
        if not e.fetched_at or time.time() - e.fetched_at >= CACHE_TTL:
            _refresh(p)


def offers(harness: str) -> bool:
    """Whether a provider's models, as last fetched, include one known to be for ``harness`` (its labels, or set by hand):
    unlabelled models are offered to every harness, and say nothing of whether one works with it."""
    return any(harness in p.harnesses_of(m) and p.told(m) for p in configured() for m in cached(p))


def forget(keep: set[str]) -> None:
    for name in list(_cache):
        if name not in keep:
            _cache.pop(name, None)


_DATED_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def match_catalog_model(models: list[dict[str, Any]], model_id: str | None) -> dict[str, Any] | None:
    """Find the harness catalog entry matching ``model_id`` (stripping routing tags like ``:tag``, context markers
    like ``[1m]``, optional leading ``openai/`` namespace, and dated suffixes like ``-2026-12-11``)."""
    raw = (model_id or "").strip()
    if not raw:
        return None
    ref = parse_ref(raw)
    if ref:
        raw = ref[1]
    own = [m for m in models if m.get("id") and not m.get("provider")]
    by_id = {m["id"]: m for m in own}
    candidates = [raw]
    base = re.split(r"[:\[]", raw, maxsplit=1)[0]
    if base and base not in candidates:
        candidates.append(base)
    if "/" in raw:
        leaf = raw.rsplit("/", 1)[-1]
        if leaf and leaf not in candidates:
            candidates.append(leaf)
        leaf_base = re.split(r"[:\[]", leaf, maxsplit=1)[0]
        if leaf_base and leaf_base not in candidates:
            candidates.append(leaf_base)
    for c in candidates:
        if c in by_id:
            return by_id[c]
    for c in candidates:
        undated = _DATED_SUFFIX.sub("", c)
        if undated != c and undated in by_id:
            return by_id[undated]
    return None


def catalog_entry(provider: Provider, m: ProviderModel, harness: str, base_models: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A provider's model as one of a harness's models (``Harness.catalog``'s entries). ``unlabelled``: offered for want of
    labels, not known to work with the harness."""
    entry: dict[str, Any] = {"id": make_ref(provider.name, m.id), "label": m.label, "provider": provider.name, "model": m.id}
    if not provider.told(m):
        entry["unlabelled"] = True
    if harness == "grok":  # Grok Build takes an effort for the models told so (grok.py)
        entry["efforts"] = ["low", "medium", "high"] if REASONING.search(m.id) else []
    elif harness == "codex" and base_models:
        matched = match_catalog_model(base_models, m.id)
        if matched:
            if matched.get("efforts"):
                entry["efforts"] = list(matched["efforts"])
            if matched.get("default_effort"):
                entry["default_effort"] = matched["default_effort"]
    return entry


async def merge_into(d: dict[str, Any]) -> None:
    """Add the providers' models to a harness's catalog (``/api/meta``'s), after its own."""
    hid = d.get("id")
    providers = configured()
    if not providers or not hid:
        return
    entries = await asyncio.gather(*(models(p, wait=COLD_WAIT) for p in providers))
    base_models = list(d.get("models") or [])
    out = list(base_models)
    seen = {m.get("id") for m in out}
    for p, e in zip(providers, entries):
        for m in e.models:
            if hid in p.harnesses_of(m):
                entry = catalog_entry(p, m, hid, base_models)
                if entry["id"] not in seen:
                    seen.add(entry["id"])
                    out.append(entry)
    d["models"] = out


def listing(provider: Provider, found: list[ProviderModel]) -> dict[str, Any]:
    """A provider's list as the settings form shows it: each model with where it goes (``harnesses``; ``auto``: where its
    labels, or their absence, send it; ``hand``: set by hand), and how many each harness gets."""
    counts: dict[str, int] = {}
    rows = []
    for m in found:
        hs = provider.harnesses_of(m)
        for h in hs:
            counts[h] = counts.get(h, 0) + 1
        rows.append({"id": m.id, "label": m.label, "apis": list(m.apis), "labelled": m.labelled, "auto": list(m.harnesses()),
                     "harnesses": list(hs), "hand": m.id in provider.overrides})
    return {"models": rows, "counts": counts}


def describe(provider: Provider, e: _Entry | None) -> dict[str, Any]:
    """What the page is told of a provider: everything but the key."""
    key = provider.api_key
    return {
        "name": provider.name, "base_url": provider.base_url, "gemini_base_url": provider.gemini_base_url,
        "key_set": bool(key), "key_hint": f"…{key[-4:]}" if len(key) >= 12 else ("…" if key else ""),
        "overrides": {mid: list(hs) for mid, hs in provider.overrides.items()},
        **listing(provider, e.models if e else []), "fetched_at": (e.fetched_at or None) if e else None, "error": e.error if e else None,
        "loading": bool(e and e.task and not e.task.done()),
    }


async def status(*, refresh: bool = False, wait: float | None = COLD_WAIT) -> list[dict[str, Any]]:
    providers = configured()
    entries = await asyncio.gather(*(models(p, refresh=refresh, wait=wait) for p in providers))
    return [describe(p, e) for p, e in zip(providers, entries)]


def summary() -> list[dict[str, Any]]:
    """/api/meta's word on each provider, from what is cached: its name, how many models, what went wrong."""
    out = []
    for p in configured():
        e = _cache.get(p.name)
        e = e if e and e.signature == p.signature() else None
        out.append({"name": p.name, "count": len(e.models) if e else 0, "error": e.error if e else None,
                    "loading": bool(e and e.task and not e.task.done())})
    return out


# --------------------------------------------------------------------------
# Saving from the settings form
# --------------------------------------------------------------------------


def validated(items: Any, current: list[Provider] | None = None) -> list[dict[str, Any]]:
    """The settings form's providers as settings.json keeps them. An entry with no ``api_key`` keeps the key of the
    provider it was (``key_from``: its name before an edit); ``models`` keeps where models were sent by hand. Raises
    ValueError saying what is wrong."""
    if not isinstance(items, list):
        raise ValueError("providers must be a list")
    keys = {p.name: p.api_key for p in (current if current is not None else configured())}
    out: list[dict[str, Any]] = []
    names: set[str] = set()
    for p in items:
        if not isinstance(p, dict):
            raise ValueError("each provider is an object")
        name = str(p.get("name") or "").strip()
        if not NAME.fullmatch(name):
            raise ValueError(f"“{name}”: a provider's name has letters, digits, '.', '_' and '-' only (up to 40)")
        if name in names:
            raise ValueError(f"two providers are named “{name}”")
        names.add(name)
        entry: dict[str, Any] = {"name": name, "base_url": normalize_url(p.get("base_url"))}
        key = p.get("api_key")
        key = str(key).strip() if isinstance(key, str) and key.strip() else keys.get(str(p.get("key_from") or name), "")
        entry["api_key"] = key
        if p.get("gemini_base_url"):
            entry["gemini_base_url"] = normalize_url(p["gemini_base_url"])
        try:
            hand = overrides_of(p.get("models"))
        except ValueError as e:
            raise ValueError(f"{name}: {e}") from None
        if hand:
            entry["models"] = {mid: list(hs) for mid, hs in hand.items()}
        out.append(entry)
    return out


def provider_of(entry: dict[str, Any]) -> Provider:
    """A provider as ``validated`` gives it (one not saved yet, for the form's fetch)."""
    return Provider(entry["name"], entry["base_url"], entry.get("api_key") or "", entry.get("gemini_base_url"), overrides_of(entry.get("models")))
