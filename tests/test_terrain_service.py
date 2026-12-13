"""Design 020 Phase 4: the shadow terrain service — fix on the map, time to impact, and its TERRAIN: line.

Synthetic data only: a smooth random texture standing for the game's minimap, a
height map with a wall, and minimap crops cut from the texture at a known place
and heading. The real map data is built offline and is not in the repository.
"""
import logging
import threading
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
import yaml

from constants import CONFIG_PATH
from wingman.analyzer import GameStateAnalyzer
from wingman.state import GameState
from wingman.terrain_service import TerrainService
from wingman.tick_handlers import BehaviorTreeHandler

SPAN = 20000.0          # the texture covers ±10 km
MPP = 34.0              # metres per crop pixel at 320 px


@pytest.fixture(scope="module")
def texture():
    rng = np.random.default_rng(7)
    small = cv2.GaussianBlur(rng.random((400, 400)).astype(np.float32), (0, 0), 2.0)
    small = (small - small.min()) / (small.max() - small.min()) * 255.0
    return cv2.resize(small, (2048, 2048), interpolation=cv2.INTER_CUBIC).clip(0, 255).astype(np.uint8)


def _write_map(tmp_path, texture, top=None):
    mm = tmp_path / "minimap.png"
    cv2.imwrite(str(mm), texture)
    if top is None:
        top = np.full((1600, 1600), -232.3, np.float32)
    hm = tmp_path / "height.npz"
    np.savez(hm, top=top, cell=16.0, origin=-12800.0)
    return {"minimap": str(mm), "height": str(hm)}


def _crop(texture, x, z, north_bearing, size=320):
    """The minimap as the game draws it at (x, z): north-up texture, turned so N sits at `north_bearing`."""
    s = texture.shape[0] / SPAN                              # texture pixels per metre
    centre = ((x + SPAN / 2) * s, (SPAN / 2 - z) * s)
    side = int(round(size * MPP * s))
    patch = cv2.getRectSubPix(texture, (side, side), centre)
    north_up = cv2.resize(patch, (size, size), interpolation=cv2.INTER_LINEAR)
    turn = cv2.getRotationMatrix2D(((size - 1) / 2, (size - 1) / 2), -north_bearing, 1.0)
    return cv2.cvtColor(cv2.warpAffine(north_up, turn, (size, size)), cv2.COLOR_GRAY2BGR)


@pytest.mark.parametrize("x, z, bearing", [(0, 0, 0), (1200, -2500, 37), (-3000, 1800, -120)])
def test_a_fix_lands_where_the_crop_was_cut(tmp_path, texture, x, z, bearing):
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture)}})
    fix = svc.fix("M", _crop(texture, x, z, bearing), bearing, now=0.0)
    assert fix is not None
    assert abs(fix.x - x) < 2 * MPP and abs(fix.z - z) < 2 * MPP


def test_a_fix_reaches_the_arena_edge(tmp_path, texture):
    """The first search could not place a fix more than 5.7 km out: the template had to fit inside
    the texture, so spawns near the edge were pinned to it (Design 020, Phase 1 correction)."""
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture)}})
    fix = svc.fix("M", _crop(texture, -4300, -8000, 20), 20, now=0.0)
    assert fix is not None
    assert abs(fix.x + 4300) < 2 * MPP and abs(fix.z + 8000) < 2 * MPP


def test_the_search_near_the_last_fix_agrees_with_the_whole_map(tmp_path, texture):
    """Near the last fix the search covers a window (a fifth of the cost); it must find the same place."""
    maps = {"M": _write_map(tmp_path, texture)}
    near, whole = TerrainService({"maps": maps}), TerrainService({"maps": maps, "max_fix_gap_s": 0.2})
    for svc in (near, whole):
        svc.observe("M", _crop(texture, 2000, 3000, 45), 45, 1500.0, 0.0, now=0.0)
    a = near.observe("M", _crop(texture, 2200, 3150, 50), 50, 1500.0, 0.0, now=1.5).fix
    b = whole.observe("M", _crop(texture, 2200, 3150, 50), 50, 1500.0, 0.0, now=1.5).fix
    assert a is not None and b is not None
    assert abs(a.x - b.x) < 1.0 and abs(a.z - b.z) < 1.0


def test_a_featureless_crop_gives_no_fix(tmp_path, texture):
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture)}})
    assert svc.fix("M", np.full((317, 320, 3), 90, np.uint8), 0.0, now=0.0) is None


def test_time_to_impact_meets_a_wall_and_the_margin_reading_is_logged(tmp_path, texture):
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + 500 // 16:] = 1000.0                       # a 1,000 m wall from x = 500 m eastward
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)}, "horizon_s": 3.0,
                          "clearance_margin_m": 200.0})
    data = svc._data("M")
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 500.0, 0.0) == pytest.approx(2.0, abs=0.15)
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 1500.0, 0.0) is None      # clears the wall
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 1150.0, -100.0) == pytest.approx(2.0, abs=0.15)

    # Through observe(): two fixes 1 s apart, flying east at 250 m/s toward the wall at HUD 1,150 m.
    # It clears the wall by 150 m, inside the 200 m margin: ttc_y is clear and ttc_m is not.
    first = svc.observe("M", _crop(texture, -250, 0, 90), 90, 1150.0, 0.0, now=10.0)
    second = svc.observe("M", _crop(texture, 0, 0, 90), 90, 1150.0, 0.0, now=11.0)
    assert first.fix is not None and first.ttc_y is None
    assert second.speed == pytest.approx(250, abs=60)
    assert second.ttc_y is None
    assert second.ttc_m == pytest.approx(2.0, abs=0.4)            # the wall is 500 m ahead
    assert "ttc_y=clear" in second.log_text("M") and "ttc_m=2" in second.log_text("M")


@pytest.mark.parametrize("margin, warned", [(0.0, False), (100.0, False), (200.0, True)])
def test_the_margin_reading_warns_only_when_the_path_clears_by_less(tmp_path, texture, margin, warned):
    """HUD 1,150 m over a 1,000 m wall: clear by 150 m. A margin above that warns, one below does not."""
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + 500 // 16:] = 1000.0
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)}, "horizon_s": 3.0,
                          "clearance_margin_m": margin})
    svc.observe("M", _crop(texture, -250, 0, 90), 90, 1150.0, 0.0, now=10.0)
    r = svc.observe("M", _crop(texture, 0, 0, 90), 90, 1150.0, 0.0, now=11.0)
    assert (r.ttc_m is not None) == warned


def test_a_negative_hud_altitude_is_a_height_below_the_ground_above_it(tmp_path, texture):
    """The HUD is the mesh height, signed: at -200 m over Crimson Canyon's water (-232) the 1,000 m
    wall ahead is a certain impact, where the sign-dropped +200 it used to read also was."""
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + 500 // 16:] = 1000.0
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)}, "horizon_s": 3.0})
    data = svc._data("M")
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, -200.0, 0.0) == pytest.approx(2.0, abs=0.15)
    assert svc.time_to_impact(data, 0.0, 0.0, 0.0, 250.0, -200.0, 0.0) is None     # along the water


def test_no_reading_without_data_for_the_map(tmp_path, caplog):
    svc = TerrainService({"maps": {"M": {"minimap": str(tmp_path / "none.png"),
                                         "height": str(tmp_path / "none.npz")}}})
    assert svc.observe("OTHER", None, 0.0, 1000.0, 0.0, now=0.0) is None          # no entry
    with caplog.at_level(logging.WARNING, logger="wingman.terrain_service"):
        assert svc.observe("M", None, 0.0, 1000.0, 0.0, now=0.0) is None           # files missing
        assert svc.observe("M", None, 0.0, 1000.0, 0.0, now=1.0) is None
    assert sum("no data for M" in r.getMessage() for r in caplog.records) == 1     # said once


def test_disabled_service_does_not_draw_a_map_trial_arm():
    svc = TerrainService({"enabled": False, "trial_share": 0.5})
    assert svc.new_round() is None
    assert svc.rounds == 0


# --- the TERRAIN: line from the BT tick --------------------------------------

_BATTLE_FRAME = "test_screenshots/integration_test/P1_030_BATTLE_HUD_MISSILES_4.png"


@pytest.fixture
def analyzer():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        a = GameStateAnalyzer(yaml.safe_load(f))
    a.state = GameState.GAME_BATTLE.name
    a._game_battle_alive = True
    try:
        yield a
    finally:
        a.cleanup()


def _terrain_lines(analyzer, caplog, tmp_path, texture, state, match_map):
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    ctrl = MagicMock()
    ctrl.padlock_state.return_value = False
    handler = BehaviorTreeHandler(analyzer, ctrl, bt_cfg)
    handler.set_terrain_service(TerrainService({"maps": {"TEST MAP": _write_map(tmp_path, texture)}}))
    analyzer.match_map = match_map
    frame = cv2.imread(_BATTLE_FRAME)
    assert frame is not None
    with caplog.at_level(logging.DEBUG, logger="wingman.tick_handlers"):
        handler.tick(frame, state, {"health": 100})
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("TERRAIN:")]


def test_a_battle_tick_on_a_mapped_map_logs_one_terrain_line(analyzer, caplog, tmp_path, texture):
    lines = _terrain_lines(analyzer, caplog, tmp_path, texture, GameState.GAME_BATTLE, "TEST MAP")
    assert len(lines) == 1 and "map=TEST MAP fix=" in lines[0]


def test_no_terrain_line_off_the_map_or_outside_battle(analyzer, caplog, tmp_path, texture):
    assert _terrain_lines(analyzer, caplog, tmp_path, texture, GameState.GAME_BATTLE, "STONE FOREST") == []
    caplog.clear()
    assert _terrain_lines(analyzer, caplog, tmp_path, texture, GameState.GAME_LOBBY, "TEST MAP") == []


def test_disabled_terrain_service_skips_unknown_map_identification(monkeypatch):
    analyzer = MagicMock()
    analyzer.match_map = None
    analyzer.game_battle_alive = True
    analyzer.crops = {"MINIMAP": (0.0, 0.0, 1.0, 1.0)}
    analyzer.read_compass_heading.return_value = 0.0
    service = TerrainService({"enabled": False})
    service.identify = MagicMock(return_value=None)
    handler = BehaviorTreeHandler(analyzer, MagicMock(), {})
    handler.set_terrain_service(service)
    monkeypatch.setattr("wingman.tick_handlers.get_crop", MagicMock(return_value=np.zeros((2, 2))))

    assert handler._observe_terrain(object(), GameState.GAME_BATTLE, None, None) is None
    service.identify.assert_not_called()
    assert service.new_round() is None


# --- ADR 174: the map warning flies in half the rounds ---------------------------

def test_the_arm_is_drawn_per_round_at_the_share(tmp_path, texture):
    import random as _random
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture)}, "trial_share": 0.5})
    svc._rng = _random.Random(4)
    arms = [svc.new_round() for _ in range(400)]
    assert set(arms) == {"map", "control"} and svc.rounds == 400
    assert 0.4 < arms.count("map") / 400 < 0.6
    off = TerrainService({"maps": {}, "trial_share": 0.0})
    assert off.new_round() is None and not off.flies()


def test_a_warning_is_ttc_y_within_warn_s_and_flies_only_in_the_map_arm(tmp_path, texture):
    from wingman.terrain_service import Fix, TerrainReading
    svc = TerrainService({"maps": {}, "warn_s": 2.0})
    f = Fix(0.0, 0.0, 0.0, 0.6, 0.1)
    assert svc.warns(TerrainReading(f, ttc_y=1.5)) and svc.warns(TerrainReading(f, ttc_y=2.0))
    assert not svc.warns(TerrainReading(f, ttc_y=2.5))
    assert not svc.warns(TerrainReading(f, ttc_y=None, ttc_m=0.5))      # the margin reading is not it
    svc.arm = "control"
    assert not svc.flies()
    svc.arm = "map"
    assert svc.flies()


def test_a_map_warning_on_the_snapshot_forces_the_climb(caplog):
    from tests.test_behavior_tree import FakeClock, make_snap
    from wingman.behavior_tree import make_climb_condition
    cond = make_climb_condition(500, 1000, confirm_reads=1, clock=FakeClock())
    with caplog.at_level(logging.WARNING, logger="wingman.behavior_tree"):
        assert cond(make_snap(altitude=5000.0, terrain_map_warning=True)) is True
    assert cond.emergency_active
    assert sum("MAP WARNING" in r.getMessage() for r in caplog.records) == 1
    assert cond(make_snap(altitude=5000.0, terrain_map_warning=False)) is False


@pytest.mark.parametrize("arm, flies", [("map", True), ("control", False)])
def test_the_tick_draws_the_arm_at_battle_entry_and_flies_only_the_map_arm(
        analyzer, tmp_path, texture, arm, flies):
    """The arm is drawn on entering battle and tagged on the round; the warning reaches the
    snapshot only in the `map` arm."""
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    ctrl = MagicMock()
    ctrl.padlock_state.return_value = False
    notes = []
    handler = BehaviorTreeHandler(analyzer, ctrl, bt_cfg)
    svc = TerrainService({"maps": {"TEST MAP": _write_map(tmp_path, texture)}, "trial_share": 0.5})
    svc.new_round = lambda: (setattr(svc, "arm", arm), setattr(svc, "rounds", svc.rounds + 1), arm)[2]
    svc.observe = lambda *a, **k: object()              # any reading
    svc.action = lambda reading: "climb" if svc.flies() else None
    handler.set_terrain_service(svc, round_note=lambda name, ts: notes.append(name))
    analyzer.match_map = "TEST MAP"
    handler._terrain_round_edge(GameState.GAME_LOBBY)
    handler._terrain_round_edge(GameState.GAME_BATTLE)
    handler._terrain_round_edge(GameState.GAME_BATTLE)  # still the same round
    assert notes == [f"map_arm_{arm}"] and svc.rounds == 1
    frame = cv2.imread(_BATTLE_FRAME)
    svc.observe = lambda *a, **k: _Reading()
    assert (handler._observe_terrain(frame, GameState.GAME_BATTLE, 1000.0, 0.0) == "climb") is flies


class _Reading:
    inside_ground = False
    ttc_y = None

    def log_text(self, map_name):
        return f"map={map_name} fix=0,0"


# --- Design 020 way_out: which manoeuvre clears ---------------------------------

def _grid_map(tmp_path, texture, top):
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)}})
    return svc, svc._data("M")


def _cell(v):
    return int((v + 12800) / 16)


def test_a_canyon_bend_is_cleared_by_turning_not_by_climbing(tmp_path, texture):
    """North at 250 m/s, 300 m up, along a canyon floor; a 3,000 m wall 800 m ahead from 50 m right
    of track eastward, open ground to the left. Climbing cannot top the wall in time; a left turn
    at the measured 12 deg/s after a 1 s roll-in (radius about 1.2 km) slips past its edge."""
    top = np.full((1600, 1600), -200.0, np.float32)
    top[_cell(800):, _cell(-50):] = 3000.0            # the wall ahead, from x = -50 m eastward
    svc, data = _grid_map(tmp_path, texture, top)
    outs, best = svc.way_out(data, 0.0, 0.0, 0.0, 250.0, 300.0, 0.0)
    assert outs["hold"] is not None and outs["climb"] is not None
    assert outs["left"] is None and best == "left"


def test_a_low_ridge_ahead_is_cleared_by_climbing(tmp_path, texture):
    """At 400 m/s a 25 deg/s turn reaches about 1.1 km forward, so a 400 m ridge 900 m ahead, across
    the whole map, cannot be turned away from at 300 m; climbing tops it, and the plain climb wins
    the tie with the climbing turns because it turns least."""
    top = np.full((1600, 1600), -200.0, np.float32)
    top[_cell(900):_cell(1100), :] = 400.0
    svc, data = _grid_map(tmp_path, texture, top)
    outs, best = svc.way_out(data, 0.0, 0.0, 0.0, 400.0, 300.0, 0.0)
    assert outs["hold"] is not None and outs["left"] is not None and outs["right"] is not None
    assert outs["climb"] is None and best == "climb"


def test_open_ground_leaves_every_candidate_clear(tmp_path, texture):
    top = np.full((1600, 1600), -200.0, np.float32)
    svc, data = _grid_map(tmp_path, texture, top)
    outs, best = svc.way_out(data, 0.0, 0.0, 0.0, 250.0, 300.0, 0.0)
    assert all(v is None for v in outs.values()) and best == "hold"


def test_a_warning_tick_logs_the_way_out(tmp_path, texture):
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + 500 // 16:] = 1000.0                 # the 1,000 m wall east, as above
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)}})
    svc.observe("M", _crop(texture, -250, 0, 90), 90, 500.0, 0.0, now=10.0)
    r = svc.observe("M", _crop(texture, 0, 0, 90), 90, 500.0, 0.0, now=11.0)
    assert r.ttc_y is not None and r.way_out is not None
    assert set(r.way_out) == {"hold", "climb", "left", "right", "left+climb", "right+climb"}
    assert f"way_out={r.way_out_best} [" in r.log_text("M")



# --- ADR 174 revised: the way out flies --------------------------------------------

def _reading_for(svc, data, vx, vz, alt, rate=0.0, x=0.0, z=0.0):
    from wingman.terrain_service import Fix, TerrainReading, fly_candidate
    hold = fly_candidate(data, x, z, vx, vz, alt, rate, 0.0, 0.0, 5.0)
    outs = best = None
    if hold is not None and hold <= 5.0:
        outs, best = svc.way_out(data, x, z, vx, vz, alt, rate)
    return TerrainReading(Fix(0.0, x, z, 0.6, 0.1), ground=float(data.ground(x, z)),
                          ttc_y=svc.time_to_impact(data, x, z, vx, vz, alt, rate),
                          way_out=outs, way_out_best=best)


@pytest.mark.parametrize("arm, expect", [("map", "left"), ("control", None)])
def test_the_action_at_a_canyon_bend_is_a_left_turn_in_the_map_arm(tmp_path, texture, arm, expect):
    top = np.full((1600, 1600), -200.0, np.float32)
    top[_cell(800):, _cell(-50):] = 3000.0
    svc, data = _grid_map(tmp_path, texture, top)
    svc.arm = arm
    assert svc.action(_reading_for(svc, data, 0.0, 250.0, 300.0)) == expect


def test_the_action_before_a_low_ridge_is_a_climb(tmp_path, texture):
    top = np.full((1600, 1600), -200.0, np.float32)
    top[_cell(900):_cell(1100), :] = 400.0
    svc, data = _grid_map(tmp_path, texture, top)
    svc.arm = "map"
    assert svc.action(_reading_for(svc, data, 0.0, 400.0, 300.0)) == "climb"


def test_no_action_on_open_ground_or_inside_the_ground(tmp_path, texture):
    from wingman.terrain_service import Fix, TerrainReading
    top = np.full((1600, 1600), -200.0, np.float32)
    svc, data = _grid_map(tmp_path, texture, top)
    svc.arm = "map"
    assert svc.action(_reading_for(svc, data, 0.0, 250.0, 300.0)) is None
    inside = TerrainReading(Fix(0.0, 0.0, 0.0, 0.6, 0.1), ground=1000.0, ttc_y=0.1,
                            way_out={"hold": 0.1, "climb": 0.1}, way_out_best="hold",
                            inside_ground=True)
    assert svc.action(inside) is None and not svc.warns(inside)


def test_the_tree_selects_terrain_turn_above_boundary_turn_and_climb():
    """With its actuator wired, a terrain turn outranks the boundary turn and the climb;
    without one (replay lanes) the leaf is not built."""
    import py_trees
    from tests.test_behavior_tree import make_snap
    from wingman.behavior_tree import (SNAPSHOT_KEY, TACTIC_TERRAIN_TURN, build_tree,
                                       selected_tactic)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    started = []
    tree = build_tree(bt_cfg, actuators={TACTIC_TERRAIN_TURN: (lambda: started.append(1), lambda: False)})
    writer = py_trees.blackboard.Client(name="TestWriter")
    writer.register_key(key=SNAPSHOT_KEY, access=py_trees.common.Access.WRITE)
    writer.set(SNAPSHOT_KEY, make_snap(altitude=300.0, terrain_turn="left", terrain_map_warning=True))
    tree.tick()
    assert selected_tactic(tree) == TACTIC_TERRAIN_TURN and started == [1]
    bare = build_tree(bt_cfg)
    assert TACTIC_TERRAIN_TURN not in [c.name for c in bare.root.children]


def test_blurring_fixes_a_crop_speckled_like_stone_forest_trees(tmp_path, texture):
    """Stone Forest's minimap draws trees as fine speckle its texture lacks: unblurred, 0 of 55
    recorded crops fixed; blurred by 100 m, 50 of 55 (2026-11-08)."""
    rng = np.random.default_rng(3)
    crop = _crop(texture, 1500, -2000, 30).astype(np.float32)
    speckle = (rng.random(crop.shape[:2]) < 0.6) * rng.uniform(-255, 255, crop.shape[:2])
    crop = np.clip(crop + speckle[..., None], 0, 255).astype(np.uint8)
    maps = {"M": _write_map(tmp_path, texture)}
    assert TerrainService({"maps": maps, "match_blur_m": 0}).fix("M", crop, 30, now=0.0) is None
    blurred = TerrainService({"maps": maps}).fix("M", crop, 30, now=0.0)
    assert blurred is not None
    assert abs(blurred.x - 1500) < 3 * MPP and abs(blurred.z + 2000) < 3 * MPP


def test_a_turn_levels_a_dive_as_the_bank_and_pull_does(tmp_path, texture):
    """2026-11-08 07:42, after the resupply: diving into a canyon with a wall ahead and room to the
    side. A turn held at the dive angle meets the floor; the flown bank-and-pull also levels the
    dive (06:31:08: nose -32 to +8 deg in about 3 s), so the turn clears."""
    from wingman.terrain_service import fly_candidate
    top = np.full((1600, 1600), 0.0, np.float32)            # canyon floor at 0 m
    top[_cell(800):, _cell(-50):] = 3000.0                   # the wall ahead and to the right
    svc, data = _grid_map(tmp_path, texture, top)
    held = fly_candidate(data, 0.0, 0.0, 0.0, 250.0, 500.0, -120.0, -12.0, 0.0, 5.0, reaction_s=1.0)
    levelled = fly_candidate(data, 0.0, 0.0, 0.0, 250.0, 500.0, -120.0, -12.0, 0.0, 5.0,
                             reaction_s=1.0, level_deg_s=13.0)
    assert held is not None and levelled is None
    outs, best = svc.way_out(data, 0.0, 0.0, 0.0, 250.0, 500.0, -120.0)
    assert outs["climb"] is not None and outs["left"] is None and best == "left"


def test_climb_wanted_remembers_the_last_climb_for_two_seconds(monkeypatch):
    """ADR 174 revision 2: the controller asks whether the map said climb lately."""
    import wingman.terrain_service as ts
    service = ts.TerrainService({"enabled": True})
    clock = [100.0]
    monkeypatch.setattr(ts.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "_decide", lambda reading: "climb")
    assert not service.climb_wanted()
    assert service.action(None) == "climb"
    clock[0] += 1.9
    assert service.climb_wanted()
    clock[0] += 0.2
    assert not service.climb_wanted()
    monkeypatch.setattr(service, "_decide", lambda reading: "left")
    service.action(None)
    assert not service.climb_wanted()
    service._climb_at = clock[0]
    service.trial_share = 0.5
    service.new_round()
    assert not service.climb_wanted()


def _wall_east(tmp_path, texture):
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + 800 // 16:] = 1000.0                       # a 1,000 m wall from x = 800 m eastward
    return TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)}, "horizon_s": 3.0})


def test_the_hud_speed_flies_the_fixes_track(tmp_path, texture):
    """ADR 174 revision 3, 2026-11-08 19:32:44: the fixes gave 185 m/s while the HUD read +55 deg at
    356 kph (57 m/s across the ground), and the map called a climb for a mountain it would not
    reach. Here the fixes say 300 m/s east toward a wall 800 m off: within the 3 s horizon. At the
    HUD's 100 m/s it is 8 s away, and the reading is clear."""
    svc = _wall_east(tmp_path, texture)
    svc.observe("M", _crop(texture, -300, 0, 90), 90, 500.0, 0.0, now=10.0)
    r = svc.observe("M", _crop(texture, 0, 0, 90), 90, 500.0, 0.0, now=11.0, hud_horizontal=100.0)
    assert r.speed == pytest.approx(100.0)
    assert r.fix_speed == pytest.approx(300, abs=60)
    assert r.ttc_y is None
    assert "speed=100(fix " in r.log_text("M")
    # Without the HUD the fixes' speed flies it, and the wall is inside the horizon.
    (tmp_path / "b").mkdir()
    svc2 = _wall_east(tmp_path / "b", texture)
    svc2.observe("M", _crop(texture, -300, 0, 90), 90, 500.0, 0.0, now=10.0)
    r2 = svc2.observe("M", _crop(texture, 0, 0, 90), 90, 500.0, 0.0, now=11.0)
    assert r2.ttc_y == pytest.approx(800 / r2.speed, abs=0.3)


def test_a_hud_speed_far_from_the_fixes_is_a_misread(tmp_path, texture):
    """148 kph read in a 900 kph dive would fly the path too slowly and warn late: a HUD speed under
    a quarter of the fixes' is a misread, and the fixes' speed is kept."""
    svc = _wall_east(tmp_path, texture)
    svc.observe("M", _crop(texture, -300, 0, 90), 90, 500.0, 0.0, now=10.0)
    r = svc.observe("M", _crop(texture, 0, 0, 90), 90, 500.0, 0.0, now=11.0, hud_horizontal=41.0)
    assert r.speed == pytest.approx(r.fix_speed)
    assert r.ttc_y is not None


def test_a_terrain_turn_gives_way_at_once_to_the_maps_climb():
    """ADR 174 revision 4, Icebound 20:09:52.9: the turn's 2 s hold kept the airframe for
    1.5 s after the map's call became a climb; the climb started with every way out at 0.3 s.
    The hold still stands against a silent tick, and ends on a tick the map warns."""
    import py_trees
    from tests.test_behavior_tree import make_snap
    from wingman.behavior_tree import (SNAPSHOT_KEY, TACTIC_CLIMB, TACTIC_TERRAIN_TURN,
                                       build_tree, selected_tactic)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    writer = py_trees.blackboard.Client(name="TestWriterHold")
    writer.register_key(key=SNAPSHOT_KEY, access=py_trees.common.Access.WRITE)

    def fresh_tree():
        return build_tree(bt_cfg, actuators={TACTIC_TERRAIN_TURN: (lambda: None, lambda: True)})

    held = fresh_tree()
    writer.set(SNAPSHOT_KEY, make_snap(altitude=300.0, terrain_turn="left"))
    held.tick()
    assert selected_tactic(held) == TACTIC_TERRAIN_TURN
    writer.set(SNAPSHOT_KEY, make_snap(altitude=300.0))                 # the map says nothing
    held.tick()
    assert selected_tactic(held) == TACTIC_TERRAIN_TURN                 # the hold stands

    released = fresh_tree()
    writer.set(SNAPSHOT_KEY, make_snap(altitude=300.0, terrain_turn="left"))
    released.tick()
    writer.set(SNAPSHOT_KEY, make_snap(altitude=300.0, terrain_map_warning=True))   # now a climb
    released.tick()
    assert selected_tactic(released) == TACTIC_CLIMB


def _crop_at(texture, x, z, north_bearing, mpp, size=320):
    """`_crop` at another minimap zoom: `mpp` metres per pixel at 320 px."""
    s = texture.shape[0] / SPAN
    centre = ((x + SPAN / 2) * s, (SPAN / 2 - z) * s)
    side = int(round(size * mpp * s))
    patch = cv2.getRectSubPix(texture, (side, side), centre)
    north_up = cv2.resize(patch, (size, size), interpolation=cv2.INTER_LINEAR)
    turn = cv2.getRotationMatrix2D(((size - 1) / 2, (size - 1) / 2), -north_bearing, 1.0)
    return cv2.cvtColor(cv2.warpAffine(north_up, turn, (size, size)), cv2.COLOR_GRAY2BGR)


def test_a_map_zoomed_differently_fixes_at_its_own_scale(tmp_path, texture):
    """Design 020, 2026-11-08: Crucible's minimap is drawn at about 21 m/px, not the shared 34;
    0 fixes in 13 rounds until its entry carried its own mpp_at_320px."""
    paths = _write_map(tmp_path, texture)
    crop = _crop_at(texture, 1500, -2500, 30, mpp=21.0)
    shared = TerrainService({"maps": {"M": paths}})
    own = TerrainService({"maps": {"M": dict(paths, mpp_at_320px=21.0)}})
    assert shared.fix("M", crop, 30, now=1.0) is None
    fx = own.fix("M", crop, 30, now=1.0)
    assert fx is not None and abs(fx.x - 1500) < 100 and abs(fx.z + 2500) < 100


def test_shipped_maps_carry_their_measured_minimap_scales():
    """Design 017, 2026-11-26: Icebound and Stormbreak fixed on 1% of ticks at the shared 34 m/px
    (no re-arm placed, so no ring sites); black-box crops fixed 57% and 67% at 24. A lighting
    variant draws the same minimap as its base map, so it carries the same scale."""
    import yaml
    with open("wingman/config.yaml") as fh:
        maps = yaml.safe_load(fh)["terrain_service"]["maps"]
    want = {"CRUCIBLE": 21, "ICEBOUND": 24, "STORMBREAK": 24}
    for name, entry in maps.items():
        base = next((b for b in want if name == b or name.startswith(b + " ")), None)
        scale = entry.get("mpp_at_320px")
        if base is None:
            assert scale is None, f"{name} has a scale nobody measured"
        else:
            assert scale == want[base], f"{name}: {scale}, measured {want[base]}"


# --- Design 020 Phase 7 (ADR 176): the chase's steer guard, shadow ------------------------

def _guard_service(tmp_path, texture, top, **steer):
    cfg = {"maps": {"M": _write_map(tmp_path, texture, top)}, "steer_guard": dict(decide_s=5.0, **steer)}
    svc = TerrainService(cfg)
    svc._steer_state = ("M", 10.0, 0.0, 0.0, 250.0, 0.0)      # at the origin, east at 250 m/s
    return svc


def _wall_east_top(height=1000.0, from_x=800):
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + from_x // 16:] = height
    return top


def test_a_held_nose_down_into_a_wall_is_withheld_while_the_level_path_is_clear(tmp_path, texture):
    """Level at 1,100 m toward a 1,000 m wall 800 m ahead the path is clear; held nose-down at
    10 deg/s puts it into the wall in about 3.3 s. The guard withholds the push and nothing else."""
    svc = _guard_service(tmp_path, texture, _wall_east_top())
    v = svc.steer_check("down", None, 1100.0, 0.0, now=10.0)
    assert v.hold is None and v.no_push is None
    assert v.commanded is not None and v.commanded <= 5.0
    assert v.withhold_down and not v.flip_roll
    assert "verdict=withhold-down" in v.log_text()


def test_a_roll_toward_high_ground_is_flipped_when_the_other_side_is_clear(tmp_path, texture):
    """East at 1,100 m with the ground at 2,000 m north of z = 300: a left bank (toward north)
    meets it in under 5 s, a right bank does not. Flip the roll, leave the pitch."""
    top = np.full((1600, 1600), -232.3, np.float32)
    top[800 + 300 // 16:, :] = 2000.0          # rows run south to north: z above 300 m
    svc = _guard_service(tmp_path, texture, top)
    v = svc.steer_check(None, "left", 1100.0, 0.0, now=10.0)
    assert v.commanded is not None and v.other_roll is None and v.hold is None
    assert v.flip_roll and not v.withhold_down
    assert svc.steer_check(None, "right", 1100.0, 0.0, now=10.0).flip_roll is False


def test_open_ground_raises_no_verdict_and_a_stale_or_absent_fix_gives_none(tmp_path, texture):
    svc = _guard_service(tmp_path, texture, np.full((1600, 1600), -232.3, np.float32))
    v = svc.steer_check("down", "left", 1100.0, 0.0, now=10.0)
    assert v is not None and not v.withhold_down and not v.flip_roll and v.commanded is None
    assert svc.steer_check("down", "left", 1100.0, 0.0, now=13.0) is None    # fix 3 s old
    assert svc.steer_check("down", "left", None, 0.0, now=10.0) is None      # no altitude
    off = _guard_service(tmp_path, texture, _wall_east_top(), enabled=False)
    assert off.steer_check("down", None, 1100.0, 0.0, now=10.0) is None


def test_the_fix_is_carried_forward_along_its_track_between_map_ticks(tmp_path, texture):
    """The state comes from observe(): two fixes give the track, and steer_check projects from
    where the aircraft is now, not from the last fix."""
    top = _wall_east_top(from_x=1200)
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)},
                          "steer_guard": {"decide_s": 5.0}})
    svc.observe("M", _crop(texture, -300, 0, 90), 90, 1100.0, 0.0, now=10.0)
    svc.observe("M", _crop(texture, 0, 0, 90), 90, 1100.0, 0.0, now=11.0)
    assert svc._steer_state is not None and svc._steer_state[4] > 200       # eastward track
    at_fix = svc.steer_check("down", None, 1100.0, 0.0, now=11.0)
    later = svc.steer_check("down", None, 1100.0, 0.0, now=12.5)
    assert at_fix.commanded is not None and later.commanded is not None
    assert later.commanded < at_fix.commanded                                 # nearer the wall
    assert abs(later.fix_age_s - 1.5) < 0.01


# --- a battle the lobby never named: the minimap says which map (2026-11-27) -------------

def _other_texture(seed):
    rng = np.random.default_rng(seed)
    small = cv2.GaussianBlur(rng.random((400, 400)).astype(np.float32), (0, 0), 2.0)
    small = (small - small.min()) / (small.max() - small.min()) * 255.0
    return cv2.resize(small, (2048, 2048), interpolation=cv2.INTER_CUBIC).clip(0, 255).astype(np.uint8)


def _two_maps(tmp_path, texture):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = _write_map(tmp_path / "a", texture)
    other = _other_texture(11)
    b = _write_map(tmp_path / "b", other)
    return {"A": a, "A NIGHT": dict(a), "B": b}, other


def test_identify_names_the_map_the_minimap_shows_once_two_tries_agree(tmp_path, texture):
    """2026-11-27 06:27: a session started into a match already loading never read the map, and a
    whole Icebound Snow round logged no TERRAIN line. A lighting variant sharing the texture
    ("A NIGHT") is tried once with its map, so it cannot tie with it and veto the answer."""
    maps, other = _two_maps(tmp_path, texture)
    svc = TerrainService({"maps": maps})
    crop = _crop(other, 1500.0, -2500.0, 30.0)
    assert svc.identify(crop, 30.0) is None            # one try is not enough
    assert svc.identify(crop, 30.0) == "B"
    tries = svc._ident_tries
    assert svc.identify(crop, 30.0) == "B" and svc._ident_tries == tries   # kept, not searched again
    svc.reset_identity()
    a_crop = _crop(texture, -2000.0, 1000.0, 0.0)
    svc.identify(a_crop, 0.0)
    assert svc.identify(a_crop, 0.0) == "A"


def test_identify_names_nothing_for_an_unknown_minimap_and_stops_trying(tmp_path, texture):
    from wingman import terrain_service as ts
    maps, _ = _two_maps(tmp_path, texture)
    svc = TerrainService({"maps": maps})
    unknown = _crop(_other_texture(23), 0.0, 0.0, 0.0)
    for _ in range(ts.IDENT_MAX_TRIES + 3):
        assert svc.identify(unknown, 0.0) is None
    assert svc._ident_tries == ts.IDENT_MAX_TRIES
    assert svc.identify(None, 0.0) is None and svc.identify(unknown, None) is None


def test_a_battle_tick_with_no_map_named_identifies_it_from_the_minimap(analyzer, caplog, tmp_path, texture,
                                                                      monkeypatch):
    from wingman import tick_handlers
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    ctrl = MagicMock()
    ctrl.padlock_state.return_value = False
    handler = BehaviorTreeHandler(analyzer, ctrl, bt_cfg)
    maps, _ = _two_maps(tmp_path, texture)
    handler.set_terrain_service(TerrainService({"maps": {"TEST MAP": maps["A"], "OTHER": maps["B"]}}))
    analyzer.match_map = None                                   # the lobby never named it
    crop = _crop(texture, -2000.0, 1000.0, 0.0)
    monkeypatch.setattr(tick_handlers, "get_crop", lambda frame, *coords: crop)
    monkeypatch.setattr(analyzer, "read_compass_heading", lambda frame: 0.0)
    frame = cv2.imread(_BATTLE_FRAME)
    with caplog.at_level(logging.DEBUG, logger="wingman.tick_handlers"):
        handler.tick(frame, GameState.GAME_BATTLE, {"health": 100})
        handler.tick(frame, GameState.GAME_BATTLE, {"health": 100})
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("TERRAIN:")]
    assert lines and all("map=TEST MAP fix=" in line for line in lines)


# --- ADR 219: a round started across the game's half-hourly map rotation -----------------------
# 2026-12-09 04:01: the lobby said Stone Forest, the minimap showed Crimson Canyon, and the whole
# round read weak-match: no warning, no escape. December: 48 of 1,417 rounds (Anomaly 019).

def test_after_a_run_of_weak_matches_the_minimap_names_the_map_the_lobby_did_not(tmp_path, texture,
                                                                                caplog):
    maps, other = _two_maps(tmp_path, texture)
    svc = TerrainService({"maps": maps, "reidentify_after_weak": 3})
    crop = _crop(other, 1500.0, -2500.0, 30.0)               # B's minimap, under A's name
    names, readings = [], []
    with caplog.at_level(logging.INFO, logger="wingman.terrain_service"):
        for k in range(6):
            name = svc.map_for("A", crop, 30.0)
            names.append(name)
            readings.append(svc.observe(name, crop, 30.0, 1000.0, 0.0, float(k)))
    # Three weak matches; then identify's first try is not enough; the second names B.
    assert names == ["A", "A", "A", "A", "B", "B"]
    assert [r.reason for r in readings[:4]] == ["weak-match"] * 4
    assert readings[4].fix is not None and readings[5].fix is not None
    assert any("the minimap shows B, not the lobby's A" in r.getMessage() for r in caplog.records)
    svc.reset_identity()                                       # a new battle: the lobby again
    assert svc.map_for("A", _crop(texture, -2000.0, 1000.0, 0.0), 0.0) == "A"


def test_the_minimap_is_asked_past_an_unnamed_maps_budget_once_the_lobbys_map_reads_weak(
        tmp_path, texture):
    """Black-box frames of 2026-12-09 04:03 and 04:04: the minimap named no map for up to 8 s at a
    time, and two agreeing tries came as late as the eighth. The rename keeps asking up to
    REIDENT_MAX_TRIES a battle, past the IDENT_MAX_TRIES an unnamed map gets."""
    from wingman import terrain_service as ts
    maps, other = _two_maps(tmp_path, texture)
    svc = TerrainService({"maps": maps, "reidentify_after_weak": 2})
    blank = np.zeros((320, 320, 3), np.uint8)                   # a minimap that names no map
    for k in range(2 + ts.IDENT_MAX_TRIES + 2):
        assert svc.map_for("A", blank, 0.0) == "A"
        assert svc.observe("A", blank, 0.0, 1000.0, 0.0, float(k)).reason == "weak-match"
    assert svc._ident_tries == ts.IDENT_MAX_TRIES + 2
    crop = _crop(other, 1500.0, -2500.0, 30.0)                  # then B's minimap, readable
    assert [svc.map_for("A", crop, 30.0) for _ in range(2)] == ["A", "B"]
    svc.reset_identity()                                       # a battle whose budget is spent
    svc._weak_run, svc._ident_tries = 2, ts.REIDENT_MAX_TRIES
    assert svc.map_for("A", crop, 30.0) == "A" and svc._ident_tries == ts.REIDENT_MAX_TRIES


@pytest.mark.parametrize("lobby", ["A NIGHT", "A SNOW"])
def test_the_lobbys_map_holds_when_the_minimap_names_it_or_a_variant_of_it(tmp_path, texture, lobby):
    """A lighting variant ("A NIGHT") reads A's files, and Icebound Snow ("A SNOW") reads Icebound's
    minimap with a height map of its own: the minimap naming A renames neither."""
    maps, _ = _two_maps(tmp_path, texture)
    (tmp_path / "snow").mkdir()
    maps["A SNOW"] = {"minimap": maps["A"]["minimap"],
                      "height": _write_map(tmp_path / "snow", texture)["height"]}
    svc = TerrainService({"maps": maps, "reidentify_after_weak": 2})
    crop = _crop(texture, -2000.0, 1000.0, 0.0)               # A's minimap
    svc._weak_run = 2                                          # as after two weak matches
    assert [svc.map_for(lobby, crop, 0.0) for _ in range(3)] == [lobby] * 3
    assert svc._ident == "A" and svc._renamed is None


def test_off_the_lobbys_map_is_read_however_weak(tmp_path, texture):
    maps, other = _two_maps(tmp_path, texture)
    svc = TerrainService({"maps": maps, "reidentify_after_weak": 0})
    crop = _crop(other, 1500.0, -2500.0, 30.0)
    for k in range(8):
        assert svc.map_for("A", crop, 30.0) == "A"
        assert svc.observe("A", crop, 30.0, 1000.0, 0.0, float(k)).reason == "weak-match"
    assert svc._ident_tries == 0


def test_a_battle_tick_reads_the_map_the_minimap_shows_when_the_lobby_named_another(
        analyzer, caplog, tmp_path, texture, monkeypatch):
    from wingman import tick_handlers
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    ctrl = MagicMock()
    ctrl.padlock_state.return_value = False
    handler = BehaviorTreeHandler(analyzer, ctrl, bt_cfg)
    maps, other = _two_maps(tmp_path, texture)
    handler.set_terrain_service(TerrainService({"maps": {"TEST MAP": maps["A"], "OTHER": maps["B"]},
                                                "reidentify_after_weak": 2}))
    analyzer.match_map = "TEST MAP"                            # the rotation's old map
    crop = _crop(other, 1500.0, -2500.0, 0.0)                  # the new one
    monkeypatch.setattr(tick_handlers, "get_crop", lambda frame, *coords: crop)
    monkeypatch.setattr(analyzer, "read_compass_heading", lambda frame: 0.0)
    frame = cv2.imread(_BATTLE_FRAME)
    with caplog.at_level(logging.DEBUG, logger="wingman.tick_handlers"):
        for _ in range(6):
            handler.tick(frame, GameState.GAME_BATTLE, {"health": 100})
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("TERRAIN: map=")]
    assert lines[0].startswith("TERRAIN: map=TEST MAP fix=none(weak-match)")
    assert "map=OTHER fix=" in lines[-1] and "weak-match" not in lines[-1]


def test_the_maps_identify_searches_load_off_the_main_loop_before_its_first_try(
        tmp_path, texture, monkeypatch):
    """ADR 219: on the main loop, identify's first try took 2.7 s on VEDA loading every map, a
    stall in the middle of a battle. The preload loads each texture once on its own thread;
    identify spends no try until the loads are in, and then loads nothing itself. A map the main
    loop loaded meanwhile keeps its own copy."""
    from wingman import terrain_service as ts
    maps, other = _two_maps(tmp_path, texture)
    svc = TerrainService({"maps": maps, "reidentify_after_weak": 2})
    real, release, loads = ts._MapData, threading.Event(), []

    def slow(*args, **kwargs):
        loads.append(threading.current_thread().name)
        if threading.current_thread().name == "terrain-preload":
            release.wait(5.0)
        return real(*args, **kwargs)
    monkeypatch.setattr(ts, "_MapData", slow)
    thread = svc.start_preload()
    assert thread is not None and svc.start_preload() is None          # once a session
    crop = _crop(other, 1500.0, -2500.0, 30.0)
    assert svc.identify(crop, 30.0) is None and svc._ident_tries == 0  # still loading: not a try
    mine = svc._data("B")                                              # the lobby's map, meanwhile
    release.set()
    thread.join(5.0)
    assert not thread.is_alive()
    svc.identify(crop, 30.0)
    assert svc.identify(crop, 30.0) == "B" and svc._ident_tries == 2
    assert svc._data("B") is mine
    # A and B once each on the preload thread ("A NIGHT" shares A's texture), B once on the
    # main loop before the preload was in, and nothing loaded by identify itself.
    assert sorted(loads) == ["MainThread", "terrain-preload", "terrain-preload"]


def test_no_preload_while_reidentification_is_off(tmp_path, texture):
    maps, _ = _two_maps(tmp_path, texture)
    assert TerrainService({"maps": maps, "reidentify_after_weak": 0}).start_preload() is None
    assert TerrainService({"maps": maps, "reidentify_after_weak": 8,
                           "enabled": False}).start_preload() is None
    assert TerrainService({"maps": {}, "reidentify_after_weak": 8}).start_preload() is None


# ADR 215: the air under an overhang. Every map's height file holds, besides the top surface, the
# free gap under an overhang (floor and ceil, NaN elsewhere). The live service read only the top,
# so it called that air rock: Crucible, 2026-12-09, rounds 27 and 28 flew seconds there reading
# `inside_ground`, which warns of nothing (Anomaly 018).

def _write_overhang_map(tmp_path, texture, x_from=500.0, top=1500.0, floor=-232.3, under=800.0):
    """Open water, and from x = `x_from` eastward an overhang: rock from `under` up to `top`, air
    from `floor` up to `under`."""
    t = np.full((1600, 1600), -232.3, np.float32)
    f = np.full((1600, 1600), np.nan, np.float32)
    c = np.full((1600, 1600), np.nan, np.float32)
    col = 800 + int(x_from) // 16
    t[:, col:], f[:, col:], c[:, col:] = top, floor, under
    mm = tmp_path / "minimap.png"
    cv2.imwrite(str(mm), texture)
    hm = tmp_path / "height.npz"
    np.savez(hm, top=t, floor=f, ceil=c, cell=16.0, origin=-12800.0)
    return {"minimap": str(mm), "height": str(hm)}


def test_a_path_under_an_overhang_is_clear_and_one_into_its_underside_is_not(tmp_path, texture):
    maps = {"M": _write_overhang_map(tmp_path, texture)}
    svc = TerrainService({"maps": maps, "horizon_s": 3.0})
    data = svc._data("M")
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 500.0, 0.0) is None          # under it
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 1600.0, 0.0) is None         # over its top
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 1100.0, 0.0) == pytest.approx(2.0, abs=0.15)
    # Climbing at 120 m/s from 600 m: 840 m at the overhang's edge, 40 m into its rock.
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 600.0, 120.0) == pytest.approx(2.0, abs=0.15)
    # `overhangs: false` restores the top-only test: the air under it is rock again.
    flat = TerrainService({"maps": maps, "horizon_s": 3.0, "overhangs": False})
    assert flat.time_to_impact(flat._data("M"), 0.0, 0.0, 250.0, 0.0, 500.0, 0.0) == pytest.approx(
        2.0, abs=0.15)


def test_the_margin_counts_the_underside_as_well_as_the_floor(tmp_path, texture):
    svc = TerrainService({"maps": {"M": _write_overhang_map(tmp_path, texture)}, "horizon_s": 3.0})
    data = svc._data("M")
    # 700 m under an 800 m underside: the path clears it, a 200 m margin does not.
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 700.0, 0.0) is None
    assert svc.time_to_impact(data, 0.0, 0.0, 250.0, 0.0, 700.0, 0.0, 200.0) == pytest.approx(2.0, abs=0.15)
    # Under the overhang, 100 m over its floor (-232 m): clear, and the margin meets the floor.
    assert svc.time_to_impact(data, 600.0, 0.0, 250.0, 0.0, -132.0, 0.0) is None
    assert svc.time_to_impact(data, 600.0, 0.0, 250.0, 0.0, -132.0, 0.0, 200.0) == pytest.approx(
        0.1, abs=0.05)


def test_the_way_out_under_an_overhang_holds_course_and_the_climb_meets_its_underside(tmp_path, texture):
    """Round 27, 00:52:01.4: with the overhang's top just ahead, all six ways out read 0.2 s."""
    maps = {"M": _write_overhang_map(tmp_path, texture)}
    svc = TerrainService({"maps": maps})
    outs, best = svc.way_out(svc._data("M"), 0.0, 0.0, 250.0, 0.0, 500.0, 0.0)
    assert outs["hold"] is None and best == "hold"
    assert outs["climb"] == pytest.approx(3.1, abs=0.3)          # up into the underside
    # The top-only test called every way out blocked at the edge and chose the climb.
    flat = TerrainService({"maps": maps, "overhangs": False})
    outs, best = flat.way_out(flat._data("M"), 0.0, 0.0, 250.0, 0.0, 500.0, 0.0)
    assert outs["hold"] == pytest.approx(2.0, abs=0.15) and best == "climb"


def test_a_reading_in_an_overhangs_gap_is_not_inside_the_ground(tmp_path, texture):
    maps = {"M": _write_overhang_map(tmp_path, texture)}
    svc = TerrainService({"maps": maps, "horizon_s": 3.0})
    svc.observe("M", _crop(texture, 500, 0, 90), 90, 500.0, 0.0, now=10.0)
    r = svc.observe("M", _crop(texture, 750, 0, 90), 90, 500.0, 0.0, now=11.0)
    assert r.fix is not None and r.fix.x > 520
    assert not r.inside_ground and r.under_overhang and r.ttc_y is None
    assert "under_overhang" in r.log_text("M") and "inside_ground" not in r.log_text("M")
    rock = TerrainService({"maps": maps, "horizon_s": 3.0})
    rock.observe("M", _crop(texture, 500, 0, 90), 90, 1100.0, 0.0, now=10.0)
    r = rock.observe("M", _crop(texture, 750, 0, 90), 90, 1100.0, 0.0, now=11.0)
    assert r.inside_ground and not r.under_overhang          # in the rock between 800 and 1,500 m


def test_the_level_path_under_an_overhang_keeps_the_margin_from_its_underside(tmp_path, texture):
    """ADR 204's level check: under the overhang the ground is its floor, and the margin also
    keeps the path off the underside."""
    svc = TerrainService({"maps": {"M": _write_overhang_map(tmp_path, texture)}, "horizon_s": 3.0,
                          "clearance_margin_m": 150.0})
    svc.observe("M", _crop(texture, 500, 0, 90), 90, 500.0, 0.0, now=10.0)
    svc.observe("M", _crop(texture, 750, 0, 90), 90, 500.0, 0.0, now=11.0)
    clear, why = svc.level_clear(500.0, 11.0, 8.0)
    assert clear is True and "732 m over the ground" in why
    clear, why = svc.level_clear(700.0, 11.0, 8.0)
    assert clear is False and "100 m under an overhang" in why



def test_a_fix_a_few_metres_into_the_underside_is_under_the_overhang_not_inside_it(tmp_path, texture):
    """CR-020-01: the gap had the 30 m tolerance at its floor only. A climb read 20 m into an
    800 m underside, which a lagging fix or altitude gives, read `inside_ground`, which warns
    of nothing."""
    maps = {"M": _write_overhang_map(tmp_path, texture)}
    data = TerrainService({"maps": maps})._data("M")
    assert data.in_gap(750.0, 0.0, 820.0) and not data.inside(750.0, 0.0, 820.0)
    assert not data.in_gap(750.0, 0.0, 840.0) and data.inside(750.0, 0.0, 840.0)
    assert data.in_gap(750.0, 0.0, -250.0) and not data.inside(750.0, 0.0, -250.0)
    svc = TerrainService({"maps": maps, "horizon_s": 3.0})
    svc.observe("M", _crop(texture, 500, 0, 90), 90, 820.0, 0.0, now=10.0)
    r = svc.observe("M", _crop(texture, 750, 0, 90), 90, 820.0, 0.0, now=11.0)
    assert r.fix is not None and r.fix.x > 520
    assert not r.inside_ground and r.under_overhang


def test_the_level_path_just_under_a_floor_reads_its_height_over_the_floor(tmp_path, texture):
    """CR-020-10: 10 m under an overhang's floor read as 1,310 m under its top."""
    svc = TerrainService({"maps": {"M": _write_overhang_map(tmp_path, texture, floor=200.0)},
                          "horizon_s": 3.0, "clearance_margin_m": 150.0})
    svc.observe("M", _crop(texture, 500, 0, 90), 90, 190.0, 0.0, now=10.0)
    svc.observe("M", _crop(texture, 750, 0, 90), 90, 190.0, 0.0, now=11.0)
    clear, why = svc.level_clear(190.0, 11.0, 8.0)
    assert clear is False and "-10 m over the ground" in why


def _ridge_service(tmp_path, texture):
    """Open water, and a 900 m ridge across x = 1,700 to 1,900 m."""
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 800 + 1700 // 16:800 + 1900 // 16] = 900.0
    return TerrainService({"maps": {"M": _write_map(tmp_path, texture, top=top)}, "decide_s": 5.0})


def test_the_ground_ahead_is_the_highest_top_along_the_track(tmp_path, texture):
    """CR-020-05: the ring descent aims no lower than the ground the next decide_s of track
    passes over. The HUD altitude is mesh y, not height over the ground."""
    svc = _ridge_service(tmp_path, texture)
    assert svc.ground_ahead(11.0) is None                          # no fix with a ground speed
    svc._steer_state = ("M", 11.0, 750.0, 0.0, 250.0, 0.0)          # east at 250 m/s
    assert svc.ground_ahead(11.0) == pytest.approx(900.0)          # 5 s reach x = 2,000 m
    assert svc.ground_ahead(11.0, horizon_s=3.0) == pytest.approx(-232.3, abs=0.1)
    assert svc.ground_ahead(12.0, horizon_s=3.0) == pytest.approx(900.0)   # carried forward 1 s
    assert svc.ground_ahead(14.0) is None                          # the fix is 3 s old


def test_the_ground_ahead_follows_the_fixes_the_service_observes(tmp_path, texture):
    svc = _ridge_service(tmp_path, texture)
    svc.observe("M", _crop(texture, 500, 0, 90), 90, 1500.0, 0.0, now=10.0)
    svc.observe("M", _crop(texture, 750, 0, 90), 90, 1500.0, 0.0, now=11.0)
    assert svc.ground_ahead(11.0) == pytest.approx(900.0)


def test_crucibles_rim_is_air_under_its_overhang_at_the_fixes_of_2026_12_09():
    """The real height file, where it has been built (it is not in the repository): the fixes
    rounds 27 and 28 logged as `inside_ground`, at the HUD altitude of the BT line before."""
    from pathlib import Path

    from wingman.terrain_service import _MapData
    with open(CONFIG_PATH, encoding="utf-8") as f:
        entry = yaml.safe_load(f)["terrain_service"]["maps"]["CRUCIBLE"]
    root = Path(__file__).resolve().parents[1]
    if not (root / entry["height"]).exists() or not (root / entry["minimap"]).exists():
        pytest.skip("Crucible's map data is built offline")
    data = _MapData(str(root / entry["minimap"]), str(root / entry["height"]))
    for x, z, alt in [(75, 1275, 566), (17, 994, 585), (-78, -1011, 583), (-41, -508, 515)]:
        assert data.gap(x, z) is not None and not data.inside(x, z, alt)
        assert not data.blocked(x, z, alt)
    assert data.inside(75, 1275, 1100)                     # in the rock, underside 884, top 1,238
    flat = _MapData(str(root / entry["minimap"]), str(root / entry["height"]), overhangs=False)
    assert flat.inside(75, 1275, 566)                      # what the service read
