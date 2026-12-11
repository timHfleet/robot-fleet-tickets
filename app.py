"""Robot fleet tickets - Python version.

A small Flask server that serves the app page (index.html) and stores tickets and robot statuses.
On your computer it uses a SQLite file (tickets.db). On a server it uses Postgres when DATABASE_URL is set.

  python app.py                          start the app, then open http://localhost:5050
  python app.py --port 8000              use another port
  python app.py feed                     add today's simulated tickets (daily_tickets.py)
  python app.py feed --backfill 14       also fill in the last 14 days (done automatically when the database is empty)
  python app.py export-demo              write demo.json, the sample tickets the page loads when it has no server (GitHub Pages)

On a server (see render.yaml) it runs with gunicorn:  gunicorn app:app
Settings, all optional:
  DATABASE_URL     Postgres connection string; without it, tickets.db next to this file is used
  APP_USERNAME     with APP_PASSWORD, everyone must sign in with this username and password
  APP_PASSWORD

The page talks to the server through a tiny REST API:
  GET    /api/<tickets|robots>           every document as [{id, data, version}]
  PUT    /api/<tickets|robots>/<id>      save one document (JSON object body)
  DELETE /api/<tickets|robots>/<id>      delete one document
  GET    /healthz                        "ok" (no sign-in needed; used by the host's health check)
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "tickets.db"
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))
APP_USERNAME = os.environ.get("APP_USERNAME", "")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
COLLECTIONS = {"tickets", "robots"}
DOC_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
MAX_DOC_BYTES = 200_000  # one ticket with a long history is a few KB


# ---------- storage: one table of JSON documents, each with a version that goes up on every save ----------

class Store:
    """A database connection for one request or job: SQLite locally, Postgres when DATABASE_URL is set.
    Use it in a `with` block: changes are committed at the end, or rolled back if something fails."""

    def __init__(self) -> None:
        if USE_POSTGRES:
            import psycopg  # only needed on the server

            self.con = psycopg.connect(DATABASE_URL)
            self.mark = "%s"
        else:
            self.con = sqlite3.connect(DB_PATH)
            self.mark = "?"
        self.run(
            "CREATE TABLE IF NOT EXISTS docs ("
            " coll TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, version INTEGER NOT NULL,"
            " PRIMARY KEY (coll, id))"
        )

    def run(self, sql: str, args: tuple = ()):
        cur = self.con.cursor()
        cur.execute(sql.replace("?", self.mark), args)
        return cur

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, kind, err, tb) -> None:
        if kind is None:
            self.con.commit()
        else:
            self.con.rollback()
        self.con.close()

    def list_docs(self, coll: str) -> list[dict]:
        rows = self.run("SELECT id, data, version FROM docs WHERE coll = ? ORDER BY id", (coll,)).fetchall()
        return [{"id": i, "data": json.loads(d), "version": v} for i, d, v in rows]

    def put_doc(self, coll: str, doc_id: str, data: dict, if_version: int | None = None) -> bool:
        """Save a document. With if_version, only save if nobody changed it since that version."""
        lock = " FOR UPDATE" if USE_POSTGRES else ""  # Postgres: hold the row so two saves can't cross
        row = self.run(f"SELECT version FROM docs WHERE coll = ? AND id = ?{lock}", (coll, doc_id)).fetchone()
        if if_version is not None and row is not None and row[0] != if_version:
            return False
        self.run(
            "INSERT INTO docs (coll, id, data, version) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (coll, id) DO UPDATE SET data = excluded.data, version = excluded.version",
            (coll, doc_id, json.dumps(data, ensure_ascii=False), row[0] + 1 if row else 1),
        )
        return True

    def delete_doc(self, coll: str, doc_id: str) -> None:
        self.run("DELETE FROM docs WHERE coll = ? AND id = ?", (coll, doc_id))


# ---------- web app ----------

app = Flask(__name__)


@app.before_request
def sign_in():
    """When APP_USERNAME and APP_PASSWORD are set, every page and API call needs them (the browser asks once)."""
    if not (APP_USERNAME and APP_PASSWORD) or request.path == "/healthz":
        return None
    auth = request.authorization
    if auth and hmac.compare_digest(auth.username or "", APP_USERNAME) and hmac.compare_digest(auth.password or "", APP_PASSWORD):
        return None
    return Response("Sign in to see the robot fleet tickets.", 401, {"WWW-Authenticate": 'Basic realm="Robot fleet tickets", charset="UTF-8"'})


def checked(coll: str, doc_id: str | None = None) -> None:
    if coll not in COLLECTIONS or (doc_id is not None and not DOC_ID.match(doc_id)):
        abort(404)


@app.get("/healthz")
def health():
    return "ok"


@app.get("/")
def page():
    return send_file(HERE / "index.html")


@app.get("/api/<coll>")
def get_all(coll: str):
    checked(coll)
    with Store() as st:
        return jsonify(st.list_docs(coll))


@app.put("/api/<coll>/<doc_id>")
def save(coll: str, doc_id: str):
    checked(coll, doc_id)
    if request.content_length and request.content_length > MAX_DOC_BYTES:
        abort(413)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Send the document as a JSON object")
    with Store() as st:
        st.put_doc(coll, doc_id, data)
    return "", 204


@app.delete("/api/<coll>/<doc_id>")
def remove(coll: str, doc_id: str):
    checked(coll, doc_id)
    with Store() as st:
        st.delete_doc(coll, doc_id)
    return "", 204


# ---------- daily feed: run daily_tickets.py against the database ----------

def feed(backfill: int) -> None:
    with Store() as st, tempfile.TemporaryDirectory() as tmp:
        tickets = st.list_docs("tickets")
        if not tickets and not backfill:
            backfill = 14  # first run on a fresh database: fill in two weeks so the app has history
            print("Database is empty: filling in the last 14 days first.")
        dumps = []
        for coll, docs in (("tickets", tickets), ("robots", st.list_docs("robots"))):
            path = Path(tmp) / f"{coll}.jsonl"
            path.write_text("\n".join(json.dumps(d, ensure_ascii=False) for d in docs), encoding="utf-8")
            dumps.append(str(path))
        cmd = [sys.executable, str(HERE / "daily_tickets.py"), *dumps]
        if backfill:
            cmd += ["--backfill", str(backfill)]
        run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        if run.returncode != 0:
            sys.exit(f"daily_tickets.py failed:\n{run.stderr}")
        saved = skipped = 0
        for op in json.loads(run.stdout):
            coll, doc_id = op["path"].split("/", 1)
            if coll in COLLECTIONS and op.get("op") == "set" and st.put_doc(coll, doc_id, op["data"], op.get("ifVersion")):
                saved += 1
            else:
                skipped += 1
        print(run.stderr.strip())
        where = "Postgres" if USE_POSTGRES else DB_PATH.name
        print(f"Saved {saved} changes to {where}" + (f" ({skipped} skipped: changed by someone meanwhile)" if skipped else ""))


def export_demo() -> None:
    """Write demo.json: every ticket and robot, for the sandbox demo. The page moves the dates forward on load."""
    with Store() as st:
        tickets = [{**d["data"], "id": d["id"]} for d in st.list_docs("tickets")]
        robots = {d["id"]: {**d["data"], "name": d["id"]} for d in st.list_docs("robots")}
    newest = max([t.get("updated") or t.get("created") or 0 for t in tickets] + [r.get("since") or 0 for r in robots.values()])
    out = HERE / "demo.json"
    out.write_text(json.dumps({"newest": newest, "tickets": tickets, "robots": robots}, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {out.name}: {len(tickets)} tickets, {len(robots)} robots")


def main() -> None:
    ap = argparse.ArgumentParser(description="Robot fleet tickets (Python version)")
    ap.add_argument("--port", type=int, default=5050)
    sub = ap.add_subparsers(dest="cmd")
    fp = sub.add_parser("feed", help="add today's simulated tickets")
    fp.add_argument("--backfill", type=int, default=0, help="also simulate this many past days")
    sub.add_parser("export-demo", help="write demo.json for the sandbox demo")
    a = ap.parse_args()
    if a.cmd == "feed":
        feed(a.backfill)
        return
    if a.cmd == "export-demo":
        export_demo()
        return
    with Store():
        pass  # create the table up front
    print(f"Robot fleet tickets: open http://localhost:{a.port}  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=a.port)


if __name__ == "__main__":
    main()
