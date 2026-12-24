"""Jinja2 sandboxed templating for prompts, commands and step conditions."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from jinja2 import ChainableUndefined, FileSystemLoader, Undefined
from jinja2.sandbox import SandboxedEnvironment

from .config import PROMPTS_DIR, ROOT


def _plain(v: Any) -> Any:
    if isinstance(v, Undefined):
        return None
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def f_tojson(v: Any, indent: int | None = 2) -> str:
    return json.dumps(_plain(v), ensure_ascii=False, indent=indent, default=str)


def f_shq(v: Any) -> str:
    if isinstance(v, Undefined) or v is None:
        return "''"
    return shlex.quote(str(v))


def f_trunc(v: Any, n: int = 20000) -> str:
    s = "" if isinstance(v, Undefined) or v is None else str(v)
    return s if len(s) <= n else s[:n] + f"\n… [{len(s) - n} chars truncated]"


def f_stem(v: Any) -> str:
    return Path(str(v)).stem


def f_basename(v: Any) -> str:
    return Path(str(v)).name


def f_read_text(v: Any, default: str = "") -> str:
    """Read a file from the skills or data directories (e.g. a skill reference or a run file)."""
    from .config import DATA_DIR, SKILLS_DIR

    if isinstance(v, Undefined) or not v:
        return default
    p = Path(str(v)).resolve()
    if p.parent == DATA_DIR.resolve() and p.name in ("secrets.json", "settings.json", "factory.db",
                                                      "connections.json"):
        return default  # app secrets and state are never template input
    if not (p.is_relative_to(SKILLS_DIR.resolve()) or p.is_relative_to(DATA_DIR.resolve())):
        return default
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else default


env = SandboxedEnvironment(
    loader=FileSystemLoader([str(PROMPTS_DIR), str(ROOT)]),
    undefined=ChainableUndefined,
    autoescape=False,
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
)
env.filters.update(tojson=f_tojson, shq=f_shq, trunc=f_trunc, stem=f_stem, basename=f_basename,
                   read_text=f_read_text)


def render(text: str, ctx: dict[str, Any]) -> str:
    if text is None:
        return ""
    if "{{" not in text and "{%" not in text:
        return text
    return env.from_string(text).render(**ctx)


def render_file(path: str, ctx: dict[str, Any]) -> str:
    return env.get_template(path).render(**ctx)


def evaluate(expr: Any, ctx: dict[str, Any]) -> Any:
    if not isinstance(expr, str):
        return expr
    expr = expr[1:] if expr.startswith("=") else expr
    fn = env.compile_expression(expr, undefined_to_none=True)
    return _plain(fn(**ctx))


def render_value(v: Any, ctx: dict[str, Any]) -> Any:
    """Render strings, recurse into lists/dicts; '=expr' strings are evaluated as expressions."""
    if isinstance(v, str):
        if v.startswith("="):
            return evaluate(v[1:], ctx)
        return render(v, ctx)
    if isinstance(v, list):
        return [render_value(x, ctx) for x in v]
    if isinstance(v, dict):
        return {k: render_value(x, ctx) for k, x in v.items()}
    return v
