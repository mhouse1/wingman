"""ADR 230: the fast pull-out check's alarms against the live trigger's, before the crashes.

Reads the logs written with the fast check on (a ``FASTPULLOUT: on`` line) and scores both checks
over the same stretch of each log, from that line to the log's end:

- an alarm is the live trigger's ``BT: PULL-OUT WOULD NOT CLEAR`` line or the fast check's
  ``FASTPULLOUT: would fire`` line;
- a crash is a death whose DEATH CARD found no kill card, at the ``RespawnLatency`` OCR edge minus
  its ``no_digits_for`` (the rule of scripts/airspace-record.py);
- a crash is warned L seconds ahead when an alarm came between ``--lookback-s`` and L seconds before
  it; its lead is the time from the first such alarm;
- an alarm's precision counts it when a crash follows it within ``--after-s``.

Then it answers ADR 230's step-3 question: re-scored from the ``FASTPULLOUT: est`` lines at other
floors and reaction allowances, does any setting warn as many crashes 2 s ahead as the live
trigger, and at how many alarms?

Usage:
    uv run --active python scripts/fast-pullout-lead.py [LOG ...] [--lookback-s 10] [--after-s 10]
        [--no-sweep]

With no LOG, every ``logs/*.log`` and ``wingman.log``.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import glob
import os
import re
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from wingman.fast_pullout import CLAMPED_PATH_DEG, MAX_GAP_S  # noqa: E402
from wingman.pullout import lowest_point_m  # noqa: E402

BATTLE = {"GAME_BATTLE", "GAME_BATTLE_MANUAL", "GAME_BATTLE_EJECT"}
LEADS = (0.0, 1.0, 2.0, 4.0)
FLOORS = (500.0, 600.0, 700.0, 800.0)
REACTIONS = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0)
CARD_WINDOW_S = 30.0           # a DEATH CARD closes the latest death edge this recent

_RE_STATE = re.compile(r"Game state: (\w+) → (\w+)")
_RE_EDGE = re.compile(r"no_digits_for=(\d+(?:\.\d+)?)s")
_RE_EST = re.compile(r"FASTPULLOUT: est alt=(-?\d+) spd=(\d+) path=([-+]?\d+(?:\.\d+)?) "
                     r"vz=[-+]?\d+(?:\.\d+)? lowest=-?\d+ reads=\d+ span=\d+(?:\.\d+)? "
                     r"age=(\d+(?:\.\d+)?)")
_RE_ON = re.compile(r"FASTPULLOUT: on .* floor (-?\d+)m, reaction (\d+(?:\.\d+)?)s")


def _epoch(line: str) -> float:
    return dt.datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp() + int(line[20:23]) / 1e3


def _is_line(line: str) -> bool:
    return len(line) > 24 and line[4] == "-" and line[:4].isdigit() and line[19] == ","


class LogEvents:
    """What one log says from its FASTPULLOUT: on line."""

    def __init__(self, path: str):
        self.path = path
        self.on_t: "float | None" = None
        self.floor_m = 600.0
        self.reaction_s = 0.75
        self.live: list = []          # alarm times
        self.fast: list = []
        self.ests: list = []          # (t, altitude, speed, path, age)
        self.deaths: list = []        # [t_death, t_edge, crash or None]
        self.cards: list = []         # (t, crash)
        self.rounds = 0
        self.battle_s = 0.0


def parse_log(path: str) -> LogEvents:
    ev = LogEvents(path)
    battle_since = None
    last_line = None
    with open(path, errors="replace") as fh:
        for line in fh:
            if not _is_line(line):
                continue
            if ev.on_t is None:
                if "FASTPULLOUT: on" in line:
                    ev.on_t = _epoch(line)
                    m = _RE_ON.search(line)
                    if m:
                        ev.floor_m, ev.reaction_s = float(m.group(1)), float(m.group(2))
                continue
            if "FASTPULLOUT: " in line:
                if "FASTPULLOUT: would fire" in line:
                    ev.fast.append(_epoch(line))
                elif "FASTPULLOUT: est " in line:
                    m = _RE_EST.search(line)
                    if m:
                        ev.ests.append((_epoch(line), float(m.group(1)), float(m.group(2)),
                                        float(m.group(3)), float(m.group(4))))
            elif "PULL-OUT WOULD NOT CLEAR" in line:
                ev.live.append(_epoch(line))
            elif "Game state: " in line:
                m = _RE_STATE.search(line)
                if m:
                    t = _epoch(line)
                    if m.group(2) == "GAME_END_B":
                        ev.rounds += 1
                    if m.group(2) in BATTLE and battle_since is None:
                        battle_since = t
                    elif m.group(2) not in BATTLE and battle_since is not None:
                        ev.battle_s += t - battle_since
                        battle_since = None
            elif "RespawnLatency: OCR edge" in line:
                t = _epoch(line)
                m = _RE_EDGE.search(line)
                ev.deaths.append([t - (float(m.group(1)) if m else 0.0), t, None])
            elif "DEATH CARD:" in line and "DEATH CARDS" not in line:
                ev.cards.append((_epoch(line), "no kill card" in line))
            last_line = line
    if battle_since is not None and last_line is not None:
        ev.battle_s += _epoch(last_line) - battle_since
    edges = [d[1] for d in ev.deaths]
    for tc, crash in ev.cards:
        k = bisect.bisect_right(edges, tc) - 1
        if k >= 0 and tc - edges[k] <= CARD_WINDOW_S and ev.deaths[k][2] is None:
            ev.deaths[k][2] = crash
    return ev


def crashes(ev: LogEvents) -> list:
    return sorted(d[0] for d in ev.deaths if d[2])


def score(alarms: list, crash_times: list, *, lookback_s: float, after_s: float) -> dict:
    """Alarms and crashes of one stretch: counts, warned-ahead per lead, leads, precision."""
    alarms = sorted(alarms)
    warned = dict.fromkeys(LEADS, 0)
    leads = []
    for c in crash_times:
        lo, hi = bisect.bisect_left(alarms, c - lookback_s), bisect.bisect_left(alarms, c)
        before = alarms[lo:hi]
        if before:
            leads.append(c - before[0])
        for lead in LEADS:
            if any(a <= c - lead for a in before):
                warned[lead] += 1
    hits = 0
    for a in alarms:
        k = bisect.bisect_right(crash_times, a)
        hits += k < len(crash_times) and crash_times[k] - a <= after_s
    return {"alarms": len(alarms), "crashes": len(crash_times), "warned": warned,
            "leads": leads, "hits": hits}


def first_leads(alarms: list, crash_times: list, lookback_s: float) -> list:
    """Per crash, the lead of the first alarm within the lookback, or None."""
    alarms = sorted(alarms)
    out = []
    for c in crash_times:
        lo, hi = bisect.bisect_left(alarms, c - lookback_s), bisect.bisect_left(alarms, c)
        out.append(c - alarms[lo] if hi > lo else None)
    return out


def sweep_alarms(ests: list, floor_m: float, reaction_s: float) -> list:
    """The alarms a fast check at this floor and reaction would raise, from the est lines. An
    estimate line missing for longer than the monitor's gap ends an episode."""
    out, firing, last = [], False, None
    for t, alt, spd, path, age in ests:
        if last is None or t - last > MAX_GAP_S:
            firing = False
        last = t
        if abs(path) >= CLAMPED_PATH_DEG:
            continue
        low = lowest_point_m(alt, spd, path, reaction_s + age)
        if low < floor_m and not firing:
            out.append(t)
        firing = low < floor_m
    return out


def _add(total: dict, part: dict) -> None:
    for k, v in part.items():
        if isinstance(v, dict):
            for kk, vv in v.items():
                total[k][kk] = total[k].get(kk, 0) + vv
        elif isinstance(v, list):
            total[k].extend(v)
        else:
            total[k] += v


def _empty() -> dict:
    return {"alarms": 0, "crashes": 0, "warned": dict.fromkeys(LEADS, 0), "leads": [], "hits": 0}


def _row(label: str, s: dict, rounds: int, hours: float) -> str:
    n = max(1, s["crashes"])
    warned = "  ".join(f"{100.0 * s['warned'][lead] / n:4.0f}%" for lead in LEADS)
    lead = f"{statistics.median(s['leads']):5.1f} s" if s["leads"] else "    -"
    prec = 100.0 * s["hits"] / s["alarms"] if s["alarms"] else 0.0
    return (f"{label:<34} {s['alarms']:6d} {s['alarms'] / max(1, rounds):8.2f} "
            f"{s['alarms'] / hours if hours else 0.0:8.1f} {prec:9.0f}%  {warned}  {lead}")


def report(events: list, *, lookback_s: float, after_s: float, sweep: bool) -> str:
    rounds = sum(e.rounds for e in events)
    hours = sum(e.battle_s for e in events) / 3600.0
    live, fast, diffs = _empty(), _empty(), []
    for e in events:
        cr = crashes(e)
        _add(live, score(e.live, cr, lookback_s=lookback_s, after_s=after_s))
        _add(fast, score(e.fast, cr, lookback_s=lookback_s, after_s=after_s))
        diffs += [f - li for f, li in zip(first_leads(e.fast, cr, lookback_s),
                                          first_leads(e.live, cr, lookback_s), strict=True)
                  if f is not None and li is not None]
    floor, reaction = events[0].floor_m, events[0].reaction_s
    head = (f"{'check':<34} {'alarms':>6} {'a round':>8} {'an hour':>8} {'precision':>10}  "
            + "  ".join(f"{int(lead)} s".rjust(5) for lead in LEADS) + "  median lead")
    out = [f"Fast pull-out check against the live trigger (ADR 230): {len(events)} log(s), "
           f"{hours:.1f} h in battle, {rounds} rounds, {live['crashes']} crashes (no kill card); "
           f"warned = an alarm 0, 1, 2 or 4 s or more ahead, within {lookback_s:.0f} s; precision = "
           f"a crash within {after_s:.0f} s", "", head,
           _row("live trigger (shipped)", live, rounds, hours),
           _row(f"fast check (floor {floor:.0f}, {reaction:.2f} s)", fast, rounds, hours)]
    if diffs:
        first = sum(d > 0 for d in diffs)
        out += ["", f"Crashes both warned: {len(diffs)}; the fast check first in {first}, "
                    f"a median {statistics.median(diffs):+.1f} s against the live trigger."]
    if sweep:
        out += _sweep_lines(events, live, rounds, hours, lookback_s, after_s)
    return "\n".join(out)


def _sweep_lines(events, live, rounds, hours, lookback_s, after_s) -> list:
    out = ["", "Re-scored from the estimate lines (floor, reaction allowance):"]
    best = None
    for floor in FLOORS:
        for reaction in REACTIONS:
            s = _empty()
            for e in events:
                _add(s, score(sweep_alarms(e.ests, floor, reaction), crashes(e),
                              lookback_s=lookback_s, after_s=after_s))
            out.append(_row(f"  floor {floor:.0f}, {reaction:.2f} s", s, rounds, hours))
            if s["warned"][2.0] >= live["warned"][2.0] and (best is None or s["alarms"] < best[2]):
                best = (floor, reaction, s["alarms"])
    if best is None:
        out.append("No setting warns as many crashes 2 s ahead as the live trigger.")
    else:
        change = 100.0 * (best[2] - live["alarms"]) / max(1, live["alarms"])
        out.append(f"Fewest alarms at the live trigger's 2 s coverage: floor {best[0]:.0f}, "
                   f"{best[1]:.2f} s, {best[2]} alarms against {live['alarms']} ({change:+.0f}%).")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("logs", nargs="*")
    ap.add_argument("--lookback-s", type=float, default=10.0)
    ap.add_argument("--after-s", type=float, default=10.0)
    ap.add_argument("--no-sweep", action="store_true")
    args = ap.parse_args(argv)
    paths = args.logs or sorted(glob.glob("logs/*.log")) + (
        ["wingman.log"] if os.path.exists("wingman.log") else [])
    events = [e for e in (parse_log(p) for p in paths) if e.on_t is not None]
    if not events:
        print(f"No log with the fast check on, of {len(paths)} read (ADR 230).")
        return 1
    print(report(events, lookback_s=args.lookback_s, after_s=args.after_s,
                 sweep=not args.no_sweep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
