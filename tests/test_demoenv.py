import pytest

from factory import demoenv as DE


@pytest.fixture
def reg(tmp_path, monkeypatch):
    monkeypatch.setattr(DE, "ROOT", tmp_path / "demoenvs")
    monkeypatch.setattr(DE, "REG", tmp_path / "demoenvs" / "environments.json")
    monkeypatch.setattr(DE, "_production_hosts", lambda: {"erp.studio.it"})
    return tmp_path


BASE = {"name": "demo", "host": "demo.example.org", "user": "aifactory", "demo": True}


def test_an_environment_must_be_a_demo_and_never_a_production_host(reg):
    with pytest.raises(ValueError, match="demo"):
        DE.save({**BASE, "demo": False})
    with pytest.raises(ValueError, match="connessione"):
        DE.save({**BASE, "host": "erp.studio.it"})
    with pytest.raises(ValueError, match="sacrificabile"):
        DE.save({**BASE, "mode": "agent"})
    e = DE.save({**BASE, "commands": {"install": "make install", "rm -rf /": "x"}})
    assert e["mode"] == "declared" and e["commands"] == {"install": "make install"}
    assert not e["key"] and not e["pinned"] and DE.list_all("p1")[0]["id"] == e["id"]


def test_ssh_needs_a_key_and_a_confirmed_fingerprint_and_pins_it_strictly(reg):
    e = DE.save(BASE)
    with pytest.raises(ValueError, match="chiave"):
        DE._ssh_args(e)
    d = DE._dir(e["id"])
    d.mkdir(parents=True)
    (d / "id_ed25519").write_text("k")
    with pytest.raises(ValueError, match="impronta"):
        DE._ssh_args(e)
    with pytest.raises(ValueError):
        DE.pin_host(e["id"])  # nothing read yet
    (d / "known_hosts.pending").write_text("demo.example.org ssh-ed25519 AAAA\n")
    DE.pin_host(e["id"])
    args = " ".join(DE._ssh_args(DE.get(e["id"])))
    for opt in ("StrictHostKeyChecking=yes", "IdentitiesOnly=yes", "ForwardAgent=no", "ClearAllForwardings=yes",
                "BatchMode=yes", "-F /dev/null"):
        assert opt in args
    # another server: the fingerprint must be confirmed again
    DE.save({"id": e["id"], "host": "other.example.org"})
    assert not DE.get(e["id"])["pinned"]


def test_free_commands_only_on_disposable_servers_in_agent_mode(reg):
    import asyncio
    e = DE.save(BASE)
    code, out = asyncio.run(DE.run_free(e, "id"))
    assert code == 2 and "not allowed" in out
    code, out = asyncio.run(DE.run_named(e, "deploy"))
    assert code == 2 and "not declared" in out
