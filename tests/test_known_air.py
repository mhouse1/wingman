"""ADR 214: the terrain warning flies the way out that stays in known-good air."""

import json
import logging
import math
import random
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
import yaml

from constants import CONFIG_PATH
from wingman.airspace import AirspaceRecord
from wingman.controller import Controller
from wingman.known_air import (CONTROL, ESCAPE, HOLD, Candidate, KnownAir, KnownAirTrial,
                               TerrainEscape, choose, corridor_mask, escape_act)
from wingman.terrain_service import WAY_OUT_CANDIDATES, fly_candidate, fly_path, way_out_act
from wingman.tick_handlers import BehaviorTreeHandler

CELL = 64.0
ORIGIN = -640.0
N = 20                      # a 1,280 m arena of 64 m cells, centred on 0, 0


class _Flat:
    """A height map with one ridge: ground at `low`, and `high` for x >= ridge_x."""

    def __init__(self, low=0.0, high=None, ridge_x=None):
        self.low, self.high, self.ridge_x = low, high, ridge_x

    def ground(self, x, z):
        if self.high is not None and x >= self.ridge_x:
            return self.high
        return self.low


# --- the projection is the map arm's own ------------------------------------------------

@pytest.mark.parametrize("name, turn, pull, level, react", WAY_OUT_CANDIDATES)
@pytest.mark.parametrize("ridge", [None, 900.0])
def test_fly_path_meets_the_ground_when_fly_candidate_does(name, turn, pull, level, react, ridge):
    data = _Flat(0.0, 400.0 if ridge else None, ridge)
    args = (data, 0.0, 0.0, 250.0, 30.0, 300.0, -20.0, turn, pull, 5.0)
    impact, pts = fly_path(*args, reaction_s=react, level_deg_s=level)
    assert impact == fly_candidate(*args, reaction_s=react, level_deg_s=level)
    assert pts.shape[1] == 4 and len(pts) > 0
    assert pts[0, 0] == pytest.approx(0.1)
    if impact is None:
        assert pts[-1, 0] == pytest.approx(5.0)
    else:
        assert pts[-1, 0] == pytest.approx(impact)


@pytest.mark.parametrize("best, hold, warns, act", [
    ("left", 2.0, False, "left"), ("left+climb", 2.0, False, "left"),
    ("right", 2.0, False, "right"), ("right+climb", 2.0, True, "right"),
    ("climb", 2.0, False, "climb"), ("hold", 2.0, True, "climb"), ("hold", 2.0, False, None),
    ("left", None, True, None),                       # holding course is clear: nothing flies
])
def test_way_out_act_is_the_map_arms_rule(best, hold, warns, act):
    assert way_out_act({"hold": hold, best: 3.0}, best, warns) == act


# --- known-good air ----------------------------------------------------------------------

def _record(floor, floor2):
    z = np.zeros((N, N))
    return AirspaceRecord(CELL, ORIGIN, floor, floor2, z, z, z, np.full((N, N), np.nan), z,
                          np.zeros((N, N), dtype=bool))


def _arena(tmp_path, floor_cells, trusted_cells, golden_pts=None, top=0.0):
    """Write a record, a height map and golden paths for map "M" (arena key "m")."""
    floor = np.full((N, N), np.nan)
    floor2 = np.full((N, N), np.nan)
    for (i, j), v in floor_cells.items():
        floor[i, j] = v
    for (i, j), v in trusted_cells.items():
        floor[i, j] = v if math.isnan(floor[i, j]) else min(floor[i, j], v)
        floor2[i, j] = v
    _record(floor, floor2).save(str(tmp_path / "m-airspace.npz"))
    np.savez(tmp_path / "m-height-16m.npz", top=np.full((80, 80), top, np.float32), cell=16.0,
             origin=ORIGIN)
    if golden_pts is not None:
        (tmp_path / "m-golden.json").write_text(json.dumps({
            "sites": [[0.0, 0.0, 100.0]],
            "paths": [{"id": 1, "site": 0, "side": "N", "score": 0.5, "pinned": False,
                       "waypoints": [list(p) for p in golden_pts], "rearm": [0.0, 0.0]}]}))
    return {"M": {"minimap": str(tmp_path / "m-minimap.png"),
                  "height": str(tmp_path / "m-height-16m.npz")}}


def _cell(x, z):
    return int(math.floor((z - ORIGIN) / CELL)), int(math.floor((x - ORIGIN) / CELL))


def _pts(*xzh, step=0.1):
    return np.asarray([(step * (k + 1), x, z, h) for k, (x, z, h) in enumerate(xzh)])


def test_a_trusted_floor_is_known_good_above_it_and_not_below(tmp_path):
    maps = _arena(tmp_path, {}, {_cell(100.0, 100.0): 300.0})
    known = KnownAir(maps, golden_halfwidth_m=0.0)
    got = known.known("M", _pts((100.0, 100.0, 400.0), (100.0, 100.0, 320.0), (500.0, 500.0, 900.0)))
    # 400 clears the floor by the record's 50 m; 320 does not; an unflown cell is not known
    assert got.tolist() == [True, False, False]


def test_a_one_pass_floor_counts_only_in_a_golden_corridor(tmp_path):
    lane = {_cell(x, 0.0): 200.0 for x in (-200.0, -100.0, 0.0, 100.0, 200.0)}
    off = {_cell(0.0, 400.0): 200.0}
    path = [(0.0, x, 0.0, 250.0) for x in (-200.0, 0.0, 200.0)]
    maps = _arena(tmp_path, {**lane, **off}, {}, golden_pts=path)
    known = KnownAir(maps, golden_halfwidth_m=100.0)
    got = known.known("M", _pts((0.0, 0.0, 300.0), (0.0, 400.0, 300.0), (0.0, 0.0, 220.0)))
    # on the path at 300 m: known; the same floor off the path: not; under floor + 50 m: not
    assert got.tolist() == [True, False, False]


def test_the_mesh_overrules_the_corridor(tmp_path):
    lane = {_cell(0.0, 0.0): 200.0}
    path = [(0.0, -100.0, 0.0, 250.0), (0.0, 100.0, 0.0, 250.0)]
    maps = _arena(tmp_path, lane, {}, golden_pts=path, top=500.0)   # rock up to 500 m
    known = KnownAir(maps, golden_halfwidth_m=100.0)
    assert known.known("M", _pts((0.0, 0.0, 300.0))).tolist() == [False]


def test_seconds_counts_the_known_points_and_the_first(tmp_path):
    maps = _arena(tmp_path, {}, {_cell(100.0, 100.0): 0.0})
    known = KnownAir(maps, golden_halfwidth_m=0.0)
    pts = _pts((900.0, 900.0, 500.0), (100.0, 100.0, 500.0), (100.0, 100.0, 500.0))
    assert known.seconds("M", pts) == (pytest.approx(0.2), pytest.approx(0.2))
    assert known.seconds("M", _pts((900.0, 900.0, 500.0))) == (0.0, None)


def test_a_map_with_no_record_has_no_known_air(tmp_path):
    maps = {"M": {"minimap": str(tmp_path / "x-minimap.png"), "height": str(tmp_path / "x-height-16m.npz")}}
    assert KnownAir(maps, 100.0).known("M", _pts((0.0, 0.0, 9000.0))).tolist() == [False]
    assert KnownAir(maps, 100.0).known("OTHER", _pts((0.0, 0.0, 9000.0))).tolist() == [False]


def test_corridor_mask_marks_the_path_and_its_width():
    paths = [{"pts": np.asarray([(0.0, -300.0, 0.0, 100.0), (0.0, 300.0, 0.0, 100.0)])}]
    thin = corridor_mask(paths, ORIGIN, CELL, N, 0.0)
    wide = corridor_mask(paths, ORIGIN, CELL, N, 130.0)
    i, j = _cell(0.0, 0.0)
    assert thin[i, j] and not thin[i + 2, j]
    assert wide[i + 2, j] and not wide[i + 4, j]
    assert not thin[i, _cell(600.0, 0.0)[1]]


# --- the choice ----------------------------------------------------------------------------

def _c(name, impact, known_s, first_s=None):
    return Candidate(name, impact, known_s, first_s if first_s is not None else (0.1 if known_s else None))


def test_the_clear_way_out_with_the_most_known_air_is_flown():
    d = choose([_c(HOLD, 2.0, 0.0), _c("climb", None, 1.5), _c("left", None, 4.0, 0.8),
                _c("right", 1.2, 5.0)], fallback="climb", min_known_s=1.0)
    assert (d.act, d.choice) == ("left", "left")       # "right" has more but meets the ground


def test_ties_go_to_the_sooner_then_to_the_least_turn():
    soon = choose([_c("climb", None, 3.0, 1.0), _c("left", None, 3.0, 0.4)], None, 1.0)
    assert soon.choice == "left"
    order = choose([_c("climb", None, 3.0, 0.5), _c("left+climb", None, 3.0, 0.5)], None, 1.0)
    assert order.choice == "climb"


def test_holding_course_in_known_air_flies_nothing():
    d = choose([_c(HOLD, None, 5.0), _c("climb", None, 5.0), _c("left", None, 2.0)], "climb", 1.0)
    assert (d.act, d.choice) == (None, HOLD)


def test_no_known_way_out_flies_the_map_arms_act():
    cands = [_c(HOLD, 2.0, 0.0), _c("climb", None, 0.5), _c("left", 1.0, 3.0)]
    assert choose(cands, "climb", 1.0).act == "climb"
    assert choose(cands, None, 1.0).act is None
    assert choose(cands, "right", 1.0).choice == "fallback"


def test_left_and_right_with_a_climb_fly_as_turns():
    assert choose([_c("right+climb", None, 4.0)], None, 1.0).act == "right"
    assert choose([_c("left+climb", None, 4.0)], None, 1.0).act == "left"


# --- the trial and the warning -----------------------------------------------------------

def test_the_trial_draws_per_round_and_share_zero_is_off():
    assert TerrainEscape({"share": 0.0}, {}).enabled is False
    esc = TerrainEscape({"share": 1.0}, {})
    assert esc.new_round() == ESCAPE and esc.flies()
    esc = TerrainEscape({"share": 0.5}, {}, rng=random.Random(3))
    arms = {esc.new_round() for _ in range(40)}
    assert arms == {ESCAPE, CONTROL} and esc.trial.rounds == 40
    assert KnownAirTrial(0.3).first == ESCAPE


def test_the_shipped_escape_is_off_after_its_score_verdict():
    """ADR 214 Validation 5, 2026-12-10: over 13 sessions (276 rounds) the escape scored 88
    a round less than control within sessions (p 0.022). The shipped share is 0, so no
    round is drawn or tagged, and ADR 174's way out flies in every round."""
    with open(CONFIG_PATH) as fh:
        shipped = yaml.safe_load(fh)["terrain_service"]["known_air"]
    assert shipped["share"] == 0.0
    esc = TerrainEscape(shipped, {})
    assert esc.enabled is False
    assert esc.new_round() is None and not esc.flies()


@pytest.mark.parametrize("ttc_y, ttc_m, inside, warns", [
    (2.9, None, False, True), (None, 3.0, False, True), (3.1, 3.2, False, False),
    (None, None, False, False), (1.0, 1.0, True, False)])
def test_the_warning_is_either_time_to_impact_at_3_s(ttc_y, ttc_m, inside, warns):
    esc = TerrainEscape({"share": 1.0}, {})
    reading = SimpleNamespace(ttc_y=ttc_y, ttc_m=ttc_m, inside_ground=inside)
    assert esc.warning(reading) is warns
    assert esc.warning(None) is False


def test_decide_scores_each_projected_path(tmp_path):
    maps = _arena(tmp_path, {}, {_cell(300.0, 0.0): 0.0})
    esc = TerrainEscape({"share": 1.0, "golden_halfwidth_m": 0.0, "min_known_s": 0.1}, maps)
    paths = {HOLD: (2.0, _pts((0.0, 0.0, 100.0))),
             "climb": (None, _pts((0.0, 0.0, 200.0), (0.0, 50.0, 250.0))),
             "right": (None, _pts((300.0, 0.0, 200.0), (300.0, 0.0, 200.0)))}
    d = esc.decide("M", paths, fallback="climb")
    assert (d.act, d.choice) == ("right", "right")
    assert "right=clear/0.2s/0.1s" in d.log_text()
    assert esc.decide("M", None, fallback="climb").act == "climb"


# --- the tick handler and the controller ---------------------------------------------------

def _handler(ctrl):
    with open(CONFIG_PATH, encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    return BehaviorTreeHandler(MagicMock(), ctrl, bt_cfg)


class _Terrain:
    def __init__(self, map_act=None, paths=None):
        self._map_act, self._paths, self.noted = map_act, paths, []

    def map_act(self, reading):
        return self._map_act

    def escape_paths(self, altitude, rate, now):
        return self._paths

    def note_act(self, act):
        self.noted.append(act)


def test_the_escape_arm_flies_its_own_choice_and_holds_the_airframe(tmp_path, caplog):
    maps = _arena(tmp_path, {}, {_cell(300.0, 0.0): 0.0})
    esc = TerrainEscape({"share": 1.0, "golden_halfwidth_m": 0.0, "hold_s": 4.0, "min_known_s": 0.1}, maps)
    esc.new_round()
    ctrl = MagicMock()
    terrain = _Terrain(map_act="climb",
                       paths={HOLD: (2.0, _pts((0.0, 0.0, 100.0))),
                              "right": (None, _pts((300.0, 0.0, 200.0), (300.0, 0.0, 200.0)))})
    reading = SimpleNamespace(ttc_y=2.0, ttc_m=1.5, inside_ground=False)
    with caplog.at_level(logging.INFO, logger="wingman.known_air"):
        before = time.time()
        assert escape_act(ctrl, terrain, esc, "M", reading, 1000.0, -10.0) == "right"
    assert terrain.noted == ["right"]
    until = ctrl.hold_terrain_escape.call_args[0][0]
    assert before + 4.0 <= until <= time.time() + 4.0
    assert any("ESCAPE: act=right choice=right" in r.getMessage() for r in caplog.records)


def test_the_escape_stays_quiet_with_no_warning_and_no_map_act():
    esc = TerrainEscape({"share": 1.0}, {})
    esc.new_round()
    ctrl = MagicMock()
    terrain = _Terrain(map_act=None, paths={HOLD: (None, _pts((0.0, 0.0, 100.0)))})
    reading = SimpleNamespace(ttc_y=None, ttc_m=4.0, inside_ground=False)
    assert escape_act(ctrl, terrain, esc, "M", reading, 1000.0, 0.0) is None
    assert terrain.noted == [] and not ctrl.hold_terrain_escape.called


def test_a_fallback_climb_is_noted_for_the_controller():
    esc = TerrainEscape({"share": 1.0}, {})          # no record: nothing is known
    esc.new_round()
    ctrl = MagicMock()
    terrain = _Terrain(map_act="climb", paths={HOLD: (1.5, _pts((0.0, 0.0, 100.0))),
                                               "climb": (None, _pts((0.0, 0.0, 150.0)))})
    reading = SimpleNamespace(ttc_y=1.5, ttc_m=1.0, inside_ground=False)
    assert escape_act(ctrl, terrain, esc, "M", reading, 1000.0, 0.0) == "climb"
    assert terrain.noted == ["climb"] and ctrl.hold_terrain_escape.called



def test_a_scoring_that_fails_flies_the_map_arms_act(caplog):
    """CR-020-06: an exception in the scoring lost the map arm's act for the tick, and the golden
    observation after it. D1: the escape never flies less than the map arm."""
    esc = TerrainEscape({"share": 1.0, "hold_s": 4.0}, {})
    esc.new_round()
    esc.decide = MagicMock(side_effect=ValueError("operands could not be broadcast"))
    ctrl = MagicMock()
    terrain = _Terrain(map_act="left", paths={HOLD: (1.5, _pts((0.0, 0.0, 100.0)))})
    reading = SimpleNamespace(ttc_y=1.5, ttc_m=1.0, inside_ground=False)
    with caplog.at_level(logging.INFO, logger="wingman.known_air"):
        assert escape_act(ctrl, terrain, esc, "M", reading, 1000.0, 0.0) == "left"
    assert terrain.noted == ["left"] and ctrl.hold_terrain_escape.called
    assert any("choice=fallback why=scoring failed" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("escaping, turns", [(True, True), (False, False)])
def test_a_held_chase_lets_the_escape_turn(escaping, turns):
    ctrl = MagicMock()
    ctrl.pursuit_holds_target.return_value = True
    ctrl.terrain_escape_active.return_value = escaping
    handler = _handler(ctrl)
    handler._terrain_turn_side = "left"
    handler._start_terrain_turn()
    assert ctrl.boundary_turn_mode.called is turns
    assert ctrl.note_hold_target_withheld.called is (not turns)


def test_the_controller_hold_runs_until_its_time():
    ns = SimpleNamespace(_terrain_escape_until=0.0)
    assert Controller.terrain_escape_active(ns) is False
    Controller.hold_terrain_escape(ns, time.time() + 5.0)
    Controller.hold_terrain_escape(ns, time.time() + 1.0)        # never shortened
    assert Controller.terrain_escape_active(ns) is True
    assert ns._terrain_escape_until > time.time() + 4.0
    ns._terrain_escape_until = time.time() - 0.1
    assert Controller.terrain_escape_active(ns) is False


# --- ADR 242: the low-air shadow ----------------------------------------------------------

def test_path_check_scores_a_held_path_against_known_air(tmp_path):
    maps = _arena(tmp_path, {}, {_cell(100.0, 100.0): 0.0})
    check = KnownAir(maps, golden_halfwidth_m=0.0).path_check(
        "M", _pts((900.0, 900.0, 500.0), (100.0, 100.0, 500.0), (100.0, 100.0, 300.0)))
    assert check.known_s == pytest.approx(0.2) and check.total_s == pytest.approx(0.3)
    assert check.leaves_s == pytest.approx(0.1)           # the first point is outside
    assert check.low_agl_m == pytest.approx(300.0)        # the mesh's top is 0 m
    assert check.log_text(None) == "hold=clear known=0.2/0.3s leaves=0.1s low_agl=300"
    assert check.log_text(2.4).startswith("hold=2.4s ")


def test_a_path_all_in_known_air_never_leaves_it(tmp_path):
    maps = _arena(tmp_path, {}, {_cell(100.0, 100.0): 0.0})
    check = KnownAir(maps, golden_halfwidth_m=0.0).path_check("M", _pts((100.0, 100.0, 400.0)))
    assert check.leaves_s is None and "leaves=-" in check.log_text(None)


def test_a_map_with_no_record_has_no_path_check(tmp_path):
    maps = {"M": {"minimap": str(tmp_path / "x-minimap.png"), "height": str(tmp_path / "x-height-16m.npz")}}
    assert KnownAir(maps, golden_halfwidth_m=0.0).path_check("M", _pts((0.0, 0.0, 100.0))) is None


def test_hold_path_is_the_escape_paths_holding_course():
    from wingman.terrain_service import TerrainService, hold_path
    svc = TerrainService({})
    svc._data = lambda name: _Flat(0.0, 400.0, 900.0)
    now = time.time()
    svc._steer_state = ("M", now - 0.5, 0.0, 0.0, 250.0, 0.0)
    impact, pts = hold_path(svc, 300.0, -20.0, now)
    want_impact, want_pts = svc.escape_paths(300.0, -20.0, now)[HOLD]
    assert impact == want_impact and np.array_equal(pts, want_pts)
    assert hold_path(svc, None, 0.0, now) is None                  # no altitude
    assert hold_path(svc, 300.0, 0.0, now + 5.0) is None           # the fix is too old


def _hold(monkeypatch, hold=None, error=None):
    """The service's held path, as `log_low_air` reads it."""
    def fake(terrain, altitude, rate, now):
        if error:
            raise error
        return hold
    monkeypatch.setattr("wingman.known_air.hold_path", fake)


def test_the_shadow_logs_the_held_path_and_steers_nothing(tmp_path, caplog, monkeypatch):
    from wingman.known_air import log_low_air
    maps = _arena(tmp_path, {}, {_cell(100.0, 100.0): 0.0})
    esc = TerrainEscape({}, maps)                          # the trial off, the shadow on by default
    pts = _pts((900.0, 900.0, 500.0), (100.0, 100.0, 500.0), (100.0, 100.0, 300.0))
    with caplog.at_level(logging.DEBUG, logger="wingman.known_air"):
        _hold(monkeypatch, (None, pts))
        assert log_low_air(object(), esc, "M", 500.0, -30.0) is None
        _hold(monkeypatch, None)
        log_low_air(object(), esc, "M", 500.0, -30.0)                    # no fresh fix: no line
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("LOWAIR:")]
    assert lines == ["LOWAIR: hold=clear known=0.2/0.3s leaves=0.1s low_agl=300"]


def test_the_shadow_off_or_failing_logs_nothing_and_raises_nothing(tmp_path, caplog, monkeypatch):
    from wingman.known_air import log_low_air
    maps = _arena(tmp_path, {}, {_cell(100.0, 100.0): 0.0})
    pts = _pts((100.0, 100.0, 500.0))
    with caplog.at_level(logging.DEBUG, logger="wingman.known_air"):
        _hold(monkeypatch, (None, pts))
        log_low_air(object(), TerrainEscape({"shadow_hold": False}, maps), "M", 500.0, 0.0)
        log_low_air(object(), None, "M", 500.0, 0.0)
        _hold(monkeypatch, error=RuntimeError("bad record"))
        log_low_air(object(), TerrainEscape({}, maps), "M", 500.0, 0.0)
    assert not any(r.getMessage().startswith("LOWAIR:") for r in caplog.records)


def test_the_shipped_shadow_is_on_and_the_escape_stays_off():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        known = yaml.safe_load(f)["terrain_service"]["known_air"]
    assert known["shadow_hold"] is True and known["share"] == 0.0


def test_the_terrain_tick_logs_lowair_with_the_escape_trial_off(tmp_path, caplog, monkeypatch):
    """The first live session (2026-12-14 01:59) logged no LOWAIR line in 537 fixes: the setter keeps
    the escape only while its trial is on (share 0 since ADR 214's verdict), and the tick handed the
    shadow None. So the escape here goes through the real setter at the shipped share."""
    from wingman.state import GameState
    from wingman.terrain_service import Fix, TerrainReading
    analyzer = MagicMock()
    analyzer.match_map = "M"
    analyzer.game_battle_alive = True
    analyzer.crops = {"MINIMAP": (0.0, 0.0, 1.0, 1.0)}
    analyzer.read_compass_heading.return_value = 0.0
    terrain = MagicMock()
    terrain.enabled, terrain.arm = True, "control"
    terrain.map_for.return_value = "M"
    terrain.observe.return_value = TerrainReading(Fix(time.time(), 100.0, 100.0, 0.9, 0.4), ground=0.0)
    terrain.warns.return_value = False
    terrain.action.return_value = "climb"
    terrain.rock_under.return_value = None
    held = []
    monkeypatch.setattr("wingman.known_air.hold_path",
                        lambda svc, alt, rate, now: held.append((svc, alt, rate)) or (None, _pts((100.0, 100.0, 400.0))))
    with open(CONFIG_PATH, encoding="utf-8") as f:
        shipped = yaml.safe_load(f)["terrain_service"]["known_air"]
    handler = BehaviorTreeHandler(analyzer, MagicMock(), {})
    handler.set_terrain_service(terrain)
    handler.set_terrain_escape(TerrainEscape(shipped, _arena(tmp_path, {}, {_cell(100.0, 100.0): 0.0})))
    assert handler._escape is None                              # the trial stays off
    with caplog.at_level(logging.DEBUG):
        act = handler._observe_terrain(np.zeros((1200, 1920, 3), np.uint8), GameState.GAME_BATTLE, 400.0, -12.0)
    assert act == "climb"                                        # the map arm's act, unchanged
    msgs = [r.getMessage() for r in caplog.records]
    terrain_i = next(i for i, m in enumerate(msgs) if m.startswith("TERRAIN:"))
    # after the TERRAIN: line; the record's first load logs its KNOWN AIR line in between
    assert [m for m in msgs[terrain_i + 1:] if m.startswith("LOWAIR:")] == [
        "LOWAIR: hold=clear known=0.1/0.1s leaves=- low_agl=400"]
    assert held == [(terrain, 400.0, -12.0)]


def test_no_escape_or_the_shadow_off_leaves_the_tick_quiet():
    handler = BehaviorTreeHandler(MagicMock(), MagicMock(), {})
    handler.set_terrain_escape(TerrainEscape({"shadow_hold": False}, {}))
    assert handler._low_air is None
    handler.set_terrain_escape(None)
    assert handler._low_air is None
