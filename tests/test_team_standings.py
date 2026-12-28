"""ADR 259: how the teams stand against each other on the score dashboard.

scripts/round-scores.py's standings, the team_rounds view and the two team panels, with no
Docker: the rows, the schema and the panels as text.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import re
import sys
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("round_scores_teams", Path("scripts/round-scores.py"))
rs = importlib.util.module_from_spec(_SPEC)
sys.modules["round_scores_teams"] = rs  # dataclasses look their module up here
_SPEC.loader.exec_module(rs)

DASHBOARD = Path("grafana/dashboards/score-per-round.json")
SCHEMA = Path("grafana/schema.sql")


def _round(team, session, leader, member, adjusted=None, baselines=(50, 50), jets=("F-14", "F-5"),
           seats=2):
    """A row of the team_rounds view: `member` is the mean of the members'."""
    read = leader is not None and member is not None
    return {"team": team, "session": session, "leader_jet": jets[0], "member_jet": jets[1],
            "leader_baseline": baselines[0], "member_baseline": baselines[1],
            "leader_score": leader, "member_score": member,
            "team_score": leader + member * (seats - 1) if read else None, "seats": seats,
            "kills": 4 if read else None, "deaths": 6 if read else None,
            "assists": 2 if read else None, "adjusted": adjusted}


def _flown(team, sessions, leader, member, **kw):
    """`sessions` sessions of 5 rounds, each round's scores moved a little by its place."""
    return [_round(team, f"{team}{s}", leader + 10 * n + s, member, **kw)
            for s in range(sessions) for n in range(5)]


def _by_team(rows, teams=()):
    return {s["team"]: s for s in rs.standings(rows, teams)}


# -- the standings ----------------------------------------------------------------------------

def test_a_team_better_than_every_other_over_enough_sessions_is_best():
    rows = _flown("alpha", 4, 300, 100) + _flown("bravo", 4, 800, 200) + _flown("charlie", 4, 500, 100)
    out = rs.standings(rows)
    assert [s["team"] for s in out] == ["bravo", "charlie", "alpha"]    # the highest first
    assert [s["score_verdict"] for s in out] == ["best", "lower than bravo", "lower than bravo"]
    bravo = out[0]
    assert bravo["score_firm"] and bravo["score_low"] <= bravo["score"] <= bravo["score_high"]
    assert (bravo["rounds"], bravo["sessions"], bravo["member"]) == (20, 4, 200.0)
    assert (bravo["kills"], bravo["deaths"], bravo["assists"]) == (4.0, 6.0, 2.0)


def test_too_few_sessions_give_no_verdict_however_wide_the_gap():
    out = _by_team(_flown("alpha", 4, 300, 100) + _flown("bravo", 2, 800, 200))
    assert out["alpha"]["score_verdict"] == "too few sessions to say"
    assert out["bravo"]["score_verdict"] == "leads, not shown to be best"
    assert not out["bravo"]["score_firm"]


def test_teams_that_overlap_show_no_difference():
    alpha = [_round("alpha", f"a{s}", v, 0) for s, v in enumerate((100, 900, 200, 800))]
    bravo = [_round("bravo", f"b{s}", v, 0) for s, v in enumerate((150, 950, 250, 850))]
    out = _by_team(alpha + bravo)
    assert out["alpha"]["score_verdict"] == "no difference from bravo shown"
    assert out["bravo"]["score_verdict"] == "leads, not shown to be best"


def test_a_team_with_no_round_yet_is_listed_last():
    out = rs.standings(_flown("alpha", 1, 300, 100), {"alpha": {}, "bravo": {}, "charlie": {}})
    assert [s["team"] for s in out] == ["alpha", "bravo", "charlie"]
    assert out[1]["score"] is None and out[1]["rounds"] == 0
    assert out[1]["score_verdict"] == out[1]["adjusted_verdict"] == "no rounds yet"
    # A single session has no interval, and a lone team is best of nothing.
    assert out[0]["score_low"] is None and out[0]["score_verdict"] == "leads, not shown to be best"


def test_a_team_with_no_round_yet_can_be_stored():
    """2026-12-25: delta joined the roster before its first round, its empty `jets` loaded as
    NULL, and the table refused every team's standings."""
    schema = Path("grafana/schema.sql").read_text(encoding="utf-8")
    table = schema[schema.index("CREATE TABLE IF NOT EXISTS team_standings ("):]
    required = set(re.findall(r"^    (\w+) +\w+ +NOT NULL", table[:table.index(");")], re.M))
    assert {"rounds", "jets"} <= required
    [row] = rs.standings([], ("delta",))
    empty = {c for c in rs.STANDING_COLUMNS if row[c] in (None, "")}
    assert empty & required == {"jets"}
    assert "FORCE_NOT_NULL (jets)" in rs.standings_script([row])


def test_an_unread_or_taken_over_round_is_counted_and_left_out_of_the_mean():
    rows = [_round("alpha", "a", 300, 100), _round("alpha", "a", None, 900)]
    alpha = _by_team(rows)["alpha"]
    assert (alpha["rounds"], alpha["left_out"], alpha["score"]) == (1, 1, 400.0)
    assert alpha["member"] == 100.0


def test_a_jet_with_no_rounds_outside_a_team_is_not_jet_adjusted():
    """2026-12-23: bravo's YF-23 had only ever flown in bravo."""
    rows = _flown("bravo", 4, 800, 200, baselines=(0, 263), jets=("YF-23", "SU-33"))
    bravo = _by_team(rows + _flown("alpha", 4, 300, 100, adjusted=600.0))["bravo"]
    assert bravo["adjusted"] is None
    assert bravo["adjusted_verdict"] == "no baseline for YF-23"


def test_a_partly_adjusted_team_says_over_how_many_rounds():
    rows = _flown("alpha", 1, 300, 100, adjusted=600.0) + _flown("alpha", 1, 300, 100, baselines=(0, 9))
    assert _by_team(rows)["alpha"]["adjusted_verdict"].endswith("(5 of 10 rounds)")


def test_the_jets_are_listed_the_most_flown_first():
    rows = [_round("alpha", "a", 1, 1, jets=(None, "F-5"))] + _flown("alpha", 1, 300, 100)
    assert _by_team(rows)["alpha"]["jets"] == "F-14 and F-5 (5); not read and F-5 (1)"


def test_a_team_of_three_is_ranked_by_its_score_a_seat():
    """ADR 267: 3 seats at 400 add up to more than 2 seats at 500, and are the lower team."""
    rows = _flown("alpha", 4, 500, 500) + _flown("delta", 4, 400, 400, seats=3)
    alpha, delta = rs.standings(rows)
    assert (alpha["team"], delta["team"]) == ("alpha", "delta")
    assert delta["score"] > alpha["score"] and delta["seat_score"] < alpha["seat_score"]
    assert (delta["seats"], delta["score_verdict"]) == (3, "lower than alpha")
    assert alpha["score_verdict"] == "best"
    assert delta["score_low"] <= delta["score"] <= delta["score_high"]     # the sum's interval


def test_the_size_changes_no_verdict_between_teams_of_two():
    rows = _flown("alpha", 4, 300, 100) + _flown("bravo", 4, 800, 200)
    by_sum = rs._verdicts({t: rs._by_session([r for r in rows if r["team"] == t], "team_score")
                           for t in ("alpha", "bravo")})
    assert {t: s["score_verdict"] for t, s in _by_team(rows).items()} == by_sum


def test_no_team_and_no_round_is_no_standing():
    assert rs.standings([]) == []


# -- the load ---------------------------------------------------------------------------------

def test_the_standings_replace_the_table_in_one_transaction():
    script = rs.standings_script(rs.standings(_flown("alpha", 2, 300, 100), ("bravo",)))
    assert script.startswith("BEGIN;\nDELETE FROM team_standings;") and script.endswith("COMMIT;\n")
    body = script[script.index("(jets));\n") + 9:script.index("\\.\n")]
    rows = list(csv.reader(io.StringIO(body)))
    assert [r[0] for r in rows] == ["alpha", "bravo"]
    assert all(len(r) == len(rs.STANDING_COLUMNS) for r in rows)
    assert rows[1][rs.STANDING_COLUMNS.index("score")] == ""        # NULL to COPY


def test_the_ingest_ranks_the_rounds_it_reads_back(monkeypatch):
    sent = []

    def psql(sql, _compose):
        sent.append(sql)
        return json.dumps(_round("alpha", "a", 300, 100)) + "\n" if "team_rounds" in sql else ""

    monkeypatch.setattr(rs, "psql", psql)
    said = rs.rank_teams({"teams": {"roster": {"alpha": {}, "charlie": {}}}}, [])
    assert said == "alpha 400 over 1, charlie no rounds"
    assert "COPY team_standings" in sent[1]


def test_the_schema_has_every_standing_column_and_stays_idempotent():
    schema = SCHEMA.read_text(encoding="utf-8")
    table = schema[schema.index("CREATE TABLE IF NOT EXISTS team_standings"):]
    later = re.findall(r"ALTER TABLE team_standings ADD COLUMN IF NOT EXISTS (\w+)", schema)
    for column in rs.STANDING_COLUMNS:
        assert column in later or re.search(rf"^\s+{column}\s", table, re.M), column


def test_a_round_a_team_flew_sets_no_expectation_for_its_own_jets():
    """ADR 259 D3: else a jet flown only in a team is measured against that team."""
    schema = SCHEMA.read_text(encoding="utf-8")
    view = schema[schema.index("CREATE OR REPLACE VIEW team_rounds AS"):]
    view = view[:view.index(";")]
    assert "WHERE a.host = 'veda' AND r.pair IS NULL" in view
    assert f"j.rounds >= {rs.BASELINE_ROUNDS} THEN" in view
    # ADR 255's weights.
    assert "+ 5 * (SELECT mean FROM veda_mean)) / (count(*) + 5)" in view
    assert "+ 16 * j.expected)" in view and "+ 16), 0)" in view
    for column in re.findall(r"\b(\w+)(?=[,\n])", rs._TEAM_ROUNDS_SQL.split("SELECT")[2].split("FROM")[0]):
        assert re.search(rf"\b{column}\b", view), column


# -- the panels -------------------------------------------------------------------------------

def _panel(title):
    return next(p for p in json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]
                if p["title"] == title)


def test_the_standings_sit_under_the_hosts_line_with_the_chart_below():
    hosts = _panel("Fleet: jet-adjusted score, moving average by host")["gridPos"]
    table = _panel("Fleet: which team performs better")["gridPos"]
    chart = _panel("Fleet: team score by round flown together, moving average")["gridPos"]
    assert table["y"] == hosts["y"] + hosts["h"] and chart["y"] == table["y"] + table["h"]


def test_the_standings_panel_shows_what_the_ingest_stored():
    """Every round on record, whatever the time range: SQL recomputes no interval."""
    sql = _panel("Fleet: which team performs better")["targets"][0]["rawSql"]
    assert "FROM team_standings" in sql and "$" not in sql
    assert "ORDER BY seat_score DESC NULLS LAST" in sql         # ADR 267
    assert "score_verdict" in sql and "adjusted_verdict" in sql
    assert "CASE WHEN score_firm THEN '' ELSE ' *' END" in sql


def test_the_chart_counts_each_teams_rounds_before_the_time_range_cuts_them():
    panel = _panel("Fleet: team score by round flown together, moving average")
    sql = panel["targets"][0]["rawSql"]
    assert panel["type"] == "trend" and panel["options"]["xField"] == "Round"
    assert sql.index("PARTITION BY team ORDER BY started_at") < sql.index("$__timeFilter(ended_at)")
    assert "ROWS BETWEEN ${window:raw} - 1 PRECEDING AND CURRENT ROW" in sql
    assert "leader_tags @> ${tags:sqlstring}::jsonb AND member_tags @>" in sql
    colours = {o["matcher"]["options"]: o["properties"][0]["value"].get("fixedColor")
               for o in panel["fieldConfig"]["overrides"] if o["matcher"]["options"] != "Round"}
    assert set(colours) == {"alpha", "bravo", "charlie", "delta", "epsilon", "foxtrot"}
    assert len(set(colours.values())) == 6
