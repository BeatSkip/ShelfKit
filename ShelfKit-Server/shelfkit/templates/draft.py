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
- type is text, number, date (default "YYYY-MM-DD"), bool or choice (give "options").
- Whatever differs between tags is a variable. Fixed words, such as a heading, stay in the layout.
- "default" is shown until somebody fills the variable in: give a realistic example value.
- A value can be empty or longer than your example, and must still look neat: give every text
  that shows a variable fit="shrink" or fit="wrap" with lines, leave some room around it, and
  hide optional parts with if="data.<name>".
- Only use the sharp text sizes and icon sizes from the reference, and one consistent margin.
- Values are single: there are no lists, so no <repeat> or <chart> over data. There are no
  picture files, so no <image>; use <icon>.
- Prices: {{ data.price | fixed:2 }}. Dates: {{ data.day | date:"%d %b" }}.
- Do not use now or tag.battery: a label is only redrawn when a value changes. tag.alias is fine.

The owner can give reference pictures and links. Take from them what the request is about: the
facts of a product, or the look of a label. Rebuild that look with InkLayout's own elements in
this display's size and colours; a picture itself cannot be put in a template.

When you change an existing template, keep the names of variables that stay (tags have values
stored under them) and keep what the owner did not ask to change."""


def _check(service, answer: dict, display: str) -> tuple[dict | None, list[str]]:
    """(draft, problems for the AI); no draft when the answer cannot be used at all."""
    draft = {"name": str(answer.get("name") or "").strip()[:60], "display": display,
             "layout": str(answer.get("layout") or "")}
    try:
        draft["variables"] = check_variables(answer.get("variables") or [])
        _, problems = service.preview(draft)
    except TemplateError as exc:
        return None, [str(exc)]
    return draft, [f"{p['level']} at {p['at']}: {p['msg']}" for p in problems if p["level"] != "info"]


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
    job = {"id": uuid.uuid4().hex[:12], "status": "running", "step": f"Asking {who['label']}",
           "started": time.time(), "draft": None, "summary": "", "error": None, "notes": []}
    with _LOCK:
        _JOBS[job["id"]] = job
        for old in [k for k, v in _JOBS.items() if time.time() - v["started"] > 3600]:
            del _JOBS[old]
    # what was picked when the owner pressed Send: a later pick is for the next request
    pick = {k: who.get(k) for k in ("provider", "model", "effort")}
    threading.Thread(target=_run, args=(service, store, job, prompt, display, body, images, pick),
                     name=f"template-{job['id']}", daemon=True).start()
    return job


def _run(service, store, job: dict, prompt: str, display: str, body: dict,
         images: list[dict], pick: dict) -> None:
    try:
        panel = displays.preset(display)
        orientation = body.get("orientation")
        if orientation not in ("portrait", "landscape"):
            orientation = "landscape" if panel.width > panel.height else "portrait"
        system = (f"{RULES}\n\nThe label is {orientation}: write orientation=\"{orientation}\" on "
                  f"<screen>.\n\n=== InkLayout reference ===\n"
                  + skill.skill_markdown(display, orientation))
        history = [{"role": m["role"], "content": str(m.get("content") or "")[:4000]}
                   for m in (body.get("history") or []) if isinstance(m, dict)
                   and m.get("role") in ("user", "assistant") and m.get("content")][-HISTORY_KEEP:]
        while history and history[0]["role"] != "user":
            history.pop(0)
        current = {k: body.get(k) for k in ("name", "layout", "variables")}
        ask = prompt
        if str(current["layout"] or "").strip():
            ask = (f"=== the template now ===\n{json.dumps(current, indent=1)[:40000]}\n\n"
                   f"=== the owner asks ===\n{prompt}")
        asked = job["step"]
        urls = refs.links_of(prompt, [m["content"] for m in history if m["role"] == "user"])
        if urls:
            job["step"] = "Reading the link" + ("s" if len(urls) > 1 else "")
        material, pictures, pages = refs.read(urls, images)
        job["notes"] = [f"{p['url']}: {p['error']}" for p in pages if p["error"]]
        job["step"] = asked
        if material:
            ask = f"{material}\n\n{ask}"
        messages = history + [{"role": "user", "content": refs.content(ask, pictures)}]
        for attempt in range(REPAIR_ROUNDS + 1):
            reply = ai.ask(store, system, messages, json_mode=True, **pick)
            draft, problems = _check(service, answer := ai.parse_json(reply["text"]), display)
            if draft:
                job["draft"] = draft
                job["summary"] = str(answer.get("summary") or "")[:500]
            if not problems:
                break
            if attempt < REPAIR_ROUNDS:
                job["step"] = "Fixing what did not fit"
                messages = messages + [
                    {"role": "assistant", "content": reply["text"][:40000]},
                    {"role": "user", "content": "The renderer reports:\n- " + "\n- ".join(problems[:12])
                     + "\nAnswer again with the same JSON, complete and corrected."}]
        if job["draft"] is None:
            raise TemplateError(f"the AI's template could not be used: {problems[0]}")
        job["status"] = "done"
    except (ai.AIError, TemplateError) as exc:
        job.update(status="error", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - never leave a job spinning
        job.update(status="error", error=f"{type(exc).__name__}: {exc}")


def view(job_id: str) -> dict:
    job = _JOBS.get(job_id)
    if job is None:
        raise TemplateError("that request is gone: the server restarted")
    return {**job, "seconds": round(time.time() - job["started"])}
