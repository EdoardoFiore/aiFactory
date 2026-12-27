"""Jinja2 sandboxed templating for prompts, commands and step conditions."""
from __future__ import annotations

import contextlib
import contextvars
import json
import re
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


# Every cut made by `trunc` while a prompt renders is recorded here, so the run shows it as a
# warning: input is never shortened silently.
_CUTS: contextvars.ContextVar[list[tuple[int, int]] | None] = contextvars.ContextVar("trunc_cuts", default=None)


@contextlib.contextmanager
def track_cuts():
    """Collect (kept, lost) for each `trunc` that cut text while rendering inside the block."""
    cuts: list[tuple[int, int]] = []
    tok = _CUTS.set(cuts)
    try:
        yield cuts
    finally:
        _CUTS.reset(tok)


# Inside `budgeted`, `trunc` does not cut while rendering: it leaves a placeholder and the whole text, and the
# rendered prompt is then fitted to a size budget (fit). Its limit becomes a floor, not a ceiling.
_HELD: contextvars.ContextVar[list[tuple[str, int]] | None] = contextvars.ContextVar("trunc_held", default=None)
_MARK = "\x00TRUNC{}\x00"
_MARK_RX = re.compile("\x00TRUNC(\\d+)\x00")


@contextlib.contextmanager
def budgeted():
    held: list[tuple[str, int]] = []
    tok = _HELD.set(held)
    try:
        yield held
    finally:
        _HELD.reset(tok)


def _cut(s: str, n: int) -> str:
    cuts = _CUTS.get()
    if cuts is not None:
        cuts.append((n, len(s) - n))
    return s[:n] + f"\n… [{len(s) - n} chars truncated]"


def f_trunc(v: Any, n: int = 20000) -> str:
    s = "" if isinstance(v, Undefined) or v is None else str(v)
    held = _HELD.get()
    # in a budgeted render a text over _SHRINK_MIN is held even within its limit: a hard budget may shrink it
    if held is not None and len(s) > min(int(n), _SHRINK_MIN):
        held.append((s, int(n)))
        return _MARK.format(len(held) - 1)
    if len(s) <= n:
        return s
    return _cut(s, n)


_SHRINK_MIN = 1500  # what a hard budget leaves of each held text, at least


def fit(text: str, held: list[tuple[str, int]], budget: int, hard: bool = False) -> tuple[str, int]:
    """Replace the placeholders of a budgeted render so the prompt stays within `budget` characters.

    Every held text gets at least its own trunc limit (as before); the room the rest of the prompt leaves
    goes to the texts that were cut, in proportion to their limits, never more than their length. With
    `hard` (the budget is what a model's context can take) the held texts shrink below their limits too, in
    proportion to their size, to _SHRINK_MIN each at least. Returns the prompt and how many characters were
    kept beyond the trunc limits (negative: taken below them)."""
    if not held:
        return text, 0
    fixed = len(_MARK_RX.sub("", text))
    caps = [min(len(s), n) for s, n in held]
    room = budget - fixed - sum(caps)
    while hard and room < 0:
        can = {i: c - min(c, _SHRINK_MIN) for i, c in enumerate(caps) if c > _SHRINK_MIN}
        if not can:
            break
        total = sum(can.values())
        for i, c in can.items():
            take = min(c, -(room * c) // total + 1, -room)
            caps[i] -= take
            room += take
            if room >= 0:
                break
    want = [i for i, (s, _) in enumerate(held) if len(s) > caps[i]]
    while room > 0 and want:
        weight = sum(held[i][1] for i in want)
        give = {i: max(1, room * held[i][1] // weight) for i in want}
        for i in want:
            extra = min(give[i], len(held[i][0]) - caps[i], room)
            caps[i] += extra
            room -= extra
        want = [i for i in want if len(held[i][0]) > caps[i]]
    extra = sum(c - min(len(s), n) for c, (s, n) in zip(caps, held))
    out = _MARK_RX.sub(lambda m: (lambda s, c: s if len(s) <= c else _cut(s, c))(held[int(m.group(1))][0],
                                                                             caps[int(m.group(1))]), text)
    return out, extra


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
_FENCE_RX = re.compile(r"^\s*```[\w-]*[ \t]*\n(.*)\n```\s*$", re.S)


def f_unfence(v: Any) -> str:
    """A whole document a model wrapped in one code fence → the document itself."""
    s = "" if isinstance(v, Undefined) or v is None else str(v)
    m = _FENCE_RX.match(s)
    return m.group(1) if m and "\n```" not in m.group(1) else s


env.filters.update(unfence=f_unfence, tojson=f_tojson, shq=f_shq, trunc=f_trunc, stem=f_stem, basename=f_basename,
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
