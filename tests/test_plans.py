"""Work plans: approved once, steps started when their dependencies are done, a capped supervisor after each."""
import asyncio
import json
import secrets

import pytest

from factory import mock as M
from factory import plans as PL
from factory.jobs import Jobs
from tests.test_pipelines import make_runner


@pytest.fixture
def env(sample_repo):
    db, bus, runner = make_runner()
    pid = secrets.token_hex(6)
    db.add_project(pid, f"app-{pid[:4]}", str(sample_repo), {})
    jobs = Jobs(db, bus)
    plans = PL.Plans(db, bus, runner, jobs)
    return db, bus, runner, jobs, plans, pid


def _spec(pid, **kw):
    return {"title": "Due ritocchi", "goal": "README più chiaro", "project": pid, "steps": [
        {"id": "a", "pipeline": "quick", "inputs": {"request": "add a line to README"}},
        {"id": "b", "pipeline": "quick", "depends_on": ["a"],
         "inputs": {"request": "add another line", "previous": "{{ steps.a.run_id }}"}}], **kw}


async def _until(plans, plan_id, cond, timeout=90):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        p = plans.get(plan_id)
        if cond(p):
            return p
        await asyncio.sleep(0.2)
    raise AssertionError(f"plan stuck: {json.dumps(plans.get(plan_id), default=str)[:2500]}")


def test_plans_are_checked_before_approval(env):
    db, bus, runner, jobs, plans, pid = env
    with pytest.raises(ValueError, match="circolari"):
        plans.validate({"project": pid, "steps": [
            {"id": "a", "pipeline": "quick", "inputs": {"request": "x"}, "depends_on": ["b"]},
            {"id": "b", "pipeline": "quick", "inputs": {"request": "y"}, "depends_on": ["a"]}]})
    with pytest.raises(ValueError, match="senza dipenderne"):
        plans.validate({"project": pid, "steps": [
            {"id": "a", "pipeline": "quick", "inputs": {"request": "x"}},
            {"id": "b", "pipeline": "quick", "inputs": {"request": "y", "previous": "{{ steps.a.run_id }}"}}]})
    with pytest.raises(ValueError, match="progetto sconosciuto"):
        plans.validate({"steps": [{"pipeline": "quick", "project": "nope", "inputs": {"request": "x"}}]})
    with pytest.raises(ValueError):
        plans.validate({"project": pid, "steps": [{"pipeline": "quick", "inputs": {}}]})  # request is required
    v = plans.validate({"project": pid, "steps": [{"pipeline": "ci-fix", "inputs": {"push": True}}]})
    assert v["steps"][0]["inputs"]["push"] is False  # publishing is never part of a plan
    assert v["max_usd"] > 0 and v["max_runs"] >= 1


async def test_a_plan_runs_its_steps_in_order_and_ends(env):
    db, bus, runner, jobs, plans, pid = env
    plan = plans.create(_spec(pid), "test")
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "done", p["log"]
    a, b = p["steps"]
    assert a["status"] == b["status"] == "done"
    assert b["inputs"]["previous"] == a["run_id"]
    if db.get_run(a["run_id"]).get("branch"):  # a follow-up starts on the branch of the step it continues
        assert b["inputs"]["base"] == db.get_run(a["run_id"])["branch"]
    assert db.get_run(b["run_id"])["started_at"] >= db.get_run(a["run_id"])["finished_at"]
    kinds = [x["kind"] for x in p["log"]]
    assert kinds[0] == "created" and kinds[-1] == "finished" and kinds.count("step_start") == 2
    assert not plans.supervised(plan["id"])


@pytest.fixture
def supervisor(monkeypatch):
    """The supervisor's replies, one per decision, in order; then 'continue'."""
    replies: list[dict] = []
    seen: list[str] = []
    real = M.respond

    async def respond(role, messages, tools, schema):
        if role == "plan_supervisor":
            seen.append(messages[-1]["content"])
            obj = replies.pop(0) if replies else {"action": "continue", "reason": "ok", "message": "Avanti."}
            return {"text": json.dumps(obj), "tool_calls": [], "tokens_in": 500, "tokens_out": 80}
        return await real(role, messages, tools, schema)

    monkeypatch.setattr(M, "respond", respond)
    return replies, seen


async def test_added_steps_auto_start_only_when_corrective(env, supervisor):
    db, bus, runner, jobs, plans, pid = env
    replies, seen = supervisor
    replies.append({"action": "add_steps", "reason": "serve un ritocco e la funzione nuova", "message": "Aggiungo due passi.",
                    "steps": [{"id": "fix", "title": "Ritocco", "pipeline": "quick", "depends_on": ["a"],
                               "inputs": {"request": "fix typo", "previous": "{{ steps.a.run_id }}"}},
                              {"id": "big", "title": "Nuova funzione", "pipeline": "feature",
                               "inputs": {"request": "a new endpoint"}}]})
    spec = _spec(pid)
    spec["steps"] = spec["steps"][:1]
    plan = plans.create(spec, "test")
    p = await _until(plans, plan["id"], lambda p: any(s["id"] == "fix" and s["status"] == "done" for s in p["steps"]))
    big = next(s for s in p["steps"] if s["id"] == "big")
    assert big["status"] == "proposed" and not big["run_id"]  # waits for the user
    assert "README.md" in seen[0] or "REPORT.md" in seen[0]
    p = await plans.approve_step(plan["id"], "big", False, " test")
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "done" and p["added"] == 2
    assert [s["status"] for s in p["steps"]] == ["done", "done", "rejected"]


async def test_the_supervisor_can_ask_and_the_answer_is_used(env, supervisor):
    db, bus, runner, jobs, plans, pid = env
    replies, seen = supervisor
    replies.append({"action": "ask_user", "reason": "due strade", "message": "Serve una scelta.",
                    "question": "Procedo con il secondo ritocco?", "options": ["Sì", "No, fermati"]})
    replies.append({"action": "stop", "reason": "l'utente ha detto di fermarsi", "message": "Mi fermo."})
    plan = plans.create(_spec(pid), "test")
    p = await _until(plans, plan["id"], lambda p: p["status"] == "waiting_user")
    assert p["question"]["options"] == ["Sì", "No, fermati"] and p["steps"][1]["status"] == "pending"
    await asyncio.sleep(0.5)
    assert plans.get(plan["id"])["steps"][1]["status"] == "pending"  # nothing starts while the question waits
    from factory import decisions
    d = next(x for x in decisions.pending(db, plans) if x.get("plan_id") == plan["id"])
    assert d["kind"] == "plan_question" and [o["label"] for o in d["options"]][:2] == ["Sì", "No, fermati"]
    await decisions.decide(d["id"], {"option": "opt:1"}, runner, plans, via="test")  # the same answer, one way
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "stopped" and p["steps"][1]["status"] == "skipped"
    assert "No, fermati" in seen[-1]


async def test_caps_stop_the_plan(env, supervisor):
    db, bus, runner, jobs, plans, pid = env
    replies, _ = supervisor
    replies.append({"action": "add_steps", "reason": "riprovo", "message": "Riprovo.",
                    "steps": [{"id": "again", "title": "Ancora", "pipeline": "quick", "inputs": {"request": "again"}}]})
    spec = _spec(pid, max_runs=2)
    spec["steps"] = spec["steps"][:1]
    plan = plans.create(spec, "test")
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "done"  # the added step fits in max_runs 2
    replies.append({"action": "add_steps", "reason": "x", "message": "x",
                    "steps": [{"id": "one", "title": "Uno", "pipeline": "quick", "inputs": {"request": "1"}},
                              {"id": "two", "title": "Due", "pipeline": "quick", "inputs": {"request": "2"},
                               "depends_on": ["one"]}]})
    spec = _spec(pid, max_runs=2)
    spec["steps"] = spec["steps"][:1]
    plan = plans.create(spec, "test")
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "stopped" and "massimo di run" in p["log"][-1]["text"]
    assert [s["status"] for s in p["steps"]] == ["done", "done", "skipped"]


async def test_stop_cancels_running_steps_and_plans_resume_after_restart(env):
    db, bus, runner, jobs, plans, pid = env
    plan = plans.create(_spec(pid), "test")
    await _until(plans, plan["id"], lambda p: p["steps"][0]["status"] == "running")
    # a restart: the supervisor's job is gone, a new Plans picks the plan up again
    await jobs.shutdown()
    jobs2 = Jobs(db, bus)
    plans2 = PL.Plans(db, bus, runner, jobs2)
    plans2.resume_all()
    assert plans2.supervised(plan["id"])
    p = await plans2.control(plan["id"], "stop", " test")
    assert p["status"] == "cancelled" and all(s["status"] == "cancelled" for s in p["steps"])
    with pytest.raises(ValueError):
        await plans2.control(plan["id"], "resume")
    await asyncio.sleep(0.5)
    assert db.get_run(p["steps"][0]["run_id"])["status"] in ("cancelled", "failed")


async def test_assistant_proposes_a_plan_and_approval_starts_it(env):
    db, bus, runner, jobs, plans, pid = env
    from factory.assistant import Assistant
    asst = Assistant(db, runner, jobs)
    asst.plans, plans.assistant = plans, asst
    s = asst.create("t")
    tc = {"name": "propose_plan", "arguments": json.dumps({
        "title": "Piano", "explanation": "due passi", "goal": "README", "project_id": pid,
        "steps_json": json.dumps(_spec(pid)["steps"])})}
    d = asst._load(s["id"])["data"]
    out, ends = await asst._tool(d, tc)
    assert ends and d["items"][-1]["kind"] == "work_plan"
    card = d["items"][-1]
    mine = lambda: [p for p in PL.list_plans() if p.get("session_id") == s["id"]]  # noqa: E731
    assert len(card["payload"]["steps"]) == 2 and not mine()  # nothing before the approval
    sess = asst._load(s["id"])
    sess["data"] = d
    asst._save(sess)
    asst.answer(s["id"], card["id"], {"action": "approve"})
    for _ in range(100):
        if mine() and not asst.get(s["id"])["busy"]:
            break
        await asyncio.sleep(0.1)
    plan = mine()[0]
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "done"
    await asyncio.sleep(0.2)
    items = asst.get(s["id"])["items"]
    assert any(i["type"] == "plan" and i["plan_id"] == plan["id"] for i in items)


async def test_telegram_shows_plans_and_its_buttons_act(env, tg, monkeypatch):  # noqa: F811
    db, bus, runner, jobs, plans, pid = env
    _, _, m, sent = tg
    m.plans = plans
    plan = plans.create(_spec(pid), "test")
    p = await plans.control(plan["id"], "pause", " test")
    await m._handle("T", {"message": {"text": "/piani", "chat": {"id": 42}, "from": {"username": "me"}}})
    msg = next(x[1] for x in sent if x[0] == "sendMessage" and plan["id"] in json.dumps(x[1].get("reply_markup")))
    assert "Due ritocchi" in msg["text"] and "⏸" in msg["text"]
    cbs = [b["callback_data"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    assert f"pl:r:{plan['id']}" in cbs and f"pl:s:{plan['id']}" in cbs
    assert await m._plan_callback("T", 42, 5, f"pl:s:{plan['id']}", "me") == "Conferma"
    assert plans.get(plan["id"])["status"] == "paused"  # nothing stopped before the confirmation
    assert await m._plan_callback("T", 42, 6, f"pl:S:{plan['id']}", "me") == "Piano fermato"
    assert plans.get(plan["id"])["status"] == "cancelled"


async def test_a_finished_step_can_be_run_again(env):
    db, bus, runner, jobs, plans, pid = env
    plan = plans.create(_spec(pid), "test")
    p = await _until(plans, plan["id"], lambda p: p["steps"][0]["status"] == "done")
    await plans.control(plan["id"], "pause", " test")
    first = p["steps"][0]["run_id"]
    p = await _until(plans, plan["id"], lambda p: p["steps"][1]["status"] in ("pending", "running", "done"))
    if p["steps"][1]["status"] == "running":
        await _until(plans, plan["id"], lambda p: p["steps"][1]["status"] == "done")
    p = await plans.retry_step(plan["id"], "a", " test")
    assert p["steps"][0]["status"] == "pending" and p["steps"][0]["previous_runs"] == [first]
    assert p["steps"][1]["status"] == "pending"  # what came after waits for the new run
    await plans.control(plan["id"], "resume", " test")
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["status"] == "done" and p["steps"][0]["run_id"] != first
    assert p["spent"] >= db.get_run(first)["cost_usd"]  # the first run still counts


from tests.test_telegram import tg  # noqa: E402,F401 - fixture


async def test_telegram_pending_lists_plan_decisions_with_buttons(env, supervisor, tg):  # noqa: F811
    db, bus, runner, jobs, plans, pid = env
    replies, _ = supervisor
    _, _, m, sent = tg
    m.plans = plans
    replies.append({"action": "ask_user", "reason": "x", "message": "Serve una scelta.",
                    "question": "Vado avanti?", "options": ["Sì", "No"]})
    replies.append({"action": "stop", "reason": "fermati", "message": "Mi fermo."})
    plan = plans.create(_spec(pid), "test")
    await _until(plans, plan["id"], lambda p: p["status"] == "waiting_user")
    await m._handle("T", {"message": {"text": "/pending", "chat": {"id": 42}, "from": {"username": "me"}}})
    msg = next(x[1] for x in sent if x[0] == "sendMessage" and "Vado avanti?" in x[1].get("text", ""))
    buttons = [b for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    assert [b["text"] for b in buttons] == ["Sì", "No"]
    assert await m._decision_callback("T", 42, 99, buttons[1]["callback_data"], "me") == "Fatto"
    p = await _until(plans, plan["id"], lambda p: p["status"] in PL.PLAN_END)
    assert p["answers"][-1]["answer"] == "No"


async def test_the_supervisor_can_retry_a_finished_step_once(env, supervisor):
    db, bus, runner, jobs, plans, pid = env
    replies, seen = supervisor
    # after a: run a again (e.g. the user fixed the sandbox); after its second run a retry is refused
    replies.append({"action": "retry", "reason": "sandbox sistemata", "message": "Rifaccio il passo a."})
    replies.append({"action": "retry", "step": "a", "reason": "ancora", "message": "Rifaccio ancora a."})
    plan = plans.create(_spec(pid), "test")
    p = await _until(plans, plan["id"], lambda p: p["status"] == "waiting_user")
    a = p["steps"][0]
    assert len(a["previous_runs"]) == 1 and a["status"] == "done" and a["run_id"] != a["previous_runs"][0]
    assert "già stato rifatto" in p["question"]["text"]
    assert any(x["kind"] == "retry" for x in p["log"])
