"""The built-in secret scan: what it finds, what it leaves alone, and the gate on a run's added lines.
Test tokens are assembled at run time so this file itself holds no credential-shaped literal."""
import asyncio
import subprocess
from pathlib import Path

import pytest

from factory import secretscan as SS

GH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
AWS = "AKIA" + "Q3RTW7ZP2MXN5KLB"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + "." + "dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"


@pytest.mark.parametrize("line,kind", [
    (f'token = "{GH}"', "GitHub token"),
    (f"aws_key: {AWS}", "AWS access key"),
    (f"Authorization: Bearer {'Zq8Rt5Lm2Wx9Kp4Vb'}", "Bearer token"),
    (f"fetch(u, {{headers: {{auth: '{JWT}'}}}})", "JWT token"),
    ("DATABASE_URL=postgres://admin:S3cr3tPassw0rd@db.internal:5432/app", "URL with credentials"),
    ('CLIENT_SECRET = "q8Zr2Lm9Xc4Vb7Nn1Kp0Ws5Ty3Uh6Jd"', "hardcoded credential"),
    ('req.header("X-Api-Key", "a7F3k9Q2m8Z1x6C4v0B5n7M2l9K3j8H1")', "hardcoded credential"),
])
def test_finds_credentials(line, kind):
    m = SS.match_line(line)
    assert m and m[0] == kind


@pytest.mark.parametrize("line", [
    'api_key = os.environ["API_KEY"]',
    'token = "your-token-here"',
    'password = "${DB_PASSWORD}"',
    "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE",
    'secret = "xxxxxxxxxxxxxxxxxxxxxxxx"',
    'url = "https://user:pass@example.com/x"',
    'session_key = "SESSION_COOKIE_NAME_VAR"',
    "const tokenizer = new Tokenizer(options)",
    '"integrity": "sha512-abc"',
    'authorization: f"Bearer {token}"',
    "const STORAGE_KEY = 'stalwart-webui-last-visited';",
    'group_id: uuid.UUID = Field(foreign_key="firewall_group.id", index=True)',
    'r#"{"public_key": "' + "A" * 43 + '=", "endpoint": "vpn.example.com:51820"}"#,',
    'u = re.sub(r"^https://[^>@/]+@", "https://", url)',
    "read -rsp 'Admin password: ' ADMIN_PASSWORD_VALUE; echo",
    "      key: 'domain:d:SessionCountsByDomain',",
])
def test_leaves_placeholders_and_code_alone(line):
    assert SS.match_line(line) is None


def test_mask_hides_values_keeps_the_line():
    out = SS.mask(f"ok line\ncurl -H 'Authorization: Bearer {'Zq8Rt5Lm2Wx9Kp4Vb'}' {GH}")
    assert GH not in out and "Zq8Rt5Lm2Wx9" not in out and "ok line" in out and "[masked]" in out


def test_private_key_only_with_its_material_and_fixtures_in_tests():
    body = "MIIEow" + "IBAAKCAQEA7x9Qm2Lr8Zp4Vt6Wn1Ks3Hd5Jf0Gb2Yc4Xe6Ua8Ti1Ro3Pq5Ns7Mk9" + "\n"
    head = "-----BEGIN " + "RSA PRIVATE KEY-----\n"
    assert [f.reason for f in SS.scan_text(head + body, "deploy/key.pem")] == ["private key"]
    assert SS.scan_text(f'if pem.startswith("{head.strip()}"):\n    return True\n', "app/certs.py") == []
    assert "7x9Qm2Lr8" not in SS.mask(head + body)
    fixture = 'KEY = "aB3d' + "9Xk2Lm5Np8Qr1St4Uv7Wx0Yz3Ab6Cd9Ef2Gh5Ij8Kl=" + '"'
    assert SS.scan_text(fixture, "tests/unit/test_vault.py") == []      # a test fixture
    assert SS.scan_text(fixture, "app/vault.py")[0].reason == "hardcoded credential"
    assert SS.scan_text(f'T = "{GH}"', "tests/test_x.py")[0].reason == "GitHub token"  # a real service's token


def test_diff_scan_only_added_lines_with_new_numbers():
    diff = (
        "diff --git a/app/conf.py b/app/conf.py\n--- a/app/conf.py\n+++ b/app/conf.py\n"
        f"@@ -1,0 +5,2 @@\n+DEBUG = True\n+GITHUB = \"{GH}\"\n"
        f"@@ -9 +11,0 @@\n-OLD = \"{AWS}\"\n"
        "diff --git a/package-lock.json b/package-lock.json\n+++ b/package-lock.json\n"
        f"@@ -0,0 +1 @@\n+\"x\": \"{GH}\"\n")
    found = SS.scan_diff(diff)
    assert [(f.path, f.line, f.reason) for f in found] == [("app/conf.py", 6, "GitHub token")]
    assert GH not in found[0].text()


def test_gate_fails_on_a_credential_the_run_adds(sample_repo: Path, monkeypatch):
    from factory import sandbox
    from factory.pipeline import Engine, RunContext
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=sample_repo, capture_output=True, text=True).stdout.strip()
    (sample_repo / "old.py").write_text(f'LEGACY = "{AWS}"\n')  # already there: not the run's business
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "legacy"], cwd=sample_repo,
                   check=True)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=sample_repo, capture_output=True, text=True).stdout.strip()

    async def fake_run(*a, **k):
        return {"code": 0, "output": "ok", "timed_out": False}
    monkeypatch.setattr(sandbox, "run", fake_run)
    ctx = RunContext.__new__(RunContext)
    ctx.project = {"id": "x", "settings": {}}
    ctx.ws, ctx.run_id, ctx.base_commit = sample_repo, "r", base
    ctx.bus = type("B", (), {"publish": lambda *a, **k: None})()
    monkeypatch.setattr(RunContext, "knowledge", property(lambda self: type("K", (), {"json": lambda *a, **k: {}})()))
    monkeypatch.setattr(RunContext, "components", lambda self: [])
    eng = Engine.__new__(Engine)
    eng.ctx = ctx

    (sample_repo / "client.py").write_text('import os\nTOKEN = os.environ["TOKEN"]\n')  # new, untracked: scanned
    out = asyncio.run(eng.b_run_gates({}, "gates"))
    gate = next(r for r in out["results"] if r["gate"] == "secrets")
    assert gate["ok"] and out["ok"]

    (sample_repo / "client.py").write_text(f'import os\nTOKEN = "{GH}"\n')
    out = asyncio.run(eng.b_run_gates({}, "gates"))
    gate = next(r for r in out["results"] if r["gate"] == "secrets")
    assert not gate["ok"] and not out["ok"]
    assert "client.py:2: GitHub token" in gate["output"] and GH not in gate["output"] and "old.py" not in gate["output"]
