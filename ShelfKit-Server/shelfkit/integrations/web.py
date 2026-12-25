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
    POST /api/integrations/unlink         {tags, name}

The password and the token go in and never come out.
"""

from __future__ import annotations

from http import HTTPStatus

from ..templates.service import TemplateError
from ..templates.web import _tags
from .service import IntegrationError

ROOT = "/api/integrations"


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
