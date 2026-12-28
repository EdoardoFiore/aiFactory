import asyncio
import json

from factory import environment as E


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def test_services_are_proposed_from_the_manifests_with_test_values(tmp_path):
    root = _repo(tmp_path, {
        "package.json": json.dumps({"dependencies": {"@prisma/client": "5", "ioredis": "5"},
                                    "scripts": {"db:seed": "node seed.js"}}),
        "prisma/schema.prisma": 'datasource db {\n provider = "postgresql"\n url = env("DATABASE_URL")\n}\n',
        ".env.example": "SESSION_SECRET=changeme\n"})
    spec = E.describe(root)
    assert spec["source"] == "proposta" and spec["level"] == "B"
    assert {s["name"] for s in spec["services"]} == {"postgres", "redis"}
    assert spec["app_env"]["DATABASE_URL"].startswith("postgresql://app:test-") and "@postgres:5432" in spec["app_env"]["DATABASE_URL"]
    assert spec["app_env"]["REDIS_URL"] == "redis://redis:6379" and spec["app_env"]["SESSION_SECRET"] == "changeme"
    assert spec["seed"] == ["npm run db:seed"]
    compose, example = spec["files"]["compose.yaml"], spec["files"][".env.example"]
    assert "postgres:16-alpine" in compose and "127.0.0.1:5432:5432" in compose
    assert example.startswith("SESSION_SECRET=changeme") and "REDIS_URL=redis://localhost:6379" in example


def test_sqlite_prisma_needs_no_server(tmp_path):
    root = _repo(tmp_path, {"package.json": json.dumps({"dependencies": {"@prisma/client": "5"}}),
                            "prisma/schema.prisma": 'datasource db {\n provider = "sqlite"\n}\n'})
    spec = E.describe(root)
    assert spec["services"] == [] and spec["level"] == "A" and "files" not in spec


def test_the_projects_own_compose_file_wins(tmp_path):
    root = _repo(tmp_path, {"compose.yaml": (
        "services:\n  web:\n    build: .\n    environment:\n      - DB_HOST=db\n      - DB_PASS=${DB_PASS:-secret}\n"
        "  db:\n    image: mariadb:${MV:-11}\n    healthcheck:\n      test: [\"CMD\", \"healthcheck.sh\", \"--connect\"]\n"
        "    expose: [\"3306\"]\n"), "requirements.txt": "redis>=5\n"})
    spec = E.describe(root)
    assert spec["source"] == "compose.yaml" and [s["name"] for s in spec["services"]] == ["db"]
    db = spec["services"][0]
    assert db["image"] == "mariadb:11" and db["port"] == 3306 and db["health"] == "healthcheck.sh --connect"
    assert spec["app_env"] == {"DB_HOST": "db", "DB_PASS": "secret"}


def test_system_signals_make_level_c(tmp_path):
    root = _repo(tmp_path, {"deploy/app.service": "[Unit]\n", "scripts/setup.sh": "sudo systemctl enable app\n"})
    c = E.classify(root)
    assert c["level"] == "C" and any("systemd" in r for r in c["reasons"])


def test_write_files_never_replaces_a_compose_file(tmp_path):
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    assert E.write_files(tmp_path, {"compose.yaml": "x", ".env.example": "A=1\n", "../evil": "no"}) == [".env.example"]
    assert not (tmp_path / "compose.yaml").exists() and not (tmp_path.parent / "evil").exists()


def test_up_starts_each_service_on_the_network_and_returns_the_app_variables(monkeypatch):
    calls = []

    async def fake_docker(*args, timeout=300):
        calls.append(args)
        if args[0] == "inspect" and "{{.State.Running}}" in args:
            return 1, "no such container"
        if args[0] == "inspect":
            return 0, "running|healthy"
        return 0, "id"

    async def note(image):
        return None
    monkeypatch.setattr(E, "_docker", fake_docker)
    monkeypatch.setattr(E.baseimages, "note", note)
    spec = {"services": [{"name": "redis", "image": "redis:7-alpine", "env": {}, "health": "redis-cli ping",
                          "command": []}], "app_env": {"REDIS_URL": "redis://redis:6379"}}
    env, err = asyncio.run(E.up(spec, "net1", "factory-devsvc-abc"))
    assert err is None and env == {"REDIS_URL": "redis://redis:6379"}
    run = next(c for c in calls if c[0] == "run")
    assert "--network-alias" in run and run[run.index("--network-alias") + 1] == "redis"
    assert "aifactory=1" in run and run[-1] == "redis:7-alpine"
    from factory import procs
    assert "factory-devsvc-abc-redis" in procs.CONTAINERS
    procs.CONTAINERS.discard("factory-devsvc-abc-redis")
