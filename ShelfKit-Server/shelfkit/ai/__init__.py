"""AI services: the accounts the Settings screen keeps, and one way to ask any of them.

Three run a program on this computer that is signed in to the owner's own plan, without a key (cli.py):

* Claude Code, Mistral Vibe, Google Antigravity

Four have an API key the owner pastes into Settings › AI services:

* Claude (Anthropic)   - the official `anthropic` SDK
* OpenAI               - the official `openai` SDK
* DeepSeek, Mistral    - their OpenAI-compatible chat endpoints, through the `openai` SDK
                         with the provider's base URL

The SDKs are optional: without them the server runs as before and Settings says which
one to `pip install`. Keys live in the server's own database (settings table), are
never sent back to a browser (only the last four characters), and go nowhere but the
provider's own API.

`ask()` is the one call the rest of the server uses: a system prompt plus a
conversation in, the reply text out, asking for a JSON object when `json=True`.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass
from importlib.util import find_spec

ACCOUNTS_KEY = "ai_accounts"          # {provider: {api_key, model, base_url, enabled}}
DEFAULT_KEY = "ai_default"            # the provider the Develop screen uses
EFFORT_KEY = "ai_effort"              # how hard a model thinks; the picker in the AI chats sets it
FAVOURITES_KEY = "ai_favourites"      # [[provider, model]]: starred in the picker, oldest first
TOKENS_KEY = "api_tokens"             # {name: {value, note, at}}: tokens apps read with tag.token()


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    sdk: str                # the Python package that talks to it ("" = a program, see cli.py)
    default_model: str
    base_url: str           # "" = the SDK's own
    keys_url: str           # where the owner creates a key
    models: tuple = ()      # suggestions; "Load models" asks the provider for the real list
    search: str = ""        # how its API searches the web on its own servers ("" = it cannot)
    search_note: str = ""   # what the owner should know about it


PROVIDERS = {
    p.id: p for p in (
        Provider("claude-code", "Claude Code (your Claude plan)", "", "claude-opus-5-6", "",
                 "https://code.claude.com/docs/en/setup",
                 ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2"),
                 "claude-code", "Claude Code's own web search, on your plan. The limits are asked for, "
                 "not enforced."),
        Provider("vibe", "Mistral Vibe (your Mistral plan)", "", "default", "",
                 "https://github.com/mistralai/mistral-vibe", ("default",)),
        Provider("antigravity", "Google Antigravity (your Google plan)", "", "default", "",
                 "https://antigravity.google/docs/getting-started",
                 ("default", "gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen")),
        Provider("anthropic", "Claude (Anthropic)", "anthropic", "claude-opus-5-5", "",
                 "https://platform.claude.com/settings/keys",
                 ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"),
                 "anthropic", "Anthropic's web search tool; billed per search on your Anthropic account."),
        Provider("openai", "OpenAI", "openai", "gpt-5", "",
                 "https://platform.openai.com/api-keys", (),
                 "openai", "Through OpenAI's Responses API and its web_search tool; billed per search."),
        Provider("deepseek", "DeepSeek", "openai", "deepseek-chat", "https://api.deepseek.com",
                 "https://platform.deepseek.com/api_keys", ("deepseek-chat", "deepseek-reasoner"),
                 "deepseek", "DeepSeek's deepseek_web_search server tool. Only on the models DeepSeek "
                 "lists for it (deepseek-flash); no site limits; JSON mode is off while it searches."),
        Provider("mistral", "Mistral", "openai", "mistral-large-latest", "https://api.mistral.ai/v1",
                 "https://console.mistral.ai/api-keys", ("mistral-large-latest", "codestral-latest",
                                                         "mistral-medium-latest")),
    )
}
# Claude models that take the server-side refusal fallback (see ask_anthropic)
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5",
                    "claude-sonnet-5-5")
# Claude models that take an effort level
EFFORT_MODELS = ("claude-opus-5", "claude-sonnet-5", "claude-fable-5", "claude-haiku-5")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "high"               # coding work: more than the models' own default
MAX_MODELS = 300                      # of a provider's list, kept for the picker


class AIError(Exception):
    """Something to show the owner: no key, a bad key, the provider said no, ..."""


class AICancelled(AIError):
    """The owner stopped a running request."""


def _ready(p: Provider, acc: dict) -> bool:
    """Whether there is something to ask with: a key, or the program (its sign-in shows on use)."""
    from . import cli
    return bool(acc.get("api_key")) if p.sdk else cli.program(p.id) is not None


# Cache find_spec() for 60 s per (name, id(find_spec), len(sys.path)) so /api/ai and
# /api/templates don't scan site-packages on every request.
_SDK_CACHE: dict[tuple[str, int, int], tuple[float, bool]] = {}
_SDK_TTL_S = 60.0


def sdk_available(name: str) -> bool:
    """Whether the package is installed. Only looked up, not imported: that can take many
    seconds, and is for the first real request to do."""
    if name in sys.modules:
        return sys.modules[name] is not None
    key = (name, id(find_spec), len(sys.path))
    now = time.monotonic()
    hit = _SDK_CACHE.get(key)
    if hit is not None and now - hit[0] < _SDK_TTL_S:
        return hit[1]
    ok = find_spec(name) is not None
    if len(_SDK_CACHE) > 32:
        _SDK_CACHE.clear()
    _SDK_CACHE[key] = (now, ok)
    return ok


# ── accounts ──────────────────────────────────────────────────────────────────
def _accounts(store) -> dict:
    raw = store.setting(ACCOUNTS_KEY, {}) or {}
    return {k: v for k, v in raw.items() if k in PROVIDERS and isinstance(v, dict)}


def _mask(key: str) -> str:
    return f"…{key[-4:]}" if len(key) >= 8 else ("set" if key else "")


def public(store) -> dict:
    """Everything Settings shows, without the keys themselves."""
    accounts = _accounts(store)
    default = store.setting(DEFAULT_KEY, None)
    out = []
    for p in PROVIDERS.values():
        acc = accounts.get(p.id, {})
        out.append({
            "id": p.id, "label": p.label, "sdk": p.sdk, "sdk_ok": not p.sdk or sdk_available(p.sdk),
            "kind": "key" if p.sdk else "program", "ready": _ready(p, acc),
            "stored_key": bool(acc.get("stored_key")),
            "keys_url": p.keys_url, "default_model": p.default_model,
            "default_base_url": p.base_url, "models": list(p.models),
            "has_key": bool(acc.get("api_key")), "key_hint": _mask(acc.get("api_key", "")),
            "model": acc.get("model") or "", "base_url": acc.get("base_url") or "",
            "enabled": bool(acc.get("enabled", bool(acc.get("api_key")))),
            "checked_at": acc.get("checked_at"), "check": acc.get("check"),
            "search": bool(p.search), "search_note": p.search_note,
            "web_search": bool(p.search and acc.get("web_search")),
        })
    usable = [x["id"] for x in out if x["ready"] and x["enabled"]]
    if default not in usable:
        default = usable[0] if usable else None
    return {"providers": out, "default": default, "tokens": tokens_public(store)}


def save(store, provider: str, changes: dict) -> dict:
    """Update one account. api_key "" clears it; a missing api_key keeps the old one."""
    if provider not in PROVIDERS:
        raise AIError(f"unknown AI service {provider!r}")
    accounts = _accounts(store)
    acc = dict(accounts.get(provider, {}))
    had_key = bool(acc.get("api_key"))
    if not PROVIDERS[provider].sdk and (changes.get("api_key") or changes.get("base_url")):
        raise AIError(f"{PROVIDERS[provider].label} uses its own sign-in, not a key")
    if "api_key" in changes:
        key = str(changes.get("api_key") or "").strip()
        if len(key) > 400 or any(c.isspace() for c in key):
            raise AIError("that does not look like an API key")
        acc["api_key"] = key
        acc.pop("check", None)
        acc.pop("checked_at", None)
    if "model" in changes:
        model = str(changes.get("model") or "").strip()
        if len(model) > 120 or not re.fullmatch(r"[A-Za-z0-9._:/@-]*", model):
            raise AIError("a model name has letters, digits and . _ : / @ - only")
        acc["model"] = model
    if "base_url" in changes:
        url = str(changes.get("base_url") or "").strip().rstrip("/")
        if url and not re.match(r"^https?://[^\s]+$", url):
            raise AIError("the base URL must start with http:// or https://")
        acc["base_url"] = url
    if "enabled" in changes:
        acc["enabled"] = bool(changes["enabled"])
    if "web_search" in changes:
        if changes["web_search"] and not PROVIDERS[provider].search:
            raise AIError(f"{PROVIDERS[provider].label}'s API has no web search of its own")
        acc["web_search"] = bool(changes["web_search"])
    if changes.get("api_key") and not had_key:
        acc["enabled"] = True            # a first key turns the service on
    accounts[provider] = acc
    store.set_setting(ACCOUNTS_KEY, accounts)
    if changes.get("default"):
        store.set_setting(DEFAULT_KEY, provider)
    return public(store)


def _default_provider(store, accounts: dict) -> str | None:
    """Resolve the active default provider without constructing the full public() view."""
    default = store.setting(DEFAULT_KEY, None)
    if default in PROVIDERS:
        p = PROVIDERS[default]
        acc = accounts.get(default, {})
        if _ready(p, acc) and acc.get("enabled", bool(acc.get("api_key"))):
            return default
    for p in PROVIDERS.values():
        acc = accounts.get(p.id, {})
        if _ready(p, acc) and acc.get("enabled", bool(acc.get("api_key"))):
            return p.id
    return None


def _account(store, provider: str | None) -> tuple[Provider, dict]:
    accounts = _accounts(store)
    if not provider:
        provider = _default_provider(store, accounts)
        if not provider:
            raise AIError("no AI service is set up: switch one on under Settings › AI services")
    if provider not in PROVIDERS:
        raise AIError(f"unknown AI service {provider!r}")
    p = PROVIDERS[provider]
    acc = accounts.get(provider, {})
    if not p.sdk:
        if not _ready(p, acc):
            raise AIError(f"{p.label} is not installed on this computer")
        return p, acc
    if not acc.get("api_key"):
        raise AIError(f"{p.label} has no API key: add one under Settings › AI services")
    if not sdk_available(p.sdk):
        raise AIError(f"{p.label} needs the '{p.sdk}' Python package: pip install {p.sdk}")
    return p, acc


def efforts_of(provider: str, model: str) -> list[str]:
    """The effort levels this model takes; [] = it has no such setting."""
    if provider in ("anthropic", "claude-code") and model.startswith(EFFORT_MODELS):
        return list(EFFORTS)
    if provider == "antigravity":
        if model.startswith(("gemini-4-neon", "gemini-4-hydrogen", "gemini-4-helium")):
            return ["low", "medium", "high", "xhigh"]
        if model.startswith("gemini-4-carbon"):
            return ["low", "medium", "high"]
        return []
    if provider == "openai" and re.match(r"(gpt-5|o3|o4)", model) and not re.search(r"-(chat|pro)", model):
        return ["low", "medium", "high"]
    return []


def effort(store) -> str:
    """The owner's effort setting. Before the picker it was part of the Develop settings."""
    value = store.setting(EFFORT_KEY, None) or (store.setting("develop_config", {}) or {}).get("effort")
    return value if value in EFFORTS else DEFAULT_EFFORT


def set_effort(store, value: str) -> None:
    if value not in EFFORTS:
        raise AIError(f"effort is one of {', '.join(EFFORTS)}")
    store.set_setting(EFFORT_KEY, value)


def _effort_for(provider: str, model: str, wanted: str) -> str | None:
    """What to send to this model: the wanted level, else the highest it has."""
    levels = efforts_of(provider, model)
    return (wanted if wanted in levels else levels[-1]) if levels else None


def describe(store, provider: str | None = None) -> dict:
    """{provider, label, model, effort} that ask() would use, or {error}. effort is None for a
    model that has no such setting."""
    try:
        p, acc = _account(store, provider)
    except AIError as exc:
        return {"error": str(exc)}
    model = acc.get("model") or p.default_model
    return {"provider": p.id, "label": p.label, "model": model,
            "effort": _effort_for(p.id, model, effort(store))}


def choices(store) -> dict:
    """What the picker in the AI chats offers: every service that is ready, with its models."""
    accounts = _accounts(store)
    starred = _favourites(store)
    services = []
    for p in PROVIDERS.values():
        acc = accounts.get(p.id, {})
        if not (_ready(p, acc) and acc.get("enabled", bool(acc.get("api_key")))):
            continue
        # the chosen one is always there, also when it was typed in by hand
        names = dict.fromkeys([*(acc.get("models") or p.models or (p.default_model,))])
        names.setdefault(acc.get("model") or p.default_model)
        for provider, model in starred:
            if provider == p.id:
                names.setdefault(model)
        services.append({"id": p.id, "label": p.label, "loaded": bool(acc.get("models")),
                         "models": [{"id": m, "efforts": efforts_of(p.id, m)} for m in names]})
    on = [s["id"] for s in services]
    return {"current": describe(store), "services": services,
            "favourites": [{"provider": p, "model": m} for p, m in starred if p in on]}


def _favourites(store) -> list[list[str]]:
    raw = store.setting(FAVOURITES_KEY, []) or []
    return [f for f in raw if isinstance(f, list) and len(f) == 2 and f[0] in PROVIDERS]


def set_favourite(store, provider: str, model: str, on: bool) -> dict:
    """Star a model in the picker, or take the star off. A favourite of a service that is off
    is kept, and back when the service is."""
    starred = [f for f in _favourites(store) if f != [provider, model]]
    if on:
        if model not in [m["id"] for s in choices(store)["services"] if s["id"] == provider for m in s["models"]]:
            raise AIError(f"no model {model!r} to make a favourite")
        starred.append([provider, model])
    store.set_setting(FAVOURITES_KEY, starred)
    return choices(store)


def choose(store, provider: str | None = None, model: str | None = None,
           effort: str | None = None) -> dict:
    """Pick the service, model and effort that both AI chats use from now on."""
    if effort is not None and effort not in EFFORTS:
        raise AIError(f"effort is one of {', '.join(EFFORTS)}")
    if model and not provider:
        raise AIError("say which AI service the model is from")
    if provider:
        if provider not in [s["id"] for s in choices(store)["services"]]:
            raise AIError(f"{provider!r} is not switched on under Settings › AI services")
        save(store, provider, {"default": True, **({"model": model} if model else {})})
    if effort is not None:
        set_effort(store, effort)
    return choices(store)


# ── API tokens for apps ───────────────────────────────────────────────────────
def tokens_public(store) -> list[dict]:
    raw = store.setting(TOKENS_KEY, {}) or {}
    return [{"name": k, "hint": _mask(v.get("value", "")), "note": v.get("note", ""),
             "at": v.get("at")} for k, v in sorted(raw.items()) if isinstance(v, dict)]


def save_token(store, name: str, value: str | None = None, note: str | None = None,
               remove: bool = False) -> list[dict]:
    name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,40}", name):
        raise AIError("a token name starts with a letter and has letters, digits and _ . - only")
    raw = dict(store.setting(TOKENS_KEY, {}) or {})
    if remove:
        raw.pop(name, None)
    else:
        entry = dict(raw.get(name) or {})
        if value is not None:
            value = str(value).strip()
            if not value or len(value) > 2000:
                raise AIError("paste the token's value")
            entry["value"] = value
            entry["at"] = time.time()
        if note is not None:
            entry["note"] = str(note).strip()[:120]
        if not entry.get("value"):
            raise AIError("paste the token's value")
        raw[name] = entry
    store.set_setting(TOKENS_KEY, raw)
    return tokens_public(store)


def token_value(store, name: str) -> str | None:
    entry = (store.setting(TOKENS_KEY, {}) or {}).get(str(name))
    return entry.get("value") if isinstance(entry, dict) else None


# ── asking ────────────────────────────────────────────────────────────────────
def ask(store, system: str, messages: list[dict], *, provider: str | None = None,
        model: str | None = None, json_mode: bool = False, max_tokens: int = 32000, timeout: float = 600.0,
        web_search: dict | None = None, effort: str | None = None,
        cancel=None, on_progress=None) -> dict:
    """{text, provider, model, usage, seconds, searches}. messages: [{role: user|assistant,
    content: str, or refs.content()'s blocks with pictures}]. web_search ({max, domains}): the limits for a search, used only when the
    service's "web search" box is ticked (Settings › AI services). model and effort: the owner's
    choice when left out. cancel (threading.Event): stops a running request; on_progress(text):
    optional live status while waiting."""
    if cancel is not None and cancel.is_set():
        raise AICancelled("Stopped")
    p, acc = _account(store, provider)
    model = model or acc.get("model") or p.default_model
    effort = _effort_for(p.id, model, effort or globals()["effort"](store))
    started = time.monotonic()
    searches: list[str] = []
    pictures = any(isinstance(m["content"], list) for m in messages)
    search = (web_search or {"max": 5, "domains": []}) if (p.search and acc.get("web_search")) else None
    try:
        if not p.sdk:
            from . import cli
            text, usage, model = cli.ask(p.id, p.label, model, system, messages, json_mode, timeout,
                                         search, effort, searches, cancel=cancel, on_progress=on_progress)
            _note_stored_key(store, p.id)
        elif p.id == "anthropic":
            text, usage = _ask_anthropic(acc, model, system, _blocks(messages, "anthropic"), json_mode,
                                         max_tokens, timeout, search, effort, searches,
                                         cancel=cancel, on_progress=on_progress)
        elif search and p.search == "openai":
            text, usage = _ask_openai_responses(p, acc, model, system, _blocks(messages, "responses"),
                                                json_mode, max_tokens, timeout, search, searches, effort,
                                                cancel=cancel)
        else:
            text, usage = _ask_openai(p, acc, model, system, _blocks(messages, "chat"), json_mode,
                                      max_tokens, timeout,
                                      search if p.search == "deepseek" else None, searches, effort,
                                      cancel=cancel)
    except AICancelled:
        raise
    except AIError as exc:
        if cancel is not None and cancel.is_set():
            raise AICancelled("Stopped") from None
        if pictures and re.search(r": (400|415|422) ", str(exc)):
            raise AIError(f"{exc} (this request had pictures: {model} may not be able to read "
                          "them; pick another model or leave them out)") from exc
        raise
    if cancel is not None and cancel.is_set():
        raise AICancelled("Stopped")
    return {"text": text, "provider": p.id, "label": p.label, "model": model, "usage": usage,
            "seconds": round(time.monotonic() - started, 1), "searches": searches}


def _blocks(messages: list[dict], api: str) -> list[dict]:
    """The messages with their picture blocks (refs.py) in the form this API takes."""
    def block(b: dict) -> dict:
        if b["type"] == "text":
            return {"type": "input_text", "text": b["text"]} if api == "responses" else b
        if api == "anthropic":
            return {"type": "image", "source": {"type": "base64", "media_type": b["media_type"],
                                                "data": b["data"]}}
        url = f"data:{b['media_type']};base64,{b['data']}"
        return ({"type": "input_image", "image_url": url} if api == "responses"
                else {"type": "image_url", "image_url": {"url": url}})
    return [m if isinstance(m["content"], str) else {**m, "content": [block(b) for b in m["content"]]}
            for m in messages]


def search_on(store, provider: str | None = None) -> bool:
    """Whether a request to this service (default: the Develop one) searches the web."""
    try:
        p, acc = _account(store, provider)
    except AIError:
        return False
    return bool(p.search and acc.get("web_search"))


# models that take the web search tool with dynamic filtering; older ones the basic one
_SEARCH_NEW = ("claude-opus-5", "claude-sonnet-5", "claude-fable-5", "claude-mythos-5", "claude-haiku-5",
               "claude-opus-4-6", "claude-opus-4-7", "claude-opus-4-8", "claude-sonnet-4-6")
MAX_CONTINUATIONS = 4       # a long search turn pauses; resume it at most this often


def _watch_cancel(cancel, closer):
    """While active, calls `closer()` as soon as `cancel` is set."""
    import contextlib
    import threading

    @contextlib.contextmanager
    def _ctx():
        if cancel is None:
            yield
            return
        if cancel.is_set():
            raise AICancelled("Stopped")
        done = threading.Event()

        def watch():
            while not done.is_set():
                if cancel.wait(0.1):
                    if not done.is_set():
                        try:
                            closer()
                        except Exception:  # noqa: BLE001
                            pass
                    return

        threading.Thread(target=watch, name="ai-cancel", daemon=True).start()
        try:
            yield
        finally:
            done.set()

    return _ctx()


def _ask_anthropic(acc, model, system, messages, json_mode, max_tokens, timeout,
                   web_search=None, effort=None, searches=None, cancel=None, on_progress=None):
    import anthropic

    client = anthropic.Anthropic(api_key=acc["api_key"], base_url=acc.get("base_url") or None,
                                 timeout=timeout, max_retries=2)
    sys_text = system + ("\n\nAnswer with one JSON object and nothing else." if json_mode else "")
    # the system prompt (rules, SDK, InkLayout reference, example apps) is the same on every
    # request and repair round: cache it, so later requests read it at a fraction of the price
    params = dict(model=model, max_tokens=max_tokens, messages=messages,
                  system=[{"type": "text", "text": sys_text, "cache_control": {"type": "ephemeral"}}])
    if model.startswith(EFFORT_MODELS):
        params["output_config"] = {"effort": effort or "high"}     # coding work: more than the default
    if web_search:
        tool = {"type": "web_search_20260209" if model.startswith(_SEARCH_NEW) else "web_search_20250305",
                "name": "web_search", "max_uses": int(web_search.get("max") or 5)}
        if web_search.get("domains"):
            tool["allowed_domains"] = list(web_search["domains"])
        params["tools"] = [tool]

    def drain(stream):
        if (on_progress is not None or cancel is not None) and hasattr(stream, "text_stream"):
            chars, last = 0, 0.0
            for chunk in stream.text_stream:
                if cancel is not None and cancel.is_set():
                    raise AICancelled("Stopped")
                chars += len(chunk)
                now = time.monotonic()
                if on_progress is not None and (last == 0.0 or now - last >= 0.25):
                    last = now
                    on_progress(f"Receiving reply ({chars:,} chars)")
            if on_progress is not None and chars:
                on_progress(f"Receiving reply ({chars:,} chars)")
        return stream.get_final_message()

    def run(p):
        if cancel is not None and cancel.is_set():
            raise AICancelled("Stopped")
        if model in _FALLBACK_MODELS:
            # a request a safety classifier declines is re-run on a fallback model
            with client.beta.messages.stream(**p, betas=["server-side-fallback-2026-07-01"],
                                             fallbacks="default") as stream:
                return drain(stream)
        with client.messages.stream(**p) as stream:
            return drain(stream)

    try:
        with _watch_cancel(cancel, getattr(client, "close", lambda: None)):
            message = run(params)
            totals = {"input": 0, "output": 0, "cached": 0}
            for turn in range(MAX_CONTINUATIONS + 1):
                totals["input"] += message.usage.input_tokens or 0
                totals["output"] += message.usage.output_tokens or 0
                totals["cached"] += getattr(message.usage, "cache_read_input_tokens", None) or 0
                for b in message.content:
                    if b.type == "server_tool_use" and searches is not None:
                        q = (getattr(b, "input", None) or {}).get("query")
                        if q:
                            searches.append(str(q)[:200])
                # a server-side search loop that ran long pauses: send it back and it resumes
                if message.stop_reason != "pause_turn" or turn == MAX_CONTINUATIONS:
                    break
                params = {**params, "messages": [*params["messages"],
                                                 {"role": "assistant", "content": message.content}]}
                message = run(params)
    except AICancelled:
        raise
    except Exception as exc:
        if cancel is not None and cancel.is_set():
            raise AICancelled("Stopped") from None
        if isinstance(exc, anthropic.AuthenticationError):
            raise AIError("Claude refused the API key (check it under Settings › AI services)") from exc
        if isinstance(exc, anthropic.PermissionDeniedError):
            raise AIError(f"Claude: the key may not use this: {exc.message}") from exc
        if isinstance(exc, anthropic.NotFoundError):
            raise AIError(f"Claude does not know the model {model!r}") from exc
        if isinstance(exc, anthropic.RateLimitError):
            raise AIError("Claude: rate limited, try again in a minute") from exc
        if isinstance(exc, anthropic.APIStatusError):
            raise AIError(f"Claude: {exc.status_code} {exc.message}") from exc
        if isinstance(exc, anthropic.APIConnectionError):
            raise AIError("could not reach Claude (network)") from exc
        raise
    if message.stop_reason == "refusal":
        raise AIError("Claude declined this request")
    if message.stop_reason == "pause_turn":
        raise AIError("Claude was still searching after several rounds; ask more narrowly")
    # with web search the reply can hold remarks before and between searches: the answer is
    # the text after the last search result
    blocks = list(message.content)
    last = max((i for i, b in enumerate(blocks) if b.type.endswith("_tool_result")), default=-1)
    text = "".join(b.text for b in blocks[last + 1:] if b.type == "text")
    if message.stop_reason == "max_tokens":
        raise AIError("the reply was cut off (too long); ask for a smaller change")
    usage = {"input": totals["input"], "output": totals["output"], "cached": totals["cached"] or None}
    return text, usage


def _openai_errors(p: Provider, exc):
    import openai
    if isinstance(exc, openai.AuthenticationError):
        return AIError(f"{p.label} refused the API key (check it under Settings › AI services)")
    if isinstance(exc, openai.NotFoundError):
        return AIError(f"{p.label}: not found ({exc.message}); check the model name")
    if isinstance(exc, openai.RateLimitError):
        return AIError(f"{p.label}: rate limited or out of credit")
    if isinstance(exc, openai.APIStatusError):
        return AIError(f"{p.label}: {exc.status_code} {exc.message}")
    if isinstance(exc, openai.APIConnectionError):
        return AIError(f"could not reach {p.label} (network)")
    return None


def _ask_openai_responses(p: Provider, acc, model, system, messages, json_mode, max_tokens, timeout,
                          search, searches, effort=None, cancel=None):
    """OpenAI with web search: its Responses API runs the searches on OpenAI's servers."""
    import openai

    client = openai.OpenAI(api_key=acc["api_key"], base_url=acc.get("base_url") or p.base_url or None,
                           timeout=timeout, max_retries=2)
    tool = {"type": "web_search"}
    if search.get("domains"):
        tool["filters"] = {"allowed_domains": list(search["domains"])}
    try:
        with _watch_cancel(cancel, getattr(client, "close", lambda: None)):
            reply = client.responses.create(
                model=model, max_output_tokens=max_tokens, tools=[tool],
                **({"reasoning": {"effort": effort}} if effort else {}),
                max_tool_calls=int(search.get("max") or 5),
                instructions=system + ("\n\nAnswer with one JSON object and nothing else." if json_mode else ""),
                input=[{"role": m["role"], "content": m["content"]} for m in messages])
    except AICancelled:
        raise
    except Exception as exc:
        if cancel is not None and cancel.is_set():
            raise AICancelled("Stopped") from None
        if isinstance(exc, openai.OpenAIError):
            raise (_openai_errors(p, exc) or AIError(f"{p.label}: {exc}")) from exc
        raise
    for item in reply.output or []:
        if getattr(item, "type", "") == "web_search_call":
            action = getattr(item, "action", None)
            q = getattr(action, "query", None) if action is not None else None
            if q:
                searches.append(str(q)[:200])
    if getattr(reply, "status", "") == "incomplete":
        raise AIError("the reply was cut off (too long); ask for a smaller change")
    u = reply.usage
    usage = {"input": getattr(u, "input_tokens", None), "output": getattr(u, "output_tokens", None)}
    return reply.output_text or "", usage


def _ask_openai(p: Provider, acc, model, system, messages, json_mode, max_tokens, timeout,
                search=None, searches=None, effort=None, cancel=None):
    import openai

    client = openai.OpenAI(api_key=acc["api_key"], base_url=acc.get("base_url") or p.base_url or None,
                           timeout=timeout, max_retries=2)
    params = dict(model=model, messages=[{"role": "system", "content": system}, *messages])
    if search:
        # DeepSeek's server tool searches on its side; it refuses JSON mode, so the prompt asks
        params["tools"] = [{"type": "deepseek_web_search"}]
        params["messages"][0] = {"role": "system", "content": system + (
            "\n\nAnswer with one JSON object and nothing else." if json_mode else "")}
    elif json_mode:
        params["response_format"] = {"type": "json_object"}
    if p.id == "openai":
        params["max_completion_tokens"] = max_tokens
        if effort:
            params["reasoning_effort"] = effort
    else:
        params["max_tokens"] = min(max_tokens, 8192)     # DeepSeek and Mistral cap lower
    try:
        with _watch_cancel(cancel, getattr(client, "close", lambda: None)):
            reply = client.chat.completions.create(**params)
    except AICancelled:
        raise
    except Exception as exc:
        if cancel is not None and cancel.is_set():
            raise AICancelled("Stopped") from None
        if isinstance(exc, openai.AuthenticationError):
            raise AIError(f"{p.label} refused the API key (check it under Settings › AI services)") from exc
        if isinstance(exc, openai.NotFoundError):
            raise AIError(f"{p.label} does not know the model {model!r}") from exc
        if isinstance(exc, openai.RateLimitError):
            raise AIError(f"{p.label}: rate limited or out of credit") from exc
        if isinstance(exc, openai.APIStatusError):
            raise AIError(f"{p.label}: {exc.status_code} {exc.message}") from exc
        if isinstance(exc, openai.APIConnectionError):
            raise AIError(f"could not reach {p.label} (network)") from exc
        raise
    choice = reply.choices[0]
    if search and searches is not None:
        try:
            for call in (choice.message.to_dict().get("server_tool_calls") or []):
                for c in (call.get("calls") or [call]):
                    for q in ((c.get("action") or {}).get("queries") or []):
                        searches.append(str(q)[:200])
        except (AttributeError, TypeError):
            pass
    if choice.finish_reason == "length":
        raise AIError("the reply was cut off (too long); ask for a smaller change")
    usage = {"input": getattr(reply.usage, "prompt_tokens", None),
             "output": getattr(reply.usage, "completion_tokens", None)}
    return choice.message.content or "", usage


def models(store, provider: str) -> list[str]:
    """The provider's own model list, for Settings and the picker in the AI chats, which
    remembers it."""
    p, acc = _account(store, provider)
    found = _load_models(p, acc)
    accounts = _accounts(store)
    accounts.setdefault(p.id, {})["models"] = found[:MAX_MODELS]
    store.set_setting(ACCOUNTS_KEY, accounts)
    _note_stored_key(store, p.id)
    return found


def _load_models(p: Provider, acc: dict) -> list[str]:
    if not p.sdk:
        from . import cli
        return cli.models(p.id, p.label)
    try:
        if p.id == "anthropic":
            import anthropic
            client = anthropic.Anthropic(api_key=acc["api_key"], base_url=acc.get("base_url") or None,
                                         timeout=30.0)
            return [m.id for m in client.models.list()]
        import openai
        client = openai.OpenAI(api_key=acc["api_key"], base_url=acc.get("base_url") or p.base_url or None,
                               timeout=30.0)
        return sorted(m.id for m in client.models.list())
    except Exception as exc:  # noqa: BLE001 - shown to the owner as is
        raise AIError(f"{p.label}: could not list models: {exc}") from exc


def check(store, provider: str) -> dict:
    """A tiny request, to prove the key and the model work. Remembered for Settings."""
    try:
        r = ask(store, "You check that a connection works.", [{"role": "user", "content": "Reply with OK."}],
                provider=provider, max_tokens=2000, timeout=60.0, effort="low")
        result = {"ok": True, "text": f"Works: {r['model']} answered in {r['seconds']} s"}
    except AIError as exc:
        result = {"ok": False, "text": str(exc)}
    accounts = _accounts(store)
    if provider in accounts or not PROVIDERS[provider].sdk:
        accounts.setdefault(provider, {})["check"] = result
        accounts[provider]["checked_at"] = time.time()
        store.set_setting(ACCOUNTS_KEY, accounts)
    return result


def sign_in_status(store, provider: str) -> dict:
    """The program behind a service without a key: installed, signed in?"""
    from . import cli
    if provider not in PROVIDERS or PROVIDERS[provider].sdk:
        raise AIError(f"{provider!r} has no sign-in of its own")
    told = cli.status(provider)
    _note_stored_key(store, provider)
    return {**told, "stored_key": bool(_accounts(store).get(provider, {}).get("stored_key"))}


def _note_stored_key(store, provider: str) -> None:
    """Remember whether Vibe runs on a key instead of a sign-in: Settings says so."""
    from . import cli
    accounts = _accounts(store)
    acc = accounts.setdefault(provider, {})
    if provider == "vibe" and cli.vibe_on_key is not None and cli.vibe_on_key != acc.get("stored_key"):
        acc["stored_key"] = cli.vibe_on_key
        store.set_setting(ACCOUNTS_KEY, accounts)


def sign_in(store, provider: str) -> dict:
    from . import cli
    if provider not in PROVIDERS or PROVIDERS[provider].sdk:
        raise AIError(f"{provider!r} has no sign-in of its own")
    return cli.sign_in(provider)


def parse_json(text: str) -> dict:
    """The JSON object in a reply, even when a model wrapped it in a code fence or prose."""
    text = text.strip()
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(text[start:end + 1])
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
    raise AIError("the AI did not answer with the JSON it was asked for")
