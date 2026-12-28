"""The elephant's gates (plan, delivery), approvals, reports and the Telegram bridge, with the goldfish faked."""
import asyncio
from pathlib import Path

import pytest

from factory.db import DB
from factory.events import EventBus
from factory.overseer import Overseer, reports, store
from factory.overseer import tasks as T
from factory.overseer.engine import MockEngine
from factory.overseer.telegram import OvTelegram, is_task_run
from factory.overseer.tools import ToolBox


class FakeTasks:
    """Goldfish that finish at once with a scripted result per task type."""

    def __init__(self, results: dict, conv_tasks: list | None = None):
        self.results, self.started = results, []
        self.conv_tasks = conv_tasks

    async def start(self, task, inputs, label="", factory=False):
        rid = f"r{len(self.started)}"
        self.started.append((task, inputs))
        return {"id": rid, "task": task}

    async def wait(self, ids, timeout_min=0):
        out = []
        for rid in ids:
            task = self.started[int(rid[1:])][0] if rid[1:].isdigit() and int(rid[1:]) < len(self.started) else "review"
            res = self.results.get(task)
            if isinstance(res, list):
                res = res.pop(0)
            out.append({"id": rid, "status": "done", "result": res})
        return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = DB(tmp_path / "f.db")
    svc = Overseer(db, EventBus(db), MockEngine())
    svc.posted = []
    monkeypatch.setattr(svc, "_start", lambda cid, text: svc.posted.append(text))  # no agent turn here
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = store.new("fisio")
    conv.update(workspace=str(ws), base="b0", cycle_base="b0")
    store.save(conv)
    tb = ToolBox(svc, conv["id"])
    state = {"head": "h1", "tasks": FakeTasks({})}

    async def head(self):
        return state["head"]

    async def clean(ws):
        return []
    monkeypatch.setattr(ToolBox, "_head", head)
    monkeypatch.setattr(ToolBox, "tasks", property(lambda self: state["tasks"]))
    monkeypatch.setattr(T, "dirty", clean)
    return svc, tb, conv["id"], state


def _plan_check(verdict):
    return {"verdict": verdict, "summary": "ok" if verdict == "approve" else "manca il GDPR", "must_fix": [] if verdict == "approve" else ["GDPR"]}


def test_an_approved_plan_waits_for_the_user_in_guided_mode(env):
    svc, tb, cid, state = env
    state["tasks"] = FakeTasks({"plan-check": _plan_check("approve")})
    out = asyncio.run(tb.plan_submit("gestionale", "piano", [{"id": 1, "title": "agenda"}], 3))
    c = store.load(cid)
    assert "awaiting_user" in out and c["plan"]["status"] == "awaiting_user"
    card = next(i for i in c["items"] if i.get("card") == "plan")
    asyncio.run(svc.decide(cid, card["id"], True))
    assert store.load(cid)["plan"]["status"] == "approved"
    with pytest.raises(ValueError):
        asyncio.run(svc.decide(cid, card["id"], True))


def test_a_delegated_plan_needs_only_the_critic_and_a_rejected_one_gets_two_rounds(env):
    svc, tb, cid, state = env
    svc.settings(cid, autonomy="delegated")
    state["tasks"] = FakeTasks({"plan-check": [_plan_check("revise"), _plan_check("revise")]})
    assert '"revise"' in asyncio.run(tb.plan_submit("r", "p", []))
    assert store.load(cid)["plan"]["status"] == "revise"
    out = asyncio.run(tb.plan_submit("r", "p2", [], answers="GDPR: fuori ambito"))
    assert "awaiting_user" in out  # second round: the user decides
    assert state["tasks"].started[1][1]["round"] == 2 and "GDPR" in state["tasks"].started[1][1]["previous"]
    state["tasks"] = FakeTasks({"plan-check": _plan_check("approve")})
    store.load(cid)
    svc.update_conv(cid, lambda c: c["plan"].update(status="revise"))
    asyncio.run(tb.plan_submit("r", "p3", []))
    assert store.load(cid)["plan"]["status"] == "approved"


def test_a_late_critic_verdict_is_collected_without_a_second_check(env):
    svc, tb, cid, state = env
    svc.settings(cid, autonomy="delegated")
    tasks = FakeTasks({"plan-check": _plan_check("approve")})
    real_wait, slow = tasks.wait, {"n": 1}

    async def wait(ids, timeout_min=0):
        if slow["n"]:
            slow["n"] -= 1
            return [{"id": ids[0], "status": "running", "note": "still running"}]
        return await real_wait(ids, timeout_min)
    tasks.wait = wait
    state["tasks"] = tasks
    assert "still running" in asyncio.run(tb.plan_submit("r", "p", []))
    assert store.load(cid)["plan_pending"]["run"] == "r0"
    assert '"approved"' in asyncio.run(tb.plan_submit("r", "p", []))
    assert len(tasks.started) == 1 and "plan_pending" not in store.load(cid)


def _ready(svc, cid, monkeypatch, checks_ok=True):
    async def checks(self):
        res = {"head": "h1", "ok": checks_ok, "results": [] if checks_ok else
               [{"name": "test", "ok": False, "cmd": "npm test", "code": 1, "tail": "1 failed", "seconds": 2}]}
        self._update(lambda c: c.update(checks=res))
        return "ok"
    monkeypatch.setattr(ToolBox, "checks_run", checks)


def test_delivery_of_changed_code_needs_plan_checks_review_and_screenshots(env, monkeypatch):
    svc, tb, cid, state = env
    _ready(svc, cid, monkeypatch, checks_ok=False)
    out = asyncio.run(tb.deliver("fatto", ["agenda"]))
    assert out.startswith("refused") and "plan" in out and "check test failed" in out
    assert "review" in out and "screenshots" in out
    assert not any(i["kind"] == "delivery" for i in store.load(cid)["items"])
    # a waiver with its reason lets each gate pass, and the verifier has the last word
    state["tasks"] = FakeTasks({"verify": {"verdict": "pass", "summary": "ok", "items": []}})
    waivers = [{"check": k, "reason": "motivo"} for k in ("plan", "test", "review", "screenshots")]
    out = asyncio.run(tb.deliver("fatto", ["agenda"], waivers=waivers))
    assert "delivery card" in out
    c = store.load(cid)
    d = next(i for i in c["items"] if i["kind"] == "delivery")
    assert {w["check"] for w in d["waivers"]} == {"plan", "test", "review", "screenshots"}
    assert d["verify"]["verdict"] == "pass" and c["cycle_base"] == "h1"


def test_the_verifier_sends_back_once_then_the_user_sees_its_findings(env, monkeypatch):
    svc, tb, cid, state = env
    _ready(svc, cid, monkeypatch)
    svc.update_conv(cid, lambda c: (c.update(plan={"status": "approved", "request": "r"},
                                             tasks=[{"id": "rv", "task": "review", "status": "done", "head": "h1"}]),
                                    store.add_item(c, "shot", head="h1", path="a.png", width=1280)))
    fail = {"verdict": "fail", "summary": "no", "blocking": ["export PDF non esiste"], "items": []}
    state["tasks"] = FakeTasks({"verify": [fail, dict(fail)], "review": {"verdict": "ok"}})
    out = asyncio.run(tb.deliver("fatto", ["export PDF"]))
    assert "refused" in out and store.load(cid)["verify_round"] == 1
    out = asyncio.run(tb.deliver("fatto", ["export PDF"], answers=[{"finding": "export", "reason": "rimosso"}]))
    assert "open findings" in out
    d = next(i for i in store.load(cid)["items"] if i["kind"] == "delivery")
    assert d["verify"]["verdict"] == "fail" and d["answers"][0]["reason"] == "rimosso"


def test_an_unchanged_workspace_delivers_without_gates(env):
    svc, tb, cid, state = env
    state["head"] = "b0"
    assert "delivery card" in asyncio.run(tb.deliver("solo un'analisi"))


def test_a_budget_change_is_an_approval_card(env):
    svc, tb, cid, state = env
    out = asyncio.run(tb.request_action("budget", {"max_usd": 25}, "serve di più"))
    assert "error" not in out
    card = next(i for i in store.load(cid)["items"] if i.get("card") == "action")
    asyncio.run(svc.decide(cid, card["id"], True))
    assert store.load(cid)["max_usd"] == 25


def test_the_conversation_warns_once_at_80_percent_of_its_budget(env):
    svc, tb, cid, state = env
    svc.update_conv(cid, lambda c: c.update(max_usd=10, spent=8.5))
    svc.update_conv(cid, lambda c: c.update(spent=9))
    assert sum(1 for i in store.load(cid)["items"] if i["kind"] == "budget") == 1


def test_the_catalog_lists_every_goldfish_task():
    names = {t["name"] for t in T.catalog()}
    assert {"needs", "plan-check", "build", "review", "security", "verify", "design-review"} <= names
    text = T.catalog_text()
    assert "plan-check" not in text.split("factory only")[0] or "factory" in text


def test_reports_are_plain_text(env):
    svc, tb, cid, state = env
    for name, fn in reports.REPORTS.items():
        assert isinstance(fn(svc), str) and fn(svc)


def test_goldfish_runs_are_recognised_by_their_conversation_tag():
    assert is_task_run({"limits": {"conversation": "abc"}})
    assert is_task_run({"limits": '{"conversation": "abc"}'})
    assert not is_task_run({"limits": {}}) and not is_task_run(None)


class FakeMessenger:
    def __init__(self):
        self.sent = []

    async def _reply(self, token, chat_id, text, markup=None):
        self.sent.append(("reply", chat_id, text, markup))

    async def _tg(self, token, method, **kw):
        self.sent.append((method, kw.get("chat_id"), kw.get("text"), kw.get("reply_markup")))
        return {"ok": True, "result": {"message_id": len(self.sent)}}

    def _quiet(self):
        return False


def _bridge(env, monkeypatch, tmp_path):
    from factory import appsettings as AS
    from factory.overseer import telegram as TG
    svc, tb, cid, state = env
    monkeypatch.setattr(TG, "STATE", tmp_path / "tg.json")
    prefs = AS.load_prefs()
    prefs["telegram"]["chats"] = [{"id": 7}]
    monkeypatch.setattr(AS, "load_prefs", lambda: prefs)
    m = FakeMessenger()
    return svc, cid, m, OvTelegram(m, svc)


def _texts(m, method="sendMessage"):
    return [s[2] or "" for s in m.sent if s[0] == method]


def test_telegram_opens_a_conversation_as_if_it_started_there_and_answers_questions_one_at_a_time(env, monkeypatch, tmp_path):
    svc, cid, m, bridge = _bridge(env, monkeypatch, tmp_path)
    svc.update_conv(cid, lambda c: (store.add_item(c, "user", text="gestionale per lo studio"),
                                    store.add_item(c, "assistant", text="Ciao **mondo**")))
    asyncio.run(bridge.open_conv("t", 7, cid))
    sent = _texts(m)
    assert "fisio" in sent[0] and any("👤 gestionale" in t and "<b>mondo</b>" in t for t in sent)
    assert bridge.current(7) == cid
    svc.update_conv(cid, lambda c: (c.update(via="telegram"), store.add_item(c, "card", card="questions", answered=False, questions=[
        {"id": "who", "question": "Chi usa?", "options": ["Staff", "Pazienti"], "recommended": "Staff"},
        {"id": "how", "question": "Come si chiama?", "options": []}])))
    asyncio.run(bridge.on_conv("t", cid))
    assert any("Chi usa?" in t for t in _texts(m))
    n = len(m.sent)
    asyncio.run(bridge.on_conv("t", cid))  # each item once
    assert len(m.sent) == n
    answered = {}
    monkeypatch.setattr(svc, "answer", lambda c, card, ans, delegate=False, note="", via="": answered.update(ans))
    key = next(iter(bridge.asks))
    asyncio.run(bridge.callback("t", 7, 1, f"ovq:{key}:1"))      # Pazienti
    asyncio.run(bridge.callback("t", 7, 1, f"ovq:{key}:prev"))   # back: the answer is kept
    assert bridge.asks[key].index == 0 and bridge.asks[key].answers["who"] == "Pazienti"
    asyncio.run(bridge.callback("t", 7, 1, f"ovq:{key}:next"))
    asyncio.run(bridge.text("t", 7, "Articola", 99))               # typed: my own answer
    assert bridge.asks[key].review() and not answered
    asyncio.run(bridge.callback("t", 7, 1, f"ovq:{key}:send"))
    assert answered == {"who": "Pazienti", "how": "Articola"} and not bridge.asks
    # home cleans the chat: the conversation's messages, the user's own included
    asyncio.run(bridge.home("t", 7))
    deleted = {s[1] for s in m.sent if s[0] == "deleteMessage"}
    assert deleted and bridge.current(7) is None and bridge._ch(7)["msgs"] == []


def test_telegram_menus_edit_one_screen_and_notices_ring_then_go(env, monkeypatch, tmp_path):
    svc, cid, m, bridge = _bridge(env, monkeypatch, tmp_path)
    asyncio.run(bridge.home("t", 7))
    screen = bridge._ch(7)["screen"]
    assert screen and "aiFactory" in _texts(m)[-1]
    for data in ("ovm:chats", "ovm:sum:7", "ovm:mon", "ovm:back", "ovm:home"):
        asyncio.run(bridge.callback("t", 7, screen, data))
    assert bridge._ch(7)["screen"] == screen and len(_texts(m)) == 1  # always the same message, edited
    assert any("Riepilogo" in t for t in _texts(m, "editMessageText"))
    # a card of a conversation not open here rings a notice, with the item in the highlights
    svc.update_conv(cid, lambda c: (c.update(via="telegram"),
                                    store.add_item(c, "card", card="plan", answered=False, slices=[])))
    asyncio.run(bridge.on_conv("t", cid))
    assert cid in bridge._ch(7)["notices"] and "ti aspetta" in _texts(m)[-1]
    assert any(c == cid for _, c in bridge.highlights())
    notice = bridge._ch(7)["notices"][cid]
    asyncio.run(bridge.callback("t", 7, notice, f"ovm:open:{cid}"))
    assert ("deleteMessage", 7, None, None) in [(s[0], s[1], s[2], s[3]) for s in m.sent] and bridge._ch(7)["notices"] == {}
    assert any("Piano da avviare" in t for t in _texts(m))


def test_a_typed_home_shows_a_new_menu_and_every_section_renders(env, monkeypatch, tmp_path):
    from factory.overseer import reports as R
    svc, cid, m, bridge = _bridge(env, monkeypatch, tmp_path)
    from factory import dockerinfo

    async def snap():
        return {"available": True, "containers": [{"name": "factory-dev-x", "kind": "dev box della chat", "state": "running",
                                                   "status": "Up 3 minutes", "cpu": "1%", "mem": "40MiB / 2GiB"}],
                "images": [], "disk": [{"type": "immagini", "size": "1GB", "reclaimable": "0B"}]}
    monkeypatch.setattr(dockerinfo, "snapshot", snap)
    asyncio.run(bridge.home("t", 7))
    old = bridge._ch(7)["screen"]
    # the user deleted the chat on their side: editing the old menu would show nothing
    asyncio.run(bridge.command("t", 7, "/home", "", 55))
    new = bridge._ch(7)["screen"]
    assert new != old and ("deleteMessage", 7) in [(x[0], x[1]) for x in m.sent]
    for sec in R.MONITOR:
        asyncio.run(bridge.callback("t", 7, new, f"ovm:mon:{sec}"))
        assert R.MONITOR[sec] in _texts(m, "editMessageText")[-1]
    asyncio.run(bridge.callback("t", 7, new, "ovm:sum:7"))
    for sec in R.SUMMARY:
        asyncio.run(bridge.callback("t", 7, new, f"ovm:ss:{sec}"))
        assert R.SUMMARY[sec] in _texts(m, "editMessageText")[-1]
    assert bridge._ch(7)["screen"] == new
    bridge._stop_monitor(7)


def test_telegram_palette_commands(env, monkeypatch, tmp_path):
    svc, cid, m, bridge = _bridge(env, monkeypatch, tmp_path)
    for cmd in ("/stato", "/errori", "/oggi", "/chats", "/help", "/home", "/back"):
        assert asyncio.run(bridge.command("t", 7, cmd, ""))
    assert not asyncio.run(bridge.command("t", 7, "/runs", ""))
    asyncio.run(bridge.command("t", 7, "/chats", ""))
    kb = [s[3] for s in m.sent if s[3] and "inline_keyboard" in s[3]][-1]["inline_keyboard"]
    assert any(b[0]["callback_data"] == f"ovm:open:{cid}" for b in kb[:-2])
    asyncio.run(bridge.callback("t", 7, None, f"ovc:{cid}"))
    assert bridge.current(7) == cid


def test_a_project_without_knowledge_gets_an_onboarding_after_its_first_delivery(env, tmp_path):
    from factory import projects as P
    svc, tb, cid, state = env
    repo = tmp_path / "repo"
    repo.mkdir()
    pid = P.register(svc.db, "Studio Prova", str(repo), {})["id"]
    svc.update_conv(cid, lambda c: c.update(project_id=pid))
    proj = svc.db.get_project(pid)
    k = tb.knowledge(proj)
    assert k["dir"].endswith(f"studio-prova-{pid[:6]}") and not k["ready"]
    state["head"] = "b0"  # nothing changed: a delivery without gates
    out = asyncio.run(tb.deliver("analisi"))
    assert "onboarding" in out and state["tasks"].started[-1] == ("onboarding", {"head": "b0"})
    (Path(k["dir"])).mkdir(parents=True, exist_ok=True)
    (Path(k["dir"]) / "PROJECT.md").write_text("# x")
    assert tb.knowledge(proj)["ready"]
    n = len(state["tasks"].started)
    asyncio.run(tb.deliver("ancora"))
    assert len(state["tasks"].started) == n  # knowledge present: no new onboarding


def test_a_message_written_in_the_panel_is_not_copied_to_telegram(env, monkeypatch, tmp_path):
    import time
    from factory import appsettings as AS
    from factory.overseer import telegram as TG
    svc, tb, cid, state = env
    monkeypatch.setattr(TG, "STATE", tmp_path / "tg.json")
    prefs = AS.load_prefs()
    prefs["telegram"]["chats"] = [{"id": 7}]
    monkeypatch.setattr(AS, "load_prefs", lambda: prefs)
    m = FakeMessenger()
    bridge = OvTelegram(m, svc)
    bridge.set_current(7, cid)
    svc.post(cid, "dal pannello")  # via pannello
    assert store.load(cid)["via"] == "pannello"
    m.panel_seen = time.time()  # the panel is in use: nothing goes to the phone
    svc.update_conv(cid, lambda c: (store.add_item(c, "assistant", text="risposta"),
                                    store.add_item(c, "delivery", summary="fatto")))
    asyncio.run(bridge.on_conv("t", cid))
    assert m.sent == []
    m.panel_seen = 0  # away from the panel: what needs the user arrives, the chatter does not
    svc.update_conv(cid, lambda c: (store.add_item(c, "assistant", text="altro"),
                                    store.add_item(c, "error", text="rotto")))
    asyncio.run(bridge.on_conv("t", cid))
    texts = " ".join(s[2] or "" for s in m.sent)
    assert "rotto" in texts and "altro" not in texts


def test_the_dev_box_of_a_quiet_conversation_is_stopped(env, monkeypatch):
    from factory import procs
    svc, tb, cid, state = env
    stopped = []
    box = svc.box(cid)

    async def fake_stop():
        stopped.append(cid)
        procs.CONTAINERS.discard(box.name)
    monkeypatch.setattr(box, "stop", fake_stop)
    procs.CONTAINERS.add(box.name)
    svc.update_conv(cid, lambda c: c.update(status="idle"))
    assert asyncio.run(svc.reap_idle_boxes(idle_s=3600)) == []  # recent activity: kept
    svc.update_conv(cid, lambda c: c.update(status="working"))
    assert asyncio.run(svc.reap_idle_boxes(idle_s=-1)) == []  # still working: kept
    svc.update_conv(cid, lambda c: c.update(status="idle"))
    assert asyncio.run(svc.reap_idle_boxes(idle_s=-1)) == [cid] and stopped == [cid]


def test_closing_a_card_starts_no_turn_and_the_agent_learns_it_next(env):
    svc, tb, cid, state = env
    asyncio.run(tb.request_action("budget", {"max_usd": 25}, "serve di più"))
    card = next(i for i in store.load(cid)["items"] if i.get("card") == "action")
    svc.update_conv(cid, lambda c: c.update(status="waiting_user"))
    before = len(svc.posted)
    svc.close_card(cid, card["id"], "va bene così")
    c = store.load(cid)
    assert len(svc.posted) == before  # nothing spent
    assert c["status"] == "idle" and c["max_usd"] != 25
    assert next(i for i in c["items"] if i["id"] == card["id"])["closed"]
    svc.post(cid, "ciao")
    assert "chiuso senza decidere" in svc.posted[-1] and svc.posted[-1].endswith("ciao")
    assert "pending_notes" not in store.load(cid)
    import pytest
    with pytest.raises(ValueError):
        svc.close_card(cid, card["id"])


def test_a_decided_deploy_target_needs_its_package_and_a_passing_install_trial(env, monkeypatch, tmp_path):
    import json as _json
    from factory import deploy as D
    from factory import projects as P
    svc, tb, cid, state = env
    _ready(svc, cid, monkeypatch)
    repo = tmp_path / "repo2"
    repo.mkdir()
    pid = P.register(svc.db, "Pacco", str(repo), {})["id"]
    svc.update_conv(cid, lambda c: (c.update(project_id=pid, plan={"status": "approved", "request": "r"},
                                             tasks=[{"id": "rv", "task": "review", "status": "done", "head": "h1"}]),
                                    store.add_item(c, "shot", head="h1", path="a.png", width=1280)))
    state["tasks"] = FakeTasks({"verify": {"verdict": "pass", "summary": "ok", "items": []}, "review": {"verdict": "ok"}})
    asyncio.run(tb.deploy("set", "docker", "server dello studio con Docker"))
    out = asyncio.run(tb.deliver("fatto", ["agenda"]))
    assert out.startswith("refused") and "deploy/target.json is missing" in out and "package" in out
    ws = Path(store.load(cid)["workspace"])
    (ws / "deploy").mkdir()
    (ws / "deploy" / "target.json").write_text(_json.dumps({"type": "docker", "dockerfile": "Dockerfile", "port": 80}))
    runs = []

    async def fake_trial(repo, ref, project_id, log=None, keep_s=0):
        runs.append(ref)
        return {"ok": len(runs) > 1, "ref": ref, "mode": "image", "steps": [{"name": "build", "ok": len(runs) > 1, "detail": "boom"}]}
    monkeypatch.setattr(D, "trial", fake_trial)
    out = asyncio.run(tb.deliver("fatto", ["agenda"]))
    assert "install trial failed" in out and "boom" in out
    svc.update_conv(cid, lambda c: c.update(deploy_trial=None))
    out = asyncio.run(tb.deliver("fatto", ["agenda"]))
    assert "delivery card" in out and runs == ["h1", "h1"]
    assert D.record(pid)["last_trial"]["ok"]


def test_extra_checks_belong_to_the_branch_that_recorded_them(env, tmp_path):
    import subprocess
    from factory.overseer import checks as K
    svc, tb, cid, state = env
    pid = "p1"
    svc.db.add_project(pid, "app", str(tmp_path), {})
    svc.update_conv(cid, lambda c: c.update(project_id=pid))
    svc.db.update_project_settings(pid, {"overseer_checks": [{"name": "old", "cmd": "true", "conv": "other", "since": "x"}]})
    out = asyncio.run(tb.checks_set([{"name": "smoke", "cmd": "curl -f http://x/" + "a" * 900}]))
    st = svc.db.get_project(pid)["settings"]["overseer_checks"]
    assert [c["name"] for c in st] == ["old", "smoke"] and st[1]["since"] == "h1" and len(st[1]["cmd"]) > 600
    assert "h1" in out
    # a commit of another branch is not an ancestor: its checks are skipped there
    repo = tmp_path / "r"
    repo.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                    check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    git("checkout", "-q", "-b", "docker")
    git("commit", "-q", "--allow-empty", "-m", "docker")
    on_docker = git("rev-parse", "HEAD")
    assert asyncio.run(K._is_ancestor(str(repo), on_docker))
    git("checkout", "-q", "main")
    git("checkout", "-q", "-b", "vm")
    assert not asyncio.run(K._is_ancestor(str(repo), on_docker))


def test_a_small_plan_goes_to_the_critics_cheaper_model(env):
    from factory.pipeline import _model_override, load_pipeline
    svc, tb, cid, state = env
    svc.settings(cid, autonomy="delegated")
    state["tasks"] = FakeTasks({"plan-check": [_plan_check("approve"), _plan_check("approve")]})
    asyncio.run(tb.plan_submit("pacchetto", "un Dockerfile", [{"id": 1, "title": "package"}]))
    svc.update_conv(cid, lambda c: c["plan"].update(status="revise"))
    asyncio.run(tb.plan_submit("app", "x" * 7000, [{"id": i} for i in range(4)]))
    assert [s[1]["small"] for s in state["tasks"].started] == [True, False]
    step = next(s for s in load_pipeline("plan-check")["steps"] if s["id"] == "check")
    assert _model_override(step, {"inputs": {"small": True}, "limits": {}}, "plan_approver") == "deepseek/deepseek-flash"
    assert _model_override(step, {"inputs": {"small": False}, "limits": {}}, "plan_approver") is None
    assert _model_override(step, {"inputs": {"small": True}, "limits": {"light_models": False}}, "plan_approver") is None


def test_a_small_safe_diff_gets_one_reviewer_and_a_large_or_sensitive_one_two():
    from factory.pipeline import load_pipeline
    from factory.templating import evaluate
    rev = next(s for s in load_pipeline("review")["steps"] if s["id"] == "reviews")
    cross = next(s for s in rev["steps"] if s["id"] == "cross")

    def joins(added, sensitive=(), full=False, limits=None):
        ctx = {"inputs": {"full": full}, "limits": limits or {"strong_review_lines": 300},
               "a": {"diff": {"stats": {"added": added, "removed": 0, "sensitive": list(sensitive)}}}}
        return bool(evaluate(cross["when"], ctx))
    assert not joins(40)
    assert joins(400) and joins(40, ["app/auth.py"]) and joins(40, full=True)
    assert joins(40, limits={"light_models": False})


def test_a_review_after_fixes_reads_only_the_diff_since_the_last_one(tmp_path, monkeypatch):
    import subprocess
    db = DB(tmp_path / "f.db")
    svc = Overseer(db, EventBus(db), MockEngine())
    started = []

    class Runner:
        async def start(self, pid, task, inputs, limits, simulate=False, allow_extra_branch=False):
            started.append(inputs)
            return f"run{len(started)}"
    svc.runner = Runner()
    ws = tmp_path / "ws"
    ws.mkdir()
    sh = lambda *a: subprocess.run(["git", "-C", str(ws), *a], check=True, capture_output=True, text=True).stdout.strip()
    sh("init", "-q")
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    c0 = sh("rev-parse", "HEAD")
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "work")
    c1 = sh("rev-parse", "HEAD")
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "fix")
    c2 = sh("rev-parse", "HEAD")
    db.add_project("p1", "p", str(ws), {})
    conv = store.new("fix")
    conv.update(workspace=str(ws), project_id="p1", base=c0, cycle_base=c0,
                tasks=[{"id": "rv1", "task": "review", "status": "done", "head": c1, "base": c0, "started": 1}])
    store.save(conv)
    tb = ToolBox(svc, conv["id"])

    async def wait(self, ids, timeout_min=20):
        return [{"id": i, "status": "done", "result": "- [high] manca il controllo"} for i in ids]
    monkeypatch.setattr(T.Tasks, "wait", wait)
    out = asyncio.run(T.Tasks(tb).start("review", {"focus": "f"}))
    assert out["id"] == "run1" and started[0]["base"] == c1 and started[0]["head"] == c2
    assert "manca il controllo" in started[0]["previous"]
    c = store.load(conv["id"])
    entry = next(t for t in c["tasks"] if t["id"] == "run1")
    assert entry["follows"] == "rv1" and [t["id"] for t in T.review_chain(c, "run1")] == ["run1", "rv1"]
    asyncio.run(T.Tasks(tb).start("review", {"focus": "f", "full": True}))  # the whole cycle on request
    assert started[1]["base"] == c0 and "previous" not in started[1]


def test_a_delivery_pr_says_how_the_factory_checked_it(tmp_path):
    from factory import config as C
    from factory.overseer.prbody import delivery_body
    adir = C.DATA_DIR / "runs" / "rvx" / "artifacts"
    adir.mkdir(parents=True)
    (adir / "report.md").write_text("# Revisione\n- [medium] manca un test", encoding="utf-8")
    conv = {"title": "note", "branch": "factory/ov-x", "spent": 1.2, "tasks_spent": 0.3, "items": [
        {"kind": "delivery", "summary": "Cancellazione delle note", "claims": ["pulsante con conferma"],
         "criteria": ["una nota cancellata sparisce"], "checks": ["test: ok"], "head": "abc123def4567",
         "verify": {"verdict": "pass", "summary": "tutto provato"}, "reviews": ["rvx"],
         "answers": [{"finding": "stile", "reason": "fuori ambito"}], "waivers": [], "open_points": ["i18n"]}]}
    body = delivery_body(conv, "Chiude #3")
    assert body.startswith("Chiude #3") and "Cancellazione delle note" in body and "- [x] una nota cancellata" in body
    assert "`abc123def456`" in body and "**pass**" in body and "manca un test" in body and "fuori ambito" in body
    assert "1.50 $" in body and "i18n" in body
    assert delivery_body({"branch": "b", "items": []}) == "Branch `b`."


def test_a_large_session_whose_cache_expired_restarts_from_a_recap(env, monkeypatch):
    """Resuming would rewrite the whole expired context: a cheap model condenses it and a fresh session starts."""
    import json
    import time
    from factory.overseer import recap
    svc, tb, cid, state = env
    conv = store.load(cid)
    conv.update(sdk_session="s1", log=[{"n": 0, "ended": time.time() - 7200, "model": "claude-sonnet-5-6", "cost": 1.0}])
    store.save(conv)
    path = store.cdir(cid) / "claude" / "projects" / "x" / "s1.jsonl"
    path.parent.mkdir(parents=True)
    lines = [{"type": "user", "message": {"role": "user", "content": "Aggiorna la sezione docs"}},
             {"type": "assistant", "message": {"content": [{"type": "text", "text": "Fatto, branch factory/ov-1"},
                                                           {"type": "tool_use", "name": "Bash", "input": {"command": "pnpm build"}}],
                                               "usage": {"input_tokens": 5, "cache_read_input_tokens": 240000}}},
             {"type": "assistant", "isSidechain": True, "message": {"content": [], "usage": {"input_tokens": 9}}}]
    path.write_text("\n".join(json.dumps(x) for x in lines))
    assert recap.context_tokens(path) == 240005
    assert "UTENTE: Aggiorna" in recap._text(path) and "[strumento Bash]" in recap._text(path)

    async def fake(conv, path, db, bus):
        return "## Riassunto\nbranch factory/ov-1, docs aggiornate", 0.02
    monkeypatch.setattr(recap, "make", fake)
    c2, text = asyncio.run(svc._recap(store.load(cid), "apri la pr"))
    assert c2["sdk_session"] is None and text.endswith("apri la pr") and "factory/ov-1" in text
    item = [i for i in c2["items"] if i["kind"] == "recap"][-1]
    assert item["tokens"] == 240005 and c2["spent"] == 0.02
    # a fresh cache, a small context or no session: resumed as it is
    conv = store.load(cid)
    conv.update(sdk_session="s1", log=[{"n": 1, "ended": time.time() - 60, "model": "claude-sonnet-5-6"}])
    assert recap.due(conv, "claude-sonnet-5-6") is None
    assert recap.due(conv, "claude-haiku-5-5")  # another model cannot read this cache
    monkeypatch.setattr(recap, "settings", lambda: {"min_tokens": 300000, "ttl_s": 3600})
    conv["log"][0]["ended"] = time.time() - 7200
    assert recap.due(conv, "claude-sonnet-5-6") is None


def test_the_recap_model_runs_under_the_conversation_budget(env):
    import json
    from factory.overseer import recap
    svc, tb, cid, state = env
    path = store.cdir(cid) / "claude" / "projects" / "x" / "s2.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "ciao"}}))
    text, cost = asyncio.run(recap.make(store.load(cid), path, svc.db, svc.bus))
    assert text.startswith("[mock overseer_recap]") and cost < 0.01  # simulation
