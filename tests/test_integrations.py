import json
import stat
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from factory import apispec
from factory import config as C
from factory import connections as CN


def _client():
    from factory.api import app
    return TestClient(app, base_url="http://127.0.0.1:8765")


def _conn(cid="crm", **kw):
    if CN.exists(cid):
        CN.delete(cid)
    data = {"id": cid, "name": "CRM di test", "kind": "rest", "base_url": "https://api.crm.test/v2",
            "auth": {"type": "bearer"}, "env": "sandbox", "allow_writes": True, **kw}
    CN.save(data)
    CN.set_secret(cid, "token", "tok-SECRET-abcdef123456")
    return cid


class FakeRunner:
    def __init__(self, decision):
        self.decision = decision
        self.asked = []

    async def ask_human(self, rid, sid, message):
        self.asked.append((sid, message))
        return {"decision": self.decision}


class FakeCtx:
    def __init__(self, decision="approve"):
        self.run_id = "rtest"
        self.runner = FakeRunner(decision)
        self.db = None
        self.bus = None


def _transport(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(CN.httpx, "AsyncClient", factory)


def test_connection_storage_hides_secrets():
    cid = _conn()
    mode = stat.S_IMODE((C.DATA_DIR / "connections.json").stat().st_mode)
    assert mode == 0o600
    pub = CN.public(CN.get(cid))
    assert pub["secrets"]["token"] == {"set": True, "hint": "••••3456"}
    assert "tok-SECRET" not in json.dumps(CN.list_public())
    assert pub["allowed_hosts"] == ["api.crm.test"]
    with pytest.raises(ValueError):
        CN.save({"id": "x1", "name": "x", "base_url": "https://a.test", "headers": {"Authorization": "Bearer x"}})
    with pytest.raises(ValueError):
        CN.save({"id": "Bad Id", "name": "x", "base_url": "https://a.test"})
    p = CN.save({"id": "prod1", "name": "Prod", "base_url": "https://erp.test", "env": "production",
                 "allow_writes": True})
    assert p["allow_writes"] is False  # never writes to production


async def test_gate_injects_auth_and_redacts(monkeypatch, tmp_path):
    cid = _conn()
    seen = {}

    def handler(req: httpx.Request):
        seen["auth"] = req.headers.get("authorization")
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"value": [{"id": 1, "mail": "mario.rossi@cliente.it",
                                                    "echo": req.headers.get("authorization"),
                                                    "iban": "IT60X0542811101000000123456"}]},
                              headers={"x-ratelimit-remaining": "41", "set-cookie": "s=1"})

    _transport(monkeypatch, handler)
    gate = CN.HttpGate(None, "s1", [cid], False, tmp_path / "http", db=None, bus=None)
    out = await gate.request(cid, "GET", "/customers", {"$top": "1"}, purpose="first page")
    assert seen["auth"] == "Bearer tok-SECRET-abcdef123456"
    assert seen["url"].startswith("https://api.crm.test/v2/customers?%24top=1") or "$top=1" in seen["url"]
    assert "tok-SECRET" not in out and "[secret]" in out
    assert "mario.rossi" not in out and "user@cliente.it" in out and "[iban]" in out
    assert "x-ratelimit-remaining" in out and "set-cookie" not in out
    rec = json.loads(next((tmp_path / "http").glob("*.json")).read_text())
    assert "tok-SECRET" not in json.dumps(rec) and rec["status"] == 200 and rec["read"] is True


async def test_gate_policy(monkeypatch, tmp_path):
    cid = _conn()
    calls = []

    def handler(req):
        calls.append((req.method, str(req.url)))
        if req.url.path.endswith("/redir"):
            return httpx.Response(302, headers={"location": "https://evil.test/steal"})
        return httpx.Response(201, json={"ok": True})

    _transport(monkeypatch, handler)
    ro = CN.HttpGate(None, "s", [cid], False, tmp_path / "a")
    with pytest.raises(PermissionError, match="allow-list"):
        await ro.request(cid, "GET", "https://other.test/x")
    with pytest.raises(PermissionError, match="not enabled"):
        await ro.request("nope", "GET", "/")
    with pytest.raises(PermissionError, match="read-only"):
        await ro.request(cid, "POST", "/orders", body={"a": 1})
    # redirect to a host outside the allow-list is not followed
    await ro.request(cid, "GET", "/redir")
    assert not any("evil.test" in u for _, u in calls)

    ctx = FakeCtx("reject")
    rw = CN.HttpGate(ctx, "s", [cid], True, tmp_path / "b")
    with pytest.raises(PermissionError, match="rejected"):
        await rw.request(cid, "POST", "/orders", body={"a": 1}, purpose="create test order")
    assert ctx.runner.asked and "SCRITTURA" in ctx.runner.asked[0][1]
    assert not any(m == "POST" for m, _ in calls)
    ctx.runner.decision = "approve"
    out = await rw.request(cid, "POST", "/orders", body={"a": 1}, purpose="create test order")
    assert "HTTP 201" in out and any(m == "POST" for m, _ in calls)

    # GraphQL queries are reads, mutations are writes
    g = _conn("gql", kind="graphql", base_url="https://api.crm.test/graphql", allow_writes=False)
    gg = CN.HttpGate(None, "s", [g], False, tmp_path / "c")
    await gg.request(g, "POST", "", body={"query": "{ customers { id } }"})
    with pytest.raises(PermissionError):
        await gg.request(g, "POST", "", body={"query": "mutation { deleteCustomer(id: 1) }"})

    # quota
    n = {"v": 0}

    def quota():
        n["v"] += 1
        if n["v"] > 1:
            raise RuntimeError("quota")

    q = CN.HttpGate(None, "s", [cid], False, tmp_path / "d", quota=quota)
    await q.request(cid, "GET", "/a")
    with pytest.raises(RuntimeError, match="quota"):
        await q.request(cid, "GET", "/b")


async def test_oauth_code_flow(monkeypatch):
    cid = "graph1"
    if CN.exists(cid):
        CN.delete(cid)
    CN.save({"id": cid, "name": "Graph", "base_url": "https://graph.microsoft.com/v1.0",
             "auth": {"type": "oauth2_code", "tenant": "contoso",
                      "authorize_url": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
                      "token_url": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                      "client_id": "app-123", "scopes": "offline_access User.Read"}})
    url = CN.oauth_start(cid, "http://127.0.0.1:8765/api/oauth/callback")
    assert url.startswith("https://login.microsoftonline.com/contoso/oauth2/v2.0/authorize?")
    assert "code_challenge_method=S256" in url
    state = dict(x.split("=", 1) for x in url.split("?", 1)[1].split("&"))["state"]
    seen = {}

    def handler(req):
        seen["body"] = req.content.decode()
        if "refresh_token" in seen["body"] and "grant_type=refresh_token" in seen["body"]:
            return httpx.Response(200, json={"access_token": "at-2", "expires_in": 3600})
        return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600})

    _transport(monkeypatch, handler)
    with pytest.raises(ValueError):
        await CN.oauth_finish("wrong-state", "code")
    assert await CN.oauth_finish(state, "the-code") == "Graph"
    assert "code_verifier=" in seen["body"] and "grant_type=authorization_code" in seen["body"]
    with pytest.raises(ValueError):  # single use
        await CN.oauth_finish(state, "the-code")
    assert CN.public(CN.get(cid))["authorized"] is True
    h, _ = await CN.auth_material(CN.get(cid))
    assert h["Authorization"] == "Bearer at-1"
    # expired access token -> refresh
    data = json.loads((C.DATA_DIR / "connections.json").read_text())
    data["connections"][cid]["secrets"]["expires_at"] = time.time() - 10
    (C.DATA_DIR / "connections.json").write_text(json.dumps(data))
    h, _ = await CN.auth_material(CN.get(cid))
    assert h["Authorization"] == "Bearer at-2"


def test_spec_parsers():
    oa = {"openapi": "3.0.0", "info": {"title": "CRM", "version": "2"},
          "paths": {"/customers": {"get": {"summary": "List customers", "parameters": [
              {"name": "limit", "in": "query"}]}, "post": {"summary": "Create", "requestBody": {}}}}}
    s = apispec.parse(json.dumps(oa))
    assert s["format"] == "openapi" and len(s["ops"]) == 2
    assert "GET /customers" in apispec.page(s, "customer")
    xml = ('<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0"><edmx:DataServices>'
           '<Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="NAV"><EntityType Name="customer">'
           '<Key><PropertyRef Name="id"/></Key><Property Name="id" Type="Edm.Guid"/>'
           '<Property Name="number" Type="Edm.String"/></EntityType><EntityContainer Name="c">'
           '<EntitySet Name="customers" EntityType="NAV.customer"/></EntityContainer></Schema>'
           '</edmx:DataServices></edmx:Edmx>')
    o = apispec.parse(xml)
    assert o["format"] == "odata" and o["ops"][0]["path"] == "/customers" and "number:String" in o["ops"][0]["summary"]
    wsdl = ('<definitions xmlns="http://schemas.xmlsoap.org/wsdl/" name="Erp"><portType name="p">'
            '<operation name="GetItem"/><operation name="CreateOrder"/></portType></definitions>')
    w = apispec.parse(wsdl)
    assert [x["path"] for x in w["ops"]] == ["SOAP GetItem", "SOAP CreateOrder"]
    with pytest.raises(ValueError):
        apispec.parse('<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')  # entities refused (defusedxml)


def _wait(c, rid, limit=400):
    for _ in range(limit):
        d = c.get(f"/api/runs/{rid}").json()
        if d["run"]["status"] not in ("queued", "running", "waiting"):
            return d
        time.sleep(0.1)
    return d


def test_integration_explore_and_nested_feature(sample_repo: Path):
    cid = _conn("crm2", allow_writes=False)
    with _client() as c:
        assert any(x["id"] == cid for x in c.get("/api/connections").json()["connections"])
        p = c.post("/api/projects", json={"name": "crm-int", "path": str(sample_repo)}).json()
        rid = c.post("/api/runs", json={"project_id": p["id"], "pipeline": "integration-explore",
                                        "inputs": {"connection": cid, "goal": "leggere i clienti",
                                                   "approve_plan": False, "rounds": 2}}).json()["id"]
        d = _wait(c, rid)
        assert d["run"]["status"] == "done", d["run"]
        calls = c.get(f"/api/runs/{rid}/http").json()
        assert calls and all(x["connection"] == cid and x["is_read"] == 1 for x in calls)
        assert "tok-SECRET" not in json.dumps(c.get(f"/api/http/{calls[0]['id']}").json())
        kn = c.get(f"/api/projects/{p['id']}/knowledge").json()
        names = json.dumps(kn)
        assert f"integrations/{cid}.md" in names and "fixtures" in names

        # feature with the connection: the exploration runs as a nested pipeline in the same run
        rid2 = c.post("/api/runs", json={"project_id": p["id"], "pipeline": "feature", "inputs": {
            "request": "sincronizza i clienti dal CRM", "connections": [cid], "explore": "always",
            "approve_plan": False, "max_rounds": 1, "web": False}}).json()["id"]
        d2 = _wait(c, rid2, 900)
        steps = {s["step_id"]: s for s in d2["steps"]}
        assert "integrations[0].explore" in steps, list(steps)
        assert steps["integrations[0].explore"]["status"] == "done"
        nested = [s for s in steps if s.startswith("integrations[0].explore.")]
        assert any(s.endswith(".plan") for s in nested)
        assert any(a.startswith("integrations_0.explore/") for a in d2["artifacts"])
        assert c.post("/api/runs", json={"project_id": p["id"], "pipeline": "feature", "inputs": {
            "request": "x", "connections": ["does-not-exist"]}}).status_code == 400


def test_tool_group_isolation():
    from factory.pipeline import StepFailed, check_tool_groups

    check_tool_groups(["http", "read", "search"])
    for bad in (["http", "write"], ["http", "exec"], ["http", "web"], ["web", "read"]):
        with pytest.raises(StepFailed):
            check_tool_groups(bad)


def test_connection_readiness_blocks_real_runs(monkeypatch):
    from factory import connections as CN
    from factory.runner import Runner

    c = CN.save({"id": "ready-basic", "name": "Gestionale", "kind": "rest", "base_url": "https://erp.example.local/api",
                 "auth": {"type": "basic", "username": ""}})
    r = c["readiness"]
    assert not r["ok"]
    missing = {i["field"] for i in r["items"] if not i["ok"]}
    assert missing == {"auth.username", "secret.password"}
    pl = {"inputs": [{"name": "connection", "type": "connection"}]}
    with pytest.raises(ValueError, match="Utente"):
        Runner._check_connections(pl, {"connection": "ready-basic"})
    CN.save({**c, "auth": {"type": "basic", "username": "mario"}}, "ready-basic")
    CN.set_secret("ready-basic", "password", "pw")
    assert CN.public(CN.get("ready-basic"))["readiness"]["ok"]
    Runner._check_connections(pl, {"connection": "ready-basic"})
    CN.delete("ready-basic")
