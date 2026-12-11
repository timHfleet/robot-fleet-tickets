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

## Try the demo

**https://timhfleet.github.io/robot-fleet-tickets/** is a sandbox: it loads sample tickets (`demo.json`) the first time
you open it, moved forward so they are dated today, and saves anything you change in your own browser only.
Rebuild the samples from the database with `python app.py export-demo`.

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
| GET | `/healthz` | `ok`, without signing in (for the host's health check) |

## Put it on a real server (Render)

On a server the app stores everything in **Postgres** (set `DATABASE_URL`) instead of the `tickets.db` file,
which a host like Render wipes on every restart. Set `APP_USERNAME` and `APP_PASSWORD` and everyone must
sign in with them; the browser asks once. Without them the app is open, as it is on your own computer.

`render.yaml` sets the whole thing up on Render:

1. Push this repo to GitHub (done).
2. On https://dashboard.render.com choose **New → Blueprint**, connect GitHub, and pick `robot-fleet-tickets`.
3. Render shows three things to create: the web app, a Postgres database and the daily feed job.
   Type a username and a strong password for `APP_USERNAME` and `APP_PASSWORD`, then click **Apply**.
4. When the web app says **Live**, open its address (like `https://robot-fleet-tickets.onrender.com`) and sign in.
5. The database starts empty. Fill it once: open the **robot-fleet-daily-feed** job and click **Trigger Run**
   (on an empty database the feed fills in the last 14 days by itself). After that it runs every day at 6 PM Pacific.

Costs on Render, as of writing: the web app and database have free plans (the free database expires after
30 days, and a free web app sleeps when nobody uses it, so the first visit after a while takes a few seconds).
Cron jobs are not free; the daily feed needs the smallest paid plan, or remove it from `render.yaml` and run
`python app.py feed` some other way.

## The daily feed on claude.ai

A scheduled Claude task ("Robot fleet tickets: daily live data", 6 PM daily) runs the script and sends its
writes to the artifact:

```
python daily_tickets.py current.jsonl robots.jsonl > ops.json            # today
python daily_tickets.py current.jsonl robots.jsonl --backfill 14 > ops.json  # first run
```

Only tickets the script made (`auto: true`) are ever changed; tickets people create are left alone,
and a robot whose status someone set by hand is left alone for 24 hours.
