"""Minibacheca: a tiny shared notice board (Flask + SQLite)."""
import os
import sqlite3

from flask import Flask, g, redirect, render_template, request, url_for

app = Flask(__name__)
app.config["DATABASE"] = os.environ.get("BACHECA_DB", os.path.join(os.path.dirname(__file__), "bacheca.db"))


def db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, author TEXT NOT NULL, "
                     "text TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)")
    return g.db


@app.teardown_appcontext
def close(_exc) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@app.get("/")
def index():
    notes = db().execute("SELECT * FROM notes ORDER BY id DESC LIMIT 100").fetchall()
    return render_template("index.html", notes=notes)


@app.post("/notes")
def add_note():
    author = request.form.get("author", "").strip()[:40]
    text = request.form.get("text", "").strip()[:500]
    if author and text:
        db().execute("INSERT INTO notes(author, text) VALUES (?, ?)", (author, text))
        db().commit()
    return redirect(url_for("index"))


@app.get("/health")
def health():
    return {"ok": True}


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))
