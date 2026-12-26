"""Design 023 Phase 1a: every row names its host, and a peer's files load beside VEDA's.

scripts/round-scores.py and the dashboard, with no Docker: the rows, keys, schema and panels
as text.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("round_scores_fleet", Path("scripts/round-scores.py"))
rs = importlib.util.module_from_spec(_SPEC)
sys.modules["round_scores_fleet"] = rs  # dataclasses look their module up here
_SPEC.loader.exec_module(rs)

DASHBOARD = Path("grafana/dashboards/score-per-round.json")
SCHEMA = Path("grafana/schema.sql")


def _stats(run_id="20261221_224912_acct4", start=1797900000.0):
    return {"run_id": run_id, "wingman_version": "1.10.0", "round_performance": {},
            "missions": [{"index": 0, "outcome": "click_to", "start_ts": start,
                          "duration_s": 300.0,
                          "performance": {"score": 500, "kills": 3, "deaths": 1, "assists": 0}}]}


def _run(run_id="20261221_224912_acct4", hostname="impulse", **host):
    return {"run_id": run_id, "version": "1.10.0", "start_ts": 1797900000.0,
            "end_ts": 1797910000.0,
            "ocr_crops": {"incoming": {"n": 10, "mean": 0.4, "p50": 0.4, "p95": 0.6, "p99": 0.7}},
            "reaction": {"n": 0},
            "host": {"hostname": hostname, **host},
            "tick": {"n": 1000, "median_s": 1.5, "p95_s": 1.62, "overruns": 12}}


def _write(folder: Path, name: str, data: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(data), encoding="utf-8")


# -- sources and hosts ------------------------------------------------------------------------

def test_each_fleet_folder_is_a_host_and_veda_comes_first(tmp_path):
    for name in ("impulse", "incoming", "Bad_Name", "veda"):
        (tmp_path / name).mkdir()
    (tmp_path / ".pull-impulse.json").write_text("{}")
    found = rs.sources(tmp_path)
    assert [s.host for s in found] == ["veda", "impulse"]
    impulse = found[1]
    assert impulse.stats_dirs == (tmp_path / "impulse" / "performance",)
    assert impulse.logs_dir == tmp_path / "impulse" / "logs"
    assert impulse.current_log is None              # a peer's live log stays on the peer


def test_a_row_takes_its_host_in_its_column_and_its_tags():
    (row,) = rs.with_host(rs.rows_from_stats(_stats()), "impulse")
    assert row.host == "impulse" and row.tags["host"] == "impulse"
    assert row.tags["account"] == "mobius4"
    first = next(csv.reader(io.StringIO(rs.rounds_csv([row]))))
    assert first[rs.COLUMNS.index("host")] == "impulse"


def test_a_sample_without_tags_still_takes_its_host():
    sample = rs.ResourceSample(datetime(2026, 12, 21, tzinfo=rs.TZ), 0,
                               datetime(2026, 12, 21, tzinfo=rs.TZ), {})
    (out,) = rs.with_host([sample], "impulse")
    assert out.host == "impulse"


def test_two_hosts_sharing_a_run_id_are_two_sessions():
    """Both hosts fly the same prefixes, so two sessions can start in the same second."""
    veda = rs.with_host(rs.rows_from_stats(_stats()), "veda")
    impulse = rs.with_host(rs.rows_from_stats(_stats()), "impulse")
    assert len({r.key for r in veda + impulse}) == 2
    t_veda = rs.with_host(rs.timings_from_run(_run(hostname="veda")), "veda")
    t_imp = rs.with_host(rs.timings_from_run(_run()), "impulse")
    assert len({(t.run_id, t.figure, t.host) for t in t_veda + t_imp}) == 2


def test_a_run_file_that_names_another_host_is_skipped():
    runs = [_run("20261221_000001", hostname="impulse"),
            _run("20261221_000002", hostname="veda"),
            _run("20261221_000003", hostname="other-box", fleet_name="impulse"),
            {"run_id": "20261221_000004", "host": {}}, {"run_id": "20261221_000005"}]
    assert rs.foreign_run_ids(runs, "impulse") == {"20261221_000002": "veda"}


def test_the_hostname_is_compared_without_its_domain_or_case():
    assert rs.run_host({"host": {"hostname": "Impulse.local"}}) == "impulse"


def test_the_database_state_is_read_per_host():
    known, complete = rs._db_state([
        "veda|20261221_224912_acct4", "impulse|20261221_224912_acct4", "veda|20261201_003805_log",
        "resource-complete:impulse|1797900000"])
    assert set(known) == {"veda", "impulse"} and len(known["veda"]) == 1
    assert complete == {"impulse": [datetime.fromtimestamp(1797900000, rs.timezone.utc)]}


def test_a_run_files_card_and_tick_become_a_card_row():
    card = rs.card_from_run(_run(cpu_temp_c=60.0), "impulse")
    assert card.host == "impulse" and card.card["cpu_temp_c"] == 60.0
    assert card.tick["p95_s"] == 1.62
    first = next(csv.reader(io.StringIO(rs.cards_csv([card]))))
    assert len(first) == len(rs.CARD_COLUMNS)
    assert json.loads(first[rs.CARD_COLUMNS.index("card")])["hostname"] == "impulse"
    assert rs.card_from_run({"run_id": "x", "start_ts": 1.0}, "veda") is None


def test_the_resource_line_carries_the_cpu_temperature_and_frequency():
    figures = rs._sample_figures("rss_mb=1 cpu_temp_c=61.5 cpu_mhz=3100 load=1/2/3")
    assert figures["cpu_temp_c"] == 61.5 and figures["cpu_mhz"] == 3100
    old = rs._sample_figures("rss_mb=1 load=1/2/3")
    assert old["cpu_temp_c"] is None and old["cpu_mhz"] is None


def test_a_dry_run_reads_veda_and_each_peer_as_their_own_hosts(tmp_path, monkeypatch, capsys):
    veda_perf, fleet = tmp_path / "current", tmp_path / "fleet"
    _write(veda_perf, "run_20261221_224912_acct4_stats.json", _stats())
    _write(veda_perf, "run_20261221_224912_acct4.json", _run(hostname="veda"))
    peer_perf = fleet / "impulse" / "performance"
    _write(peer_perf, "run_20261221_224912_acct4_stats.json", _stats())
    _write(peer_perf, "run_20261221_224912_acct4.json", _run())
    _write(peer_perf, "run_20261221_230000_stats.json", _stats("20261221_230000"))
    _write(peer_perf, "run_20261221_230000.json", _run("20261221_230000", hostname="veda"))
    monkeypatch.setattr(rs, "STATS_DIRS", (veda_perf,))
    monkeypatch.setattr(rs, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(rs, "CURRENT_LOG", tmp_path / "wingman.log")
    monkeypatch.setattr(rs, "FLEET_DIR", fleet)
    assert rs.ingest(dry_run=True) == 0
    out, err = capsys.readouterr()
    assert "2 rounds (veda 1, impulse 1)" in out
    assert "2 machine cards" in out
    assert "skipping 20261221_230000 under impulse: its run file names veda" in err


# -- the schema -------------------------------------------------------------------------------

_TABLE_KEYS = {"rounds": rs.ROUND_KEY, "squadron_rankings": rs.RANKING_KEY,
               "resource_samples": rs.RESOURCE_KEY, "resource_sessions": rs.SESSION_KEY,
               "run_timings": rs.TIMING_KEY}


@pytest.mark.parametrize("table", sorted(_TABLE_KEYS))
def test_every_table_gains_a_host_that_names_veda_for_the_rows_before_it(table):
    schema = SCHEMA.read_text(encoding="utf-8")
    assert (f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'veda';"
            in schema)


@pytest.mark.parametrize("table", sorted(_TABLE_KEYS))
def test_the_schemas_key_is_the_one_the_upsert_names(table):
    schema = SCHEMA.read_text(encoding="utf-8")
    assert f"('{table}', '{', '.join(_TABLE_KEYS[table])}')" in re.sub(r"',\s+'", "', '", schema)
    assert f"ON CONFLICT ({', '.join(_TABLE_KEYS[table])}) DO UPDATE" in rs.load_script(
        "r\n", "c\n")


def test_the_key_change_runs_once_and_only_where_the_key_lacks_host():
    """schema.sql is applied before every load, so it must stay idempotent."""
    schema = SCHEMA.read_text(encoding="utf-8")
    block = schema[schema.index("DO $$"):schema.index("$$;", schema.index("DO $$"))]
    assert "pg_constraint" in block and "contype = 'p'" in block
    assert "IF pk IS NULL OR NOT has_host THEN" in block


def test_the_schema_has_every_card_column_and_the_new_resource_columns():
    schema = SCHEMA.read_text(encoding="utf-8")
    table = schema[schema.index("CREATE TABLE IF NOT EXISTS session_cards"):]
    for column in rs.CARD_COLUMNS:
        assert re.search(rf"^\s+{column}\s", table, re.M), column
    for column in ("cpu_temp_c", "cpu_mhz"):
        assert f"ALTER TABLE resource_samples ADD COLUMN IF NOT EXISTS {column} " in schema
    assert "PRIMARY KEY (run_id, host)" in table and rs.CARD_KEY == ("run_id", "host")


# -- the dashboard ----------------------------------------------------------------------------

def _dashboard():
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))


def test_the_host_box_comes_first_and_shows_veda_until_changed():
    """A peer's rows never change VEDA's panels unless the operator picks All or the peer."""
    (host, *_rest) = _dashboard()["templating"]["list"]
    assert host["name"] == "host"
    assert host["current"]["value"] == "veda"
    assert host["includeAll"] and not host["multi"]
    # Grafana puts a custom All into the SQL as it stands, so it brings its own quotes: with a
    # bare % every panel failed on All (2026-12-25).
    assert host["allValue"] == "'%'"


def test_every_panel_but_the_fleet_ones_keeps_to_the_picked_host():
    for p in _dashboard()["panels"]:
        for t in p["targets"]:
            if p["title"].startswith("Fleet:"):
                assert "${host" not in t["rawSql"], p["title"]
            else:
                assert "host LIKE ${host:sqlstring}" in t["rawSql"], p["title"]


def test_the_boxes_list_only_the_picked_hosts_values():
    boxes = {v["name"]: v for v in _dashboard()["templating"]["list"]}
    for name in ("account", "jet", "version"):
        assert "host LIKE ${host:sqlstring}" in boxes[name]["query"], name


def test_the_change_markers_show_only_at_veda():
    anno = next(a for a in _dashboard()["annotations"]["list"] if a.get("name") == "Changes")
    assert "${host:sqlstring} = 'veda'" in anno["target"]["rawSql"]


def test_a_resource_session_is_its_start_and_its_host():
    panel = next(p for p in _dashboard()["panels"] if p["title"] == "Resources per session")
    sql = panel["targets"][0]["rawSql"]
    assert "USING (session_start, host)" in sql
    assert "LEFT JOIN resource_sessions x USING (session_start, host)" in sql


def test_the_fleet_panels_compare_hosts_from_the_cards_and_shared_hours():
    fleet = {p["title"]: p for p in _dashboard()["panels"] if p["title"].startswith("Fleet:")}
    assert len(fleet) == 10     # with the teams' four (ADRs 258, 259) and ADR 265's watch
    tick = fleet["Fleet: tick p95 per session by host"]["targets"][0]["rawSql"]
    assert "FROM session_cards" in tick and "host AS metric" in tick
    shared = fleet["Fleet: wingman by host and jet in shared hours"]["targets"][0]["rawSql"]
    assert "HAVING count(DISTINCT host) > 1" in shared
    assert "JOIN jet_names ON spelling = tags->>'jet'" in shared
    parity = fleet["Fleet: parity of each host's latest session"]
    sql = parity["targets"][0]["rawSql"]
    for field in ("tree", "config_hash", "trial_shares_hash"):
        assert f"l.card->>'{field}' = (SELECT card->>'{field}' FROM veda)" in sql
        # A card from before the field, on either side, is not a mismatch.
        assert f"(SELECT card->>'{field}' FROM veda) IS NULL" in sql
    red = [o for o in parity["fieldConfig"]["overrides"]
           if o["properties"][0]["value"][0]["options"]["different"]["color"] == "red"]
    assert len(red) == 3


def _view(schema, name):
    start = schema.index(f"CREATE OR REPLACE VIEW {name} AS")
    return schema[start:schema.index(";", start)]


def test_the_jet_adjusted_view_takes_every_expectation_from_veda():
    """ADR 255 D2 to D5: an airframe (account and jet) is pulled toward its jet with the weight
    of 16 rounds, a jet toward VEDA's mean with 5. Only VEDA's rounds set them, so an airframe
    only a peer flies is not measured against its own rounds."""
    schema = SCHEMA.read_text(encoding="utf-8")
    assert schema.index("CREATE OR REPLACE VIEW jet_names AS") < schema.index(
        "CREATE OR REPLACE VIEW jet_adjusted_rounds AS")
    view = _view(schema, "jet_adjusted_rounds")
    # Wingman's own read rounds, and only those with a jet: a round with none has no airframe.
    assert "JOIN jet_names j ON j.spelling = r.tags->>'jet'" in view
    assert "LEFT JOIN jet_names" not in view
    assert "WHERE r.manual_takeovers = 0 AND r.score IS NOT NULL" in view
    assert "coalesce(r.tags->>'account', '') AS account" in view
    # Each level's mean, and its weight toward the level above, from VEDA's rounds alone.
    assert "SELECT avg(score) AS mean FROM flown WHERE host = 'veda'" in view
    assert ("(sum(score) + 5 * (SELECT mean FROM veda_mean)) / (count(*) + 5) AS expected\n"
            "    FROM flown WHERE host = 'veda'\n") in view
    assert "coalesce(sum(f.score) FILTER (WHERE f.host = 'veda'), 0)" in view
    assert "+ 16 * coalesce(max(je.expected), (SELECT mean FROM veda_mean)))" in view
    assert "/ (count(*) FILTER (WHERE f.host = 'veda') + 16) AS expected" in view
    # Points of VEDA's average airframe, never a division by zero.
    assert "f.score * (SELECT mean FROM veda_mean) / nullif(a.expected, 0) AS adjusted" in view


def test_the_jet_adjusted_panel_averages_each_hosts_last_rounds_under_the_totals():
    """ADR 255 D6: one line per host, the mean of its last $fleet_window rounds, taken over all
    its rounds before the time range cuts them and drawn only from a full window. Each line
    connects across the other host's rounds, which leave it a null at every time it lacks."""
    dashboard = _dashboard()
    panel = next(p for p in dashboard["panels"]
                 if p["title"] == "Fleet: jet-adjusted score, moving average by host")
    (target,) = panel["targets"]
    sql = target["rawSql"]
    assert target["format"] == "time_series"
    assert "FROM jet_adjusted_rounds" in sql and "host AS metric" in sql
    assert "avg(adjusted) OVER fleet AS value" in sql and "count(*) OVER fleet AS rounds" in sql
    assert "WINDOW fleet AS (PARTITION BY host ORDER BY ended_at" in sql
    assert "ROWS BETWEEN ${fleet_window:raw} - 1 PRECEDING AND CURRENT ROW)" in sql
    window, cut = sql.index("WINDOW fleet AS"), sql.index("$__timeFilter(ended_at)")
    assert window < sql.index(") moving") < cut
    assert "rounds = ${fleet_window:raw}" in sql[cut:]
    assert "tags @> ${tags:sqlstring}::jsonb" in sql[:window]
    custom = panel["fieldConfig"]["defaults"]["custom"]
    assert custom["spanNulls"] is True
    # The mean of the last rounds holds until the next round; a sloped line across days a host
    # flew nothing would draw values no window ever had.
    assert custom["lineInterpolation"] == "stepAfter"
    assert panel["options"]["legend"]["calcs"] == ["lastNotNull"]
    totals = next(p for p in dashboard["panels"] if p["title"] == "Totals in range")
    assert panel["gridPos"]["y"] == totals["gridPos"]["y"] + totals["gridPos"]["h"]
    assert (panel["gridPos"]["x"], panel["gridPos"]["w"]) == (0, 24)
    box = next(v for v in dashboard["templating"]["list"] if v["name"] == "fleet_window")
    assert box["type"] == "custom" and box["query"] == "50,100,200"
    assert box["current"]["value"] == "100" and not box["includeAll"]


def test_no_two_panels_overlap():
    """Grafana pushes an overlapping panel down on its own, out of the order the tests set."""
    cells = {}
    for p in _dashboard()["panels"]:
        g = p["gridPos"]
        for x in range(g["x"], g["x"] + g["w"]):
            for y in range(g["y"], g["y"] + g["h"]):
                assert (x, y) not in cells, (p["title"], cells.get((x, y)))
                cells[(x, y)] = p["title"]


def test_no_fleet_panel_quotes_a_machine_detail():
    """The card stays in Postgres; the panels name fields, never values from a machine."""
    text = DASHBOARD.read_text(encoding="utf-8")
    for token in ("/" + "home/", ".local" + ":", "192" + ".168."):
        assert token not in text
