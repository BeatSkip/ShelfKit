"""HTTP routes for templates (admin side).

    GET  /api/templates                   {templates, tags: {hex: {template, values, stale}}, displays,
                                           apps: {hex: app id}, ai, links: {hex: {field: link}}}
    GET  /api/templates/ai?job=           an AI request: {status, step, steps, draft, summary, raw,
                                           model, effort, usage, repairs, problems, seconds, error}
    POST /api/templates/ai/stop {job}     stop a running AI request
    GET  /api/templates/picture?id=&name=   one of a template's pictures, as PNG
    POST /api/templates/render  {display, layout, variables, layouts?, pictures?, id?, values?, tag?}
                                          -> {ok, png (base64), size, diagnostics}; saves nothing
    POST /api/templates/save    {id?, rev?, name, display, layout, variables, layouts? {display: layout},
                                 pictures? {name.png: base64, or true to keep it}}   sends nothing
    POST /api/templates/schedule {tags, steps: [{days: [0 = Monday], at: "07:00", show: template id or
                                 "app:<id>"}]}   no steps: no schedule
    POST /api/templates/delete  {id}      its tags keep their picture
    POST /api/templates/apply   {tags, id, values?, source?}   show it on these tags
    POST /api/templates/values  {tags, values, source?}        set variables on tags that show a
                                          template; null = back to the default. For integrations
    POST /api/templates/update  {id}      redraw the tags that are behind the saved version
    POST /api/templates/release {tag}     no template owns this tag any more
    POST /api/templates/ai      {prompt, display, orientation?, name?, layout?, variables?, history?,
                                 images? [base64 or data URL]}  links in the prompt are read
                                          -> {job}

apply, values and update answer {ok, results: {hex: {ok, pushed} or {ok: false, error}}}: `ok`
is false when any tag failed, and `pushed` is false when the tag already has that picture.
"""

from __future__ import annotations

import base64
import io
from http import HTTPStatus

from .. import ai
from ..inklayout import icons
from .service import TemplateError

_HEX = set("0123456789ABCDEF")


def _tag(value) -> str:
    tag = str(value or "").strip().upper()
    if not tag or len(tag) > 4 or not set(tag) <= _HEX:
        raise TemplateError("a tag is a hex id such as 0101")
    return tag.zfill(4)


def _tags(body: dict) -> list[str]:
    raw = body.get("tags")
    if not isinstance(raw, list) or not raw:
        raise TemplateError("tags is a list of tag ids")
    return list(dict.fromkeys(_tag(t) for t in raw))


def _values(body: dict) -> dict:
    values = body.get("values")
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise TemplateError("values is an object of variable: value")
    return values


def _source(body: dict) -> str:
    return str(body.get("source") or "").strip()[:40] or "manual"


def _results(results: dict) -> dict:
    return {"ok": all(r["ok"] for r in results.values()), "results": results}


def _service(handler):
    service = getattr(handler.app, "templates", None)
    if service is None:
        handler._error("Templates are off (the server runs without a store)",
                       HTTPStatus.SERVICE_UNAVAILABLE)
    return service


def _ours(path: str) -> bool:
    return path == "/api/templates" or path.startswith("/api/templates/")


def handle_get(handler, path: str, query: dict) -> bool:
    if not _ours(path):
        return False
    service = _service(handler)
    if service is None:
        return True
    try:
        if path == "/api/templates":
            home = getattr(handler.app, "integrations", None)
            handler._json({**service.listing(), "icons": icons.names(), "ai": ai.describe(handler.app.store),
                           "links": home.links_view() if home else {}})
        elif path == "/api/templates/ai":
            from . import draft
            handler._json(draft.view((query.get("job") or [""])[0]))
        elif path == "/api/templates/picture":
            handler._send(HTTPStatus.OK, service.picture((query.get("id") or [""])[0], (query.get("name") or [""])[0]), "image/png")
        else:
            handler._error(f"no such path {path}", HTTPStatus.NOT_FOUND)
    except TemplateError as exc:
        handler._error(str(exc))
    return True


def _render(service, body: dict) -> dict:
    tag = _tag(body["tag"]) if body.get("tag") else None
    result, problems = service.preview(body, _values(body), tag)
    buf = io.BytesIO()
    result.image.save(buf, format="PNG")
    return {"ok": not any(p["level"] == "error" for p in problems),
            "png": base64.b64encode(buf.getvalue()).decode("ascii"),
            "size": list(result.image.size), "diagnostics": problems}


def handle_post(handler, path: str, body: dict) -> bool:
    if not _ours(path):
        return False
    service = _service(handler)
    if service is None:
        return True
    try:
        if path == "/api/templates/render":
            out = _render(service, body)
        elif path == "/api/templates/save":
            saved = service.save(body)
            out = {"ok": True, "template": {**saved, "pictures": sorted(saved["pictures"])}}
        elif path == "/api/templates/delete":
            out = {"ok": True, "released": service.delete(body.get("id"))}
        elif path == "/api/templates/apply":
            out = _results(service.apply(_tags(body), body.get("id"), _values(body),
                                         _source(body)))
        elif path == "/api/templates/values":
            out = _results(service.set_values(_tags(body), _values(body), _source(body)))
        elif path == "/api/templates/update":
            out = _results(service.update(body.get("id")))
        elif path == "/api/templates/schedule":
            out = _results(service.set_schedule(_tags(body), body.get("steps")))
        elif path == "/api/templates/release":
            service.release(_tag(body.get("tag")))
            out = {"ok": True}
        elif path == "/api/templates/ai":
            from . import draft
            out = {"job": draft.start(service, handler.app.store, body)["id"]}
        elif path == "/api/templates/ai/stop":
            from . import draft
            out = draft.stop(body.get("job"))
        else:
            handler._error(f"no such path {path}", HTTPStatus.NOT_FOUND)
            return True
        handler._json(out)
    except TemplateError as exc:
        handler._error(str(exc))
    return True
