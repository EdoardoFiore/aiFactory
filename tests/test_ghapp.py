"""The factory's GitHub App: created from a manifest, installed, its user token stored and renewed; never shown."""
import asyncio
import json
import time

import httpx
import pytest

from factory import ghapp as A
from factory import github as GH


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_the_app_is_created_installed_and_its_token_used_and_renewed(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    calls = []

    def handler(req):
        calls.append((req.method, req.url.host, req.url.path))
        if req.url.path == "/app-manifests/c1/conversions":
            return httpx.Response(201, json={"id": 7, "slug": "aifactory-abc", "name": "aiFactory abc", "client_id": "Iv1",
                                             "client_secret": "sec", "pem": "-----BEGIN-----", "html_url": "https://github.com/apps/aifactory-abc",
                                             "owner": {"login": "edo"}})
        if req.url.path == "/login/oauth/access_token":
            body = json.loads(req.content)
            assert body["client_secret"] == "sec"
            if body.get("grant_type") == "refresh_token":
                assert body["refresh_token"] == "ghr_1"
                return httpx.Response(200, json={"access_token": "ghu_2", "expires_in": 28800, "refresh_token": "ghr_2"})
            assert body["code"] == "c2"
            return httpx.Response(200, json={"access_token": "ghu_1", "expires_in": 28800, "refresh_token": "ghr_1",
                                             "refresh_token_expires_in": 15897600})
        if req.url.path == "/user":
            return httpx.Response(200, json={"login": "edo"})
        return httpx.Response(404)
    form = A.manifest_start("http://127.0.0.1:8765")
    state = form["action"].split("state=")[1]
    m = json.loads(form["manifest"])
    assert m["redirect_url"].endswith("/api/github/app/callback") and m["public"] is False and m["request_oauth_on_install"]
    with pytest.raises(ValueError):
        asyncio.run(A.finish_create("c1", "wrong", client=_client(handler)))

    async def flow():
        async with _client(handler) as c:
            install = await A.finish_create("c1", state, client=c)
            assert install.startswith("https://github.com/apps/aifactory-abc/installations/new?state=")
            s2 = install.split("state=")[1]
            return await A.finish_install("c2", s2, client=c)
    assert asyncio.run(flow()) == "edo"
    assert GH.token() == "ghu_1"
    st = A.status()
    assert st["connected"] and st["user"] == "edo" and "sec" not in json.dumps(st) and "ghu_" not in json.dumps(st)
    # renewed before it expires
    d = A._load()
    d["token"]["expires"] = time.time() + 60
    A._save(d)

    async def renew():
        async with _client(handler) as c:
            return await A.refresh(client=c)
    assert asyncio.run(renew()) and GH.token() == "ghu_2"
    assert A.disconnect()["settings_url"].endswith("aifactory-abc") and GH.token() == ""


def test_a_callback_needs_a_connection_started_from_the_panel():
    A.disconnect()
    with pytest.raises(ValueError, match="scaduto"):
        asyncio.run(A.finish_install("c", "s"))
    with pytest.raises(ValueError):
        A.manifest_start("http://x", org="not valid!")
