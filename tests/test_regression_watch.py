"""ADR 265: the figures that show wingman getting worse, on the score dashboard.

scripts/round-scores.py's faults of a round and its regression watch, the schema and the
panels, with no Docker.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("round_scores_watch", Path("scripts/round-scores.py"))
rs = importlib.util.module_from_spec(_SPEC)
sys.modules["round_scores_watch"] = rs  # dataclasses look their module up here
_SPEC.loader.exec_module(rs)

DASHBOARD = Path("grafana/dashboards/score-per-round.json")
SCHEMA = Path("grafana/schema.sql")
DAY = 86400.0


# -- a round's faults -------------------------------------------------------------------------

def test_a_rounds_own_record_wins_over_the_backfill():
    mission = {"no_card_deaths": 2, "slow_spells": {"count": 1, "seconds": 4.5}, "arena_exits": 0}
    old = {"slow_spells": {"count": 9, "seconds": 90.0}, "arena_exits": 9}
    assert rs.faults_of(mission, old) == {
        "crashes": 2, "slow_spells": 1, "slow_s": 4.5, "arena_exits": 0}


def test_an_old_round_takes_the_backfill_and_the_rest_stays_unknown():
    assert rs.faults_of({"no_card_deaths": 3, "slow_spells": None}, {"arena_exits": 1}) == {
        "crashes": 3, "slow_spells": None, "slow_s": None, "arena_exits": 1}
    assert set(rs.faults_of({}).values()) == {None}     # not recorded is not zero


def test_no_backfill_file_is_no_backfill(tmp_path):
    assert rs.read_fault_backfill(tmp_path / "none.json") == {}


# -- the watch --------------------------------------------------------------------------------

def _round(day, session, jet="F-14", host="veda", **figures):
    return {"host": host, "run_id": session, "jet": jet, "ended": day * DAY,
            **{**dict.fromkeys(rs.WATCHED), **figures}}


def _days(days, jet="F-14", host="veda", **figures):
    """Two sessions of five rounds a day, each figure moved a little by its session."""
    return [_round(d + s / 10 + n / 100, f"{host}{d}.{s}", jet, host,
                   **{k: v + s - 0.5 for k, v in figures.items()})
            for d in days for s in range(2) for n in range(5)]


def _verdicts(rounds):
    return {(r["host"], r["figure"]): r["verdict"] for r in rs.regressions(rounds)}


def test_more_deaths_is_worse_and_more_score_is_better():
    got = _verdicts(_days(range(1, 11), deaths=3, score=500, kills=2)
                    + _days(range(11, 14), deaths=5, score=700, kills=1))
    assert got["veda", "deaths"] == "worse"
    assert got["veda", "score"] == "better"
    assert got["veda", "kills"] == "worse"
    assert got["veda", "crashes"] == "nothing to compare"       # never recorded


def test_an_unchanged_figure_shows_no_change():
    assert _verdicts(_days(range(1, 14), deaths=3))["veda", "deaths"] == "no change shown"


def test_a_change_of_jet_is_not_a_regression():
    """The newest days fly the jet that always died more; each is held to its own past."""
    both = _days(range(1, 11), "F-14", deaths=3) + _days(range(1, 11), "J-20", deaths=6)
    row = next(r for r in rs.regressions(both + _days(range(11, 14), "J-20", deaths=6))
               if r["figure"] == "deaths")
    assert row["verdict"] != "worse"
    assert row["before"] == pytest.approx(6, abs=0.3)


def test_too_few_sessions_or_too_few_events_give_no_verdict():
    before = _days(range(1, 11), deaths=3) + [_round(5, "exits", arena_exits=n == 0) for n in range(9)]
    recent = [_round(20, "one", deaths=9, arena_exits=0) for _ in range(5)]
    got = _verdicts(before + recent)
    assert got["veda", "deaths"] == "too few sessions to say"
    # None lately against a few before is chance, and resampling cannot see that.
    assert got["veda", "arena_exits"] == "too rare to say"


def test_each_host_is_held_to_its_own_days():
    """Impulse flew last a week before VEDA did: its own newest days are still compared."""
    got = _verdicts(_days(range(1, 21), deaths=3)
                    + _days(range(1, 11), host="impulse", deaths=3)
                    + _days(range(11, 14), host="impulse", deaths=5))
    assert got["impulse", "deaths"] == "worse"
    assert got["veda", "deaths"] == "no change shown"


def test_the_ingest_names_what_got_worse_and_replaces_the_table(monkeypatch):
    rounds = _days(range(1, 11), deaths=3) + _days(range(11, 14), deaths=5)
    sent = []

    def psql(sql, compose):
        sent.append(sql)
        return "\n".join(map(json.dumps, rounds)) if sql is rs._WATCH_SQL else ""

    monkeypatch.setattr(rs, "psql", psql)
    assert rs.watch_regressions([]) == "deaths worse on veda"
    assert sent[1].startswith("BEGIN;\nDELETE FROM regressions;") and "veda,deaths," in sent[1]
    rounds[:] = _days(range(1, 14), deaths=3)
    assert rs.watch_regressions([]) == "none shown"
    rounds.clear()                                              # an empty database
    assert rs.watch_regressions([]) == "none shown"


# -- the schema and the panels ----------------------------------------------------------------

def test_the_schema_has_every_column_the_ingest_writes():
    text = SCHEMA.read_text(encoding="utf-8")
    table = text.split("CREATE TABLE IF NOT EXISTS regressions (")[1].split(");")[0]
    assert re.findall(r"^    ([a-z_]+) ", table, re.M) == list(rs.REGRESSION_COLUMNS)
    for column in ("crashes", "slow_spells", "slow_s", "arena_exits", "avg_fps"):
        assert f"ALTER TABLE rounds ADD COLUMN IF NOT EXISTS {column} " in text


def _panels():
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]


def test_the_watch_table_names_every_figure_and_puts_what_got_worse_first():
    panel = next(p for p in _panels() if "regression watch" in p["title"])
    sql = panel["targets"][0]["rawSql"]
    assert f"the last {rs.RECENT_DAYS} days against the {rs.BEFORE_DAYS} before" in panel["title"]
    assert all(f"WHEN '{figure}' THEN" in sql for figure in rs.WATCHED)
    assert "ORDER BY verdict <> 'worse'" in sql
    verdict = next(o for o in panel["fieldConfig"]["overrides"]
                   if o["matcher"]["options"] == "Verdict")
    mapped = next(p["value"] for p in verdict["properties"] if p["id"] == "mappings")
    assert set(mapped[0]["options"]) == {"worse", "better"}


def test_a_chart_a_fault_leaves_out_rounds_that_never_recorded_it():
    charts = {re.search(r"avg\((\w+)\)", p["targets"][0]["rawSql"])[1]: p for p in _panels()
              if "ADR 265" in p.get("description", "") and p["type"] == "timeseries"}
    assert set(charts) == {"deaths", "crashes", "slow_spells", "arena_exits"}
    for column, panel in charts.items():
        sql = panel["targets"][0]["rawSql"]
        assert f"{column} IS NOT NULL AND manual_takeovers = 0" in sql
        assert "HAVING count(*) >= 5" in sql
