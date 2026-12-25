"""Settings › AI services, over HTTP.

    GET  /api/ai/choices                the picker in the AI chats: {current: {provider, label, model,
                                        effort} or {error}, services: [{id, label, loaded,
                                        models: [{id, efforts}]}], favourites: [{provider, model}]}
    POST /api/ai/choose   {provider?, model?, effort?}     use these from now on, in both chats
    POST /api/ai/favourite {provider, model, on}            star a model in the picker, or not
    GET  /api/ai                        the providers: key set?, last 4, model, enabled, default
    POST /api/ai/account  {provider, api_key?, model?, base_url?, enabled?, web_search?}
    POST /api/ai/check    {provider}    a tiny request, to prove the key works
    POST /api/ai/models   {provider}    the provider's model list
    POST /api/ai/status   {provider}    Claude Code, Mistral Vibe: installed, signed in?
    POST /api/ai/signin   {provider}    open that program's own sign-in on this computer
    POST /api/ai/token    {name, value?, note?, remove?}   an API token apps read with
                                        tag.token(name); comes back as "…abcd" too

A key goes in and never comes out: GET returns only "…abcd".
"""

from __future__ import annotations

from http import HTTPStatus

from . import (AIError, check, choices, choose, describe, models, public, save, save_token,
               set_favourite, sign_in, sign_in_status)


def _store(handler):
    store = getattr(handler.app, "store", None)
    if store is None:
        handler._error("AI services need the server's database (the server was started with --no-store)",
                       HTTPStatus.SERVICE_UNAVAILABLE)
    return store


def _view(store, accounts: dict) -> dict:
    """Settings' own view, plus what the AI chats use now."""
    return {**accounts, "current": describe(store)}


def handle_get(handler, path: str, query: dict) -> bool:
    if path not in ("/api/ai", "/api/ai/choices"):
        return False
    store = _store(handler)
    if store is not None:
        handler._json(choices(store) if path == "/api/ai/choices" else _view(store, public(store)))
    return True


def handle_post(handler, path: str, body: dict) -> bool:
    if not path.startswith("/api/ai/"):
        return False
    store = _store(handler)
    if store is None:
        return True
    provider = str(body.get("provider") or "")
    try:
        if path == "/api/ai/account":
            changes = {k: body[k] for k in ("api_key", "model", "base_url", "enabled", "web_search")
                       if k in body}
            handler._json(_view(store, save(store, provider, changes)))
        elif path == "/api/ai/favourite":
            handler._json(set_favourite(store, provider, str(body.get("model") or ""), bool(body.get("on"))))
        elif path == "/api/ai/choose":
            handler._json(choose(store, provider or None, body.get("model") or None, body.get("effort")))
        elif path == "/api/ai/check":
            handler._json({**check(store, provider), **_view(store, public(store))})
        elif path == "/api/ai/status":
            handler._json(sign_in_status(store, provider))
        elif path == "/api/ai/signin":
            handler._json(sign_in(store, provider))
        elif path == "/api/ai/token":
            handler._json({"tokens": save_token(store, body.get("name"), body.get("value"),
                                                body.get("note"), bool(body.get("remove")))})
        elif path == "/api/ai/models":
            handler._json({"models": models(store, provider)})
        else:
            handler._error(f"no such path {path}", HTTPStatus.NOT_FOUND)
    except AIError as exc:
        handler._error(str(exc))
    return True
