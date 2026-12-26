"""Agent tools (OpenAI function-calling format, translated by LiteLLM for every provider)."""
from __future__ import annotations

import asyncio
import fnmatch
import html
import ipaddress
import json
import os
import re
import shutil
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

from . import sandbox
from .skills import SkillRegistry

IGNORE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next",
               "target", ".mypy_cache", ".pytest_cache", ".tox", ".idea", ".gradle", "coverage"}


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    ws: Path | None
    read_roots: list[Path] = field(default_factory=list)
    write: bool = False
    exec: bool = False
    read: bool = True
    search: bool = False   # web_search only: queries go to the search API, never to a site the model picks
    web: bool = False      # web_search + fetch_url: only for steps without repository access
    web_quota: Callable[[str], None] | None = None  # called with "search" | "fetch"; raises when used up
    mock: bool = False     # simulated run: web tools return canned results
    skills: SkillRegistry | None = None
    allowed_skills: list[str] = field(default_factory=list)
    protect: list[str] = field(default_factory=list)
    sandbox_cfg: dict[str, Any] = field(default_factory=dict)
    sandboxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    command_timeout: int = 300
    max_output: int = 20000
    on_write: Callable[[str], None] | None = None
    on_read: Callable[[str, int, int, int], None] | None = None  # (path, first line, last line, total lines)
    http: Any = None       # connections.HttpGate: third-party API calls with injected credentials
    session: Any = None    # sandbox.Session: one container kept for the step (run_command without component)
    web_ask: Callable[[str], Any] | None = None  # server-side web (factory.webserver) for steps with the repository
    env_error: str | None = None  # set when the sandbox itself failed: the agent loop stops after this turn
    commands: list[dict[str, Any]] = field(default_factory=list)  # run_command log: evidence `cmd:<n>` (ledger)


def _fn(name: str, desc: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props, "required": required},
    }}


SPECS: dict[str, tuple[str, dict]] = {
    "list_dir": ("read", _fn("list_dir", "List files and directories. Paths are relative to the repository root.",
                             {"path": {"type": "string"}, "depth": {"type": "integer", "minimum": 1, "maximum": 3}},
                             ["path"])),
    "read_file": ("read", _fn("read_file", "Read a text file with line numbers. Use start_line to page through "
                              "long files (max 800 lines per call).",
                              {"path": {"type": "string"}, "start_line": {"type": "integer", "minimum": 1},
                               "max_lines": {"type": "integer", "minimum": 1, "maximum": 800}}, ["path"])),
    "search": ("read", _fn("search", "Search file contents with a regular expression (ripgrep syntax).",
                           {"pattern": {"type": "string"}, "path": {"type": "string"},
                            "glob": {"type": "string", "description": "file glob filter, e.g. *.py"},
                            "ignore_case": {"type": "boolean"}}, ["pattern"])),
    "find_files": ("read", _fn("find_files", "Find files by glob pattern, e.g. **/*.ts.",
                               {"pattern": {"type": "string"}}, ["pattern"])),
    "write_file": ("write", _fn("write_file", "Create or overwrite a file with the full content.",
                                {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"])),
    "edit_file": ("write", _fn("edit_file", "Replace one exact, unique occurrence of old_text with new_text.",
                               {"path": {"type": "string"}, "old_text": {"type": "string"},
                                "new_text": {"type": "string"}}, ["path", "old_text", "new_text"])),
    "run_command": ("exec", _fn("run_command", "Run a shell command in the sandbox at the repository root "
                                "(no network; git works read-only: status, diff, log). Use it for tests, linters and builds. If the project has components "
                                "(other stacks, e.g. a Rust daemon), pass `component` to run in that component's "
                                "image, from its directory; leave it empty for the main one.",
                                {"command": {"type": "string"}, "component": {"type": "string"},
                                 "timeout_s": {"type": "integer", "minimum": 5, "maximum": 1800}}, ["command"])),
    "read_skill": ("skill", _fn("read_skill", "Read a reference file of a loaded skill.",
                                {"skill": {"type": "string"}, "path": {"type": "string"}}, ["skill", "path"])),
    "web_search": ("search", _fn("web_search", "Search the web. Returns titles, URLs and snippets. Never put code, "
                              "secrets, file paths or internal names in the query.",
                              {"query": {"type": "string"},
                               "max_results": {"type": "integer", "minimum": 1, "maximum": 10}}, ["query"])),
    "fetch_url": ("web", _fn("fetch_url", "Fetch a public web page and return its text.",
                             {"url": {"type": "string"}}, ["url"])),
    "web_ask": ("webask", _fn("web_ask", "Ask the web a question (documentation, versions, error messages, APIs). "
                              "A separate model searches and reads pages and answers with its sources. Never put "
                              "code, secrets, file paths or internal names in the question.",
                              {"question": {"type": "string"}}, ["question"])),
    "list_connections": ("http", _fn("list_connections", "List the third-party API connections enabled for "
                                     "this step: id, kind, base URL, environment, whether writes are allowed, "
                                     "docs and whether an API description is loaded.", {}, [])),
    "api_spec": ("http", _fn("api_spec", "Page through the loaded API description (OpenAPI, Postman, OData "
                             "$metadata, WSDL, GraphQL) of a connection. Filter by path, summary or tag.",
                             {"connection": {"type": "string"}, "filter": {"type": "string"},
                              "offset": {"type": "integer", "minimum": 0}}, ["connection"])),
    "http_request": ("http", _fn(
        "http_request", "Call a third-party API through a configured connection. Credentials are added for "
        "you: never put tokens or passwords in the arguments. path is relative to the connection's base URL "
        "(absolute URLs only for hosts in its allow-list, e.g. a nextLink). GET/HEAD/OPTIONS are reads; "
        "writes are refused unless the connection is a sandbox with writes enabled, and then each one waits "
        "for a human approval. Ask for small pages ($top, limit, fields) to keep responses short.",
        {"connection": {"type": "string"},
         "method": {"type": "string", "enum": ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]},
         "path": {"type": "string"},
         "query": {"type": "string", "description": "query string without '?', e.g. $top=5&$select=id,name"},
         "body": {"type": "string", "description": "request body: JSON text, or raw text such as a SOAP envelope"},
         "headers": {"type": "string", "description": "extra non-auth headers, one 'Name: value' per line"},
         "purpose": {"type": "string", "description": "why you make this call (shown in the log and approvals)"}},
        ["connection", "method", "path", "purpose"])),
}


def specs_for(groups: list[str]) -> list[dict]:
    groups = list(groups) + (["search"] if "web" in groups else [])
    return [spec for _, (g, spec) in SPECS.items() if g in groups]


# -- path safety ---------------------------------------------------------------

def _resolve(ctx: ToolContext, p: str, for_write: bool = False) -> Path:
    if not p:
        p = "."
    path = Path(p)
    if not path.is_absolute():
        if ctx.ws is None:
            raise ToolError("no repository in this run")
        path = ctx.ws / path
    full = path.resolve()
    roots = [ctx.ws] if for_write else [ctx.ws, *ctx.read_roots]
    for r in roots:
        if r is not None and full.is_relative_to(r.resolve()):
            return full
    raise ToolError(f"path outside the allowed directories: {p}")


def _rel(ctx: ToolContext, full: Path) -> str:
    if ctx.ws and full.is_relative_to(ctx.ws.resolve()):
        return full.relative_to(ctx.ws.resolve()).as_posix() or "."
    return str(full)


def _protected(ctx: ToolContext, rel: str) -> bool:
    return any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch("/" + rel, "/" + pat) for pat in ctx.protect)


def _clip(ctx: ToolContext, text: str) -> str:
    if len(text) <= ctx.max_output:
        return text
    return text[: ctx.max_output] + f"\n… [truncated, {len(text) - ctx.max_output} more chars]"


# -- tool implementations --------------------------------------------------------

def t_list_dir(ctx: ToolContext, path: str = ".", depth: int = 1) -> str:
    root = _resolve(ctx, path)
    if not root.is_dir():
        raise ToolError(f"not a directory: {path}")
    lines: list[str] = []

    def walk(d: Path, level: int) -> None:
        try:
            entries = sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except PermissionError:
            return
        for e in entries:
            if len(lines) >= 500:
                return
            if e.name in IGNORE_DIRS:
                continue
            indent = "  " * level
            if e.is_dir():
                lines.append(f"{indent}{e.name}/")
                if level + 1 < depth:
                    walk(e, level + 1)
            else:
                try:
                    size = e.stat().st_size
                except OSError:
                    size = 0
                lines.append(f"{indent}{e.name}  ({size} B)")

    walk(root, 0)
    return "\n".join(lines) or "(empty)"


def t_read_file(ctx: ToolContext, path: str, start_line: int = 1, max_lines: int = 400) -> str:
    full = _resolve(ctx, path)
    if not full.is_file():
        raise ToolError(f"not a file: {path}")
    if full.stat().st_size > 5_000_000:
        raise ToolError("file too large (>5 MB)")
    text = full.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    start = max(1, int(start_line))
    n = min(800, max(1, int(max_lines)))
    chunk = lines[start - 1: start - 1 + n]
    body = "\n".join(f"{i:>6}| {line}" for i, line in enumerate(chunk, start))
    end = start - 1 + len(chunk)
    more = f"\n[lines {start}-{end} of {len(lines)}; continue with start_line={end + 1}]" if end < len(lines) else ""
    whole = f"{_rel(ctx, full)} ({len(lines)} lines)\n{body}{more}"
    out = _clip(ctx, whole)
    if ctx.on_read:
        # what the model actually saw: a clipped output stops before `end`
        seen = end if out == whole else start - 1 + max(0, out.count("\n") - 1)
        ctx.on_read(_rel(ctx, full), start, max(start - 1, min(end, seen)), len(lines))
    return out


async def t_search(ctx: ToolContext, pattern: str, path: str = ".", glob: str | None = None,
                   ignore_case: bool = False) -> str:
    root = _resolve(ctx, path)
    rg = shutil.which("rg")
    if rg:
        args = [rg, "--line-number", "--no-heading", "--color", "never", "--max-count", "20",
                "--max-columns", "300", "-e", pattern]
        if ignore_case:
            args.append("-i")
        if glob:
            args += ["--glob", glob]
        args.append(str(root))
        from . import procs
        base = str(ctx.ws.resolve()) + os.sep if ctx.ws else ""
        for attempt in range(2):
            proc = await procs.spawn(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err, timed_out = await procs.communicate(proc, 60)
            if timed_out:
                raise ToolError("search timed out: use a narrower pattern or glob")
            msg = err.decode("utf-8", "replace")
            # look-around and backreferences need the PCRE2 engine: switch to it instead of failing
            if proc.returncode == 2 and attempt == 0 and "--pcre2" in msg and "regex parse error" in msg:
                args.insert(1, "--pcre2")
                continue
            break
        if proc.returncode not in (0, 1):
            if base:
                msg = msg.replace(base, "").replace(base.rstrip(os.sep), ".")
            raise ToolError(msg[:500])
        lines = out.decode("utf-8", "replace").splitlines()
        lines = [ln[len(base):] if base and ln.startswith(base) else ln for ln in lines]
    else:
        rx = re.compile(pattern, re.I if ignore_case else 0)
        lines = []
        for f in root.rglob(glob or "*"):
            if any(part in IGNORE_DIRS for part in f.parts) or not f.is_file():
                continue
            try:
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        lines.append(f"{_rel(ctx, f)}:{i}:{line[:300]}")
            except OSError:
                continue
            if len(lines) > 300:
                break
    if not lines:
        return "no matches"
    extra = f"\n… {len(lines) - 200} more matches" if len(lines) > 200 else ""
    return _clip(ctx, "\n".join(lines[:200]) + extra)


def t_find_files(ctx: ToolContext, pattern: str) -> str:
    if ctx.ws is None:
        raise ToolError("no repository in this run")
    out = []
    for f in sorted(ctx.ws.glob(pattern)):
        if any(part in IGNORE_DIRS for part in f.relative_to(ctx.ws).parts):
            continue
        out.append(_rel(ctx, f.resolve()))
        if len(out) >= 500:
            break
    return "\n".join(out) or "no files"


def t_write_file(ctx: ToolContext, path: str, content: str) -> str:
    full = _resolve(ctx, path, for_write=True)
    rel = _rel(ctx, full)
    if _protected(ctx, rel):
        raise ToolError(f"{rel} is write-protected by the factory limits")
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    if ctx.on_write:
        ctx.on_write(rel)
    return f"wrote {rel} ({len(content)} chars)"


def t_edit_file(ctx: ToolContext, path: str, old_text: str, new_text: str) -> str:
    full = _resolve(ctx, path, for_write=True)
    rel = _rel(ctx, full)
    if _protected(ctx, rel):
        raise ToolError(f"{rel} is write-protected by the factory limits")
    if not full.is_file():
        raise ToolError(f"not a file: {path}")
    text = full.read_text(encoding="utf-8", errors="replace")
    n = text.count(old_text)
    if n != 1:
        raise ToolError(f"old_text must occur exactly once, found {n} times")
    full.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
    if ctx.on_write:
        ctx.on_write(rel)
    return f"edited {rel}"


ENV_UNAVAILABLE = ("ENVIRONMENT UNAVAILABLE: the sandbox cannot run commands ({}). This is not a problem in the "
                   "code and no command will work in this step: do not try workarounds. End your turn now with a "
                   "one-line note.")


async def t_run_command(ctx: ToolContext, command: str, timeout_s: int | None = None,
                        component: str | None = None) -> str:
    if ctx.ws is None:
        raise ToolError("no repository in this run")
    timeout = min(int(timeout_s or ctx.command_timeout), 1800)
    cfg = ctx.sandbox_cfg
    if component:
        if component not in ctx.sandboxes:
            names = ", ".join(n for n in ctx.sandboxes if n) or "none"
            raise ToolError(f"unknown component {component} (components: {names})")
        cfg = ctx.sandboxes[component]
    if ctx.session is not None and not component:
        res = await ctx.session.run(command, timeout=timeout, max_output=ctx.max_output)
    else:
        res = await sandbox.run(command, ctx.ws, cfg, timeout=timeout, max_output=ctx.max_output)
    if res.get("env_error"):
        ctx.env_error = res["env_error"]
        raise ToolError(ENV_UNAVAILABLE.format(res["env_error"][-300:]))
    from .ledger import record
    record(ctx.commands, command, res)
    status = "timed out" if res["timed_out"] else f"exit code {res['code']}"
    return f"[cmd {len(ctx.commands)}] [{status}]\n{res['output']}"


def t_read_skill(ctx: ToolContext, skill: str, path: str) -> str:
    if skill not in ctx.allowed_skills or not ctx.skills:
        raise ToolError(f"skill {skill} is not loaded for this step")
    p = ctx.skills.resolve_file(skill, path)
    return _clip(ctx, p.read_text(encoding="utf-8", errors="replace"))


def _mock_web(ctx: ToolContext) -> bool:
    from .config import mock_enabled
    return ctx.mock or mock_enabled()


async def t_web_search(ctx: ToolContext, query: str, max_results: int = 6) -> str:
    import httpx

    if ctx.web_quota:
        ctx.web_quota("search")
    n = min(10, max(1, int(max_results)))
    if _mock_web(ctx):  # simulated runs never spend search credits
        return json.dumps([{"title": f"[mock] result for {query[:60]}", "url": "https://example.org/mock",
                            "snippet": "simulated search result"}], indent=1)
    async with httpx.AsyncClient(timeout=30) as client:
        if os.environ.get("TAVILY_API_KEY"):
            r = await client.post("https://api.tavily.com/search", json={
                "api_key": os.environ["TAVILY_API_KEY"], "query": query, "max_results": n})
            r.raise_for_status()
            items = [{"title": x.get("title"), "url": x.get("url"), "snippet": (x.get("content") or "")[:500]}
                     for x in r.json().get("results", [])]
        elif os.environ.get("BRAVE_API_KEY"):
            r = await client.get("https://api.search.brave.com/res/v1/web/search",
                                 params={"q": query, "count": n},
                                 headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"],
                                          "Accept": "application/json"})
            r.raise_for_status()
            items = [{"title": x.get("title"), "url": x.get("url"), "snippet": (x.get("description") or "")[:500]}
                     for x in r.json().get("web", {}).get("results", [])]
        else:
            raise ToolError("no web search backend: set TAVILY_API_KEY or BRAVE_API_KEY")
    return json.dumps(items, ensure_ascii=False, indent=1)


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified:
            return False
    return True


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>|</tr>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
    return re.sub(r"\n\s*\n+", "\n\n", raw).strip()


async def t_fetch_url(ctx: ToolContext, url: str) -> str:
    import httpx

    if ctx.web_quota:
        ctx.web_quota("fetch")
    if _mock_web(ctx):
        return f"URL: {url}\nStatus: 200\n\n[mock] simulated page text"
    current = url
    async with httpx.AsyncClient(timeout=30, follow_redirects=False,
                                 headers={"User-Agent": "aiFactory-research/0.1"}) as client:
        for _ in range(4):
            u = urlparse(current)
            if u.scheme not in ("http", "https") or not u.hostname:
                raise ToolError("only public http(s) URLs")
            ok = await asyncio.to_thread(_public_host, u.hostname)
            if not ok:
                raise ToolError("blocked: private or unresolvable address")
            r = await client.get(current)
            if r.is_redirect and r.headers.get("location"):
                current = urljoin(current, r.headers["location"])
                continue
            break
        else:
            raise ToolError("too many redirects")
    ctype = r.headers.get("content-type", "")
    if not any(t in ctype for t in ("text/", "json", "xml")):
        raise ToolError(f"unsupported content type {ctype}")
    text = r.text[:2_000_000]
    if "html" in ctype:
        text = html_to_text(text)
    limit = min(ctx.max_output, 40000)
    return f"URL: {current}\nStatus: {r.status_code}\n\n" + (text[:limit] + ("\n… [truncated]" if len(text) > limit else ""))


def _gate(ctx: ToolContext) -> Any:
    if ctx.http is None:
        raise ToolError("no connections are enabled for this step")
    return ctx.http


def t_list_connections(ctx: ToolContext) -> str:
    return json.dumps(_gate(ctx).describe(), ensure_ascii=False, indent=1)


def t_api_spec(ctx: ToolContext, connection: str, filter: str = "", offset: int = 0) -> str:  # noqa: A002
    from . import apispec
    from . import connections as CN

    _gate(ctx)._conn(connection)
    s = CN.spec_ops(connection)
    if not s:
        raise ToolError(f"no API description loaded for {connection}: explore with http_request "
                        "(OData services publish $metadata, many REST APIs /openapi.json or /swagger.json)")
    return _clip(ctx, apispec.page(s, filter, int(offset)))


async def t_http_request(ctx: ToolContext, connection: str, method: str, path: str, purpose: str = "",
                         query: Any = None, body: Any = None, headers: Any = None) -> str:
    from urllib.parse import parse_qsl

    if isinstance(query, str):
        query = dict(parse_qsl(query.lstrip("?"), keep_blank_values=True)) if query.strip() else None
    elif query is not None and not isinstance(query, dict):
        raise ToolError("query must be a query string")
    if isinstance(headers, str):
        hd: dict[str, str] = {}
        for line in headers.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                hd[k.strip()] = v.strip()
        headers = hd
    if isinstance(body, str) and body.strip()[:1] in ("{", "["):
        try:
            body = json.loads(body)
        except ValueError:
            pass
    elif isinstance(body, str) and not body.strip():
        body = None
    try:
        return await _gate(ctx).request(connection, method, path, query, body, headers, purpose)
    except (PermissionError, RuntimeError) as e:
        raise ToolError(str(e)) from e


async def t_web_ask(ctx: ToolContext, question: str) -> str:
    if ctx.web_ask is None:
        raise ToolError("web access is not enabled for this step")
    return await ctx.web_ask(question)


async def execute(ctx: ToolContext, name: str, arguments: str) -> tuple[str, bool]:
    """Run a tool. Returns (output, is_error)."""
    spec = SPECS.get(name)
    if not spec:
        return f"error: unknown tool {name}", True
    group = spec[0]
    allowed = {"read": ctx.read, "skill": bool(ctx.allowed_skills), "write": ctx.write,
               "exec": ctx.exec, "search": ctx.search or ctx.web, "web": ctx.web, "http": ctx.http is not None,
               "webask": ctx.web_ask is not None}
    if not allowed.get(group):
        return f"error: tool {name} is not enabled for this step", True
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
    except Exception as e:
        return f"error: invalid JSON arguments: {e}", True
    fn = {
        "list_dir": t_list_dir, "read_file": t_read_file, "search": t_search, "find_files": t_find_files,
        "write_file": t_write_file, "edit_file": t_edit_file, "run_command": t_run_command,
        "read_skill": t_read_skill, "web_search": t_web_search, "fetch_url": t_fetch_url,
        "list_connections": t_list_connections, "api_spec": t_api_spec, "http_request": t_http_request,
        "web_ask": t_web_ask,
    }[name]
    try:
        out = fn(ctx, **args)
        if asyncio.iscoroutine(out):
            out = await out
        return str(out), False
    except TypeError as e:
        return f"error: bad arguments for {name}: {e}", True
    except (ToolError, FileNotFoundError, PermissionError, ValueError) as e:
        return f"error: {e}", True
    except Exception as e:  # network errors etc.
        return f"error: {type(e).__name__}: {str(e)[:500]}", True
