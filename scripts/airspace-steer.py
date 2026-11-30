"""ADR 205, offline: does the map-point steering point where the aircraft actually went?

For each confirmed re-arm, the target is the re-arm point as the record takes it
(airspace-record.py): the last fix 3 to 6 s before `RESUPPLY: confirmed ammo`. Over the
LOOK_BACK_S before that, on each fix (Design 020) with a compass heading (`hdg=`) at least
MIN_RANGE_M from the point, `wingman.map_steer` gives its command toward the point, and the
aircraft's own turn over the next TURN_S is the compass change.

The aircraft did reach the point, so a right command has to be followed by a right turn. A wrong
bearing convention or a mirrored heading would make them disagree. This checks the steering's
geometry against real flight, not its gains: wingman did not fly on it.

The nearest ring site is not a target that works for this check. On 2026-11-28 the turns agreed
with a command toward it only 56% of the time (528 commands), because a run does not home on its
nearest site until its last seconds ("Phase 5b results" in Design 017).

Usage:
    uv run --active python scripts/airspace-steer.py [LOG ...]

With no LOG, the logs airspace-shadow.py reads by default.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import importlib.util
import math
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, ".."))

_spec = importlib.util.spec_from_file_location("airspace_shadow", os.path.join(_HERE, "airspace-shadow.py"))
sh = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("airspace_shadow", sh)
_spec.loader.exec_module(sh)
ar = sh.ar

from wingman.map_steer import MapPointSteer, relative_bearing  # noqa: E402

LOOK_BACK_S = 15.0      # the fixes checked: this long before the re-arm point
MIN_RANGE_M = 300.0     # closer to the point than this, its bearing is not steered on
TURN_S = 3.0            # the aircraft's turn: the compass change over this
HDG_NEAR_S = 0.8        # a heading counts for a fix this close to it
MIN_TURN_DEG = 10.0     # a smaller change is not a turn
BANDS = ((12.0, 45.0), (45.0, 90.0), (90.0, 150.0), (150.0, 180.1))

_RE_FIX = re.compile(r"TERRAIN: map=(.+?) fix=(-?\d+),(-?\d+)")
_RE_HDG = re.compile(r"BT\[active\]: selected=.* hdg=(\d+(?:\.\d+)?)")


def _ms(line: str) -> float:
    return dt.datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f").timestamp()


def read_log(path: str) -> "tuple[list, list, list]":
    """(fixes [(t, map, x, z)], headings [(t, hdg)], re-arm times), fixes and headings to the ms."""
    fixes, hdgs, rearms = [], [], []
    with open(path, errors="replace") as fh:
        for line in fh:
            if not ar._is_line(line):
                continue
            if "TERRAIN: map=" in line:
                m = _RE_FIX.search(line)
                if m:
                    fixes.append((_ms(line), m.group(1), float(m.group(2)), float(m.group(3))))
            elif "BT[active]: selected=" in line:
                m = _RE_HDG.search(line)
                if m:
                    hdgs.append((_ms(line), float(m.group(1))))
            elif "RESUPPLY: confirmed ammo" in line:
                rearms.append(_ms(line))
    return fixes, hdgs, rearms


def heading_at(hdgs: list, ht: list, t: float) -> "float | None":
    k = bisect.bisect_left(ht, t)
    near = [hdgs[j] for j in (k - 1, k) if 0 <= j < len(hdgs) and abs(hdgs[j][0] - t) <= HDG_NEAR_S]
    return min(near, key=lambda h: abs(h[0] - t))[1] if near else None


def checks(path: str) -> "tuple[list, list]":
    """(turns [(map, relative bearing, error_norm, turn)], |relative bearing| of every fix checked)."""
    fixes, hdgs, rearms = read_log(path)
    ft, ht = [f[0] for f in fixes], [h[0] for h in hdgs]
    turns, offs = [], []
    for ra in rearms:
        lo, hi = bisect.bisect_left(ft, ra - ar.REARM_FIX_WINDOW_S), bisect.bisect_right(ft, ra - ar.REARM_LEAD_S)
        if hi <= lo:
            continue
        t_pt, name, tx, tz = fixes[hi - 1]
        steer = MapPointSteer()
        for t, n, x, z in fixes[bisect.bisect_left(ft, t_pt - LOOK_BACK_S):hi - 1]:
            if n != name or math.hypot(tx - x, tz - z) < MIN_RANGE_M:
                continue
            h0 = heading_at(hdgs, ht, t)
            if h0 is None:
                continue
            cmd = steer.command(x, z, h0, tx, tz)
            offs.append(abs(cmd.relative_deg))
            h1 = heading_at(hdgs, ht, t + TURN_S)
            if cmd.kind != "steer" or h1 is None:
                continue
            turn = relative_bearing(h0, h1)
            if abs(turn) >= MIN_TURN_DEG:
                turns.append((name, cmd.relative_deg, cmd.error_norm, turn))
    return turns, offs


def tally(turns: list, offs: list, deadzone_deg: float) -> dict:
    by_band, by_map = collections.Counter(), collections.Counter()
    for name, rel, err, turn in turns:
        agree = (err > 0) == (turn > 0)
        band = next((b for b in BANDS if b[0] <= abs(rel) < b[1]), None)
        by_band[(band, agree)] += 1
        by_map[(name, agree)] += 1
    return {"n": len(turns), "agree": sum(1 for *_, err, turn in turns if (err > 0) == (turn > 0)),
            "by_band": by_band, "by_map": by_map, "fixes": len(offs),
            "in_deadzone": sum(1 for o in offs if o <= deadzone_deg),
            "median_off": sorted(offs)[len(offs) // 2] if offs else None}


def _pct(a: int, b: int) -> str:
    return "-" if not b else f"{a} of {b} ({100.0 * a / b:.0f}%)"


def report(s: dict) -> str:
    med = "-" if s["median_off"] is None else f"{s['median_off']:.0f} deg"
    out = [f"Fixes checked: {s['fixes']}; the re-arm point within the deadzone on "
           f"{_pct(s['in_deadzone'], s['fixes'])}, median {med} off the nose.",
           f"Commands followed by a turn of {MIN_TURN_DEG:.0f} deg or more within {TURN_S:.0f} s: the turn "
           f"agreed in sign on {_pct(s['agree'], s['n'])}.", "",
           "| Point off the nose | Agree |", "|---|---|"]
    for band in BANDS:
        a, d = s["by_band"][(band, True)], s["by_band"][(band, False)]
        out.append(f"| {band[0]:.0f} to {min(band[1], 180):.0f} deg | {_pct(a, a + d)} |")
    out += ["", "| Map | Agree |", "|---|---|"]
    for name in sorted({k[0] for k in s["by_map"]}):
        a, d = s["by_map"][(name, True)], s["by_map"][(name, False)]
        out.append(f"| {name} | {_pct(a, a + d)} |")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", nargs="*")
    args = parser.parse_args()
    logs = args.logs or sh.default_logs()
    turns, offs = [], []
    for log in logs:
        t, o = checks(log)
        turns += t
        offs += o
    print(f"{len(logs)} logs")
    print(report(tally(turns, offs, MapPointSteer().deadzone_deg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
