"""The project's environment as data: backing services, test variables, seed, and how far Docker can go.

One description (`spec`) is used for the project's checks, the chat's demo and the previews; a later driver
(remote Docker, Kubernetes) can run the same data.

- `read(root)`: from the project's own files. `compose.yaml` / `docker-compose.yml` (services with an `image`
  and no `build` are backing services; the environment of a service with `build` is the app's) and
  `devcontainer.json` (its compose file, `containerEnv`).
- `propose(root)`: when the project declares none, backing services inferred from its manifests (database
  drivers, cache and queue clients, mail and object-storage libraries, URL schemes in `.env.example`, the
  Prisma provider), with generated test values. Never real secrets. The proposal carries the files
  (`compose.yaml`, `.env.example`) to commit once the user approves.
- `classify(root, spec)`: level A (Docker, userland only), B (Docker plus simulated services) or C (needs an
  external system: OS services, other platforms, hardware, topologies), with the evidence. In doubt, Docker.
- `up` / `down`: the local Docker driver. Containers carry procs.LABELS, are registered in procs.CONTAINERS
  and join the network of whoever uses them (dev box, preview) under their service name.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from . import baseimages, procs
from .detect import _files, _jsonc, _read

COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")

# Well-known images for the usual backing services: test values only. {pw} is a per-project test password,
# {host} the service's network name.
CATALOG: dict[str, dict[str, Any]] = {
    "postgres": {"image": "postgres:16-alpine", "port": 5432,
                 "env": {"POSTGRES_USER": "app", "POSTGRES_PASSWORD": "{pw}", "POSTGRES_DB": "app"},
                 "health": "pg_isready -U app -d app", "data": "/var/lib/postgresql/data",
                 "app_env": {"DATABASE_URL": "postgresql://app:{pw}@{host}:5432/app"}},
    "mariadb": {"image": "mariadb:11", "port": 3306,
                "env": {"MARIADB_USER": "app", "MARIADB_PASSWORD": "{pw}", "MARIADB_DATABASE": "app",
                        "MARIADB_ROOT_PASSWORD": "{pw}"},
                "health": "healthcheck.sh --connect --innodb_initialized", "data": "/var/lib/mysql",
                "app_env": {"DATABASE_URL": "mysql://app:{pw}@{host}:3306/app"}},
    "mongo": {"image": "mongo:7", "port": 27017, "env": {}, "data": "/data/db",
              "health": "mongosh --quiet --eval 'db.runCommand({ping:1}).ok'",
              "app_env": {"MONGODB_URI": "mongodb://{host}:27017/app"}},
    "redis": {"image": "redis:7-alpine", "port": 6379, "env": {}, "health": "redis-cli ping",
              "app_env": {"REDIS_URL": "redis://{host}:6379"}},
    "mailpit": {"image": "axllent/mailpit:latest", "port": 1025, "env": {}, "ui_port": 8025,
                "health": "", "app_env": {"SMTP_HOST": "{host}", "SMTP_PORT": "1025"}},
    "minio": {"image": "minio/minio:latest", "port": 9000, "env": {"MINIO_ROOT_USER": "app",
                                                                    "MINIO_ROOT_PASSWORD": "{pw}"},
              "command": ["server", "/data"], "data": "/data", "health": "",
              "app_env": {"S3_ENDPOINT": "http://{host}:9000", "AWS_ACCESS_KEY_ID": "app",
                          "AWS_SECRET_ACCESS_KEY": "{pw}", "AWS_REGION": "us-east-1"}},
}

# Library or extension name → service, per ecosystem manifest. Names are the packages' public names.
LIBS: dict[str, dict[str, str]] = {
    "node": {"pg": "postgres", "postgres": "postgres", "pg-promise": "postgres", "@neondatabase/serverless": "postgres",
             "mysql": "mariadb", "mysql2": "mariadb", "mariadb": "mariadb", "mongodb": "mongo", "mongoose": "mongo",
             "redis": "redis", "ioredis": "redis", "bullmq": "redis", "bull": "redis", "nodemailer": "mailpit",
             "@aws-sdk/client-s3": "minio", "aws-sdk": "minio", "minio": "minio"},
    "python": {"psycopg": "postgres", "psycopg2": "postgres", "psycopg2-binary": "postgres", "asyncpg": "postgres",
               "pymysql": "mariadb", "mysqlclient": "mariadb", "aiomysql": "mariadb", "pymongo": "mongo",
               "motor": "mongo", "redis": "redis", "celery": "redis", "rq": "redis", "boto3": "minio",
               "minio": "minio", "aiosmtplib": "mailpit", "flask-mail": "mailpit", "fastapi-mail": "mailpit"},
    "php": {"ext-pdo_pgsql": "postgres", "ext-pgsql": "postgres", "ext-pdo_mysql": "mariadb", "ext-mysqli": "mariadb",
            "predis/predis": "redis", "ext-redis": "redis", "aws/aws-sdk-php": "minio", "phpmailer/phpmailer": "mailpit",
            "symfony/mailer": "mailpit", "mongodb/mongodb": "mongo"},
    "ruby": {"pg": "postgres", "mysql2": "mariadb", "redis": "redis", "sidekiq": "redis", "aws-sdk-s3": "minio",
             "mongoid": "mongo"},
    "go": {"github.com/jackc/pgx": "postgres", "github.com/lib/pq": "postgres", "github.com/go-sql-driver/mysql": "mariadb",
           "github.com/redis/go-redis": "redis", "github.com/go-redis/redis": "redis",
           "go.mongodb.org/mongo-driver": "mongo", "github.com/minio/minio-go": "minio",
           "github.com/aws/aws-sdk-go-v2/service/s3": "minio"},
}
SCHEMES = {"postgres": "postgres", "postgresql": "postgres", "mysql": "mariadb", "mariadb": "mariadb",
           "mongodb": "mongo", "mongodb+srv": "mongo", "redis": "redis", "rediss": "redis", "smtp": "mailpit"}


def _pw(root: Path) -> str:
    return "test-" + hashlib.sha1(str(Path(root).resolve()).encode()).hexdigest()[:10]


def _fill(v: Any, pw: str, host: str) -> str:
    return str(v).replace("{pw}", pw).replace("{host}", host)


def _interp(v: Any, env: dict[str, str]) -> str:
    """${VAR}, ${VAR:-default}, ${VAR-default}, $VAR as compose does, from the project's .env."""
    def rep(m: re.Match) -> str:
        name, op, default = m.group(1) or m.group(4), m.group(2), m.group(3)
        val = env.get(name)
        if op == ":-" and not val:
            return default or ""
        if op == "-" and val is None:
            return default or ""
        return val or ""
    return re.sub(r"\$\{(\w+)(?:(:?-)([^}]*))?\}|\$(\w+)", rep, str(v))


def _dotenv(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in _read(p).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.removeprefix("export ").partition("=")
        out[k.strip()] = v.strip().strip("'\"")
    return out


def _env_list(v: Any, env: dict[str, str]) -> dict[str, str]:
    if isinstance(v, dict):
        return {str(k): _interp("" if x is None else x, env) for k, x in v.items()}
    out = {}
    for x in v or []:
        k, _, val = str(x).partition("=")
        out[k] = _interp(val, env)
    return out


def _health(svc: dict[str, Any]) -> str:
    t = (svc.get("healthcheck") or {}).get("test")
    if isinstance(t, list):
        if t and t[0] == "CMD-SHELL":
            return " ".join(t[1:])
        if t and t[0] == "CMD":
            return " ".join(t[1:])
        return ""
    return str(t or "")


def _port(svc: dict[str, Any]) -> int | None:
    for p in svc.get("expose") or svc.get("ports") or []:
        m = re.search(r"(\d+)(?:/\w+)?$", str(p.get("target") if isinstance(p, dict) else p))
        if m:
            return int(m.group(1))
    return None


def _compose(root: Path, rel: str) -> dict[str, Any] | None:
    import yaml
    try:
        doc = yaml.safe_load(_read(root / rel)) or {}
    except yaml.YAMLError:
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("services"), dict):
        return None
    env = _dotenv(root / ".env") | _dotenv(root / ".env.example")
    services, app_env = [], {}
    for name, svc in doc["services"].items():
        if not isinstance(svc, dict):
            continue
        senv = _env_list(svc.get("environment"), env)
        if svc.get("build") or not svc.get("image"):
            app_env.update(senv)  # the app itself: its variables are what the app needs
            continue
        cmd = svc.get("command")
        services.append({"name": str(name), "image": _interp(svc["image"], env), "env": senv, "port": _port(svc),
                         "health": _health(svc),
                         "command": cmd if isinstance(cmd, list) else (str(cmd).split() if cmd else [])})
    return {"services": services, "app_env": app_env}


def read(root: str | Path) -> dict[str, Any] | None:
    """The environment the project itself declares (compose, devcontainer), or None."""
    root = Path(root)
    for rel in COMPOSE_FILES:
        if (root / rel).is_file():
            c = _compose(root, rel)
            if c is not None:
                return {"source": rel, **c, "app_env": c["app_env"] or _example_env(root)}
    for rel in (".devcontainer/devcontainer.json", ".devcontainer.json"):
        if (root / rel).is_file():
            try:
                dc = _jsonc(_read(root / rel)) or {}
            except ValueError:
                continue
            files = dc.get("dockerComposeFile")
            files = [files] if isinstance(files, str) else files or []
            base = (root / rel).parent
            for f in files:
                p = (base / f).resolve()
                if p.is_file() and root.resolve() in p.parents:
                    c = _compose(root, str(p.relative_to(root.resolve())))
                    if c is not None:
                        app = {k: str(v) for k, v in (dc.get("containerEnv") or {}).items()}
                        return {"source": rel, "services": [s for s in c["services"] if s["name"] != dc.get("service")],
                                "app_env": c["app_env"] | app}
            if dc.get("containerEnv"):
                return {"source": rel, "services": [], "app_env": {k: str(v) for k, v in dc["containerEnv"].items()}}
    return None


def _example_env(root: Path) -> dict[str, str]:
    for name in (".env.example", ".env.sample", ".env.dist", ".env.template", "example.env"):
        if (root / name).is_file():
            return _dotenv(root / name)
    return {}


def needs(root: str | Path) -> list[tuple[str, str]]:
    """(service, evidence) the manifests point to."""
    root = Path(root)
    found: dict[str, str] = {}

    def add(svc: str, why: str) -> None:
        found.setdefault(svc, why)
    files = _files(root, depth=3)
    rel = {str(p.relative_to(root)): p for p in files}
    for r, p in rel.items():
        name = Path(r).name
        text = _read(p)
        if name == "package.json":
            try:
                pkg = json.loads(text or "{}")
            except ValueError:
                continue
            deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
            for lib, svc in LIBS["node"].items():
                if lib in deps:
                    add(svc, f"{r}: {lib}")
        elif name in ("requirements.txt", "pyproject.toml", "Pipfile", "setup.cfg", "setup.py"):
            low = text.lower()
            for lib, svc in LIBS["python"].items():
                if re.search(rf"(^|[\s\"'\[,]){re.escape(lib)}(\[[\w,]+\])?\s*([<>=!~;\"',\]]|$)", low, re.M):
                    add(svc, f"{r}: {lib}")
        elif name == "composer.json":
            try:
                req = json.loads(text or "{}").get("require") or {}
            except ValueError:
                continue
            for lib, svc in LIBS["php"].items():
                if lib in req:
                    add(svc, f"{r}: {lib}")
        elif name == "Gemfile":
            for lib, svc in LIBS["ruby"].items():
                if re.search(rf"^\s*gem\s+['\"]{re.escape(lib)}['\"]", text, re.M):
                    add(svc, f"{r}: {lib}")
        elif name == "go.mod":
            for lib, svc in LIBS["go"].items():
                if lib in text:
                    add(svc, f"{r}: {lib}")
        elif name == "schema.prisma":
            m = re.search(r'datasource\s+\w+\s*\{[^}]*provider\s*=\s*"(\w+)"', text)
            if m:
                prov = {"postgresql": "postgres", "mysql": "mariadb", "mongodb": "mongo"}.get(m.group(1))
                if prov:
                    add(prov, f"{r}: provider {m.group(1)}")
                else:
                    found.pop("postgres", None)  # sqlite and the like: no server
    for k, v in _example_env(root).items():
        m = re.match(r"([a-z+]+)://", v)
        if m and m.group(1) in SCHEMES:
            add(SCHEMES[m.group(1)], f".env example: {k}")
    return sorted(found.items())


def propose(root: str | Path) -> dict[str, Any]:
    """Backing services from the manifests, with the files that declare them (compose.yaml, .env.example)."""
    root = Path(root)
    pw = _pw(root)
    example = _example_env(root)
    services, app_env, why = [], dict(example), []
    for svc, ev in needs(root):
        c = CATALOG[svc]
        services.append({"name": svc, "image": c["image"], "env": {k: _fill(v, pw, svc) for k, v in c["env"].items()},
                         "port": c["port"], "health": c.get("health") or "", "command": list(c.get("command") or [])})
        why.append(f"{svc}: {ev}")
        for k, v in c["app_env"].items():
            # the project's own variable name when its example already has one with the same role
            key = next((e for e in example if e == k or (k == "DATABASE_URL" and e.endswith("DATABASE_URL"))), k)
            app_env[key] = _fill(v, pw, svc)
    spec = {"source": "proposta", "services": services, "app_env": app_env, "evidence": why}
    if services:
        spec["files"] = files_for(spec, root)
    return spec


def files_for(spec: dict[str, Any], root: Path) -> dict[str, str]:
    """compose.yaml with the backing services (ports on 127.0.0.1, data volumes, healthchecks) and .env.example
    for running the app on the host next to them."""
    import yaml
    doc: dict[str, Any] = {"services": {}, "volumes": {}}
    for s in spec["services"]:
        c = CATALOG.get(s["name"], {})
        d: dict[str, Any] = {"image": s["image"]}
        if s.get("command"):
            d["command"] = s["command"]
        if s.get("env"):
            d["environment"] = s["env"]
        ports = [s["port"]] + ([c["ui_port"]] if c.get("ui_port") else []) if s.get("port") else []
        if ports:
            d["ports"] = [f"127.0.0.1:{p}:{p}" for p in ports]
        if c.get("data"):
            d["volumes"] = [f"{s['name']}-data:{c['data']}"]
            doc["volumes"][f"{s['name']}-data"] = {}
        if s.get("health"):
            d["healthcheck"] = {"test": ["CMD-SHELL", s["health"]], "interval": "5s", "timeout": "5s", "retries": 20}
        doc["services"][s["name"]] = d
    if not doc["volumes"]:
        doc.pop("volumes")
    head = ("# Backing services for development and tests (test values only, never production secrets).\n"
            "# Start them with `docker compose up -d`; the app reads .env (copy .env.example).\n")
    host_env = dict(spec["app_env"])
    names = {s["name"] for s in spec["services"]}
    for k, v in host_env.items():
        host_env[k] = "localhost" if v in names else re.sub(
            r"(//|@)(" + "|".join(map(re.escape, names)) + r")(?=[:/]|$)", r"\1localhost", v)
    out = {"compose.yaml": head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)}
    ex = root / ".env.example"
    if ex.is_file():  # the project's own example stays: only the missing variables are added
        have = _dotenv(ex)
        extra = "".join(f"{k}={v}\n" for k, v in host_env.items() if k not in have)
        if extra:
            text = _read(ex)
            out[".env.example"] = text + ("" if text.endswith("\n") else "\n") + "# backing services (compose.yaml)\n" + extra
    else:
        out[".env.example"] = ("# Test values for local development: never put production secrets here.\n"
                               + "".join(f"{k}={v}\n" for k, v in host_env.items()))
    return out


# -- classification ---------------------------------------------------------------------------------------

C_SIGNALS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(^|/)[\w.@-]+\.service$"), "unit systemd"),
    (re.compile(r"(^|/)Vagrantfile$"), "Vagrant"),
    (re.compile(r"(^|/)molecule/"), "Molecule"),
    (re.compile(r"\.pkr\.(hcl|json)$"), "Packer"),
    (re.compile(r"(^|/)ansible\.cfg$|(^|/)playbooks?/"), "Ansible"),
    (re.compile(r"\.xcodeproj/|\.xcworkspace/"), "progetto Xcode (iOS/macOS)"),
    (re.compile(r"\.nft$|(^|/)netplan/|(^|/)wg\d*\.conf$"), "rete di sistema (nftables, netplan, WireGuard)"),
]
SCRIPT_SIGNALS = re.compile(r"^\s*(sudo\s+)?(systemctl\s+(enable|start|restart)|iptables\s|nft\s|modprobe\s|setcap\s|"
                            r"netplan\s+apply|wg-quick\s)", re.M)


def classify(root: str | Path, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    root = Path(root)
    reasons: list[str] = []
    files = _files(root, depth=4)
    for p in files:
        r = str(p.relative_to(root))
        for rx, what in C_SIGNALS:
            if rx.search(r):
                reasons.append(f"{what}: {r}")
                break
    for p in [f for f in files if f.suffix in (".sh", ".bash") or f.name in ("Makefile", "install")][:300]:
        m = SCRIPT_SIGNALS.search(_read(p, 200_000))
        if m:
            reasons.append(f"comandi di sistema ({m.group(2).split()[0]}): {p.relative_to(root)}")
    wf = root / ".github" / "workflows"
    for p in sorted(wf.glob("*.y*ml")) if wf.is_dir() else []:
        if re.search(r"runs-on:\s*\[?\s*self-hosted", _read(p)):
            reasons.append(f"CI su runner self-hosted: {p.relative_to(root)}")
    reasons = list(dict.fromkeys(reasons))[:12]
    if reasons:
        return {"level": "C", "reasons": reasons}
    if spec and spec.get("services"):
        return {"level": "B", "reasons": [f"servizi: {', '.join(s['name'] for s in spec['services'])}"]
                + list(spec.get("evidence") or [])[:6]}
    return {"level": "A", "reasons": ["solo userland: nessun servizio esterno né segnale di sistema"]}


def seed_commands(root: str | Path) -> list[str]:
    """Migrations and seed the project declares (package scripts, Prisma, Django, Laravel, Rails)."""
    root = Path(root)
    out: list[str] = []
    try:
        scripts = json.loads(_read(root / "package.json") or "{}").get("scripts") or {}
    except ValueError:
        scripts = {}
    for names in (("db:migrate", "migrate", "migrate:deploy", "prisma:migrate"), ("db:seed", "seed")):
        n = next((x for x in names if x in scripts), None)
        if n:
            out.append(f"npm run {n}")
    if not out and (root / "prisma" / "schema.prisma").is_file():
        out.append("npx prisma migrate deploy" if (root / "prisma" / "migrations").is_dir() else "npx prisma db push")
    if (root / "manage.py").is_file():
        out.append("python manage.py migrate")
    if (root / "artisan").is_file():
        out.append("php artisan migrate --seed")
    if (root / "bin" / "rails").is_file():
        out.append("bin/rails db:prepare")
    return out


def describe(root: str | Path) -> dict[str, Any]:
    """What the factory knows about the environment of the project at `root`: declared or proposed spec,
    level, seed."""
    root = Path(root)
    spec = read(root) or propose(root)
    spec["seed"] = seed_commands(root)
    spec.update(classify(root, spec))
    return spec


def summary(spec: dict[str, Any] | None) -> str:
    if not spec:
        return "no environment recorded"
    svcs = ", ".join(f"{s['name']} ({s['image']})" for s in spec.get("services") or []) or "none"
    lines = [f"level {spec.get('level', '?')} · source {spec.get('source', '?')} · services: {svcs}"]
    if spec.get("app_env"):
        lines.append("app variables: " + ", ".join(sorted(spec["app_env"])))
    if spec.get("seed"):
        lines.append("seed: " + " && ".join(spec["seed"]))
    for r in spec.get("reasons") or []:
        lines.append(f"- {r}")
    return "\n".join(lines)


# -- local Docker driver -------------------------------------------------------------------------------------

async def _docker(*args: str, timeout: float = 300) -> tuple[int, str]:
    p = await procs.spawn("docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _, timed = await procs.communicate(p, timeout)
    return (124 if timed else p.returncode or 0), out.decode("utf-8", "replace")


def container_names(prefix: str, spec: dict[str, Any]) -> list[str]:
    return [f"{prefix}-{s['name']}" for s in spec.get("services") or []]


async def up(spec: dict[str, Any], net: str, prefix: str, wait_s: float = 180) -> tuple[dict[str, str], str | None]:
    """Start the backing services on `net` (each reachable by its service name). Returns the app's variables
    and an error, or None. Already running containers are kept."""
    for s in spec.get("services") or []:
        name = f"{prefix}-{s['name']}"
        code, out = await _docker("inspect", "-f", "{{.State.Running}}", name, timeout=30)
        if code == 0 and out.strip() == "true":
            procs.CONTAINERS.add(name)
            continue
        if code == 0:
            await procs.docker_kill(name, remove=True)
        await baseimages.note(s["image"])
        args = ["run", "-d", "--name", name, *procs.LABELS, "--label", f"aifactory.service={s['name']}",
                "--network", net, "--network-alias", s["name"], "--memory", "1g", "--pids-limit", "512"]
        for k, v in (s.get("env") or {}).items():
            args += ["-e", f"{k}={v}"]
        if s.get("health"):
            args += ["--health-cmd", s["health"], "--health-interval", "3s", "--health-retries", "60",
                     "--health-timeout", "5s"]
        procs.CONTAINERS.add(name)
        code, out = await _docker(*args, s["image"], *[str(x) for x in s.get("command") or []], timeout=900)
        if code:
            procs.CONTAINERS.discard(name)
            return {}, f"servizio {s['name']} ({s['image']}): {out[-400:]}"
    deadline = time.time() + wait_s
    for s in spec.get("services") or []:
        name = f"{prefix}-{s['name']}"
        while True:
            code, out = await _docker("inspect", "-f", "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                                      name, timeout=30)
            state, _, health = out.strip().partition("|")
            if code or state in ("exited", "dead"):
                _, logs = await _docker("logs", "--tail", "30", name, timeout=30)
                return {}, f"servizio {s['name']} non avviato: {logs[-600:]}"
            if state == "running" and health in ("", "healthy"):
                if not health:
                    await asyncio.sleep(2)  # no healthcheck: a moment to open its port
                break
            if time.time() > deadline:
                return {}, f"servizio {s['name']}: non pronto dopo {int(wait_s)} s ({health or state})"
            await asyncio.sleep(2)
    return {k: str(v) for k, v in (spec.get("app_env") or {}).items()}, None


async def down(prefix: str) -> None:
    code, out = await _docker("ps", "-a", "--filter", f"name={prefix}-", "--format", "{{.Names}}", timeout=30)
    for n in out.split() if not code else []:
        if n.startswith(prefix + "-"):
            await procs.docker_kill(n, remove=True)
            procs.CONTAINERS.discard(n)


# -- files into the repository ----------------------------------------------------------------------------------

def write_files(ws: Path, files: dict[str, str]) -> list[str]:
    """Write the proposed files into a worktree; an existing compose file is never replaced."""
    done = []
    for rel, text in files.items():
        p = (Path(ws) / rel).resolve()
        if Path(ws).resolve() not in p.parents:
            continue
        if rel in COMPOSE_FILES and any((Path(ws) / c).exists() for c in COMPOSE_FILES):
            continue
        p.write_text(text, encoding="utf-8")
        done.append(rel)
    return done


def start_commit_job(jobs: Any, proj: dict[str, Any], files: dict[str, str]) -> dict[str, Any]:
    """The proposal, committed on a new branch of the project (factory/environment-<time>); nothing is pushed."""
    from . import workspace

    async def work(job: Any) -> dict[str, Any]:
        rid = time.strftime("environment-%Y%m%d-%H%M%S")
        w = await workspace.create(rid, Path(proj["path"]), "write")
        try:
            job.step("scrittura di " + ", ".join(files))
            wrote = write_files(w["ws"], files)
            sha = await workspace.commit(w["ws"], "Add the development environment (backing services, test variables)\n\n"
                                                  "Proposed by aiFactory from the project's manifests.") if wrote else None
            return {"branch": w["branch"], "commit": sha, "files": wrote}
        finally:
            from .janitor import release_workspace
            await release_workspace(w["ws"], w["source"], w["branch"], "ambiente")
    return jobs.start("environment", f"Ambiente di {proj['name']} nel repository", work, project_id=proj["id"])
