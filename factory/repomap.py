"""Deterministic repository map: files, languages, manifests, commands, symbols, modules."""
from __future__ import annotations

import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

LANG = {
    ".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
    ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C", ".h": "C", ".cpp": "C++", ".hpp": "C++",
    ".swift": "Swift", ".scala": "Scala", ".vue": "Vue", ".svelte": "Svelte", ".sql": "SQL",
    ".sh": "Shell", ".tf": "Terraform", ".yaml": "YAML", ".yml": "YAML", ".css": "CSS", ".scss": "CSS",
    ".html": "HTML", ".md": "Markdown", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir",
}
CODE_EXT = {k for k, v in LANG.items() if v not in ("YAML", "Markdown", "HTML", "CSS")}
# Files that drive a system without being source code in a known language: service units, container
# builds. They belong to a module like code does.
INFRA_EXT = {".service": "systemd", ".timer": "systemd", ".socket": "systemd", ".mount": "systemd",
             ".path": "systemd", ".target": "systemd"}
INFRA_NAMES = {"Dockerfile": "Docker", "Containerfile": "Docker", "Makefile": "Make", "Justfile": "Just",
               "justfile": "Just", "Vagrantfile": "Ruby", "Jenkinsfile": "Groovy"}
SHEBANG = [("python", "Python"), ("bash", "Shell"), ("/sh", "Shell"), ("zsh", "Shell"), ("node", "JavaScript"),
           ("deno", "TypeScript"), ("ruby", "Ruby"), ("perl", "Perl"), ("php", "PHP")]


def language_of(p: Path) -> tuple[str | None, bool]:
    """(language, is code) of a file: by extension, known names, then the shebang of extensionless files."""
    ext = p.suffix.lower()
    if ext in LANG:
        return LANG[ext], ext in CODE_EXT
    if ext in INFRA_EXT:
        return INFRA_EXT[ext], True
    if p.name in INFRA_NAMES or p.name.startswith(("Dockerfile.", "Containerfile.")):
        return INFRA_NAMES.get(p.name, "Docker"), True
    if not ext:
        try:
            with p.open("rb") as fh:
                head = fh.readline(200)
        except OSError:
            return None, False
        if head.startswith(b"#!"):
            line = head.decode("utf-8", "replace")
            return next((lang for k, lang in SHEBANG if k in line), "Script"), True
    return None, False
MANIFESTS = ["package.json", "pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "go.mod",
             "Cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts", "composer.json", "Gemfile",
             "Makefile", "Dockerfile", "docker-compose.yml", "compose.yaml", "tsconfig.json", ".eslintrc.json",
             "ruff.toml", "pytest.ini", "tox.ini", "AGENTS.md", "CLAUDE.md", "README.md"]
SKIP_PARTS = {"node_modules", "vendor", "dist", "build", ".next", "target", "__pycache__", ".venv", "venv"}
SYMBOL_RX = {
    "Python": re.compile(r"^(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)", re.M),
    "TypeScript": re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|interface|type|enum|const)\s+([A-Za-z_$][\w$]*)", re.M),
    "JavaScript": re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|const)\s+([A-Za-z_$][\w$]*)", re.M),
    "Go": re.compile(r"^(?:func|type)\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", re.M),
    "Rust": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:fn|struct|enum|trait|impl|mod)\s+([A-Za-z_]\w*)", re.M),
    "Java": re.compile(r"^\s*(?:public|protected|private)?\s*(?:static\s+)?(?:final\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)", re.M),
    "Kotlin": re.compile(r"^\s*(?:data\s+|sealed\s+|open\s+)?(?:class|interface|object|fun)\s+([A-Za-z_]\w*)", re.M),
    "Ruby": re.compile(r"^\s*(?:def|class|module)\s+([A-Za-z_][\w.:]*)", re.M),
    "PHP": re.compile(r"^\s*(?:abstract\s+|final\s+)?(?:function|class|interface|trait)\s+([A-Za-z_]\w*)", re.M),
    "C#": re.compile(r"^\s*(?:public|internal|private|protected)?\s*(?:static\s+|sealed\s+|abstract\s+|partial\s+)*(?:class|interface|record|enum|struct)\s+([A-Za-z_]\w*)", re.M),
}


def tracked_files(root: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
        files = [f for f in out.decode("utf-8", "replace").split("\0") if f]
    except Exception:
        files = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    return [f for f in files if not (set(Path(f).parts) & SKIP_PARTS) and not f.startswith(".git/")]


def detect_commands(root: Path, files: set[str]) -> dict[str, str]:
    cmds: dict[str, str] = {}
    if "package.json" in files:
        try:
            pkg = json.loads((root / "package.json").read_text())
            scripts = pkg.get("scripts", {}) or {}
            runner = "pnpm" if "pnpm-lock.yaml" in files else "yarn" if "yarn.lock" in files else "npm"
            cmds["install"] = {"pnpm": "pnpm install --frozen-lockfile", "yarn": "yarn install --frozen-lockfile",
                               "npm": "npm ci" if "package-lock.json" in files else "npm install"}[runner]
            for key in ("test", "lint", "typecheck", "build"):
                if key in scripts:
                    cmds[key] = f"{runner} run {key}" if runner != "npm" or key != "test" else "npm test"
            if "typecheck" not in cmds and "tsconfig.json" in files:
                cmds["typecheck"] = "npx tsc --noEmit"
        except Exception:
            pass
    if {"pyproject.toml", "setup.py", "requirements.txt"} & files:
        text = ""
        for f in ("pyproject.toml", "setup.cfg", "requirements.txt"):
            if f in files:
                text += (root / f).read_text(errors="ignore")
        if "requirements.txt" in files:
            cmds.setdefault("install", "pip install -r requirements.txt")
        elif "pyproject.toml" in files:
            cmds.setdefault("install", "pip install -e .")
        if "pytest" in text or any(f.startswith("tests/") for f in files):
            cmds.setdefault("test", "python -m pytest -q")
        if "ruff" in text or "ruff.toml" in files:
            cmds.setdefault("lint", "ruff check .")
        if "mypy" in text:
            cmds.setdefault("typecheck", "mypy .")
    if "go.mod" in files:
        cmds.setdefault("test", "go test ./...")
        cmds.setdefault("lint", "go vet ./...")
        cmds.setdefault("build", "go build ./...")
    if "Cargo.toml" in files:
        cmds.setdefault("test", "cargo test")
        cmds.setdefault("lint", "cargo clippy -- -D warnings")
        cmds.setdefault("build", "cargo build")
    if "pom.xml" in files:
        cmds.setdefault("test", "mvn -q test")
    if {"build.gradle", "build.gradle.kts"} & files:
        cmds.setdefault("test", "./gradlew test")
    if "composer.json" in files:
        cmds.setdefault("test", "vendor/bin/phpunit")
    if "Makefile" in files:
        mk = (root / "Makefile").read_text(errors="ignore")
        for key in ("test", "lint", "build"):
            if re.search(rf"^{key}:", mk, re.M):
                cmds.setdefault(key, f"make {key}")
    return cmds


def _modules(files: list[tuple[str, int]], max_files: int = 40, max_modules: int = 60,
             max_bytes: int = 250_000) -> list[dict[str, Any]]:
    """Group files into modules an analyst can read: a folder with too many files or too many bytes is
    split by subfolder, a flat one into consecutive parts; then the smallest neighbours are merged down
    to max_modules (never past max_bytes)."""
    groups: dict[str, list[tuple[str, int]]] = defaultdict(list)

    def key_for(path: str, depth: int) -> str:
        parts = Path(path).parts[:-1]
        return "/".join(parts[:depth]) if parts else "(root)"

    depth_of: dict[str, int] = {}
    for f, s in files:
        groups[key_for(f, 1)].append((f, s))
        depth_of[key_for(f, 1)] = 1

    def too_big(items: list[tuple[str, int]]) -> bool:
        return len(items) > max_files or sum(s for _, s in items) > max_bytes

    changed = True
    while changed:
        changed = False
        for k in list(groups):
            items = groups[k]
            d = depth_of.get(k, 1)
            if not too_big(items) or d >= 6 or k == "(root)":
                continue
            sub: dict[str, list] = defaultdict(list)
            for f, s in items:
                sub[key_for(f, d + 1)].append((f, s))
            if len(sub) == 1 and next(iter(sub)) == k:
                continue  # all files sit directly in this folder: chunked below
            del groups[k]  # one child folder only: descend into it (e.g. a/crates → a/crates/x)
            for nk, v in sub.items():
                groups[nk].extend(v)
                depth_of[nk] = d + 1
            changed = True
    mods = []
    for k, v in groups.items():
        if not too_big(v):
            mods.append({"path": k, "files": [f for f, _ in v], "bytes": sum(s for _, s in v)})
            continue
        # a flat folder too large for one analyst: consecutive parts, each within the limits
        parts: list[list[tuple[str, int]]] = [[]]
        for f, s in sorted(v):
            cur = parts[-1]
            if cur and (len(cur) >= max_files or sum(x for _, x in cur) + s > max_bytes):
                parts.append([])
            parts[-1].append((f, s))
        for i, part in enumerate(parts, 1):
            mods.append({"path": f"{k} [{i}/{len(parts)}]", "files": [f for f, _ in part],
                         "bytes": sum(s for _, s in part)})
    mods.sort(key=lambda m: m["path"])
    while len(mods) > max_modules:  # merge the two smallest neighbours
        i = min(range(len(mods) - 1), key=lambda j: mods[j]["bytes"] + mods[j + 1]["bytes"])
        if mods[i]["bytes"] + mods[i + 1]["bytes"] > max_bytes:
            break  # more modules rather than modules too large to read
        a, b = mods[i], mods.pop(i + 1)
        a["path"] = f"{a['path']} + {b['path']}"
        a["files"] += b["files"]
        a["bytes"] += b["bytes"]
    for n, m in enumerate(mods, 1):
        m["id"] = f"m{n:02d}"
        if len(m["files"]) > 120:
            m["files_note"] = f"{len(m['files'])} files; list truncated"
            m["files"] = m["files"][:120]
    return mods


def build(root: Path, symbol_budget: int = 30000) -> dict[str, Any]:
    files = tracked_files(root)
    fileset = set(files)
    sized: list[tuple[str, int]] = []
    lang = Counter()
    lines_total = 0
    symbol_lines: list[str] = []
    used = 0
    for f in files:
        p = root / f
        try:
            size = p.stat().st_size
        except OSError:
            continue
        language, is_code = language_of(p)
        if language:
            lang[language] += 1
        if is_code or language in ("YAML", "HTML", "CSS"):
            sized.append((f, size))
        if is_code and size < 300_000:
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            lines_total += text.count("\n")
            rx = SYMBOL_RX.get(language or "")
            if rx and used < symbol_budget:
                names = list(dict.fromkeys(rx.findall(text)))[:25]
                if names:
                    entry = f"{f}: {', '.join(names)}"
                    symbol_lines.append(entry)
                    used += len(entry)
    manifests = [m for m in MANIFESTS if m in fileset]
    top = Counter(Path(f).parts[0] if len(Path(f).parts) > 1 else "(root)" for f in files)
    return {
        "file_count": len(files),
        "code_lines": lines_total,
        "languages": dict(lang.most_common()),
        "manifests": manifests,
        "top_dirs": dict(top.most_common(40)),
        "commands": detect_commands(root, fileset),
        "symbols": "\n".join(symbol_lines) + ("\n… [symbol map truncated]" if used >= symbol_budget else ""),
        "modules": _modules(sized),
        "tree": "\n".join(files[:400]) + (f"\n… {len(files) - 400} more files" if len(files) > 400 else ""),
    }
