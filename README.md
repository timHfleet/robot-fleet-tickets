# Robot fleet tickets

A Jira-style ticketing app for a two-arm robot fleet. It runs two ways from the same page:

- **On claude.ai** as an artifact (https://claude.ai/artifact/Ens5wtaYAWTbh8d4cccpuC). Tickets and robot
  statuses are stored in the artifact's shared database.
- **In Python** on your own computer: a Flask server with a SQLite database (`app.py`).

## Files

- `index.html` – the app: Board, List, Fleet health and Reports views, a short "Create ticket" form with
  more details tucked away, a clickable robot drawing for picking the broken joint or part, a day/night
  switch, and "Send to shop" that asks for a ticket. It uses the artifact database on claude.ai and the
  Python server's API when it is opened from `python app.py`.
- `app.py` – the Python version: serves the page and stores tickets and robots in `tickets.db`.
- `daily_tickets.py` – the daily feed. Reads the current tickets and robots, adds today's simulated
  tickets (fleet robots, homes and fault rates from tim-robot-fleet; parts and joint specs from
  robot-arm-sim), moves earlier generated tickets along, and updates robot health
  (working / in shop / fixed and ready to deploy / idle). It prints database writes.

## Run the Python version

```
pip install -r requirements.txt
python app.py feed --backfill 14     # first time: fill in the last two weeks of tickets
python app.py                        # then open http://localhost:5050
python app.py feed                   # each day: add today's tickets
```

`app.py` also takes `--port 8000` to use another port. The API it serves:

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/api/tickets` or `/api/robots` | every document as `[{id, data, version}]` |
| PUT | `/api/<tickets or robots>/<id>` | save one document (JSON object body) |
| DELETE | `/api/<tickets or robots>/<id>` | delete one document |

## The daily feed on claude.ai

A scheduled Claude task ("Robot fleet tickets: daily live data", 6 PM daily) runs the script and sends its
writes to the artifact:

```
python daily_tickets.py current.jsonl robots.jsonl > ops.json            # today
python daily_tickets.py current.jsonl robots.jsonl --backfill 14 > ops.json  # first run
```

Only tickets the script made (`auto: true`) are ever changed; tickets people create are left alone,
and a robot whose status someone set by hand is left alone for 24 hours.
