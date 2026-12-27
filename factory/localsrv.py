"""Local model servers before a run: is the model loaded, and (Unsloth Studio) load it with the server's settings.

Unsloth Studio serves the model it has loaded and answers "No model loaded" otherwise; its `/v1/models` says which
one is loaded, and `POST /api/inference/load` loads one (that needs a full-access API key: an inference-only key
can chat and list models, nothing else). Other servers load their model on their own and are not checked.
"""
from __future__ import annotations

from typing import Any, Callable

import httpx

from .config import endpoint_key, endpoint_of, endpoints, template_roles

LOAD_TIMEOUT_S = 900  # a large GGUF read from disk and fitted to the GPU takes minutes


def _root(ep: dict[str, Any]) -> str:
    return str(ep["base_url"]).rstrip("/").removesuffix("/v1")


def _headers(name: str) -> dict[str, str]:
    key = endpoint_key(name)
    return {"Authorization": f"Bearer {key}"} if key else {}


async def loaded(name: str, model: str) -> bool | None:
    """Whether server `name` has `model` loaded (None: it does not say)."""
    ep = endpoints()[name]
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as cl:
        r = await cl.get(str(ep["base_url"]).rstrip("/") + "/models", headers=_headers(name))
    r.raise_for_status()
    for m in r.json().get("data") or []:
        if isinstance(m, dict) and m.get("id") == model:
            return m.get("loaded") if isinstance(m.get("loaded"), bool) else None
    return False


async def load(name: str, model: str) -> dict[str, Any]:
    """Load `model` on an Unsloth Studio server with the server's load settings."""
    ep = endpoints()[name]
    body = {**(ep.get("load") or {}), "model_path": model}
    try:
        async with httpx.AsyncClient(timeout=LOAD_TIMEOUT_S, follow_redirects=False) as cl:
            r = await cl.post(_root(ep) + "/api/inference/load", json=body, headers=_headers(name))
    except httpx.HTTPError as e:
        return {"ok": False, "message": f"caricamento non riuscito: {type(e).__name__}"}
    if r.status_code == 403:
        return {"ok": False, "message": "la API key di questo server è solo per l'inferenza: per caricare un modello "
                                        "serve una key con accesso completo (Unsloth Studio: Settings → API)"}
    if r.status_code == 409:
        return {"ok": False, "message": "il server sta già generando: riprova quando è libero"}
    if r.status_code != 200:
        return {"ok": False, "message": f"caricamento non riuscito ({r.status_code}): {r.text[:300]}"}
    return {"ok": True, "message": f"{model} caricato su {name}"}


def servers_in(template: str | dict[str, Any] | None) -> dict[str, set[str]]:
    """Unsloth Studio server → the models a template (None: the active one) runs there."""
    from .config import active_template
    out: dict[str, set[str]] = {}
    for rc in template_roles(template if template is not None else active_template()).values():
        light = [rc["light"]] if isinstance(rc.get("light"), str) else list(rc.get("light") or [])
        for m in [rc.get("model"), *(rc.get("fallback") or []), *light, *(rc.get("escalate") or [])]:
            ep = endpoint_of(str(m or ""))
            if ep and ep.get("kind") == "unsloth":
                out.setdefault(ep["name"], set()).add(str(m).split("/", 1)[1])
    return out


async def ensure_loaded(template: str | dict[str, Any] | None, log: Callable[[str], None]) -> None:
    """Before a run: every Unsloth Studio model the template uses is loaded, or loaded now when the server allows
    it (auto_load). Raises RuntimeError with what to do otherwise. A server serves one model at a time unless
    loaded alongside: a template should not mix two models of one server."""
    for name, models in servers_in(template).items():
        ep = endpoints()[name]
        for model in sorted(models):
            try:
                state = await loaded(name, model)
            except (httpx.HTTPError, ValueError) as e:
                raise RuntimeError(f"server locale «{name}» non raggiungibile ({type(e).__name__})")
            if state is not False:
                continue
            if not ep.get("auto_load"):
                raise RuntimeError(f"il modello {model} non è caricato su «{name}»: caricalo in Unsloth Studio, o attiva "
                                   "il caricamento automatico del server (Impostazioni → Modelli → Server locali)")
            log(f"caricamento di {model} su {name} (può richiedere qualche minuto)")
            res = await load(name, model)
            if not res["ok"]:
                raise RuntimeError(res["message"])
            log(res["message"])
