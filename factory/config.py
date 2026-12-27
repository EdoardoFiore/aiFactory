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
    """The role's settings under the model template in force (the run's own, else the panel's active one)."""
    rc = _base_role(role)
    t = RUN_TEMPLATE.get()
    if t is None:
        tid = active_template()
        if tid == PROD:
            return rc
        t = templates().get(tid) or {}
    return apply_template(rc, (t.get("roles") or {}).get(role, t.get("default")))


def role_models() -> dict[str, str]:
    return {name: role_config(name).get("model", "") for name in models_config().get("roles", {})}


def role_names() -> list[str]:
    return list(models_config().get("roles", {}))


# -- local endpoints and model templates --------------------------------------------------------------------

PROD = "prod"
# The template the current run started with, as a snapshot (set by the runner for the run's task; None: the
# panel's active template, read live). RUN_PROFILE carries its id, for display.
RUN_TEMPLATE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("model_template",
                                                                                     default=None)
RUN_PROFILE: contextvars.ContextVar[str | None] = contextvars.ContextVar("model_profile", default=None)
# LiteLLM provider prefix per endpoint kind: any OpenAI-compatible server (Unsloth Studio, llama.cpp
# llama-server, vLLM, LM Studio) or Ollama's own API
# Unsloth Studio is OpenAI-compatible plus its own extras: which model is loaded, loading one, server-side web search.
ENDPOINT_KINDS = {"openai": "openai", "unsloth": "openai", "ollama": "ollama_chat"}
EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
LOCAL_KEY = "LOCAL_LLM_API_KEY"  # environment only: the key of a local server that has none of its own
LOCAL_KEY_PREFIX = "LOCAL_LLM_KEY_"
RESERVED_ENDPOINTS = {"anthropic", "openai", "gemini", "google", "vertex_ai", "deepseek", "openrouter",
                      "moonshot", "groq", "mistral", "cohere", "azure", "bedrock", "mock", "prod"}
ENDPOINT_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,30}$")
ENDPOINT_DEFAULTS = {"context": 32768, "output": 8192, "concurrency": 1, "timeout_s": 1800}


def endpoints() -> dict[str, dict[str, Any]]:
    """Local model servers by name (panel → Modelli → Server locali, stored in DATA_DIR/settings.json: an
    address on the owner's network is not repository configuration). A model `<name>/<model>` runs there."""
    from .appsettings import load_prefs  # local import: appsettings imports this module
    out: dict[str, dict[str, Any]] = {}
    for e in load_prefs().get("local_models") or []:
        if isinstance(e, dict) and e.get("name") and e.get("base_url"):
            out[str(e["name"])] = {**ENDPOINT_DEFAULTS, **e}
    return out


def endpoint_key_name(server: str) -> str:
    """The secret holding a local server's own API key."""
    return LOCAL_KEY_PREFIX + re.sub(r"[^A-Z0-9]", "_", server.upper())


def endpoint_key(server: str) -> str:
    return os.environ.get(endpoint_key_name(server)) or os.environ.get(LOCAL_KEY) or ""


def endpoint_of(model: str) -> dict[str, Any] | None:
    if "/" not in (model or ""):
        return None
    return endpoints().get(model.split("/", 1)[0])


def litellm_target(model: str) -> tuple[str, dict[str, Any]]:
    """The LiteLLM model id and the extra arguments for a call to `model`."""
    ep = endpoint_of(model)
    if not ep:
        return route_model(model), {}
    server, name = model.split("/", 1)
    kind = ep.get("kind", "openai")
    kw: dict[str, Any] = {"api_base": str(ep["base_url"]).rstrip("/")}
    key = endpoint_key(server)
    if kind == "ollama":
        kw["num_ctx"] = int(ep["context"])  # Ollama's own default context is a few thousand tokens
        if key:
            kw["api_key"] = key
    else:  # OpenAI clients need a key even when the server ignores it
        kw["api_key"] = key or "local"
    return f"{ENDPOINT_KINDS.get(kind, 'openai')}/{name}", kw


def nearest_effort(want: str, levels: list[str] | None) -> str:
    """The effort level a model supports closest to `want` (the lower one on a tie: faster)."""
    if not levels or want in levels or want not in EFFORT_ORDER:
        return want
    known = [lv for lv in levels if lv in EFFORT_ORDER]
    if not known:
        return want
    w = EFFORT_ORDER.index(want)
    return min(known, key=lambda lv: (abs(EFFORT_ORDER.index(lv) - w), EFFORT_ORDER.index(lv)))


def endpoint_body(ep: dict[str, Any], effort: str | None = None, web: bool = False) -> dict[str, Any]:
    """Extra request fields for a local server: its own `extra_body`, the reasoning effort (the role's, else the
    server's default, mapped to the levels its model supports) and, for Unsloth Studio, its server-side tools
    off. They run code on the server's machine, outside the sandbox: only a web_helper call (`web`) turns on
    web search, and nothing else."""
    body = dict(ep.get("extra_body") or {})
    level = effort or ep.get("effort_default") or ""
    if level and ep.get("send_effort", ep.get("kind") == "unsloth"):
        body["reasoning_effort"] = nearest_effort(level, ep.get("effort_levels"))
    if ep.get("kind") == "unsloth":
        body.update({"enable_tools": False, "mcp_enabled": False})
        if web:
            body.update({"enable_tools": True, "enabled_tools": ["web_search"]})
    return body


def templates() -> dict[str, dict[str, Any]]:
    """Model templates: `prod` is the roles as models.yaml writes them; the others are the user's own (panel →
    Modelli, stored in settings.json), each a model setup per role."""
    from .appsettings import load_prefs
    out: dict[str, dict[str, Any]] = {PROD: {"label": "Produzione", "builtin": True, "description":
                                             "I modelli dei ruoli scritti in config/models.yaml."}}
    for tid, t in (load_prefs().get("model_templates") or {}).items():
        if isinstance(t, dict) and tid != PROD:
            out[str(tid)] = t
    return out


def active_template() -> str:
    tid = RUN_PROFILE.get()
    if not tid:
        from .appsettings import load_prefs
        tid = load_prefs().get("model_profile") or PROD
    return tid if tid in templates() else PROD


def _resolve(model: str, eps: dict[str, dict[str, Any]]) -> str:
    """A bare server name means its default model ("local" → "local/<its model>")."""
    m = str(model or "").strip()
    if m in eps and eps[m].get("model"):
        return f"{m}/{eps[m]['model']}"
    return m


def apply_template(rc: dict[str, Any], over: Any) -> dict[str, Any]:
    """A template's setting for a role replaces the role's own: model, fallback, light, escalate and params are
    the template's (none when it gives none, so a local template never falls back to a paid provider);
    max_tokens and context_tokens stay the role's unless the template sets them."""
    if not over:
        return rc
    over = {"model": over} if isinstance(over, str) else dict(over)
    eps = endpoints()
    out = {k: v for k, v in rc.items() if k in ("max_tokens", "context_tokens")}
    out["model"] = _resolve(over["model"], eps)
    out["fallback"] = [_resolve(m, eps) for m in over.get("fallback") or []]
    out["params"] = dict(over.get("params") or {})
    if over.get("light"):
        out["light"] = _resolve(over["light"], eps)
    if over.get("escalate"):
        out["escalate"] = [_resolve(m, eps) for m in over["escalate"]]
    if over.get("max_tokens"):
        out["max_tokens"] = int(over["max_tokens"])
    return out


def template_roles(t: str | dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Role → settings under template `t` (an id or a template)."""
    if isinstance(t, str):
        if t == PROD:
            return {r: _base_role(r) for r in role_names()}
        t = templates().get(t) or {}
    return {r: apply_template(_base_role(r), (t.get("roles") or {}).get(r, t.get("default")))
            for r in role_names()}


def template_models(t: str | dict[str, Any]) -> dict[str, str]:
    return {r: c.get("model", "") for r, c in template_roles(t).items()}


def _providers() -> set[str]:
    try:
        import litellm
        return {str(getattr(p, "value", p)) for p in litellm.provider_list}
    except Exception:  # noqa: BLE001 - no LiteLLM: skip the check
        return set()


def template_problems(t: str | dict[str, Any]) -> list[str]:
    """Why template `t` cannot run now: a local server it names is missing or has no default model, or a model
    names neither a server nor a provider."""
    if isinstance(t, str) and t not in templates():
        return [f"template sconosciuto: {t}"]
    eps, known = endpoints(), _providers()
    out: set[str] = set()
    for rc in template_roles(t).values():
        light = [rc["light"]] if isinstance(rc.get("light"), str) else list(rc.get("light") or [])
        for m in [rc.get("model"), *(rc.get("fallback") or []), *light, *(rc.get("escalate") or [])]:
            m = str(m or "")
            if not m:
                continue
            if "/" not in m:
                out.add(f"il server locale «{m}» non ha un modello predefinito (Server locali → Prova)" if m in eps
                        else f"«{m}» non è un server locale né un modello <provider>/<nome>")
                continue
            head = m.split("/", 1)[0]
            if head not in eps and known and head not in known and head != "mock":
                out.add(f"«{head}» non è un server locale configurato né un provider noto ({m})")
    return sorted(out)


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


def context_step(model: str) -> int | None:
    """The prompt size above which the model's price per token rises (its lowest `above` step), or None. Agents
    on such a model compact their context below it: past the step every turn, cache hits included, costs more."""
    p = models_config().get("prices", {}).get(model) or models_config().get("prices", {}).get(f"anthropic/{model}")
    steps = [int(k) for k in (p.get("above") or {})] if isinstance(p, dict) else []
    return min(steps) if steps else None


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
