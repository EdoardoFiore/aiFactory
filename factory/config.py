"""Paths and YAML configuration (models, limits, skills)."""
from __future__ import annotations

import os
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


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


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


def role_config(role: str) -> dict[str, Any]:
    roles = models_config().get("roles", {})
    if role not in roles:
        raise KeyError(f"unknown role '{role}' (define it in config/models.yaml)")
    rc = roles[role]
    if isinstance(rc, str):
        rc = {"model": rc}
    return dict(rc)


def role_models() -> dict[str, str]:
    out = {}
    for name, rc in models_config().get("roles", {}).items():
        out[name] = rc if isinstance(rc, str) else rc.get("model", "")
    return out


DEFAULT_MODEL_LIMITS = {"output": 32000, "context": 128000}


def model_limits(model: str) -> dict[str, int]:
    """Maximum output and context tokens of a model (config/models.yaml → model_limits)."""
    cfg = models_config().get("model_limits", {})
    out = dict(DEFAULT_MODEL_LIMITS)
    out.update({k: int(v) for k, v in (cfg.get("default") or {}).items()})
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
        return None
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
    }
