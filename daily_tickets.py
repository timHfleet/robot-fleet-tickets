"""Daily ticket feed for the "Robot fleet tickets" app.

Reads the app's current tickets (a db_list dump: one JSON object per line with id, data, version),
adds today's new tickets for the two-arm robot fleet, and moves earlier auto-generated tickets along
(To do -> Assigned -> In progress -> Resolved -> Closed) the way a real team would.
Prints a JSON list of db_write ops (set, with ifVersion for tickets that already exist).

Only tickets this script made (auto: true) are ever changed. Tickets people create are never touched.
Each day's tickets have fixed ids (dYYYYMMDD-N), so running twice on the same day adds nothing twice.

Usage:
  python daily_tickets.py current.jsonl > ops.json              # today
  python daily_tickets.py current.jsonl --backfill 14 > ops.json  # fill the last 14 days too
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, datetime, time, timedelta

# Fleet, homes and operators from tim-robot-fleet (backend/app/sim.py)
FLEET = ["Atlas-01", "Atlas-02", "Atlas-03", "Borealis-04", "Borealis-05", "Cirrus-06", "Cirrus-07", "Delta-08"]
ROBOT_W = [1, 1.6, 1, 3, 1, 1.6, 1, 1.2]  # Borealis-04 is in a wear cycle, so it breaks more often
HOMES = ["Maple St", "Harbor View", "Elm Court", "Cedar Loft", "Pine Ridge", "Oak Terrace"]
HOME_OF = {r: HOMES[i % len(HOMES)] for i, r in enumerate(FLEET)}
OPERATORS = ["Maya Torres", "Jordan Lee", "Priya Nair", "Sam Okafor", "Lena Fischer", "Hana Sato",
             "Chris Morgan", "Ava Brooks", "Zara Ahmed", "Leo Rossi", "Iris Novak", "Theo Grant"]
TECHS = ["Field tech", "Field tech", "Robotics eng", "DevOps"]
TASKS = {"fold_towel": "Fold towel", "load_dishwasher": "Load dishwasher", "wipe_table": "Wipe table",
         "pick_and_place": "Pick and place", "open_drawer": "Open drawer"}
OBJECTS = ["cup", "towel", "plate", "utensil", "box", "bottle", "sponge"]
LIGHT = ["daylight", "warm indoor", "dim", "mixed"]

# Two-arm robot parts from robot-arm-sim (frontend/src/lib/kinematics.ts)
JOINTS = [("sp", "Shoulder pitch", 12), ("sr", "Shoulder roll", 10), ("sy", "Upper-arm twist", 8), ("el", "Elbow", 25),
          ("fy", "Forearm twist", 10), ("wp", "Wrist pitch", 15), ("wy", "Wrist yaw", 20)]
JOINT_NAME = {k: n for k, n, _ in JOINTS}
SIDE = {"R": "Right arm", "L": "Left arm"}

# name, category, part ("joint" = pick a joint), priority, weight, descriptions, fixes
SYMS = [
    ("Gripper jam", "Mechanical", "gr", "P2", 30,
     ["Gripper stopped closing fully during {task} and dropped a {obj}.", "Fingers stuck half open while picking a {obj} in {task}."],
     ["Cleared debris from the finger rails and re-tested 20 grasps.", "Replaced worn finger pads.", "Tightened the finger linkage screws."]),
    ("Joint LED red (over torque)", "Mechanical", "joint", "P2", 15,
     ["{joint} LED went red while holding a {obj} during {task}."],
     ["Lowered the payload in the task plan and re-tested.", "Re-greased the gearbox; torque back under half rating."]),
    ("Stuck at joint limit", "Mechanical", "joint", "P2", 8,
     ["{joint} hit its limit and the arm froze during {task}."],
     ["Reset the joint and fixed the reach target that pushed past the limit."]),
    ("Grinding or noisy joint", "Mechanical", "joint", "P3", 8,
     ["Grinding noise from the {joint} when it turns quickly."],
     ["Replaced the joint bearing.", "Re-greased the joint; noise gone."]),
    ("Arm calibration drift", "Mechanical", "joint", "P2", 10,
     ["Hand misses targets by a few cm after restart; {joint} looks offset."],
     ["Recalibrated the encoder and saved the offset."]),
    ("Cable snag", "Mechanical", "joint", "P3", 8,
     ["Cable caught near the {joint} during {task}."],
     ["Re-routed and clipped the cable."]),
    ("Lift column stuck", "Mechanical", "lift", "P2", 5,
     ["Lift stops partway and won't reach full height during {task}."],
     ["Cleaned and re-lubricated the lift rail."]),
    ("Wheel or drive problem", "Mechanical", "base", "P2", 6,
     ["Base pulls to one side while driving to the {task} station."],
     ["Replaced a worn wheel tread and recalibrated odometry."]),
    ("Motor fault", "Hardware", "joint", "P2", 10,
     ["Motor fault on the {joint}; the arm went limp."],
     ["Swapped the joint's motor driver board."]),
    ("Wrist camera dropout", "Hardware", "wc", "P3", 8,
     ["Wrist camera feed went black during {task}."],
     ["Re-seated the wrist camera cable."]),
    ("Head camera dropout", "Hardware", "head", "P3", 6,
     ["Head camera froze in {light} lighting."],
     ["Updated the camera firmware."]),
    ("Network drop", "Network", "", "P2", 18,
     ["Teleop link dropped for about {n} seconds at {home}."],
     ["Moved the access point; signal now strong.", "Added a Wi-Fi extender in the dead zone."]),
    ("E-stop triggered", "Safety", "power", "P1", 6,
     ["E-stop triggered during {task}; robot needs a check before restart."],
     ["Checked the arms and base, found no damage, reset the e-stop."]),
]
SYM = {s[0]: s for s in SYMS}
FIX_HOURS = {"P1": (1, 4), "P2": (3, 20), "P3": (8, 48), "P4": (24, 96)}
STATUS_L = {"new": "To do", "assigned": "Assigned", "progress": "In progress", "resolved": "Resolved", "closed": "Closed"}


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def new_tickets(day: date, now: datetime, start_num: int, existing: dict) -> list[dict]:
    rng = random.Random(f"fleet-tickets|{day.isoformat()}")
    count = rng.choice([1, 2, 2, 3] if day.weekday() >= 5 else [2, 3, 3, 4, 5])
    tz = now.tzinfo
    start = datetime.combine(day, time(6, 0), tz)
    end = min(now, datetime.combine(day, time(23, 30), tz))
    out = []
    if end <= start + timedelta(minutes=30):
        return out
    times = sorted(start + (end - start) * rng.random() for _ in range(count))
    num = start_num
    for i, at in enumerate(times):
        tid = f"d{day.strftime('%Y%m%d')}-{i + 1}"
        robot = rng.choices(FLEET, weights=ROBOT_W)[0]
        name, cat, part, pri, _, descs, _ = rng.choices(SYMS, weights=[s[4] for s in SYMS])[0]
        if tid in existing:
            continue
        side = ""
        jn = ""
        if part == "joint":
            part = rng.choices([j[0] for j in JOINTS], weights=[j[2] for j in JOINTS])[0]
            jn = JOINT_NAME[part]
        if part in JOINT_NAME or part in ("gr", "wc"):
            side = rng.choice("RL")
        if pri == "P2" and rng.random() < 0.08:
            pri = "P1"
        elif pri == "P3" and rng.random() < 0.15:
            pri = "P4"
        task = rng.choice(list(TASKS))
        where = f"{SIDE[side]} · {jn}" if jn else (SIDE[side] if side else "")
        desc = rng.choice(descs).format(task=TASKS[task], obj=rng.choice(OBJECTS), light=rng.choice(LIGHT),
                                        joint=(where or "joint").lower().capitalize(), n=rng.randint(4, 40),
                                        home=HOME_OF[robot])
        who = rng.choice(OPERATORS)
        num += 1
        t = ms(at)
        out.append({"id": tid, "num": num, "auto": True, "type": "Bug", "symptom": name,
                    "title": name + (f" – {where}" if where else ""), "robot": robot, "site": HOME_OF[robot],
                    "cat": cat, "pri": pri, "part": part, "side": side, "labels": [task],
                    "desc": desc, "reporter": who, "owner": "", "status": "new",
                    "created": t, "updated": t, "resolvedAt": None,
                    "log": [{"t": t, "who": who, "text": "Created ticket"}]})
    return out


def progress(t: dict, now: datetime, run_day: date) -> bool:
    """Move one auto ticket along. Returns True if it changed."""
    if not t.get("auto") or t.get("status") == "closed":
        return False
    rng = random.Random(f"fleet-progress|{t['id']}|{run_day.isoformat()}")
    now_ms = ms(now)
    cursor = t.get("updated") or t["created"]
    changed = False
    H = 3_600_000
    for _ in range(4):
        st, pri = t["status"], t.get("pri", "P3")
        if st == "new":
            if rng.random() > 0.8:
                break
            lo, hi = (0.1, 0.5) if pri == "P1" else (0.5, 5)
            at = cursor + int(rng.uniform(lo, hi) * H)
            if at > now_ms:
                break
            owner = rng.choice(TECHS if t.get("cat") != "Network" else ["DevOps"])
            t["owner"] = owner
            t["log"].append({"t": at, "who": "Shift lead", "text": f"Assigned to {owner}"})
            nxt = "assigned"
            who = "Shift lead"
        elif st == "assigned":
            if rng.random() > 0.75:
                break
            at = cursor + int(rng.uniform(0.3 if pri == "P1" else 1, 1 if pri == "P1" else 8) * H)
            if at > now_ms:
                break
            nxt, who = "progress", t.get("owner") or "Field tech"
        elif st == "progress":
            lo, hi = FIX_HOURS.get(pri, (8, 48))
            at = cursor + int(rng.uniform(lo, hi) * H)
            if at > now_ms or rng.random() > 0.85:
                break
            who = t.get("owner") or "Field tech"
            fixes = SYM.get(t.get("symptom"), SYMS[0])[6]
            t["log"].append({"t": at, "who": who, "text": rng.choice(fixes), "c": True})
            t["resolvedAt"] = at
            nxt = "resolved"
        elif st == "resolved":
            at = cursor + int(rng.uniform(36, 72) * H)
            if at > now_ms or rng.random() > 0.8:
                break
            nxt, who = "closed", "Shift lead"
        else:
            break
        t["log"].append({"t": at, "who": who, "text": f"Status: {STATUS_L[st]} → {STATUS_L[nxt]}"})
        t["status"] = nxt
        t["updated"] = at
        cursor = at
        changed = True
    return changed


SHOP_CATS = {"Mechanical", "Hardware", "Safety"}


def shop_worthy(t: dict) -> bool:
    """An urgent physical problem someone is working on: the robot is pulled off its home and into the shop."""
    return (t.get("status") in ("assigned", "progress") and t.get("cat") in SHOP_CATS
            and t.get("pri") in ("P1", "P2"))


def update_robots(robots: dict, state: dict, now: datetime, day: date, start: datetime) -> set[str]:
    """Fleet health: working / shop / ready (fixed, waiting to deploy) / idle. Returns robots that changed."""
    changed = set()
    now_ms = ms(now)
    H = 3_600_000
    for r in FLEET:
        rob = robots.setdefault(r, {"name": r, "home": HOME_OF[r], "status": "working", "since": ms(start), "log": []})
        if rob.get("manualAt") and rob["manualAt"] > now_ms - 24 * H:
            continue  # someone set this robot's status by hand today: leave it alone
        rng = random.Random(f"fleet-robot|{r}|{day.isoformat()}")
        mine = [t for t in state.values() if t.get("robot") == r and (t.get("created") or 0) <= now_ms]
        shop = [t for t in mine if shop_worthy(t)]
        key = lambda t: f"FLEET-{t.get('num')}"

        def move(status: str, at: int, text: str) -> None:
            at = min(max(at, rob["since"]), now_ms)
            rob["status"], rob["since"] = status, at
            rob["log"] = (rob.get("log") or [])[-29:] + [{"t": at, "who": "Fleet bot", "text": text}]
            changed.add(r)

        st = rob["status"]
        if shop and st != "shop":
            t = min(shop, key=lambda x: x.get("updated") or x["created"])
            move("shop", t.get("updated") or t["created"], f"Sent to shop: {key(t)} {t.get('title', '')}")
        elif not shop and st == "shop":
            done = [t.get("resolvedAt") or 0 for t in mine]
            move("ready", max(done) if max(done or [0]) else now_ms, "Fixed and tested, ready to deploy")
        elif st == "ready":
            at = rob["since"] + int(rng.uniform(6, 30) * H)
            if at <= now_ms:
                move("working", at, f"Deployed to {rob.get('home') or HOME_OF[r]}")
        elif st in ("working", "idle"):
            want = "idle" if rng.random() < 0.1 else "working"
            at = ms(datetime.combine(day, time(7, 0), now.tzinfo)) + int(rng.uniform(0, 3) * H)
            if want != st and at <= now_ms:
                move(want, at, "No tasks scheduled at the home today" if want == "idle" else "Back on tasks")
    return changed


def load(path: str) -> dict:
    raw = open(path, encoding="utf-8").read().strip()
    items = []
    if raw.startswith("["):
        items = json.loads(raw)
    else:
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    items.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    out = {}
    for it in items:
        if isinstance(it, dict) and "id" in it and isinstance(it.get("data"), dict):
            out[it["id"]] = {"data": it["data"], "version": it.get("version")}
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("current", help="db_list dump of the tickets collection (JSON lines or array)")
    ap.add_argument("robots", nargs="?", help="db_list dump of the robots collection (optional)")
    ap.add_argument("--backfill", type=int, default=0, help="also simulate this many past days")
    a = ap.parse_args()

    robots_in = load(a.robots) if a.robots else {}
    robots = {k: json.loads(json.dumps(v["data"])) for k, v in robots_in.items()}
    rchanged: set[str] = set()
    existing = load(a.current)
    state = {k: json.loads(json.dumps(v["data"])) for k, v in existing.items()}
    for k, t in state.items():
        t["id"] = k
    changed: set[str] = set()
    now = datetime.now().astimezone()
    today = now.date()
    for back in range(a.backfill, -1, -1):
        day = today - timedelta(days=back)
        day_now = now if back == 0 else datetime.combine(day, time(23, 30), now.tzinfo)
        for t in list(state.values()):
            if progress(t, day_now, day):
                changed.add(t["id"])
        top = max([int(t.get("num") or 0) for t in state.values()] or [0])
        for t in new_tickets(day, day_now, top, state):
            state[t["id"]] = t
            changed.add(t["id"])
            progress(t, day_now, day)
        start = datetime.combine(today - timedelta(days=a.backfill), time(0, 0), now.tzinfo)
        rchanged |= update_robots(robots, state, day_now, day, start)

    rchanged |= {r for r in robots if r not in robots_in}  # first run: write every robot once
    ops = []
    for r in sorted(rchanged):
        op = {"op": "set", "path": f"robots/{r}", "data": robots[r]}
        if r in robots_in and robots_in[r]["version"]:
            op["ifVersion"] = robots_in[r]["version"]
        ops.append(op)
    for tid in sorted(changed, key=lambda k: state[k]["num"]):
        data = {k: v for k, v in state[tid].items() if k != "id"}
        op = {"op": "set", "path": f"tickets/{tid}", "data": data}
        if tid in existing and existing[tid]["version"]:
            op["ifVersion"] = existing[tid]["version"]
        ops.append(op)
    json.dump(ops, sys.stdout, ensure_ascii=False)
    new = sum(1 for k in changed if k not in existing)
    print(f"\n{new} new tickets, {len(changed) - new} tickets updated, {len(rchanged)} robots updated, "
          f"{len(ops)} ops", file=sys.stderr)


if __name__ == "__main__":
    main()
