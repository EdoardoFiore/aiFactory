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
from asyncio import sleep as asyncio_sleep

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
        st = (proj or {}).get("settings") or {}
        image = st.get("devbox_image") or None
        if not image:
            from .devbox import image_for
            image = image_for(st.get("sandbox_image") or self.detected().get("sandbox_image"))
        others = [Path(p["path"]) for p in self.svc.db.list_projects() if p["id"] != conv.get("project_id")]
        err = await self.box.ensure(self.mounts(conv), image, others)
        if err:
            return err
        spec = self.env_spec()
        if spec and (not self.box.env_file.is_file()
                     or {s["name"] for s in spec.get("services") or []} - set(self.box.services_running())):
            _, err = await self.box.services_up(spec)  # the confirmed environment: commands and checks see it
            if err:
                return f"backing services of the project's environment: {err}"
        return None

    def detected(self) -> dict[str, Any]:
        """What detect.py suggests for the conversation's workspace (runtime image, install and check commands)."""
        if getattr(self, "_detected", None) is None:
            from ..detect import detect
            ws = self.conv().get("workspace")
            try:
                self._detected = (detect(ws).get("suggestions") or {}) if ws and Path(ws).is_dir() else {}
            except Exception:  # noqa: BLE001 - nothing detected
                self._detected = {}
        return self._detected

    # -- environment (backing services, test variables) ----------------------------------------------------------
    def env_spec(self) -> dict[str, Any] | None:
        conv = self.conv()
        if not conv.get("project_id"):
            return None
        from .. import projectdata
        return projectdata.get(conv["project_id"], "environment")

    def _env_found(self) -> dict[str, Any] | None:
        from .. import environment
        conv = self.conv()
        root = conv.get("workspace")
        if not root and conv.get("project_id"):
            root = (self.svc.db.get_project(conv["project_id"]) or {}).get("path")
        return environment.describe(root) if root and Path(root).is_dir() else None

    async def environment(self, action: str = "show") -> str:
        """show | up | down | propose: the project's environment (environment.py)."""
        from .. import environment
        if action == "propose":
            return await self.request_action("environment", {}, "Ambiente del progetto da confermare")
        if action == "down":
            await self.box.services_down()
            return "backing services stopped"
        found = self._env_found()
        if action == "up":
            spec = self.env_spec() or found
            if not spec:
                return "error: no project open"
            err = await self.ensure_box()
            if err:
                return f"error: {err}"
            env, err = await self.box.services_up({k: v for k, v in spec.items() if k != "files"})
            if err:
                return f"error: {err}"
            return json.dumps({"services": [s["name"] for s in spec.get("services") or []],
                               "variables": sorted(env), "seed": spec.get("seed") or [],
                               "note": "Every command in the dev box now has these variables; each service is reachable "
                                       "by its name. Run the seed commands yourself if the demo needs data. Not "
                                       "confirmed yet: propose it so it is used for the checks and committed."
                                       if not self.env_spec() else "The confirmed environment."}, ensure_ascii=False)
        conf = self.env_spec()
        return json.dumps({"confirmed": conf and environment.summary(conf),
                           "found": found and environment.summary(found),
                           "proposed_files": sorted((found or {}).get("files") or {}),
                           "running": self.box.services_running()}, ensure_ascii=False)

    # -- deploy target and install trial -------------------------------------------------------------------------
    def deploy_target(self) -> dict[str, Any] | None:
        conv = self.conv()
        if not conv.get("project_id"):
            return None
        from .. import projectdata
        return projectdata.get(conv["project_id"], "deploy")

    async def deploy(self, action: str = "show", target: str = "", why: str = "") -> str:
        """show | set (the target the user chose, with why) | trial (the install trial of the last commit now)."""
        from .. import deploy as D
        conv = self.conv()
        if not conv.get("project_id"):
            return "error: no project open"
        root = conv.get("workspace") or (self.svc.db.get_project(conv["project_id"]) or {}).get("path")
        if action == "set":
            if target not in D.TARGETS:
                return f"error: target is one of {', '.join(D.TARGETS)} (the list is a starting point: other = say what)"
            rec = D.record(conv["project_id"], type=target, why=str(why)[:1500], at=time.time(), by="conversation " + self.cid)
            self._update(lambda c: store.add_item(c, "deploy", what="target", target=target, why=str(why)[:400]))
            return json.dumps({"recorded": rec, "next": "Before the first delivery run the `package` task with the "
                               "target and its constraints; the factory then tries the installation at every delivery."},
                              ensure_ascii=False)
        if action == "trial":
            head = await self._head()
            if not head or not root:
                return "error: no commit to try"
            r = await self._deploy_trial(head)
            return D.summary(r)
        rec = self.deploy_target()
        m = D.manifest(root) if root else None
        return json.dumps({"target": rec, "detected": D.detect(root) if root else None, "targets": {
            k: v["label"] + " — " + v["hint"] for k, v in D.TARGETS.items()},
            "manifest": m, "manifest_problems": D.check_manifest(m, Path(root)) if root and m else None,
            "last_trial": D.summary((rec or {}).get("last_trial"))}, ensure_ascii=False, default=str)[:20000]

    async def _deploy_trial(self, head: str) -> dict[str, Any]:
        from .. import deploy as D
        conv = self.conv()
        lines: list[str] = []
        r = await D.trial(Path(conv["workspace"]), head, conv.get("project_id"), log=lines.append)
        D.record(conv["project_id"], last_trial=r)
        self._update(lambda c: (c.update(deploy_trial=r),
                                store.add_item(c, "deploy", what="trial", ok=r.get("ok"), head=head, mode=r.get("mode"),
                                               steps=[{"name": x["name"], "ok": x["ok"]} for x in r.get("steps") or []],
                                               seconds=r.get("seconds"))))
        return r

    # -- external demo environment (SSH, run by the factory) ---------------------------------------------------
    async def demo_env(self, action: str = "list", env: str = "", command: str = "", path: str = "/") -> str:
        """list | sync | run (a declared command) | exec (free command, disposable servers in agent mode) | logs |
        check | snapshot | restore | deploy (a card: sync and the declared deploy after the user's yes)."""
        from .. import demoenv as DE
        conv = self.conv()
        envs = DE.list_all(conv.get("project_id"))
        if action == "list":
            return json.dumps([{k: e.get(k) for k in ("id", "name", "host", "url", "mode", "disposable", "kind", "project_id")}
                               | {"commands": sorted(e.get("commands") or {}), "snapshot": sorted(e.get("snapshot") or {}),
                                  "ready": e["key"] and e["pinned"]} for e in envs], ensure_ascii=False) if envs else \
                "no demo environment declared: the user adds one in Impostazioni → Ambienti demo (SSH key by the factory)"
        e = next((x for x in envs if x["id"] == env), envs[0] if len(envs) == 1 and not env else None)
        if not e:
            return "error: name the environment (`env`: its id, see list)"
        if not (e["key"] and e["pinned"]):
            return "error: the environment is not ready (the user generates the key and confirms the server's fingerprint)"
        if action == "check":
            return json.dumps(DE.check(e, path), ensure_ascii=False)
        if action == "deploy":
            return await self.request_action("demo_deploy", {"env": e["id"]}, command or "Pubblicazione sull'ambiente demo")
        used = int(conv.get("demoenv_calls") or 0)
        if not DE.counter_ok(used, e):
            return f"error: this conversation used its {e.get('max_commands')} calls to the environment"
        t0 = time.time()
        if action == "sync":
            head = await self._head()
            if not head or not conv.get("workspace"):
                return "error: no commit to sync"
            code, out = await DE.sync(e, Path(conv["workspace"]), head)
            what = f"sync {head[:10]}"
        elif action == "run":
            code, out = await DE.run_named(e, command)
            what = command
        elif action == "logs":
            code, out = await DE.run_named(e, "logs")
            what = "logs"
        elif action == "exec":
            code, out = await DE.run_free(e, command)
            what = f"$ {command[:200]}"
        elif action in ("snapshot", "restore"):
            code, out = await DE.snapshot(e, "create" if action == "snapshot" else "restore")
            what = action
        else:
            return "error: action is one of list, sync, run, exec, logs, check, snapshot, restore, deploy"
        secs = round(time.time() - t0, 1)
        self._update(lambda c: (c.update(demoenv_calls=int(c.get("demoenv_calls") or 0) + 1),
                                store.add_item(c, "remote", env=e.get("name") or e["host"], what=what, code=code,
                                               tail=out[-1500:], seconds=secs)))
        self.svc.bus.publish(None, "log", None, message=f"ambiente demo {e.get('name') or e['host']}: {what} → exit {code}")
        return json.dumps({"exit": code, "output": out[-6000:], "seconds": secs,
                           "calls_left": int(e.get("max_commands") or 60) - used - 1}, ensure_ascii=False)

    def _deploy_brief(self) -> str:
        rec = self.deploy_target()
        if rec and rec.get("type"):
            t = (rec.get("last_trial") or {})
            return (f"target {rec['type']} (decided: {rec.get('why') or '-'})" + (
                f"; last install trial {'OK' if t.get('ok') else 'FAILED'} on {str(t.get('ref'))[:10]}" if t else
                "; no install trial yet: run the package task before the first delivery"))
        from .. import deploy as D
        root = self.conv().get("workspace")
        d = D.detect(root) if root else {}
        return ("not decided" + (f"; the repository suggests {d['type']} ({d['why']}): confirm it with the user, then "
                                 "deploy set" if d.get("type") else ": ask the user where the product goes (deploy set)"))

    def _env_brief(self) -> str:
        from .. import environment
        conf = self.env_spec()
        if conf:
            return "confirmed: " + environment.summary(conf).splitlines()[0]
        found = self._env_found()
        if not found:
            return "none"
        return ("not confirmed; found: " + environment.summary(found).splitlines()[0]
                + (" (propose it with the environment tool when the app needs its services)" if found.get("services") else ""))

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
                           "knowledge": self.knowledge(proj),
                           "environment": self._env_brief(),
                           "deploy": self._deploy_brief(),
                           "note": "Work in the workspace (it is a git worktree on its own branch). Commands run in "
                                   "the dev box with the workspace at the same path; git works there. Read the "
                                   "project's knowledge first when it is ready (PROJECT.md, AGENTS.md, commands.json, "
                                   "agents/): it is what earlier work learned. With none, the factory writes it after "
                                   "the first delivery."},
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
        head = await self._head()
        self._update(lambda c: store.add_item(c, "shot", file=name, path=path or "/", width=width,
                                              full_page=bool(full_page), head=head, info=info[:600]))
        data = base64.b64encode(f.read_bytes()).decode()
        return [{"type": "image", "data": data, "mimeType": "image/jpeg"},
                {"type": "text", "text": f"{url} ({width}x{height}{', full page' if full_page else ''}): {info}\n"
                                         f"saved as {f} (pass such paths to the design-review task)"}]

    # -- helpers for tasks and gates -------------------------------------------------------------------------
    async def _head(self) -> str | None:
        ws = self.conv().get("workspace")
        if not ws or not Path(ws).is_dir():
            return None
        try:
            return (await W.git("rev-parse", "HEAD", cwd=Path(ws), timeout=30)).strip()
        except Exception:  # noqa: BLE001
            return None

    def knowledge(self, proj: dict[str, Any] | None) -> dict[str, Any]:
        """Where the factory keeps a project's knowledge (written by the onboarding task) and what is there."""
        from ..runner import slug as _slug
        if not proj:
            return {"dir": None, "files": [], "ready": False}
        d = DATA_DIR / "knowledge" / f"{_slug(proj['name'])}-{proj['id'][:6]}"
        files = sorted(x.relative_to(d).as_posix() for x in d.rglob("*") if x.is_file())[:60] if d.is_dir() else []
        return {"dir": str(d), "files": files, "ready": "PROJECT.md" in files}

    def left(self) -> float:
        """Budget the conversation has left (its own cap, within the factory's caps)."""
        return self.svc.turn_cap(self.conv())

    @property
    def tasks(self) -> Any:
        from .tasks import Tasks
        return Tasks(self)

    async def task_start(self, task: str, inputs: dict[str, Any], label: str = "") -> str:
        return json.dumps(await self.tasks.start(task, inputs or {}, label), ensure_ascii=False)

    async def task_wait(self, ids: list[str], timeout_min: float = 20) -> str:
        return json.dumps(await self.tasks.wait(ids or [], timeout_min), ensure_ascii=False, default=str)[:60000]

    def task_status(self) -> str:
        return json.dumps(self.tasks.status(), ensure_ascii=False)

    async def task_cancel(self, rid: str) -> str:
        return await self.tasks.cancel(rid)

    # -- plan gate -------------------------------------------------------------------------------------------
    SMALL_PLAN = (2, 6000)  # slices, characters

    async def plan_submit(self, request: str, plan: str, slices: list[dict[str, Any]], estimate_usd: float = 0,
                          answers: str = "") -> str:
        """The plan goes to a critic of another provider; approved, it waits for the user's go in guided mode."""
        conv = self.conv()
        if not conv.get("workspace"):
            return "error: open or create the project first: the critic reads the spec in the repository"
        from .tasks import dirty
        d = await dirty(conv["workspace"])
        if d:
            return "error: commit the spec, glossary and plan files first (the critic reads the last commit):\n" + "\n".join(d[:20])
        prev = conv.get("plan") or {}
        rnd = int(prev.get("round") or 0) + 1 if prev.get("status") in ("revise", "rejected_by_user") else 1
        previous = ""
        if rnd > 1:
            previous = json.dumps({"findings": (prev.get("check") or {}).get("must_fix"),
                                   "user_note": prev.get("user_note"), "answers": answers}, ensure_ascii=False)
        head = await self._head()
        pend = conv.get("plan_pending") or {}
        if pend.get("head") == head and pend.get("plan") == plan[:30000] and pend.get("round") == rnd:
            st = {"id": pend["run"]}  # the same plan again: collect the check already started, never a second one
        else:
            # a small plan (at most SMALL_PLAN slices, a short text: a fix, a package, a config change) gets the
            # critic's cheaper model; the delivery gates stay the same
            small = len([x for x in slices or [] if isinstance(x, dict)]) <= self.SMALL_PLAN[0] \
                and len(plan) <= self.SMALL_PLAN[1]
            st = await self.tasks.start("plan-check", {"request": request, "plan": plan, "head": head, "round": rnd,
                                                       "previous": previous, "small": small}, "piano", factory=True)
            if st.get("error"):
                return "error: " + st["error"]
            self._update(lambda c: c.update(plan_pending={"run": st["id"], "head": head, "plan": plan[:30000], "round": rnd}))
        res = (await self.tasks.wait([st["id"]], 25))[0]
        check = res.get("result") if isinstance(res.get("result"), dict) else None
        if not check:
            if res.get("status") in ("running", "queued", "waiting"):
                return ("error: the plan check is still running. Call plan_submit again with the same plan and the same "
                        "commit to collect its verdict: no new check starts.")
            self._update(lambda c: c.pop("plan_pending", None))
            return f"error: the plan check did not finish ({res.get('status')}: {res.get('error') or res.get('note')})"
        clean_slices = [{"id": str(x.get("id") or i + 1)[:20], "title": str(x.get("title") or "")[:200],
                         "depends": [str(d) for d in x.get("depends") or []][:20],
                         "parallel": bool(x.get("parallel", True))}
                        for i, x in enumerate(slices or []) if isinstance(x, dict)][:40]
        guided = conv.get("autonomy") != "delegated"
        approved = check.get("verdict") == "approve"
        if approved:
            status = "awaiting_user" if guided else "approved"
        else:
            status = "awaiting_user" if rnd >= 2 else "revise"
        entry = {"round": rnd, "status": status, "plan": plan[:30000], "request": request[:8000],
                 "slices": clean_slices, "estimate_usd": float(estimate_usd or 0), "head": head, "check": check,
                 "check_run": st["id"], "at": time.time()}

        def upd(c: dict[str, Any]) -> None:
            c["plan"] = entry
            c.pop("plan_pending", None)
            if status == "awaiting_user":
                store.add_item(c, "card", card="plan", plan=plan[:30000], slices=clean_slices,
                               estimate_usd=entry["estimate_usd"], check=check, round=rnd, answered=False,
                               questions=[])
            else:
                store.add_item(c, "plan", status=status, round=rnd, verdict=check.get("verdict"),
                               summary=str(check.get("summary") or "")[:1500], must_fix=check.get("must_fix") or [])
        self._update(upd)
        if status == "approved":
            return json.dumps({"status": "approved", "critic": check, "next": "Start the build tasks now."},
                              ensure_ascii=False)
        if status == "revise":
            return json.dumps({"status": "revise", "round": rnd, "critic": check,
                               "next": "Fix the plan (or answer each must_fix with a reason), commit, and call "
                                       "plan_submit again with `answers`. One more round, then the user decides."},
                              ensure_ascii=False)
        return json.dumps({"status": "awaiting_user", "critic": check,
                           "next": "The plan is shown to the user as a card with the critic's verdict. End your turn "
                                   "now with one short sentence: the user's go (or requested changes) arrives as the "
                                   "next message."}, ensure_ascii=False)

    # -- checks ----------------------------------------------------------------------------------------------
    async def checks_run(self) -> str:
        from . import checks as K
        head = await self._head()
        if not head:
            return "error: no workspace"
        res = await K.run(self, head)
        self._update(lambda c: (c.update(checks=res), store.add_item(c, "checks", ok=res["ok"], head=head,
                                                                      results=[{k: r[k] for k in ("name", "cmd", "ok", "seconds")}
                                                                               for r in res["results"]],
                                                                      note=res.get("note"))))
        return json.dumps(res, ensure_ascii=False)[:30000]

    def checks_list(self) -> str:
        from . import checks as K
        conv = self.conv()
        proj = self.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
        return json.dumps(K.commands(conv, proj), ensure_ascii=False)

    async def checks_set(self, checks: list[dict[str, Any]]) -> str:
        """Extra checks of the project (kept in its settings): e.g. the end-to-end suite. This conversation's own
        list is replaced; each check carries the commit it was recorded at and runs only where that commit is
        (this branch, or a branch that merged it), so a check for files of one branch never breaks another."""
        conv = self.conv()
        if not conv.get("project_id"):
            return "error: no project"
        proj = self.svc.db.get_project(conv["project_id"])
        head = await self._head()
        clean = [{"name": str(x.get("name") or "extra")[:60], "cmd": str(x["cmd"])[:2000],
                  "dir": str(x.get("dir") or ".")[:200], "conv": conv["id"], "since": head}
                 for x in checks or [] if isinstance(x, dict) and x.get("cmd")][:10]
        st = dict(proj.get("settings") or {})
        st["overseer_checks"] = [x for x in st.get("overseer_checks") or [] if x.get("conv") != conv["id"]] + clean
        self.svc.db.update_project_settings(proj["id"], st)
        return json.dumps({"checks": clean, "note": "they run where commit " + str(head)[:10] + " is present"},
                          ensure_ascii=False)

    # -- factory and projects --------------------------------------------------------------------------------
    def factory_status(self) -> str:
        from ..budget import start_of_month
        from ..config import active_template, templates
        from .tasks import catalog
        g = limits_config().get("global") or {}
        db = self.svc.db
        convs = []
        for c in store.list_all()[:20]:
            convs.append({"id": c["id"], "title": c["title"], "status": c["status"], "spent": round(c.get("spent") or 0, 3)})
        running = [{"id": r["id"], "pipeline": r["pipeline"], "status": r["status"]}
                   for r in db.list_runs(limit=60) if r["status"] in ("queued", "running", "waiting")]
        projects = []
        for p in db.list_projects():
            projects.append({"id": p["id"], "name": p["name"], "path": p["path"],
                             "knowledge": self.knowledge(p)["ready"]})
        tid = active_template()
        return json.dumps({
            "spend": {"today": round(db.spend_since(start_of_day()), 3), "daily_cap": g.get("daily_usd"),
                      "month": round(db.spend_since(start_of_month()), 3), "monthly_cap": g.get("monthly_usd"),
                      "conversation_left": self.left()},
            "model_template": (templates().get(tid) or {}).get("name") or tid,
            "projects": projects, "conversations": convs, "runs_active": running,
            "limits": {"tasks_per_conversation": (limits_config().get("overseer") or {}).get("max_tasks_per_conversation"),
                       "tasks_total": (limits_config().get("overseer") or {}).get("max_tasks_total"),
                       "conversations_at_once": (limits_config().get("overseer") or {}).get("max_concurrent")},
            "tasks": [t["name"] for t in catalog()]}, ensure_ascii=False)

    def project_settings(self, project_id: str = "", changes: dict[str, Any] | None = None) -> str:
        """Read a project's settings (commands, sandbox, dev box image) or change them (local, no approval)."""
        conv = self.conv()
        pid = project_id or conv.get("project_id")
        proj = self.svc.db.get_project(pid) if pid else None
        if not proj:
            return "error: unknown project"
        if changes:
            from .. import projects as PJ
            st = dict(proj.get("settings") or {})
            for k, v in changes.items():
                if any(w in k.lower() for w in ("key", "token", "secret", "password")):
                    return f"error: {k}: secrets are set by the user in the panel, never by an agent"
                st[k] = v
            st = PJ.clean_settings(st)
            self.svc.db.update_project_settings(proj["id"], st)
            proj = self.svc.db.get_project(proj["id"])
        st = {k: v for k, v in (proj.get("settings") or {}).items()
              if not any(w in k.lower() for w in ("key", "token", "secret", "password"))}
        return json.dumps({"id": proj["id"], "name": proj["name"], "path": proj["path"], "settings": st},
                          ensure_ascii=False, default=str)[:20000]

    async def project_clone(self, url: str, name: str = "", branch: str = "") -> str:
        """Clone a repository (GitHub or any git URL) and register it as a project: a job the panel shows."""
        start, jobs = getattr(self.svc, "start_clone", None), getattr(self.svc, "jobs", None)
        if start is None or jobs is None:
            return "error: cloning is not available here"
        try:
            job = start(url, name or None, branch or None)
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"
        for _ in range(1800):
            await asyncio_sleep(1)
            j = jobs.get(job["id"])
            if j and j.get("status") in ("done", "failed", "cancelled"):
                return json.dumps({"status": j["status"], "result": j.get("result"), "error": j.get("error"),
                                   "next": "open it with project_open (see project_list for its id)"},
                                  ensure_ascii=False, default=str)
        return json.dumps({"status": "running", "job": job["id"]})

    # -- actions that need the user's approval --------------------------------------------------------------
    GIT_ACTIONS = {"publish": "push del branch su origin", "pr": "pull request su GitHub",
                   "merge_local": "unione nel branch principale (locale)", "delete_branch": "cancellazione di un branch",
                   "pull": "aggiornamento del branch principale da origin"}

    async def request_action(self, action: str, args: dict[str, Any], why: str) -> str:
        """Something outside the conversation's own work: shown as a card; the factory runs it after approval."""
        conv = self.conv()
        args = dict(args or {})
        if action in self.GIT_ACTIONS:
            if not conv.get("project_id"):
                return "error: no project"
            proj = self.svc.db.get_project(conv["project_id"])
            args.setdefault("branch", conv.get("branch"))
            from .. import gitops
            try:
                p = await gitops.plan(self.svc.db, proj, action, args)
            except Exception as e:  # noqa: BLE001
                return f"error: {e}"
            if p.get("blocked"):
                return f"error: {p['blocked']}"
            detail = {"title": p.get("title"), "steps": p.get("steps"), "warnings": p.get("warnings"), "args": p["args"]}
            if action == "pr" and any(i.get("kind") == "delivery" for i in conv.get("items") or []):
                detail["steps"] = [*(detail["steps"] or []), "descrizione: il resoconto dell'ultima consegna e come "
                                   "l'ha verificata la factory (controlli, revisioni, installazione, verificatore)"]
        elif action == "environment":
            found = self._env_found()
            if not found:
                return "error: no project open"
            names = ", ".join(f"{x['name']} ({x['image']})" for x in found.get("services") or []) or "nessuno"
            steps = [f"livello {found['level']} · servizi: {names}"]
            steps += [f"variabili di test per l'app: {', '.join(sorted(found.get('app_env') or {}))}"] if found.get("app_env") else []
            steps += [f"file nel branch della conversazione: {', '.join(sorted(found.get('files') or {}))}"] if found.get("files") else []
            steps += [f"dati di prova: {' && '.join(found['seed'])}"] if found.get("seed") else []
            warns = [f"livello C: {r}" for r in found.get("reasons") or []] if found.get("level") == "C" else []
            detail = {"title": f"Ambiente del progetto (livello {found['level']}, da {found.get('source')})",
                      "steps": steps, "warnings": warns, "args": {"spec": found}}
        elif action == "demo_deploy":
            from .. import demoenv as DE
            e = DE.get(str(args.get("env") or ""))
            if not e:
                return "error: unknown demo environment"
            steps = [f"sync dell'ultimo commit in {e['workdir']}/app su {e['user']}@{e['host']}"]
            steps += [f"{n}: {e['commands'][n]}" for n in ("install", "migrate", "deploy", "start") if (e.get("commands") or {}).get(n)]
            detail = {"title": f"Pubblicazione su {e.get('name') or e['host']}", "steps": steps,
                      "warnings": [] if e.get("disposable") else ["server non dichiarato sacrificabile"],
                      "args": {"env": e["id"]}}
        elif action == "budget":
            try:
                v = float(args.get("max_usd"))
            except (TypeError, ValueError):
                return "error: args.max_usd (number) is required"
            if not 0 < v <= 500:
                return "error: max_usd out of range"
            detail = {"title": f"Budget della conversazione a ${v:.2f}", "steps": [], "warnings": [], "args": {"max_usd": v}}
        else:
            return f"error: action is one of {', '.join([*self.GIT_ACTIONS, 'budget', 'environment', 'demo_deploy'])}; model, limits and key " \
                   "changes are made by the user in Impostazioni (say what to change)"

        def add(c: dict[str, Any]) -> None:
            store.add_item(c, "card", card="action", action=action,
                           label=self.GIT_ACTIONS.get(action, {"environment": "ambiente del progetto",
                                                               "demo_deploy": "pubblicazione sull'ambiente demo"}.get(action, "budget")),
                           detail=detail, why=str(why)[:1500], answered=False, questions=[])
        self._update(add)
        return ("The action is shown to the user as a card to approve. End your turn now with one short sentence: "
                "the outcome arrives as the next message.")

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
                           "of_which_tasks_usd": round(conv.get("tasks_spent") or 0, 3),
                           "left_usd": self.left(),
                           "conversation_max_usd": conv.get("max_usd"),
                           "today_all_usd": round(self.svc.db.spend_since(start_of_day()), 3),
                           "daily_cap_usd": g.get("daily_usd")})

    REVIEW_TASKS = ("review", "security", "code-review", "security-audit")

    async def _knowledge_after_delivery(self, head: str | None) -> str:
        """A project with no knowledge gets it after its first delivery: an onboarding task on the delivered commit,
        not waited for, so later conversations start with context."""
        conv = self.conv()
        proj = self.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
        if not proj or self.knowledge(proj)["ready"] or conv.get("mock"):
            return ""
        if any(t["task"] == "onboarding" and t.get("status") == "running" for t in conv.get("tasks") or []):
            return ""
        if self.left() < 0.5:
            return ("The project has no knowledge and the budget left is too small to write it: tell the user an "
                    "onboarding task is worth running later. ")
        st = await self.tasks.start("onboarding", {"head": head or ""}, "knowledge del progetto", factory=True)
        if st.get("error"):
            return f"The knowledge could not start ({st['error']}). "
        return ("The factory started an onboarding task (the project's knowledge, for later work); it runs on its "
                "own, mention it in one clause. ")

    async def deliver(self, summary: str, claims: list[str] | None = None, criteria: list[str] | None = None,
                      open_points: list[str] | None = None, waivers: list[dict[str, Any]] | None = None,
                      answers: list[dict[str, Any]] | None = None) -> str:
        """Delivery is checked by the factory: clean tree, approved plan, the project's checks at the last commit,
        a review and screenshots of that commit, then a verifier of another provider. Anything missing is a
        refusal that says what to do; a waiver (check + reason) lets a gate pass and is shown on the card."""
        from . import checks as K
        conv = self.conv()
        waived = {str(w.get("check") or "").strip(): str(w.get("reason") or "").strip()
                  for w in waivers or [] if isinstance(w, dict) and str(w.get("reason") or "").strip()}
        claims = [str(x)[:500] for x in claims or [] if str(x).strip()][:40]
        criteria = [str(x)[:500] for x in criteria or [] if str(x).strip()][:60]
        ws = conv.get("workspace")
        head = await self._head()
        cycle_base = conv.get("cycle_base") or conv.get("base")
        gates: dict[str, Any] = {}
        changed = bool(ws and head and cycle_base and head != cycle_base)
        if changed:
            from .tasks import dirty
            d = await dirty(ws)
            if d:
                return ("refused: uncommitted changes in the workspace (the delivery is the last commit). Commit or "
                        "discard them:\n" + "\n".join(d[:30]))
            missing: list[str] = []
            plan = conv.get("plan") or {}
            if plan.get("status") != "approved" and "plan" not in waived:
                missing.append("plan: no approved plan for this work (plan_submit)")
            chk = conv.get("checks") or {}
            if chk.get("head") != head:
                await self.checks_run()
                chk = self.conv().get("checks") or {}
            gates["checks"] = {"ok": chk.get("ok"), "summary": K.summary(chk)}
            if not chk.get("ok"):
                failed = [r for r in chk.get("results") or [] if not r["ok"]]
                for r in failed:
                    if r["name"] not in waived and "checks" not in waived:
                        missing.append(f"check {r['name']} failed: `{r['cmd']}` exit {r['code']}\n{r['tail'][-1200:]}")
                if not failed and chk.get("note") and "checks" not in waived:
                    missing.append(f"checks: {chk['note']}")
            # the deploy target: its package written, and the install trial of this commit passing
            target = (self.deploy_target() or {}).get("type")
            if target and target != "other" and "deploy" not in waived:
                from .. import deploy as D
                m = D.manifest(ws)
                if not m or m.get("type") != target:
                    missing.append(f"deploy: the target is {target} but deploy/target.json is "
                                   + ("missing" if not m else f"for {m.get('type')}")
                                   + ": run the `package` task (target, constraints, base = HEAD), then deliver again")
                else:
                    tr = conv.get("deploy_trial") or {}
                    if tr.get("ref") != head:
                        tr = await self._deploy_trial(head)
                    gates["deploy"] = {"ok": tr.get("ok"), "summary": D.summary(tr)}
                    if not tr.get("ok"):
                        missing.append("deploy: the install trial failed (the factory installs the commit as "
                                       "deploy/target.json says, without DEMO):\n" + D.summary(tr)[-2500:])
            reviews = [t for t in conv.get("tasks") or [] if t["task"] in self.REVIEW_TASKS and t.get("status") == "done"
                       and t.get("head") == head]
            gates["review"] = [t["id"] for t in reviews]
            if not reviews and "review" not in waived:
                missing.append(f"review: no review task finished on the delivered commit {head[:10]} (task_start "
                               "review with head = HEAD, after the last commit)")
            shots = [i for i in conv["items"] if i.get("kind") == "shot" and i.get("head") == head]
            gates["screenshots"] = len(shots)
            if not shots and "screenshots" not in waived:
                missing.append(f"screenshots: none of the delivered commit {head[:10]} (demo + screenshot of the main "
                               "pages after the last commit; a product with no UI: waive it with the reason)")
            if missing:
                return "refused, the delivery is not complete:\n- " + "\n- ".join(missing) + (
                    "\n\nFix what is missing and call deliver again. A gate that cannot apply can be waived with "
                    "waivers: [{check, reason}] (shown to the user).")
            # the verifier of another provider
            rnd = int(conv.get("verify_round") or 0) + 1
            evidence = []
            from .tasks import review_chain
            seen: set[str] = set()
            for t in reviews:  # an incremental review brings the earlier ones it checked
                for r in review_chain(conv, t["id"]):
                    if r["id"] in seen:
                        continue
                    seen.add(r["id"])
                    rv = (await self.tasks.wait([r["id"]], 1))[0].get("result")
                    kind = f"of {str(r.get('base'))[:10]}..{str(r.get('head'))[:10]}" if r.get("follows") or r is not t else ""
                    evidence.append(f"Review {r['task']} {r['id']} {kind}:\n{str(rv)[:6000]}")
            if gates.get("deploy"):
                evidence.append("Install trial by the factory:\n" + gates["deploy"]["summary"][:4000])
            evidence.append("Screenshots of the delivered commit: " + "; ".join(
                f"{i.get('path')} ({i.get('width')}px): {i.get('info', '')[:200]}" for i in shots[:12]))
            if waived:
                evidence.append("Waivers: " + "; ".join(f"{k}: {v}" for k, v in waived.items()))
            prev = conv.get("verify_last")
            st = await self.tasks.start("verify", {
                "request": (plan.get("request") or "") or summary[:3000], "claims": "\n".join(f"- {c}" for c in claims) or summary,
                "criteria": "\n".join(f"- {c}" for c in criteria), "checks": K.summary(chk),
                "evidence": "\n\n".join(evidence), "base": cycle_base, "head": head,
                "previous": json.dumps({"findings": prev, "answers": answers}, ensure_ascii=False) if prev else ""},
                "verifica", factory=True)
            if st.get("error"):
                return "error: " + st["error"]
            res = (await self.tasks.wait([st["id"]], 25))[0]
            ver = res.get("result") if isinstance(res.get("result"), dict) else None
            if not ver:
                return f"error: the verification did not finish ({res.get('status')}: {res.get('error') or res.get('note')})"
            gates["verify"] = {"verdict": ver.get("verdict"), "round": rnd, "run": st["id"], "summary": ver.get("summary"),
                               "blocking": ver.get("blocking") or [],
                               "items": [x for x in ver.get("items") or [] if x.get("status") != "verified"][:20]}
            if ver.get("verdict") != "pass" and rnd < 2:
                self._update(lambda c: (c.update(verify_round=rnd, verify_last=ver.get("blocking")),
                                        store.add_item(c, "verify", verdict="fail", round=rnd, run=st["id"],
                                                       summary=str(ver.get("summary") or "")[:1500],
                                                       blocking=ver.get("blocking") or [])))
                return json.dumps({"refused": "the verifier found false or unproven claims", "verifier": ver,
                                   "next": "Fix what is real (commit, then a new review and screenshots of the new "
                                           "commit) and deliver again; answer a finding you reject with `answers`: "
                                           "[{finding, reason}]. After one more failed round the delivery goes to the "
                                           "user with the findings shown."}, ensure_ascii=False)[:30000]
        card_answers = [{"finding": str(a.get("finding") or "")[:400], "reason": str(a.get("reason") or "")[:600]}
                        for a in answers or [] if isinstance(a, dict)][:20]

        def add(c: dict[str, Any]) -> None:
            store.add_item(c, "delivery", summary=str(summary)[:12000], claims=claims, criteria=criteria,
                           checks=[str(x)[:300] for x in (gates.get("checks") or {}).get("summary", "").splitlines()][:30]
                           + [str(x)[:300] for x in (gates.get("deploy") or {}).get("summary", "").splitlines()][:12],
                           open_points=[str(x)[:300] for x in open_points or []][:20], branch=c.get("branch"),
                           head=head, demo=(c.get("demo") or {}).get("url"), spent=round(c.get("spent") or 0, 3),
                           waivers=[{"check": k, "reason": v} for k, v in waived.items()], verify=gates.get("verify"),
                           reviews=gates.get("review") or [], answers=card_answers)
            c["cycle_base"] = head
            c["verify_round"] = 0
            c["verify_last"] = None
            if c.get("plan"):
                c["plan"]["status"] = "delivered"
        self._update(add)
        note = await self._knowledge_after_delivery(head)
        failed = (gates.get("verify") or {}).get("verdict") == "fail"
        return ("delivery card shown to the user" + (" WITH the verifier's open findings: tell the user plainly which "
                                                    "claims the verifier did not accept" if failed else "") +
                ". " + note + "Close your turn with one short sentence.")
