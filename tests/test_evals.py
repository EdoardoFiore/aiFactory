"""The eval suite runs end to end in simulation: project, delegated conversation, answers, delivery, metrics,
then nothing left behind."""
import asyncio

from factory import config as C
from factory import evals as E
from factory.db import DB
from factory.events import EventBus
from factory.jobs import Jobs
from factory.overseer import Overseer, store
from factory.overseer.engine import MockEngine


class Runner:
    def active(self):
        return []

    def cancel(self, rid):
        return False


def test_the_suite_is_well_formed():
    st = E.suite()
    ids = [s["id"] for s in st["scenarios"]]
    assert len(ids) == len(set(ids)) and E.estimate() > 0
    from factory import deploy as D
    for s in st["scenarios"]:
        assert (C.ROOT / st["apps"][s["app"]]["path"] / "README.md").exists()
        assert not s.get("target") or s["target"] in D.TARGETS
        assert set(s["expect"]) <= {"delivered", "trial"}


def test_a_simulated_run_measures_each_scenario_and_leaves_nothing(monkeypatch):
    monkeypatch.setattr(E, "POLL_S", 0.05)
    db = DB(C.DATA_DIR / "evals-test.db")
    bus = EventBus(db)
    svc = Overseer(db, bus, MockEngine())

    async def go():
        jobs = Jobs(db, bus)
        r = E.start(svc, db, Runner(), jobs, ["feature-delete", "deploy-docker"], simulate=True)
        await jobs.wait(r["job"]["id"], 60)
        return r
    r = asyncio.run(go())
    full = E.result(r["id"])
    assert full["status"] == "done" and full["simulate"] is True
    s = full["scenarios"][0]
    assert s["outcome"] == "delivered" and s["ok"] and s["questions"] == 1 and s["cost"] == 0
    assert s["purged"]["conversations"] == 1 and s["purged"]["repository"]
    d = full["scenarios"][1]  # no code in simulation: the install trial is not expected
    assert d["ok"] and d["expect_skipped"] == ["trial"] and not d["trial"]
    assert not db.list_projects() and not any(c.get("eval") for c in map(lambda x: store.load(x["id"]), store.list_all()))
    assert not list((C.DATA_DIR / "repos").glob("eval-*"))
    assert E.results()[0]["id"] == r["id"] and E.results()[0]["totals"]["ok"] == 2
    # a second run compares with the first
    r2 = asyncio.run(go())
    assert "delta" in E.result(r2["id"])["scenarios"][0]
