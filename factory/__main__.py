"""CLI: `python -m factory serve` or `python -m factory run <pipeline> --project <path> -i key=value`."""
from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
from pathlib import Path

from . import config as C


def _load_env() -> None:
    env = C.ROOT / ".env"
    if not env.exists():
        return
    import os

    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    if args.host not in ("127.0.0.1", "localhost") and not __import__("os").environ.get("FACTORY_TOKEN"):
        print("refusing to listen on a public interface without FACTORY_TOKEN", file=sys.stderr)
        sys.exit(2)
    uvicorn.run("factory.api:app", host=args.host, port=args.port, log_level="info")


async def _run(args: argparse.Namespace) -> int:
    from .db import DB
    from .events import EventBus
    from .runner import Runner
    from .skills import SkillRegistry

    db = DB(C.DATA_DIR / "factory.db")
    bus = EventBus(db)
    runner = Runner(db, bus, SkillRegistry())
    project_id = None
    if args.project:
        path = str(Path(args.project).expanduser().resolve())
        p = db.project_by_path(path)
        if not p:
            project_id = secrets.token_hex(6)
            db.add_project(project_id, Path(path).name, path, {})
        else:
            project_id = p["id"]
    inputs = {}
    for kv in args.input or []:
        k, _, v = kv.partition("=")
        inputs[k] = v
    q = bus.subscribe(None)
    rid = await runner.start(project_id, args.pipeline, inputs, {"max_usd": args.max_usd} if args.max_usd else None)
    print(f"run {rid}")
    while True:
        e = await q.get()
        if e["run_id"] != rid:
            continue
        d = e["data"]
        kind = e["kind"]
        if kind == "step":
            print(f"  [{d.get('status'):>9}] {e['step_id']}" + (f"  {d.get('error')}" if d.get("error") else ""))
        elif kind == "llm_end":
            print(f"      · {d['model']} in={d['tokens_in']} out={d['tokens_out']} ${d['cost']:.4f}")
        elif kind in ("warning", "approval"):
            print(f"  ! {kind}: {d.get('message', d)}")
            if kind == "approval" and d.get("status") == "pending":
                if args.yes:
                    runner.decide(rid, e["step_id"], "approve", "auto (--yes)")
                else:
                    ans = await asyncio.to_thread(input, "  approve? [y/N] ")
                    runner.decide(rid, e["step_id"], "approve" if ans.lower().startswith("y") else "reject")
        elif kind == "questions" and d.get("status") == "pending":
            row = next(a for a in runner.db.approvals(rid) if a["step_id"] == e["step_id"])
            qs = (row["payload"] or {}).get("questions") or []
            if args.yes:  # unattended: every question takes its recommended option
                runner.answer(rid, e["step_id"], {}, via="cli --yes")
                continue
            print(f"  ? {row['message']} — empty answer = recommended option, '!' = stop asking")
            answers, stop = {}, False
            for q in qs:
                opts = "".join(f"\n      {i}) {o}" for i, o in enumerate(q["options"], 1))
                ans = (await asyncio.to_thread(input, f"    {q['question']}{opts}\n    [{q['recommended']}] > ")).strip()
                if ans == "!":
                    stop = True
                    break
                if ans.isdigit() and q["options"] and 1 <= int(ans) <= len(q["options"]):
                    ans = q["options"][int(ans) - 1]
                answers[q["id"]] = ans if ans else {"delegated": True}
            runner.answer(rid, e["step_id"], answers, stop=stop, via="cli")
        elif kind == "run" and d.get("status") not in ("queued", "running", "waiting"):
            print(f"run {rid}: {d.get('status')}  spent ${d.get('spent', 0):.4f}"
                  + (f"\n  {d.get('error')}" if d.get("error") else ""))
            print(f"artifacts: {C.DATA_DIR / 'runs' / rid / 'artifacts'}")
            return 0 if d.get("status") == "done" else 1


def main() -> None:
    _load_env()
    from .appsettings import apply_secrets
    apply_secrets()
    ap = argparse.ArgumentParser(prog="factory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="start the API and web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    r = sub.add_parser("run", help="run a pipeline headless")
    r.add_argument("pipeline")
    r.add_argument("--project", help="path of the repository")
    r.add_argument("-i", "--input", action="append", help="key=value")
    r.add_argument("--max-usd", type=float)
    r.add_argument("--yes", action="store_true", help="approve every human step and answer questions with the recommended options")
    sub.add_parser("pipelines", help="list pipelines")
    args = ap.parse_args()
    if args.cmd == "serve":
        cmd_serve(args)
    elif args.cmd == "run":
        sys.exit(asyncio.run(_run(args)))
    elif args.cmd == "pipelines":
        from .pipeline import list_pipelines

        print(json.dumps(list_pipelines(), indent=2))


if __name__ == "__main__":
    main()
