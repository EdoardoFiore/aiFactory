#!/usr/bin/env python3
"""Install the third-party skills listed in config/skills.yaml into skills/vendor/<name>.

Each skill is fetched at its pinned commit and copied with symlinks resolved, so a run never mixes
two versions of a skill. Usage: python scripts/install_skills.py [--force]
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402


def run(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def install(entry: dict, force: bool) -> None:
    name, repo, ref = entry["name"], entry["repo"], entry["ref"]
    sub = entry.get("path", ".")
    dest = ROOT / "skills" / "vendor" / name
    marker = dest / ".source.json"
    if marker.exists() and not force:
        cur = json.loads(marker.read_text())
        if cur.get("ref") == ref and cur.get("repo") == repo:
            print(f"{name}: already at {ref[:10]}")
            return
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp) / "src"
        t.mkdir()
        run("git", "init", "-q", cwd=t)
        run("git", "remote", "add", "origin", repo, cwd=t)
        run("git", "fetch", "-q", "--depth", "1", "origin", ref, cwd=t)
        run("git", "checkout", "-q", "FETCH_HEAD", cwd=t)
        src = (t / sub).resolve()
        templates = entry.get("kind") == "templates"
        plugin = entry.get("kind") == "plugin"
        if plugin and not (src / ".claude-plugin" / "plugin.json").exists():
            raise SystemExit(f"{name}: no .claude-plugin/plugin.json at {sub}")
        if not templates and not plugin and not (src / "SKILL.md").exists():
            raise SystemExit(f"{name}: no SKILL.md at {sub}")
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if plugin:  # a Claude Code plugin for the overseer: skills, agents and their resources, never its hooks
            shutil.copytree(src, dest, symlinks=False,
                            ignore=shutil.ignore_patterns(".git", *entry.get("exclude", [])))
            manifest = dest / ".claude-plugin" / "plugin.json"
            meta = json.loads(manifest.read_text())
            for k in ("hooks", "mcpServers", "lspServers", "userConfig", "types", "commands"):
                meta.pop(k, None)  # hooks and servers would run third-party code on the host
            manifest.write_text(json.dumps(meta, indent=2))
            for d in ("hooks", "commands"):
                shutil.rmtree(dest / d, ignore_errors=True)
            for f in (dest / ".mcp.json", dest / "hooks.json"):
                f.unlink(missing_ok=True)
            for skill in entry.get("drop_skills", []):
                shutil.rmtree(dest / "skills" / skill, ignore_errors=True)
        elif templates:  # only the listed files: data for prompts, not a skill
            dest.mkdir()
            for f in entry.get("files") or []:
                if "/" in f or ".." in f or not (src / f).is_file():
                    raise SystemExit(f"{name}: no file {f} at {sub}")
                shutil.copy(src / f, dest / f)
        else:
            shutil.copytree(src, dest, symlinks=False)
        lic = t / "LICENSE"
        if lic.exists():
            shutil.copy(lic, dest / "LICENSE.vendor")
    marker.write_text(json.dumps({"repo": repo, "ref": ref, "path": sub, "license": entry.get("license")}, indent=2))
    print(f"{name}: installed {ref[:10]} → {dest}")


def main() -> None:
    force = "--force" in sys.argv
    cfg = yaml.safe_load((ROOT / "config" / "skills.yaml").read_text()) or {}
    for entry in cfg.get("vendor", []):
        install(entry, force)


if __name__ == "__main__":
    main()
