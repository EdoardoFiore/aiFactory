"""The factory's tools for the overseer: questions to the user, projects, demos, screenshots, autonomy, budget,
delivery. One ToolBox per conversation turn; the real engine exposes its methods as an in-process MCP server,
the simulated one calls them directly."""
from __future__ import annotations

import base64
import json
import re
import shlex
import time
from pathlib import Path
from typing import Any, Callable

from .. import projects as P
from .. import workspace as W
from ..budget import start_of_day
from ..config import DATA_DIR, limits_config
from . import store
from .devbox import DevBox, docker

BROWSER_BASE = "mcr.microsoft.com/playwright:v1.55.0-noble"
BROWSER_IMAGE = "aifactory-browser:1.55.0"
SLUG_RX = re.compile(r"[^a-z0-9]+")

SHOT_JS = r"""
const { chromium } = require('playwright');
(async () => {
  const [url, out, w, h, full] = process.argv.slice(-5);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: +w, height: +h } });
  const errors = [];
  p.on('pageerror', e => errors.push(String(e).slice(0, 300)));
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
  let status = 0;
  try { const r = await p.goto(url, { waitUntil: 'networkidle', timeout: 45000 }); status = r ? r.status() : 0; }
  catch (e) { errors.push('navigation: ' + String(e).slice(0, 300)); }
  await p.waitForTimeout(800);
  await p.screenshot({ path: out, fullPage: full === '1', type: 'jpeg', quality: 70 });
  const title = await p.title().catch(() => '');
  console.log(JSON.stringify({ status, title, errors: errors.slice(0, 10) }));
  await b.close();
})();
"""


def slug(name: str) -> str:
    return SLUG_RX.sub("-", name.lower()).strip("-")[:40] or "progetto"


class ToolBox:
    """What the overseer can do beyond reading, editing and running commands. `svc` is the Overseer (for the
    conversation state, the database and the events)."""

    def __init__(self, svc: Any, cid: str):
        self.svc, self.cid = svc, cid

    # -- helpers ---------------------------------------------------------------------------------------------
    def conv(self) -> dict[str, Any]:
        return store.load(self.cid)

    def _update(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        return self.svc.update_conv(self.cid, fn)

    @property
    def box(self) -> DevBox:
        return self.svc.box(self.cid)

    def mounts(self, conv: dict[str, Any] | None = None) -> list[Path]:
        conv = conv or self.conv()
        m = [store.cdir(self.cid) / "scratch"]
        if conv.get("workspace"):
            m.append(Path(conv["workspace"]))
        proj = self.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
        if proj and (Path(proj["path"]) / ".git").is_dir():
            m.append(Path(proj["path"]) / ".git")  # the worktree's git directory: git works in the box
        return m

    async def ensure_workspace(self) -> str | None:
        """The conversation's worktree, back on its branch if it went missing (a cleanup, a crash): the work is in
        the branch's commits; what was never committed (node_modules, local databases) has to be rebuilt."""
        conv = self.conv()
        ws, branch = conv.get("workspace"), conv.get("branch")
        if not ws or Path(ws).is_dir() or not branch:
            return None
        proj = self.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
        if not proj:
            return "the conversation's project is no longer registered"
        repo = Path(proj["path"])
        await W.git("worktree", "prune", cwd=repo, check=False)
        try:
            await W.git("worktree", "add", ws, branch, cwd=repo)
        except Exception as e:  # noqa: BLE001 - reported to the agent
            return f"could not restore the worktree: {e}"
        await self.box.stop()  # its bind mount points at the removed directory: start it again on the new one
        self._update(lambda c: c.update(demo=None))
        self._update(lambda c: store.add_item(c, "error", text="La copia di lavoro era stata rimossa: ripristinata "
                                              f"dal branch {branch} (da reinstallare le dipendenze)."))
        return "restored"

    async def ensure_box(self) -> str | None:
        conv = self.conv()
        proj = self.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
        image = ((proj or {}).get("settings") or {}).get("devbox_image") or None
        others = [Path(p["path"]) for p in self.svc.db.list_projects() if p["id"] != conv.get("project_id")]
        return await self.box.ensure(self.mounts(conv), image, others)

    def workdir(self) -> str:
        conv = self.conv()
        return conv.get("workspace") or str(store.cdir(self.cid) / "scratch")

    # -- questions -------------------------------------------------------------------------------------------
    def ask_user(self, intro: str, questions: list[dict[str, Any]]) -> str:
        qs = []
        for i, q in enumerate(questions or []):
            if not isinstance(q, dict) or not str(q.get("question") or "").strip():
                continue
            opts = [str(o)[:200] for o in (q.get("options") or []) if str(o).strip()][:8]
            rec = str(q.get("recommended") or "")
            qs.append({"id": str(q.get("id") or f"q{i + 1}")[:40], "question": str(q["question"])[:600],
                       "options": opts, "recommended": rec if rec in opts else (opts[0] if opts else ""),
                       "multiple": bool(q.get("multiple")), "why": str(q.get("why") or "")[:300]})
        if not qs:
            return "error: no valid question (each needs `question`; options are optional)"

        def add(c: dict[str, Any]) -> None:
            store.add_item(c, "card", card="questions", intro=str(intro or "")[:2000], questions=qs[:12],
                           answered=False)
        self._update(add)
        return ("The questions are shown to the user as a card. End your turn now with at most one short "
                "sentence: the answers arrive as the user's next message.")

    # -- projects --------------------------------------------------------------------------------------------
    def project_list(self) -> str:
        out = []
        for p in self.svc.db.list_projects():
            out.append({"id": p["id"], "name": p["name"], "path": p["path"]})
        return json.dumps(out, ensure_ascii=False)

    async def project_create(self, name: str, description: str = "") -> str:
        conv = self.conv()
        if conv.get("project_id"):
            return "error: this conversation already works on a project; start a new conversation for another one"
        base = DATA_DIR / "repos"
        s, n = slug(name), 1
        path = base / s
        while path.exists():
            n += 1
            path = base / f"{s}-{n}"
        path.mkdir(parents=True)
        (path / "README.md").write_text(f"# {name}\n\n{description.strip()}\n", encoding="utf-8")
        await W.git("init", "-q", "-b", "main", cwd=path)
        await W.git("add", "-A", cwd=path)
        await W.git(*W.GIT_ID, "commit", "-q", "-m", "Initial commit", cwd=path)
        proj = P.register(self.svc.db, name, str(path), {})
        return await self.project_open(proj["id"], None, created=True)

    async def project_open(self, project_id: str, base_branch: str | None = None, created: bool = False) -> str:
        proj = self.svc.db.get_project(project_id)
        if not proj:
            return f"error: unknown project {project_id} (see project_list)"
        conv = self.conv()
        if conv.get("project_id") and conv["project_id"] != project_id:
            return "error: this conversation already works on another project; start a new conversation"
        if not conv.get("workspace"):
            ws = await W.create(f"ov-{self.cid}", Path(proj["path"]), "write", base_branch or None)

            def set_ws(c: dict[str, Any]) -> None:
                c.update(project_id=project_id, workspace=str(ws["ws"]), branch=ws["branch"],
                         base=ws["base_commit"], project_created=created)
                store.add_item(c, "project", project_id=project_id, name=proj["name"], branch=ws["branch"],
                               created=created)
            self._update(set_ws)
        conv = self.conv()
        err = await self.ensure_box()
        return json.dumps({"project": proj["name"], "project_id": project_id, "workspace": conv["workspace"],
                           "branch": conv["branch"], "repository": proj["path"],
                           "dev_box": "ready" if not err else f"error: {err}",
                           "note": "Work in the workspace (it is a git worktree on its own branch). Commands run in "
                                   "the dev box with the workspace at the same path; git works there."},
                          ensure_ascii=False)

    # -- demo ------------------------------------------------------------------------------------------------
    async def demo(self, port: int, command: str = "", path: str = "/") -> str:
        err = await self.ensure_box()
        if err:
            return f"error: {err}"
        wd = self.workdir()
        log = f"/tmp/aifactory-demo-{port}.log"
        if command:
            await self.box.exec(f"pkill -f {shlex.quote(command)} 2>/dev/null; true", wd, timeout=30)
            await self.box.start_server(command, port, wd, log)
        ok, status = await self.box.wait_http(port, path or "/", timeout=300 if command else 20)
        _, tail = await self.box.exec(f"tail -n 40 {log} 2>/dev/null", timeout=30)
        if not ok:
            return (f"error: nothing answers on port {port} inside the dev box (last probe: {status or 'none'}). "
                    f"Log {log}:\n{tail[-3000:]}")
        url = await self.box.expose(port)
        demo = {"url": url, "port": port, "command": command, "path": path or "/", "cwd": wd, "at": time.time()}

        def rec(c: dict[str, Any]) -> None:
            if command or not (c.get("demo") or {}).get("command"):
                c["demo"] = demo
            else:  # exposing again what an earlier call started: keep its command for restarts
                c["demo"] = {**c["demo"], "url": url, "port": port}
            store.add_item(c, "demo", url=url.rstrip("/") + (path or "/"), port=port)
        self._update(rec)
        return json.dumps({"url": url.rstrip("/") + (path or "/"), "http_status": status,
                           "note": "The user opens this URL. Use the screenshot tool to look at pages.",
                           "log_tail": tail[-1500:]}, ensure_ascii=False)

    async def demo_stop(self) -> str:
        await self.box.unexpose()
        self._update(lambda c: c.update(demo=None))
        return "demo stopped (the server process keeps running in the dev box until you stop it)"

    # -- screenshots -----------------------------------------------------------------------------------------
    async def _browser(self) -> str | None:
        code, _ = await docker("image", "inspect", BROWSER_IMAGE, timeout=30)
        if code == 0:
            return None
        dockerfile = (f"FROM {BROWSER_BASE}\nRUN npm i -g playwright@1.55.0 >/dev/null 2>&1\n"
                      "ENV NODE_PATH=/usr/lib/node_modules\n")
        code, out = await docker("build", "-t", BROWSER_IMAGE, "--label", "aifactory=1", "-",
                                 timeout=1800, data=dockerfile.encode())
        return None if code == 0 else f"browser image: {out[-500:]}"

    async def screenshot(self, path: str = "/", width: int = 1366, height: int = 860, full_page: bool = False,
                         port: int | None = None) -> list[dict[str, Any]]:
        conv = self.conv()
        demo = conv.get("demo") or {}
        port = int(port or demo.get("port") or 0)
        if not port:
            return [{"type": "text", "text": "error: no demo running: start one with the demo tool first"}]
        err = await self._browser()
        if err:
            return [{"type": "text", "text": f"error: {err}"}]
        shots = store.cdir(self.cid) / "shots"
        shots.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000)}.jpg"
        url = f"http://dev:{port}/{str(path or '/').lstrip('/')}"
        code, out = await docker("run", "--rm", "--network", self.box.net, "-v", f"{shots}:/out",
                                 "--label", "aifactory=1", "--ipc=host", BROWSER_IMAGE, "node", "-e", SHOT_JS,
                                 url, f"/out/{name}", str(int(width)), str(int(height)), "1" if full_page else "0",
                                 timeout=180)
        f = shots / name
        if code or not f.exists():
            return [{"type": "text", "text": f"error: screenshot failed: {out[-1200:]}"}]
        info = out.strip().splitlines()[-1] if out.strip() else "{}"
        self._update(lambda c: store.add_item(c, "shot", file=name, path=path or "/", width=width,
                                              full_page=bool(full_page)))
        data = base64.b64encode(f.read_bytes()).decode()
        return [{"type": "image", "data": data, "mimeType": "image/jpeg"},
                {"type": "text", "text": f"{url} ({width}x{height}{', full page' if full_page else ''}): {info}"}]

    # -- autonomy, budget, delivery --------------------------------------------------------------------------
    def set_autonomy(self, mode: str, note: str = "") -> str:
        if mode not in store.AUTONOMY:
            return f"error: mode is one of {', '.join(store.AUTONOMY)}"

        def upd(c: dict[str, Any]) -> None:
            c["autonomy"] = mode
            store.add_item(c, "autonomy", mode=mode, note=str(note)[:300])
        self._update(upd)
        return f"autonomy: {mode}"

    def budget(self) -> str:
        conv = self.conv()
        g = limits_config().get("global") or {}
        return json.dumps({"conversation_spent_usd": round(conv.get("spent") or 0, 3),
                           "conversation_max_usd": conv.get("max_usd"),
                           "today_all_usd": round(self.svc.db.spend_since(start_of_day()), 3),
                           "daily_cap_usd": g.get("daily_usd")})

    def deliver(self, summary: str, checks: list[str] | None = None, open_points: list[str] | None = None) -> str:
        def add(c: dict[str, Any]) -> None:
            store.add_item(c, "delivery", summary=str(summary)[:12000], checks=[str(x)[:300] for x in checks or []][:30],
                           open_points=[str(x)[:300] for x in open_points or []][:20], branch=c.get("branch"),
                           demo=(c.get("demo") or {}).get("url"), spent=round(c.get("spent") or 0, 3))
        self._update(add)
        return "delivery card shown to the user. Close your turn with one short sentence."
