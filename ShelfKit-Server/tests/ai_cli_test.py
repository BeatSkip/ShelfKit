"""AI through Claude Code and Mistral Vibe, with fake programs: no network, no plan used.

    python tests/ai_cli_test.py
"""
import json
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path

if len(sys.argv) > 1 and sys.argv[1] == "--fake":         # ── the fake programs ──
    args, mode = sys.argv[3:], os.environ.get("FAKE_MODE", "")
    out = lambda m: print(json.dumps(m), flush=True)  # noqa: E731
    log = lambda m: open(os.environ["FAKE_LOG"], "a", encoding="utf-8").write(json.dumps(m) + "\n")  # noqa: E731
    env = {k: os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDECODE",
                                          "VIBE_ENABLED_TOOLS", "VIBE_MODEL", "MISTRAL_API_KEY")}
    if mode == "hang":
        import time
        time.sleep(60)
    if mode == "crash":
        sys.exit("something broke")
    if "agy" in sys.argv[2]:
        model, thought = "gemini-4-hydrogen", "high"
        options = lambda: [  # noqa: E731
            {"id": "model", "currentValue": model, "options": [
                {"value": "gemini-4-hydrogen"}, {"value": "gemini-4-neon"}, {"value": "gemini-4-carbon"}]},
            {"id": "thought_level", "currentValue": thought, "options": [
                {"value": "low"}, {"value": "medium"}, {"value": "high"}, {"value": "xhigh"}]},
        ]
        for line in sys.stdin:
            m = json.loads(line)
            if "method" not in m:
                continue
            log({"method": m["method"], "params": m["params"], "env": env, "args": args})
            reply = {}
            if m["method"] == "initialize":
                reply = {"protocolVersion": 1, "agentInfo": {"name": "antigravity", "version": "2.1.0"},
                         "agentCapabilities": {"sessionCapabilities": {"close": {}}}}
            elif m["method"] == "session/new":
                if mode == "signed out":
                    out({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32000, "message": "unauthenticated"}})
                    continue
                reply = {"sessionId": "agy1", "configOptions": options()}
            elif m["method"] == "session/set_config_option":
                if m["params"]["configId"] == "model":
                    model = m["params"]["value"]
                elif m["params"]["configId"] == "thought_level":
                    thought = m["params"]["value"]
                reply = {"configOptions": options()}
            elif m["method"] == "session/prompt":
                if mode == "tools":
                    out({"method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "title": "run_command"}}})
                out({"method": "session/update", "params": {"update": {
                    "sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "thinking..."}}}})
                for part in ('{"a":', ' 2}'):
                    out({"method": "session/update", "params": {"update": {
                        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part}}}})
                reply = {"stopReason": "end_turn", "usage": {"inputTokens": 9, "outputTokens": 4}}
            elif m["method"] == "session/close":
                reply = {}
            out({"jsonrpc": "2.0", "id": m["id"], "result": reply})
        sys.exit()
    if "vibe" not in sys.argv[2]:
        first = json.loads(sys.stdin.readline())
        if first["type"] == "control_request":
            out({"type": "control_response", "response": {"response": {"models": [
                {"value": "default", "resolvedModel": "claude-opus-5-6"},
                {"value": "opus", "resolvedModel": "claude-opus-5-6"}, {"value": "claude-haiku-5-5"}]}}})
            sys.exit()
        log({"args": args, "env": env, "message": first["message"], "folder": os.listdir("."),
             "system": Path("system.txt").read_text(encoding="utf-8")})
        tools = args[args.index("--tools") + 1]
        if mode != "no init":
            out({"type": "system", "subtype": "init", "tools": ["Bash"] if mode == "tools" else [tools] if tools else [],
                 "apiKeySource": "ANTHROPIC_API_KEY" if mode == "key" else "none",
                 "model": "other" if mode == "model" else args[args.index("--model") + 1]})
        if tools:
            out({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": tools, "input": {"query": "shelf labels"}}]}})
        error = {"401": 401, "429": 429}.get(mode)
        out({"type": "result", "is_error": bool(error), "api_error_status": error, "result": "limit reached" if error
             else '{"a": "é"}', "stop_reason": "refusal" if mode == "refusal" else "end_turn",
             "usage": {"input_tokens": 5, "output_tokens": 2, "cache_read_input_tokens": 0}})
        sys.exit()
    model = "small"
    option = lambda: [{"id": "model", "currentValue": model, "options": [{"value": "small"}, {"value": "large"}]}]  # noqa: E731
    for line in sys.stdin:
        m = json.loads(line)
        if "method" not in m:
            continue
        log({"method": m["method"], "params": m["params"], "env": env})
        reply = {}
        if m["method"] == "_auth/status":
            reply = {"authState": {"key": "os_keyring", "unknown": None}.get(mode, "cli_oidc")}
        elif m["method"] == "session/new":
            if mode == "signed out":
                out({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32000, "message": "no"}})
                continue
            reply = {"sessionId": "s1", "configOptions": option()}
        elif m["method"] == "session/set_config_option":
            model = m["params"]["value"]
            reply = {"configOptions": option()}
        elif m["method"] == "session/prompt":
            if mode == "tools":
                out({"method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "title": "bash"}}})
            for part in ('{"a":', ' 1}'):
                out({"method": "session/update", "params": {"update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part}}}})
            reply = {"stopReason": "end_turn", "usage": {"inputTokens": 7, "outputTokens": 3}}
        out({"jsonrpc": "2.0", "id": m["id"], "result": reply})
    sys.exit()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shelfkit import ai, store as store_mod  # noqa: E402
from shelfkit.ai import cli  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if not ok:
        FAILED.append(name)
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f"  <<< {detail}" if not ok and detail is not None else ""))


def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    log = tmp / "log.jsonl"
    os.environ.update(FAKE_LOG=str(log), ANTHROPIC_API_KEY="sk-no", MISTRAL_API_KEY="no", CLAUDECODE="1",
                      ANTHROPIC_BASE_URL="http://elsewhere", VIBE_MODEL="no")
    fake = types.SimpleNamespace(**vars(subprocess))
    fake.Popen = lambda argv, **kw: subprocess.Popen([sys.executable, __file__, "--fake", *argv], **kw)
    cli.subprocess = fake
    cli.program = lambda provider: {"claude-code": "claude", "vibe": "vibe-acp", "antigravity": "agy"}[provider]

    def calls() -> list[dict]:
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        log.unlink(missing_ok=True)
        return rows

    def error(mode: str, provider: str, **kw) -> str:
        os.environ["FAKE_MODE"] = mode
        try:
            ai.ask(s, "sys", [{"role": "user", "content": "hi"}], provider=provider, **kw)
            return ""
        except ai.AIError as exc:
            return str(exc)
        finally:
            os.environ["FAKE_MODE"] = ""
            calls()

    s = store_mod.Store(tmp / "t.db")
    check("an installed program is not used until it is chosen", ai.public(s)["default"] is None)
    r = ai.save(s, "claude-code", {"enabled": True})
    check("switched on, it is the one in use", r["default"] == "claude-code" and r["providers"][0]["enabled"]
          and r["providers"][0]["kind"] == "program", r["providers"][0])
    try:
        ai.save(s, "claude-code", {"api_key": "sk-x"})
        check("it takes no key", False)
    except ai.AIError:
        check("it takes no key", True)

    print("Claude Code")
    picture = {"type": "image", "media_type": "image/png", "data": "AAAA"}
    long = "rules é " * 9000
    r = ai.ask(s, long, [{"role": "user", "content": "first"}, {"role": "assistant", "content": "did it"},
                         {"role": "user", "content": [picture, {"type": "text", "text": "like this"}]}], json_mode=True)
    call = calls()[0]
    args, content = call["args"], call["message"]["content"]
    check("the answer, its model and usage", r["text"] == '{"a": "é"}' and r["model"] == "claude-opus-5-6"
          and r["usage"]["output"] == 2, r)
    check("a system prompt too long for a command line arrives", call["system"].startswith(long)
          and "one JSON object" in call["system"])
    check("no tools, settings or MCP servers", args[args.index("--tools") + 1] == ""
          and "--setting-sources=" in args and "--strict-mcp-config" in args, args)
    check("it runs in an empty folder", call["folder"] == ["system.txt"], call["folder"])
    check("keys and other backends are not passed on",
          not any(call["env"][k] for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDECODE")), call["env"])
    check("the conversation and the picture go along", [b["type"] for b in content] == ["text", "image", "text"]
          and "first" in content[0]["text"] and "did it" in content[0]["text"] and "like this" in content[2]["text"]
          and content[1]["source"]["data"] == "AAAA", content)
    ai.save(s, "claude-code", {"web_search": True})
    r = ai.ask(s, "sys", [{"role": "user", "content": "hi"}], web_search={"max": 3, "domains": ["a.nl"]})
    call = calls()[0]
    check("web search is the only tool it gets, and is reported", r["searches"] == ["shelf labels"]
          and call["args"][call["args"].index("--tools") + 1] == "WebSearch"
          and "3 times" in call["system"] and "a.nl" in call["system"], (r, call))
    check("a plain question stays plain", call["message"]["content"] == [{"type": "text", "text": "hi"}])
    for mode, words in (("tools", "tools it should not"), ("key", "API key"), ("model", "started other"),
                        ("no init", "not used"), ("401", "not signed in"), ("429", "limit reached"),
                        ("refusal", "declined"), ("crash", "something broke")):
        said = error(mode, "claude-code")
        check(f"stopped: {mode}", words in said, said)
    said = error("hang", "claude-code", timeout=1.0)
    check("a run that hangs is stopped", "too long" in said, said)
    import threading
    ev = threading.Event()
    threading.Timer(0.25, ev.set).start()
    os.environ["FAKE_MODE"] = "hang"
    try:
        ai.ask(s, "sys", [{"role": "user", "content": "hi"}], provider="claude-code", timeout=30.0, cancel=ev)
        check("cancel stops a running CLI process", False)
    except ai.AICancelled:
        check("cancel stops a running CLI process", True)
    finally:
        os.environ["FAKE_MODE"] = ""
        calls()
    seen_progress: list[str] = []
    ai.ask(s, "sys", [{"role": "user", "content": "hi"}], provider="claude-code", on_progress=seen_progress.append)
    calls()
    check("Claude Code reports live progress", any("Connected" in p for p in seen_progress), seen_progress)
    check("the models, by their full names", ai.models(s, "claude-code") == ["claude-opus-5-6", "claude-haiku-5-5"])

    print("Mistral Vibe")
    vibe_progress: list[str] = []
    r = ai.ask(s, "sys", [{"role": "user", "content": [picture, {"type": "text", "text": "hi"}]}],
               provider="vibe", on_progress=vibe_progress.append)
    check("Mistral Vibe reports live streaming progress",
          any("Receiving reply" in p for p in vibe_progress), vibe_progress)
    rows = calls()
    prompt = rows[-1]["params"]["prompt"]
    check("the answer, and the model Vibe itself is set to", r["text"] == '{"a": 1}' and r["model"] == "small", r)
    check("system prompt first, then picture and text", [p["type"] for p in prompt] == ["text", "image", "text"]
          and prompt[0]["text"] == "sys" and prompt[1]["mimeType"] == "image/png", prompt)
    check("its tools are off and no setting or other key is passed on", "no_tools" in rows[0]["env"]["VIBE_ENABLED_TOOLS"]
          and not rows[0]["env"]["VIBE_MODEL"] and not rows[0]["env"]["ANTHROPIC_API_KEY"], rows[0]["env"])
    check("only Mistral's own key is", rows[0]["env"]["MISTRAL_API_KEY"] == "no", rows[0]["env"])
    ai.save(s, "vibe", {"model": "large"})
    check("a chosen model is used", ai.ask(s, "s", [{"role": "user", "content": "x"}], provider="vibe")["model"] == "large")
    calls()
    for mode, words in (("signed out", "not signed in"), ("tools", "tool of its own"), ("crash", "something broke")):
        said = error(mode, "vibe")
        check(f"stopped: {mode}", words in said, said)
    os.environ["FAKE_MODE"] = "key"
    st = ai.sign_in_status(s, "vibe")
    vibe = lambda: ai.public(s)["providers"][1]  # noqa: E731
    check("a key stored in Vibe is fine, and said", st["signed_in"] and st["stored_key"] and "stored key" in st["text"]
          and vibe()["stored_key"], st)
    said = error("", "vibe")
    check("a real sign-in takes the note away", said == "" and not vibe()["stored_key"], said)
    said = error("key", "vibe")
    check("a request on a stored key works, and brings it back", said == "" and vibe()["stored_key"], said)
    check("not saying which sign-in it uses is no reason to stop", error("unknown", "vibe") == "")
    ai.save(s, "vibe", {"model": "huge"})
    said = error("", "vibe")
    check("a model it does not offer is refused", "small, large" in said, said)

    print("Google Antigravity")
    agy_progress: list[str] = []
    r = ai.ask(s, "sys", [{"role": "user", "content": [picture, {"type": "text", "text": "hi"}]}],
               provider="antigravity", on_progress=agy_progress.append)
    rows = calls()
    prompt_row = next(row for row in rows if row["method"] == "session/prompt")
    prompt = prompt_row["params"]["prompt"]
    check("Antigravity runs `agy acp` and returns answer, model and usage",
          rows[0]["args"] == ["acp"] and r["text"] == '{"a": 2}' and r["model"] == "gemini-4-hydrogen"
          and r["usage"]["output"] == 4, (r, rows[0]))
    check("Antigravity reports streaming thought and reply progress",
          any("Thinking" in p for p in agy_progress) and any("Receiving reply" in p for p in agy_progress),
          agy_progress)
    check("Antigravity sends system prompt, picture and text, with no secret keys",
          [p["type"] for p in prompt] == ["text", "image", "text"] and prompt[0]["text"].startswith("sys")
          and not rows[0]["env"]["ANTHROPIC_API_KEY"] and not rows[0]["env"]["MISTRAL_API_KEY"], rows[0])
    check("Antigravity closes its session when supported", any(row["method"] == "session/close" for row in rows))
    ai.save(s, "antigravity", {"model": "gemini-4-neon"})
    r = ai.ask(s, "s", [{"role": "user", "content": "x"}], provider="antigravity", effort="xhigh")
    rows = calls()
    check("Antigravity selects chosen model and thought_level effort",
          r["model"] == "gemini-4-neon"
          and any(row["method"] == "session/set_config_option" and row["params"]["configId"] == "thought_level"
                  and row["params"]["value"] == "xhigh" for row in rows), rows)
    check("Antigravity lists offered models",
          ai.models(s, "antigravity") == ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"])
    st = ai.sign_in_status(s, "antigravity")
    check("Antigravity sign-in status reports version", st["signed_in"] and "2.1.0" in st["text"], st)
    for mode, words in (("signed out", "not signed in"), ("tools", "tool of its own"), ("crash", "something broke")):
        said = error(mode, "antigravity")
        check(f"Antigravity stopped: {mode}", words in said, said)
    ai.save(s, "antigravity", {"model": "no-such-model"})
    said = error("", "antigravity")
    check("Antigravity refuses an unknown model", "gemini-4-neon" in said, said)
    ai.save(s, "antigravity", {"model": "gemini-4-neon"})

    test_choice(s, calls)
    cli.program = lambda provider: None
    check("not installed is said", "not installed" in ai.describe(s, "claude-code")["error"])
    s.close()


def test_choice(s, calls) -> None:
    """The model and effort picker in the AI chats."""
    os.environ["FAKE_MODE"] = ""
    s.set_setting(ai.EFFORT_KEY, None)
    s.set_setting("develop_config", {"effort": "low"})
    check("the effort set before the picker existed still counts", ai.effort(s) == "low")
    for p in ("claude-code", "vibe"):
        ai.save(s, p, {"enabled": True})
    ai.save(s, "vibe", {"model": "large"})
    got = ai.choices(s)
    check("only services that are ready are offered",
          [x["id"] for x in got["services"]] == ["claude-code", "vibe"], got)
    check("Antigravity efforts are reported per Gemini 4 model",
          ai.efforts_of("antigravity", "gemini-4-neon") == ["low", "medium", "high", "xhigh"]
          and ai.efforts_of("antigravity", "gemini-4-carbon") == ["low", "medium", "high"]
          and ai.efforts_of("antigravity", "default") == [])
    got = ai.choose(s, "claude-code", "claude-sonnet-5-6", "xhigh")
    now = got["current"]
    check("a pick is kept", (now["provider"], now["model"], now["effort"])
          == ("claude-code", "claude-sonnet-5-6", "xhigh") and ai.describe(s) == now, now)
    calls()
    ai.ask(s, "sys", [{"role": "user", "content": "x"}])
    args = calls()[0]["args"]
    check("and used for the next request", args[args.index("--model") + 1] == "claude-sonnet-5-6"
          and args[args.index("--effort") + 1] == "xhigh", args)
    ai.ask(s, "sys", [{"role": "user", "content": "x"}], provider="claude-code", model="claude-haiku-5-5", effort="low")
    args = calls()[0]["args"]
    check("a request keeps what it was started with", args[args.index("--model") + 1] == "claude-haiku-5-5"
          and args[args.index("--effort") + 1] == "low", args)
    got = ai.choose(s, effort="medium")
    check("the effort alone can change", got["current"]["model"] == "claude-sonnet-5-6"
          and got["current"]["effort"] == "medium", got["current"])
    from shelfkit.inkservices import devconfig
    check("Settings shows the same effort", devconfig.get(s)["effort"] == "medium")
    devconfig.update(s, {"effort": "max", "repair_rounds": 1})
    check("and can change it", ai.effort(s) == "max")
    ai.models(s, "claude-code")
    mine = ai.choices(s)["services"][0]
    check("a loaded list is remembered, with the chosen model in it", mine["loaded"]
          and [m["id"] for m in mine["models"]] == ["claude-opus-5-6", "claude-haiku-5-5", "claude-sonnet-5-6"], mine)
    got = ai.choose(s, "vibe", "small")
    check("a model without effort levels has none", got["current"]["effort"] is None
          and got["services"][1]["models"][0]["efforts"] == [], got["current"])
    check("OpenAI's reasoning models take three levels", ai.efforts_of("openai", "gpt-5") == ["low", "medium", "high"]
          and ai.efforts_of("openai", "gpt-4o") == [] and ai._effort_for("openai", "gpt-5", "max") == "high")
    for bad in ({"provider": "openai"}, {"effort": "huge"}, {"model": "x"}, {"provider": "vibe", "model": "a b"}):
        try:
            ai.choose(s, **bad)
            check(f"refused: {bad}", False)
        except ai.AIError:
            check(f"refused: {bad}", True)
    star = lambda p, m, on=True: [(f["provider"], f["model"]) for f in ai.set_favourite(s, p, m, on)["favourites"]]  # noqa: E731
    star("vibe", "small")
    check("favourites, in the order they were starred", star("claude-code", "claude-opus-5-6")
          == [("vibe", "small"), ("claude-code", "claude-opus-5-6")])
    ai.save(s, "vibe", {"enabled": False})
    check("one of a service that is off is hidden", len(ai.choices(s)["favourites"]) == 1)
    ai.save(s, "vibe", {"enabled": True, "model": "large"})
    got = ai.choices(s)
    check("and back when it is on, also when the list no longer has it", len(got["favourites"]) == 2
          and "small" in [m["id"] for m in got["services"][1]["models"]], got)
    check("the star comes off", star("vibe", "small", False) == [("claude-code", "claude-opus-5-6")])
    try:
        star("vibe", "nonsense")
        check("a model that is not offered cannot be starred", False)
    except ai.AIError:
        check("a model that is not offered cannot be starred", True)
    ai.save(s, "vibe", {"model": "small"})
    check("a refused pick changes nothing", ai.describe(s)["model"] == "small" and ai.effort(s) == "max")


main()
print(f"\nFAILED: {', '.join(FAILED)}" if FAILED else "\nall passed")
sys.exit(1 if FAILED else 0)
