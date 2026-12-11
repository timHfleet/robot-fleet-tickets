# Robot fleet tickets

A Jira-style ticketing app for a two-arm robot fleet, published as a claude.ai artifact
(https://claude.ai/artifact/Ens5wtaYAWTbh8d4cccpuC). Tickets and robot statuses are stored in the
artifact's shared database.

- `index.html` – the app: Board, List, Fleet health and Reports views, a clickable robot drawing for
  picking the broken joint or part, a day/night switch, and "Send to shop" that asks for a ticket.
- `daily_tickets.py` – the daily feed. Reads the current tickets and robots, adds today's simulated
  tickets (fleet robots, homes and fault rates from tim-robot-fleet; parts and joint specs from
  robot-arm-sim), moves earlier generated tickets along, and updates robot health
  (working / in shop / fixed and ready to deploy / idle). It prints db_write operations; a scheduled
  Claude task ("Robot fleet tickets: daily live data", 6 PM daily) sends them to the app.

```
python daily_tickets.py current.jsonl robots.jsonl > ops.json            # today
python daily_tickets.py current.jsonl robots.jsonl --backfill 14 > ops.json  # first run
```

Only tickets the script made (`auto: true`) are ever changed; tickets people create are left alone,
and a robot whose status someone set by hand is left alone for 24 hours.
