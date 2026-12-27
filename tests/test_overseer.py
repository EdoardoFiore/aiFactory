import asyncio
import shlex
import subprocess
from pathlib import Path

import pytest

from factory.db import DB
from factory.events import EventBus
from factory.overseer import Overseer, store
from factory.overseer.devbox import DevBox
from factory.overseer.engine import MockEngine, check_path, plugin_dirs
from factory.overseer.tools import ToolBox, slug
from factory.skills import SkillRegistry


def _svc(tmp_path: Path, engine=None) -> Overseer:
    db = DB(tmp_path / "f.db")
    return Overseer(db, EventBus(db), engine or MockEngine())


async def _idle(svc: Overseer, cid: str) -> dict:
    for _ in range(200):
        c = svc.get(cid)
        if not c["busy"]:
            return c
        await asyncio.sleep(0.02)
    raise AssertionError("turn did not end")


def test_an_idea_gets_an_interview_then_a_delivery(tmp_path):
    async def go():
        svc = _svc(tmp_path)
        conv = svc.create("Vorrei un gestionale per uno studio di fisioterapia")
        c = await _idle(svc, conv["id"])
        assert c["status"] == "waiting_user"
        card = next(i for i in c["items"] if i["kind"] == "card")
        assert card["questions"][0]["recommended"] == "Solo lo staff"
        c = svc.answer(conv["id"], card["id"], {"users": "Solo lo staff"}, delegate=True)
        c = await _idle(svc, conv["id"])
        kinds = [i["kind"] for i in c["items"]]
        assert kinds[0] == "user" and "delivery" in kinds and c["status"] == "idle"
        sent = [i for i in c["items"] if i["kind"] == "user"][-1]["text"]
        assert "Solo lo staff" in sent and "(decidi tu)" in sent and "decidi tu" in sent.lower()
        with pytest.raises(ValueError):
            svc.answer(conv["id"], card["id"], {})  # a card is answered once
    asyncio.run(go())


def test_a_message_sent_while_the_agent_works_waits_for_the_next_turn(tmp_path):
    class Slow(MockEngine):
        def __init__(self):
            self.texts = []

        async def run(self, conv, text, tb, emit):
            self.texts.append(text)
            await asyncio.sleep(0.15)
            emit("text", {"text": "ok"})
            return {"cost": 0.01, "session_id": "s1", "subtype": "success", "is_error": False, "model": "m"}

    async def go():
        eng = Slow()
        svc = _svc(tmp_path, eng)
        conv = svc.create("primo")
        await asyncio.sleep(0.03)
        svc.post(conv["id"], "secondo")
        svc.post(conv["id"], "terzo")
        c = await _idle(svc, conv["id"])
        assert eng.texts == ["primo", "secondo\n\nterzo"]
        assert c["sdk_session"] == "s1" and c["turns"] == 2 and abs(c["spent"] - 0.02) < 1e-9
        assert svc.db.spend_since(0) == pytest.approx(0.02)  # the usage table counts for the global caps
    asyncio.run(go())


def test_stop_interrupts_the_engine_and_the_turn_ends(tmp_path):
    class Long(MockEngine):
        def __init__(self):
            self.stop = asyncio.Event()

        async def interrupt(self, cid):
            self.stop.set()
            return True

        async def run(self, conv, text, tb, emit):
            await self.stop.wait()
            return {"cost": 0.03, "session_id": "s", "subtype": "error_during_execution", "is_error": True,
                    "model": "m"}

    async def go():
        svc = _svc(tmp_path, Long())
        conv = svc.create("lavora a lungo")
        await asyncio.sleep(0.05)
        await svc.stop(conv["id"])
        c = await _idle(svc, conv["id"])
        assert c["spent"] == pytest.approx(0.03)  # the interrupted turn's cost is known and recorded
        assert any("Interrott" in i.get("text", "") for i in c["items"] if i["kind"] == "error")
    asyncio.run(go())


def test_the_turn_is_capped_by_the_factory_budget(tmp_path):
    svc = _svc(tmp_path)
    conv = store.new("x", max_usd=50)
    assert 0 < svc.turn_cap(conv) <= 50
    conv["spent"] = 49.5
    assert svc.turn_cap(conv) == pytest.approx(0.5)


def test_file_tools_stay_in_the_conversation(tmp_path):
    ws, scratch, ro = tmp_path / "ws", tmp_path / "scratch", tmp_path / "other"
    for d in (ws, scratch, ro):
        d.mkdir()
    w, r = [ws, scratch], [ro]
    assert check_path("Write", {"file_path": str(ws / "a.ts")}, w, r) is None
    assert check_path("Read", {"file_path": str(ro / "x.md")}, w, r) is None
    assert "outside" in check_path("Write", {"file_path": str(ro / "x.md")}, w, r)
    assert "outside" in check_path("Read", {"file_path": "/etc/passwd"}, w, r)
    assert "outside" in check_path("Edit", {"file_path": str(ws / ".." / "other" / "x")}, w, r)
    assert "git internals" in check_path("Edit", {"file_path": str(ws / ".git" / "config")}, w, r)
    assert check_path("Glob", {"pattern": "**/*.ts"}, w, r) is None


def test_bash_commands_run_in_the_dev_box():
    box = DevBox("abc123")
    cmd = box.wrap("cd app && npm test -- --run 'x y'", "/data/ws/ov-abc123")
    parts = shlex.split(cmd)
    assert parts[:5] == ["docker", "exec", "-i", "-w", "/data/ws/ov-abc123"]
    assert parts[5] == "factory-dev-abc123" and parts[-1] == "cd app && npm test -- --run 'x y'"


def test_a_new_product_becomes_a_registered_project_with_its_own_branch(tmp_path, monkeypatch):
    async def go():
        svc = _svc(tmp_path)
        conv = store.new("fisio")

        async def no_box(self):
            return None
        monkeypatch.setattr(ToolBox, "ensure_box", no_box)
        tb = ToolBox(svc, conv["id"])
        out = await tb.project_create("Gestionale Fisio", "Studio di fisioterapia")
        c = store.load(conv["id"])
        assert c["project_id"] and c["branch"] == f"factory/ov-{conv['id']}"
        repo = Path(svc.db.get_project(c["project_id"])["path"])
        assert repo.name == "gestionale-fisio" and (Path(c["workspace"]) / "README.md").exists()
        branches = subprocess.run(["git", "branch", "--list"], cwd=repo, capture_output=True, text=True).stdout
        assert "factory/ov-" in branches and "ready" in out
        assert "error" in await tb.project_create("Altro")  # one project per conversation
    asyncio.run(go())


def test_slug():
    assert slug("Gestionale Fisio – Studio") == "gestionale-fisio-studio"
    assert slug("!!!") == "progetto"


def test_the_overseer_loads_its_workflows_and_the_vendored_plugins_as_skills():
    names = {p.name for p in plugin_dirs()}
    assert "overseer" in names
    reg = SkillRegistry()
    listed = {s["name"]: s for s in reg.list()}
    for n in ("aifactory:new-product", "aifactory:feature", "aifactory:review", "aifactory:demo",
              "aifactory:deliver"):
        assert listed[n]["plugin"] == "aifactory" and listed[n]["description"]
