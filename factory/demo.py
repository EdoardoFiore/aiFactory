"""A small sample repository for the guided tour, with a few deliberate defects for the reviewers to find."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

FILES: dict[str, str] = {
    "README.md": """# shop-api (demo aiFactory)

Piccola API di esempio usata dal tour guidato di aiFactory. Contiene di proposito alcuni difetti
(una SQL injection, una lista senza paginazione, un controllo di autorizzazione mancante) così
i revisori hanno qualcosa da trovare.

Avvio dei test: `pytest -q`
""",
    "requirements.txt": "pytest>=8\n",
    "app/__init__.py": "",
    "app/db.py": '''import sqlite3


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, name TEXT);
        CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, user_id INTEGER, total REAL);
        """
    )
    return conn
''',
    "app/users.py": '''from .db import connect


def find_user(conn, email: str):
    # BUG (demo): the email is formatted into the SQL string
    return conn.execute(f"SELECT * FROM users WHERE email = '{email}'").fetchone()


def add_user(conn, email: str, name: str) -> int:
    cur = conn.execute("INSERT INTO users(email, name) VALUES (?, ?)", (email, name))
    return cur.lastrowid
''',
    "app/orders.py": '''def list_orders(conn, user_id: int):
    # returns every order: no pagination (demo)
    return [dict(r) for r in conn.execute("SELECT * FROM orders WHERE user_id = ?", (user_id,))]


def delete_order(conn, order_id: int, current_user_id: int) -> None:
    # BUG (demo): current_user_id is never checked against the order owner
    conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
''',
    "tests/test_users.py": '''from app.db import connect
from app.users import add_user, find_user


def test_find_user():
    conn = connect()
    add_user(conn, "a@example.org", "Ada")
    assert find_user(conn, "a@example.org")["name"] == "Ada"
''',
}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=aiFactory demo", "-c", "user.email=demo@localhost",
                    "-c", "init.defaultBranch=main", *args],
                   cwd=cwd, check=True, capture_output=True)


def _create(path: Path) -> Path:
    if (path / ".git").exists():
        return path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    for rel, text in FILES.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    _git(path, "init", "-q")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "Demo shop API")
    return path.resolve()


async def create_demo_repo(path: Path) -> Path:
    return await asyncio.to_thread(_create, path)
