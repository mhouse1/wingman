#!/usr/bin/env python3
"""Design 018: load every session's rounds into the score dashboard's Postgres.

    round-scores.py check               exit 0 when the dashboard is switched on
    round-scores.py ingest [--dry-run]  read the stats files, the logs of sessions
                                        that have none, the run files' timings
                                        and grafana/changes.yaml, and load them
    round-scores.py after-session       the ingest `make r` runs once wingman exits
                                        (Phase 2); silent unless it can run

A round is a mission that ended at the end-of-round screen (outcome click_to);
its figures come from the PERFORMANCE panel, empty when it was not read. A
session that ended without a stats file is rebuilt from its log. The ingest
never deletes a round and keeps no state: it reads every file each time, so the
next run makes up for a missed one.

Every row names the host that flew it (Design 023). VEDA's own folders are host
`veda`; each `fleet/<host>/` folder, which `make fleet-pull` fills from a peer's
outbox, is `<host>`. A peer's run file that names another host is skipped.

The steps from a file to rows are pure functions (tests/test_round_scores.py).
The load runs psql inside the stack's Postgres container (`docker compose exec
-T`), so the project needs no database driver and Postgres publishes no port.
Standard library and PyYAML only.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import session_compare, team_rounds  # noqa: E402
from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.fleet import HOST_NAME, RESERVED_HOST_NAMES  # noqa: E402
from wingman.game_stats import match_logged, note_match  # noqa: E402
from wingman.config_schema import ConfigError, assert_valid_config, schema_default  # noqa: E402

CONFIG = REPO / "wingman" / "config.yaml"
STATS_DIRS = (REPO / "docs" / "performance" / "current", REPO / "docs" / "performance" / "release")
LOGS_DIR = REPO / "logs"
# The newest session's log, which `make r` writes and the next start rotates into
# LOGS_DIR. The after-session ingest runs before that rotation, so its resource
# samples are read from here.
CURRENT_LOG = REPO / "wingman.log"
# Design 023: a peer's finished files, pulled from its outbox, under fleet/<host>/.
FLEET_DIR = REPO / "fleet"
# ADR 265: the slow spells and arena exits of rounds flown before they were recorded.
FAULT_BACKFILL = team_rounds.BACKFILL_DIR / "round_faults.json"
# The game's own figures for rounds flown before the session's file held them, off its log. The
# ingest writes it, once a session (`with_logged_games`).
GAME_BACKFILL = team_rounds.BACKFILL_DIR / "game_stats.json"
CHANGES = REPO / "grafana" / "changes.yaml"
SCHEMA = REPO / "grafana" / "schema.sql"
COMPOSE = REPO / "grafana" / "compose.yaml"

SWITCH = "score_dashboard.enabled"
# The host the dashboard runs on (Makefile `require-veda`, ADR 100 D8).
VEDA_HOST = "veda"
# The operator's time zone, which the logs are written in. A log time carries no
# offset; in the hour that repeats when daylight time ends it is read as the
# first of the two (zoneinfo's fold=0).
TZ = ZoneInfo("America/New_York")
# A stats file's run_id is its session's start, within a second of its log's
# first line; a log this close to a known session is that session.
LOG_MATCH_S = 5.0

COLUMNS = ("run_id", "mission_index", "started_at", "ended_at", "score", "kills",
           "deaths", "assists", "wingman_version", "tags", "manual_takeovers", "host", "pair",
           "crashes", "slow_spells", "slow_s", "arena_exits", "avg_fps")
# Each table's key. Every key holds `host` (Design 023): two hosts fly the same account
# prefixes, so two sessions on two hosts can share a run_id or a start second.
ROUND_KEY = ("run_id", "mission_index", "host")

_ACCOUNT_RE = re.compile(r"_(acct\d+)$")
_STAMP_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3})")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_READ_RE = re.compile(r"ROUND PERFORMANCE: score (\d+), K/D/A (\d+)/(\d+)/(\d+)")
_UNREAD = "ROUND PERFORMANCE: not read"
_TO_END_RE = re.compile(r"Game state: \w+ → GAME_END_B")
_FROM_END = "Game state: GAME_END_B →"
_TO_MANUAL_RE = re.compile(r"Game state: \w+ → GAME_BATTLE_MANUAL")
_RUN_ID_RE = re.compile(r"^\d{8}_\d{6}")
# PerformanceTracker's line in cleanup, which names the session's run_id. A
# session the shutdown watchdog ends later still has it (2026-10-30 07:25, acct2).
_RUN_FILE = "session data written to"
_RUN_FILE_RE = re.compile(r"session data written to \S*run_(\d{8}_\d{6}\w*)\.json")
# PerformanceTracker's line at the start (since 2026-12-01), which names the same
# run_id, so a session that dies before cleanup still names its account. Only the
# run-file line says the session finished.
_RUN_ID_LINE = "PerformanceTracker: session run_id "
_RUN_ID_LINE_RE = re.compile(r"PerformanceTracker: session run_id (\d{8}_\d{6}\w*)")


def _named_run_id(line: str) -> "str | None":
    """The run_id a log line names: the start line's or the run-file line's."""
    named = _RUN_FILE_RE.search(line) or _RUN_ID_LINE_RE.search(line)
    return named.group(1) if named else None
# The jet read off the lobby for the next round (ADR 167). "not read" has no match.
_JET_NAME = "JET NAME: "
_JET_NAME_RE = re.compile(r"JET NAME: ([A-Z0-9][A-Z0-9 ./-]*)$")
_RANKING = "SQUADRON RANKING: rank"
_RANKING_RE = re.compile(r"SQUADRON RANKING: rank (\d+), trophies ([\d,]+)")
RANKING_COLUMNS = ("run_id", "read_at", "rank", "trophies", "tags", "host")
RANKING_KEY = ("run_id", "read_at", "host")
# ResourceSampler's lines (wingman/resource_monitor.py, Performance 008): one
# `RESOURCE elapsed=…` line per interval, the session-end `RESOURCE SUMMARY`
# block with its `  VERDICT:` line, and STANDBY's malloc_trim line.
_RESOURCE_RE = re.compile(r"RESOURCE elapsed=(\d+)s (.*)$")
_PAIR_RE = re.compile(r"(\w+)=(\S+)")
_SUMMARY = "RESOURCE SUMMARY"
_VERDICT = "VERDICT: "
_TRIM_RE = re.compile(r"STANDBY: malloc_trim released (\d+) MB")
# The sample figures the dashboard keeps, by their name on the line; `load` is
# split into its three averages. A line from before a figure was logged gives NULL.
RESOURCE_FIGURES = ("rss_mb", "anon_mb", "mi_use_mb", "mi_free_mb", "shmem_mb", "peak_rss_mb",
                    "swap_mb", "threads", "fds", "ocr_med", "ocr_p95", "n_ocr", "pool_depth",
                    "game_rss_mb", "game_swap_mb", "sys_swap_mb", "load1", "load5", "load15",
                    "sys_used_mb", "vscode_anon_mb", "cpu_temp_c", "cpu_mhz")
_FLOAT_FIGURES = {"ocr_med", "ocr_p95", "load1", "load5", "load15", "cpu_temp_c"}
RESOURCE_COLUMNS = ("session_start", "elapsed_s", "at") + RESOURCE_FIGURES + ("host",)
RESOURCE_KEY = ("session_start", "elapsed_s", "host")
SESSION_COLUMNS = ("session_start", "run_id", "verdict", "trim_released_mb", "complete", "tags",
                   "host")
SESSION_KEY = ("session_start", "host")
# PerformanceTracker's run file (docs/performance/{current,release}/run_*.json):
# each crop's OCR timing and the missile-warning-to-flares reaction, which the
# runtime trend HTML charted by version (tests/runtime_performance_tracking.py).
# One row per session and figure; `reaction` is the warning-to-flares time.
REACTION = "reaction"
TIMING_COLUMNS = ("run_id", "figure", "started_at", "ended_at", "wingman_version",
                  "n", "mean", "p50", "p95", "p99", "host", "tags")
TIMING_KEY = ("run_id", "figure", "host")
# Design 023: each run file's machine card (its `host` block) and its tick summary, one row
# per session, for the dashboard's Fleet panels.
CARD_COLUMNS = ("run_id", "host", "started_at", "ended_at", "wingman_version", "card", "tick")
CARD_KEY = ("run_id", "host")
# The token the first psql call prints for each session whose resource samples
# are loaded from a finished log, so the ingest need not read that log again.
_COMPLETE_TOKEN = "resource-complete:"


@dataclass(frozen=True)
class Round:
    """One row of the `rounds` table."""

    run_id: str
    mission_index: int
    started_at: "datetime | None"
    ended_at: datetime
    score: "int | None" = None
    kills: "int | None" = None
    deaths: "int | None" = None
    assists: "int | None" = None
    wingman_version: "str | None" = None
    tags: dict = field(default_factory=dict)
    # The round's manual takeovers. Above 0, the operator flew part of it: the
    # dashboard charts it apart from wingman's own rounds (operator, 2026-10-29).
    manual_takeovers: int = 0
    host: str = VEDA_HOST
    # ADR 258: the round a team's seats flew together, named after the leader's; the same
    # on every seat's row. None for a round that lacks a seat's.
    pair: "str | None" = None
    # ADR 265: what went wrong in the round. None: not recorded, which is not zero.
    crashes: "int | None" = None        # deaths the kill card named nobody for
    slow_spells: "int | None" = None    # spells under 300 KPH (ADR 264), and the seconds in them
    slow_s: "float | None" = None
    arena_exits: "int | None" = None    # RETURN TO BATTLE, confirmed
    # The match's mean frame rate, the game's own figure. None: the game's was not read.
    avg_fps: "float | None" = None

    @property
    def key(self) -> "tuple[str, int, str]":
        return self.run_id, self.mission_index, self.host


# -- the switch -------------------------------------------------------------------

def merged_config(config_path: "Path | None" = None) -> dict:
    """The shipped config merged with the machine's overlay (CR-018-16)."""
    config_path = CONFIG if config_path is None else config_path
    with open(config_path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    overlay = read_overlay(config_path)
    return merge(cfg, overlay) if overlay else cfg


def pair_within_s(cfg: dict) -> float:
    """ADR 258: how close two seats' starts must be to be one round."""
    return float((cfg.get("teams") or {}).get("pair_within_s",
                                              schema_default("teams.pair_within_s")))


def _switch(config_path: Path) -> "tuple[bool | None, str]":
    """(whether the dashboard is switched on, the problem when the config does not
    validate). The merged config, validated as a live run validates it (CR-018-16);
    None when it does not validate."""
    merged = merged_config(config_path)
    try:
        assert_valid_config(merged, source=str(config_path))
    except ConfigError as exc:
        return None, str(exc)
    return bool((merged.get("score_dashboard") or {}).get("enabled", schema_default(SWITCH))), ""


def check(config_path: Path = CONFIG) -> int:
    """0 when the dashboard is switched on; 1 with the key to set when it is off;
    2 when the config does not validate."""
    enabled, problem = _switch(config_path)
    if enabled is None:
        print(problem, file=sys.stderr)
        return 2
    if not enabled:
        print("The score dashboard is switched off (Design 018). To switch it on for this\n"
              "machine, add to wingman/config.local.yaml:\n\n"
              "  score_dashboard:\n    enabled: true\n", file=sys.stderr)
        return 1
    return 0


@dataclass(frozen=True)
class Ranking:
    """One row of the `squadron_rankings` table (ADR 166)."""

    run_id: str
    read_at: datetime
    rank: int
    trophies: int
    tags: dict = field(default_factory=dict)
    host: str = VEDA_HOST


# -- rows from a stats file -------------------------------------------------------

# The main Wine prefix, whose run_id has no suffix.
MAIN_ACCOUNT = "main"
# The pilot who logs in on each prefix (operator, 2026-10-31). A run_id names the
# prefix, not the make target, so this holds on both sides of the Makefile's swap
# of r and r1. The numbers do not line up: acct1 is mobius0, the main prefix mobius1,
# and acct4 is Dan, not mobius4 (operator, 2026-12-26).
ACCOUNT_NAMES = {"acct1": "mobius0", MAIN_ACCOUNT: "mobius1", "acct2": "mobius2",
                 "acct3": "mobius3", "acct4": "dan"}

# The pilot of a session whose log names no run_id: it ended before its run file,
# and it started before PerformanceTracker named the run_id at the start
# (2026-12-01). Keyed by the rebuilt log's run_id. The ingest reads such a log
# again each time and upserts its tags, so only an entry here keeps the account.
LOG_ACCOUNTS = {
    # The ADR 202 relaunch of run_20261130_214657 (main prefix): that session logged
    # "exiting 75 for make r to relaunch" at 00:37:57, and this one started at
    # 00:38:05 in the same `make r1` loop. Its log ends where :3 went away.
    "20261201_003805_log": "mobius1",
}


def with_log_account(items: list, run_id: str) -> list:
    """`items` (rounds, readings or a session row) with LOG_ACCOUNTS' account for
    `run_id` wherever the log named none."""
    account = LOG_ACCOUNTS.get(run_id)
    if account is None:
        return items
    return [i if "account" in i.tags else replace(i, tags={**i.tags, "account": account})
            for i in items]


def account_of(run_id: str) -> str:
    """The pilot a session flew as, from its run_id: the `_acctN` suffix names the
    prefix, and no suffix is the main prefix. A prefix ACCOUNT_NAMES does not list
    keeps its own tag."""
    m = _ACCOUNT_RE.search(run_id)
    prefix = m.group(1) if m else MAIN_ACCOUNT
    return ACCOUNT_NAMES.get(prefix, prefix)


def _string_tags(tags) -> dict:
    return {str(k): str(v) for k, v in tags.items()} if isinstance(tags, dict) else {}


def faults_of(mission: dict, backfilled: "dict | None" = None) -> dict:
    """ADR 265: a round's faults, its own record first, else the backfill's."""
    own = {k: v for k, v in mission.items() if v is not None}
    found = {**(backfilled or {}), **own}
    slow = found.get("slow_spells") or {}
    return {"crashes": found.get("no_card_deaths"), "slow_spells": slow.get("count"),
            "slow_s": slow.get("seconds"), "arena_exits": found.get("arena_exits")}


def read_fault_backfill(path: "Path | None" = None) -> dict:
    """{host: {run_id: {index: faults}}} for rounds flown before they were recorded; {}
    without a file."""
    try:
        return json.loads(Path(path or FAULT_BACKFILL).read_text(encoding="utf-8"))["hosts"]
    except FileNotFoundError:
        return {}


def games_in_log(lines, missions: "list[dict]") -> "dict[str, dict]":
    """{mission index: the game's figures for its match} off its session's log."""
    rounds = [dict(m) for m in missions]
    for line in lines:
        if "GAME STATS" not in line:
            continue
        stats, at = match_logged(line), line_time(_ANSI_RE.sub("", line))
        if stats is not None and at is not None:
            note_match(stats, at.timestamp(), rounds)
    return {str(m["index"]): m["game"] for m in rounds if m.get("game")}


def with_logged_games(known: dict, sessions, logs) -> dict:
    """`known` ({run_id: `games_in_log`'s}) and every session it lacks, off its log. A session
    whose own file holds the figures needs none, and one whose log is not here yet waits for a
    later load."""
    starts = [(start, path) for path in logs if (start := log_start(path)) is not None]
    found = dict(known)
    for data in sessions:
        run_id, missions = str(data.get("run_id", "")), data.get("missions") or []
        began = session_start(run_id)
        if began is None or not missions or run_id in found or any("game" in m for m in missions):
            continue
        path = next((p for start, p in starts
                     if abs((start - began).total_seconds()) <= LOG_MATCH_S), None)
        if path is not None:
            with open(path, encoding="utf-8", errors="replace") as fh:
                found[run_id] = games_in_log(fh, missions)
    return found


def write_game_backfill(hosts: dict) -> None:
    GAME_BACKFILL.parent.mkdir(parents=True, exist_ok=True)
    tmp = GAME_BACKFILL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"hosts": hosts}, sort_keys=True), encoding="utf-8")
    tmp.replace(GAME_BACKFILL)


def rows_from_stats(data: dict, faults: "dict | None" = None,
                    games: "dict | None" = None) -> "list[Round]":
    """One row per click-to-finish mission of a session's stats file, with its
    manual takeovers counted. `faults` is the session's backfill (ADR 265), and `games`
    its game figures off its log. None for a
    file from before the reader (no `round_performance` block): its rounds were never
    read, and counting them as unread would drag the read rate down."""
    if "round_performance" not in data:
        return []
    run_id = str(data["run_id"])
    base = {"account": account_of(run_id), **_string_tags(data.get("tags"))}
    rows = []
    for mission in data.get("missions") or []:
        if mission.get("outcome") != "click_to":
            continue
        start, duration = mission.get("start_ts"), mission.get("duration_s")
        if start is None or duration is None:
            continue
        perf = mission.get("performance") or {}
        game = mission.get("game") or (games or {}).get(str(mission["index"])) or {}
        rows.append(Round(
            run_id, int(mission["index"]),
            datetime.fromtimestamp(start, timezone.utc),
            datetime.fromtimestamp(start + duration, timezone.utc),
            perf.get("score"), perf.get("kills"), perf.get("deaths"), perf.get("assists"),
            data.get("wingman_version"),
            {**base, **_string_tags(mission.get("tags"))},     # a mission's own tags win
            int(mission.get("manual_takeover_count") or 0),
            **faults_of(mission, (faults or {}).get(str(mission["index"]))),
            avg_fps=game.get("avg_fps")))
    return rows


def with_team_tags(rows: "list[Round]", backfill: dict, host: str) -> "list[Round]":
    """ADR 258: the team, seat and party of each round flown before its session tagged them,
    off the backfill. A round that carries its own tags keeps them."""
    return [replace(r, tags={**r.tags, **team_rounds.round_tags(
        r.tags, backfill, host, r.run_id, r.mission_index)}) for r in rows]


def with_pairs(rows, within_s: float) -> "list[Round]":
    """ADR 258: `rows` with `pair` set on every seat's row of each round a team flew
    together, all its seats."""
    seats = [team_rounds.SeatRound(r.key, r.tags[team_rounds.TEAM], r.tags[team_rounds.SEAT],
                                   r.tags.get(team_rounds.PARTY, team_rounds.UNKNOWN),
                                   r.started_at.timestamp(), r.tags.get("account", ""),
                                   int(r.tags.get(team_rounds.SEATS, 2)))
             for r in rows if r.started_at is not None
             and team_rounds.TEAM in r.tags and team_rounds.SEAT in r.tags]
    names = {}
    for together in filter(team_rounds.whole, team_rounds.pair_rounds(seats, within_s)):
        run_id, index, _host = together[0].key
        names.update((seat.key, f"{run_id}:{index}") for seat in together)
    return [replace(r, pair=names.get(r.key)) for r in rows]


# -- the teams' standings (ADR 259) -------------------------------------------------

# The team_standings table's columns, in the order `standings` fills them.
STANDING_COLUMNS = (
    "team", "rounds", "left_out", "sessions",
    "score", "score_low", "score_high", "score_firm", "score_verdict",
    "leader", "member", "kills", "deaths", "assists",
    "adjusted", "adjusted_low", "adjusted_high", "adjusted_firm", "adjusted_verdict", "jets",
    "seats", "seat_score")
# VEDA's rounds in a jet outside a team before a team's round in it is jet-adjusted: the
# team_rounds view leaves `adjusted` NULL below it.
BASELINE_ROUNDS = 5
_TEAM_ROUNDS_SQL = ("SELECT row_to_json(t) FROM (\n"
                    "    SELECT team, session, leader_jet, member_jet, leader_baseline,\n"
                    "           member_baseline, leader_score, member_score, team_score,\n"
                    "           kills, deaths, assists, adjusted, seats\n"
                    "    FROM team_rounds ORDER BY started_at) t;\n")


def _by_session(rounds, figure: str) -> "list[list[float]]":
    """The rounds' `figure`, one list per leader's session, for session_compare."""
    groups: "dict[str, list[float]]" = {}
    for r in rounds:
        if r[figure] is not None:
            groups.setdefault(r["session"], []).append(float(r[figure]))
    return list(groups.values())


def _mean(rounds, figure: str) -> "float | None":
    values = [r[figure] for r in rounds if r[figure] is not None]
    return sum(values) / len(values) if values else None


def _verdicts(sessions: "dict[str, list]") -> "dict[str, str]":
    """Each team against the one with the highest mean, in session_compare's terms, from
    {team: its values by session}. Teams with no value are left out."""
    means = {team: session_compare.mean_interval(groups).mean
             for team, groups in sessions.items() if groups}
    if not means:
        return {}
    top = max(means, key=means.get)
    words = {"lower": f"lower than {top}", "no change shown": f"no difference from {top} shown"}
    out = {}
    for team in means:
        if team != top:
            shown = session_compare.verdict(
                session_compare.difference(sessions[team], sessions[top]))
            out[team] = words.get(shown, shown)
    beaten = bool(out) and all(v == words["lower"] for v in out.values())
    out[top] = "best" if beaten else "leads, not shown to be best"
    return out


def _jets(flown) -> str:
    """The jets a team flew together, the most flown first, with their rounds."""
    pairs: "dict[tuple, int]" = {}
    for r in flown:
        key = (r["leader_jet"] or "not read", r["member_jet"] or "not read")
        pairs[key] = pairs.get(key, 0) + 1
    return "; ".join(f"{a} and {b} ({n})"
                     for (a, b), n in sorted(pairs.items(), key=lambda p: -p[1]))


def _no_baseline(rounds) -> str:
    """Why none of a team's rounds could be jet-adjusted, naming the jets."""
    jets = {r[f"{seat}_jet"] or "a jet not read" for r in rounds
            for seat in ("leader", "member") if r[f"{seat}_baseline"] < BASELINE_ROUNDS}
    return f"no baseline for {', '.join(sorted(jets))}"


def standings(rounds: "list[dict]", teams=()) -> "list[dict]":
    """One STANDING_COLUMNS row per team from `team_rounds` rows, the highest score a seat
    first; `teams` are listed even with no round. A round counts when every seat's score
    was read and none was taken over. Every interval and verdict resamples the leader's
    whole sessions (wingman/session_compare.py), as `make team-report`'s team total does.
    `score` and `adjusted` add the seats up, and the verdicts compare them a seat, so that a
    team of three does not lead for its third seat (ADR 267)."""
    flown = {team: [] for team in sorted({*teams, *(r["team"] for r in rounds)})}
    for r in rounds:
        flown[r["team"]].append({**r, **{f"seat_{figure}": None if r[figure] is None
                                         else r[figure] / r["seats"]
                                         for figure in ("team_score", "adjusted")}})
    scores = {team: _by_session(rs, "team_score") for team, rs in flown.items()}
    adjusted = {team: _by_session(rs, "adjusted") for team, rs in flown.items()}
    score_verdicts, adjusted_verdicts = (
        _verdicts({team: _by_session(rs, figure) for team, rs in flown.items()})
        for figure in ("seat_team_score", "seat_adjusted"))
    out = []
    for team, all_rounds in flown.items():
        counted = [r for r in all_rounds if r["team_score"] is not None]
        fitted = [r for r in counted if r["adjusted"] is not None]
        score = session_compare.mean_interval(scores[team])
        adj = session_compare.mean_interval(adjusted[team])
        if not counted:
            adjusted_verdict = "no rounds yet"
        elif not fitted:
            adjusted_verdict = _no_baseline(counted)
        else:
            adjusted_verdict = adjusted_verdicts[team] + (
                f" ({len(fitted)} of {len(counted)} rounds)" if len(fitted) < len(counted) else "")
        out.append(dict(zip(STANDING_COLUMNS, (
            team, len(counted), len(all_rounds) - len(counted), len(scores[team]),
            *((score.mean, score.low, score.high, score.firm) if score else (None, None, None, False)),
            score_verdicts.get(team, "no rounds yet"),
            *(_mean(counted, f) for f in ("leader_score", "member_score", "kills", "deaths",
                                          "assists")),
            *((adj.mean, adj.low, adj.high, adj.firm) if adj else (None, None, None, False)),
            adjusted_verdict, _jets(counted), max((r["seats"] for r in counted), default=2),
            _mean(counted, "seat_team_score")), strict=True)))
    return sorted(out, key=lambda s: (s["score"] is None, -(s["seat_score"] or 0.0), s["team"]))


def standings_script(rows: "list[dict]") -> str:
    """One transaction that replaces the team_standings table with `rows`."""
    text = _csv([s[c] for c in STANDING_COLUMNS] for s in rows)
    # A team with no round yet has flown no jets, "", which csv would load as NULL.
    return ("BEGIN;\nDELETE FROM team_standings;\n"
            f"COPY team_standings ({', '.join(STANDING_COLUMNS)}) FROM STDIN "
            "WITH (FORMAT csv, FORCE_NOT_NULL (jets));\n"
            f"{text}\\.\nCOMMIT;\n")


def rank_teams(cfg: dict, compose: "list[str]") -> str:
    """Work the standings out from the rounds just loaded and store them. The ingest's
    words for them."""
    rounds = [json.loads(line) for line in psql(_TEAM_ROUNDS_SQL, compose).splitlines() if line]
    rows = standings(rounds, (cfg.get("teams") or {}).get("roster") or {})
    psql(standings_script(rows), compose)
    return ", ".join(f"{s['team']} {s['score']:.0f} over {s['rounds']}" if s["rounds"]
                     else f"{s['team']} no rounds" for s in rows) or "none"


# -- the regression watch (ADR 265) ---------------------------------------------------

# Each figure watched, a round, and whether more of it is worse.
WATCHED = {"score": False, "kills": False, "deaths": True, "crashes": True,
           "slow_spells": True, "arena_exits": True}
# Each host's newest days against the days before them.
RECENT_DAYS, BEFORE_DAYS = 3, 14
# ADR 255 D2's weight, in rounds, toward the mean of every jet.
JET_WEIGHT = 5
# Under this many expected and seen, a count is too rare for resampling to judge: a recent
# stretch with none would resample to none every time and pass for an improvement.
RARE_EVENTS = 5
WATCH_DRAWS = 2000
REGRESSION_COLUMNS = ("host", "figure", "recent", "before", "change", "low", "high", "firm",
                      "verdict", "recent_rounds", "recent_sessions", "before_rounds",
                      "recent_from")
_WATCH_SQL = ("SELECT row_to_json(t) FROM (\n"
              "    SELECT host, run_id, jet, extract(epoch FROM ended_at) AS ended, "
              f"{', '.join(WATCHED)}\n"
              "    FROM (SELECT *, max(ended_at) OVER (PARTITION BY host) AS newest\n"
              "          FROM rounds WHERE manual_takeovers = 0) r\n"
              "    LEFT JOIN jet_names ON spelling = tags->>'jet'\n"
              f"    WHERE ended_at > newest - interval '{RECENT_DAYS + BEFORE_DAYS} days') t;\n")


def _less_the_jet(rounds, figure: str, before) -> "list[list[float]]":
    """`figure` less what the round's jet did in the `before` rounds, by session. A jet flown
    little then is pulled toward every jet's mean, and one not flown takes it."""
    mean = sum(r[figure] for r in before) / len(before)
    by_jet: "dict[str, list[float]]" = {}
    for r in before:
        if r["jet"]:
            by_jet.setdefault(r["jet"], []).append(r[figure])
    usual = {jet: (sum(v) + JET_WEIGHT * mean) / (len(v) + JET_WEIGHT)
             for jet, v in by_jet.items()}
    groups: "dict[str, list[float]]" = {}
    for r in rounds:
        groups.setdefault(r["run_id"], []).append(r[figure] - usual.get(r["jet"], mean))
    return list(groups.values())


def regressions(rounds: "list[dict]") -> "list[dict]":
    """One REGRESSION_COLUMNS row per host and figure: the host's last RECENT_DAYS of rounds
    against the BEFORE_DAYS before, jet for jet, whole sessions resampled
    (wingman/session_compare.py). `before` is what the same jets would have done then."""
    out = []
    for host in sorted({r["host"] for r in rounds}):
        flown = [r for r in rounds if r["host"] == host]
        start = max(r["ended"] for r in flown) - RECENT_DAYS * 86400.0
        for figure, more_is_worse in WATCHED.items():
            read = [r for r in flown if r[figure] is not None]
            recent = [r for r in read if r["ended"] > start]
            before = [r for r in read if r["ended"] <= start]
            row = dict.fromkeys(REGRESSION_COLUMNS)
            row.update(host=host, figure=figure, firm=False, recent_rounds=len(recent),
                       recent_sessions=len({r["run_id"] for r in recent}),
                       before_rounds=len(before), verdict="nothing to compare",
                       recent_from=datetime.fromtimestamp(start, timezone.utc))
            if recent:
                row["recent"] = _mean(recent, figure)
            if recent and before:
                diff = session_compare.difference(_less_the_jet(recent, figure, before),
                                                  _less_the_jet(before, figure, before),
                                                  draws=WATCH_DRAWS)
                expected = _mean(before, figure) * len(recent)
                shown = session_compare.verdict(diff)
                if max(expected, sum(r[figure] for r in recent)) < RARE_EVENTS:
                    shown = "too rare to say"
                elif shown in ("higher", "lower"):
                    shown = "worse" if (shown == "higher") == more_is_worse else "better"
                row.update(before=row["recent"] - diff.mean, change=diff.mean, low=diff.low,
                           high=diff.high, firm=diff.firm, verdict=shown)
            out.append(row)
    return out


def regressions_script(rows: "list[dict]") -> str:
    """One transaction that replaces the regressions table with `rows`."""
    text = _csv([r[c] for c in REGRESSION_COLUMNS] for r in rows)
    return ("BEGIN;\nDELETE FROM regressions;\n"
            f"COPY regressions ({', '.join(REGRESSION_COLUMNS)}) FROM STDIN WITH (FORMAT csv);\n"
            f"{text}\\.\nCOMMIT;\n")


def watch_regressions(compose: "list[str]") -> str:
    """Compare each host's newest rounds with those before, from the rounds just loaded, and
    store it. The ingest's words for what got worse."""
    rows = regressions([json.loads(line) for line in psql(_WATCH_SQL, compose).splitlines() if line])
    psql(regressions_script(rows), compose)
    return ", ".join(f"{r['figure']} worse on {r['host']}" for r in rows
                     if r["verdict"] == "worse") or "none shown"


def rankings_from_stats(data: dict) -> "list[Ranking]":
    """One row per reading of the squadron leaderboard in a stats file (ADR 166)."""
    run_id = str(data.get("run_id", ""))
    tags = {"account": account_of(run_id), **_string_tags(data.get("tags"))}
    return [Ranking(run_id, datetime.fromtimestamp(r["ts"], timezone.utc), int(r["rank"]),
                    int(r["trophies"]), tags)
            for r in data.get("squadron_rankings") or []
            if r.get("ts") is not None and r.get("rank") is not None]


@dataclass(frozen=True)
class Timing:
    """One row of the `run_timings` table: one figure of a session's run file."""

    run_id: str
    figure: str                         # a crop name, or REACTION
    started_at: datetime
    ended_at: "datetime | None"
    wingman_version: "str | None"
    n: int
    mean: "float | None" = None
    p50: "float | None" = None
    p95: "float | None" = None
    p99: "float | None" = None
    tags: dict = field(default_factory=dict)
    host: str = VEDA_HOST


def _seconds(block: dict, key: str) -> "float | None":
    value = block.get(key)
    return float(value) if isinstance(value, (int, float)) else None


def timings_from_run(data: dict) -> "list[Timing]":
    """One row per crop in a run file's `ocr_crops`, and one for its `reaction`,
    each with its sample count and its mean and percentiles in seconds. A figure
    with no samples gives no row: its mean of 0 is not a time. Tagged with the
    session's account, as its rounds are, and the host that ran it when the file
    names one. None for a file without a run_id or a start."""
    run_id, start = data.get("run_id"), data.get("start_ts")
    if not run_id or not isinstance(start, (int, float)):
        return []
    run_id = str(run_id)
    end = data.get("end_ts")
    host = (data.get("host") or {}).get("hostname")
    tags = {"account": account_of(run_id)} | ({"host": str(host)} if host else {})
    figures = dict((data.get("ocr_crops") or {}).items())
    figures[REACTION] = data.get(REACTION) or {}
    rows = []
    for name, block in figures.items():
        n = int(block.get("n") or 0) if isinstance(block, dict) else 0
        if n <= 0:
            continue
        rows.append(Timing(
            run_id, str(name), datetime.fromtimestamp(start, timezone.utc),
            datetime.fromtimestamp(end, timezone.utc) if isinstance(end, (int, float)) else None,
            str(data["version"]) if data.get("version") else None, n,
            _seconds(block, "mean"), _seconds(block, "p50"), _seconds(block, "p95"),
            _seconds(block, "p99"), tags))
    return rows


@dataclass(frozen=True)
class Card:
    """One row of the `session_cards` table: a run file's machine card (Design 023)."""

    run_id: str
    host: str
    started_at: datetime
    ended_at: "datetime | None"
    wingman_version: "str | None"
    card: dict = field(default_factory=dict)
    tick: "dict | None" = None


def card_from_run(data: dict, host: str) -> "Card | None":
    """The run file's `host` block and `tick` summary as a card row. None for a file
    without a run_id, a start or a host block."""
    run_id, start, card = data.get("run_id"), data.get("start_ts"), data.get("host")
    if not run_id or not isinstance(start, (int, float)) or not isinstance(card, dict):
        return None
    end = data.get("end_ts")
    tick = data.get("tick") if isinstance(data.get("tick"), dict) else None
    return Card(str(run_id), host, datetime.fromtimestamp(start, timezone.utc),
                datetime.fromtimestamp(end, timezone.utc) if isinstance(end, (int, float)) else None,
                str(data["version"]) if data.get("version") else None, card, tick)


def run_host(data: dict) -> "str | None":
    """The host a run file says ran it: its fleet name, else its hostname; None when it
    names neither (a run file from before ADR 095)."""
    block = data.get("host") if isinstance(data.get("host"), dict) else {}
    name = block.get("fleet_name") or block.get("hostname")
    return str(name).split(".")[0].lower() if name else None


def with_host(items: list, host: str) -> list:
    """`items` (rows of any table) with `host` set, and in `tags.host` where they have tags."""
    out = []
    for item in items:
        changes = {"host": host}
        if hasattr(item, "tags"):
            changes["tags"] = {**item.tags, "host": host}
        out.append(replace(item, **changes))
    return out


@dataclass(frozen=True)
class Source:
    """One host's folders: VEDA's own, or a peer's under fleet/<host>/ (Design 023)."""

    host: str
    stats_dirs: tuple
    logs_dir: Path
    current_log: "Path | None" = None     # a peer's live log never leaves the peer


def sources(fleet_dir: Path = None) -> "list[Source]":
    """VEDA's folders, then each peer's that `make fleet-pull` filled."""
    fleet_dir = FLEET_DIR if fleet_dir is None else fleet_dir
    found = [Source(VEDA_HOST, STATS_DIRS, LOGS_DIR, CURRENT_LOG)]
    if Path(fleet_dir).is_dir():
        for d in sorted(Path(fleet_dir).iterdir()):
            if (d.is_dir() and HOST_NAME.match(d.name) and d.name != VEDA_HOST
                    and d.name not in RESERVED_HOST_NAMES):
                found.append(Source(d.name, (d / "performance",), d / "logs"))
    return found


def foreign_run_ids(runs, host: str) -> "dict[str, str]":
    """run_id -> the other host its run file names, for each run file in a host's
    folders that names another host. Its session is skipped, so a misplaced file is
    never charted under the wrong machine."""
    return {str(d.get("run_id")): named for d in runs
            if d.get("run_id") and (named := run_host(d)) not in (None, host)}


# -- rows from a log --------------------------------------------------------------

def line_time(line: str) -> "datetime | None":
    """A log line's time, read in the operator's time zone."""
    m = _STAMP_RE.match(line)
    if m is None:
        return None
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(
        microsecond=int(m.group(2)) * 1000, tzinfo=TZ)


def session_start(run_id: str) -> "datetime | None":
    """When a session started, from its run_id (`YYYYmmdd_HHMMSS…`)."""
    if not _RUN_ID_RE.match(run_id):
        return None
    return datetime.strptime(run_id[:15], "%Y%m%d_%H%M%S").replace(tzinfo=TZ)


def log_run_id(start: datetime) -> str:
    return start.strftime("%Y%m%d_%H%M%S") + "_log"


def rows_from_log(lines, run_id: str) -> "list[Round]":
    """One row per `ROUND PERFORMANCE` line of a log, read or not, at the line's
    time, tagged `source: log`, and with the `account` of the run_id that
    PerformanceTracker's start or run-file line names; a log with neither names
    no account (a run_id without a suffix is the main prefix). A line with no
    `Game state: … → GAME_END_B` line since the last GAME_END_B exit, or since the
    last line counted, is not a round: a second click-through of the same end
    screens logged it (Design 018, open question 4). Each `→ GAME_BATTLE_MANUAL`
    line in a round is one of its manual takeovers (operator, 2026-10-29). A
    `JET NAME:` line gives the rounds after it their `jet`, until the next one
    (ADR 167)."""
    rows = []
    at_end = False
    takeovers = 0
    account = None
    jet = None
    for raw in lines:
        if ("GAME_END_B" not in raw and "ROUND PERFORMANCE" not in raw
                and "GAME_BATTLE_MANUAL" not in raw and _RUN_FILE not in raw
                and _RUN_ID_LINE not in raw and _JET_NAME not in raw):
            continue
        line = _ANSI_RE.sub("", raw)
        named = _named_run_id(line)
        if named:
            account = account_of(named)
            continue
        if _JET_NAME in line:
            read_jet = _JET_NAME_RE.search(line)
            jet = read_jet.group(1) if read_jet else None
            continue
        if _TO_MANUAL_RE.search(line):
            takeovers += 1
            continue
        if _FROM_END in line:
            at_end = False
            takeovers = 0
            continue
        if _TO_END_RE.search(line):
            at_end = True
            continue
        read = _READ_RE.search(line)
        if read is None and _UNREAD not in line:
            continue                    # the shadow page checks, a failed read's traceback
        when = line_time(line)
        if not at_end or when is None:
            continue
        at_end = False
        figures = tuple(int(g) for g in read.groups()) if read else (None, None, None, None)
        tags = {"source": "log"} | ({"jet": jet} if jet else {})
        rows.append(Round(run_id, len(rows), None, when, *figures, None, tags, takeovers))
        takeovers = 0
    if account is None:
        return rows
    return [replace(r, tags={**r.tags, "account": account}) for r in rows]


def rankings_from_log(lines, run_id: str) -> "list[Ranking]":
    """One row per `SQUADRON RANKING: rank N, trophies T` line of a log, tagged
    `source: log`, with the account its run-file line names, as for its rounds."""
    readings = []
    account = None
    for raw in lines:
        if _RANKING not in raw and _RUN_FILE not in raw and _RUN_ID_LINE not in raw:
            continue
        line = _ANSI_RE.sub("", raw)
        named = _named_run_id(line)
        if named:
            account = account_of(named)
            continue
        m = _RANKING_RE.search(line)
        when = line_time(line)
        if m and when is not None:
            readings.append((when, int(m.group(1)), int(m.group(2).replace(",", ""))))
    tags = {"source": "log"} | ({"account": account} if account else {})
    return [Ranking(run_id, when, rank, trophies, tags) for when, rank, trophies in readings]


@dataclass(frozen=True)
class ResourceSample:
    """One row of the `resource_samples` table: a `RESOURCE elapsed=…` line."""

    session_start: datetime
    elapsed_s: int
    at: datetime
    figures: dict = field(default_factory=dict)     # RESOURCE_FIGURES name -> value or None
    host: str = VEDA_HOST


@dataclass(frozen=True)
class ResourceSession:
    """One row of the `resource_sessions` table: what a log says of its session
    besides the samples."""

    session_start: datetime
    run_id: "str | None" = None
    verdict: "str | None" = None
    trim_released_mb: "int | None" = None
    # True once nothing more can be written to the log: it was rotated, or the
    # session wrote its run file. A complete session's log is not read again.
    complete: bool = False
    tags: dict = field(default_factory=dict)
    host: str = VEDA_HOST


def _figure(name: str, text: str):
    if text == "n/a":
        return None
    try:
        return float(text) if name in _FLOAT_FIGURES else int(text)
    except ValueError:
        return None


def _sample_figures(rest: str) -> dict:
    pairs = dict(_PAIR_RE.findall(rest))
    loads = pairs.pop("load", "").split("/")
    loads += ["n/a"] * (3 - len(loads))
    pairs.update(load1=loads[0], load5=loads[1], load15=loads[2])
    return {name: _figure(name, pairs.get(name, "n/a")) for name in RESOURCE_FIGURES}


def resources_from_log(lines, session_start: datetime, finished: bool = False
                       ) -> "tuple[list[ResourceSample], ResourceSession | None]":
    """A log's resource samples, one per `RESOURCE elapsed=…` line at the line's
    time, and its session row: the run_id its run-file line names, the account
    of the run_id its start or run-file line names, the session-end VERDICT, and
    how much STANDBY's malloc_trim gave back. No session row for a log without a
    sample. `finished`: the log was rotated, so the session is over even without a
    run-file line (a killed session)."""
    samples: "list[ResourceSample]" = []
    run_id = started_as = verdict = trim = None
    in_summary = False
    for raw in lines:
        if ("RESOURCE" not in raw and _VERDICT not in raw and _RUN_FILE not in raw
                and _RUN_ID_LINE not in raw and "malloc_trim" not in raw):
            continue
        line = _ANSI_RE.sub("", raw).rstrip("\n")
        sample = _RESOURCE_RE.search(line)
        if sample:
            when = line_time(line)
            if when is not None:
                samples.append(ResourceSample(session_start, int(sample.group(1)), when,
                                              _sample_figures(sample.group(2))))
            continue
        if _SUMMARY in line:
            in_summary = True
            continue
        if in_summary and line.lstrip().startswith(_VERDICT):
            verdict = line.split(_VERDICT, 1)[1].strip()
            in_summary = False
            continue
        named = _RUN_FILE_RE.search(line)
        if named:
            run_id = named.group(1)
            continue
        started = _RUN_ID_LINE_RE.search(line)
        if started:
            started_as = started.group(1)
            continue
        trimmed = _TRIM_RE.search(line)
        if trimmed:
            trim = int(trimmed.group(1))
    if not samples:
        return [], None
    named = run_id or started_as
    tags = {"account": account_of(named)} if named else {}
    return samples, ResourceSession(session_start, run_id, verdict, trim,
                                    finished or run_id is not None, tags)


def logs_for_resources(rotated, current: "Path | None", complete_starts
                       ) -> "list[tuple[Path, datetime, bool]]":
    """(log, its session's start, whether it is finished) for each log whose
    resource samples may not all be loaded yet: every rotated log whose session is
    not loaded as complete, and the current log, which is always read."""
    done = {int(s.timestamp()) for s in complete_starts}
    found = []
    for path in rotated:
        start = log_start(path)
        if start is not None and int(start.timestamp()) not in done:
            found.append((path, start, True))
    if current is not None:
        start = log_start(current)
        if start is not None:
            found.append((current, start, False))
    return found


def log_start(path: Path) -> "datetime | None":
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return line_time(fh.readline())
    except OSError:
        return None


def loaded_starts(run_ids) -> "list[datetime]":
    """The starts of the table's sessions that came from a stats file. One
    rebuilt from its log is left out, so its log is read again and the upsert
    gives its rows what a later reader finds there."""
    return [s for s in (session_start(r) for r in run_ids if not r.endswith("_log")) if s]


def logs_to_rebuild(paths, known_starts) -> "list[tuple[Path, datetime]]":
    """The logs of sessions with no stats file and not in the table yet: each log
    whose first line is not within LOG_MATCH_S of a known session's start."""
    found = []
    for path in paths:
        start = log_start(path)
        if start is None:
            continue
        if any(abs((start - known).total_seconds()) <= LOG_MATCH_S for known in known_starts):
            continue
        found.append((path, start))
    return found


# -- the change log ---------------------------------------------------------------

def load_changes(text: str) -> "list[tuple[datetime, str, str | None]]":
    """grafana/changes.yaml's entries as (at, label, ref). Each needs a label and a
    time with its UTC offset."""
    entries = yaml.safe_load(text) or []
    changes = []
    for n, entry in enumerate(entries, 1):
        at, label = entry.get("at"), entry.get("label")
        if isinstance(at, str):
            at = datetime.fromisoformat(at)
        if not isinstance(at, datetime) or at.tzinfo is None:
            raise ValueError(f"changes.yaml entry {n}: `at` needs a time with its UTC offset")
        if not label:
            raise ValueError(f"changes.yaml entry {n}: `label` is missing")
        changes.append((at, str(label), str(entry["ref"]) if entry.get("ref") else None))
    return changes


# -- the load ---------------------------------------------------------------------

def _csv_value(value) -> str:
    if value is None:
        return ""                       # an unquoted empty field is NULL to COPY … csv
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    return str(value)


def _csv(records) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for record in records:
        writer.writerow([_csv_value(v) for v in record])
    return buf.getvalue()


def rounds_csv(rows) -> str:
    """The rows as COPY … (FORMAT csv) input, in COLUMNS order."""
    return _csv((r.run_id, r.mission_index, r.started_at, r.ended_at, r.score, r.kills,
                 r.deaths, r.assists, r.wingman_version, r.tags, r.manual_takeovers, r.host,
                 r.pair, r.crashes, r.slow_spells, r.slow_s, r.arena_exits, r.avg_fps)
                for r in rows)


def changes_csv(changes) -> str:
    return _csv(changes)


def rankings_csv(rankings) -> str:
    """The squadron readings as COPY … (FORMAT csv) input, in RANKING_COLUMNS order."""
    return _csv((r.run_id, r.read_at, r.rank, r.trophies, r.tags, r.host) for r in rankings)


def resources_csv(samples) -> str:
    """The resource samples as COPY … (FORMAT csv) input, in RESOURCE_COLUMNS order."""
    return _csv((s.session_start, s.elapsed_s, s.at, *(s.figures.get(n) for n in RESOURCE_FIGURES),
                 s.host) for s in samples)


def sessions_csv(sessions) -> str:
    """The resource sessions as COPY … (FORMAT csv) input, in SESSION_COLUMNS order."""
    return _csv((s.session_start, s.run_id, s.verdict, s.trim_released_mb,
                 "true" if s.complete else "false", s.tags, s.host) for s in sessions)


def timings_csv(timings) -> str:
    """The run timings as COPY … (FORMAT csv) input, in TIMING_COLUMNS order."""
    return _csv((t.run_id, t.figure, t.started_at, t.ended_at, t.wingman_version, t.n,
                 t.mean, t.p50, t.p95, t.p99, t.host, t.tags) for t in timings)


def cards_csv(cards) -> str:
    """The machine cards as COPY … (FORMAT csv) input, in CARD_COLUMNS order."""
    return _csv((c.run_id, c.host, c.started_at, c.ended_at, c.wingman_version, c.card,
                 c.tick) for c in cards)


def _upsert(table: str, columns, key, text: str) -> str:
    """COPY `text` into a temporary copy of `table`, then upsert it on the `key`
    columns, printing how many rows were new."""
    cols = ", ".join(columns)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in columns if c not in key)
    return (
        f"CREATE TEMP TABLE incoming_{table} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP;\n"
        f"COPY incoming_{table} ({cols}) FROM STDIN WITH (FORMAT csv);\n"
        f"{text}\\.\n"
        "WITH loaded AS (\n"
        f"    INSERT INTO {table} ({cols}) SELECT {cols} FROM incoming_{table}\n"
        f"    ON CONFLICT ({', '.join(key)}) DO UPDATE SET {updates}\n"
        "    RETURNING (xmax = 0) AS inserted)\n"
        "SELECT count(*) FILTER (WHERE inserted) FROM loaded;\n")


def load_script(rows_text: str, changes_text: str, rankings_text: str = "",
                resources_text: str = "", sessions_text: str = "",
                timings_text: str = "", cards_text: str = "") -> str:
    """One transaction: the rows into a temporary table, then upserted by (run_id,
    mission_index, host), which prints how many were new; the squadron readings
    the same way by (run_id, read_at, host), the resource samples by
    (session_start, elapsed_s, host), their sessions by (session_start, host), the
    run timings by (run_id, figure, host) and the machine cards by (run_id, host);
    the `changes` table replaced by the change log. A round, a reading, a sample,
    a timing or a card is never deleted."""
    cols = ", ".join(COLUMNS)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS if c not in ROUND_KEY)
    rcols = ", ".join(RANKING_COLUMNS)
    rupdates = ", ".join(f"{c} = EXCLUDED.{c}" for c in RANKING_COLUMNS if c not in RANKING_KEY)
    return (
        "BEGIN;\n"
        "CREATE TEMP TABLE incoming (LIKE rounds INCLUDING DEFAULTS) ON COMMIT DROP;\n"
        f"COPY incoming ({cols}) FROM STDIN WITH (FORMAT csv);\n"
        f"{rows_text}\\.\n"
        "WITH loaded AS (\n"
        f"    INSERT INTO rounds ({cols}) SELECT {cols} FROM incoming\n"
        f"    ON CONFLICT ({', '.join(ROUND_KEY)}) DO UPDATE SET {updates}\n"
        "    RETURNING (xmax = 0) AS inserted)\n"
        "SELECT count(*) FILTER (WHERE inserted) FROM loaded;\n"
        "CREATE TEMP TABLE incoming_rankings (LIKE squadron_rankings INCLUDING DEFAULTS)"
        " ON COMMIT DROP;\n"
        f"COPY incoming_rankings ({rcols}) FROM STDIN WITH (FORMAT csv);\n"
        f"{rankings_text}\\.\n"
        "WITH loaded AS (\n"
        f"    INSERT INTO squadron_rankings ({rcols}) SELECT {rcols} FROM incoming_rankings\n"
        f"    ON CONFLICT ({', '.join(RANKING_KEY)}) DO UPDATE SET {rupdates}\n"
        "    RETURNING (xmax = 0) AS inserted)\n"
        "SELECT count(*) FILTER (WHERE inserted) FROM loaded;\n"
        + _upsert("resource_samples", RESOURCE_COLUMNS, RESOURCE_KEY, resources_text)
        + _upsert("resource_sessions", SESSION_COLUMNS, SESSION_KEY, sessions_text)
        + _upsert("run_timings", TIMING_COLUMNS, TIMING_KEY, timings_text)
        + _upsert("session_cards", CARD_COLUMNS, CARD_KEY, cards_text)
        + "DELETE FROM changes;\n"
        "COPY changes (at, label, ref) FROM STDIN WITH (FORMAT csv);\n"
        f"{changes_text}\\.\n"
        "COMMIT;\n")


def _compose(project: "str | None", env_file: "str | None") -> "list[str]":
    args = ["docker", "compose", "-f", str(COMPOSE)]
    if project:
        args += ["-p", project]
    if env_file:
        args += ["--env-file", env_file]
    return args


def psql(sql: str, compose: "list[str]") -> str:
    """Run `sql` through psql in the stack's Postgres container, as the superuser
    that owns the tables; its unaligned, tuples-only output."""
    result = subprocess.run(
        compose + ["exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-q", "-t", "-A",
                   "-U", "postgres", "-d", "wingman"],
        input=sql, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"psql failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout


def read_stats(dirs) -> "list[dict]":
    sessions = []
    for directory in dirs:
        for path in sorted(Path(directory).glob("run_*_stats.json")):
            try:
                sessions.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                print(f"round-scores: skipping {path}: {exc}", file=sys.stderr)
    return sessions


def read_runs(dirs) -> "list[dict]":
    """PerformanceTracker's run files: `run_*.json`, not the `_stats.json` beside them."""
    runs = []
    for directory in dirs:
        for path in sorted(Path(directory).glob("run_*.json")):
            if path.name.endswith("_stats.json"):
                continue
            try:
                runs.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                print(f"round-scores: skipping {path}: {exc}", file=sys.stderr)
    return runs


def _db_state(tokens) -> "tuple[dict, dict]":
    """(host -> starts of its sessions loaded from a stats file, host -> starts of
    its resource sessions loaded complete), from the first psql call's tokens:
    `<host>|<run_id>` and `resource-complete:<host>|<epoch>`."""
    known: "dict[str, list[datetime]]" = {}
    complete: "dict[str, list[datetime]]" = {}
    for token in tokens:
        if token.startswith(_COMPLETE_TOKEN):
            host, _sep, epoch = token[len(_COMPLETE_TOKEN):].partition("|")
            if epoch.isdigit():
                complete.setdefault(host, []).append(
                    datetime.fromtimestamp(int(epoch), timezone.utc))
        else:
            host, _sep, run_id = token.partition("|")
            if run_id:
                known.setdefault(host, []).extend(loaded_starts([run_id]))
    return known, complete


def ingest(dry_run: bool = False, project: "str | None" = None,
           env_file: "str | None" = None) -> int:
    compose = _compose(project, env_file)
    known_db: "dict[str, list[datetime]]" = {}
    complete_db: "dict[str, list[datetime]]" = {}
    if not dry_run:
        out = psql(SCHEMA.read_text(encoding="utf-8")
                   + "\nSELECT DISTINCT host || '|' || run_id FROM rounds;\n"
                   f"SELECT '{_COMPLETE_TOKEN}' || host || '|' || "
                   "floor(extract(epoch FROM session_start))::bigint\n"
                   "FROM resource_sessions WHERE complete;\n", compose)
        known_db, complete_db = _db_state(out.split())

    rows: "dict[tuple, Round]" = {}
    rankings: "dict[tuple, Ranking]" = {}
    samples: "dict[tuple, ResourceSample]" = {}
    resource_sessions: "dict[tuple, ResourceSession]" = {}
    timings: "dict[tuple, Timing]" = {}
    cards: "dict[tuple, Card]" = {}
    from_stats = from_logs = 0
    backfill = team_rounds.read_backfill()
    faults = read_fault_backfill()
    games_known = read_fault_backfill(GAME_BACKFILL)
    games = {}
    per_host: "dict[str, int]" = {}
    for src in sources():
        runs = read_runs(src.stats_dirs)
        foreign = foreign_run_ids(runs, src.host)
        for run_id, named in sorted(foreign.items()):
            print(f"round-scores: skipping {run_id} under {src.host}: its run file names "
                  f"{named}", file=sys.stderr)
        sessions = [d for d in read_stats(src.stats_dirs)
                    if str(d.get("run_id", "")) not in foreign]
        before = len(rows)
        rotated = sorted(src.logs_dir.glob("wingman_*.log")) if src.logs_dir.is_dir() else []
        games[src.host] = with_logged_games(games_known.get(src.host, {}), sessions, rotated)
        for data in sessions:
            run_id = str(data.get("run_id"))
            session_rows = with_team_tags(with_host(rows_from_stats(
                data, faults.get(src.host, {}).get(run_id), games[src.host].get(run_id)),
                                                    src.host), backfill, src.host)
            from_stats += bool(session_rows)
            rows.update((r.key, r) for r in session_rows)
            rankings.update(((r.run_id, r.read_at, r.host), r)
                            for r in with_host(rankings_from_stats(data), src.host))

        # LOG_ACCOUNTS names VEDA's sessions only.
        def accounts(items, run_id, host=src.host):
            return with_log_account(items, run_id) if host == VEDA_HOST else items

        known = [s for s in (session_start(str(d.get("run_id", ""))) for d in sessions) if s]
        known += known_db.get(src.host, [])
        for path, start in logs_to_rebuild(rotated, known):
            run_id = log_run_id(start)
            with open(path, encoding="utf-8", errors="replace") as fh:
                log_rows = with_host(accounts(rows_from_log(fh, run_id), run_id), src.host)
            with open(path, encoding="utf-8", errors="replace") as fh:
                rankings.update(((r.run_id, r.read_at, r.host), r) for r in
                                with_host(accounts(rankings_from_log(fh, run_id), run_id),
                                          src.host))
            from_logs += bool(log_rows)
            rows.update((r.key, r) for r in log_rows)
        per_host[src.host] = len(rows) - before

        current = src.current_log if src.current_log and src.current_log.exists() else None
        for path, start, finished in logs_for_resources(rotated, current,
                                                        complete_db.get(src.host, [])):
            with open(path, encoding="utf-8", errors="replace") as fh:
                log_samples, log_session = resources_from_log(fh, start, finished)
            samples.update(((s.session_start, s.elapsed_s, s.host), s)
                           for s in with_host(log_samples, src.host))
            if log_session is not None:
                (session_row,) = with_host(accounts([log_session], log_run_id(start)), src.host)
                resource_sessions[(start, src.host)] = session_row

        for data in runs:
            if str(data.get("run_id")) in foreign:
                continue
            timings.update(((t.run_id, t.figure, t.host), t)
                           for t in with_host(timings_from_run(data), src.host))
            card = card_from_run(data, src.host)
            if card is not None:
                cards[(card.run_id, card.host)] = card

    if not dry_run and games != games_known:
        write_game_backfill({**games_known, **games})
    changes = load_changes(CHANGES.read_text(encoding="utf-8"))
    cfg = merged_config()
    ordered = sorted(with_pairs(rows.values(), pair_within_s(cfg)),
                     key=lambda r: (r.ended_at, r.run_id, r.mission_index, r.host))
    read = [r for r in ordered if r.score is not None]
    new = "none loaded (dry run)"
    if not dry_run:
        out = psql(load_script(rounds_csv(ordered), changes_csv(changes),
                               rankings_csv(sorted(rankings.values(),
                                                   key=lambda r: (r.read_at, r.run_id, r.host))),
                               resources_csv(sorted(samples.values(),
                                                    key=lambda s: (s.session_start, s.elapsed_s,
                                                                   s.host))),
                               sessions_csv(sorted(resource_sessions.values(),
                                                   key=lambda s: (s.session_start, s.host))),
                               timings_csv(sorted(timings.values(),
                                                  key=lambda t: (t.started_at, t.run_id, t.figure,
                                                                 t.host))),
                               cards_csv(sorted(cards.values(),
                                                key=lambda c: (c.started_at, c.run_id, c.host)))),
                   compose)
        counts = [line for line in out.split() if line.isdigit()] + ["?"] * 6
        new = (f"{counts[0]} new rows, {counts[1]} new squadron readings, "
               f"{counts[2]} new resource samples, {counts[4]} new run timings, "
               f"{counts[5]} new machine cards; team scores: {rank_teams(cfg, compose)}; "
               f"regressions: {watch_regressions(compose)}")
    timed_runs = len({(run_id, host) for run_id, _figure, host in timings})
    hosts = ", ".join(f"{h} {n}" for h, n in per_host.items())
    print(f"round-scores: {from_stats} sessions from stats files, {from_logs} from logs; "
          f"{len(ordered)} rounds ({hosts}), {len(read)} read, "
          f"score {sum(r.score for r in read):,}; "
          f"{sum(r.pair is not None for r in ordered) // 2} team rounds paired; "
          f"{len(rankings)} squadron readings; {len(samples)} resource samples from "
          f"{len(resource_sessions)} sessions; {len(timings)} run timings from {timed_runs} "
          f"run files; {len(cards)} machine cards; {len(changes)} changes; {new}")
    return 0


def stack_up() -> bool:
    """True when the stack's Postgres container is running. False when it is not,
    or Docker cannot say."""
    try:
        result = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE), "ps", "--status", "running", "--services"],
            capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and "postgres" in result.stdout.split()


def after_session(config_path: Path = CONFIG) -> int:
    """Phase 2: the ingest `make r` (and so `r1` to `r3`) runs once wingman exits,
    so a session's rounds reach the dashboard without a manual ingest. It does
    nothing, silently, unless the host is VEDA, the dashboard is switched on and
    the stack is up, so `make r` on a clone behaves as before. A failed ingest is
    printed and ignored. Always 0: the recipe keeps wingman's exit status."""
    if socket.gethostname() != VEDA_HOST:
        return 0
    enabled, _problem = _switch(config_path)
    if not enabled or not stack_up():
        return 0
    try:
        ingest()
    except Exception as exc:                     # never fail the session's recipe
        print(f"round-scores: the after-session ingest failed (ignored): {exc}",
              file=sys.stderr)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="exit 0 when score_dashboard.enabled is on")
    ing = sub.add_parser("ingest", help="load the rounds and the change log")
    ing.add_argument("--dry-run", action="store_true",
                     help="read and count, load nothing (needs no Docker)")
    ing.add_argument("--project", help="Compose project, for a throwaway stack")
    ing.add_argument("--env-file", help="Compose env file, for a throwaway stack")
    sub.add_parser("after-session", help="the ingest `make r` runs once wingman exits")
    args = parser.parse_args(argv)
    if args.command == "check":
        return check()
    if args.command == "after-session":
        return after_session()
    try:
        return ingest(args.dry_run, args.project, args.env_file)
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"round-scores: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    os.chdir(REPO)
    sys.exit(main())
