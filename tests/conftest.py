import os
import subprocess
import tempfile
from pathlib import Path

import pytest

_DATA = tempfile.mkdtemp(prefix="factory-test-")
os.environ["FACTORY_DATA"] = _DATA
os.environ["FACTORY_MOCK"] = "1"
os.environ["FACTORY_RESUME_ON_RESTART"] = "0"  # test servers start and stop all the time


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample"
    (repo / "app").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "README.md").write_text("# Sample\nA tiny service.\n")
    (repo / "pyproject.toml").write_text('[project]\nname="sample"\nversion="0.1"\n[tool.pytest.ini_options]\n')
    (repo / "app" / "__init__.py").write_text("")
    (repo / "app" / "users.py").write_text(
        "import sqlite3\n\n\ndef find_user(conn, name):\n"
        "    return conn.execute(f\"SELECT * FROM users WHERE name = '{name}'\").fetchone()\n\n\n"
        "class UserService:\n    def __init__(self, conn):\n        self.conn = conn\n"
    )
    (repo / "tests" / "test_users.py").write_text("def test_placeholder():\n    assert True\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def pytest_sessionfinish(session, exitstatus):
    """Nothing is left behind by the tests either: the containers, networks and images labelled with this
    session's data directory, then the directory itself."""
    import hashlib
    import shutil
    data_id = hashlib.sha1(str(Path(_DATA).resolve()).encode()).hexdigest()[:12]
    label = f"label=aifactory.data={data_id}"
    if shutil.which("docker"):
        def ids(*args):
            try:
                return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60).stdout.split()
            except (OSError, subprocess.SubprocessError):
                return []
        for kind, ls, rm in (("containers", ["ps", "-aq", "--filter", label], ["rm", "-f", "-v"]),
                             ("networks", ["network", "ls", "-q", "--filter", label], ["network", "rm"]),
                             ("images", ["images", "-q", "--filter", label], ["rmi", "-f"])):
            found = sorted(set(ids(*ls)))
            if found:
                try:
                    subprocess.run(["docker", *rm, *found], capture_output=True, timeout=300)
                except (OSError, subprocess.SubprocessError):
                    pass
    shutil.rmtree(_DATA, ignore_errors=True)
