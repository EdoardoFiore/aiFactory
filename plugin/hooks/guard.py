#!/usr/bin/env python3
"""PreToolUse guard of the aifactory plugin.

Always:
- secret files (.env and variants, private keys, credential files) are not read, edited or printed: their
  values would reach the model and the transcript. Templates (.env.example, .sample, .template) are fine.
- no force-push of the default branch.

Only while an aifactory task is open in this worktree:
- no commit, merge, cherry-pick, revert or push on the task's base branch: the work stays on the task branch
  and reaches the base only through `af.py deliver --merge`, after the checks, the ledger and the review.

A guard, not a sandbox: it reads the command text. Any error lets the call through.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SECRET_NAME = re.compile(
    r"(^|/)(\.env(\.(?!example\b|sample\b|template\b|dist\b|defaults?\b)[\w.-]+)?|\.envrc|\.netrc|\.pgpass|\.npmrc|"
    r"\.pypirc|credentials(\.json)?|secrets?\.(ya?ml|json|toml)|service[-_]account[\w-]*\.json|"
    r"id_(rsa|dsa|ecdsa|ed25519)|[\w.-]+\.(pem|p12|pfx|keystore|jks))$", re.I)
SECRET_IN_CMD = re.compile(
    r"(?<![\w.-])(?:[\w./~-]*/)?(\.env(?:\.(?!example\b|sample\b|template\b|dist\b|defaults?\b)[\w-]+)?|\.envrc|\.netrc|"
    r"\.pgpass|\.npmrc|\.pypirc|credentials\.json|secrets?\.(?:ya?ml|json|toml)|id_(?:rsa|dsa|ecdsa|ed25519)(?!\.pub)|"
    r"[\w-]+\.(?:pem|p12|pfx|keystore|jks))(?![\w.-])", re.I)
HARMLESS = re.compile(r"^\s*(ls|test|\[|stat|git (status|check-ignore|ls-files|add|rm|mv)|touch|rm|chmod|mkdir)\b")
GIT_WRITE = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(commit|merge|cherry-pick|revert|am|push|rebase)\b")


def out(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))
    sys.exit(0)


def git(cwd: str, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10)
    return p.stdout.strip() if p.returncode == 0 else ""


def task(cwd: str) -> dict:
    gd = git(cwd, "rev-parse", "--absolute-git-dir")
    if not gd:
        return {}
    try:
        t = json.loads((Path(gd) / "aifactory" / "task.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return t if t.get("status") not in ("delivered", "closed") else {}


def default_branch(cwd: str) -> str:
    ref = git(cwd, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    if ref:
        return ref.rsplit("/", 1)[-1]
    for b in ("main", "master"):
        if git(cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{b}"):
            return b
    return ""


def check_bash(cmd: str, cwd: str) -> None:
    if SECRET_IN_CMD.search(cmd) and not HARMLESS.match(cmd):
        out("deny", "aifactory: this command would read a secret file into the conversation. Secrets never reach "
                    "the model: ask the user to set or check the value, or read a template (.env.example).")
    for seg in re.split(r"&&|\|\||;|\|", cmd):
        if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?push\b", seg) and re.search(r"(\s-f\b|--force\b|--force-with-lease\b|\s\+\S)", seg):
            base = default_branch(cwd)
            cur = git(cwd, "branch", "--show-current")
            if base and (re.search(rf"[\s:+]{re.escape(base)}\b", seg) or (cur == base and len(seg.split()) <= 5)):
                out("deny", f"aifactory: no force-push of the default branch ({base}). Ask the user to do it.")
    t = task(cwd)
    if not t or "af.py deliver" in cmd:
        return
    base = t.get("base_branch") or ""
    if not base or base == t.get("branch"):
        return
    cur = git(cwd, "branch", "--show-current")
    switches = re.search(rf"\bgit\s+(checkout|switch)\s+{re.escape(base)}\b", cmd)
    m = GIT_WRITE.search(cmd)
    if not m:
        return
    verb = m.group(1)
    pushes_base = verb == "push" and re.search(rf"[\s:]{re.escape(base)}\b", cmd)
    if (cur == base or switches) and verb != "push" or pushes_base or (verb == "push" and cur == base):
        out("deny", f"aifactory: the task «{t.get('title')}» is open; its work reaches {base} only through delivery. "
                    f"Commit on {t.get('branch')}, then follow aifactory:deliver (`af.py deliver`, the user's yes, "
                    "`af.py deliver --merge`). Pushing is the user's call.")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    tool = data.get("tool_name") or ""
    inp = data.get("tool_input") or {}
    cwd = data.get("cwd") or "."
    if tool == "Bash":
        check_bash(str(inp.get("command") or ""), cwd)
    elif tool in ("Read", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(inp.get("file_path") or inp.get("notebook_path") or "")
        if path and SECRET_NAME.search(path):
            out("deny", f"aifactory: {Path(path).name} looks like a secret file; its values must not reach the model. "
                        "Ask the user to edit it, or work on the template (.env.example).")
    elif tool == "Grep":
        target = f"{inp.get('path') or ''} {inp.get('glob') or ''}"
        if SECRET_NAME.search(str(inp.get("path") or "")) or re.search(r"\.env\b(?!\.example)", str(inp.get("glob") or "")):
            out("deny", f"aifactory: searching {target.strip()} would print secret values.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 - a broken guard must never block work
        pass
