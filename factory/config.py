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
    out.update({k: int(v) for k, v in (cfg.get(model) or {}).items()})
    return out


def price_for(model: str) -> tuple[float, float, float] | None:
    p = models_config().get("prices", {}).get(model)
    if not p:
        return None
    pin, pout = float(p[0]), float(p[1])
    pcache = float(p[2]) if len(p) > 2 else pin * 0.1
    return pin, pout, pcache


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
