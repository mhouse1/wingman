#!/usr/bin/env python3
"""Turn one logged round into the data the project page replays.

    site-replay.py --log logs/wingman_YYYYMMDD_HHMMSS.log --start "YYYY-MM-DD HH:MM:SS" --out site/data

Writes two files:

    run.json   one round: the flight track, every reading, key, decision and log line shown
    air.bin    where Wingman's jets have flown on that map: x, z, altitude in metres, int16

The page is public, so the script copies by allow-list. A log line reaches run.json only
when LOG_LINES names it, and no field that came from the game's own files is kept (the
`ground=` height, for one). Kill and death cards are never copied: they hold other
players' names.

What is measured and what is worked out:

* Position (a fix every 1.5 s), altitude, speed, ammunition, target positions, keys and
  decisions are the log's own.
* The track between fixes is a local quadratic fit through them. It ends at the last
  reading of the HUD, a few seconds before the log's own end of the round.
* Bank is not logged. It is worked out from the turn.
* A target's place in the air is worked out from its marker's place on the screen, the
  range read beside it and the camera's focal length (wingman/point_run.py, FOCAL_PX).

Standard library, NumPy and PyYAML only.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import yaml

REPO = Path(__file__).resolve().parent.parent
STEP_S = 0.25               # spacing of the track in run.json
AIR_POINTS = 42000          # points kept in air.bin
AIR_SEED = 7
MAX_ALT_M = 9000            # above this a stored altitude is a misread
MAX_RADIUS_M = 7600         # beyond this a stored fix is off the map
G = 9.81
SCREEN = (1920, 1200)       # the picture the target positions are measured on
FOCAL_PX = 1150.0           # wingman/point_run.py, for that picture

BATTLE_CROPS = ("incoming", "HEALTH", "AMMO_FLARES", "AMMO_MISSILE", "ALTITUDE_SPEED",
                "SPECIAL_WEAPON", "GUN_HEAT", "WEAPON_NAME", "MINIMAP", "FUEL_100",
                "TERRAIN_FORWARD", "respawn", "click_to")

# The page's log pane shows these lines and no others.
LOG_LINES = [re.compile(p) for p in (
    r"HUD confirmed in GAME_STARTING", r"jet .+ flies mission", r"START CLIMB: skip arm",
    r"SEARCH CLIMB", r"Cruise afterburner released — fuel", r"CRUISE — afterburner held",
    r"STALL PREVENTION", r"stall prevention — speed recovered", r"selected weapon empty",
    r"Weapon selected:", r"SPEEDCAP: \d+ KPH", r"CLOSEBRAKE: airbrake on",
    r"CLIMB — holding nose up", r"yielding pitch and roll to the dive recovery",
    r"BT: PULL-OUT WOULD NOT CLEAR", r"crash no longer predicted", r"dive recovery over",
    r"RESUPPLY: (?:urgency|rearm climb-out|count|confirmed)", r"OBJECTIVE: flew through",
    r"flares held", r"FLARE ROLL — holding", r"flare roll released", r"TERRAIN WARNINGS AGREE:",
    r"PURSUIT HOLD: crash recovery", r"too fast to pull out of",
)]

RE_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) \[(\w+)\] (.*)$")
RE_ANSI = re.compile(r"\x1b\[[0-9;]*m")
RE_FIX = re.compile(r"TERRAIN: map=(.+?) fix=(?:(-?\d+),(-?\d+)|none\(([\w-]+)\))")
RE_PADLOCK = re.compile(r"PADLOCK: \w+ \| Altitude: (-?\d+|None) \| Speed: (\d+|None)")
RE_DIGITS = re.compile(r"HUDDIGITS: glyph spd=(\w+) alt=(-?\w+)")
RE_PULL = re.compile(r"FASTPULLOUT: est alt=(-?\d+) spd=(\d+) path=([+-][\d.]+) vz=[+-][\d.]+ lowest=(-?\d+)")
RE_TARGET = re.compile(r"TARGETPROJ: at=\(-?\d+,-?\d+\) marker=\((-?\d+),(-?\d+)\) \S+ km=([\d.]+|-)")
RE_RING = re.compile(r"RESUPPLY: spent=(\d+) .*?marker=\((-?\d+),(-?\d+)\)")
RE_GOAL = re.compile(r"PURSUITGOAL: roll=(\w+)")
RE_HOLD = re.compile(r"HOLD\[(pitch|roll|gun)\]: (\S+) -> (\S+)")
RE_WEAPON = re.compile(r"BT\[active\]: selected=.* wpn=(.+)$")
RE_POPUP = re.compile(r"SCOREPOP: \+(\d+) DESTROYED")

# HOLD[...] value -> the key it presses (wingman/keybindings.py)
HOLD_KEYS = {"up": "i", "down": "k", "left": "j", "right": "l", "fire": "a"}


def read_window(path: Path, start: datetime, seconds: float):
    """(t, level, message) for each log line in the window, t in seconds from start."""
    lo = start.strftime("%Y-%m-%d %H:%M:%S")
    hi = (start + timedelta(seconds=seconds + 2)).strftime("%Y-%m-%d %H:%M:%S")
    out = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = RE_ANSI.sub("", raw)
            if not lo <= line[:19] <= hi:
                continue
            m = RE_LINE.match(line.rstrip("\n"))
            if not m:
                continue
            at = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S") + timedelta(milliseconds=int(m[2]))
            t = (at - start).total_seconds()
            if 0 <= t <= seconds:
                out.append((round(t, 3), m[3], m[4]))
    return out


def smooth(t, v, at, width, min_near=5):
    """Local quadratic fit of the samples (t, v), read off at the times `at`."""
    t, v, at = (np.asarray(a, float) for a in (t, v, at))
    out = np.empty_like(at)
    for i, x in enumerate(at):
        d = np.abs(t - x)
        h = max(width, np.partition(d, min(min_near, len(d) - 1))[min(min_near, len(d) - 1)] / 1.6)
        w = np.exp(-0.5 * (d / h) ** 2)
        keep = w > 1e-3
        a = np.vander(t[keep] - x, 3)
        sw = np.sqrt(w[keep])
        out[i] = np.linalg.lstsq(a * sw[:, None], v[keep] * sw, rcond=None)[0][2]
    return out


def drop_outliers(t, v, width, limit):
    """Samples within `limit` of the median of their neighbours."""
    t, v = np.asarray(t, float), np.asarray(v, float)
    keep = [abs(v[i] - np.median(v[np.abs(t - t[i]) <= width])) <= limit for i in range(len(t))]
    return t[keep], v[keep]


def spans(events, end):
    """[(t, state)] -> [[state, t0, t1]] with the empty states left out."""
    out = []
    for (t, state), nxt in zip(events, events[1:] + [(end, None)], strict=True):
        if state is not None and nxt[0] > t:
            if out and out[-1][0] == state and t - out[-1][2] < 0.02:
                out[-1][2] = round(nxt[0], 2)
            else:
                out.append([state, round(t, 2), round(nxt[0], 2)])
    return out


def last_reading(rows):
    """When the HUD was last read: the end of the flight."""
    return max(t for t, _, msg in rows if (m := RE_FIX.match(msg)) and m[2]
               or (m := RE_PADLOCK.match(msg)) and m[1] != "None")


def key_spans(rows, end):
    """Each key's holds, as [key, t0, t1], from the lines that report them."""
    keys, axis = [], {"pitch": [(0.0, None)], "roll": [(0.0, None)], "gun": [(0.0, None)]}
    burner, brake, roll, climb = [(0.0, None)], [(0.0, None)], [(0.0, None)], []
    for t, _, msg in rows:
        m = RE_HOLD.match(msg)
        if m:
            axis[m[1]].append((t, HOLD_KEYS.get(m[3].split("/")[0])))
        elif "using keyboard library for '" in msg:
            keys.append([msg.split("'")[1], t, round(t + 0.12, 2)])
        elif "CRUISE — afterburner held" in msg or "STALL PREVENTION" in msg or \
                "INCOMING — afterburner held" in msg or "afterburner re-engaged" in msg:
            burner.append((t, "e"))
        elif re.search(r"Cruise afterburner released|afterburner released$|'e' released|"
                       r"Afterburner evade released|afterburner off$|afterburner suppressed", msg):
            burner.append((t, None))
        elif re.search(r"KPH cap .*airbrake for|CLOSEBRAKE: airbrake on|airbrake on, afterburner off|"
                       r"airbrake held, afterburner", msg):
            brake.append((t, "d"))
        elif re.search(r"airbrake released|CLOSEBRAKE: airbrake released", msg):
            brake.append((t, None))
        elif "FLARE ROLL — holding" in msg:
            roll.append((t, ";"))
        elif "flare roll released" in msg:
            roll.append((t, None))
        elif "climb pitch pulse (up" in msg:
            climb.append(["i", t, round(t + 1.2, 2)])
    for ev in (*axis.values(), burner, brake, roll):
        keys += spans(sorted(ev, key=lambda e: e[0]), end)
    return sorted(([k, round(a, 2), round(b, 2)] for k, a, b in keys + climb), key=lambda k: k[1])


def flight_track(rows, end):
    """The track every STEP_S: x, z, altitude in metres, bank in degrees."""
    fixes, lost, alt_t, alt_v = [], [], [], []
    skip_until = -1.0
    for t, _, msg in rows:
        if "plausibility filter rejected" in msg:
            skip_until = t + 0.2
        m = RE_FIX.match(msg)
        if m:
            if m[2]:
                fixes.append((t, int(m[2]), int(m[3])))
            else:
                lost.append(t)
        m = RE_PADLOCK.match(msg) or RE_DIGITS.match(msg)
        alt = None
        if m and t > skip_until:
            alt = m[1] if msg.startswith("PADLOCK") else m[2]
        p = RE_PULL.match(msg)
        if p:
            alt = p[1]
        if alt not in (None, "None"):
            alt_t.append(t)
            alt_v.append(int(alt))
    ft, fx, fz = (np.array(c, float) for c in zip(*fixes, strict=True))
    at, av = drop_outliers(alt_t, alt_v, 1.6, 420)
    grid = np.arange(0, end + STEP_S / 2, STEP_S)
    x, z = smooth(ft, fx, grid, 0.95, 3), smooth(ft, fz, grid, 0.95, 3)
    y = np.maximum(smooth(at, av, grid, 0.55, 5), 20)

    vx, vy, vz = (np.gradient(c, STEP_S) for c in (x, y, z))
    level = np.hypot(vx, vz)
    course = np.unwrap(np.arctan2(vx, vz))
    turn = np.gradient(np.convolve(np.pad(course, 4, "edge"), np.ones(9) / 9, "valid"), STEP_S)
    bank = np.degrees(np.arctan(np.hypot(level, vy) * turn / G * np.clip(level / 60, 0, 1)))
    bank = np.convolve(np.pad(np.clip(bank, -78, 78), 3, "edge"), np.ones(7) / 7, "valid")
    return {"dt": STEP_S, "x": ints(x), "z": ints(z), "alt": ints(y), "bank": ints(bank),
            "fixes": [[round(t, 2), int(a), int(b)] for t, a, b in fixes],
            "lost": [round(t, 2) for t in lost]}


def ints(a):
    return [int(round(float(v))) for v in a]


def steps(pairs):
    """Readings with the repeats dropped: [[t, value]] where the value changed."""
    out = []
    for t, v in pairs:
        if not out or out[-1][1] != v:
            out.append([round(t, 2), v])
    return out


def at_time(track, t):
    """Position in metres and velocity in m/s on the track at time t."""
    i = min(max(t / STEP_S, 0), len(track["x"]) - 1.001)
    n = int(i)
    here, there = (np.array([track[c][n + d] for c in ("x", "alt", "z")], float) for d in (0, 1))
    a, b = max(n - 1, 0), min(n + 2, len(track["x"]) - 1)
    ends = [np.array([track[c][j] for c in ("x", "alt", "z")], float) for j in (a, b)]
    return here + (there - here) * (i - n), (ends[1] - ends[0]) / ((b - a) * STEP_S)


def place(track, t, px, py, km):
    """Where a target was: [x, z, altitude], from its marker and the range read beside it."""
    here, v = at_time(track, t)
    course = math.atan2(v[0], v[2]) + math.atan((px - SCREEN[0] / 2) / FOCAL_PX)
    rise = math.atan2(v[1], math.hypot(v[0], v[2])) + math.atan((SCREEN[1] / 2 - py) / FOCAL_PX)
    far = km * 1000
    return ints([here[0] + far * math.cos(rise) * math.sin(course),
                 here[2] + far * math.cos(rise) * math.cos(course),
                 max(here[1] + far * math.sin(rise), 0)])


def clean(msg):
    """A log line without its leading symbol, its module name and the map's own heights."""
    msg = re.sub(r",? \d+ m over the ground \([^)]*\)", "", msg)
    msg = re.sub(r"^[^\w\[]+", "", msg)
    msg = re.sub(r"^(?:Controller|Analyzer|BT): ", "", msg)
    return re.sub(r"\s+", " ", msg).strip()


def readings(rows):
    alt, spd, fuel, missiles, pull, weapon = [], [], [], [], [], []
    skip_until = -1.0
    for t, _, msg in rows:
        if "plausibility filter rejected" in msg:
            skip_until = t + 0.2
        m = RE_PADLOCK.match(msg)
        if m and t > skip_until:
            if m[1] != "None":
                alt.append((t, int(m[1])))
            if m[2] != "None":
                spd.append((t, int(m[2])))
        m = re.match(r"Afterburner fuel: (\d+)%", msg)
        if m:
            fuel.append((t, int(m[1])))
        m = re.match(r"Ammo missiles: (\d+)", msg)
        if m:
            missiles.append((t, int(m[1])))
        m = RE_WEAPON.match(msg)
        if m and m[1] != "-":
            weapon.append((t, m[1]))
        m = RE_PULL.match(msg)
        if m:
            pull.append([round(t, 2), int(m[1]), int(m[4]), round(float(m[3]))])
    return {"alt": steps(alt), "spd": steps(spd), "fuel": steps(fuel),
            "missiles": steps(missiles), "weapon": steps(weapon), "pull": pull}


def decisions(rows, end, track):
    goals, targets, ring, popups, locks, log = [(0.0, "watch")], [], [], [], [], []
    recovery, passes = [], []
    for t, level, msg in rows:
        m = RE_GOAL.match(msg)
        if m:
            goals.append((t, m[1]))
        m = RE_TARGET.match(msg)
        if m:
            px, py, km = int(m[1]), int(m[2]), 0 if m[3] == "-" else float(m[3])
            targets.append([round(t, 2), px, py, km, *(place(track, t, px, py, km) if km else ())])
        m = RE_RING.match(msg)
        if m and (not ring or t - ring[-1][0] > 0.2):
            ring.append([round(t, 2), int(m[2]), int(m[3])])
        if "RESUPPLY: rearm climb-out" in msg:
            here, _ = at_time(track, t - 0.6)
            passes.append([round(t, 2), *ints([here[0], here[2], here[1]])])
        m = RE_POPUP.match(msg)
        if m:
            popups.append([round(t, 2), int(m[1])])
        if "flares held" in msg:
            locks.append(round(t, 2))
        if "CLIMB — holding nose up" in msg:
            recovery.append([round(t, 2), end])
        elif "crash no longer predicted" in msg and recovery:
            recovery[-1][1] = round(t, 2)
        if any(p.search(msg) for p in LOG_LINES):
            log.append([round(t, 2), level[0], clean(msg)])
    return {"goals": spans(goals, end), "targets": targets, "ring": ring, "popups": popups,
            "locks": locks, "recovery": recovery, "passes": passes, "log": log}


def flown_air(folder: Path, key: str, before: "datetime | None"):
    """Every fix Wingman flew itself on this map, thinned to AIR_POINTS, where its flights ended in
    a crash, and what it all came from.

    The folder grows with each session, so `before` keeps the count repeatable."""
    parts, logs, crashes = [], 0, []
    until = before.timestamp() if before else math.inf
    for f in sorted(folder.glob("*.npz")):
        with np.load(f, allow_pickle=True) as d:
            if key.replace("samples", "crashes") in d.files:
                crashes += [c for c in d[key.replace("samples", "crashes")] if c[0] < until]
            if key not in d.files or not len(d[key]):
                continue
            s = d[key]
        s = s[(s[:, 0] < until) & (s[:, 5] == 0) & (s[:, 3] <= MAX_ALT_M) & (np.hypot(s[:, 1], s[:, 2]) <= MAX_RADIUS_M)]
        if len(s):
            parts.append(s)
            logs += 1
    s = np.concatenate(parts)
    day = [datetime.fromtimestamp(v).strftime("%Y-%m-%d") for v in (s[:, 0].min(), s[:, 0].max())]
    pick = np.random.default_rng(AIR_SEED).choice(len(s), min(AIR_POINTS, len(s)), replace=False)
    pts = s[np.sort(pick)][:, 1:4].round().astype("<i2")
    return pts, {"fixes": int(len(s)), "logs": logs, "from": day[0], "to": day[1], "shown": int(len(pts)),
                 "crashes": [ints(c[1:3]) for c in crashes if np.hypot(c[1], c[2]) <= MAX_RADIUS_M]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--start", required=True, help='the "HUD confirmed" line, "YYYY-MM-DD HH:MM:SS.mmm"')
    ap.add_argument("--seconds", type=float, required=True, help="length of the round in the log")
    ap.add_argument("--round", type=json.loads, default={}, help="JSON merged into the round's facts")
    ap.add_argument("--air", type=Path, default=REPO / "test_screenshots/terrain/airspace-samples")
    ap.add_argument("--air-key", default="samples:seastacks")
    ap.add_argument("--air-before", type=datetime.fromisoformat, help="leave out fixes from this day on")
    ap.add_argument("--config", type=Path, default=REPO / "wingman/config.yaml")
    ap.add_argument("--out", type=Path, default=REPO / "site/data")
    args = ap.parse_args()

    start = datetime.fromisoformat(args.start)
    rows = read_window(args.log, start, args.seconds)
    if not rows:
        raise SystemExit(f"no log lines in the window in {args.log}")
    end = round(last_reading(rows), 2)
    rows = [r for r in rows if r[0] <= end]
    track = flight_track(rows, end)
    crops = yaml.safe_load(args.config.read_text(encoding="utf-8"))["crops"]
    pts, air = flown_air(args.air, args.air_key, args.air_before)
    run = {
        "round": {"date": start.strftime("%Y-%m-%d"), "seconds": end,
                  "ticks": len(track["fixes"]) + len(track["lost"]), "fixes": len(track["fixes"]),
                  **args.round},
        "track": track, "read": readings(rows), **decisions(rows, end, track),
        "keys": key_spans(rows, end),
        "crops": {k: [c for p in crops[k]["coords"] for c in p] for k in BATTLE_CROPS},
        "air": air,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "run.json").write_text(
        json.dumps(run, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    (args.out / "air.bin").write_bytes(pts.tobytes())
    speed = math.hypot(track["x"][8] - track["x"][0], track["z"][8] - track["z"][0]) / (8 * STEP_S)
    print(f"{len(rows)} lines, {len(track['fixes'])}/{run['round']['ticks']} fixes, "
          f"{len(run['targets'])} target readings, {len(run['keys'])} key holds, "
          f"{len(run['log'])} log lines, first speed {speed:.0f} m/s; {air['fixes']} fixes from "
          f"{air['logs']} logs, {air['from']} to {air['to']}, {len(air['crashes'])} crashes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
