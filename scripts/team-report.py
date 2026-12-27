#!/usr/bin/env python3
"""How a team's session went, from every seat's run files (ADR 258, Action Item 008).

    team-report.py report [RUN] [--team T]   the latest team session, or the one RUN is in
    team-report.py backfill [--dry-run]      tag the rounds flown before ADR 258 off their logs

A team session is a chain of the seats' wingman sessions, each starting within
`teams.session_gap_s` of the ones before it ending: ADR 202 ends each seat's session after
its own rounds, so the seats' sessions rarely line up. The report answers three questions:

1. How did the team do: each round flown together, every seat and the team's total.
2. What held each seat back: its tick, OCR and warning-to-flares times, and its deaths.
3. Is it changing: against earlier team sessions, and each seat against the same account,
   jet and host flown outside a party.

Every round of the session is in the round table or is listed with the reason it is not.
Every mean comes with its rounds and an interval that resamples whole sessions
(wingman/session_compare.py). The report is printed, and written to
docs/performance/current/team-report.md, which is untracked.

It reads files only: no game, no Docker, no network. `make team-report` pulls the peers'
finished sessions first.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import fleet, session_compare, team_rounds as tr  # noqa: E402
from wingman.config_schema import schema_default  # noqa: E402
from wingman.jet_name import same_jet  # noqa: E402
from wingman.round_trial import round_key  # noqa: E402

_spec = importlib.util.spec_from_file_location("round_scores", REPO / "scripts" / "round-scores.py")
rs = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("round_scores", rs)      # dataclasses look their module up here
_spec.loader.exec_module(rs)

OUT = REPO / "docs" / "performance" / "current" / "team-report.md"
FINISHED = "click_to"
FIGURES = ("score", "kills", "deaths", "assists")
CAUSES = ("enemy_fire", "terrain", "contested", "unclassified")
OTHER = {tr.LEADER: tr.MEMBER, tr.MEMBER: tr.LEADER}
LOG_JOIN_S = 15.0       # a log's battle line and its round's start_ts, as scripts/trial-backfill.py


# -- what is on file ----------------------------------------------------------------

@dataclass
class Round:
    session: "Session"
    index: int
    start: float
    end: float
    outcome: str
    party: str
    jet: "str | None"
    figures: "dict | None"          # score, kills, deaths, assists; None: the panel was not read
    takeovers: int
    respawns: int
    no_card: int
    causes: "dict | None"           # deaths with missiles aboard, by cause; None before ADR 258

    @property
    def own(self) -> bool:
        """A round wingman flew alone to its end, with its figures read."""
        return self.outcome == FINISHED and not self.takeovers and self.figures is not None


@dataclass
class Session:
    run_id: str
    host: str
    account: str
    start: float
    end: float
    team: "str | None"
    seat: "str | None"
    seats: int                      # the team's size
    stats: dict
    run: dict
    rounds: "list[Round]" = field(default_factory=list)


def session_from(data: dict, run: "dict | None", host: str, backfill: dict) -> "Session | None":
    """One stats file, with its run file, as a session. None for a file with no start."""
    run_id, start = str(data.get("run_id", "")), data.get("session_start_ts")
    if not run_id or not isinstance(start, (int, float)):
        return None
    seat = tr.session_tags(data, backfill, host)
    session = Session(run_id, host, rs.account_of(run_id), start,
                      start + float(data.get("session_duration_s") or 0.0),
                      seat.get(tr.TEAM), seat.get(tr.SEAT), int(seat.get(tr.SEATS, 2)), data,
                      run or {})
    for position, m in enumerate(data.get("missions") or []):
        if not isinstance(m.get("start_ts"), (int, float)):
            continue
        key = round_key(position, m)
        tags = tr.round_tags(m.get("tags"), backfill, host, run_id, key)
        session.rounds.append(Round(
            session, int(key), m["start_ts"], m["start_ts"] + float(m.get("duration_s") or 0.0),
            str(m.get("outcome")), tags.get(tr.PARTY, tr.UNKNOWN),
            (m.get("tags") or {}).get("jet"), m.get("performance"),
            int(m.get("manual_takeover_count") or 0), int(m.get("respawn_count") or 0),
            int(m.get("no_card_deaths") or 0), m.get("died_armed")))
    return session


def load(sources=None, backfill: "dict | None" = None) -> "list[Session]":
    """Every session on file, both hosts', oldest first."""
    backfill = tr.read_backfill() if backfill is None else backfill
    found: "dict[tuple[str, str], Session]" = {}
    for src in rs.sources() if sources is None else sources:
        runs = rs.read_runs(src.stats_dirs)
        foreign = rs.foreign_run_ids(runs, src.host)
        by_id = {str(d.get("run_id")): d for d in runs}
        for data in rs.read_stats(src.stats_dirs):
            run_id = str(data.get("run_id", ""))
            if run_id in foreign:
                continue
            session = session_from(data, by_id.get(run_id), src.host, backfill)
            if session is not None:
                found.setdefault((src.host, run_id), session)
    return sorted(found.values(), key=lambda s: (s.start, s.host))


# -- team sessions ------------------------------------------------------------------

def team_sessions(sessions, gap_s: float) -> "list[list[Session]]":
    """Each team's seat sessions in chains, oldest first: a session joins the chain that
    ended within `gap_s` before it started."""
    chains: "list[list[Session]]" = []
    latest: "dict[str, list[Session]]" = {}
    for s in sorted((s for s in sessions if s.team and s.seat), key=lambda s: s.start):
        chain = latest.get(s.team)
        if chain is None or s.start > max(x.end for x in chain) + gap_s:
            chain = latest[s.team] = []
            chains.append(chain)
        chain.append(s)
    return chains


def seat_name(s: Session) -> str:
    """The seat in the report's words: a member of a team of three or more has its account
    beside it (ADR 267)."""
    return s.seat if s.seat == tr.LEADER or s.seats <= 2 else f"{s.seat} {s.account}"


def title(name: str) -> str:
    return name[0].upper() + name[1:]


def listed(items, last: str = "and") -> str:
    items = list(items)
    return ", ".join(items[:-1]) + (f" {last} " if len(items) > 1 else "") + items[-1]


@dataclass
class Pairing:
    """A team session's rounds: those every seat finished together, the leader's first, and
    the rest with why."""

    pairs: "list[tuple[Round, ...]]"
    left_out: "list[tuple[Round, str]]"

    def sides(self) -> "dict[str, list[Round]]":
        """Each seat's rounds in the pairs, the leader's first."""
        found: "dict[str, list[Round]]" = {} if self.pairs else {tr.LEADER: [], tr.MEMBER: []}
        for pair in self.pairs:
            for r in pair:
                found.setdefault(seat_name(r.session), []).append(r)
        return found


def clock(ts: float, with_date: bool = False) -> str:
    return datetime.fromtimestamp(ts, rs.TZ).strftime("%Y-%m-%d %H:%M" if with_date else "%H:%M:%S")


def pair_session(chain: "list[Session]", within_s: float) -> Pairing:
    rounds = [r for s in chain for r in s.rounds]
    seats = [tr.SeatRound(r, s.team, s.seat, r.party, r.start, s.account, s.seats)
             for s in chain for r in s.rounds]
    pairs, left_out, with_it = [], [], {}
    for together in tr.pair_rounds(seats, within_s):
        flown = tuple(seat.key for seat in together)
        with_it.update((id(r), [x for x in flown if x is not r]) for r in flown)
        if tr.whole(together) and all(r.outcome == FINISHED for r in flown):
            pairs.append(flown)
    paired = {id(r) for p in pairs for r in p}
    for r in sorted(rounds, key=lambda r: r.start):
        if id(r) not in paired:
            left_out.append((r, why_left_out(r, with_it.get(id(r), []), chain, within_s)))
    return Pairing(pairs, left_out)


def other_seats(s: Session, chain) -> "list[str]":
    """The seats beside `s`'s own; "other member" for one with no session in the chain."""
    if s.seats <= 2:
        return [OTHER[s.seat]]
    found = list(dict.fromkeys(name for x in chain if (name := seat_name(x)) != seat_name(s)))
    return found + ["other member"] * (s.seats - 1 - len(found))


def why_left_out(r: Round, partners: "list[Round]", chain, within_s: float) -> str:
    """Why `r` is not in a pair; `partners` are the seats' rounds that were found for it."""
    if r.outcome != FINISHED:
        return f"did not reach the end screen (outcome {r.outcome})"
    for partner in partners:
        if partner.outcome != FINISHED:
            return (f"the {seat_name(partner.session)}'s round did not reach the end screen "
                    f"(outcome {partner.outcome})")
    if r.party == tr.SOLO:
        return "flown outside the party: it started from PLAY, not READY"
    there = {seat_name(p.session) for p in partners}
    other = next(name for name in other_seats(r.session, chain) if name not in there)
    theirs = [s for s in chain if seat_name(s) == other]
    starts = [x for s in theirs for x in s.rounds]
    close = [x for x in starts if abs(x.start - r.start) <= within_s]
    if any(x.party == tr.SOLO for x in close):
        return f"the {other}'s round at that time was flown outside the party"
    if close:
        return f"the {other}'s nearest round is paired with another"
    up = [s for s in theirs if s.start <= r.start <= s.end]
    if up:
        return (f"the {other}'s session {up[0].run_id} was up and started no round within "
                f"{within_s:.0f} s")
    return (f"no finished session of the {other} covers it: not flown, still running, not "
            "pulled yet, or ended without a stats file")


# -- the figures --------------------------------------------------------------------

def by_session(rounds, value) -> "list[list[float]]":
    """`value(round)` for each round, one list per session, for session_compare."""
    groups: "dict[int, list[float]]" = {}
    for r in rounds:
        groups.setdefault(id(r.session), []).append(float(value(r)))
    return list(groups.values())


def score_of(r: Round) -> float:
    return float(r.figures["score"])


def interval_text(i: "session_compare.Interval | None") -> str:
    if i is None:
        return "–"
    if i.low is None:
        return "none (1 session)"
    return f"{i.low:.0f} to {i.high:.0f}{'' if i.firm else ' *'}"


def table(head, rows) -> "list[str]":
    cells = [[str(c) for c in row] for row in [head, *rows]]
    widths = [max(len(r[i]) for r in cells) for i in range(len(head))]
    lines = ["| " + " | ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)) + " |" for row in cells]
    lines.insert(1, "|" + "|".join("-" * (w + 2) for w in widths) + "|")
    return lines


def kda(r: Round) -> str:
    if r.figures is None:
        return "not read"
    return "/".join(str(r.figures[k]) for k in FIGURES[1:])


def seat_figures(rounds) -> list:
    """Rounds, score, interval, SD, kills, deaths, assists over wingman's own read rounds."""
    own = [r for r in rounds if r.own]
    if not own:
        return [f"0 of {len(rounds)}"] + ["–"] * 6
    scores = [score_of(r) for r in own]
    groups = by_session(own, score_of)
    return [f"{len(own)} of {len(rounds)} in {len(groups)}",
            f"{statistics.mean(scores):.0f}",
            interval_text(session_compare.mean_interval(groups)),
            f"{statistics.stdev(scores):.0f}" if len(scores) > 1 else "–",
            *(f"{statistics.mean(r.figures[k] for r in own):.2f}" for k in FIGURES[1:])]


def how_the_team_did(p: Pairing) -> "list[str]":
    out = ["## 1. How did the team do?", ""]
    rows = []
    for n, pair in enumerate(p.pairs, 1):
        leader, *members = pair
        cells = [x for r in pair for x in (
            r.jet or "not read", r.figures["score"] if r.figures else "not read", kda(r))]
        rows.append([n, clock(leader.start), *(f"{m.start - leader.start:+.1f} s" for m in members),
                     *cells, sum(r.figures["score"] for r in pair)
                     if all(r.figures is not None for r in pair) else "–",
                     "takeover" if any(r.takeovers for r in pair) else ""])
    if not rows:
        return out + ["No round was flown together.", ""]
    names = [title(name) for name in p.sides()]
    out += table(["#", "Start", *(f"{name}'s start" for name in names[1:]),
                  *(head for name in names for head in (f"{name}'s jet", "Score", "K/D/A")),
                  "Team", "Note"], rows)
    totals = [(pair[0], sum(r.figures["score"] for r in pair)) for pair in p.pairs
              if all(r.own for r in pair)]
    groups: "dict[int, list[float]]" = {}
    for a, total in totals:
        groups.setdefault(id(a.session), []).append(float(total))
    team = session_compare.mean_interval(list(groups.values()))
    values = [t for _a, t in totals]
    team_row = ["Team total", f"{len(totals)} of {len(p.pairs)} in {len(groups)}",
                f"{team.mean:.0f}" if team else "–", interval_text(team),
                f"{statistics.stdev(values):.0f}" if len(values) > 1 else "–", "", "", ""]
    out += ["", *table(["Seat", "Rounds in sessions", "Score", "95% interval", "SD", "Kills",
                        "Deaths", "Assists"],
                       [*([title(name), *seat_figures(flown)] for name, flown in p.sides().items()),
                        team_row]), ""]
    return out


def missing(p: Pairing) -> "list[str]":
    def count(rounds, test):
        return sum(1 for r in rounds if test(r))
    sides = p.sides()
    unread = listed(f"{count(flown, lambda r: r.figures is None)} ({name})"
                    for name, flown in sides.items())
    taken = listed(str(count(flown, lambda r: r.takeovers)) for flown in sides.values())
    out = [f"{len(p.pairs)} rounds paired; {len(p.left_out)} seat rounds not paired. In the pairs, "
           f"left out of the means: unread scores {unread}; rounds with a manual takeover {taken}.",
           ""]
    if p.left_out:
        out += table(["Not paired", "Seat", "Session", "Score", "Why"],
                     [[clock(r.start), seat_name(r.session), r.session.run_id,
                       r.figures["score"] if r.figures else "not read", why]
                      for r, why in p.left_out]) + [""]
    return out


def _s(block, key, digits=2) -> str:
    value = (block or {}).get(key)
    return f"{value:.{digits}f}" if isinstance(value, (int, float)) else "–"


def what_held_them_back(chain, p: Pairing) -> "list[str]":
    out = ["## 2. What held each seat back?", "",
           "Seconds, for each whole session. *Late ticks* took longer than the loop's interval.",
           ""]
    rows = []
    for s in chain:
        if not s.rounds:
            continue
        tick, reaction = s.run.get("tick") or {}, s.run.get("reaction") or {}
        incoming = (s.run.get("ocr_crops") or {}).get("incoming") or {}
        detect = (s.run.get("reaction_segments") or {}).get("detect") or {}
        n = tick.get("n") or 0
        rows.append([seat_name(s), s.run_id, s.host, f"{_s(tick, 'median_s')} / {_s(tick, 'p95_s')}",
                     f"{100 * tick.get('overruns', 0) / n:.0f}%" if n else "–",
                     f"{_s(incoming, 'p50')} / {_s(incoming, 'p95')}", _s(detect, "p50"),
                     f"{_s(reaction, 'p50')} / {_s(reaction, 'p95')}", reaction.get("n", "–")])
    out += table(["Seat", "Session", "Host", "Tick p50 / p95", "Late ticks",
                  "Warning OCR p50 / p95", "Warning read p50", "Warning to flares p50 / p95",
                  "Warnings"], rows)
    out += ["", "Deaths a round, beside the score. *Deaths* is the game's own count; *seen* is how "
            "many of them wingman saw, and only those have a cause. *Enemy fire* to *unclassified* "
            "are the deaths with missiles still aboard, by ADR 143's cause; *no card* is a death "
            "the kill card named nobody for, mostly a crash.", ""]
    rows = []
    for seat, rounds in p.sides().items():
        own = [r for r in rounds if r.own]
        if own:
            rows.append([seat, *death_figures(own)])
    out += table(["Seat", "Score", "Deaths", "Seen", *(c.replace("_", " ").capitalize() for c in CAUSES),
                  "No card", "Causes counted over"], rows) + [""]
    return out


def death_figures(own: "list[Round]") -> list:
    """Score, deaths, deaths seen and causes a round. The causes come from the rounds themselves once
    every one recorded them (ADR 258), else from their whole sessions' totals."""
    n = len(own)
    recorded = all(r.causes is not None for r in own)
    if recorded:
        causes = [sum(r.causes.get(c, 0) for r in own) / n for c in CAUSES]
        scope = "the paired rounds"
    else:
        sessions = list({id(r.session): r.session for r in own}.values())
        flown = sum(len(s.rounds) for s in sessions)
        causes = [sum(s.stats.get(f"total_died_armed_{c}") or 0 for s in sessions) / flown
                  for c in CAUSES]
        scope = f"their whole sessions ({flown} rounds)"
    return [f"{statistics.mean(score_of(r) for r in own):.0f}",
            f"{statistics.mean(r.figures['deaths'] for r in own):.2f}",
            f"{statistics.mean(r.respawns for r in own):.2f}",
            *(f"{c:.2f}" for c in causes), f"{sum(r.no_card for r in own) / n:.2f}", scope]


def jets_of(rounds) -> "list[tuple[str, list[Round]]]":
    """The rounds by jet, spellings of one jet together, the most flown first."""
    jets: "list[tuple[str, list[Round]]]" = []
    for r in rounds:
        if r.jet:
            for name, flown in jets:
                if same_jet(name, r.jet):
                    flown.append(r)
                    break
            else:
                jets.append((r.jet, [r]))
    return sorted(jets, key=lambda j: -len(j[1]))


def compared(name: str, now, then, other: str) -> list:
    a, b = by_session(now, score_of), by_session(then, score_of)
    diff = session_compare.difference(a, b)
    base = f"{statistics.mean(score_of(r) for r in then):.0f}" if then else "–"
    return [name, f"{statistics.mean(score_of(r) for r in now):.0f} ({len(now)} in {len(a)})",
            other, f"{base} ({len(then)} in {len(b)})",
            f"{diff.mean:+.0f}" if diff else "–", interval_text(diff),
            session_compare.verdict(diff)]


def is_it_changing(p: Pairing, earlier: "list[Pairing]", sessions) -> "list[str]":
    out = ["## 3. Is it changing?", ""]
    history = [*earlier, p]
    seats = list(p.sides())
    rows = []
    for q in history:
        if not q.pairs:
            continue
        cells = []
        for seat in seats:
            own = [r for r in q.sides().get(seat, []) if r.own]
            jets = ", ".join(name for name, _r in jets_of(own)) or "no jet read"
            cells += [f"{statistics.mean(score_of(r) for r in own):.0f}" if own else "–", jets]
        rows.append([clock(q.pairs[0][0].start, True), len(q.pairs), *cells])
    out += ["Every session of this team on file with a round flown together:", "",
            *table(["First round", "Pairs", *(head for seat in seats for head in (
                title(seat), f"{title(seat)}'s jets"))], rows), ""]
    rows, unknown = [], 0
    in_a_pair = {id(r) for q in history for pair in q.pairs for r in pair}
    for seat, flown in p.sides().items():
        for jet, now in jets_of([r for r in flown if r.own]):
            before = [r for q in earlier for r in q.sides().get(seat, [])
                      if r.own and r.jet and same_jet(r.jet, jet)]
            home = now[0].session
            alone = [r for s in sessions if (s.account, s.host) == (home.account, home.host)
                     for r in s.rounds if r.own and r.jet and same_jet(r.jet, jet)
                     and r.party != tr.IN_PARTY and id(r) not in in_a_pair]
            unknown += sum(r.party == tr.UNKNOWN for r in alone)
            rows.append(compared(f"{seat}, {jet}", now, before, "earlier team sessions"))
            rows.append(compared(f"{seat}, {jet}", now, alone, "not in a party"))
    out += ["Score a round in this session against the same seat and jet before, and against "
            "the same account, jet and host outside a party. *(rounds in sessions)*", "",
            *table(["Seat and jet", "This session", "Against", "Then", "Difference",
                    "95% interval", "Verdict"], rows), ""]
    if unknown:
        out += [f"{unknown} of the rounds counted as not in a party are from before the party was "
                "recorded and have no log left to say.", ""]
    return out


def code_of(run: dict) -> str:
    """The hash of `wingman/` in the session's snapshot (ADR 252 D2 and D3), so an edit to a
    document is not a code change; the whole tree's when git no longer has it."""
    tree = (run.get("host") or {}).get("tree")
    if not tree:
        return "not recorded"
    proc = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{tree}:wingman"],
                          cwd=str(REPO), capture_output=True, text=True, check=False)
    return proc.stdout.strip()[:10] if proc.returncode == 0 else f"tree {tree[:10]}"


def seats_table(chain) -> "list[str]":
    rows, seen = [], set()
    for s in chain:
        card = s.run.get("host") or {}
        code, config = code_of(s.run), str(card.get("config_hash") or "not recorded")[:10]
        shares = str(card.get("trial_shares_hash") or "not recorded")[:10]
        if s.rounds:
            seen.add((code, config, shares))
        rows.append([s.seat, s.account, s.host, s.run_id, f"{clock(s.start)} to {clock(s.end)}",
                     len(s.rounds), code, config, shares])
    out = table(["Seat", "Account", "Host", "Session", "Time", "Rounds", "Code", "Config",
                 "Trial shares"], rows)
    if len(seen) > 1:
        out += ["", f"**The sessions that flew rounds ran {len(seen)} different combinations of "
                "code, config and trial shares.** A difference between them is not a trend."]
    elif seen:
        out += ["", "Every session that flew a round ran the same code, config and trial shares."]
    return out


def tied_together(p: Pairing) -> "list[str]":
    """What differs between the seats, so that their gap is not read as the seat's."""
    if not p.pairs:
        return []
    differ = []
    for name, value in (("host", lambda r: r.session.host),
                        ("account", lambda r: r.session.account), ("jet", lambda r: r.jet)):
        theirs = [{value(r) for r in flown} for flown in p.sides().values()]
        if sum(map(len, theirs)) == len(set().union(*theirs)):      # no two seats share one
            differ.append(name)
    if not differ:
        return []
    return [f"The seats never shared a {listed(differ, 'or')}, so the gap between them "
            "cannot be put down to the seat, or to any one of these.", ""]


def render(chain, sessions, chains, within_s: float, pulled: str = "") -> str:
    p = pair_session(chain, within_s)
    earlier = [pair_session(c, within_s) for c in chains
               if c[0].team == chain[0].team and c[0].start < chain[0].start]
    team = chain[0].team
    out = [f"# Team {team}: {clock(min(s.start for s in chain), True)} to "
           f"{clock(max(s.end for s in chain), True)}", "", *seats_table(chain), ""]
    if pulled:
        out += [pulled, ""]
    out += how_the_team_did(p) + missing(p) + tied_together(p)
    if p.pairs:
        out += what_held_them_back(chain, p)
        out += is_it_changing(p, earlier, sessions)
        out += ["\\* Three sessions or fewer: the range of the session means, not a 95% interval. "
                "The true uncertainty is wider."]
    return "\n".join(out).rstrip() + "\n"


def pull_note(cfg: dict) -> str:
    """When each peer's finished sessions last came over: a round is missing until then."""
    try:
        hosts = [h.name for h in fleet.from_config(cfg).pull_hosts]
    except ValueError:
        return ""
    notes = []
    for name in hosts:
        at = (fleet.read_pull_status(REPO, name) or {}).get("last_ok")
        notes.append(f"{name} at {clock(at, True)}" if at else f"{name} never")
    return f"Last pull of finished sessions: {', '.join(notes)}." if notes else ""


def choose(chains, run: "str | None", team: "str | None") -> "list[Session] | None":
    """The team session `run` is in, else the latest (of `team`) with a round on file."""
    chains = [c for c in chains if team is None or c[0].team == team]
    if run:
        return next((c for c in chains if any(s.run_id == run for s in c)), None)
    return next((c for c in reversed(chains) if any(s.rounds for s in c)), None)


def cmd_report(run: "str | None", team: "str | None") -> int:
    cfg = rs.merged_config()
    section = cfg.get("teams") or {}
    gap_s = float(section.get("session_gap_s", schema_default("teams.session_gap_s")))
    sessions = load()
    chains = team_sessions(sessions, gap_s)
    chain = choose(chains, run, team)
    if chain is None:
        print(f"team-report: no team session on file{f' holds {run}' if run else ''}"
              f"{f' for team {team}' if team else ''}. Sessions with a seat:", file=sys.stderr)
        for c in chains:
            print(f"  {c[0].team}: {', '.join(s.run_id for s in c)}", file=sys.stderr)
        return 1
    text = render(chain, sessions, chains, rs.pair_within_s(cfg), pull_note(cfg))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(text)
    print(f"team-report: written to {OUT.relative_to(REPO)}")
    return 0


# -- the backfill -------------------------------------------------------------------

def log_for(session: Session, logs) -> "Path | None":
    """The log that opened within LOG_MATCH_S of the session's start."""
    for path, start in logs:
        if abs(start.timestamp() - session.start) <= rs.LOG_MATCH_S:
            return path
    return None


def backfill_session(session: Session, lines) -> "dict | None":
    """What the backfill keeps for one session: its seat, and the party of each round whose
    start a battle line of its log is within LOG_JOIN_S of. None when the log says neither."""
    seat, battles = tr.rounds_in_log(lines, rs.line_time)
    times = [t for t, _party in battles]
    rounds = {}
    for r in session.rounds:
        i = tr.nearest(times, r.start, LOG_JOIN_S)
        if i is not None:
            rounds[str(r.index)] = battles[i][1]
    return {"session": seat, "rounds": rounds} if seat or rounds else None


def cmd_backfill(dry_run: bool) -> int:
    kept = tr.read_backfill()
    sessions = load(backfill={})
    logs = {}
    for src in rs.sources():
        paths = list(src.logs_dir.glob("wingman_*.log")) if src.logs_dir.is_dir() else []
        if src.current_log and src.current_log.exists():
            paths.append(src.current_log)
        logs[src.host] = [(p, start) for p in paths if (start := rs.log_start(p)) is not None]
    hosts = {host: dict(runs) for host, runs in kept.items()}
    added = 0
    for session in sessions:
        if any(tr.PARTY in (m.get("tags") or {}) for m in session.stats.get("missions") or []):
            continue                        # it tagged its own rounds
        path = log_for(session, logs.get(session.host, []))
        if path is None:
            continue
        with open(path, encoding="utf-8", errors="replace") as fh:
            entry = backfill_session(session, fh)
        if entry is not None:
            added += session.run_id not in hosts.setdefault(session.host, {})
            hosts[session.host][session.run_id] = entry
    entries = [e for runs in hosts.values() for e in runs.values()]
    rounds = [p for e in entries for p in e["rounds"].values()]
    line = (f"team-report: backfill: {len(entries)} sessions ({added} new), "
            f"{sum(bool(e['session']) for e in entries)} with a seat; {len(rounds)} rounds: "
            + ", ".join(f"party {p} {rounds.count(p)}" for p in (tr.IN_PARTY, tr.SOLO, tr.UNKNOWN)))
    if dry_run:
        print(line + " [dry run]")
        return 0
    tr.BACKFILL.parent.mkdir(parents=True, exist_ok=True)
    tmp = tr.BACKFILL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"adr": 258, "source": "each session's own log", "hosts": hosts},
                              indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(tr.BACKFILL)
    print(line + f" -> {tr.BACKFILL.relative_to(REPO)}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report")
    r.add_argument("run", nargs="?", help="a run id of the team session, either seat's")
    r.add_argument("--team")
    b = sub.add_parser("backfill")
    b.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "backfill":
        return cmd_backfill(args.dry_run)
    return cmd_report(args.run, args.team)


if __name__ == "__main__":
    sys.exit(main())
