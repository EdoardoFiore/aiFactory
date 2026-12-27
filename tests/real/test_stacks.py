"""Real environments, no models: small projects of common stacks go through detect, the prepared image and
every detected command without network, as a run would. Opt-in (Docker and network, minutes):

    FACTORY_REAL=1 .venv/bin/python -m pytest -q tests/real

Each project states the result its commands should have on a healthy environment; a mismatch is a factory
problem (detect, sandbox, prepared image), not the project's. Lockfiles are generated in a container at
setup, so they match the real tools.
"""
import asyncio
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from factory import envcheck
from factory.detect import detect

pytestmark = pytest.mark.skipif(not os.environ.get("FACTORY_REAL") or not shutil.which("docker"),
                                reason="real environments: set FACTORY_REAL=1 (needs Docker and network)")

PY_LIB = {"calc/__init__.py": "def add(a, b):\n    return a + b\n",
          "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"}
NODE_SRC = {
    "index.mjs": "import kleur from 'kleur';\nexport const hi = (n) => kleur.green(`hi ${n}`);\n",
    "test/hi.test.mjs": ("import { test } from 'node:test';\nimport assert from 'node:assert';\n"
                         "import { hi } from '../index.mjs';\ntest('hi', () => assert.match(hi('x'), /hi x/));\n"),
    "lint.mjs": "import { readFileSync } from 'node:fs';\nif (readFileSync('index.mjs', 'utf8').includes('\\t')) process.exit(1);\n",
    "build.mjs": ("import { mkdirSync, copyFileSync } from 'node:fs';\nimport 'kleur';\n"
                  "mkdirSync('dist', { recursive: true });\ncopyFileSync('index.mjs', 'dist/index.mjs');\n"),
}


def _pkg(**extra):
    return json.dumps({"name": "hi", "version": "1.0.0", "type": "module", "private": True,
                       "dependencies": {"kleur": "^4.1.5"},
                       "scripts": {"test": "node --test", "lint": "node lint.mjs", "build": "node build.mjs"},
                       **extra}, indent=2)


def _ci(*jobs):
    """A GitHub Actions workflow: jobs as (name, working directory, setup step or None, [commands])."""
    lines = ["name: ci", "on: [push]", "jobs:"]
    for name, wd, setup, cmds in jobs:
        lines += [f"  {name}:", "    runs-on: ubuntu-latest"]
        if wd:
            lines += ["    defaults:", "      run:", f"        working-directory: {wd}"]
        lines += ["    steps:", "      - uses: actions/checkout@v4"]
        if setup:
            lines += textwrap.indent(setup.strip(), "      ").splitlines()
        lines += [f"      - run: {c}" for c in cmds]
    return "\n".join(lines) + "\n"


NET_BUILD = {  # a build that downloads a stylesheet, as web frameworks do for fonts
    "package.json": json.dumps({"name": "net", "version": "1.0.0", "private": True, "scripts": {
        "build": "node -e \"fetch('https://fonts.googleapis.com/css2?family=Inter').then(r => process.exit(r.ok ? 0 : 1))"
                 ".catch(e => { console.error('fetch failed', e.cause && e.cause.code, e.cause && e.cause.hostname); "
                 "process.exit(1) })\""}}),
    "package-lock.json": json.dumps({"name": "net", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
                                     "packages": {"": {"name": "net", "version": "1.0.0"}}}),
}

STACKS = {
    "python-pip-ci": {
        "files": {**PY_LIB, "pyproject.toml": textwrap.dedent("""\
            [project]
            name = "calc"
            version = "0.1.0"
            requires-python = ">=3.11"
            [project.optional-dependencies]
            test = ["pytest"]
            [tool.setuptools]
            packages = ["calc"]
            """),
            ".github/workflows/ci.yml": _ci(("test", "", "- uses: actions/setup-python@v5\n  with:\n    python-version: '3.12'",
                                             ["pip install -e .[test] ruff", "ruff check .", "pytest -q"]))},
        "expect": {"test": "ok", "lint": "ok"},
    },
    "python-requirements-no-ci": {
        "files": {"app.py": "def double(x):\n    return 2 * x\n",
                  "tests/test_app.py": "from app import double\n\n\ndef test_double():\n    assert double(2) == 4\n",
                  "requirements.txt": "pytest\n"},
        "expect": {"test": "ok"},
    },
    "python-uv": {
        "files": {**PY_LIB, "pyproject.toml": textwrap.dedent("""\
            [project]
            name = "calc"
            version = "0.1.0"
            requires-python = ">=3.11"
            [dependency-groups]
            dev = ["pytest"]
            [build-system]
            requires = ["hatchling"]
            build-backend = "hatchling.build"
            [tool.hatch.build.targets.wheel]
            packages = ["calc"]
            """),
            ".github/workflows/ci.yml": _ci(("test", "", "- uses: astral-sh/setup-uv@v5\n- uses: actions/setup-python@v5\n  with:\n    python-version: '3.12'",
                                             ["uv sync --frozen", "uv run pytest -q"]))},
        "gen": ("python:3.12-slim", "pip install -q uv && uv lock"),
        "expect": {"test": "ok"},
    },
    "node-npm": {
        "files": {**NODE_SRC, "package.json": _pkg()},
        "gen": ("node:22-bookworm", "npm install --package-lock-only --no-audit --no-fund"),
        "expect": {"test": "ok", "lint": "ok", "build": "ok"},
    },
    "node-pnpm": {
        "files": {**NODE_SRC, "package.json": _pkg(packageManager="pnpm@9.15.4")},
        "gen": ("node:22-bookworm", "corepack enable pnpm && pnpm install --lockfile-only"),
        "expect": {"test": "ok", "lint": "ok", "build": "ok"},
    },
    "node-yarn": {
        "files": {**NODE_SRC, "package.json": _pkg(packageManager="yarn@1.22.22")},
        "gen": ("node:22-bookworm", "corepack enable yarn && yarn install --ignore-scripts && rm -rf node_modules"),
        "expect": {"test": "ok", "lint": "ok", "build": "ok"},
    },
    "go-modules": {
        "files": {"go.mod": "module example.com/hi\n\ngo 1.22\n\nrequire github.com/google/go-cmp v0.6.0\n",
                  "hi.go": "package hi\n\nfunc Hi(n string) string { return \"hi \" + n }\n",
                  "hi_test.go": ("package hi\n\nimport (\n\t\"testing\"\n\n\t\"github.com/google/go-cmp/cmp\"\n)\n\n"
                                 "func TestHi(t *testing.T) {\n\tif d := cmp.Diff(\"hi x\", Hi(\"x\")); d != \"\" {\n\t\tt.Fatal(d)\n\t}\n}\n"),
                  ".github/workflows/ci.yml": _ci(("test", "", "- uses: actions/setup-go@v5\n  with:\n    go-version: '1.22'",
                                                   ["go vet ./...", "go test ./..."]))},
        "gen": ("golang:1.22-bookworm", "go mod tidy"),
        "expect": {"test": "ok"},
    },
    "rust-cargo": {
        "files": {"Cargo.toml": '[package]\nname = "hi"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\nitoa = "1"\n',
                  "src/lib.rs": ("pub fn hi(n: u32) -> String { let mut b = itoa::Buffer::new(); format!(\"hi {}\", b.format(n)) }\n\n"
                                 "#[cfg(test)]\nmod t { #[test] fn hi() { assert_eq!(super::hi(3), \"hi 3\"); } }\n"),
                  ".github/workflows/ci.yml": _ci(("test", "", None, ["cargo test"]))},
        "gen": ("rust:1-bookworm", "cargo generate-lockfile"),
        "expect": {"test": "ok"},
    },
    "python-git-dependency": {  # a dependency from a git host, named over SSH: fetched over HTTPS via the proxy
        "files": {"app.py": "import six\n\n\ndef double(x):\n    return 2 * x\n",
                  "tests/test_app.py": "from app import double\n\n\ndef test_double():\n    assert double(2) == 4\n",
                  "requirements.txt": "pytest\nsix @ git+ssh://git@github.com/benjaminp/six.git@1.16.0\n"},
        "settings": {"install_command": "apt-get update -qq && apt-get install -y -qq --no-install-recommends git "
                                        ">/dev/null && pip install -q -r requirements.txt"},
        "expect": {"test": "ok"},
    },
    "install-blocked-host": {  # the install reaches registries only: another host is refused and named
        "files": {**PY_LIB, "requirements.txt": "pytest\n"},
        "settings": {"install_command": "pip install -q -r requirements.txt && "
                                        "python -c \"import urllib.request; urllib.request.urlopen('https://example.com')\""},
        "expect": {"test": "prepare"},
        "prepare_error": "example.com",
    },
    "build-needs-network": {"files": NET_BUILD, "expect": {"build": "network"}},
    "build-with-egress-allowlist": {"files": NET_BUILD, "settings": {"sandbox_egress": "fonts.googleapis.com"},
                                    "expect": {"build": "ok"}},
    "monorepo-python-php": {  # composer installs into vendor/ at the start of the command, via the registries proxy
        "files": {**PY_LIB, "pyproject.toml": ('[project]\nname = "calc"\nversion = "0.1.0"\n'
                                              '[project.optional-dependencies]\ntest = ["pytest"]\n[tool.setuptools]\npackages = ["calc"]\n'),
                  "php/composer.json": json.dumps({"name": "x/hi", "require-dev": {"phpunit/phpunit": "^10.5"},
                                                   "autoload": {"psr-4": {"Hi\\": "src/"}}}),
                  "php/src/Hi.php": "<?php\nnamespace Hi;\nclass Hi { public static function hi(): string { return 'hi'; } }\n",
                  "php/tests/HiTest.php": ("<?php\nuse PHPUnit\\Framework\\TestCase;\nfinal class HiTest extends TestCase {\n"
                                           "  public function testHi(): void { $this->assertSame('hi', \\Hi\\Hi::hi()); }\n}\n"),
                  ".github/workflows/ci.yml": _ci(
                      ("backend", "", "- uses: actions/setup-python@v5\n  with:\n    python-version: '3.12'",
                       ["pip install -e .[test]", "pytest -q"]),
                      ("php", "php", "- uses: shivammathur/setup-php@v2\n  with:\n    php-version: '8.3'",
                       ["composer install", "vendor/bin/phpunit tests"]))},
        "expect": {"test": "ok", "test[php]": "ok"},
    },
    "monorepo-python-node": {
        "files": {**{f"backend/{k}": v for k, v in PY_LIB.items()},
                  "backend/pyproject.toml": ('[project]\nname = "calc"\nversion = "0.1.0"\n'
                                             '[project.optional-dependencies]\ntest = ["pytest"]\n[tool.setuptools]\npackages = ["calc"]\n'),
                  **{f"web/{k}": v for k, v in NODE_SRC.items()}, "web/package.json": _pkg(),
                  ".github/workflows/ci.yml": _ci(
                      ("backend", "backend", "- uses: actions/setup-python@v5\n  with:\n    python-version: '3.12'",
                       ["pip install -e .[test]", "pytest -q"]),
                      ("web", "web", "- uses: actions/setup-node@v4\n  with:\n    node-version: 22", ["npm ci", "npm test"]))},
        "gen": ("node:22-bookworm", "cd web && npm install --package-lock-only --no-audit --no-fund"),
        "expect": {"test": "ok", "test[web]": "ok"},
    },
}


def _make(root: Path, spec: dict) -> Path:
    for rel, text in spec["files"].items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    if spec.get("gen"):
        image, cmd = spec["gen"]
        uid = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "0:0"
        r = subprocess.run(["docker", "run", "--rm", "-v", f"{root}:/w", "-w", "/w", "-e", "HOME=/tmp", image, "sh", "-c",
                            f"{cmd}; chown -R {uid} /w"], capture_output=True, text=True, timeout=900)
        assert r.returncode == 0, f"fixture setup failed: {r.stdout[-2000:]}{r.stderr[-2000:]}"
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "init"], cwd=root, check=True)
    return root


@pytest.mark.parametrize("name", sorted(STACKS))
def test_stack_environment(name, tmp_path):
    spec = STACKS[name]
    repo = _make(tmp_path / name, spec)
    d = detect(repo)
    settings = {**d["suggestions"], **spec.get("settings", {})}
    lines: list[str] = []
    base = asyncio.run(envcheck.verify(repo, settings, lines.append, timeout=900))
    got = {g: r["kind"] for g, r in envcheck.by_gate(base).items()}
    wrong = {g: (k, got.get(g, "not detected")) for g, k in spec["expect"].items() if got.get(g) != k}
    detail = {g: r["output"][-700:] for g, r in envcheck.by_gate(base).items() if g in wrong}
    prep = [t["prepared"]["error"][-1500:] for t in base.get("targets", []) if not t["prepared"]["ok"]]
    if spec.get("prepare_error"):
        assert any(spec["prepare_error"] in e for e in prep), f"{name}: blocked host not reported: {prep}"
    assert not wrong, (f"{name}: expected vs got {wrong}\nsettings: {json.dumps(settings, indent=1)}\n"
                       f"prepare errors: {prep}\noutputs: {json.dumps(detail, indent=1)}\nlog tail: {lines[-15:]}")
