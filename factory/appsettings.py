"""App-managed settings under DATA_DIR.

- secrets.json (mode 0600): provider API keys and messaging credentials. Values are applied to
  os.environ, where LiteLLM and the tools read them, and are never sent back to the browser.
- settings.json: non-secret preferences (mock mode, messaging options, public URL).

Only names in KEYS can be set, so the UI cannot inject arbitrary environment variables.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any

import httpx

from .config import (DATA_DIR, ENDPOINT_DEFAULTS, ENDPOINT_KINDS, ENDPOINT_NAME, LOCAL_KEY, PROD,
                     RESERVED_ENDPOINTS, save_text_atomic)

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
    {"name": "LOCAL_LLM_API_KEY", "label": "Modelli locali (API key del server: Unsloth Studio, vLLM, llama.cpp)",
     "provider": "local", "group": "llm", "url": "https://unsloth.ai/docs/basics/api"},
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
DISCORD_WEBHOOK = re.compile(r"^https://(discord|discordapp)\.com/api/webhooks/\d+/[\w-]+$")

DEFAULT_PREFS: dict[str, Any] = {
    "mock": None,  # None = follow FACTORY_MOCK / models.yaml
    "model_profile": PROD,  # models.yaml `profiles`: which models the roles use (prod = as written)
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
    return {k: v for k, v in data.items() if k in KEY_NAMES and isinstance(v, str) and v}


def _save_secrets(data: dict[str, str]) -> None:
    # mkstemp creates the file 0600, os.replace keeps that mode
    save_text_atomic(_secrets_path(), json.dumps(data, indent=2))
    os.chmod(_secrets_path(), 0o600)


def apply_secrets() -> None:
    """App-stored values win over the environment; removing one restores the original env value."""
    global _orig_env
    if _orig_env is None:
        _orig_env = {k: os.environ[k] for k in KEY_NAMES if os.environ.get(k)}
    stored = load_secrets()
    for name in KEY_NAMES:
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
                    "verifiable": name not in ("TAVILY_API_KEY", "BRAVE_API_KEY", LOCAL_KEY)})
    return out


def set_secret(name: str, value: str | None) -> None:
    if name not in KEY_NAMES:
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
    return out


def save_local_models(items: list[Any]) -> list[dict[str, Any]]:
    clean = [_endpoint(e) for e in items or []]
    if len({e["name"] for e in clean}) != len(clean):
        raise ValueError("due modelli locali con lo stesso nome")
    prefs = load_prefs()
    prefs["local_models"] = clean
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))
    return clean


def set_model_profile(name: str) -> str:
    from .config import profiles
    if name not in profiles():
        raise ValueError(f"profilo sconosciuto: {name}")
    prefs = load_prefs()
    prefs["model_profile"] = name
    save_text_atomic(_prefs_path(), json.dumps(prefs, indent=2))
    return name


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
        key = os.environ.get(LOCAL_KEY, "")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as cl:
            r = await cl.get(url, headers=headers)
    except httpx.HTTPError as err:
        return {"ok": False, "message": f"non raggiungibile: {type(err).__name__}", "models": []}
    if r.status_code in (401, 403):
        return {"ok": False, "message": f"rifiutato ({r.status_code}): imposta la API key in Impostazioni → "
                                        "Chiavi API → Modelli locali", "models": []}
    if r.status_code != 200:
        return {"ok": False, "message": f"risposta {r.status_code} da {url}", "models": []}
    try:
        j = r.json()
        rows = j.get("models") if ep["kind"] == "ollama" else j.get("data")
        names = [str(m.get("name") or m.get("model") or m.get("id")) for m in rows or [] if isinstance(m, dict)]
    except (ValueError, AttributeError):
        return {"ok": False, "message": "risposta non JSON: è l'indirizzo dell'API?", "models": []}
    names = [n for n in names if n and n != "None"][:100]
    return {"ok": True, "message": f"raggiungibile · {len(names)} modelli", "models": names}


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
