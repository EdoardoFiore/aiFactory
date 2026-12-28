"""Small per-project records the factory keeps outside the repository and the project settings: the confirmed
environment (environment.py), the deploy target (deploy.py). One JSON file per record under
data/projectdata/<project id>/, removed with the project."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from .config import DATA_DIR

ROOT = DATA_DIR / "projectdata"


def _dir(pid: str) -> Path:
    if not re.fullmatch(r"[\w-]{1,64}", pid or ""):
        raise ValueError("bad project id")
    return ROOT / pid


def get(pid: str, name: str) -> dict[str, Any] | None:
    try:
        return json.loads((_dir(pid) / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def put(pid: str, name: str, data: dict[str, Any] | None) -> None:
    d = _dir(pid)
    p = d / f"{name}.json"
    if data is None:
        p.unlink(missing_ok=True)
        return
    d.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def drop(pid: str) -> None:
    shutil.rmtree(_dir(pid), ignore_errors=True)
