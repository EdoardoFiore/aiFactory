"""Project registration shared by the API, the setup assistant and GitHub clones."""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import re

SETTINGS_KEYS = {"sandbox_image", "sandbox_network", "test_command", "lint_command", "typecheck_command", "build_command",
                 "install_command", "notes", "components", "web_access", "web_domains", "web_blocked",
                 "preview_command", "preview_port", "pull_before_run", "ci_autofix", "related_projects",
                 "sandbox_egress", "sandbox_install_egress", "sandbox_install_network"}
INSTALL_NETWORKS = ("proxy", "bridge")
WEB_ACCESS = ("off", "docs", "open")
COMPONENT_KEYS = ("image", "install_command", "test_command", "lint_command", "typecheck_command", "build_command",
                  "network")
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
DIR_RX = re.compile(r"^[A-Za-z0-9._/-]{0,200}$")


def register(db: Any, name: str, path: str, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    p = Path(path).expanduser()
    if not p.is_absolute() or not p.is_dir():
        raise ValueError("path must be an existing absolute directory")
    p = p.resolve()
    if db.project_by_path(str(p)):
        raise FileExistsError("a project with this path exists")
    pid = secrets.token_hex(6)
    db.add_project(pid, (name or "").strip() or p.name, str(p), clean_settings(settings or {}))
    return db.get_project(pid)


def clean_settings(settings: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in settings.items() if k in SETTINGS_KEYS and v is not None and k != "components"}
    for k in list(out):
        out[k] = str(out[k])
    if out.get("preview_port") and (not out["preview_port"].isdigit() or not 1 <= int(out["preview_port"]) <= 65535):
        raise ValueError("preview_port must be a port number")
    if out.get("pull_before_run") not in (None, "", "true", "false", "True", "False"):
        raise ValueError("pull_before_run must be true or false")
    if out.get("pull_before_run"):
        out["pull_before_run"] = out["pull_before_run"].lower()
    if out.get("ci_autofix") not in (None, "", "true", "false", "True", "False"):
        raise ValueError("ci_autofix must be true or false")
    if out.get("ci_autofix"):
        out["ci_autofix"] = out["ci_autofix"].lower()
    if out.get("web_access") and out["web_access"] not in WEB_ACCESS:
        raise ValueError(f"web_access must be one of {', '.join(WEB_ACCESS)}")
    for k in ("web_domains", "web_blocked"):
        if out.get(k):
            doms = [d.strip().lower() for d in out[k].replace(",", "\n").splitlines() if d.strip()]
            bad = [d for d in doms if not re.match(r"^[a-z0-9.-]{1,253}$", d) or "." not in d]
            if bad:
                raise ValueError(f"{k}: not a domain: {', '.join(bad[:3])}")
            out[k] = "\n".join(doms[:100])
    for k in ("sandbox_egress", "sandbox_install_egress"):
        if out.get(k):
            from .egress import hosts
            raw = [h.strip() for h in out[k].replace(",", "\n").splitlines() if h.strip()]
            ok = hosts(raw)
            if len(ok) != len(set(h.lower() for h in raw)):
                bad = [h for h in raw if h.lower() not in ok]
                raise ValueError(f"{k}: not a host name: {', '.join(bad[:3])}")
            out[k] = "\n".join(ok)
    if out.get("sandbox_install_network") and out["sandbox_install_network"] not in INSTALL_NETWORKS:
        raise ValueError(f"sandbox_install_network must be one of {', '.join(INSTALL_NETWORKS)}")
    if "components" in settings:
        out["components"] = clean_components(settings["components"])
    return out


def clean_components(items: Any) -> list[dict[str, str]]:
    """Extra sandboxes of a project (e.g. a Rust daemon next to a Python backend): each with its own
    image, install and check commands, run from `dir` inside the repository."""
    if items in (None, ""):
        return []
    if not isinstance(items, list):
        raise ValueError("components must be a list")
    out, seen = [], set()
    for c in items[:8]:
        if not isinstance(c, dict):
            raise ValueError("each component must be an object")
        name = str(c.get("name", "")).strip().lower()
        d = str(c.get("dir", "") or "").strip().strip("/")
        if not NAME_RX.match(name) or name in seen:
            raise ValueError(f"component name «{name}» invalid or repeated (lowercase letters, digits, - _)")
        if not DIR_RX.match(d) or ".." in d.split("/") or d.startswith("-"):
            raise ValueError(f"component {name}: dir must be a relative path inside the repository")
        if not str(c.get("image", "")).strip():
            raise ValueError(f"component {name}: an image is required")
        seen.add(name)
        out.append({"name": name, "dir": d, **{k: str(c.get(k) or "").strip() for k in COMPONENT_KEYS}})
    return out
