"""HTTP routes for Settings > Smart home and the Link button (admin side).

    GET  /api/integrations                {mqtt, ha, interval_min, apps, templates, links}
    GET  /api/integrations/entities?q=    search Home Assistant: [{entity, title, state, unit, attributes}]
    POST /api/integrations/mqtt           {enabled?, host?, port?, tls?, username?, password?, prefix?,
                                           discovery_prefix?}
    POST /api/integrations/mqtt/test      the same fields; signs in once, saves nothing
    POST /api/integrations/mqtt/remove    take every tag out of the smart home, and switch MQTT off
    POST /api/integrations/ha             {url?, token?}
    POST /api/integrations/ha/test        the same fields; saves nothing
    POST /api/integrations/options        {interval_min?, share_apps?, hide_templates?}
    POST /api/integrations/look           {template, name, entity, attribute?, round?, unit?}
                                          -> {value, title}: what that link would show now
    POST /api/integrations/link           {tags, name, entity, attribute?, round?, unit?, urgent?}
                                          Without `kind` it is Home Assistant. Others, also for look:
                                          {kind: "mqtt", topic, path?} or
                                          {kind: "url", url, token?, path?, every_min?}
    POST /api/integrations/explore        {kind, topic | url, token?} -> {choices: [{path, label, value}], silent}
    POST /api/integrations/unlink         {tags, name}
    POST /api/integrations/hooks/out      {name, url, events, tags?} -> the view + new: {id, secret}
    POST /api/integrations/hooks/in       {name, tags?} -> the view + new: {id, path}
    POST /api/integrations/hooks/test     {id} -> {ok, text}
    POST /api/integrations/hooks/remove   {id}
    POST /hook/<token>                    {tags, values?, urgent?, refresh?}: set fields from outside

The password and the tokens go in and never come out; a webhook's secret or path is given once.
"""

from __future__ import annotations

from http import HTTPStatus

from ..templates.service import TemplateError
from ..templates.web import _tags
from .service import IntegrationError

ROOT = "/api/integrations"
HOOK = "/hook/"
HOOK_MAX = 64 * 1024        # /hook/ may be reachable from outside


def _service(handler):
    service = getattr(handler.app, "integrations", None)
    if service is None:
        handler._error("the smart home connection needs the server's database",
                       HTTPStatus.SERVICE_UNAVAILABLE)
    return service


def handle_get(handler, path: str, query: dict) -> bool:
    if path not in (ROOT, f"{ROOT}/entities"):
        return False
    service = _service(handler)
    if service is None:
        return True
    try:
        if path == ROOT:
            handler._json(service.view())
        else:
            handler._json({"entities": service.entities((query.get("q") or [""])[0])})
    except IntegrationError as exc:
        handler._error(str(exc))
    return True


def handle_hook(handler, path: str) -> bool:
    """/hook/<token>. Before the body is read: this path may be open to the internet."""
    if not path.startswith(HOOK):
        return False
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if not 0 <= length <= HOOK_MAX:
        handler.close_connection = True
        handler._error("too much", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return True
    body = handler._body()
    service = getattr(handler.app, "integrations", None)
    try:
        result = service.hook(path[len(HOOK):], body) if service else None
    except (IntegrationError, TemplateError) as exc:
        handler._error(str(exc))
        return True
    if result is None:
        handler._error("no such webhook", HTTPStatus.NOT_FOUND)
    else:
        handler._json(result, HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST)
    return True


def handle_post(handler, path: str, body: dict) -> bool:
    if not path.startswith(ROOT + "/"):
        return False
    service = _service(handler)
    if service is None:
        return True
    what = path[len(ROOT) + 1:]
    try:
        if what == "mqtt":
            service.save_mqtt(body)
        elif what == "mqtt/test":
            why = service.test_mqtt(body)
            return handler._json({"ok": why is None, "text": why or "The broker answers and lets ShelfKit in."}) or True
        elif what == "mqtt/remove":
            service.remove_devices()
        elif what == "ha":
            service.save_ha(body)
        elif what == "ha/test":
            count = service.test_ha(body)
            return handler._json({"ok": True, "text": f"Connected: {count} entities to choose from."}) or True
        elif what == "options":
            service.save_options(body)
        elif what == "look":
            return handler._json(service.look(body)) or True
        elif what == "explore":
            return handler._json(service.explore(body)) or True
        elif what in ("hooks/out", "hooks/in"):
            new = service.add_hook_out(body) if what == "hooks/out" else service.add_hook_in(body)
            return handler._json({**service.view(), "new": new}) or True
        elif what == "hooks/test":
            why = service.test_hook(str(body.get("id") or ""))
            return handler._json({"ok": why is None, "text": why or "Delivered."}) or True
        elif what == "hooks/remove":
            service.remove_hook(str(body.get("id") or ""))
        elif what == "link":
            service.add_link(_tags(body), body)
        elif what == "unlink":
            service.remove_link(_tags(body), str(body.get("name") or ""))
        else:
            handler._error(f"no such path {path}", HTTPStatus.NOT_FOUND)
            return True
        handler._json(service.view())
    except (IntegrationError, TemplateError) as exc:
        handler._error(str(exc))
    return True
