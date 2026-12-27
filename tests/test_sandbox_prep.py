"""Prepared images: what changes their digest, and when the sandbox links ./node_modules."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from factory import sandbox


def test_build_outputs_do_not_change_the_dependency_digest(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "site"}')
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    before = sandbox._dep_digest(tmp_path, "node:22", "pnpm install")
    for d in (".next", ".nuxt", ".svelte-kit", "coverage"):  # a build writes .next/package.json
        (tmp_path / d).mkdir()
        (tmp_path / d / "package.json").write_text('{"type": "commonjs"}')
    assert sandbox._dep_digest(tmp_path, "node:22", "pnpm install") == before
    (tmp_path / "package.json").write_text('{"name": "site", "dependencies": {"x": "1"}}')
    assert sandbox._dep_digest(tmp_path, "node:22", "pnpm install") != before


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a shell")
@pytest.mark.parametrize("scripts, linked", [
    ('{"scripts": {"build": "next build"}}', False),  # Next.js resolves the link to /node_modules and fails
    ('{"scripts": {"build": "node ./node_modules/x/cli.js"}}', True),  # a path into node_modules: linked
])
def test_node_modules_is_linked_only_for_scripts_that_name_a_path_in_it(tmp_path, scripts, linked):
    nm = tmp_path / "prepared"
    nm.mkdir()
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "package.json").write_text(scripts)
    cmd = sandbox.NODE_LINK.replace(" /node_modules", f" {nm}")  # the prepared folder, here outside a container
    subprocess.run(["sh", "-c", cmd], cwd=proj, check=True)
    assert (proj / "node_modules").is_symlink() is linked


async def test_a_commit_that_collides_in_the_image_store_is_retried(monkeypatch):
    calls = []

    async def fake_docker(*args, **kw):
        calls.append(args)
        if len(calls) == 1:
            return 1, ("Error response from daemon: mount callback failed: failed to commit: rename "
                       "/var/lib/desktop-containerd/daemon/io.containerd.content.v1.content/ingest/x/data: "
                       "no such file or directory")
        return 0, "sha256:abc"
    monkeypatch.setattr(sandbox, "_docker", fake_docker)
    monkeypatch.setattr(sandbox.asyncio, "sleep", lambda s: _done())
    assert await sandbox.commit("c", "t", []) == (0, "sha256:abc") and len(calls) == 2
    calls.clear()

    async def broken(*args, **kw):
        calls.append(args)
        return 1, "no space left on device"
    monkeypatch.setattr(sandbox, "_docker", broken)
    assert (await sandbox.commit("c", "t", []))[0] == 1 and len(calls) == 1  # other errors: no retry


async def _done():
    return None
