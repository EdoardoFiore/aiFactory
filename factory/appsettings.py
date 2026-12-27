"""App-managed settings under DATA_DIR.

- secrets.json (mode 0600): provider API keys and messaging credentials. Values are applied to
  os.environ, where LiteLLM and the tools read them, and are never sent back to the browser.
- settings.json: non-secret preferences (mock mode, messaging options, public URL).

Only names in KEYS, and the key of each configured local model server (LOCAL_LLM_KEY_<SERVER>), can be set,
so the UI cannot inject arbitrary environment variables.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any

import httpx

from .config import (DATA_DIR, EFFORT_ORDER, ENDPOINT_DEFAULTS, ENDPOINT_KINDS, ENDPOINT_NAME, LOCAL_KEY,
                     LOCAL_KEY_PREFIX, PROD,
                     RESERVED_ENDPOINTS, endpoint_key, endpoint_key_name, save_text_atomic)

KEYS: list[dict[str, Any]] = [
    {"name": "ANTHROPIC_API_KEY", "label": "Anthropic", "provider": "anthropic", "group": "llm",
     "url": "https://console.anthropic.com/settings/keys"},
    {"name": "GEMINI_API_KEY", "label": "Google Gemini", "provider": "gemini", "group": "llm",
     "url": "https://aistudio.google.com/apikey"},
    {"name": "DEEPSEEK_API_KEY", "label": "DeepSeek", "provider": "deepseek", "group": "llm",
     "url": "https://platform.deepseek.com/api_keys"},
    {"name": "OPENROUTER_API_KEY", "label": "OpenRouter", "provider": "openrouter", "group": "llm",
     "url": "https://openrouter.ai/keys"},
    {"name": "OPENAI_API_KEY", "label": "OpenAI", "provider": "openai", "group": "llm",
     "url": "https://platform.openai.com/api-keys"},
    {"name": "MOONSHOT_API_KEY", "label": "Moonshot (Kimi)", "provider": "moonshot", "group": "llm",
     "url": "https://platform.moonshot.ai/console/api-keys"},
    {"name": "TAVILY_API_KEY", "label": "Tavily (ricerca web)", "provider": "tavily", "group": "search",
     "url": "https://app.tavily.com"},
    {"name": "BRAVE_API_KEY", "label": "Brave Search (ricerca web)", "provider": "brave", "group": "search",
     "url": "https://api-dashboard.search.brave.com"},
    {"name": "GITHUB_TOKEN", "label": "GitHub (token personale)", "provider": "github", "group": "code",
     "url": "https://github.com/settings/personal-access-tokens/new"},
    {"name": "TELEGRAM_BOT_TOKEN", "label": "Telegram bot token", "provider": "telegram", "group": "messaging",
     "url": "https://t.me/BotFather"},
    {"name": "DISCORD_WEBHOOK_URL", "label": "Discord webhook URL", "provider": "discord", "group": "messaging",
     "url": "https://support.discord.com/hc/articles/228383668"},
]
KEY_NAMES = {k["name"] for k in KEYS}
LOCAL_KEY_RX = re.compile(r"^" + LOCAL_KEY_PREFIX + r"[A-Z0-9_]{1,40}$")
DISCORD_WEBHOOK = re.compile(r"^https://(discord|discordapp)\.com/api/webhooks/\d+/[\w-]+$")

DEFAULT_PREFS: dict[str, Any] = {
    "mock": None,  # None = follow FACTORY_MOCK / models.yaml
    "model_profile": PROD,  # the active model template (prod = models.yaml as written)
    "model_templates": {},  # id → {label, description, roles: {role: settings}, default}: config.templates
    "local_models": [],     # local model servers (config.endpoints): name, kind, base_url, model, limits
    "base_url": "http://127.0.0.1:8765",
    "notify": {
        "events": {"approval": True, "questions": True, "done": True, "failed": True, "started": False,
                   "cancelled": False, "budget_warning": True},
        "include_details": True,
        "skip_mock": False,
        "live": True,              # Telegram: one live message per run, edited, instead of one per event
        "quiet_when_panel": True,  # Telegram: no sound while the panel is open and in use
    },
    "telegram": {"enabled": False, "chats": [],
                 "assistant": True,   # free text in a linked chat goes to the assistant
                 "voice": False,      # voice messages transcribed (transcriber role, costs per second)
                 "digest": {"enabled": False, "hour": 8, "summary": False}},  # daily summary; summary = model
    "discord": {"enabled": False},
}

_orig_env: dict[str, str] | None = None
_applied: set[str] = set()  # local server keys applied to the environment (removed ones are popped)


def _secrets_path():
    return DATA_DIR / "secrets.json"


def _prefs_path():
    return DATA_DIR / "settings.json"


def load_secrets() -> dict[str, str]:
    p = _secrets_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if _key_name(k) and isinstance(v, str) and v}


def _key_name(name: str) -> bool:
    return name in KEY_NAMES or bool(LOCAL_KEY_RX.match(name))


def local_key_names() -> dict[str, str]:
    """Secret name → server, for the configured local model servers."""
    from .config import endpoints
    return {endpoint_key_name(n): n for n in endpoints()}


def _save_secrets(data: dict[str, str]) -> None:
    # mkstemp creates the file 0600, os.replace keeps that mode
    save_text_atomic(_secrets_path(), json.dumps(data, indent=2))
    os.chmod(_secrets_path(), 0o600)


def _migrate_shared_local_key() -> None:
    """An older panel stored one key for every local server (LOCAL_LLM_API_KEY): it becomes the own key of each
    configured server that has none."""
    p = _secrets_path()
    try:
        raw = json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        return
    legacy = raw.get(LOCAL_KEY) if isinstance(raw, dict) else None
    names = local_key_names()
    if not isinstance(legacy, str) or not legacy or not names:
        return
    data = load_secrets()
    for n in names:
        data.setdefault(n, legacy)
    _save_secrets(data)  # without the shared entry


def apply_secrets() -> None:
    """App-stored values win over the environment; removing one restores the original env value."""
    global _orig_env
    _migrate_shared_local_key()
    if _orig_env is None:
        _orig_env = {k: v for k, v in os.environ.items() if _key_name(k) and v}
    stored = load_secrets()
    names = KEY_NAMES | set(stored) | set(_orig_env) | _applied
    _applied.update(n for n in stored if n not in KEY_NAMES)
    for name in names:
        if name in stored:
            os.environ[name] = stored[name]
        elif name in _orig_env:
            os.environ[name] = _orig_env[name]
        else:
            os.environ.pop(name, None)


def _hint(v: str) -> str:
    return "••••" + v[-4:] if len(v) >= 12 else "••••"


def key_status() -> list[dict[str, Any]]:
    stored = load_secrets()
    orig = _orig_env or {}
    out = []
    for k in KEYS:
        name = k["name"]
        val = stored.get(name) or os.environ.get(name, "")
        source = "app" if name in stored else ("env" if name in orig or os.environ.get(name) else None)
        out.append({**k, "set": bool(val), "source": source, "hint": _hint(val) if val else "",
                    "verifiable": name not in ("TAVILY_API_KEY", "BRAVE_API_KEY")})
    for name, server in local_key_names().items():  # one per local model server (also in Modelli → Server locali)
        val = stored.get(name) or os.environ.get(name, "")
        out.append({"name": name, "label": f"Server locale «{server}» (API key del server)", "provider": "local",
                    "group": "llm", "url": "", "server": server, "set": bool(val),
                    "source": "app" if name in stored else ("env" if val else None),
                    "hint": _hint(val) if val else "", "verifiable": True})
    return out


def set_secret(name: str, value: str | None) -> None:
    if name not in KEY_NAMES and name not in local_key_names():
        raise ValueError("unknown key")
    data = load_secrets()
    if value is None or not value.strip():
        data.pop(name, None)
    else:
        v = value.strip()
        if len(v) > 4096 or any(c in v for c in "\r\n\0"):
            raise ValueError("invalid value")
        if name == "DISCORD_WEBHOOK_URL" and not DISCORD_WEBHOOK.match(v):
            raise ValueError("the URL must look like https://discord.com/api/webhooks/<id>/<token>")
        data[name] = v
    _save_secrets(data)
    apply_secrets()


# -- preferences ----------------------------------------------------------------------

def _merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


_PREFS_CACHE: dict[str, Any] = {}


def load_prefs() -> dict[str, Any]:
    """Preferences, read again only when settings.json changed (model routing reads them on every call)."""
    p = _prefs_path()
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(p), 0, 0)
    if _PREFS_CACHE.get("key") == key:
        return copy.deepcopy(_PREFS_CACHE["data"])
    data: dict = {}
    if key[1]:
        try:
            data = json.loads(p.read_text()) or {}
        except (OSError, ValueError):
            data = {}
    merged = _merge(DEFAULT_PREFS, data)
    _PREFS_CACHE.update(key=key, data=merged)
    return copy.deepcopy(merged)


def save_prefs(patch: dict[str, Any]) -> dict[str, Any]:
    allowed = {"mock", "base_url", "notify", "telegram", "discord"}
    patch = {k: v for k, v in patch.items() if k in allowed}
    if "telegram" in patch:  # chats are changed only through pairing and unpairing
        t = {k: v for k, v in patch["telegram"].items() if k in ("enabled", "assistant", "digest", "voice")}
        if "voice" in t:
            t["voice"] = bool(t["voice"])
        if "digest" in t:
            d = t["digest"] if isinstance(t["digest"], dict) else {}
            t["digest"] = {"enabled": bool(d.get("enabled")), "hour": max(0, min(23, int(d.get("hour", 8) or 0))),
                           "summary": bool(d.get("summary"))}
        patch["telegram"] = t
    if "base_url" in patch:
        u = str(patch["base_url"] or "").strip().rstrip("/")
        if u and not re.match(r"^https?://[\w.\-\[\]:]+(/.*)?$", u):
            raise ValueError("base_url must be an http(s) URL")
        patch["base_url"] = u
    prefs = _merge(load_prefs(), patch)
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))
    return prefs


URL_RX = re.compile(r"^https?://[\w.\-\[\]:]+(/[\w.\-/~%]*)?$")


def _endpoint(e: Any) -> dict[str, Any]:
    if not isinstance(e, dict):
        raise ValueError("each local model is an object")
    name = str(e.get("name") or "").strip().lower()
    if not ENDPOINT_NAME.match(name) or name in RESERVED_ENDPOINTS:
        raise ValueError(f"nome non valido: «{name}» (minuscole, cifre, - e _; non il nome di un provider)")
    kind = str(e.get("kind") or "openai")
    if kind not in ENDPOINT_KINDS:
        raise ValueError(f"{name}: tipo sconosciuto {kind} (openai, ollama)")
    url = str(e.get("base_url") or "").strip().rstrip("/")
    if not URL_RX.match(url):
        raise ValueError(f"{name}: l'indirizzo deve essere un URL http(s), es. http://192.168.1.20:8888/v1")
    model = str(e.get("model") or "").strip()
    if len(model) > 200 or any(c in model for c in " \r\n\0"):
        raise ValueError(f"{name}: nome del modello non valido")
    out: dict[str, Any] = {"name": name, "kind": kind, "base_url": url, "model": model}
    bounds = {"context": (2048, 2_000_000), "output": (256, 1_000_000), "concurrency": (1, 16),
              "timeout_s": (30, 7200)}
    for k, (lo, hi) in bounds.items():
        v = e.get(k, ENDPOINT_DEFAULTS[k])
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: {k} deve essere un numero")
        out[k] = max(lo, min(hi, v))
    out["output"] = min(out["output"], out["context"] // 2)
    out["extra_body"] = _json_obj(e.get("extra_body"), f"{name}: parametri per richiesta", BODY_RX, BODY_KEYS)
    effort = str(e.get("effort_default") or "").strip()
    if effort and effort not in EFFORT_ORDER:
        raise ValueError(f"{name}: effort predefinito {effort} non valido ({', '.join(EFFORT_ORDER)})")
    out["effort_default"] = effort
    out["effort_levels"] = [lv for lv in e.get("effort_levels") or [] if lv in EFFORT_ORDER]
    out["send_effort"] = bool(e.get("send_effort", kind == "unsloth"))
    if kind == "unsloth":
        out["web_search"] = bool(e.get("web_search"))
        out["load"] = _json_obj(e.get("load"), f"{name}: parametri di caricamento", LOAD_RX, {"model_path"})
        out["auto_load"] = bool(e.get("auto_load"))
    return out


# Request fields a server's `extra_body` may not set: what the factory sends itself, and anything that turns on
# tools the server runs on its own machine (outside the sandbox) or reaches other providers.
BODY_KEYS = {"model", "messages", "tools", "tool_choice", "stream", "max_tokens", "max_completion_tokens",
             "reasoning_effort", "functions", "function_call", "n"}
BODY_RX = re.compile(r"tool|mcp|sandbox|permission|provider|session|thread|research|image|attachment|rag|"
                     r"api_key|header|external|bypass|code_exec|container|computer|browser", re.I)
# Load fields the factory never sends: custom code, tokens, file-system grants
LOAD_RX = re.compile(r"remote_code|token|lease|path|bypass", re.I)


def _json_obj(v: Any, where: str, banned_rx: re.Pattern, banned: set[str]) -> dict[str, Any]:
    if v in (None, "", {}):
        return {}
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError as err:
            raise ValueError(f"{where}: JSON non valido ({err})")
    if not isinstance(v, dict):
        raise ValueError(f"{where}: serve un oggetto JSON, es. {{\"campo\": valore}}")
    if len(json.dumps(v)) > 4000:
        raise ValueError(f"{where}: troppo lungo")
    bad = sorted(k for k in v if k in banned or banned_rx.search(k))
    if bad:
        raise ValueError(f"{where}: campi non ammessi {', '.join(bad)} (li gestisce la factory, o attivano "
                         "strumenti eseguiti sul server fuori dalla sandbox)")
    return v


def save_local_models(items: list[Any]) -> list[dict[str, Any]]:
    """Save the local servers. An item's `was` (its name before an edit) carries its API key to the new name;
    the key of a server no longer listed is deleted."""
    clean = [_endpoint(e) for e in items or []]
    if len({endpoint_key_name(e["name"]) for e in clean}) != len(clean):
        raise ValueError("due server locali con lo stesso nome (- e _ contano uguale)")
    renamed = {str(e.get("was") or ""): str(e.get("name") or "").strip().lower()
               for e in items or [] if isinstance(e, dict) and e.get("was")}
    prefs = load_prefs()
    prefs["local_models"] = clean
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))
    data, keep = load_secrets(), {endpoint_key_name(e["name"]) for e in clean}
    changed = False
    for old, new in renamed.items():
        ko, kn = endpoint_key_name(old), endpoint_key_name(new)
        if ko != kn and ko in data and kn not in data:
            data[kn] = data.pop(ko)
            changed = True
    for k in [k for k in data if LOCAL_KEY_RX.match(k) and k not in keep]:
        data.pop(k)
        changed = True
    if changed:
        _save_secrets(data)
        apply_secrets()
    return clean


def set_model_profile(tid: str) -> str:
    """Make template `tid` the active one."""
    from .config import templates
    if tid not in templates():
        raise ValueError(f"template sconosciuto: {tid}")
    prefs = load_prefs()
    prefs["model_profile"] = tid
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))
    return tid


EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODEL_RX = re.compile(r"^[\w.:@+-]+(/[\w.:@+/-]+)?$")


def _model(v: Any, where: str) -> str:
    m = str(v or "").strip()
    if not m or len(m) > 200 or not MODEL_RX.match(m):
        raise ValueError(f"{where}: modello non valido «{m}» (es. anthropic/claude-sonnet-5-6 o <server>/<modello>)")
    return m


def _models(v: Any, where: str, most: int) -> list[str]:
    if isinstance(v, str):
        v = [x for x in v.split(",")]
    out = [_model(x, where) for x in v or [] if str(x or "").strip()]
    if len(out) > most:
        raise ValueError(f"{where}: al massimo {most} modelli")
    return out


def role_settings(v: Any, where: str) -> dict[str, Any]:
    """One role's settings in a template: model, fallback, light, escalate, params.reasoning_effort, max_tokens."""
    if isinstance(v, str):
        v = {"model": v}
    if not isinstance(v, dict):
        raise ValueError(f"{where}: impostazioni non valide")
    out: dict[str, Any] = {"model": _model(v.get("model"), where)}
    fb = _models(v.get("fallback"), f"{where} fallback", 5)
    if fb:
        out["fallback"] = fb
    if str(v.get("light") or "").strip():
        out["light"] = _model(v["light"], f"{where} leggero")
    esc = _models(v.get("escalate"), f"{where} escalation", 3)
    if esc:
        out["escalate"] = esc
    effort = str((v.get("params") or {}).get("reasoning_effort") or "").strip()
    if effort:
        if effort not in EFFORTS:
            raise ValueError(f"{where}: effort {effort} non valido ({', '.join(EFFORTS)})")
        out["params"] = {"reasoning_effort": effort}
    if v.get("max_tokens") not in (None, "", 0):
        try:
            mt = int(v["max_tokens"])
        except (TypeError, ValueError):
            raise ValueError(f"{where}: max token deve essere un numero")
        out["max_tokens"] = max(256, min(mt, 1_000_000))
    return out


def clean_template(t: Any) -> dict[str, Any]:
    from .config import role_names
    if not isinstance(t, dict):
        raise ValueError("template non valido")
    label = " ".join(str(t.get("label") or "").split())[:60]
    if not label:
        raise ValueError("il template ha bisogno di un nome")
    known = set(role_names())
    roles = t.get("roles") or {}
    if not isinstance(roles, dict):
        raise ValueError("roles deve essere un oggetto ruolo → impostazioni")
    unknown = sorted(set(roles) - known)
    if unknown:
        raise ValueError(f"ruoli sconosciuti: {', '.join(unknown)}")
    out: dict[str, Any] = {"label": label, "description": str(t.get("description") or "").strip()[:500],
                           "roles": {r: role_settings(roles[r], r) for r in known if r in roles}}
    if t.get("default"):
        out["default"] = role_settings(t["default"], "ruoli non elencati")
    return out


def _template_id(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40] or "template"
    tid, n = base, 2
    while tid in taken or tid == PROD:
        tid, n = f"{base}-{n}", n + 1
    return tid


def save_template(tid: str | None, t: Any) -> str:
    """Create (tid None) or replace a user template; returns its id. Produzione lives in models.yaml."""
    if tid == PROD:
        raise ValueError("Produzione si modifica in config/models.yaml")
    clean = clean_template(t)
    prefs = load_prefs()
    all_t = dict(prefs.get("model_templates") or {})
    if tid is None:
        tid = _template_id(clean["label"], set(all_t))
    elif tid not in all_t:
        raise ValueError(f"template sconosciuto: {tid}")
    all_t[tid] = clean
    prefs["model_templates"] = all_t
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))
    return tid


def delete_template(tid: str) -> None:
    """Delete a user template; when it was the active one Produzione becomes active. A run that started with it
    keeps its own copy."""
    prefs = load_prefs()
    all_t = dict(prefs.get("model_templates") or {})
    if tid not in all_t:
        raise ValueError(f"template sconosciuto: {tid}")
    all_t.pop(tid)
    prefs["model_templates"] = all_t
    if prefs.get("model_profile") == tid:
        prefs["model_profile"] = PROD
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))


async def probe_endpoint(e: dict[str, Any]) -> dict[str, Any]:
    """Whether a local server answers, and the models it serves (GET /models, or Ollama's /api/tags)."""
    try:
        ep = _endpoint({**e, "name": e.get("name") or "probe"})
    except ValueError as err:
        return {"ok": False, "message": str(err), "models": []}
    if ep["kind"] == "ollama":
        url, headers = ep["base_url"].removesuffix("/v1") + "/api/tags", {}
    else:
        url = ep["base_url"] + "/models"
    # the key typed in the form (not saved yet), else the server's own saved key
    key = str(e.get("api_key") or "").strip() or endpoint_key(ep["name"])
    if any(c in key for c in "\r\n\0"):
        return {"ok": False, "message": "API key non valida", "models": []}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as cl:
            r = await cl.get(url, headers=headers)
    except httpx.HTTPError as err:
        return {"ok": False, "message": f"non raggiungibile: {type(err).__name__}", "models": []}
    if r.status_code in (401, 403):
        return {"ok": False, "message": f"rifiutato ({r.status_code}): API key mancante o sbagliata per questo "
                                        "server", "models": []}
    if r.status_code != 200:
        return {"ok": False, "message": f"risposta {r.status_code} da {url}", "models": []}
    try:
        j = r.json()
        rows = j.get("models") if ep["kind"] == "ollama" else j.get("data")
        rows = [m for m in rows or [] if isinstance(m, dict)]
        names = [str(m.get("name") or m.get("model") or m.get("id")) for m in rows]
    except (ValueError, AttributeError):
        return {"ok": False, "message": "risposta non JSON: è l'indirizzo dell'API?", "models": []}
    # what some servers say about each model (Unsloth Studio, vLLM): loaded or not, context, effort levels
    details: dict[str, dict[str, Any]] = {}
    for n, m in zip(names, rows):
        caps = m.get("capabilities") if isinstance(m.get("capabilities"), dict) else {}
        d = {"loaded": m.get("loaded") if isinstance(m.get("loaded"), bool) else None,
             "context": int(m["context_length"]) if str(m.get("context_length") or "").isdigit() else None,
             "effort_levels": [lv for lv in caps.get("reasoning_effort_levels") or [] if lv in EFFORT_ORDER]}
        if any(v for v in d.values()):
            details[n] = d
    names = [n for n in names if n and n != "None"][:100]
    loaded = [n for n in names if (details.get(n) or {}).get("loaded")]
    msg = f"raggiungibile · {len(names)} modelli" + (f" · caricato: {', '.join(loaded)}" if loaded else
                                                    " · nessun modello caricato" if details and ep["kind"] == "unsloth"
                                                    else "")
    return {"ok": True, "message": msg, "models": names, "details": details}


def add_chat(chat_id: int, title: str) -> None:
    prefs = load_prefs()
    chats = [c for c in prefs["telegram"]["chats"] if c["id"] != chat_id]
    chats.append({"id": chat_id, "title": title[:80], "added_at": time.time()})
    prefs["telegram"]["chats"] = chats
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))


def remove_chat(chat_id: int) -> None:
    prefs = load_prefs()
    prefs["telegram"]["chats"] = [c for c in prefs["telegram"]["chats"] if c["id"] != chat_id]
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))


# -- verification: one cheap read-only request to the service the key belongs to ---------

async def verify(name: str) -> dict[str, Any]:
    v = os.environ.get(name, "")
    if not v:
        return {"ok": False, "message": "non impostata"}
    server = local_key_names().get(name)
    if server:
        from .config import endpoints
        r = await probe_endpoint(endpoints()[server])
        return {"ok": r["ok"], "message": r["message"]}
    bearer = {"Authorization": f"Bearer {v}"}
    checks: dict[str, tuple[str, dict]] = {
        "ANTHROPIC_API_KEY": ("https://api.anthropic.com/v1/models",
                              {"x-api-key": v, "anthropic-version": "2023-06-01"}),
        "GEMINI_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models", {"x-goog-api-key": v}),
        "DEEPSEEK_API_KEY": ("https://api.deepseek.com/models", bearer),
        "OPENROUTER_API_KEY": ("https://openrouter.ai/api/v1/key", bearer),
        "OPENAI_API_KEY": ("https://api.openai.com/v1/models", bearer),
        "MOONSHOT_API_KEY": ("https://api.moonshot.ai/v1/models", bearer),
        "GITHUB_TOKEN": ("https://api.github.com/user", {**bearer, "Accept": "application/vnd.github+json",
                                                          "User-Agent": "aiFactory"}),
        "TELEGRAM_BOT_TOKEN": (f"https://api.telegram.org/bot{v}/getMe", {}),
        "DISCORD_WEBHOOK_URL": (v, {}),
    }
    if name not in checks:
        return {"ok": False, "message": "verifica non disponibile per questo servizio"}
    if name == "DISCORD_WEBHOOK_URL" and not DISCORD_WEBHOOK.match(v):
        return {"ok": False, "message": "URL webhook non valido"}
    url, headers = checks[name]
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as cl:
            r = await cl.get(url, headers=headers)
    except httpx.HTTPError as e:
        return {"ok": False, "message": f"rete: {type(e).__name__}"}
    if r.status_code == 200:
        extra = ""
        try:
            j = r.json()
            if name == "GITHUB_TOKEN":
                extra = f" · {j.get('login', '')}"
            elif name == "TELEGRAM_BOT_TOKEN":
                extra = f" · @{j['result']['username']}"
            elif name == "DISCORD_WEBHOOK_URL":
                extra = f" · {j.get('name', '')}"
        except (ValueError, KeyError, TypeError):
            pass
        return {"ok": True, "message": "valida" + extra}
    if r.status_code in (401, 403):
        return {"ok": False, "message": f"rifiutata dal servizio ({r.status_code})"}
    return {"ok": False, "message": f"risposta {r.status_code}"}
