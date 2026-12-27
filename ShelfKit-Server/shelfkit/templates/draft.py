"""The AI on the Templates screen: a request and the current draft in, a new draft out.

It answers with the whole layout and all variables. The server draws that with the
variables' defaults, and sends the renderer's problems back to the AI a couple of times
before the owner sees the result. Nothing is saved here: the page puts the draft in its
editor, and the owner saves it. A template is data, so there is no code to review.
"""

from __future__ import annotations

import json
import threading
import time
import uuid

from .. import ai, displays
from ..ai import refs
from ..inklayout import skill
from .service import TemplateError, check_variables

REPAIR_ROUNDS = 2
HISTORY_KEEP = 8            # messages of the conversation sent along
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()

RULES = """You design templates for e-ink shelf labels. A template is one InkLayout document \
plus variables. Each tag on the shelf shows the template with its own values.

Answer with one JSON object and nothing else (this replaces the answer format in the InkLayout reference):
{"name": "short template name",
 "layout": "<screen ...>...</screen>",
 "variables": [{"name": "price", "label": "Price", "type": "number", "default": 2.5, "options": []}],
 "summary": "one or two plain sentences: what it shows, or what you changed"}

Variables:
- Read one in the layout as {{ data.<name> }}. Every data.<name> you read needs a variable, and
  every variable must be used. Names: small letters, digits and _, starting with a letter.
- type is text, number, date (default "YYYY-MM-DD"), bool or choice (give "options"), or one of these:
  - list, for a menu, a timetable or an agenda: {"name": "menu", "type": "list", "columns": [{"name": "dish"},
    {"name": "price"}], "default": [{"dish": "Soup", "price": "4.50"}]}. Read it with <repeat each="data.menu" as="m">
    and {{ m.dish }}. It can be longer or shorter than your example, or empty.
  - calc, a sum of variables above it: {"name": "per_kilo", "type": "calc", "expr": "price / grams * 1000"}.
  - rule, words with a colour and icon that depend on a variable above it, so no conditions are needed in
    the layout: {"name": "state", "type": "rule", "of": "stock", "cases": [{"op": "<", "value": 5, "text":
    "Almost gone", "color": "red", "icon": "warning"}], "else": {"text": "In stock"}}. The first case that fits
    counts. op is < <= > >= = != contains empty; a date is compared as days from today (0 = today). color is
    black, red, yellow/red or white. Read data.state, data.state_color and data.state_icon (can be empty).
- Whatever differs between tags is a variable. Fixed words, such as a heading, stay in the layout.
- "default" is shown until somebody fills the variable in: give a realistic example value.
- A value can be empty or longer than your example, and must still look neat: give every text
  that shows a variable fit="shrink" or fit="wrap" with lines, leave some room around it, and
  hide optional parts with if="data.<name>".
- Only use the sharp text sizes and icon sizes from the reference, and one consistent margin.
- Only a list can be used in <repeat>. An <image> can only show a picture named under "pictures" below;
  without one, use <icon>. A web address can be a <qr>.
- A number can remember its last values, for a chart: give the variable "keep" (how many, 2 to 200) and
  "every" (minutes between them: 15, 30, 60, 120, 180, 360, 720 or 1440), and read them as
  data.<name>_history: <chart values="data.temp_history" labels="data.temp_times" h="60"/>. The chart moves on, and is sent
  again, every time that much time has passed, so choose "every" as large as the request allows.
- For a level, a percentage or progress use <bar> or <gauge>, and choose a style= that suits the subject.
- Prices: {{ data.price | fixed:2 }}. Dates: {{ data.day | date:"%d %b" }}.
- {{ data.day | relative }} gives "in 3 days" or "12 days ago". A label that uses this or now is redrawn once
  a day, so never show the time of now, and do not use tag.battery. tag.alias is fine.

The owner can give reference pictures and links. Take from them what the request is about: the
facts of a product, or the look of a label. Rebuild that look with InkLayout's own elements in
this display's size and colours; the owner adds a picture to a template by hand.

When you change an existing template, keep the names of variables that stay (tags have values
stored under them) and keep what the owner did not ask to change."""


def _check(service, answer: dict, display: str, body: dict) -> tuple[dict | None, list[str]]:
    """(draft, problems for the AI); no draft when the answer cannot be used at all."""
    draft = {"name": str(answer.get("name") or "").strip()[:60], "display": display,
             "layout": str(answer.get("layout") or "")}
    try:
        draft["variables"] = check_variables(answer.get("variables") or [])
        # the other sizes and the pictures are the owner's: they are there while it is checked
        _, problems = service.preview({**draft, **{k: body.get(k) for k in ("id", "layouts", "pictures")}})
    except TemplateError as exc:
        return None, [str(exc)]
    return draft, [f"{p['level']} at {p['at']}: {p['msg']}" for p in problems if p["level"] != "info"]


def _step(job: dict, title: str, detail: str = "", state: str = "done") -> dict:
    item = {"title": title, "detail": detail, "state": state}
    job["steps"].append(item)
    if state == "running":
        job["step"] = title
    return item


def _usage_detail(reply: dict) -> str:
    u = reply.get("usage") or {}
    parts = [str(reply.get("model") or "")]
    if reply.get("seconds") is not None:
        parts.append(f"{reply['seconds']} s")
    if u.get("output"):
        parts.append(f"{u['output']:,} tokens out")
    if u.get("cached"):
        parts.append(f"{u['cached']:,} cached")
    return " · ".join(p for p in parts if p)


def _add_usage(total: dict, usage: dict | None) -> None:
    if not usage:
        return
    for key in ("input", "output", "cached"):
        val = usage.get(key)
        if isinstance(val, int):
            total[key] = (total.get(key) or 0) + val


def start(service, store, body: dict) -> dict:
    prompt = str(body.get("prompt") or "").strip()[:4000]
    if not prompt:
        raise TemplateError("say what the label should show")
    display = service._display(body.get("display"))
    who = ai.describe(store)
    if who.get("error"):
        raise TemplateError(who["error"])
    try:
        images = refs.check_images(body.get("images"))
    except refs.RefError as exc:
        raise TemplateError(str(exc)) from None
    cancel = threading.Event()
    job = {
        "id": uuid.uuid4().hex[:12], "status": "running", "step": f"Asking {who['label']}",
        "steps": [], "started": time.time(), "finished": None, "who": who,
        "model": who.get("model"), "effort": who.get("effort"), "usage": {}, "repairs": 0,
        "draft": None, "summary": "", "error": None, "notes": [], "problems": [], "raw": "",
        "_cancel": cancel,
    }
    with _LOCK:
        _JOBS[job["id"]] = job
        for old in [k for k, v in _JOBS.items() if time.time() - v["started"] > 3600]:
            del _JOBS[old]
    # what was picked when the owner pressed Send: a later pick is for the next request
    pick = {k: who.get(k) for k in ("provider", "model", "effort")}
    threading.Thread(target=_run, args=(service, store, job, prompt, display, body, images, pick),
                     name=f"template-{job['id']}", daemon=True).start()
    return job


def stop(job_id: str) -> dict:
    """Stop a running AI request. Safe to call even if it already finished."""
    job = _JOBS.get(str(job_id or ""))
    if job is None:
        raise TemplateError("that request is gone: the server restarted")
    job["_cancel"].set()
    if job["status"] == "running":
        job["status"] = "stopped"
        job["finished"] = time.time()
        job["step"] = "Stopped"
        for s in job["steps"]:
            if s["state"] == "running":
                s["state"] = "stopped"
                s["detail"] = (s["detail"] + " · stopped") if s["detail"] else "stopped"
        _step(job, "Stopped by you", "", "stopped")
    return view(job["id"])


def _run(service, store, job: dict, prompt: str, display: str, body: dict,
         images: list[dict], pick: dict) -> None:
    cancel = job["_cancel"]
    try:
        panel = displays.preset(display)
        orientation = body.get("orientation")
        if orientation not in ("portrait", "landscape"):
            orientation = "landscape" if panel.width > panel.height else "portrait"
        system = (f"{RULES}\n\nThe label is {orientation}: write orientation=\"{orientation}\" on "
                  f"<screen>.\n\npictures: {', '.join(sorted(body.get('pictures') or [])[:20]) or 'none'}.\n\n"
                  + ("The template also has a layout for other display sizes, which read the same variables: keep "
                     "every variable.\n\n" if body.get("layouts") else "")
                  + f"=== InkLayout reference ===\n"
                  + skill.skill_markdown(display, orientation))
        history = [{"role": m["role"], "content": str(m.get("content") or "")[:4000]}
                   for m in (body.get("history") or []) if isinstance(m, dict)
                   and m.get("role") in ("user", "assistant") and m.get("content")][-HISTORY_KEEP:]
        while history and history[0]["role"] != "user":
            history.pop(0)
        current = {k: body.get(k) for k in ("name", "layout", "variables")}
        has_layout = bool(str(current["layout"] or "").strip())
        ctx_parts = [f"{display} ({orientation})"]
        if has_layout:
            n_vars = len(current.get("variables") or [])
            n_lines = len(str(current["layout"]).splitlines())
            ctx_parts.append(f"current draft ({n_vars} var{'s' if n_vars != 1 else ''}, {n_lines} lines)")
        else:
            ctx_parts.append("starting from scratch")
        if images:
            ctx_parts.append(f"{len(images)} reference picture{'s' if len(images) != 1 else ''}")
        _step(job, "Prepared context", " · ".join(ctx_parts))

        ask = prompt
        if has_layout:
            ask = (f"=== the template now ===\n{json.dumps(current, indent=1)[:40000]}\n\n"
                   f"=== the owner asks ===\n{prompt}")
        urls = refs.links_of(prompt, [m["content"] for m in history if m["role"] == "user"])
        link_step = None
        if urls:
            link_step = _step(job, f"Reading {len(urls)} link" + ("s" if len(urls) > 1 else ""),
                              ", ".join(urls)[:200], "running")
        material, pictures, pages = refs.read(urls, images)
        job["notes"] = [f"{p['url']}: {p['error']}" for p in pages if p["error"]]
        if link_step is not None:
            bad = [f"{p['url']}: {p['error']}" for p in pages if p["error"]]
            link_step.update(state="error" if bad else "done",
                             detail="; ".join(bad or [p["title"] or p["url"] for p in pages])[:400])
        if cancel.is_set():
            raise ai.AICancelled("Stopped")
        if material:
            ask = f"{material}\n\n{ask}"
        messages = history + [{"role": "user", "content": refs.content(ask, pictures)}]

        model_desc = " · ".join(p for p in (pick.get("model"), pick.get("effort")) if p)
        problems: list[str] = []
        for attempt in range(REPAIR_ROUNDS + 1):
            if cancel.is_set():
                raise ai.AICancelled("Stopped")
            title = (f"Asking {job['who']['label']}" if attempt == 0
                     else f"Asking {job['who']['label']} (repair {attempt}/{REPAIR_ROUNDS})")
            ask_step = _step(job, title, model_desc, "running")

            def on_progress(note: str, step=ask_step) -> None:
                if step["state"] == "running":
                    step["detail"] = f"{model_desc} · {note}" if model_desc else note

            reply = ai.ask(store, system, messages, json_mode=True, cancel=cancel,
                           on_progress=on_progress, **pick)
            if cancel.is_set():
                raise ai.AICancelled("Stopped")
            job["raw"] = str(reply.get("text") or "")[:40000]
            if reply.get("model"):
                job["model"] = reply["model"]
            _add_usage(job["usage"], reply.get("usage"))
            ask_step.update(state="done", detail=_usage_detail(reply) or model_desc)
            found_searches = reply.get("searches") or []
            if found_searches:
                _step(job, f"Searched the web ({len(found_searches)})",
                      "; ".join(f"\u201c{q}\u201d" for q in found_searches)[:400])

            answer = ai.parse_json(reply["text"])
            draft, problems = _check(service, answer, display, body)
            if draft:
                job["draft"] = draft
                job["summary"] = str(answer.get("summary") or "")[:500]
                job["problems"] = list(problems)
            if not problems:
                _step(job, "Checked layout",
                      f"{len(draft['variables'])} variable{'s' if len(draft['variables']) != 1 else ''}, no problems")
                break
            _step(job, f"Checked layout ({len(problems)} issue{'s' if len(problems) != 1 else ''})",
                  "; ".join(problems[:4])[:400], "error" if draft is None else "done")
            if attempt < REPAIR_ROUNDS:
                job["repairs"] = attempt + 1
                job["step"] = f"Fixing what did not fit ({attempt + 1}/{REPAIR_ROUNDS})"
                messages = messages + [
                    {"role": "assistant", "content": reply["text"][:40000]},
                    {"role": "user", "content": "The renderer reports:\n- " + "\n- ".join(problems[:12])
                     + "\nAnswer again with the same JSON, complete and corrected."}]
        if cancel.is_set():
            raise ai.AICancelled("Stopped")
        if job["draft"] is None:
            raise TemplateError(f"the AI's template could not be used: {problems[0]}")
        job["status"] = "done"
        job["step"] = "Done"
    except ai.AICancelled:
        if job["status"] != "stopped":
            job["status"] = "stopped"
            job["step"] = "Stopped"
            for s in job["steps"]:
                if s["state"] == "running":
                    s["state"] = "stopped"
            _step(job, "Stopped by you", "", "stopped")
    except (ai.AIError, TemplateError) as exc:
        if cancel.is_set() or job["status"] == "stopped":
            job["status"] = "stopped"
        else:
            job.update(status="error", error=str(exc), step="Stopped")
            for s in job["steps"]:
                if s["state"] == "running":
                    s["state"] = "error"
            _step(job, "Failed", str(exc)[:400], "error")
    except Exception as exc:  # noqa: BLE001 - never leave a job spinning
        if cancel.is_set() or job["status"] == "stopped":
            job["status"] = "stopped"
        else:
            msg = f"{type(exc).__name__}: {exc}"
            job.update(status="error", error=msg, step="Stopped")
            for s in job["steps"]:
                if s["state"] == "running":
                    s["state"] = "error"
            _step(job, "Failed", msg[:400], "error")
    finally:
        if job["finished"] is None:
            job["finished"] = time.time()


def view(job_id: str) -> dict:
    job = _JOBS.get(job_id)
    if job is None:
        raise TemplateError("that request is gone: the server restarted")
    end = job["finished"] if job["finished"] is not None else time.time()
    out = {k: v for k, v in job.items() if not k.startswith("_")}
    out["steps"] = [dict(s) for s in job["steps"]]
    out["seconds"] = round(end - job["started"], 1)
    return out
