"""Agent Skills (SKILL.md folders): discovery and prompt injection for agents of any provider."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import SKILLS_DIR


@dataclass
class Skill:
    name: str
    description: str
    dir: Path
    source: str  # local | vendor
    body: str
    meta: dict[str, Any]

    def files(self, limit: int = 80) -> list[str]:
        out = []
        for p in sorted(self.dir.rglob("*.md")):
            rel = p.relative_to(self.dir).as_posix()
            if rel == "SKILL.md" or "/examples/" in f"/{rel}" or rel.startswith("."):
                continue
            out.append(rel)
            if len(out) >= limit:
                break
        return out

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "dir": str(self.dir),
                "source": self.source, "files": self.files(), "chars": len(self.body)}


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            meta = yaml.safe_load(text[3:end]) or {}
            return meta, text[end + 4:].lstrip("\n")
    return {}, text


class SkillRegistry:
    def __init__(self, root: Path = SKILLS_DIR):
        self.root = root
        self.skills: dict[str, Skill] = {}
        self.reload()

    def reload(self) -> None:
        self.skills = {}
        if not self.root.exists():
            return
        candidates = [(p, "local") for p in self.root.glob("*/SKILL.md") if p.parent.name != "vendor"]
        candidates += [(p, "vendor") for p in self.root.glob("vendor/*/SKILL.md")]
        for path, source in candidates:
            meta, body = parse_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
            name = str(meta.get("name") or path.parent.name)
            self.skills[name] = Skill(name, str(meta.get("description", "")).strip(), path.parent.resolve(),
                                      source, body, meta)

    def get(self, name: str) -> Skill | None:
        return self.skills.get(name)

    def list(self) -> list[dict[str, Any]]:
        return [s.as_dict() for s in sorted(self.skills.values(), key=lambda s: s.name)]

    def template_view(self) -> dict[str, dict[str, str]]:
        return {n: {"name": n, "dir": str(s.dir), "description": s.description} for n, s in self.skills.items()}

    def prompt_block(self, names: list[str]) -> str:
        blocks = []
        for n in names:
            s = self.skills.get(n)
            if not s:
                continue
            body = s.body.replace("$SKILL_DIR", str(s.dir))
            files = s.files()
            ref = ""
            if files:
                ref = ("\n\nReference files of this skill (open them with the read_skill tool, "
                       f"skill=\"{n}\"): " + ", ".join(files))
            blocks.append(f'<skill name="{n}">\n{body.strip()}{ref}\n</skill>')
        if not blocks:
            return ""
        return ("\n\n# Skills\nFollow these skills where they apply to your task. You cannot run their "
                "scripts unless a tool lets you; use their guidance.\n\n" + "\n\n".join(blocks))

    def resolve_file(self, name: str, rel: str) -> Path:
        s = self.skills.get(name)
        if not s:
            raise FileNotFoundError(f"unknown skill {name}")
        p = (s.dir / rel).resolve()
        if not p.is_relative_to(s.dir):
            raise PermissionError("path outside the skill directory")
        if not p.is_file():
            raise FileNotFoundError(f"{rel} not found in skill {name}")
        return p
