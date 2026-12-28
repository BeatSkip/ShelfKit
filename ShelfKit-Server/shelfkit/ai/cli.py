"""AI through a command line program that is already signed in: the owner's own plan pays,
there is no API key.

* Claude Code         - `claude -p`, one run per request, on the Claude plan
* Mistral Vibe        - `vibe-acp`, one Agent Client Protocol session per request, on the Mistral plan
* Google Antigravity  - `agy acp`, one Agent Client Protocol session per request, on the Google plan

All are coding agents with tools of their own. Here they only answer: every tool is switched
off (Claude may keep its web search), their settings, MCP servers and plugins are not read, and
they run in an empty temporary folder. That is checked, not assumed. A run is stopped when

* the program reports other tools than it was given, or an ACP agent tries to use one,
* Claude Code does not use the account sign-in: an API key would be billed per request. Keys in
  the server's environment are not passed on to it (or to Antigravity). Vibe is used the way it
  is set up, also on a Mistral key of its own; Settings then says so (vibe_on_key),
* it runs another model than the one that was asked for.

The same approach as MechaNote's delegated runtime (its ADR 0003), without the tool bridge.
For the owner's own use on their own computer: that is what a personal plan is for.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import EFFORT_MODELS, AICancelled, AIError

WINDOWS = os.name == "nt"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
JSON_ONLY = "\n\nAnswer with one JSON object and nothing else."
START_S = 90.0              # vibe-acp takes several seconds to start

_SECRET = ("_API_KEY", "_AUTH_TOKEN", "_ACCESS_TOKEN", "_SECRET", "_PASSWORD", "_PRIVATE_KEY")
# no secrets, but they send Claude Code to another backend or account
_ROUTING = {"CLAUDECODE", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
            "ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL"}
# what vibe-acp's _auth/status says when it runs on a key instead of the account
_VIBE_KEY_STATES = {"os_keyring", "process_env", "vibe_home_env_file"}

CLAUDE_SIGN_IN = "sign in under Settings › AI services, or run `claude auth login`"
VIBE_SIGN_IN = "sign in under Settings › AI services, or run `vibe`"
ANTIGRAVITY_SIGN_IN = "sign in under Settings › AI services, or run `agy acp --login`"


# ── the programs ──────────────────────────────────────────────────────────────
def program(provider: str) -> str | None:
    """The full path of the program, or None. On Windows only a real .exe: npm's claude.cmd
    would pass our arguments through a shell."""
    name = {"claude-code": "claude", "vibe": "vibe-acp", "antigravity": "agy"}[provider]
    return _find(name)


# Cache CLI binary lookup for 60 s per (name, PATH, id(shutil.which)) so Settings /
# Templates / Develop don't rescan PATH on every view.
_FIND_CACHE: dict[tuple[str, str, int], tuple[float, str | None]] = {}
_FIND_TTL_S = 60.0


def _find(name: str) -> str | None:
    key = (name, os.environ.get("PATH", ""), id(shutil.which))
    now = time.monotonic()
    hit = _FIND_CACHE.get(key)
    if hit is not None and now - hit[0] < _FIND_TTL_S:
        return hit[1]
    exe = f"{name}.exe" if WINDOWS else name
    found = shutil.which(exe)
    if not found:
        # where their installers put them, also when the server was started without it on PATH
        candidates = [Path.home() / ".local" / "bin" / exe]
        if name == "agy":
            if WINDOWS and os.environ.get("LOCALAPPDATA"):
                candidates.insert(0, Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin" / exe)
            candidates.append(Path.home() / ".agy" / "bin" / exe)
        for own in candidates:
            if own.is_file():
                found = str(own)
                break
    if len(_FIND_CACHE) > 32:
        _FIND_CACHE.clear()
    _FIND_CACHE[key] = (now, found)
    return found


def _env(provider: str) -> dict:
    env = {k: v for k, v in os.environ.items()
           if (not k.upper().endswith(_SECRET) and k.upper() not in _ROUTING)
           or (provider == "vibe" and k.upper() == "MISTRAL_API_KEY")}
    if provider == "vibe":
        env = {k: v for k, v in env.items() if not k.upper().startswith("VIBE_") or k.upper() == "VIBE_HOME"}
        env["VIBE_ENABLED_TOOLS"] = '["shelfkit_no_tools"]'     # a name nothing has: all tools off
    return env


# whether Vibe last ran on a key instead of a signed-in account; None = not seen yet
vibe_on_key: bool | None = None


class _Run:
    """One process in an empty folder of its own, gone when the block ends or time is up."""

    def __init__(self, provider: str, label: str, argv: list[str], timeout: float,
                 files: dict[str, str] | None = None, cancel=None):
        if cancel is not None and cancel.is_set():
            raise AICancelled("Stopped")
        self.label = label
        self.timed_out = False
        self.cancelled = False
        self._done = threading.Event()
        self._dir = tempfile.TemporaryDirectory(prefix="shelfkit-ai-", ignore_cleanup_errors=True)
        self.folder = self._dir.name
        self._err = tempfile.TemporaryFile()
        try:
            for name, text in (files or {}).items():
                (Path(self.folder) / name).write_text(text, encoding="utf-8")
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._err,
                                         cwd=self.folder, env=_env(provider), creationflags=_NO_WINDOW,
                                         start_new_session=not WINDOWS)
        except OSError as exc:
            self._err.close()
            self._dir.cleanup()
            raise AIError(f"{label} did not start: {exc}") from exc
        self._timer = threading.Timer(timeout, self._too_long)
        self._timer.daemon = True
        self._timer.start()
        if cancel is not None:
            threading.Thread(target=self._watch_cancel, args=(cancel,), name="cli-cancel", daemon=True).start()

    def _watch_cancel(self, cancel) -> None:
        while not self._done.is_set():
            if cancel.wait(0.1):
                if not self._done.is_set():
                    self.cancelled = True
                    self.kill()
                return

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._done.set()
        self._timer.cancel()
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(5 if _exc[0] is None else 0.2)
        except subprocess.TimeoutExpired:
            self.kill()
        self.proc.stdout.close()
        self._err.close()
        self._dir.cleanup()

    def _too_long(self) -> None:
        self.timed_out = True
        self.kill()

    def kill(self) -> None:
        """The process and what it started (vibe-acp runs a second program)."""
        try:
            if WINDOWS:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True,
                               creationflags=_NO_WINDOW, timeout=15)
            else:
                os.killpg(self.proc.pid, 9)
            self.proc.wait(5)
        except (OSError, subprocess.SubprocessError):
            self.proc.kill()

    def send(self, message: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        except OSError:
            raise self.died() from None

    def messages(self):
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                yield message

    def died(self) -> AIError:
        if self.cancelled:
            return AICancelled("Stopped")
        if self.timed_out:
            return AIError(f"{self.label} took too long and was stopped")
        try:
            self.proc.wait(2)
        except subprocess.TimeoutExpired:
            pass
        self._err.seek(0)
        lines = self._err.read().decode("utf-8", "replace").strip().splitlines()
        return AIError(f"{self.label} stopped without an answer" + (f": {lines[-1][:300]}" if lines else ""))


def _output(argv: list[str], provider: str, timeout: float = 20) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                              env=_env(provider), creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace")


# ── asking ────────────────────────────────────────────────────────────────────
def _one_message(messages: list[dict]) -> list[dict]:
    """The conversation as the parts of one message: these programs keep their own history and
    take only what the user says, so the earlier turns go in as text (pictures stay pictures)."""
    parts: list[dict] = []

    def text(value: str) -> None:
        if parts and parts[-1]["type"] == "text":
            parts[-1]["text"] += "\n\n" + value
        else:
            parts.append({"type": "text", "text": value})

    if len(messages) > 1:
        text("The conversation so far. Answer the last message.")
    for i, m in enumerate(messages):
        if len(messages) > 1:
            text("=== the last message ===" if i == len(messages) - 1
                 else "=== you answered ===" if m["role"] == "assistant" else "=== the user said ===")
        for block in ([{"type": "text", "text": m["content"]}] if isinstance(m["content"], str) else m["content"]):
            if block["type"] == "text":
                text(block["text"])
            else:
                parts.append(block)
    return parts


def ask(provider: str, label: str, model: str, system: str, messages: list[dict],
        json_mode: bool, timeout: float, search: dict | None, effort: str | None,
        searches: list[str], cancel=None, on_progress=None) -> tuple[str, dict, str]:
    """(text, usage, the model that answered)."""
    exe = program(provider)
    if not exe:
        raise AIError(f"{label} is not installed on this computer")
    system += JSON_ONLY if json_mode else ""
    parts = _one_message(messages)
    if provider == "vibe":
        return _ask_vibe(exe, label, model, system, parts, timeout, cancel=cancel, on_progress=on_progress)
    if provider == "antigravity":
        return _ask_antigravity(exe, label, model, system, parts, timeout, effort,
                                cancel=cancel, on_progress=on_progress)
    return _ask_claude(exe, label, model, system, parts, timeout, search, effort, searches,
                       cancel=cancel, on_progress=on_progress)


def _claude_args(exe: str, tools: str = "") -> list[str]:
    """No tools but `tools`, no settings files (so no hooks or plugins), no MCP servers."""
    return [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--tools", tools, "--setting-sources=", "--strict-mcp-config", "--no-session-persistence"]


def _ask_claude(exe, label, model, system, parts, timeout, search, effort, searches,
                cancel=None, on_progress=None):
    argv = _claude_args(exe, "WebSearch" if search else "")
    if search:
        argv += ["--allowedTools", "WebSearch"]
        system += f"\n\nSearch the web at most {int(search.get('max') or 5)} times."
        if search.get("domains"):
            system += " Search only these sites: " + ", ".join(search["domains"]) + "."
    # a file: the system prompt is longer than a Windows command line may be
    argv += ["--model", model, "--system-prompt-file", "system.txt"]
    if model.startswith(EFFORT_MODELS):
        argv += ["--effort", effort or "high"]
    content = [p if p["type"] == "text" else {"type": "image", "source": {
        "type": "base64", "media_type": p["media_type"], "data": p["data"]}} for p in parts]
    checked = False
    chars = 0
    with _Run("claude-code", label, argv, timeout, {"system.txt": system}, cancel=cancel) as run:
        if on_progress:
            on_progress("Starting Claude Code…")
        run.send({"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None})
        run.proc.stdin.close()
        for msg in run.messages():
            if run.cancelled:
                raise AICancelled("Stopped")
            kind = msg.get("type")
            if kind == "system" and msg.get("subtype") == "init":
                _check_claude(msg, label, model, {"WebSearch"} if search else set())
                checked = True
                if on_progress:
                    on_progress(f"Connected to {model}")
            elif kind == "assistant":
                for block in (msg.get("message") or {}).get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use":
                        query = (block.get("input") or {}).get("query")
                        if query:
                            searches.append(str(query)[:200])
                            if on_progress:
                                on_progress(f"Searching: {str(query)[:80]}")
                    elif btype == "thinking" and on_progress:
                        on_progress("Thinking…")
                    elif btype == "text":
                        chars += len(str(block.get("text") or ""))
                        if on_progress and chars:
                            on_progress(f"Receiving reply ({chars:,} chars)")
            elif kind == "result":
                text = _claude_result(msg, label, model)
                if not checked:
                    raise AIError(f"{label} did not say which tools and sign-in it uses, so its answer was not used")
                u = msg.get("usage") or {}
                return text, {"input": u.get("input_tokens"), "output": u.get("output_tokens"),
                              "cached": u.get("cache_read_input_tokens") or None}, model
        raise run.died()


def _check_claude(init: dict, label: str, model: str, tools: set[str]) -> None:
    if set(init.get("tools") or []) != tools:
        raise AIError(f"{label} started with tools it should not have, so it was stopped")
    if init.get("apiKeySource") != "none":
        raise AIError(f"{label} would use an API key ({init.get('apiKeySource')}) and not your Claude plan: "
                      + CLAUDE_SIGN_IN)
    if init.get("model") != model:
        raise AIError(f"{label} started {init.get('model')} and not {model}: give the model's full name, "
                      "as in the list from Load models")


def _claude_result(msg: dict, label: str, model: str) -> str:
    text = str(msg.get("result") or "")
    if msg.get("is_error"):
        status = msg.get("api_error_status")
        detail = text or "; ".join(str(e) for e in msg.get("errors") or []) or "unknown error"
        if status == 401 or "/login" in detail:
            raise AIError(f"{label} is not signed in: {CLAUDE_SIGN_IN}")
        if status == 404:
            raise AIError(f"{label} does not offer the model {model!r} on your plan")
        raise AIError(f"{label}: {f'{status} ' if status else ''}{detail[:400]}")
    if msg.get("stop_reason") == "refusal":
        raise AIError("Claude declined this request")
    if msg.get("stop_reason") == "max_tokens":
        raise AIError("the reply was cut off (too long); ask for a smaller change")
    return text


class _Acp:
    """The client side of the Agent Client Protocol, as far as one question needs it."""

    def __init__(self, run: _Run, on_progress=None, sign_in_hint: str = VIBE_SIGN_IN):
        self.run = run
        self.text = ""
        self._id = 0
        self._incoming = run.messages()
        self._on_progress = on_progress
        self._sign_in_hint = sign_in_hint
        self._last_progress = 0.0
        self._progress_kind = ""
        self._thought_chars = 0

    def request(self, method: str, params: dict) -> dict:
        self._id += 1
        self.run.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        for msg in self._incoming:
            if self.run.cancelled:
                raise AICancelled("Stopped")
            if "method" in msg:
                self._told(msg)
            elif msg.get("id") == self._id:
                if "error" not in msg:
                    return msg.get("result") or {}
                error = msg["error"] or {}
                if error.get("code") == -32000:
                    raise AIError(f"{self.run.label} is not signed in: {self._sign_in_hint}")
                raise AIError(f"{self.run.label}: {str(error.get('message') or 'unknown error')[:400]}")
        raise self.run.died()

    def _told(self, msg: dict) -> None:
        update = (msg.get("params") or {}).get("update") or {}
        kind = update.get("sessionUpdate")
        if msg["method"] == "session/request_permission" or kind in ("tool_call", "tool_call_update"):
            # its tools are off; one that shows up anyway ends the run
            raise AIError(f"{self.run.label} tried to use a tool of its own, so it was stopped")
        if "id" in msg:
            self.run.send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
        elif kind == "agent_thought_chunk":
            self._thought_chars += len(str((update.get("content") or {}).get("text") or ""))
            now = time.monotonic()
            if self._on_progress and (self._progress_kind != "thought" or now - self._last_progress >= 0.25):
                self._progress_kind = "thought"
                self._last_progress = now
                self._on_progress(f"Thinking ({self._thought_chars:,} chars)")
        elif kind == "agent_message_chunk":
            self.text += str((update.get("content") or {}).get("text") or "")
            now = time.monotonic()
            if self._on_progress and (self._progress_kind != "reply" or now - self._last_progress >= 0.25):
                self._progress_kind = "reply"
                self._last_progress = now
                self._on_progress(f"Receiving reply ({len(self.text):,} chars)")


def _vibe_session(run: _Run, on_progress=None) -> tuple[_Acp, dict]:
    """(connection, the new session)."""
    global vibe_on_key
    acp = _Acp(run, on_progress=on_progress)
    acp.request("initialize", {"protocolVersion": 1, "clientInfo": {"name": "shelfkit", "version": "1"},
                               "capabilities": {}})
    state = acp.request("_auth/status", {}).get("authState")
    session = acp.request("session/new", {"cwd": run.folder, "mcpServers": []})    # fails when signed out
    vibe_on_key = state in _VIBE_KEY_STATES
    return acp, session


def _vibe_option(session: dict) -> dict:
    return next((o for o in session.get("configOptions") or [] if o.get("id") == "model"), {})


def _ask_vibe(exe, label, model, system, parts, timeout, cancel=None, on_progress=None):
    blocks = [{"type": "text", "text": system}] + [
        p if p["type"] == "text" else {"type": "image", "mimeType": p["media_type"], "data": p["data"]}
        for p in parts]                      # ACP has no system prompt: it goes first
    with _Run("vibe", label, [exe], timeout, cancel=cancel) as run:
        if on_progress:
            on_progress("Starting Mistral Vibe…")
        acp, session = _vibe_session(run, on_progress=on_progress)
        option, sid = _vibe_option(session), session.get("sessionId")
        if model == "default":
            model = option.get("currentValue") or model
        else:
            offered = [o.get("value") for o in option.get("options") or []]
            if model not in offered:
                raise AIError(f"{label} does not offer the model {model!r}, only {', '.join(map(str, offered))}")
            now = acp.request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": model})
            if _vibe_option(now).get("currentValue") != model:
                raise AIError(f"{label} did not switch to the model {model!r}")
        if on_progress:
            on_progress(f"Connected to {model}")
        acp.text = ""
        done = acp.request("session/prompt", {"sessionId": sid, "prompt": blocks})
        stop = done.get("stopReason")
        if stop in ("max_tokens", "max_turn_requests"):
            raise AIError("the reply was cut off (too long); ask for a smaller change")
        if stop != "end_turn":
            raise AIError(f"{label} declined this request" if stop == "refusal" else f"{label} stopped: {stop}")
        u = done.get("usage") or {}
        return acp.text, {"input": u.get("inputTokens"), "output": u.get("outputTokens"),
                          "cached": u.get("cachedReadTokens") or None}, model


def _acp_option(session: dict, ids: tuple[str, ...], category: str = "") -> dict:
    for o in session.get("configOptions") or []:
        if o.get("id") in ids or (category and o.get("category") == category):
            return o
    return {}


def _acp_models(session: dict) -> tuple[list[str], str, dict]:
    """(offered model ids, current model id, configOption dict or {}). Handles both ACP v1
    configOptions (`id == "model"`) and `models.availableModels`."""
    opt = _acp_option(session, ("model",), "model")
    if opt:
        offered = [str(o["value"]) for o in opt.get("options") or [] if o.get("value")]
        return offered, str(opt.get("currentValue") or ""), opt
    models_obj = session.get("models") or {}
    offered = []
    for item in models_obj.get("availableModels") or []:
        mid = item.get("modelId") or item.get("id") or item.get("value") if isinstance(item, dict) else item
        if mid:
            offered.append(str(mid))
    return offered, str(models_obj.get("currentModelId") or ""), {}


def _antigravity_session(run: _Run, on_progress=None) -> tuple[_Acp, dict, dict]:
    """(connection, initialize result, the new session)."""
    acp = _Acp(run, on_progress=on_progress, sign_in_hint=ANTIGRAVITY_SIGN_IN)
    init = acp.request("initialize", {"protocolVersion": 1, "clientInfo": {"name": "shelfkit", "version": "1"},
                                      "capabilities": {}})
    session = acp.request("session/new", {"cwd": run.folder, "mcpServers": []})
    return acp, init, session


def _ask_antigravity(exe, label, model, system, parts, timeout, effort, cancel=None, on_progress=None):
    no_tools = "\n\nDo not call any tools, shell commands or file operations; answer directly with text only."
    blocks = [{"type": "text", "text": system + no_tools}] + [
        p if p["type"] == "text" else {"type": "image", "mimeType": p["media_type"], "data": p["data"]}
        for p in parts]
    with _Run("antigravity", label, [exe, "acp"], timeout, cancel=cancel) as run:
        if on_progress:
            on_progress("Starting Google Antigravity…")
        acp, init, session = _antigravity_session(run, on_progress=on_progress)
        sid = session.get("sessionId")
        offered, current, opt = _acp_models(session)
        if model == "default":
            model = current or model
        else:
            if offered and model not in offered:
                raise AIError(f"{label} does not offer the model {model!r}, only {', '.join(offered)}")
            if opt:
                now = acp.request("session/set_config_option",
                                  {"sessionId": sid, "configId": opt["id"], "value": model})
                if _acp_option(now, (opt["id"],), "model").get("currentValue") not in (None, model):
                    raise AIError(f"{label} did not switch to the model {model!r}")
            else:
                acp.request("session/set_model", {"sessionId": sid, "modelId": model})
        if effort:
            eff_opt = _acp_option(session, ("thought_level", "thinking", "effort", "reasoning_effort"), "thought_level")
            eff_vals = [str(o.get("value")) for o in eff_opt.get("options") or [] if o.get("value")]
            if eff_opt and (not eff_vals or effort in eff_vals):
                acp.request("session/set_config_option",
                            {"sessionId": sid, "configId": eff_opt["id"], "value": effort})
        if on_progress:
            on_progress(f"Connected to {model}")
        acp.text = ""
        done = acp.request("session/prompt", {"sessionId": sid, "prompt": blocks})
        caps = (init.get("agentCapabilities") or {}).get("sessionCapabilities") or {}
        if isinstance(caps.get("close"), dict) and sid:
            try:
                acp.request("session/close", {"sessionId": sid})
            except AIError:
                pass
        stop = done.get("stopReason")
        if stop in ("max_tokens", "max_turn_requests"):
            raise AIError("the reply was cut off (too long); ask for a smaller change")
        if stop != "end_turn":
            raise AIError(f"{label} declined this request" if stop == "refusal" else f"{label} stopped: {stop}")
        u = done.get("usage") or {}
        return acp.text, {"input": u.get("inputTokens"), "output": u.get("outputTokens"),
                          "cached": u.get("cachedReadTokens") or None}, model


# ── Settings ──────────────────────────────────────────────────────────────────
def models(provider: str, label: str) -> list[str]:
    """What the sign-in offers. Starts the program, asks no model."""
    exe = program(provider)
    if not exe:
        raise AIError(f"{label} is not installed on this computer")
    if provider == "vibe":
        with _Run("vibe", label, [exe], START_S) as run:
            session = _vibe_session(run)[1]
            return [str(o["value"]) for o in _vibe_option(session).get("options") or [] if o.get("value")]
    if provider == "antigravity":
        with _Run("antigravity", label, [exe, "acp"], START_S) as run:
            _, _, session = _antigravity_session(run)
            offered, _, _ = _acp_models(session)
            return list(dict.fromkeys(offered))
    with _Run("claude-code", label, _claude_args(exe), START_S) as run:
        run.send({"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}})
        for msg in run.messages():
            if msg.get("type") == "control_response":
                offered = ((msg.get("response") or {}).get("response") or {}).get("models") or []
                # the full names: an alias like "opus" fails _check_claude
                return list(dict.fromkeys(str(m.get("resolvedModel") or m.get("value")) for m in offered))
        raise run.died()


def status(provider: str) -> dict:
    """{installed, signed_in, text}: a look at the program and its sign-in, no model asked."""
    exe = program(provider)
    if not exe:
        return {"installed": False, "signed_in": False, "text": "Not installed"}
    try:
        if provider == "vibe":
            with _Run("vibe", "Mistral Vibe", [exe], START_S) as run:
                _vibe_session(run)
            return {"installed": True, "signed_in": True,
                    "text": "Ready, with a stored key" if vibe_on_key else "Signed in"}
        if provider == "antigravity":
            with _Run("antigravity", "Google Antigravity", [exe, "acp"], START_S) as run:
                _, init, _ = _antigravity_session(run)
            ver = (init.get("agentInfo") or {}).get("version")
            head = f"Antigravity {ver}, signed in" if ver else "Signed in"
            return {"installed": True, "signed_in": True, "text": head}
        found = re.search(r"\d+(?:\.\d+)+", _output([exe, "--version"], provider))
        version = f"Claude Code {found.group()}" if found else "Claude Code"
        told = json.loads(_output([exe, "auth", "status"], provider) or "{}")
    except AIError as exc:
        return {"installed": True, "signed_in": False, "text": str(exc)}
    except ValueError:
        told, version = {}, "Claude Code"
    if not told.get("loggedIn"):
        return {"installed": True, "signed_in": False, "text": f"{version}: not signed in"}
    if told.get("authMethod") != "claude.ai":
        return {"installed": True, "signed_in": False,
                "text": f"{version} is signed in with an API key, not with your Claude plan"}
    plan = told.get("subscriptionType")
    return {"installed": True, "signed_in": True,
            "text": f"{version}, signed in" + (f" ({plan} plan)" if plan else "")}


def sign_in(provider: str) -> dict:
    """Open the program's own sign-in in a window on this computer; it never passes through us."""
    argv = {"claude-code": ("claude", "auth", "login"), "vibe": ("vibe",),
            "antigravity": ("agy", "acp", "--login")}[provider]
    exe = _find(argv[0])
    if not exe:
        raise AIError(f"{argv[0]} is not installed on this computer")
    if not WINDOWS:
        return {"opened": False, "text": f"Run `{' '.join(argv)}` in a terminal on the server's computer, "
                                         "sign in, then press Check sign-in."}
    subprocess.Popen([exe, *argv[1:]], env=_env(provider), cwd=Path.home(),
                     creationflags=subprocess.CREATE_NEW_CONSOLE)
    return {"opened": True, "text": "A window opened on this computer. "
            + ("Sign in there with your Mistral account and type /exit when it is ready. "
               if provider == "vibe" else "Follow it and your browser to sign in. ")
            + "Then press Check sign-in."}
