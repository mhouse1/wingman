"""Design 017 phase 5b: the golden paths in shadow (wingman/golden_path.py, GOLDENPATH: lines)."""

import json
import logging
import os
import threading

import numpy as np
import pytest

from wingman import controller as controller_module
from wingman import golden_path as gpm
from wingman.golden_path import GoldenArena, GoldenPaths, distance_to_path
from wingman.terrain_service import Fix, TerrainReading
from wingman.tick_handlers import BehaviorTreeHandler

T0 = 1_795_000_000.0


def _path(pid, site, side, score, pts, pinned=False):
    return {"id": pid, "site": site, "side": side, "score": score, "pinned": pinned,
            "rearm": list(pts[-1][1:4]), "waypoints": [list(p) for p in pts]}


def _east_path(pid, site, score, z=0.0, alt=1500.0, pinned=False):
    """A path flying east along z, re-arming at x=3000."""
    pts = [(T0 + k, -3000.0 + 600.0 * k, z, alt) for k in range(11)]
    return _path(pid, site, "E", score, pts, pinned)


def _golden(tmp_path, paths, sites=((3000.0, 0.0), (-3000.0, 0.0)), with_sites=True):
    height = tmp_path / "testarena-height-16m.npz"
    data = {"arena": "testarena", "paths": paths}
    if with_sites:
        data["sites"] = [list(s) for s in sites]
    (tmp_path / "testarena-golden.json").write_text(json.dumps(data))
    return {"TEST MAP": {"height": str(height), "minimap": str(tmp_path / "testarena-minimap.png")}}


def test_the_golden_file_sits_beside_the_arenas_height_map_under_the_arena_key():
    files = gpm.golden_files({
        "CRUCIBLE": {"minimap": "x/crucible-day/crucible-minimap.png", "height": "x/crucible-day/crucible-height-16m.npz"},
        "ICEBOUND SNOW": {"minimap": "x/a/arctic-3-minimap.png", "height": "x/a/arctic-3-snow-height-16m.npz"},
        "ICEBOUND": {"minimap": "x/a/arctic-3-minimap.png", "height": "x/a/arctic-3-height-16m.npz"}})
    assert files["CRUCIBLE"] == os.path.join("x/crucible-day", "crucible-golden.json")
    assert files["ICEBOUND SNOW"] == files["ICEBOUND"] == os.path.join("x/a", "arctic-3-golden.json")


def test_the_shipped_config_gives_icebound_snow_icebounds_golden_paths():
    import yaml
    with open("wingman/config.yaml") as fh:
        maps = yaml.safe_load(fh)["terrain_service"]["maps"]
    files = gpm.golden_files(maps)
    assert files["ICEBOUND SNOW"] == files["ICEBOUND"] and files["ICEBOUND"].endswith("arctic-3-golden.json")


def test_distance_to_path_is_the_distance_to_the_nearest_segment():
    pts = np.array([[0, 0.0, 0.0, 100.0], [1, 1000.0, 0.0, 200.0], [2, 1000.0, 1000.0, 300.0]])
    d, k = distance_to_path(400.0, 300.0, pts)
    assert d == pytest.approx(300.0) and k == 0           # beside the first leg, nearer its start
    d, k = distance_to_path(1300.0, 900.0, pts)
    assert d == pytest.approx(300.0) and k == 2           # beside the second leg, near its end
    assert distance_to_path(3.0, 4.0, pts[:1]) == (pytest.approx(5.0), 0)


def test_a_file_without_sites_takes_each_from_where_its_paths_rearmed(tmp_path):
    a = GoldenArena.from_json({"paths": [_east_path(1, 1, 0.5), _east_path(2, 1, 0.4, z=200.0),
                                         {"id": 9, "site": None, "waypoints": [[T0, 0, 0, 0]]}]})
    assert len(a.paths) == 2                              # the path at no site is dropped
    assert np.isnan(a.sites[0][0])                        # site 0 has no path, so no position
    assert a.sites[1] == pytest.approx((3000.0, 100.0))
    assert a.site_alt(1) is None                          # and no height of its own


def test_the_reading_carries_the_rings_own_height_from_the_file(tmp_path):
    """ADR 206 D8 (revised 2026-12-03): the ring's height is its re-arms' median, [x, z, alt]."""
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)],
                                 sites=((3000.0, 0.0, 1164.0), (-3000.0, 0.0))))
    for k, x in enumerate((-2100.0, -1800.0, -1500.0)):
        golden.note_fix("TEST MAP", T0 + 1.5 * k, x, 50.0)
    seen = golden.observe("TEST MAP", -1500.0, 50.0, 1620.0)
    assert seen.ring == 0 and seen.ring_alt == pytest.approx(1164.0)
    assert "1164" not in seen.log_text("TEST MAP")


def test_the_ring_headed_for_is_the_nearest_one_ahead_not_the_nearest(tmp_path):
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)]))
    # flying east at x=-1500: ring 1 (x=-3000) is nearer but behind, ring 0 (x=3000) is ahead
    for k, x in enumerate((-2100.0, -1800.0, -1500.0)):
        golden.note_fix("TEST MAP", T0 + 1.5 * k, x, 50.0)
    seen = golden.observe("TEST MAP", -1500.0, 50.0, 1620.0)
    assert seen.ring == 0 and seen.ring_m == pytest.approx(4500.0, abs=1.0)
    assert seen.heading == "E" and seen.ring_off_deg < 2.0
    assert seen.best["id"] == 3 and seen.off_m == pytest.approx(50.0) and seen.dalt_m == pytest.approx(120.0)
    text = seen.log_text("TEST MAP")
    assert "ring=0" in text and "best=#3 side=E score=0.70" in text and "on_side=yes" in text
    assert "off_m=50 dalt=+120 paths=1" in text


def test_far_off_the_path_there_is_no_height_above_it(tmp_path):
    """2026-11-27 18:12, Crucible: 1.4 to 2.1 km off path #66 the nearest point in plan flipped
    between its re-arm end and its transit climb, and dalt swung -1529, -347, -1542, +343 m on a
    smooth climb from 1,251 to 2,097 m."""
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)]))
    for k, x in enumerate((-2100.0, -1800.0, -1500.0)):
        golden.note_fix("TEST MAP", T0 + 1.5 * k, x, gpm.DALT_NEAR_M + 100.0)
    seen = golden.observe("TEST MAP", -1500.0, gpm.DALT_NEAR_M + 100.0, 1620.0)
    assert seen.off_m == pytest.approx(gpm.DALT_NEAR_M + 100.0) and seen.dalt_m is None
    assert " dalt=- " in seen.log_text("TEST MAP")


def test_with_no_heading_the_ring_is_the_nearest(tmp_path):
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)]))
    golden.note_fix("TEST MAP", T0, -1500.0, 50.0)          # one fix: no track yet
    seen = golden.observe("TEST MAP", -1500.0, 50.0, None)
    assert seen.ring == 1 and seen.heading is None and seen.best is None
    assert seen.log_text("TEST MAP").endswith("heading=- best=none")


def test_a_pinned_path_is_best_whatever_its_score_and_on_side_compares_headings(tmp_path):
    pinned = _east_path(8, 0, 0.2, z=400.0, pinned=True)
    pinned["side"] = "NE"
    golden = GoldenPaths(_golden(tmp_path, [pinned, _east_path(3, 0, 0.9)]))   # the file's order
    for k, x in enumerate((0.0, 300.0, 600.0)):
        golden.note_fix("TEST MAP", T0 + 1.5 * k, x, 0.0)
    seen = golden.observe("TEST MAP", 600.0, 0.0, None)
    assert seen.best["id"] == 8 and seen.paths_at_ring == 2
    assert "pinned on_side=no off_m=400 dalt=- paths=2" in seen.log_text("TEST MAP")


def test_a_gap_or_another_map_starts_the_track_again(tmp_path):
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)]))
    golden.note_fix("TEST MAP", T0, 0.0, 0.0)
    golden.note_fix("TEST MAP", T0 + 1.5, 300.0, 0.0)
    assert golden.heading() == pytest.approx(90.0)
    golden.note_fix("TEST MAP", T0 + 1.5 + gpm.MAX_GAP_S + 0.1, 300.0, 300.0)
    assert golden.heading() is None
    golden.note_fix("OTHER", T0 + 7.0, 300.0, 600.0)
    assert golden.heading() is None
    for k in range(8):                                    # the track keeps only APPROACH_S
        golden.note_fix("OTHER", T0 + 8.0 + k, 300.0 + 100.0 * k, 600.0)
    assert golden._track[-1][0] - golden._track[0][0] <= gpm.APPROACH_S


def test_a_rebuilt_file_is_read_again_and_a_missing_one_gives_nothing(tmp_path, monkeypatch):
    maps = _golden(tmp_path, [_east_path(3, 0, 0.7)])
    golden = GoldenPaths(maps)
    assert golden.arena("TEST MAP").best_at(0)["id"] == 3
    monkeypatch.setattr(gpm, "RELOAD_CHECK_S", 0.0)
    _golden(tmp_path, [_east_path(5, 0, 0.8)])
    st = os.stat(tmp_path / "testarena-golden.json")
    os.utime(tmp_path / "testarena-golden.json", (st.st_atime, st.st_mtime + 10))
    assert golden.arena("TEST MAP").best_at(0)["id"] == 5
    assert golden.arena("NO SUCH MAP") is None
    assert GoldenPaths({"M": {"height": str(tmp_path / "gone-height-16m.npz")}}).arena("M") is None
    assert GoldenPaths({"M": {"minimap": "m.png"}}).arena("M") is None      # no height map: no arena


# --- the tick: logged only in a resupply run ------------------------------------------------

def _controller(monkeypatch):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    from wingman.controller import Controller
    from wingman.controller_config import ControllerConfig
    return Controller((0, 0, 1920, 1200), exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True))


def test_the_tick_logs_goldenpath_only_while_a_resupply_run_is_under_way(tmp_path, monkeypatch, caplog):
    ctrl = _controller(monkeypatch)
    assert ctrl.resupply_run_active() is False            # the pursuit loop has not started
    handler = BehaviorTreeHandler(None, ctrl, {})
    handler.set_golden_paths(GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)])))

    def tick(k):
        fix = Fix(T0 + 1.5 * k, -2100.0 + 300.0 * k, 0.0, 0.9, 0.4)
        handler._observe_golden("TEST MAP", TerrainReading(fix=fix), 1500.0)

    with caplog.at_level(logging.DEBUG, logger="wingman.tick_handlers"):
        tick(0)
        tick(1)                                           # not in a run: the track is fed, nothing logged
        ctrl._resupply_run_active = True                  # as the pursuit loop sets it
        tick(2)
        handler._observe_golden("TEST MAP", TerrainReading(fix=None, reason="no-compass"), 1500.0)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("GOLDENPATH: map=")]
    assert len(lines) == 1
    assert "ring=0" in lines[0] and "heading=E" in lines[0] and "best=#3" in lines[0]


def test_golden_paths_can_be_turned_off(tmp_path):
    handler = BehaviorTreeHandler(None, None, {})
    handler.set_golden_paths(GoldenPaths(_golden(tmp_path, []), enabled=False))
    assert handler._golden is None
