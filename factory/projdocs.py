"""Documentation a repository already has: agent instruction files, architecture docs, an index of the rest.

Onboarding reads these first so that models verify and extend what the owner wrote instead of
re-deriving it from code, and so that the owner's own rules for agents survive into PROJECT.md.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

from .repomap import SKIP_PARTS, tracked_files

# Files written for coding agents (any depth for the first group: nested ones scope a directory).
AGENT_NAMES = {"claude.md", "agents.md", "gemini.md", "conventions.md", "copilot-instructions.md",
               ".cursorrules", ".windsurfrules", ".clinerules"}
AGENT_DIRS = (".cursor/rules/", ".clinerules/", ".windsurf/rules/", ".github/instructions/")
# Human docs worth reading in full: architecture, design, decisions, contribution rules, and how the system
# is set up and run (setup, installation, configuration, deployment, operations): what an agent needs to
# build, configure or change it safely, and what PROJECT.md otherwise lists as "not read".
KEY_RX = re.compile(r"(^|/)(architecture|design|overview|contributing|development|hacking|adr|decisions?"
                    r"|setup|install(ation|ing)?|getting[-_]started|quick[-_]?start|configur(e|ation|ing)"
                    r"|deploy(ment|ing)?|operations|ops|runbooks?)([-_./]|$)", re.I)
DOC_EXT = {".md", ".mdx", ".rst", ".txt", ".adoc", ".mdc"}
MAX_AGENT_CHARS = 120_000
MAX_KEY_CHARS = 240_000
MAX_KEY_FILE = 80_000
MAX_INDEX = 250


def _kind(path: str) -> str | None:
    p = PurePosixPath(path)
    low = path.lower()
    if any(part in SKIP_PARTS for part in p.parts):
        return None
    if p.name.lower() in AGENT_NAMES or any(low.startswith(d) or f"/{d}" in low for d in AGENT_DIRS):
        return "agent"
    if p.suffix.lower() not in DOC_EXT:
        return None
    if low in ("readme.md", "readme.rst", "docs/readme.md", "docs/index.md") or KEY_RX.search(low):
        return "key"
    if low.startswith(("docs/", "doc/", "documentation/")) or "/" not in low:
        return "doc"
    return None


def _title(text: str, path: str) -> str:
    for line in text.splitlines()[:30]:
        s = line.strip()
        if s.startswith("#"):
            return s.lstrip("#").strip()[:120]
    return PurePosixPath(path).stem


def _read(root: Path, rel: str, limit: int) -> str:
    try:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text if len(text) <= limit else text[:limit] + f"\n… [truncated, {len(text)} chars in total]"


def _module_of(path: str, modules: list[dict]) -> str | None:
    best = None
    for m in modules:
        for base in str(m.get("path", "")).split(" + "):
            base = base.strip().rstrip("/")
            if base in ("", "(root)"):
                continue
            if (path == base or path.startswith(base + "/")) and (best is None or len(base) > len(best[1])):
                best = (m["path"], base)
    return best[0] if best else None


def collect(root: Path, modules: list[dict] | None = None) -> dict[str, Any]:
    modules = modules or []
    agent: list[dict] = []
    key: list[dict] = []
    index: list[dict] = []
    by_module: dict[str, list[str]] = {}
    used_agent = used_key = 0
    files = sorted(tracked_files(root), key=lambda f: (f.count("/"), f))  # root files first
    for rel in files:
        kind = _kind(rel)
        if not kind:
            continue
        try:
            size = (root / rel).stat().st_size
        except OSError:
            continue
        if kind == "agent" and used_agent < MAX_AGENT_CHARS:
            text = _read(root, rel, MAX_AGENT_CHARS - used_agent)
            used_agent += len(text)
            agent.append({"path": rel, "text": text})
        elif kind == "key" and used_key < MAX_KEY_CHARS:
            text = _read(root, rel, min(MAX_KEY_FILE, MAX_KEY_CHARS - used_key))
            used_key += len(text)
            key.append({"path": rel, "text": text})
        if len(index) < MAX_INDEX:
            head = _read(root, rel, 3000)
            index.append({"path": rel, "title": _title(head, rel), "bytes": size, "kind": kind})
        mod = _module_of(rel, modules)
        if mod:
            by_module.setdefault(mod, []).append(rel)
    return {
        "agent_files": agent,
        "key_docs": key,
        "index": index,
        "by_module": by_module,
        "count": len(index),
        "agent_text": _render(agent, "Agent instructions written by the owner"),
        "text": _render(agent, "Agent instructions written by the owner") + "\n\n"
                + _render(key, "Architecture and project docs") + "\n\n" + _render_index(index),
    }


def _render(items: list[dict], title: str) -> str:
    if not items:
        return f"## {title}\n(none in the repository)"
    parts = [f"## {title}"]
    for it in items:
        parts.append(f"### `{it['path']}`\n{it['text'].strip()}")
    return "\n\n".join(parts)


def _render_index(index: list[dict]) -> str:
    if not index:
        return "## Other documentation\n(none)"
    lines = ["## Documentation index (read with the read tool when relevant)"]
    lines += [f"- `{d['path']}`: {d['title']} ({d['bytes']} bytes)" for d in index]
    return "\n".join(lines)
