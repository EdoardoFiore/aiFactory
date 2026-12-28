"""The factory's own GitHub App, in place of a personal access token.

1. «Collega GitHub» in the panel posts an app manifest to GitHub (on the user's account, or on an organization):
   the user confirms there, GitHub sends back a one-time code (`/api/github/app/callback`), and the factory turns
   it into the app's credentials (id, client id and secret, private key).
2. The browser goes on to install the app (all repositories, or the chosen ones). The app asks for the user's
   authorization on install, so GitHub returns a second code: it becomes a user access token (8 hours) with a
   refresh token (6 months), renewed by the server before it expires.

The token acts for the user, through the app: only on the repositories the app is installed on, with the app's
permissions. Everything lives in DATA_DIR/github_app.json (0600) and never reaches the browser, the models, the logs
or a URL. A personal token (GITHUB_TOKEN) still works when no app is connected.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from typing import Any

import httpx

from .config import DATA_DIR, save_text_atomic

WEB = "https://github.com"
API = "https://api.github.com"
MARGIN_S = 600          # renew this long before the token expires
STATE_TTL_S = 1800      # a connection started more than this ago is no longer accepted
PERMISSIONS = {         # what the factory does: clone and push, pull requests, issues, CI, create repositories
    "contents": "write", "pull_requests": "write", "issues": "write", "metadata": "read", "workflows": "write",
    "actions": "read", "checks": "read", "statuses": "read", "administration": "write",
}


def _path():
    return DATA_DIR / "github_app.json"


def _load() -> dict[str, Any]:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d: dict[str, Any]) -> None:
    save_text_atomic(_path(), json.dumps(d, indent=1))
    os.chmod(_path(), 0o600)


def status() -> dict[str, Any]:
    """What the panel may see: never a secret."""
    d = _load()
    app = d.get("app") or {}
    tok = d.get("token") or {}
    if not app:
        return {"connected": False, "app": None, "pending": bool(d.get("pending"))}
    ok = bool(tok.get("access")) and float(tok.get("expires") or 0) > time.time()
    return {"connected": ok, "app": {"slug": app.get("slug"), "name": app.get("name"), "owner": app.get("owner"),
                                     "html_url": app.get("html_url")},
            "user": tok.get("login"), "expires": tok.get("expires"), "refresh_expires": tok.get("refresh_expires"),
            "error": d.get("error"), "install_url": f"{WEB}/apps/{app.get('slug')}/installations/new",
            "needs_login": not ok}


def current_token() -> str:
    """The user access token while it is valid (the server renews it ahead of time)."""
    tok = _load().get("token") or {}
    if tok.get("access") and float(tok.get("expires") or 0) > time.time() + 60:
        return str(tok["access"])
    return ""


# -- 1. create the app from a manifest ------------------------------------------------------------------------
def manifest_start(base_url: str, org: str = "") -> dict[str, Any]:
    """The form the browser posts to GitHub: the manifest and a one-time state."""
    import re
    org = org.strip()
    if org and not re.fullmatch(r"[A-Za-z0-9-]{1,39}", org):
        raise ValueError("nome dell'organizzazione non valido")
    base = base_url.rstrip("/")
    cb = f"{base}/api/github/app/callback"
    state = secrets.token_urlsafe(24)
    d = _load()
    d["pending"] = {"state": state, "at": time.time(), "step": "create", "org": org}
    _save(d)
    manifest = {
        "name": f"aiFactory {secrets.token_hex(3)}", "url": base, "redirect_url": cb, "callback_urls": [cb],
        "request_oauth_on_install": True, "public": False, "default_permissions": PERMISSIONS, "default_events": [],
        "description": "aiFactory: clone, push, pull request, issue e CI per i tuoi progetti.",
    }
    target = f"{WEB}/organizations/{org}/settings/apps/new" if org else f"{WEB}/settings/apps/new"
    return {"action": f"{target}?state={state}", "manifest": json.dumps(manifest)}


def _check_state(state: str, step: str | None = None) -> dict[str, Any]:
    d = _load()
    p = d.get("pending") or {}
    if not p or time.time() - float(p.get("at") or 0) > STATE_TTL_S:
        raise ValueError("collegamento scaduto o non avviato dal pannello: ricomincia da «Collega GitHub»")
    # GitHub always returns the state of the manifest step; after an install it may not pass one on. A code
    # without state is then accepted only inside a connection started here moments ago, for this private app
    # (which only its owner can install and authorize)
    if (state or p.get("step") == "create") and not secrets.compare_digest(str(state), str(p.get("state") or "")):
        raise ValueError("risposta di GitHub non attesa (state diverso): ricomincia da «Collega GitHub»")
    if step and p.get("step") != step:
        raise ValueError("passo del collegamento inatteso: ricomincia da «Collega GitHub»")
    return d


async def _post(url: str, data: dict[str, Any] | None = None, client: Any = None) -> dict[str, Any]:
    own = client is None
    client = client or httpx.AsyncClient(timeout=30)
    try:
        r = await client.post(url, json=data or {}, headers={"Accept": "application/json", "User-Agent": "aiFactory"})
    finally:
        if own:
            await client.aclose()
    if r.status_code >= 400:
        raise RuntimeError(f"GitHub ha risposto {r.status_code}: {r.text[:200]}")
    j = r.json()
    if isinstance(j, dict) and j.get("error"):
        raise RuntimeError(f"GitHub: {j.get('error_description') or j['error']}")
    return j


async def finish_create(code: str, state: str, client: Any = None) -> str:
    """The manifest code → the app's credentials; returns the URL that installs the app."""
    d = _check_state(state, "create")
    j = await _post(f"{API}/app-manifests/{code}/conversions", client=client)
    d["app"] = {"id": j["id"], "slug": j["slug"], "name": j.get("name"), "client_id": j["client_id"],
                "client_secret": j["client_secret"], "pem": j["pem"], "html_url": j.get("html_url"),
                "owner": (j.get("owner") or {}).get("login"), "created": time.time()}
    d["pending"] = {"state": secrets.token_urlsafe(24), "at": time.time(), "step": "install"}
    d.pop("error", None)
    _save(d)
    return f"{WEB}/apps/{j['slug']}/installations/new?state={d['pending']['state']}"


def login_url(base_url: str) -> str:
    """Authorize again (a refresh token that expired, or the app installed before the authorization)."""
    d = _load()
    app = d.get("app") or {}
    if not app:
        raise ValueError("nessuna app collegata")
    state = secrets.token_urlsafe(24)
    d["pending"] = {"state": state, "at": time.time(), "step": "install"}
    _save(d)
    cb = f"{base_url.rstrip('/')}/api/github/app/callback"
    return f"{WEB}/login/oauth/authorize?client_id={app['client_id']}&redirect_uri={cb}&state={state}"


# -- 2. the user access token ---------------------------------------------------------------------------------
def _store_token(d: dict[str, Any], j: dict[str, Any]) -> None:
    now = time.time()
    tok = d.get("token") or {}
    tok.update(access=j["access_token"], expires=now + float(j.get("expires_in") or 28800))
    if j.get("refresh_token"):
        tok.update(refresh=j["refresh_token"], refresh_expires=now + float(j.get("refresh_token_expires_in") or 15897600))
    d["token"] = tok
    d.pop("error", None)


async def finish_install(code: str, state: str, client: Any = None) -> str:
    """The authorization code from the install (or a new login) → the user access token; returns the login."""
    d = _check_state(state, "install")
    app = d.get("app") or {}
    j = await _post(f"{WEB}/login/oauth/access_token", {"client_id": app["client_id"],
                                                         "client_secret": app["client_secret"], "code": code},
                    client=client)
    _store_token(d, j)
    d.pop("pending", None)
    login = await _login(d["token"]["access"], client)
    d["token"]["login"] = login
    _save(d)
    return login


async def _login(token: str, client: Any = None) -> str | None:
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        r = await client.get(f"{API}/user", headers={"Authorization": f"Bearer {token}", "User-Agent": "aiFactory",
                                                   "Accept": "application/vnd.github+json"})
        return r.json().get("login") if r.status_code == 200 else None
    finally:
        if own:
            await client.aclose()


async def refresh(force: bool = False, client: Any = None) -> bool:
    """Renew the access token when it expires within MARGIN_S (the server calls this every few minutes)."""
    d = _load()
    app, tok = d.get("app") or {}, d.get("token") or {}
    if not app or not tok.get("refresh"):
        return False
    if not force and float(tok.get("expires") or 0) > time.time() + MARGIN_S:
        return False
    try:
        j = await _post(f"{WEB}/login/oauth/access_token", {
            "client_id": app["client_id"], "client_secret": app["client_secret"], "grant_type": "refresh_token",
            "refresh_token": tok["refresh"]}, client=client)
    except Exception as e:  # noqa: BLE001 - shown in the panel: «Accedi di nuovo»
        d["error"] = f"rinnovo del token non riuscito: {e}"[:300]
        _save(d)
        return False
    _store_token(d, j)
    _save(d)
    return True


def disconnect() -> dict[str, Any]:
    """Forget the app and its tokens here; the app itself is deleted (or uninstalled) on GitHub."""
    app = (_load().get("app") or {})
    _path().unlink(missing_ok=True)
    return {"ok": True, "settings_url": app.get("html_url")}
