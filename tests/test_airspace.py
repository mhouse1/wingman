"""Design 017 Phase 1: the free-airspace record (wingman/airspace.py) and the log reader that
feeds it (scripts/airspace-record.py)."""

import importlib.util
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

from wingman.airspace import (FREE, GROUND, INSIDE_GROUND_M, NOT_KNOWN, AirspaceQuery,
                              AirspaceRecord, Crash, HeightMap, Rearm, Sample, build_record,
                              mesh_check)

_SPEC = importlib.util.spec_from_file_location("airspace_record", Path("scripts/airspace-record.py"))
ar = importlib.util.module_from_spec(_SPEC)
sys.modules["airspace_record"] = ar
_SPEC.loader.exec_module(ar)

CELL = 64.0
HALF = 1024.0          # a 32 by 32 grid keeps the tests small


def _flat(height=0.0, n=160, cell=16.0, origin=-1280.0):
    return HeightMap(np.full((n, n), height, np.float32), cell, origin)


def _rec(samples, **kw):
    kw.setdefault("cell", CELL)
    kw.setdefault("half_span", HALF)
    return build_record(samples, **kw)


def _cell_of(rec, x, z):
    return rec.index(x, z)


# --- the record -------------------------------------------------------------------------

def test_floor_is_the_lowest_pass_and_trust_needs_a_second_life():
    rec, _ = _rec([Sample(0.0, 100.0, 100.0, 500.0, life=1)])
    assert rec.floor_at(100.0, 100.0, trusted=False) == 500.0
    assert rec.floor_at(100.0, 100.0) is None              # one pass is not trusted

    rec, _ = _rec([Sample(0.0, 100.0, 100.0, 500.0, life=1),
                   Sample(50.0, 100.0, 100.0, 650.0, life=2)])
    assert rec.floor_at(100.0, 100.0, trusted=False) == 500.0
    assert rec.floor_at(100.0, 100.0) == 650.0             # both lives went this low
    assert rec.passes[_cell_of(rec, 100.0, 100.0)] == 2


def test_two_visits_by_one_life_are_one_pass():
    rec, _ = _rec([Sample(0.0, 100.0, 100.0, 500.0, life=1),
                   Sample(30.0, 100.0, 100.0, 300.0, life=1)])
    ij = _cell_of(rec, 100.0, 100.0)
    assert rec.passes[ij] == 1
    assert rec.floor[ij] == 300.0
    assert math.isnan(rec.floor2[ij])


def test_near_floor_counts_passes_within_50_m():
    rec, _ = _rec([Sample(0.0, 100.0, 100.0, 500.0, life=1),
                   Sample(10.0, 100.0, 100.0, 540.0, life=2),
                   Sample(20.0, 100.0, 100.0, 800.0, life=3)])
    ij = _cell_of(rec, 100.0, 100.0)
    assert rec.passes[ij] == 3
    assert rec.near_floor[ij] == 2
    assert rec.last_t[ij] == 20.0


def test_fill_between_fixes_uses_the_higher_altitude_never_a_lower_one():
    a = Sample(0.0, -500.0, 32.0, 300.0, life=1)
    b = Sample(2.0, 500.0, 32.0, 900.0, life=1)       # 500 m/s
    rec, stats = _rec([a, b])
    assert stats["fill_points"] > 0
    row = rec.floor[_cell_of(rec, 0.0, 32.0)[0]]
    filled = row[np.isfinite(row)]
    assert len(filled) >= 1000 / CELL - 1
    # the endpoints keep their own altitudes; every cell between them is at the higher one
    assert rec.floor_at(-500.0, 32.0, trusted=False) == 300.0
    assert rec.floor_at(500.0, 32.0, trusted=False) == 900.0
    for x in (-300.0, 0.0, 300.0):
        assert rec.floor_at(x, 32.0, trusted=False) == 900.0


@pytest.mark.parametrize("b", [
    Sample(2.0, 500.0, 32.0, 900.0, life=2),        # another life
    Sample(2.5, 500.0, 32.0, 900.0, life=1),        # beyond MAX_JOIN_S
], ids=["other-life", "too-far-apart"])
def test_no_fill_across_lives_or_long_gaps(b):
    rec, stats = _rec([Sample(0.0, -500.0, 32.0, 300.0, life=1), b])
    assert stats["fill_points"] == 0
    assert rec.floor_at(0.0, 32.0, trusted=False) is None


def test_no_fill_for_a_step_faster_than_an_aircraft_flies():
    rec, stats = _rec([Sample(0.0, -900.0, 32.0, 300.0, life=1),
                       Sample(1.0, 900.0, 32.0, 300.0, life=1)])     # 1,800 m in 1 s
    assert stats["segments_too_fast"] == 1
    assert rec.floor_at(0.0, 32.0, trusted=False) is None


def test_a_fix_kilometres_off_between_two_good_ones_is_dropped():
    s = [Sample(0.0, 0.0, 0.0, 500.0, life=1),
         Sample(1.5, 900.0, 900.0, 200.0, life=1),     # 1.3 km in 1.5 s, and back
         Sample(3.0, 150.0, 0.0, 500.0, life=1)]
    rec, stats = _rec(s)
    assert stats["spikes"] == 1
    assert rec.floor_at(900.0, 900.0, trusted=False) is None


def test_a_point_inside_the_ground_is_dropped_but_an_overhang_gap_is_free():
    top = np.zeros((160, 160), np.float32)
    top[80:84, 80:84] = 1000.0                 # a 64 m block, 1 km high, at x, z 0..64
    floor = np.full_like(top, np.nan)
    ceil = np.full_like(top, np.nan)
    hm = HeightMap(top, 16.0, -1280.0, floor, ceil)
    rec, stats = _rec([Sample(0.0, 32.0, 32.0, 400.0, life=1)], height=hm)
    assert stats["samples_inside"] == 1
    assert rec.floor_at(32.0, 32.0, trusted=False) is None

    # the same block as an arch: free air from the ground (0 m) to its underside (600 m)
    floor[80:84, 80:84] = 0.0
    ceil[80:84, 80:84] = 600.0
    hm = HeightMap(top, 16.0, -1280.0, floor, ceil)
    rec, stats = _rec([Sample(0.0, 32.0, 32.0, 400.0, life=1)], height=hm)
    assert stats["samples_inside"] == 0
    assert rec.floor_at(32.0, 32.0, trusted=False) == 400.0
    assert rec.overhang[_cell_of(rec, 32.0, 32.0)]



def test_the_gap_has_the_tolerance_at_its_underside_as_at_its_floor():
    """CR-020-01: a climb a few metres into an overhang's underside is a lagging fix or
    altitude, as a descent a few metres into its floor is; neither is inside the ground."""
    top = np.zeros((160, 160), np.float32)
    top[80:84, 80:84] = 1000.0
    floor = np.full_like(top, np.nan)
    ceil = np.full_like(top, np.nan)
    floor[80:84, 80:84] = 0.0
    ceil[80:84, 80:84] = 600.0
    hm = HeightMap(top, 16.0, -1280.0, floor, ceil)

    def inside(alt):
        return bool(hm.inside(32.0, 32.0, alt))
    assert not inside(600.0 + INSIDE_GROUND_M - 1.0)         # just into the underside
    assert inside(600.0 + INSIDE_GROUND_M + 1.0)             # in the rock
    assert not inside(1.0 - INSIDE_GROUND_M)                 # just under the floor


def test_fill_through_a_ridge_is_dropped_where_it_would_be_inside_rock():
    top = np.zeros((160, 160), np.float32)
    top[:, 80:84] = 2000.0                     # a north-south ridge at x 0..64
    hm = HeightMap(top, 16.0, -1280.0)
    rec, stats = _rec([Sample(0.0, -300.0, 32.0, 500.0, life=1),
                       Sample(1.0, 300.0, 32.0, 500.0, life=1)], height=hm)
    assert stats["fill_inside"] >= 1
    assert rec.floor_at(32.0, 32.0, trusted=False) is None
    assert rec.floor_at(-200.0, 32.0, trusted=False) == 500.0


def test_crash_cell_keeps_the_highest_crash():
    rec, _ = _rec([], crashes=[Crash(0.0, 100.0, 100.0, 300.0, 1.0), Crash(5.0, 110.0, 90.0, 450.0, 0.5)])
    ij = _cell_of(rec, 100.0, 100.0)
    assert rec.crash_alt[ij] == 450.0
    assert rec.crash_n[ij] == 2
    assert rec.crashes.shape == (2, 5)


def test_save_and_load_round_trip(tmp_path):
    rec, _ = _rec([Sample(0.0, 100.0, 100.0, 500.0, life=1), Sample(9.0, 100.0, 100.0, 520.0, life=2)],
                  crashes=[Crash(1.0, 0.0, 0.0, 10.0, 1.0)],
                  rearms=[Rearm(2.0, 5.0, 6.0, 700.0), Rearm(3.0, 7.0, 8.0, 650.0, manual=True)],
                  meta={"arena": "test"})
    path = tmp_path / "test-airspace.npz"
    rec.save(str(path))
    back = AirspaceRecord.load(str(path))
    assert back.meta["arena"] == "test"
    assert back.floor_at(100.0, 100.0) == 520.0
    np.testing.assert_array_equal(back.passes, rec.passes)
    assert back.rearms.tolist() == [[2.0, 5.0, 6.0, 700.0, 0.0], [3.0, 7.0, 8.0, 650.0, 1.0]]



def test_a_save_replaces_the_file_whole_and_leaves_no_temporary_file(tmp_path):
    """CR-020-07: the ADR 202 loop rebuilds the records while the next session starts."""
    path = tmp_path / "test-airspace.npz"
    for alt in (500.0, 650.0):
        rec, _ = _rec([Sample(0.0, 100.0, 100.0, alt, life=1)])
        rec.save(str(path))
    assert [f.name for f in tmp_path.iterdir()] == ["test-airspace.npz"]
    assert AirspaceRecord.load(str(path)).floor_at(100.0, 100.0, trusted=False) == 650.0


def test_height_map_rows_are_z_and_columns_are_x():
    top = np.zeros((160, 160), np.float32)
    top[90, 70] = 777.0                        # z = -1280 + 90.5 * 16, x = -1280 + 70.5 * 16
    hm = HeightMap(top, 16.0, -1280.0)
    x, z = -1280.0 + 70.5 * 16.0, -1280.0 + 90.5 * 16.0
    assert hm.ground(x, z) == 777.0
    assert hm.ground(z, x) == 0.0
    gmax, gmin, _ = hm.per_cell(CELL, -HALF, int(2 * HALF / CELL))
    i, j = math.floor((z + HALF) / CELL), math.floor((x + HALF) / CELL)
    assert gmax[i, j] == 777.0 and gmin[i, j] == 0.0
    assert gmax[j, i] == 0.0


def test_mesh_check_reports_rock_above_a_floor_inside_its_cell_and_crashes_on_the_ground():
    top = np.zeros((160, 160), np.float32)
    top[80, 80] = 600.0                        # one 16 m spike in the cell at x, z 0..64
    hm = HeightMap(top, 16.0, -1280.0)
    rec, _ = _rec([Sample(0.0, 48.0, 48.0, 200.0, life=1), Sample(9.0, 48.0, 48.0, 220.0, life=2)],
                  crashes=[Crash(0.0, -500.0, -500.0, 20.0, 1.0)], height=hm)
    chk = mesh_check(rec, hm, arena_radius_m=HALF)
    assert chk["flown_cells"] == 1 and chk["trusted_cells"] == 1
    assert chk["rock_above_floor"] == 1 and chk["rock_above_trusted_floor"] == 1
    assert chk["floor_under_all_ground"] == 0
    assert chk["bands"][0]["cells"] == 1                     # below the cell's highest ground
    assert chk["crashes_within_100m"] == 1


# --- the log reader ---------------------------------------------------------------------

def _line(t, text, level="DEBUG"):
    whole = int(t)
    ms = int(round((t - whole) * 1000))
    return f"2026-11-26 12:{whole // 60:02d}:{whole % 60:02d},{ms:03d} [{level}] {text}\n"


def _alt(t, value):
    return _line(t, f"\x1b[93mPADLOCK: OFF | Altitude: {value} | Speed: 543 | Nose: +2\N{DEGREE SIGN} (level)\x1b[0m",
                 "INFO")


def _fix(t, x, z, name="CRIMSON CANYON SUNRISE"):
    return _line(t, f"TERRAIN: map={name} fix={x},{z} score=0.92/0.37 ground=-232 speed=135 "
                    "ttc_y=clear ttc_m=clear arm=map act=- ms=27")


def _write(tmp_path, lines):
    """Lines in time order; a stable sort keeps a WARNING before the PADLOCK line it
    shares a millisecond with, as the analyzer logs them."""
    path = tmp_path / "wingman_test.log"
    path.write_text("".join(sorted(lines, key=lambda line: line[:23])))
    return str(path)


T0 = ar._epoch(_line(0.0, "the epoch of offset 0"))


ARENAS = {"CRIMSON CANYON": "crimson-canyon", "CRIMSON CANYON SUNRISE": "crimson-canyon"}


def _flight(t0, t1, x0=0.0, alt=lambda t: 1000.0, step=1.5, vx=200.0):
    """A battle tick every `step` s: the PADLOCK reading, then the fix 30 ms later."""
    lines, t = [], t0
    while t <= t1:
        lines.append(_alt(t, int(alt(t))))
        lines.append(_fix(t + 0.03, int(x0 + vx * (t - t0)), 0))
        t += step
    return lines


def test_reader_takes_the_higher_bracketing_altitude_and_maps_variants_to_one_arena(tmp_path):
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks...")]
    lines += _flight(1.0, 20.0, alt=lambda t: 1000.0 + 50.0 * t)      # climbing: the later read is higher
    ev = ar.parse_log(_write(tmp_path, lines))
    out, counts, manual, _ = ar.extract(ev, ARENAS, life_base=0)
    samples = out["crimson-canyon"]["samples"]
    assert counts["accepted"] == len(samples) > 5
    first = samples[0]
    assert first.alt == 1000.0 + 50.0 * 2.5          # the reading 1.47 s after the fix, not before
    assert not first.manual


def test_reader_drops_a_rejected_reading_and_the_last_8_s_before_a_death(tmp_path):
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks...")]
    lines += _flight(1.0, 36.0)                      # the last fix at 35.53
    # a filter rejection pairs with the reading logged in the same millisecond; its altitude is a
    # misread (5,000 m between clean reads of 1,000), so it is not rescued (_rescue_altitudes)
    lines[5] = _alt(4.0, 5000)
    lines.insert(5, _line(4.0, "Analyzer: telemetry plausibility filter rejected reading "
                               "(speed_raw=37420 altitude_raw=5000, total_rejected=1)", "WARNING"))
    # death at 42.0 - 5.0 = 37.0: fixes after 29.0 are excluded
    lines.append(_line(42.0, "RespawnLatency: OCR edge \N{EM DASH} since_confirmed=8.28s no_digits_for=5.00s",
                       "INFO"))
    lines.append(_line(49.0, "DEATH CARD: no kill card on 1 read(s) of the respawn screen: "
                             "a crash or self-inflicted", "INFO"))
    ev = ar.parse_log(_write(tmp_path, lines))
    assert len(ev.deaths) == 1
    t_death, t_edge, crash = ev.deaths[0]
    assert (t_death - T0, t_edge - T0, crash) == (pytest.approx(37.0), pytest.approx(42.0), True)
    out, counts, _, _ = ar.extract(ev, ARENAS, life_base=0)
    assert counts["unclean"] == 2                    # the fix either side of the rejected reading
    assert counts["pre-death"] == 5                  # 29.53, 31.03, 32.53, 34.03, 35.53
    assert all(s.t < t_death - 8.0 for s in out["crimson-canyon"]["samples"])
    crashes = out["crimson-canyon"]["crashes"]
    assert len(crashes) == 1
    c = crashes[0]
    last_fix_t, _, last_x, _ = ev.fixes[-1]
    assert c.fix_age_s == pytest.approx(t_death - last_fix_t, abs=0.01)
    assert c.x == pytest.approx(last_x + 200.0 * c.fix_age_s, abs=5.0)   # carried along the last step


def test_reader_starts_a_new_life_at_a_death_and_flags_manual_flight(tmp_path):
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks...")]
    lines += _flight(1.0, 10.0)
    lines.append(_line(20.0, "RespawnLatency: OCR edge \N{EM DASH} since_confirmed=8s no_digits_for=4.00s", "INFO"))
    lines.append(_line(22.0, "DEATH CARD: killed by 'x' with 'y' (the card on 1 of 2 reads)", "INFO"))
    lines.append(_line(24.0, "Entering state GAME_BATTLE_MANUAL. Processing callbacks..."))
    lines += _flight(25.0, 34.0)
    lines.append(_line(35.0, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit", "INFO"))
    ev = ar.parse_log(_write(tmp_path, lines))
    out, _, manual, lives = ar.extract(ev, ARENAS, life_base=100)
    s = out["crimson-canyon"]["samples"]
    before = {x.life for x in s if x.t - T0 < 16.0}
    after = {x.life for x in s if x.t - T0 > 24.0}
    assert len(before) == 1 and len(after) == 1 and before != after
    assert min(before) >= 100
    assert all(x.manual for x in s if x.t - T0 > 24.0) and not any(x.manual for x in s if x.t - T0 < 16.0)
    assert manual["fixes"] > 0 and manual["samples"] > 0
    assert out["crimson-canyon"]["crashes"] == []    # killed by an enemy, not a crash
    rearms = out["crimson-canyon"]["rearms"]
    assert len(rearms) == 1
    assert rearms[0].t - T0 == pytest.approx(31.03)  # the last fix at least 3 s before the confirmation


def test_reader_keeps_the_resupply_run_flown_in_game_battle_eject(tmp_path):
    """GAME_BATTLE_EJECT is "missiles empty" (state.py), not a death. Excluding it dropped 88%
    of a session's fixes on the first build, the resupply runs among them."""
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks..."),
             _line(0.5, "Entering state GAME_BATTLE_EJECT. Processing callbacks...")]
    lines += _flight(1.0, 10.0)
    ev = ar.parse_log(_write(tmp_path, lines))
    out, counts, _, _ = ar.extract(ev, ARENAS, life_base=0)
    assert counts["accepted"] == len(ev.fixes) - 1 > 0      # all but the last, which has no later read
    assert len({s.life for s in out["crimson-canyon"]["samples"]}) == 1


def test_reader_skips_fixes_on_maps_without_data(tmp_path):
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks...")]
    lines += [_alt(1.0, 900), _fix(1.03, 0, 0, name="NOWHERE"), _alt(2.5, 900)]
    ev = ar.parse_log(_write(tmp_path, lines))
    out, counts, _, _ = ar.extract(ev, ARENAS, life_base=0)
    assert counts["unknown-map"] == 1 and not out


def test_variants_that_share_a_minimap_share_a_record_even_with_their_own_height_map(tmp_path):
    """2026-11-27: Icebound Snow had its own record, with 2 re-arms and no golden path, while
    Icebound had 30 and 6; their height maps differ in 499 of 2.56 million cells. Snow is listed
    first here: the record still takes Icebound's own height map."""
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "terrain_service:\n  maps:\n"
        "    ICEBOUND SNOW:\n      minimap: d/arctic-3-minimap.png\n      height: d/arctic-3-snow-height-16m.npz\n"
        "    ICEBOUND:\n      minimap: d/arctic-3-minimap.png\n      height: d/arctic-3-height-16m.npz\n"
        "    ICEBOUND NIGHT:\n      minimap: d/arctic-3-minimap.png\n      height: d/arctic-3-height-16m.npz\n")
    arena_of, height_of, minimap_of = ar.arenas_from_config(str(cfg))
    assert arena_of == {"ICEBOUND": "arctic-3", "ICEBOUND NIGHT": "arctic-3", "ICEBOUND SNOW": "arctic-3"}
    assert height_of == {"arctic-3": "d/arctic-3-height-16m.npz"}
    assert minimap_of["arctic-3"] == "d/arctic-3-minimap.png"
    assert ar.arena_aliases(str(cfg)) == {"arctic-3-snow": "arctic-3"}


def test_an_extraction_under_an_old_key_is_pooled_into_its_arena():
    own = {"samples": np.ones((2, 6)), "crashes": np.zeros((0, 5)), "rearms": np.ones((1, 5)),
           "runs": np.array([[10.0, 20.0, 0.0], [30.0, 40.0, 1.0]]),
           "run_track": np.array([[0, 10.0, 1.0, 1.0], [1, 30.0, 2.0, 2.0]])}
    old = {"samples": np.full((3, 6), 2.0), "crashes": np.ones((1, 5)), "rearms": np.zeros((0, 5)),
           "runs": np.array([[50.0, 60.0, 2.0]]), "run_track": np.array([[0, 50.0, 3.0, 3.0]])}
    entry = ar.pool_arenas({"arenas": {"arctic-3": own, "arctic-3-snow": old}}, {"arctic-3-snow": "arctic-3"})
    pooled = entry["arenas"]
    assert set(pooled) == {"arctic-3"}
    assert len(pooled["arctic-3"]["samples"]) == 5 and len(pooled["arctic-3"]["crashes"]) == 1
    assert pooled["arctic-3"]["runs"][:, 0].tolist() == [10.0, 30.0, 50.0]
    assert pooled["arctic-3"]["run_track"][:, 0].tolist() == [0, 1, 2]      # snow's run 0 is run 2 now
    alone = ar.pool_arenas({"arenas": {"arctic-3-snow": old}}, {"arctic-3-snow": "arctic-3"})
    assert set(alone["arenas"]) == {"arctic-3"}
    assert ar.pool_arenas(None, {"a": "b"}) is None


def test_a_pruned_log_cached_under_an_old_key_counts_for_its_arena(tmp_path):
    log = _session(tmp_path)
    cache = str(tmp_path / "cache")
    old_key = {name: key + "-own" for name, key in ARENAS.items()}
    ar.collect([str(log)], old_key, cache)
    log.unlink()
    entries, notes = ar.collect([], ARENAS, cache, alias={k + "-own": k for k in ARENAS.values()})
    assert notes["kept"] == 1 and "crimson-canyon" in entries[0][1]["arenas"]
    assert len(entries[0][1]["arenas"]["crimson-canyon"]["samples"]) > 0


def test_the_shipped_config_names_a_height_map_for_every_terrain_map():
    arena_of, height_of, _ = ar.arenas_from_config("wingman/config.yaml")
    assert "CRIMSON CANYON" in arena_of
    assert arena_of["CRIMSON CANYON SUNRISE"] == arena_of["CRIMSON CANYON"]
    assert arena_of["ICEBOUND SNOW"] == arena_of["ICEBOUND"] == "arctic-3"
    assert height_of["arctic-3"].endswith("arctic-3-day/arctic-3-height-16m.npz")
    assert set(arena_of.values()) == set(height_of)


# --- the per-log cache ------------------------------------------------------------------

def _session(tmp_path, name="wingman_20261126_120000.log", end=20.0):
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks...")] + _flight(1.0, end)
    path = logs / name
    path.write_text("".join(sorted(lines, key=lambda line: line[:23])))
    return path


def test_a_pruned_log_still_counts_from_its_cache(tmp_path):
    """Wingman deletes its oldest rotated logs at each start (about eight days kept): on
    2026-11-26 a rebuild lost a log between the listing and the open, and every log older than
    that window had already left the record."""
    log = _session(tmp_path)
    cache = str(tmp_path / "cache")
    entries, notes = ar.collect([str(log)], ARENAS, cache)
    assert notes["parsed"] == 1 and len(entries) == 1
    first = entries[0][1]["arenas"]["crimson-canyon"]["samples"]
    log.unlink()
    entries, notes = ar.collect([], ARENAS, cache)
    assert notes["kept"] == 1
    again = entries[0][1]["arenas"]["crimson-canyon"]["samples"]
    np.testing.assert_array_equal(first, again)


def test_a_current_cache_is_used_and_a_changed_log_is_read_again(tmp_path):
    log = _session(tmp_path)
    cache = str(tmp_path / "cache")
    ar.collect([str(log)], ARENAS, cache)
    _, notes = ar.collect([str(log)], ARENAS, cache)
    assert notes["cached"] == 1 and notes["parsed"] == 0
    _session(tmp_path, end=40.0)                     # same name, more flight
    entries, notes = ar.collect([str(log)], ARENAS, cache)
    assert notes["parsed"] == 1
    assert len(entries[0][1]["arenas"]["crimson-canyon"]["samples"]) > 12


def test_a_log_that_vanishes_is_skipped_and_the_live_log_is_never_cached(tmp_path):
    cache = tmp_path / "cache"
    entries, notes = ar.collect([str(tmp_path / "logs" / "wingman_gone.log")], ARENAS, str(cache))
    assert notes["vanished"] == 1 and entries == []
    live = _session(tmp_path, name="wingman.log")
    entries, notes = ar.collect([str(live)], ARENAS, str(cache))
    assert notes["parsed"] == 1 and len(entries) == 1
    assert not cache.exists() or not list(cache.iterdir())


def test_a_configured_map_with_no_fix_still_gets_an_empty_record(tmp_path):
    """2026-12-21: Colossus was flown before terrain_service knew it, so no log held a fix on it,
    and with no record export_scene.py drew no scene and `make airspace` could not show the map."""
    maps = {}
    for name, key in (("CRIMSON CANYON SUNRISE", "crimson-canyon"), ("COLOSSUS", "colossus")):
        folder = tmp_path / f"{key}-day"
        folder.mkdir()
        height = folder / f"{key}-height-16m.npz"
        np.savez(height, top=np.zeros((160, 160), np.float32), cell=16.0, origin=-1280.0, water=0.0)
        maps[name] = {"minimap": str(folder / f"{key}-minimap.png"), "height": str(height)}
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"terrain_service": {"maps": maps}}))
    log = _session(tmp_path)
    assert ar.main([str(log), "--config", str(cfg), "--cache-dir", ""]) == 0
    flown = AirspaceRecord.load(str(tmp_path / "crimson-canyon-day" / "crimson-canyon-airspace.npz"))
    empty = AirspaceRecord.load(str(tmp_path / "colossus-day" / "colossus-airspace.npz"))
    assert flown.passes.sum() > 0
    assert empty.passes.sum() == 0 and not np.isfinite(empty.floor).any()


def test_lives_stay_separate_across_cached_logs(tmp_path):
    a = _session(tmp_path, name="wingman_20261126_110000.log")
    b = _session(tmp_path, name="wingman_20261126_120000.log")
    entries, _ = ar.collect([str(a), str(b)], ARENAS, str(tmp_path / "cache"))
    assert [e[1]["lives"] for e in entries] == [2, 2]
    # each log numbers its own lives from 0; main() offsets them so two logs never share one
    assert all(int(e[1]["arenas"]["crimson-canyon"]["samples"][:, 4].min()) >= 0 for e in entries)


# --- the planner's query (phase 2) --------------------------------------------------------

def _two_pass(x, z, alt):
    return [Sample(0.0, x, z, alt, life=1), Sample(9.0, x, z, alt, life=2)]


def test_query_free_needs_a_trusted_floor_cleared_by_the_margin():
    rec, _ = _rec(_two_pass(32.0, 32.0, 500.0) + [Sample(0.0, 600.0, 600.0, 500.0, life=1)])
    q = AirspaceQuery(rec, margin_side=0.0, margin_up=50.0)
    codes = q.points([32.0, 32.0, 600.0, -600.0], [32.0, 32.0, 600.0, -600.0], [560.0, 540.0, 900.0, 900.0])
    assert codes.tolist() == [FREE, NOT_KNOWN, NOT_KNOWN, NOT_KNOWN]   # cleared; under the margin; one pass; unflown


def test_query_holds_a_point_to_higher_floors_within_the_side_margin_only():
    near = _two_pass(32.0 + CELL, 32.0, 800.0)              # the next cell east, 64 m away
    far = _two_pass(32.0 - 4 * CELL, 32.0, 2000.0)          # four cells west, 256 m away
    rec, _ = _rec(_two_pass(32.0, 32.0, 500.0) + near + far)
    q = AirspaceQuery(rec, margin_side=100.0, margin_up=50.0)
    assert q.points([32.0], [32.0], [600.0]).tolist() == [NOT_KNOWN]  # under 800 + 50 next door
    assert q.points([32.0], [32.0], [860.0]).tolist() == [FREE]       # the far 2,000 m floor is not held against it


def test_query_ground_comes_from_the_mesh_and_beats_the_record():
    top = np.zeros((160, 160), np.float32)
    top[82, 82] = 900.0                                     # a 16 m spike inside the cell at x, z 0..64
    floor = np.full_like(top, np.nan)
    ceil = np.full_like(top, np.nan)
    hm = HeightMap(top, 16.0, -1280.0, floor, ceil)
    rec, _ = _rec(_two_pass(8.0, 8.0, 300.0))               # flown at 300 m in the cell's corner
    q = AirspaceQuery(rec, hm, margin_side=0.0, margin_up=50.0)
    spike = (16.0 * 2 + 8.0, 16.0 * 2 + 8.0)                # the spike's 16 m cell
    assert q.points([8.0, spike[0]], [8.0, spike[1]], [400.0, 400.0]).tolist() == [FREE, GROUND]
    floor[82, 82], ceil[82, 82] = 0.0, 600.0                # now an arch over free air
    q = AirspaceQuery(rec, HeightMap(top, 16.0, -1280.0, floor, ceil), margin_side=0.0, margin_up=50.0)
    assert q.points([spike[0]], [spike[1]], [400.0]).tolist() == [FREE]


def test_query_path_is_its_worst_point_and_names_the_first_that_is_not_free():
    rec, _ = _rec(_two_pass(32.0, 32.0, 500.0) + _two_pass(32.0 + CELL, 32.0, 500.0))
    q = AirspaceQuery(rec, margin_side=0.0, margin_up=50.0)
    assert q.path([32.0, 96.0], [32.0, 32.0], [600.0, 600.0]) == (FREE, None)
    assert q.path([32.0, 96.0, 160.0], [32.0, 32.0, 32.0], [600.0, 600.0, 600.0]) == (NOT_KNOWN, 2)
    assert q.path([], [], []) == (NOT_KNOWN, None)


# --- re-arms flown by hand ----------------------------------------------------------------

def _bt(t, missiles):
    return _line(t, f"BT[active]: selected=Climb missiles={missiles} rings=0/0/4 alt=900 hdg=90")


def _manual_session(tmp_path, counts, state="GAME_BATTLE_MANUAL"):
    """A battle tick every 1.5 s from 1 s, each with a tick line carrying the next missile count."""
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks..."),
             _line(0.5, f"Entering state {state}. Processing callbacks...")]
    lines += _flight(1.0, 1.0 + 1.5 * (len(counts) - 1))
    lines += [_bt(1.0 + 1.5 * k + 0.01, n) for k, n in enumerate(counts)]
    return ar.parse_log(_write(tmp_path, lines))


def test_a_ring_flown_by_hand_is_a_rearm_placed_like_wingmans():
    """Wingman logs `confirmed ammo` only from its own pursuit: 1 of 318 re-arms on record by
    2026-11-26 was flown by hand. The missile count on the tick line shows the operator's."""
    ev = _manual_session(tmp_path=_tmp(), counts=[0, 0, 0, None, 0, 0, 4, 4, 4, 4, 4, 4])
    tl = ar.Timeline(ev, 0)
    rearms = ar.manual_rearms(ev, tl)
    assert [round(t - T0, 2) for t in rearms] == [10.01]        # the first read of the new count
    out, _, _, _ = ar.extract(ev, ARENAS, 0)
    placed, = out["crimson-canyon"]["rearms"]
    assert 4.0 <= rearms[0] - placed.t <= 6.0 + 0.1               # the last fix 3 to 6 s before it


@pytest.mark.parametrize("counts, state", [
    ([4, None, 4, None, 4, 4, None, 4], "GAME_BATTLE_MANUAL"),   # flicker to None is not a rise
    ([0, 0, 75, 75, 0, 0], "GAME_BATTLE_MANUAL"),                # a misread is not a re-arm
    ([0, 4, 0, 4, 0, 4], "GAME_BATTLE_MANUAL"),                  # never stable twice running
    ([0, 0, 4, 4, 4], "GAME_BATTLE"),                            # wingman's own: logged as confirmed ammo
], ids=["flicker", "misread", "unstable", "not-manual"])
def test_noise_and_wingmans_own_flight_are_not_manual_rearms(counts, state):
    ev = _manual_session(tmp_path=_tmp(), counts=counts, state=state)
    assert ar.manual_rearms(ev, ar.Timeline(ev, 0)) == []


def _named_lines(counts, names, respawn_at=()):
    """`_manual_session`'s lines with the selected weapon on each tick line (wpn=, since 2026-12-01)."""
    lines = [_line(0.0, "Entering state GAME_BATTLE. Processing callbacks..."),
             _line(0.5, "Entering state GAME_BATTLE_MANUAL. Processing callbacks...")]
    lines += _flight(1.0, 1.0 + 1.5 * (len(counts) - 1))
    lines += [_line(1.0 + 1.5 * k + 0.01,
                    f"BT[active]: selected=Idle missiles={n} rings=0/0/4 absent=0s "
                    f"respawn={k in respawn_at} alt=900 hdg=90 wpn={w}")
              for k, (n, w) in enumerate(zip(counts, names, strict=True))]
    return lines


def _manual_session_named(counts, names, respawn_at=()):
    return ar.parse_log(_write(_tmp(), _named_lines(counts, names, respawn_at)))


_PHOENIX, _APHID = "AIM-54_Phoenix", "R-60_Aphid"
_SPARROW, _POD = "AIM-7E_Sparrow", "LAU-3_Hydra_Rocket_Pod"


@pytest.mark.parametrize("counts, names, respawn_at, held", [
    ([2] * 6 + [6] * 6, [_PHOENIX] * 12, (), True),                 # 2/6 to 6/6 on the Phoenix rack
    ([2] * 6 + [6] * 6, [_PHOENIX] * 6 + [_APHID] * 6, (), False),  # a rack switch: another rack's count
    ([2] * 6 + [6] * 6, [_PHOENIX] * 7 + [_APHID] * 5, (), False),  # the name lands a tick after the count
    ([2] * 6 + [6] * 6, [_PHOENIX] * 5 + ["-", "-"] + [_PHOENIX] * 5, (), True),  # unread names skip
    ([2] * 6 + [6] * 6, [_PHOENIX] * 6 + ["AIM-54_Phoemx"] * 6, (), True),  # an OCR slip is one weapon
    ([4] * 6 + [6] * 6, [_SPARROW] * 7 + ["KIM-ZE_spew"] + [_SPARROW] * 4, (), True),  # one odd read
    ([2] * 6 + [6] * 6, ["-"] * 12, (), False),                      # no name read: not shown
    # 2026-12-01 06:57:45: a switch to the rocket pod, its count falling as it fires.
    ([6] * 4 + [40, 30, 19] + [11] * 5, [_SPARROW] * 4 + [_POD] * 8, (), False),
    # 2026-12-01 06:56:28: a death; the next life's racks are full.
    ([3] * 4 + [None] + [6] * 6, [_SPARROW] * 4 + ["-"] + [_SPARROW] * 6, (4,), False),
], ids=["same-rack", "rack-switch", "name-lags", "unread", "ocr-slip", "odd-name",
        "never-read", "pod-fired", "respawn"])
def test_a_hand_flown_rearm_is_held_only_when_the_watch_confirms_it_on_one_rack(
        counts, names, respawn_at, held):
    """2026-12-01 03:46:50 and 03:47:42, Crimson Canyon: the operator re-armed twice by hand at a ring
    the record never learned. A rack switch or a respawn moves the count as a re-arm does, and a
    weapon name read either side of the rise did not tell them apart: 06:57:45 and 06:56:28 passed."""
    ev = _manual_session_named(counts, names, respawn_at)
    assert ev.hand_watch is False                                   # written before the watch
    out, _, _, _ = ar.extract(ev, ARENAS, 0)
    rows = out["crimson-canyon"]["rearms"]
    assert [r.held for r in rows] == ([True] if held else [False] * len(rows))
    assert all(r.manual for r in rows)


def test_a_rearm_fired_at_once_is_placed_from_its_first_read_not_its_confirmation():
    """2026-12-01 07:10:39: 1 rose to 6 and was fired to 5 before three reads agreed; the count that
    confirmed came 11 s later, further from the ring."""
    counts = [1] * 4 + [6, 6, 5, 5, 5, 4, 3, 3, 3]
    ev = _manual_session_named(counts, [_SPARROW] * len(counts))
    rose = T0 + 1.0 + 1.5 * 4 + 0.01
    assert ev.hand_replayed == [pytest.approx(rose)]
    out, _, _, _ = ar.extract(ev, ARENAS, 0)
    placed, = out["crimson-canyon"]["rearms"]
    assert placed.held and rose - ar.REARM_FIX_WINDOW_S <= placed.t <= rose


def test_a_log_written_with_the_watch_takes_its_live_lines_not_a_replay():
    """The live watch dedupes OCR reads the tick lines cannot see, so its lines are the record's."""
    lines = _named_lines([2] * 6 + [6] * 6, [_PHOENIX] * 12)
    lines.append(_line(0.2, "RESUPPLY: hand re-arm watch on (GAME_BATTLE_MANUAL, rack by weapon name)",
                       "INFO"))
    ev = ar.parse_log(_write(_tmp(), lines))
    assert ev.hand_watch and ev.hand_rearms == [] and len(ev.hand_replayed) == 1
    out, _, _, _ = ar.extract(ev, ARENAS, 0)
    assert [r.held for r in out["crimson-canyon"]["rearms"]] == [False]   # the live watch said no

    lines.append(_line(13.0, "RESUPPLY: confirmed by hand ammo=6 was=2 wpn=AIM-54_Phoenix rose=3.0s",
                       "INFO"))
    ev = ar.parse_log(_write(_tmp(), lines))
    assert ev.hand_rearms == [pytest.approx(T0 + 10.0)]
    out, _, _, _ = ar.extract(ev, ARENAS, 0)
    placed, = out["crimson-canyon"]["rearms"]
    assert placed.manual and placed.held and T0 + 10.0 - ar.REARM_FIX_WINDOW_S <= placed.t <= T0 + 10.0


def test_a_log_from_before_the_weapon_was_logged_holds_no_rearm():
    ev = _manual_session(tmp_path=_tmp(), counts=[0, 0, 0, None, 0, 0, 4, 4, 4, 4, 4, 4])
    assert ev.hand_replayed == []
    out, _, _, _ = ar.extract(ev, ARENAS, 0)
    placed, = out["crimson-canyon"]["rearms"]
    assert placed.manual and not placed.held


def test_the_cache_keeps_held_and_an_older_entry_reads_it_as_not_held():
    path = _write(_tmp(), _named_lines([2] * 6 + [6] * 6, [_PHOENIX] * 12))
    rows = ar.extract_log(path, ARENAS)["arenas"]["crimson-canyon"]["rearms"]
    assert rows.shape == (1, ar._COLUMNS["rearms"]) == (1, 6)
    assert rows[0, 4:].tolist() == [1.0, 1.0]                            # manual, held
    np.testing.assert_array_equal(ar._width(np.array([[1.0, 2.0, 3.0, 400.0, 1.0]]), 6),
                                  [[1.0, 2.0, 3.0, 400.0, 1.0, 0.0]])  # cached before: not held


def _tmp():
    import tempfile
    return Path(tempfile.mkdtemp())


def test_a_cache_written_before_rearms_carried_manual_still_loads():
    """A log cached under version 1 and since deleted keeps its four-column re-arm rows."""
    old = np.array([[1.0, 2.0, 3.0, 400.0]])
    np.testing.assert_array_equal(ar._width(old, 5), [[1.0, 2.0, 3.0, 400.0, 0.0]])
    assert ar._width(np.zeros((0,)), 5).shape == (0, 5)


# --- the session loop rebuilds the record (Makefile `r`) ----------------------------------

def _r_recipe() -> str:
    lines = Path("Makefile").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("r: "))
    body = []
    for line in lines[start + 1:]:
        if not line.startswith("\t"):
            break
        body.append(line)
    return "\n".join(body)


def test_the_session_loop_rebuilds_the_record_detached_after_wingman_exits():
    """Design 017: `make airspace-build` after every session, so the record, the candidates and the
    scenes follow the flying without anyone running it. It must not hold the relaunch, must not
    change the exit status the ADR 202 loop reads, and must not name $(MAKE): a recipe line that
    does runs even under `make -n` (2026-11-23, `make -n r3` started wingman)."""
    recipe = _r_recipe()
    status_at = recipe.index("status=$$?")
    rebuild_at = recipe.index("if [ -d test_screenshots/terrain ]")
    assert status_at < rebuild_at < recipe.index("done;")
    rebuild = recipe[rebuild_at:recipe.index("fi;", rebuild_at) + 3]
    assert "airspace-build" in rebuild
    assert "$(CYCLE_MAKE)" in rebuild and "$(MAKE)" not in rebuild
    assert "& )" in rebuild                      # detached: the relaunch does not wait for it
    assert "nice -n" in rebuild


def test_a_rearm_takes_the_nearest_clean_altitude_either_side_of_its_fix():
    """2026-11-26 21:20, Stormbreak: both readings before the operator's re-arm fix were rejected
    for a speed misread, and the re-arm was dropped. A point needs only one clean altitude nearby."""
    readings = [(10.0, 1500.0, True), (12.0, 1513.0, False), (13.5, 7510.0, False), (15.0, 1490.0, True)]
    rt = [r[0] for r in readings]
    assert ar._nearest_clean(rt, readings, 13.6, 3.0) == 3          # 1.4 s after, not 3.6 s before
    assert ar._nearest_clean(rt, readings, 13.6, 1.0) is None


def test_a_rejected_reading_keeps_its_altitude_when_a_clean_one_nearby_agrees():
    """The filter rejects a reading whole; a speed misread should not cost a good altitude."""
    readings = [(10.0, 1514.0, True), (11.5, 1513.0, False), (13.0, 7510.0, False), (14.5, 1490.0, True),
                (30.0, 900.0, False)]
    ar._rescue_altitudes(readings)
    assert [c for _, _, c in readings] == [True, True, False, True, False]   # 7,510 and the lone one stay out
