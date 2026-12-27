"""Static checks of a pipeline definition, run when it loads: what would otherwise fail in the middle of a
run, after money was spent (a prompt file that does not exist, a misspelt key, an expression that does not
parse, an input or a role that is not defined).

`problems(d, name)` returns a list of {level, where, message}: `error` (the pipeline cannot run: loading it
fails, the panel shows why) or `warning` (likely a mistake, shown but not blocking).
"""
from __future__ import annotations

import json
import re
from typing import Any

from .config import PIPELINES_DIR, PROMPTS_DIR, load_yaml, models_config

STEP_KEYS = {
    "id", "name", "type", "when", "vars", "output", "save_as", "allow_repo_write", "continue_on_error", "no_cache",
    "role", "model", "engine", "prompt", "prompt_text", "system", "system_text", "schema", "max_tokens", "style",
    "context", "context_tokens", "no_brief", "skills", "tools", "max_steps", "web", "read_roots", "coverage",
    "requires", "allow_writes", "connections", "areas", "escalation_level", "light_if", "warm", "scratch", "run", "cwd", "sandbox",
    "timeout_s", "ok_codes", "allow_fail", "steps", "step", "items", "as", "concurrency", "max_rounds", "until",
    "per_round", "reset_each_round", "hard_max_rounds", "extend_if", "message", "on_reject", "auto_approve_if", "scope", "questions",
    "auto_answer_if", "summary", "path", "content", "fn", "args", "pipeline", "inputs", "fold", "limit", "title",
}
TOP_KEYS = {"task", "name", "title", "description", "category", "use_when", "produces", "inputs", "limits", "workspace",
            "needs_project", "ref_input", "result", "outcome", "exports", "updates_branch", "steps"}
EXPR_KEYS = ("when", "until", "auto_approve_if", "auto_answer_if", "items", "outcome")
INPUT_REF = re.compile(r"\binputs\.([A-Za-z_]\w*)")
INPUT_TYPES = {"text", "bool", "int", "select", "connection", "connections", "projects", "number", "json"}


def _templated(v: Any) -> bool:
    return isinstance(v, str) and ("{{" in v or "{%" in v or v.startswith("="))


def problems(d: dict[str, Any], name: str) -> list[dict[str, str]]:
    from .pipeline import STEP_TYPES, Engine
    from .templating import env
    out: list[dict[str, str]] = []

    def add(level: str, where: str, msg: str) -> None:
        out.append({"level": level, "where": where, "message": msg})

    for k in d:
        if k not in TOP_KEYS:
            add("warning", name, f"unknown key «{k}»")
    inputs = {str(i.get("name")) for i in d.get("inputs") or [] if isinstance(i, dict)}
    for i in d.get("inputs") or []:
        if not isinstance(i, dict) or not i.get("name"):
            add("error", f"{name}/inputs", "an input needs a name")
        elif i.get("type", "text") not in INPUT_TYPES:
            add("error", f"{name}/inputs/{i['name']}", f"unknown input type {i.get('type')}")
    roles = set((models_config().get("roles") or {}).keys())
    texts: list[tuple[str, str]] = []  # every string, for input references

    def expr_ok(where: str, key: str, v: Any) -> None:
        if not isinstance(v, str):
            return
        try:
            if v.startswith("=") or key in EXPR_KEYS:
                env.compile_expression(v[1:] if v.startswith("=") else v)
            elif "{{" in v or "{%" in v:
                env.from_string(v)
        except Exception as e:  # noqa: BLE001 - jinja syntax errors
            add("error", where, f"{key}: {str(e)[:200]}")

    def values(where: str, key: str, v: Any) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                values(where, f"{key}.{k}", x)
        elif isinstance(v, list):
            for x in v:
                values(where, key, x)
        elif isinstance(v, str):
            texts.append((where, v))
            expr_ok(where, key, v)

    def walk(steps: Any, where: str) -> None:
        if not isinstance(steps, list):
            add("error", where, "steps must be a list")
            return
        for s in steps:
            if not isinstance(s, dict):
                add("error", where, "a step must be a mapping")
                continue
            w = f"{where}/{s.get('id', '?')}"
            t = s.get("type")
            for k in s:
                if k not in STEP_KEYS:
                    add("warning", w, f"unknown key «{k}» (typo?)")
            if t not in STEP_TYPES:
                continue  # reported by the loader
            for k, v in s.items():
                if k in ("steps", "step"):
                    continue
                if k == "vars" and t == "map":  # a map's vars go to its items as they are (not evaluated)
                    texts.extend((w, x) for x in v.values() if isinstance(x, str)) if isinstance(v, dict) else None
                    continue
                values(w, k, v)
            for key in ("prompt", "system"):
                p = s.get(key)
                if isinstance(p, str) and p and not _templated(p) and not (PROMPTS_DIR / p).is_file():
                    add("error", w, f"{key} file prompts/{p} does not exist")
            sc = s.get("schema")
            if isinstance(sc, str) and sc and not _templated(sc):
                f = PROMPTS_DIR / sc
                if not f.is_file():
                    add("error", w, f"schema file prompts/{sc} does not exist")
                else:
                    try:
                        json.loads(f.read_text(encoding="utf-8"))
                    except ValueError as e:
                        add("error", w, f"schema prompts/{sc} is not valid JSON: {e}")
            r = s.get("role")
            if isinstance(r, str) and r and not _templated(r) and r not in roles:
                add("error", w, f"role «{r}» is not defined in config/models.yaml")
            if t in ("llm", "agent") and not (s.get("prompt") or s.get("prompt_text")):
                add("error", w, f"an {t} step needs prompt or prompt_text")
            if t in ("llm", "agent") and not s.get("role") and not s.get("model"):
                add("error", w, f"a {t} step needs a role")
            if t == "builtin":
                fn = s.get("fn")
                if not fn or not hasattr(Engine, f"b_{fn}"):
                    add("error", w, f"builtin fn «{fn}» does not exist")
            if t == "pipeline":
                p = s.get("pipeline")
                if isinstance(p, str) and not _templated(p) and not (PIPELINES_DIR / f"{p}.yaml").is_file():
                    add("error", w, f"pipeline «{p}» does not exist")
            if t == "human" and s.get("scope") not in (None, "internal", "final"):
                add("error", w, "scope must be internal or final")
            if t in ("parallel", "loop", "group"):
                walk(s.get("steps", []), w)
            if t == "map" and isinstance(s.get("step"), dict):
                walk([s["step"]], w)

    walk(d.get("steps") or [], name)
    if d.get("outcome"):
        values(name, "outcome", d["outcome"])
        expr_ok(name, "outcome", d["outcome"])
    for where, v in texts:
        for m in INPUT_REF.finditer(v):
            if m.group(1) not in inputs:
                add("error", where, f"uses inputs.{m.group(1)}, which the pipeline does not declare")
    seen = set()
    uniq = []
    for p in out:
        key = (p["level"], p["where"], p["message"])
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return uniq


def check_all() -> dict[str, list[dict[str, str]]]:
    res = {}
    for p in sorted(PIPELINES_DIR.glob("*.yaml")):
        try:
            res[p.stem] = problems(load_yaml(p), p.stem)
        except Exception as e:  # noqa: BLE001
            res[p.stem] = [{"level": "error", "where": p.stem, "message": str(e)}]
    return res
