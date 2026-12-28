"""Base images (node, python, alpine/socat …) the factory runs: which of them it pulled itself, and when it last
used each one. The janitor removes a base image only if the factory pulled it, no project or setting needs it
and nothing ran it for `base_image_days` (14): images the user pulled are never touched."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

from . import procs
from .config import DATA_DIR

REG = DATA_DIR / "base-images.json"
_LOCK = threading.Lock()


def _skip(image: str) -> bool:
    return not image or image.startswith("aifactory-")  # prepared and built images have their own rules


def load() -> dict[str, dict[str, Any]]:
    try:
        return json.loads(REG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(reg: dict[str, dict[str, Any]]) -> None:
    REG.parent.mkdir(parents=True, exist_ok=True)
    tmp = REG.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(REG)


async def _present(image: str) -> bool:
    try:
        p = await procs.spawn("docker", "image", "inspect", image, stdout=asyncio.subprocess.DEVNULL,
                              stderr=asyncio.subprocess.DEVNULL)
        await procs.communicate(p, 30)
        return p.returncode == 0
    except Exception:  # noqa: BLE001 - no docker: nothing to record
        return True


async def note(image: str) -> None:
    """Call before running `image`: records whether the factory is about to pull it, and the time of use."""
    if _skip(image):
        return
    with _LOCK:
        known = image in load()
    pulled = None if known else not await _present(image)
    with _LOCK:
        reg = load()
        e = reg.setdefault(image, {"pulled": bool(pulled), "first": time.time()})
        e["last"] = time.time()
        _save(reg)


def forget(image: str) -> None:
    with _LOCK:
        reg = load()
        if reg.pop(image, None) is not None:
            _save(reg)
