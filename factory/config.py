"""Paths and YAML configuration (models, limits, skills)."""
from __future__ import annotations

import contextvars
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.environ.get("FACTORY_CONFIG", ROOT / "config"))
DATA_DIR = Path(os.environ.get("FACTORY_DATA", ROOT / "data"))
PIPELINES_DIR = ROOT / "pipelines"
PROMPTS_DIR = ROOT / "prompts"
SKILLS_DIR = ROOT / "skills"
WEB_DIST = ROOT / "web" / "dist"


_YAML_CACHE: dict[Path, tuple[tuple[int, int], dict[str, Any]]] = {}


def load_yaml(path: Path) -> dict[str, Any]:
    """A YAML file, parsed again only when it changed (models and limits are read on every model call).
    Callers get a copy: they may modify it."""
    import copy
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    hit = _YAML_CACHE.get(path)
    if hit and hit[0] == key:
        return copy.deepcopy(hit[1])
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    _YAML_CACHE[path] = (key, data)
    return copy.deepcopy(data)


def save_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def models_config() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "models.yaml")


def limits_config() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "limits.yaml")


def skills_config() -> dict[str, Any]:
    return load_yaml(CONFIG_DIR / "skills.yaml")


def mock_forced() -> bool:
    return os.environ.get("FACTORY_MOCK", "").lower() in ("1", "true", "yes")


def mock_enabled() -> bool:
    if mock_forced():
        return True
    from .appsettings import load_prefs  # local import: appsettings imports this module
    pref = load_prefs().get("mock")
    if pref is not None:
        return bool(pref)
    return bool(models_config().get("mock_all"))


def _base_role(role: str) -> dict[str, Any]:
    roles = models_config().get("roles", {})
    if role not in roles:
        raise KeyError(f"unknown role '{role}' (define it in config/models.yaml)")
    rc = roles[role]
    if isinstance(rc, str):
        rc = {"model": rc}
    return dict(rc)


def role_config(role: str) -> dict[str, Any]:
    """The role's settings under the active model profile (see `profiles`)."""
    rc = _base_role(role)
    name = active_profile()
    if name == PROD:
        return rc
    return _apply_profile(role, rc, profiles().get(name) or {})


def role_models() -> dict[str, str]:
    return {name: role_config(name).get("model", "") for name in models_config().get("roles", {})}


# -- local endpoints and model profiles ---------------------------------------------------------------------

PROD = "prod"
# The profile in force for the current run (set by the runner for the run's task; None: the panel's choice)
RUN_PROFILE: contextvars.ContextVar[str | None] = contextvars.ContextVar("model_profile", default=None)
# LiteLLM provider prefix per endpoint kind: any OpenAI-compatible server (Unsloth Studio, llama.cpp
# llama-server, vLLM, LM Studio) or Ollama's own API
ENDPOINT_KINDS = {"openai": "openai", "ollama": "ollama_chat"}
LOCAL_KEY = "LOCAL_LLM_API_KEY"
RESERVED_ENDPOINTS = {"anthropic", "openai", "gemini", "google", "vertex_ai", "deepseek", "openrouter",
                      "moonshot", "groq", "mistral", "cohere", "azure", "bedrock", "mock", "prod"}
ENDPOINT_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,30}$")
ENDPOINT_DEFAULTS = {"context": 32768, "output": 8192, "concurrency": 1, "timeout_s": 1800}


def endpoints() -> dict[str, dict[str, Any]]:
    """Local model servers by name (panel → Modelli → Modelli locali, stored in DATA_DIR/settings.json: an
    address on the owner's network is not repository configuration). A model `<name>/<model>` runs there."""
    from .appsettings import load_prefs  # local import: appsettings imports this module
    out: dict[str, dict[str, Any]] = {}
    for e in load_prefs().get("local_models") or []:
        if isinstance(e, dict) and e.get("name") and e.get("base_url"):
            out[str(e["name"])] = {**ENDPOINT_DEFAULTS, **e}
    return out


def endpoint_of(model: str) -> dict[str, Any] | None:
    if "/" not in (model or ""):
        return None
    return endpoints().get(model.split("/", 1)[0])


def litellm_target(model: str) -> tuple[str, dict[str, Any]]:
    """The LiteLLM model id and the extra arguments for a call to `model`."""
    ep = endpoint_of(model)
    if not ep:
        return route_model(model), {}
    name = model.split("/", 1)[1]
    kind = ep.get("kind", "openai")
    kw: dict[str, Any] = {"api_base": str(ep["base_url"]).rstrip("/")}
    if kind == "ollama":
        kw["num_ctx"] = int(ep["context"])  # Ollama's own default context is a few thousand tokens
    else:  # OpenAI clients need a key even when the server ignores it
        kw["api_key"] = os.environ.get(LOCAL_KEY) or "local"
    return f"{ENDPOINT_KINDS.get(kind, 'openai')}/{name}", kw


def profiles() -> dict[str, dict[str, Any]]:
    """Model profiles: `prod` is the roles as models.yaml writes them; the others come from its `profiles`."""
    out: dict[str, dict[str, Any]] = {PROD: {"label": "Produzione", "description": "I modelli dei ruoli come "
                                             "sono scritti in models.yaml."}}
    for name, p in (models_config().get("profiles") or {}).items():
        if isinstance(p, dict) and name != PROD:
            out[str(name)] = p
    return out


def active_profile() -> str:
    name = RUN_PROFILE.get()
    if not name:
        from .appsettings import load_prefs
        name = load_prefs().get("model_profile") or PROD
    return name if name in profiles() else PROD


def _resolve(model: str, eps: dict[str, dict[str, Any]]) -> str:
    """A profile names an endpoint for its default model ("local" → "local/<its model>")."""
    m = str(model or "").strip()
    if m in eps and eps[m].get("model"):
        return f"{m}/{eps[m]['model']}"
    return m


def _apply_profile(role: str, rc: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """A profile replaces the model of the roles it covers (`roles`, else `default`; never those in `keep`).
    Their fallback, light and escalate models are dropped unless the profile gives its own, so a local
    profile never falls back to a paid provider; params (e.g. reasoning_effort) are the profile's too."""
    if role in (p.get("keep") or []):
        return rc
    over = (p.get("roles") or {}).get(role)
    if over is None:
        over = p.get("default")
    if not over:
        return rc
    over = {"model": over} if isinstance(over, str) else dict(over)
    eps = endpoints()
    out = {k: v for k, v in rc.items() if k in ("max_tokens", "context_tokens")}
    out["model"] = _resolve(over["model"], eps)
    out["fallback"] = [_resolve(m, eps) for m in over.get("fallback", p.get("fallback") or [])]
    out["params"] = dict(over.get("params", p.get("params") or {}))
    for k in ("light", "escalate"):
        if over.get(k):
            out[k] = [_resolve(m, eps) for m in over[k]] if isinstance(over[k], list) else _resolve(over[k], eps)
    return out


def profile_models(name: str) -> dict[str, str]:
    """Role → model under profile `name`."""
    token = RUN_PROFILE.set(name)
    try:
        return role_models()
    finally:
        RUN_PROFILE.reset(token)


def profile_problems(name: str) -> list[str]:
    """Why profile `name` cannot run now: a local endpoint it uses is not configured or has no model."""
    if name not in profiles():
        return [f"profilo sconosciuto: {name}"]
    p = profiles()[name]
    eps = endpoints()
    out: list[str] = []
    wanted = [p.get("default")] + [v if isinstance(v, str) else (v or {}).get("model")
                                   for v in (p.get("roles") or {}).values()]
    for m in wanted:
        if not m:
            continue
        head = str(m).split("/", 1)[0]
        if "/" not in str(m) and head not in eps:
            out.append(f"il modello locale «{head}» non è configurato (Modelli → Modelli locali)")
        elif head in eps and "/" not in str(m) and not eps[head].get("model"):
            out.append(f"il modello locale «{head}» non ha un modello predefinito")
    return sorted(set(out))


DEFAULT_MODEL_LIMITS = {"output": 32000, "context": 128000}


def model_limits(model: str) -> dict[str, int]:
    """Maximum output and context tokens of a model (config/models.yaml → model_limits)."""
    cfg = models_config().get("model_limits", {})
    out = dict(DEFAULT_MODEL_LIMITS)
    out.update({k: int(v) for k, v in (cfg.get("default") or {}).items()})
    ep = endpoint_of(model)
    if ep:  # what the local server was started with
        out.update({"output": int(ep["output"]), "context": int(ep["context"])})
    out.update({k: int(v) for k, v in (cfg.get(model) or {}).items() if k in ("output", "context")})
    return out


# Characters per token of the current Anthropic tokenizer ("1M tokens is roughly 2.5M characters"); code and
# JSON run a little denser, so estimates from it lean towards more tokens, which is the safe side here.
CHARS_PER_TOKEN = 2.5


def compact_chars(model: str, default: int) -> int:
    """Size (characters) past which an agent's conversation is condensed, for this model.

    model_limits.<model>.compact_chars wins. Otherwise a model whose price rises above a prompt size
    (prices.<model>.above) is kept at 80% of the first such size, so a long tool loop does not slide into the
    higher tier: e.g. Haiku 5.5 costs 5x past 100K tokens. The default (agent_defaults) caps both."""
    explicit = ((models_config().get("model_limits") or {}).get(model) or {}).get("compact_chars")
    if explicit:
        return int(explicit)
    # never past 60% of the model's context (a local model started with 32K tokens holds ~48000 characters)
    default = min(default, int(model_limits(model)["context"] * CHARS_PER_TOKEN * 0.6))
    p = models_config().get("prices", {}).get(model)
    tiers = [int(k) for k in (p.get("above") or {})] if isinstance(p, dict) else []
    if tiers:
        return min(default, int(min(tiers) * CHARS_PER_TOKEN * 0.8))
    return default


def _triple(p: Any) -> tuple[float, float, float]:
    pin, pout = float(p[0]), float(p[1])
    return pin, pout, float(p[2]) if len(p) > 2 else pin * 0.1


def _peak(rule: dict[str, Any], at: float) -> bool:
    """Whether `at` falls in the provider's peak hours (UTC ranges [start, end), optionally weekdays only)."""
    import time as _t
    tm = _t.gmtime(at)
    if rule.get("weekdays", True) and tm.tm_wday >= 5:
        return False
    return any(int(a) <= tm.tm_hour < int(b) for a, b in rule.get("peak_utc") or [])


def price_for(model: str, prompt_tokens: int = 0, at: float | None = None,
              estimate: bool = False) -> tuple[float, float, float] | None:
    """USD per 1M tokens (input, output, cached input) for one call.

    An entry is [input, output, cached] or a mapping:
      price: [..]                        the standard price
      since: {"YYYY-MM-DD": [..]}        a price that applies from that day (UTC) on
      above: {tokens: [..]}              the price of a prompt longer than `tokens` (the highest that applies)
      offpeak: {price: [..], peak_utc: [[start, end], ..], weekdays: true}
                                         outside the peak hours the off-peak price applies
    Estimates (budget checks before a call) use the standard or long-prompt price, never off-peak:
    a call may start in off-peak hours and be billed in peak ones."""
    import time as _t
    p = models_config().get("prices", {}).get(model)
    if not p:
        return (0.0, 0.0, 0.0) if endpoint_of(model) else None  # a local server costs nothing per token
    if not isinstance(p, dict):
        return _triple(p)
    now = _t.time() if at is None else at
    base = p.get("price")
    day = _t.strftime("%Y-%m-%d", _t.gmtime(now))
    for since, val in sorted((p.get("since") or {}).items()):
        if str(since) <= day:
            base = val
    for limit, val in sorted(((int(k), v) for k, v in (p.get("above") or {}).items())):
        if prompt_tokens > limit:
            base = val
    off = p.get("offpeak")
    if off and not estimate and not p.get("above") and not _peak(off, now):
        base = off["price"]
    return _triple(base) if base else None


def limits_for(pipeline: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = limits_config()
    run = dict(cfg.get("run_defaults", {}))
    run.update((cfg.get("pipelines") or {}).get(pipeline, {}) or {})
    for k, v in (overrides or {}).items():
        if v is not None and v != "":
            run[k] = v
    return run


def route_model(model: str) -> str:
    """Gemini without a Google key goes through OpenRouter when that key exists (same models, card billing)."""
    env = os.environ
    if model.startswith("gemini/") and not (env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")) \
            and env.get("OPENROUTER_API_KEY"):
        return "openrouter/google/" + model.split("/", 1)[1]
    return model


def provider_keys() -> dict[str, bool]:
    env = os.environ
    return {
        "anthropic": bool(env.get("ANTHROPIC_API_KEY")),
        "gemini": bool(env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")),
        "deepseek": bool(env.get("DEEPSEEK_API_KEY")),
        "openrouter": bool(env.get("OPENROUTER_API_KEY")),
        "openai": bool(env.get("OPENAI_API_KEY")),
        "moonshot": bool(env.get("MOONSHOT_API_KEY")),
        "web_search": bool(env.get("TAVILY_API_KEY") or env.get("BRAVE_API_KEY")),
        **{name: True for name in endpoints()},  # a local server needs no provider key
    }
