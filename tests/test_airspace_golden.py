"""Design 017 phase 4: golden-path candidates from the re-arms on record (scripts/airspace-golden.py)."""

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np

from wingman.airspace import HeightMap

_SPEC = importlib.util.spec_from_file_location("airspace_golden", Path("scripts/airspace-golden.py"))
gp = importlib.util.module_from_spec(_SPEC)
sys.modules["airspace_golden"] = gp
_SPEC.loader.exec_module(gp)


def _flat(height=0.0):
    return HeightMap(np.full((1600, 1600), height, np.float32), 16.0, -12800.0)


def _entry(rearm_t=100.0, crash_t=None, gap_at=None, alt=600.0, life=0, by_hand=False, extra_rearms=(),
           held=False):
    """One log's extraction: a life flying east at 200 m/s, a tick every 1.5 s, re-arming at rearm_t."""
    ts = np.arange(40.0, 160.0, 1.5)
    if gap_at is not None:
        ts = ts[(ts < gap_at) | (ts > gap_at + 6.0)]
    x = (ts - 100.0) * 200.0
    samples = np.column_stack([ts, x, np.zeros_like(ts), np.full_like(ts, alt), np.full_like(ts, life),
                               np.zeros_like(ts)])
    k = np.argmin(np.abs(ts - rearm_t))
    rearms = np.array([[ts[k], x[k], 0.0, alt, float(by_hand), float(held)]]
                      + [list(r) + [0.0] * (6 - len(r)) for r in extra_rearms])
    crashes = np.zeros((0, 5)) if crash_t is None else np.array([[crash_t, 0.0, 0.0, 0.0, 1.0]])
    return ("wingman_x.log", {"first_t": 0.0, "lives": 1,
                              "arenas": {"a": {"samples": samples, "crashes": crashes, "rearms": rearms}}})


def test_transit_altitude_is_the_highest_ground_inside_the_ring_plus_the_margin():
    top = np.zeros((1600, 1600), np.float32)
    top[800, 800] = 1500.0                  # inside the 10 km ring
    top[10, 10] = 4000.0                    # a corner, outside it
    assert gp.transit_altitude(HeightMap(top, 16.0, -12800.0)) == 1500.0 + gp.TRANSIT_MARGIN_M


def test_a_clean_rearm_over_flat_ground_is_a_candidate_cut_30_s_before_and_15_after():
    rows, transit, _ = gp.candidates_for("a", [_entry()], _flat())
    row, = rows
    assert row["verdict"] == "candidate", row["reasons"]
    wp = np.array(row["waypoints"])
    assert wp[0, 0] >= row["t"] - 30.0 and wp[-1, 0] <= row["t"] + 15.0
    assert len(wp) >= gp.MIN_WAYPOINTS


def test_a_crash_within_30_s_or_a_long_gap_rejects_it():
    crashed, = gp.candidates_for("a", [_entry(crash_t=115.0)], _flat())[0]
    assert crashed["reject"] == ["crash"]
    gapped, = gp.candidates_for("a", [_entry(gap_at=90.0)], _flat())[0]
    assert gapped["reject"] == ["gap"]


def test_a_waypoint_whose_climb_meets_the_mesh_has_no_way_out():
    top = np.zeros((1600, 1600), np.float32)
    top[:, 800 + 160:800 + 170] = 5000.0    # a wall 2.6 km east of the centre, far above any climb
    row, = gp.candidates_for("a", [_entry()], HeightMap(top, 16.0, -12800.0))[0]
    assert "no way out" in row["reject"]


def test_pinning_marks_a_candidate_once_and_refuses_a_rejected_one(tmp_path):
    rows = gp.candidates_for("a", [_entry()], _flat())[0] + gp.candidates_for("a", [_entry(crash_t=110.0)], _flat())[0]
    rows[1]["id"] = 1
    path = str(tmp_path / "a-golden.json")
    said = gp.accept_paths(path, "a", rows, {0, 1})
    assert said[0].endswith("pinned as a golden path") and "not accepted" in said[1]
    assert gp.accept_paths(path, "a", rows, {0}) == ["a:0 already pinned"]
    with open(path) as fh:
        assert len(json.load(fh)["paths"]) == 1


def test_a_rearm_flown_by_hand_away_from_a_confirmed_site_is_kept_but_unconfirmed():
    """The missile count also rises on a rack switch, so a hand-flown re-arm away from a ring site
    wingman confirmed is marked for the operator to check, not dropped: on a map with no confirmed
    site the operator's pass is the only way to learn the ring (Stormbreak, 2026-11-26)."""
    lone = gp.candidates_for("a", [_entry(by_hand=True)], _flat())[0]
    assert lone[0]["verdict"] == "candidate" and lone[0]["unconfirmed"] is True
    confirmed = [(10.0, 300.0, 0.0, 600.0, 0.0), (20.0, -300.0, 0.0, 600.0, 0.0)]   # a site at the origin
    rows = gp.candidates_for("a", [_entry(by_hand=True, extra_rearms=confirmed)], _flat())[0]
    hand = next(r for r in rows if r["manual"] and r["t"] > 50.0)
    assert hand["unconfirmed"] is False


def test_hand_flown_rearms_on_one_weapon_make_a_ring_site_and_a_rack_switch_does_not():
    """2026-12-01 03:46:50 and 03:47:42, Crimson Canyon: two re-arms by hand at a ring where wingman
    had confirmed one. A re-arm needs a second within 1,200 m to make a site, and a hand-flown one
    could not be it: a rack switch moves the count too. With the same weapon read across the rise
    (`held`, airspace-record.py) it counts as wingman's own does."""
    def entries(*rows):
        return [("x.log", {"arenas": {"a": {"rearms": np.array(rows, dtype=float)}}})]
    held = [(1.0, 3164.0, -2394.0, 400.0, 1.0, 1.0), (2.0, 3392.0, -2700.0, 430.0, 1.0, 1.0)]
    unheld = [r[:5] + (0.0,) for r in held]
    lone = (0.5, 3370.0, -2980.0, 483.0, 0.0, 0.0)                    # wingman's one re-arm there
    assert len(gp.confirmed_sites("a", entries(*held))) == 1
    assert gp.confirmed_sites("a", entries(*unheld)) == []
    assert gp.confirmed_sites("a", entries(lone, unheld[0])) == []
    site, = gp.confirmed_sites("a", entries(lone, held[0]))
    assert site[3] == 2


def test_a_hand_flown_rearm_on_one_weapon_is_not_marked_unconfirmed():
    row, = gp.candidates_for("a", [_entry(by_hand=True, held=True)], _flat())[0]
    assert row["verdict"] == "candidate" and row["manual"] and row["unconfirmed"] is False


def test_any_way_out_takes_a_turn_where_the_climb_alone_would_hit():
    """Design 020's way-out set: a wall straight ahead that no climb clears, with open air to the
    side, leaves a way out (a turn); the same wall across the whole map leaves none."""
    wp = np.array([[0.0, -400.0, 0.0, 300.0], [1.5, -100.0, 0.0, 300.0], [3.0, 200.0, 0.0, 300.0]])
    top = np.zeros((1600, 1600), np.float32)
    top[800 - 20:800 + 20, 800 + 55:800 + 60] = 6000.0     # a 640 m wide wall about 900 m ahead
    assert gp.way_out_any(HeightMap(top, 16.0, -12800.0), wp[:2]) == []
    top[:, 800 + 55:800 + 60] = 6000.0                     # now across the whole map
    assert gp.way_out_any(HeightMap(top, 16.0, -12800.0), wp) != []



# --- automatic acceptance, scored by how a ring's approaches from each side have ended ----

def test_headings_fall_in_eight_sectors():
    assert gp.SECTORS[gp.sector_of(gp.heading_deg(0, 0, 0, 100))] == "N"
    assert gp.SECTORS[gp.sector_of(gp.heading_deg(0, 0, 100, 0))] == "E"
    assert gp.SECTORS[gp.sector_of(gp.heading_deg(0, 0, -100, -100))] == "SW"


def _run(site, sector, outcome, arena="a"):
    return {"arena": arena, "site": site, "sector": sector, "outcome": outcome}


def test_side_scores_layer_arena_site_and_side():
    runs = ([_run(0, 0, "clean")] * 8 + [_run(0, 4, "crash")] * 8      # site 0: clean from N, crashes from S
            + [_run(1, 2, "crash")] * 6 + [_run(1, 2, "clean")])        # site 1: mostly crashes
    s = gp.side_scores(runs, "a")
    assert s["side"][(0, 0)] > s["site"][0] > s["side"][(0, 4)]
    assert s["site"][1] < s["site"][0]
    assert s["counts"][(0, 0)] == {"clean": 8, "crash": 0, "killed": 0}
    thin = gp.side_scores(runs + [_run(1, 6, "clean")], "a")
    assert abs(thin["side"][(1, 6)] - thin["site"][1]) < 0.15          # one run barely moves a side off its site
    killed = gp.side_scores([_run(0, 0, "killed")] * 6, "a")["site"][0]
    crashed = gp.side_scores([_run(0, 0, "crash")] * 6, "a")["site"][0]
    assert killed > crashed                                              # a kill counts half


def test_a_path_scores_by_the_side_it_approaches_its_ring_from():
    runs = [_run(0, 0, "clean")] * 8 + [_run(0, 4, "crash")] * 8
    scores = gp.side_scores(runs, "a")
    north = {"t": 10.0, "site": 0, "site_m": 100, "waypoints": [[5.0, 0, -1600, 900], [10.0, 0, 0, 900]]}
    south = {"t": 10.0, "site": 0, "site_m": 100, "waypoints": [[5.0, 0, 1600, 900], [10.0, 0, 0, 900]]}
    gp.score_path(north, scores)
    gp.score_path(south, scores)
    assert (north["side"], south["side"]) == ("N", "S")
    assert north["score"] > 0.7 > 0.3 > south["score"]
    off_site = {"t": 10.0, "waypoints": [[5.0, 0, -1600, 900], [10.0, 0, 0, 900]]}
    gp.score_path(off_site, scores)
    assert off_site["score"] == round(scores["arena"], 3)


def test_every_candidate_becomes_golden_best_first_and_a_pin_survives(tmp_path):
    rows = [{"id": i, "log": "x.log", "t": float(i), "verdict": v, "score": sc}
            for i, (v, sc) in enumerate([("candidate", 0.3), ("rejected", 0.9), ("candidate", 0.7)])]
    path = str(tmp_path / "a-golden.json")
    paths = gp.write_golden(path, "a", rows)
    assert [p["id"] for p in paths] == [2, 0]                            # the rejected one is out
    gp.accept_paths(path, "a", rows, {0})
    paths = gp.write_golden(path, "a", rows)                             # a rebuild keeps the pin
    assert [(p["id"], p["pinned"]) for p in paths] == [(0, True), (2, False)]



def test_the_golden_file_is_replaced_whole(tmp_path):
    """CR-020-07: wingman reads the file at a session's start, while the ADR 202 loop may be
    rebuilding it."""
    rows = [{"id": 0, "log": "x.log", "t": 1.0, "verdict": "candidate", "score": 0.5}]
    path = str(tmp_path / "a-golden.json")
    gp.write_golden(path, "a", rows)
    gp.write_golden(path, "a", rows)
    assert [f.name for f in tmp_path.iterdir()] == ["a-golden.json"]
    with open(path) as fh:
        assert [p["id"] for p in json.load(fh)["paths"]] == [0]


def test_the_golden_file_carries_its_ring_sites_for_the_live_shadow(tmp_path):
    """wingman's GOLDENPATH: shadow reads the sites from the file (wingman/golden_path.py)."""
    from wingman.golden_path import GoldenArena
    rows = [{"id": 0, "log": "x.log", "t": 1.0, "verdict": "candidate", "score": 0.5, "site": 1,
             "side": "E", "waypoints": [[1.0, 0.0, 0.0, 1500.0], [2.0, 300.0, 0.0, 1500.0]]}]
    path = str(tmp_path / "a-golden.json")
    gp.write_golden(path, "a", rows, sites=[(10.0, 20.0, 1500.0, 4), (30.0, 40.0, 1600.0, 2)])
    with open(path) as fh:
        data = json.load(fh)
    # ADR 206 D8 (revised 2026-12-03): each site carries its re-arms' median altitude, the ring's
    # height for the ring return.
    assert data["sites"] == [[10.0, 20.0, 1500.0], [30.0, 40.0, 1600.0]]
    arena = GoldenArena.from_json(data)
    assert arena.sites == ((10.0, 20.0), (30.0, 40.0)) and arena.best_at(1)["id"] == 0
    assert arena.site_alt(0) == 1500.0 and arena.site_alt(1) == 1600.0 and arena.site_alt(2) is None


def _run_log(tmp_path):
    def line(sec, text, level="INFO"):
        return f"2026-11-26 12:{sec // 60:02d}:{sec % 60:02d},000 [{level}] {text}\n"

    def tick(sec, z, x=0):
        return (line(sec, "\x1b[93mPADLOCK: OFF | Altitude: 900 | Speed: 700 | Nose: +0\N{DEGREE SIGN} (level)\x1b[0m")
                + line(sec, f"TERRAIN: map=M fix={x},{z} score=0.9/0.3 ground=0 speed=200 ttc_y=clear ttc_m=clear", "DEBUG"))
    text = line(0, "Entering state GAME_BATTLE. Processing callbacks...", "DEBUG")
    text += line(5, "RESUPPLY: missiles exhausted; heading for a resupply marker")
    for k, sec in enumerate(range(6, 14)):
        text += tick(sec, -1400 + 200 * k)
    text += line(15, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit")
    log = tmp_path / "logs" / "wingman_20261126_120000.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text(text)
    return log


def test_a_pruned_logs_resupply_runs_still_score_from_the_cache(tmp_path):
    """The scores counted runs in the logs on hand only, so wingman's log pruning (about eight days)
    took evidence away; the runs are now cached with their log, as the samples are."""
    log = _run_log(tmp_path)
    cache = str(tmp_path / "cache")
    sites = {"a": [(0.0, 0.0, 900.0, 3)]}
    entries, _ = gp.ar.collect([str(log)], {"M": "a"}, cache)
    before = gp.runs_from_entries(entries, sites)
    log.unlink()
    entries, notes = gp.ar.collect([], {"M": "a"}, cache)
    assert notes["kept"] == 1
    after = gp.runs_from_entries(entries, sites)
    assert [(r["outcome"], gp.SECTORS[r["sector"]]) for r in after] == [("clean", "N")]
    assert [(r["outcome"], r["sector"]) for r in after] == [(r["outcome"], r["sector"]) for r in before]


def test_a_cache_entry_from_before_runs_were_kept_loads_with_no_runs(tmp_path):
    path = tmp_path / "old.npz"
    np.savez_compressed(path, meta=json.dumps({"version": 5, "first_t": 0.0, "span": [0.0, 1.0], "lives": 1,
                                               "counts": {}, "manual": {}, "arenas": ["a"]}),
                        **{"samples:a": np.zeros((0, 6)), "crashes:a": np.zeros((0, 5)), "rearms:a": np.zeros((0, 4))})
    _, entry = gp.ar._load_cache(str(path))
    assert entry["arenas"]["a"]["runs"].shape == (0, 3) and entry["arenas"]["a"]["rearms"].shape == (0, 6)


def test_run_outcomes_read_a_resupply_run_and_how_it_ended(tmp_path):
    def line(sec, text, level="INFO"):
        return f"2026-11-26 12:{sec // 60:02d}:{sec % 60:02d},000 [{level}] {text}\n"

    def tick(sec, z, x=0):
        return (line(sec, "\x1b[93mPADLOCK: OFF | Altitude: 900 | Speed: 700 | Nose: +0\N{DEGREE SIGN} (level)\x1b[0m")
                + line(sec, f"TERRAIN: map=M fix={x},{z} score=0.9/0.3 ground=0 speed=200 ttc_y=clear ttc_m=clear", "DEBUG"))
    text = line(0, "Entering state GAME_BATTLE. Processing callbacks...", "DEBUG")
    text += line(5, "RESUPPLY: missiles exhausted; heading for a resupply marker")
    for k, sec in enumerate(range(6, 14)):
        text += tick(sec, -1400 + 200 * k)                              # flying north into the site at 0,0
    text += line(15, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit")
    text += line(60, "RESUPPLY: urgency overtook pursuit")
    for k, sec in enumerate(range(61, 69)):
        text += tick(sec, 0, x=-1400 + 200 * k)                         # flying east into it
    text += line(72, "RespawnLatency: OCR edge \N{EM DASH} since_confirmed=4s no_digits_for=2.00s")
    text += line(74, "DEATH CARD: no kill card on 1 read(s) of the respawn screen: a crash or self-inflicted")
    log = tmp_path / "wingman_x.log"
    log.write_text(text)
    runs = gp.run_outcomes(str(log), {"M": "a"}, {"a": [(0.0, 0.0, 900.0, 3)]})
    assert [(gp.SECTORS[r["sector"]], r["outcome"]) for r in runs] == [("N", "clean"), ("E", "crash")]
