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


def test_a_delegated_turn_that_stops_without_delivering_is_nudged_once(tmp_path):
    class Stops(MockEngine):
        def __init__(self):
            self.texts = []

        async def run(self, conv, text, tb, emit):
            self.texts.append(text)
            emit("text", {"text": "aspetto il revisore"})
            return {"cost": 0, "session_id": "s", "subtype": "success", "is_error": False, "model": "m"}

    async def go():
        eng = Stops()
        svc = _svc(tmp_path, eng)
        conv = store.new("x")
        svc.settings(conv["id"], autonomy="delegated")
        svc.post(conv["id"], "costruisci")
        c = await _idle(svc, conv["id"])
        assert len(eng.texts) == 2 and "messaggio automatico" in eng.texts[1]  # one nudge, not a loop
        assert [i for i in c["items"] if i["kind"] == "user"][-1].get("auto")
        svc.settings(conv["id"], autonomy="guided")
        svc.post(conv["id"], "altro")
        await _idle(svc, conv["id"])
        assert len(eng.texts) == 3  # guided: the user decides what happens next
    asyncio.run(go())


def test_the_janitor_keeps_the_worktree_of_a_live_conversation(tmp_path):
    import os
    import time as _t

    from factory import janitor
    from factory.config import DATA_DIR
    conv = store.new("x")
    live, gone = DATA_DIR / "workspaces" / f"ov-{conv['id']}", DATA_DIR / "workspaces" / "ov-deadbeef00"
    for d in (live, gone):
        d.mkdir(parents=True, exist_ok=True)
        old = _t.time() - 7 * 86400
        os.utime(d, (old, old))
    names = {w["name"] for w in janitor.stray_workspaces(set(), set())}
    assert live.name not in names and gone.name in names


def test_a_replayed_result_is_not_the_end_of_the_turn():
    from types import SimpleNamespace as NS

    from factory.overseer.engine import stale
    assert stale(NS(subtype="success", usage={"input_tokens": 0, "output_tokens": 0}))
    assert not stale(NS(subtype="success", usage={"input_tokens": 3, "output_tokens": 10}))
    assert not stale(NS(subtype="error_during_execution", usage={}))  # errors end the turn even without tokens


def test_a_turn_record_says_which_agents_did_what_with_which_model(tmp_path):
    from types import SimpleNamespace as NS

    from factory.overseer.engine import TurnStats
    st = TurnStats()
    st.message(None, "claude-sonnet-5-6", [NS(name="Skill", id="s", input={"skill": "aifactory:new-product"}),
                                         NS(name="Bash", id="b1", input={"command": "ls"}),
                                         NS(name="ToolSearch", id="t", input={}),
                                         NS(name="Agent", id="a1", input={"subagent_type": "goldfish",
                                                                          "description": "review"})])
    st.message("a1", "claude-haiku-5-5", [NS(name="Read", id="r", input={}), NS(name="Bash", id="b2", input={})])
    out = st.finish({"claude-sonnet-5-6": {"costUSD": 0.2, "inputTokens": 10, "cacheReadInputTokens": 90,
                                           "outputTokens": 5}})
    assert out["tools"] == {"Skill": 1, "Bash": 1, "Agent": 1}
    assert out["agents"] == [{"type": "goldfish", "task": "review", "model": "claude-haiku-5-5", "tools": 2,
                              "parent": ""}]
    assert out["models"]["claude-sonnet-5-6"] == {"cost": 0.2, "tokens_in": 100, "tokens_out": 5}
    assert out["skills"] == ["aifactory:new-product"]


def test_every_turn_leaves_a_record_in_the_conversation(tmp_path):
    async def go():
        svc = _svc(tmp_path)
        conv = svc.create("idea")
        c = await _idle(svc, conv["id"])
        assert len(c["log"]) == 1 and c["log"][0]["request"] == "idea"
        assert any(i["kind"] == "turn" for i in c["items"])
    asyncio.run(go())


def test_activity_sums_turns_agents_and_models(tmp_path):
    async def go():
        svc = _svc(tmp_path)
        conv = svc.create("idea")
        await _idle(svc, conv["id"])
        store_conv = store.load(conv["id"])
        store_conv["log"][0]["agents"] = [{"type": "goldfish"}, {"type": "worker"}]
        store_conv["log"][0]["models"] = {"m": {"cost": 0.5, "tokens_in": 1, "tokens_out": 2}}
        store.save(store_conv)
        a = svc.activity()
        mine = next(c for c in a["conversations"] if c["id"] == conv["id"])
        assert mine["agents"] == 2 and mine["turns"] == 1
        assert a["by_agent"]["goldfish"] >= 1 and a["by_model"]["m"]["cost"] >= 0.5
    asyncio.run(go())


def test_the_overseer_keeps_its_prompt_cache_across_long_waits(tmp_path, monkeypatch):
    from factory.overseer import engine as E
    env = E._env(tmp_path)
    assert env["ENABLE_PROMPT_CACHING_1H"] == "1" and E.wait_cap() < 60  # a wait returns before the cache expires
    import factory.config as C
    real = C.limits_config
    monkeypatch.setattr(C, "limits_config", lambda: {**real(), "overseer": {"cache_ttl": "5m"}})
    assert "ENABLE_PROMPT_CACHING_1H" not in E._env(tmp_path) and E.wait_cap() == 90


def test_a_resumed_session_costs_only_its_new_turn():
    """The CLI reports a resumed session's cost since the session started: the turn costs the difference."""
    from factory.overseer.engine import prior, turn_cost
    conv = {"log": [{"cost": 1.794, "models": {"claude-haiku-5-5": {"cost": 1.794, "tokens_in": 17606398, "tokens_out": 247950}}},
                    {"cost": 0.0, "models": {}}]}
    before = prior(conv)
    assert before[0] == 1.794
    models = {"claude-haiku-5-5": {"cost": 1.794, "tokens_in": 17606398, "tokens_out": 247950},
              "claude-sonnet-5-6": {"cost": 1.032, "tokens_in": 725493, "tokens_out": 1236}}
    cost, per, raw = turn_cost(before, 2.826, models, 725493)
    assert cost == 1.032 and list(per) == ["claude-sonnet-5-6"] and raw == models
    # the next turn reads the totals the new entry kept
    conv["log"].append({"cost": cost, "sdk_cost": 2.826, "sdk_models": raw, "models": per})
    assert prior(conv) == (2.826, raw)
    # a new session counts from zero: nothing is subtracted
    fresh = {"claude-sonnet-5-6": {"cost": 0.4, "tokens_in": 300000, "tokens_out": 900}}
    assert turn_cost(prior(conv), 0.4, fresh, 300000)[0] == 0.4
    assert turn_cost(None, 0.4, fresh, 300000)[0] == 0.4
