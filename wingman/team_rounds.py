"""Which rounds a team flew, in which seat, and which two rounds were one (ADR 258).

A team's two wingmen fly on two machines (ADR 256), so each round of theirs is on record
twice, once in each session's stats file, and nothing in either named the other. Three
round tags say what a round was:

- `team` and `seat`: the session's own place in `teams.roster`. No tag, no seat.
- `party`: the lobby button the round started from. A party's lobby shows READY where a
  solo one shows PLAY (Anomaly 031), so READY is `yes` and PLAY is `no`. A round no click
  of wingman's started is `unknown`. The leader's `joined` line is no evidence: a party
  that outlives a restart goes straight to READY and never logs it (2026-12-23 20:56).

`RoundSeat` records them live. `rounds_in_log` reads them back off a log, for the rounds
flown before (scripts/team-report.py backfill). `pair_rounds` matches the seats' rounds by
their start, one to one: the two machines read one battle start 1 to 5 s apart, and a
seat's own rounds never start closer than 269 s (2026-12-23, 14 rounds).

Standard library only. `read_backfill` is the only I/O.
"""

from __future__ import annotations

import bisect
import json
import re
from pathlib import Path
from typing import NamedTuple

from .round_trial import BACKFILL_DIR
from .state import BATTLE_STATES, GameEvent

TEAM, SEAT, PARTY = "team", "seat", "party"
LEADER, MEMBER = "leader", "member"
IN_PARTY, SOLO, UNKNOWN = "yes", "no", "unknown"
BUTTON_PARTY = {"READY": IN_PARTY, "PLAY": SOLO}

# The rounds flown before the tags, read back off their logs (untracked, as ADR 236's are).
# A side file, because `make fleet-pull` would put a peer's stats file back as it was.
BACKFILL = BACKFILL_DIR / "team_rounds.json"

_SEAT_RE = re.compile(r"TEAM (\S+): (\S+) (leads|is the member)\b")
_CLICK_RE = re.compile(r"Clicking (PLAY|READY) at ")
_STATE_RE = re.compile(r"Game state: (\w+) → (\w+)")
_BATTLE = frozenset(state.name for state in BATTLE_STATES)


class RoundSeat:
    """This session's seat, and the button its next round starts from."""

    def __init__(self, team: "str | None" = None, seat: "str | None" = None):
        self.session_tags = {TEAM: team, SEAT: seat} if team and seat else {}
        self._party = UNKNOWN

    def on_play_click(self, crop: str, _frame=None) -> None:
        self._party = BUTTON_PARTY.get(crop, UNKNOWN)

    def start_tags(self) -> "dict[str, str]":
        """The tags of the round starting now. The click is spent: a second round that
        starts without one is `unknown`."""
        party, self._party = self._party, UNKNOWN
        return {**self.session_tags, PARTY: party}


def record(analyzer, stats, seat) -> RoundSeat:
    """Tag this session's rounds: `seat` is its `teams.Seat`, or None."""
    round_seat = RoundSeat(seat and seat.team, seat and seat.role)
    analyzer.subscribe(GameEvent.LOBBY_PLAY_CLICK, round_seat.on_play_click, name="team_rounds")
    stats.round_seat = round_seat
    return round_seat


# -- the rounds flown before the tags -----------------------------------------------

def rounds_in_log(lines, when) -> "tuple[dict[str, str], list[tuple[float, str]]]":
    """A log's seat tags, and (epoch seconds, party) for each battle it entered.
    `when(line)` is the line's time as a datetime, or None."""
    session: "dict[str, str]" = {}
    battles = []
    party = UNKNOWN
    for line in lines:
        if "Clicking " in line:
            click = _CLICK_RE.search(line)
            if click:
                party = BUTTON_PARTY[click.group(1)]
        elif "Game state: " in line:
            moved = _STATE_RE.search(line)
            if moved and moved.group(2) in _BATTLE and moved.group(1) not in _BATTLE:
                at = when(line)
                if at is not None:
                    battles.append((at.timestamp(), party))
                party = UNKNOWN
        elif not session and "TEAM " in line:
            seat = _SEAT_RE.search(line)
            if seat:
                session = {TEAM: seat.group(1).lower(),
                           SEAT: LEADER if seat.group(3) == "leads" else MEMBER}
    return session, battles


def nearest(times: "list[float]", at: float, within_s: float) -> "int | None":
    """The index of the time in the sorted `times` nearest `at`, within `within_s`."""
    i = bisect.bisect_left(times, at)
    near = [j for j in (i - 1, i) if 0 <= j < len(times) and abs(times[j] - at) <= within_s]
    return min(near, key=lambda j: abs(times[j] - at)) if near else None


def read_backfill(path: "Path | None" = None) -> dict:
    """{host: {run_id: {"session": tags, "rounds": {index: party}}}}; {} without a file."""
    try:
        data = json.loads(Path(path or BACKFILL).read_text(encoding="utf-8"))
        return data["hosts"]
    except FileNotFoundError:
        return {}


def round_tags(mission_tags: "dict | None", backfill: dict, host: str, run_id: str,
               index) -> "dict[str, str]":
    """A round's team, seat and party: its own tags, else the backfill's; {} with neither."""
    own = {k: str(v) for k, v in (mission_tags or {}).items() if k in (TEAM, SEAT, PARTY)}
    if PARTY in own:
        return own
    session = (backfill.get(host) or {}).get(run_id) or {}
    party = (session.get("rounds") or {}).get(str(index))
    return {**(session.get("session") or {}), PARTY: party} if party else own


def session_tags(data: dict, backfill: dict, host: str) -> "dict[str, str]":
    """A session's team and seat: its stats file's, else the backfill's; {} with neither."""
    own = data.get("tags") if isinstance(data.get("tags"), dict) else {}
    if own.get(TEAM) and own.get(SEAT):
        return {TEAM: str(own[TEAM]), SEAT: str(own[SEAT])}
    session = (backfill.get(host) or {}).get(str(data.get("run_id"))) or {}
    return dict(session.get("session") or {})


# -- pairing ------------------------------------------------------------------------

class SeatRound(NamedTuple):
    """One seat's round, as pairing sees it. `key` is the caller's name for it."""

    key: object
    team: str
    seat: str
    party: str
    start: float


def pair_rounds(rounds, within_s: float) -> "list[tuple[SeatRound, SeatRound]]":
    """(leader's, member's) for each round a team flew together, oldest first. Two rounds
    are one when they are the same team's, start within `within_s` of each other and
    neither started from a solo lobby. The closest starts pair first, each round once."""
    members: "dict[str, list[SeatRound]]" = {}
    for r in sorted(rounds, key=lambda r: r.start):
        if r.seat == MEMBER and r.party != SOLO:
            members.setdefault(r.team, []).append(r)
    starts = {team: [r.start for r in rs] for team, rs in members.items()}
    near = []
    for leader in rounds:
        if leader.seat != LEADER or leader.party == SOLO or leader.team not in members:
            continue
        times = starts[leader.team]
        for i in range(bisect.bisect_left(times, leader.start - within_s),
                       bisect.bisect_right(times, leader.start + within_s)):
            near.append((abs(times[i] - leader.start), leader, members[leader.team][i]))
    pairs, used = [], set()
    for _gap, leader, member in sorted(near, key=lambda c: (c[0], c[1].start)):
        if id(leader) in used or id(member) in used:
            continue
        used.update((id(leader), id(member)))
        pairs.append((leader, member))
    return sorted(pairs, key=lambda p: p[0].start)
