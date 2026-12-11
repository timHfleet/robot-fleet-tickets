"""Robot fleet tickets - Python version.

A small Flask server with a SQLite database. It serves the same app page (index.html) and stores
tickets and robot statuses on this computer, instead of in the claude.ai artifact's shared database.

  python app.py                          start the app, then open http://localhost:5050
  python app.py --port 8000              use another port
  python app.py feed                     add today's simulated tickets (daily_tickets.py)
  python app.py feed --backfill 14       first run: also fill in the last 14 days

The page talks to the server through a tiny REST API:
  GET    /api/<tickets|robots>           every document as [{id, data, version}]
  PUT    /api/<tickets|robots>/<id>      save one document (JSON object body)
  DELETE /api/<tickets|robots>/<id>      delete one document
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "tickets.db"
COLLECTIONS = {"tickets", "robots"}
DOC_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
MAX_DOC_BYTES = 200_000  # one ticket with a long history is a few KB


# ---------- storage: one table of JSON documents, each with a version that goes up on every save ----------

def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS docs ("
        " coll TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, version INTEGER NOT NULL,"
        " PRIMARY KEY (coll, id))"
    )
    return con


def list_docs(con: sqlite3.Connection, coll: str) -> list[dict]:
    rows = con.execute("SELECT id, data, version FROM docs WHERE coll = ? ORDER BY id", (coll,))
    return [{"id": r["id"], "data": json.loads(r["data"]), "version": r["version"]} for r in rows]


def put_doc(con: sqlite3.Connection, coll: str, doc_id: str, data: dict, if_version: int | None = None) -> bool:
    """Save a document. With if_version, only save if nobody changed it since that version."""
    row = con.execute("SELECT version FROM docs WHERE coll = ? AND id = ?", (coll, doc_id)).fetchone()
    if if_version is not None and row is not None and row["version"] != if_version:
        return False
    version = row["version"] + 1 if row else 1
    con.execute(
        "INSERT INTO docs (coll, id, data, version) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (coll, id) DO UPDATE SET data = excluded.data, version = excluded.version",
        (coll, doc_id, json.dumps(data, ensure_ascii=False), version),
    )
    return True


def delete_doc(con: sqlite3.Connection, coll: str, doc_id: str) -> None:
    con.execute("DELETE FROM docs WHERE coll = ? AND id = ?", (coll, doc_id))


# ---------- web app ----------

app = Flask(__name__)


def checked(coll: str, doc_id: str | None = None) -> None:
    if coll not in COLLECTIONS or (doc_id is not None and not DOC_ID.match(doc_id)):
        abort(404)


@app.get("/")
def page():
    return send_file(HERE / "index.html")


@app.get("/api/<coll>")
def get_all(coll: str):
    checked(coll)
    with connect() as con:
        return jsonify(list_docs(con, coll))


@app.put("/api/<coll>/<doc_id>")
def save(coll: str, doc_id: str):
    checked(coll, doc_id)
    if request.content_length and request.content_length > MAX_DOC_BYTES:
        abort(413)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Send the document as a JSON object")
    with connect() as con:
        put_doc(con, coll, doc_id, data)
    return "", 204


@app.delete("/api/<coll>/<doc_id>")
def remove(coll: str, doc_id: str):
    checked(coll, doc_id)
    with connect() as con:
        delete_doc(con, coll, doc_id)
    return "", 204


# ---------- daily feed: run daily_tickets.py against this database ----------

def feed(backfill: int) -> None:
    with connect() as con, tempfile.TemporaryDirectory() as tmp:
        dumps = []
        for coll in ("tickets", "robots"):
            path = Path(tmp) / f"{coll}.jsonl"
            path.write_text("\n".join(json.dumps(d, ensure_ascii=False) for d in list_docs(con, coll)), encoding="utf-8")
            dumps.append(str(path))
        cmd = [sys.executable, str(HERE / "daily_tickets.py"), *dumps]
        if backfill:
            cmd += ["--backfill", str(backfill)]
        run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        if run.returncode != 0:
            sys.exit(f"daily_tickets.py failed:\n{run.stderr}")
        ops = json.loads(run.stdout)
        saved = skipped = 0
        for op in ops:
            coll, doc_id = op["path"].split("/", 1)
            if coll in COLLECTIONS and op.get("op") == "set" and put_doc(con, coll, doc_id, op["data"], op.get("ifVersion")):
                saved += 1
            else:
                skipped += 1
        print(run.stderr.strip())
        print(f"Saved {saved} changes to {DB_PATH.name}" + (f" ({skipped} skipped: changed by someone meanwhile)" if skipped else ""))


def main() -> None:
    ap = argparse.ArgumentParser(description="Robot fleet tickets (Python version)")
    ap.add_argument("--port", type=int, default=5050)
    sub = ap.add_subparsers(dest="cmd")
    fp = sub.add_parser("feed", help="add today's simulated tickets")
    fp.add_argument("--backfill", type=int, default=0, help="also simulate this many past days")
    a = ap.parse_args()
    if a.cmd == "feed":
        feed(a.backfill)
        return
    connect().close()
    print(f"Robot fleet tickets: open http://localhost:{a.port}  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=a.port)


if __name__ == "__main__":
    main()
