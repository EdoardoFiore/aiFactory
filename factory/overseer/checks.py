"""The project's own checks, run by the factory (not by the agent) before a delivery.

The commands come from the project's settings when set there, else from what detect.py reads in the
conversation's workspace (CI, manifests: lint, typecheck, test, build), plus the extra checks the overseer
recorded for the project (e.g. an end-to-end suite). They run in the dev box on a copy of the workspace at its
last commit plus ignored files (node_modules, local databases), so a running demo is not disturbed and a build
cannot leave files behind. The project's install command (settings, else detected) runs there first.
"""
from __future__ import annotations

import shlex
import time
from pathlib import Path
from typing import Any

ORDER = ("lint_command", "typecheck_command", "test_command", "build_command")
LABEL = {"lint_command": "lint", "typecheck_command": "typecheck", "test_command": "test",
         "build_command": "build"}


def commands(conv: dict[str, Any], project: dict[str, Any] | None) -> list[dict[str, str]]:
    from ..detect import detect
    st = (project or {}).get("settings") or {}
    sug: dict[str, Any] = {}
    if conv.get("workspace") and Path(conv["workspace"]).is_dir():
        try:
            sug = detect(conv["workspace"]).get("suggestions") or {}
        except Exception:  # noqa: BLE001 - no detection: only the project's own settings
            sug = {}
    out: list[dict[str, str]] = []
    for k in ORDER:
        cmd = str(st.get(k) or sug.get(k) or "").strip()
        if cmd:
            out.append({"name": LABEL[k], "cmd": cmd, "dir": "."})
    comps = st.get("components") or sug.get("components") or []
    for c in comps if isinstance(comps, list) else []:
        for k in ORDER:
            cmd = str(c.get(k) or "").strip()
            if cmd:
                out.append({"name": f"{c.get('name') or c.get('dir')}: {LABEL[k]}", "cmd": cmd,
                            "dir": str(c.get("dir") or ".")})
    for x in st.get("overseer_checks") or []:
        if isinstance(x, dict) and x.get("cmd"):
            out.append({"name": str(x.get("name") or "extra")[:60], "cmd": str(x["cmd"]), "dir": str(x.get("dir") or "."),
                        **({"since": str(x["since"])} if x.get("since") else {})})
    seen, uniq = set(), []
    for c in out:
        key = (c["cmd"], c["dir"])
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq


async def run(tb: Any, head: str) -> dict[str, Any]:
    conv = tb.conv()
    proj = tb.svc.db.get_project(conv["project_id"]) if conv.get("project_id") else None
    cmds = commands(conv, proj)
    started = time.time()
    skipped = []
    if conv.get("workspace"):  # a check recorded on another branch runs only where its commit is
        keep = []
        for c in cmds:
            if c.get("since"):
                if not await _is_ancestor(conv["workspace"], c["since"]):
                    skipped.append(c["name"])
                    continue
            keep.append(c)
        cmds = keep
    if not cmds:
        return {"head": head, "ok": True, "results": [], "at": started,
                "note": "no check command found (project settings, CI or manifests): record some with checks_set"}
    err = await tb.ensure_box()
    if err:
        return {"head": head, "ok": False, "results": [], "at": started, "note": f"dev box: {err}"}
    ws = conv["workspace"]
    copy = f"/tmp/aifactory-checks-{head[:12]}"
    prep = (f"rm -rf {copy} && mkdir -p {copy} && cd {shlex.quote(ws)} && "
            f"tar --exclude=./.next --exclude=./dist --exclude=./build --exclude=./.git -cf - . | "
            f"(cd {copy} && tar xf -)")
    code, out = await tb.box.exec(prep, ws, timeout=900)
    if code:
        return {"head": head, "ok": False, "results": [], "at": started, "note": f"copy of the workspace: {out[-800:]}"}
    results = []
    st = (proj or {}).get("settings") or {}
    install = str(st.get("install_command") or (tb.detected().get("install_command") if hasattr(tb, "detected") else "") or "").strip()
    if install:  # the project's dependencies first, as its CI or manifests say: checks then run on them
        t0 = time.time()
        code, out = await tb.box.exec(f"CI=1 {install}", copy, timeout=1500)
        if code:
            results.append({"name": "install", "cmd": install, "dir": ".", "code": code, "ok": False,
                            "seconds": round(time.time() - t0, 1), "tail": out[-2500:]})
            await tb.box.exec(f"rm -rf {copy}", ws, timeout=300)
            return {"head": head, "ok": False, "results": results, "at": started,
                    "note": "the install command failed: fix it (project settings or the manifests) before the checks"}
    for c in cmds:
        t0 = time.time()
        wd = f"{copy}/{c['dir']}".rstrip("/.") if c["dir"] not in (".", "") else copy
        code, out = await tb.box.exec(f"CI=1 {c['cmd']}", wd, timeout=1500)
        results.append({"name": c["name"], "cmd": c["cmd"], "dir": c["dir"], "code": code, "ok": code == 0,
                        "seconds": round(time.time() - t0, 1), "tail": out[-2500:]})
    await tb.box.exec(f"rm -rf {copy}", ws, timeout=300)
    out = {"head": head, "ok": all(r["ok"] for r in results), "results": results, "at": started}
    if skipped:
        out["note"] = "skipped (recorded on another branch, not merged here): " + ", ".join(skipped)
    return out


async def _is_ancestor(ws: str, commit: str, of: str = "HEAD") -> bool:
    from .. import procs
    import asyncio
    p = await procs.spawn("git", "-C", ws, "merge-base", "--is-ancestor", commit, of,
                          stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    _, _, timed = await procs.communicate(p, 30)
    return not timed and p.returncode == 0


def summary(chk: dict[str, Any]) -> str:
    if not chk:
        return "not run"
    lines = [f"commit {str(chk.get('head'))[:10]}: {'all passed' if chk.get('ok') else 'FAILED'}"]
    for r in chk.get("results") or []:
        lines.append(f"- {r['name']}: `{r['cmd']}` → exit {r['code']} ({r['seconds']} s)")
    if chk.get("note"):
        lines.append(f"note: {chk['note']}")
    return "\n".join(lines)
