"""ADR 222: in a `rock` round, ADR 192's chase-hold bypass measures the pull-out from
the rock under the latest fix as well as from the fixed 300 m.

Anomaly 021: the HUD altitude is mesh y, so over high rock that fixed floor lies
under the ground. In December 57% of crashes came over rock higher than 300 m, and
there the bypass fired 3 s or more before 11% of the crashes the chase held. On
2026-12-09 19:04:54 on Crucible the hold withheld a climb with a pull-out bottoming
out at about 670 m over rock at 1,101 m. What is pinned here, with a real
Controller, climb condition and terrain service:

- the arm is drawn by `pullout.rock_share`, logged and tagged `pullout_floor`;
- in a `rock` round a pull-out bottoming out under the rock plus `rock_margin_m`
  breaks the hold, though the 600 m alarm does not fire; a `fixed` round holds;
- over rock low enough that the rock plus the margin is under 300 m, both arms agree;
- a rock older than `rock_max_age_s`, or no lowest point on the tick, changes nothing;
- the rock is the top, or the gap's floor under an overhang's underside;
- a fix that puts the aircraft inside the rock gives no rock, so the hold stands
  (2026-12-10 02:01:43: such a fix broke the hold off a resupply approach);
- the tree hands over its lowest point every tick, firing or not.
"""

import logging
import random
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from tests import test_mission_stats as ms
from tests import test_pursuit_recovery as tpr
from tests.test_behavior_tree import make_snap
from tests.test_pullout import FAST_HIGH, FAST_LOW, _cond, _settle
from tests.test_pursuit_hold import _hold_ctrl, _withheld
from tests.test_pursuit_recovery import _stop
from wingman.config_schema import schema_default, validate_config
from wingman.controller import PULLOUT_FIXED, PULLOUT_ROCK
from wingman.pullout import lowest_point_m
from wingman.terrain_service import TerrainService

_CFG = yaml.safe_load((Path(__file__).parents[1] / "wingman" / "config.yaml").read_text())

# 2026-12-09 19:04:54 on Crucible: 1,039 m at 714 KPH on a -29 degree path, the
# last fix's rock at 1,101 m.
_LOWEST = lowest_point_m(1039.0, 714.0, -29.0, 2.0)
_ROCK = 1101.0


def _rock_ctrl(monkeypatch, share=1.0, draw=True, margin=150.0, max_age=3.0):
    """A controller in an ADR 181 hold round, inside a pursuit with its target in
    view. ADR 222's arm is `rock` at share 1 and `fixed` at 1e-9."""
    monkeypatch.setattr(tpr, "_CLIMB", {**tpr._CLIMB, "pullout": {
        "bypass_holdoff_below_m": 300, "rock_share": share, "rock_margin_m": margin,
        "rock_max_age_s": max_age}})
    ctrl = _hold_ctrl(monkeypatch)
    ctrl.pullout_rock_trial._rng = random.Random(1)
    if draw:
        ctrl.pullout_rock_new_round()
    ctrl._note_pursuit_objective("target")
    return ctrl


def _messages(caplog):
    return [r.getMessage() for r in caplog.records]


# -- the arm ------------------------------------------------------------------------

def test_the_shipped_config_draws_the_rock_arm_in_half_the_rounds_and_the_default_is_off():
    assert validate_config(_CFG) == []
    pullout = _CFG["behavior_tree"]["climb"]["pullout"]
    assert (pullout["rock_share"], pullout["rock_margin_m"], pullout["rock_max_age_s"]) == (
        0.5, 150, 3.0)
    assert schema_default("behavior_tree.climb.pullout.rock_share") == 0.0


def test_the_round_start_draws_logs_and_tags_the_arm(monkeypatch, caplog):
    ctrl = _rock_ctrl(monkeypatch, draw=False)
    notes = []
    ctrl.set_round_note(lambda name, ts: notes.append(name))
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.pullout_rock_new_round()
    assert notes == ["pullout_arm_rock"]
    assert "PULL-OUT TRIAL: round 1 — rock arm (ADR 222, share 1.00)" in _messages(caplog)
    assert ctrl.pullout_rock_trial.arm == PULLOUT_ROCK


def test_the_learned_share_main_sets_is_the_share_the_round_draws_with(monkeypatch, caplog):
    """ADR 231: a live run's main sets the share trial-shares wrote on this trial
    before the first round; the round line names it."""
    ctrl = _rock_ctrl(monkeypatch, share=0.5, draw=False)
    ctrl.pullout_rock_trial.share = 0.4
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.pullout_rock_new_round()
    assert any(m.endswith("arm (ADR 222, share 0.40)") for m in _messages(caplog))
    assert ctrl.pullout_rock_trial.probability in (0.4, 0.6)


def test_the_arm_tags_the_round_for_the_summary(tmp_path):
    t = ms._tracker(tmp_path)
    t._startup_done = True
    ms._enter_battle(t, ts=100.0)
    t.on_event("pullout_arm_rock", 100.1)
    ms._leave_battle(t, ts=400.0)
    ms._enter_battle(t, ts=500.0)
    t.on_event("pullout_arm_fixed", 500.1)
    ms._leave_battle(t, ts=800.0)
    first, second = t.finalize()["missions"]
    assert first["tags"] == {"pullout_floor": "rock"}
    assert second["tags"] == {"pullout_floor": "fixed"}


def test_with_the_trial_off_nothing_is_drawn_and_the_rock_changes_nothing(monkeypatch):
    ctrl = _rock_ctrl(monkeypatch, share=0.0, draw=False)
    notes = []
    ctrl.set_round_note(lambda name, ts: notes.append(name))
    ctrl.pullout_rock_new_round()
    assert notes == [] and ctrl.pullout_rock_trial.arm is None
    ctrl.set_pullout_fresh_m(_LOWEST)
    ctrl.set_rock_under_m(_ROCK, time.time())
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()


# -- the bypass ---------------------------------------------------------------------

def test_in_a_rock_round_a_pull_out_under_the_rock_breaks_the_hold(monkeypatch, caplog):
    """The 19:04:54 case: the 600 m alarm does not fire (no live lowest point), and
    the pull-out bottoms out about 430 m under the rock."""
    ctrl = _rock_ctrl(monkeypatch)
    ctrl.set_pullout_lowest_m(None)
    ctrl.set_pullout_fresh_m(_LOWEST)
    ctrl.set_rock_under_m(_ROCK, time.time())
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
        assert not _withheld(caplog)
        assert ("Controller: crash recovery breaks the chase hold — a pull-out would bottom "
                f"out at {_LOWEST:.0f} m, under the rock (1101 m) plus 150 m (ADR 222)"
                in _messages(caplog))
    finally:
        _stop(ctrl)


def test_in_a_fixed_round_the_same_reading_is_held(monkeypatch):
    ctrl = _rock_ctrl(monkeypatch, share=1e-9)
    assert ctrl.pullout_rock_trial.arm == PULLOUT_FIXED
    ctrl.set_pullout_lowest_m(None)
    ctrl.set_pullout_fresh_m(_LOWEST)
    ctrl.set_rock_under_m(_ROCK, time.time())
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()


@pytest.mark.parametrize("share", [1.0, 1e-9])
def test_over_low_rock_both_arms_agree(monkeypatch, caplog, share):
    """Rock at 60 m plus 150 m is under 300 m: the fixed floor stands in both arms."""
    ctrl = _rock_ctrl(monkeypatch, share=share)
    ctrl.set_rock_under_m(60.0, time.time())
    ctrl.set_pullout_lowest_m(320.0)
    ctrl.set_pullout_fresh_m(320.0)
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    ctrl.set_pullout_lowest_m(250.0)
    ctrl.set_pullout_fresh_m(250.0)
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
        assert ("Controller: crash recovery breaks the chase hold — a pull-out would bottom "
                "out at 250 m (ADR 192)" in _messages(caplog))
    finally:
        _stop(ctrl)


def test_a_stale_rock_leaves_the_fixed_floor(monkeypatch):
    ctrl = _rock_ctrl(monkeypatch)
    ctrl.set_pullout_fresh_m(_LOWEST)
    ctrl.set_rock_under_m(_ROCK, time.time() - 3.5)
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()


def test_a_tick_with_no_lowest_point_breaks_nothing(monkeypatch):
    ctrl = _rock_ctrl(monkeypatch)
    ctrl.set_pullout_fresh_m(None)
    ctrl.set_rock_under_m(_ROCK, time.time())
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()


# -- the rock -----------------------------------------------------------------------

def _overhang_map(tmp_path):
    """Open water at -232.3 m, and from x = 496 m eastward an overhang: rock from
    800 m up to 1,500 m over air down to the water."""
    top = np.full((1600, 1600), -232.3, np.float32)
    floor = np.full((1600, 1600), np.nan, np.float32)
    ceil = np.full((1600, 1600), np.nan, np.float32)
    col = 800 + 500 // 16
    top[:, col:], floor[:, col:], ceil[:, col:] = 1500.0, -232.3, 800.0
    minimap = tmp_path / "minimap.png"
    cv2.imwrite(str(minimap), np.random.default_rng(0).integers(0, 255, (256, 256), dtype=np.uint8))
    height = tmp_path / "height.npz"
    np.savez(height, top=top, floor=floor, ceil=ceil, cell=16.0, origin=-12800.0)
    return {"minimap": str(minimap), "height": str(height)}


def test_the_rock_is_the_top_or_the_gap_floor_under_the_underside(tmp_path):
    svc = TerrainService({"maps": {"M": _overhang_map(tmp_path)}})
    assert svc.rock_under("M", 0.0, 0.0, 500.0) == pytest.approx(-232.3)      # open water
    assert svc.rock_under("M", 750.0, 0.0, 600.0) == pytest.approx(-232.3)    # in the gap
    assert svc.rock_under("M", 750.0, 0.0, 820.0) == pytest.approx(-232.3)    # within its tolerance
    assert svc.rock_under("M", 750.0, 0.0, 1600.0) == pytest.approx(1500.0)   # over the top
    assert svc.rock_under("M", 750.0, 0.0, 1480.0) == pytest.approx(1500.0)   # within its tolerance
    assert svc.rock_under("M", 750.0, 0.0, None) == pytest.approx(1500.0)     # no altitude
    assert svc.rock_under("NOWHERE", 0.0, 0.0, 500.0) is None


def _flat_map(tmp_path, top_m):
    """Rock everywhere with its top at `top_m`, no overhang."""
    top = np.full((1600, 1600), top_m, np.float32)
    nan = np.full((1600, 1600), np.nan, np.float32)
    minimap = tmp_path / "minimap.png"
    cv2.imwrite(str(minimap), np.random.default_rng(0).integers(0, 255, (256, 256), dtype=np.uint8))
    height = tmp_path / "height.npz"
    np.savez(height, top=top, floor=nan, ceil=nan, cell=16.0, origin=-12800.0)
    return {"minimap": str(minimap), "height": str(height)}


def test_a_fix_inside_the_rock_gives_no_rock(tmp_path):
    """Inside the overhang's rock, between its underside and its top, past the
    tolerance of both: the fix is not a real state, as `warns()` already holds."""
    svc = TerrainService({"maps": {"M": _overhang_map(tmp_path)}})
    assert svc.rock_under("M", 750.0, 0.0, 1000.0) is None
    assert svc.rock_under("M", 750.0, 0.0, 1460.0) is None


def test_the_icebound_snow_fix_inside_the_rock_no_longer_breaks_the_hold(monkeypatch, tmp_path):
    """2026-12-10 02:01:43 on Icebound Snow: HUD 1,200 m over a top at 1,233 m, a
    fix with 148 m/s against the HUD's 241. The rock arm broke the hold off a
    resupply approach with the marker in view, at a pull-out bottoming out at 989 m.
    The terrain service never warns from such a fix, and now it gives no rock."""
    svc = TerrainService({"maps": {"ICEBOUND SNOW": _flat_map(tmp_path, 1233.0)}})
    rock = svc.rock_under("ICEBOUND SNOW", 928.0, 998.0, 1200.0)
    assert rock is None
    ctrl = _rock_ctrl(monkeypatch)
    ctrl.set_pullout_lowest_m(None)
    ctrl.set_pullout_fresh_m(989.0)
    ctrl.set_rock_under_m(rock, time.time())
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    # A fix 23 m under that top lies within the tolerance: the rock stands and breaks the hold.
    near = svc.rock_under("ICEBOUND SNOW", 928.0, 998.0, 1210.0)
    assert near == pytest.approx(1233.0)
    ctrl.set_rock_under_m(near, time.time())
    ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
    finally:
        _stop(ctrl)


# -- the tree -----------------------------------------------------------------------

def test_the_tree_hands_over_its_lowest_point_every_tick_firing_or_not():
    cond = _cond()
    _settle(cond, **FAST_HIGH)
    assert not cond.pullout_active and cond.live_pullout_lowest is None
    assert cond.fresh_pullout_lowest == pytest.approx(lowest_point_m(3000, 1100, -30, 2.0))
    cond.update_emergency(make_snap(**FAST_LOW))
    assert cond.fresh_pullout_lowest == pytest.approx(cond.live_pullout_lowest)
    cond.update_emergency(make_snap(**dict(FAST_LOW, speed_kph=None, path_deg=None)))
    assert cond.fresh_pullout_lowest is None, "a tick that computed none hands over none"
    cond.update_emergency(make_snap(**dict(FAST_LOW, is_respawning=True)))
    assert cond.fresh_pullout_lowest is None
    shadow = _cond(pullout_shadow=True)
    _settle(shadow, **FAST_HIGH)
    assert shadow.fresh_pullout_lowest is None


# -- the wiring -----------------------------------------------------------------------

def _terrain_handler(rock=_ROCK):
    """The real handler around a stub terrain service that fixes at (1104, 780)."""
    from unittest.mock import MagicMock

    from wingman.terrain_service import Fix, TerrainReading
    from wingman.tick_handlers import BehaviorTreeHandler

    analyzer = MagicMock()
    analyzer.match_map = "CRUCIBLE"
    analyzer.game_battle_alive = True
    analyzer.crops = {"MINIMAP": (0.0, 0.0, 1.0, 1.0)}
    analyzer.read_compass_heading.return_value = 0.0
    terrain = MagicMock()
    terrain.enabled = True
    terrain.arm = "map"
    terrain.map_for.return_value = "CRUCIBLE"
    terrain.observe.return_value = TerrainReading(Fix(time.time(), 1104.0, 780.0, 0.94, 0.43),
                                                  ground=_ROCK)
    terrain.warns.return_value = True
    terrain.action.return_value = "climb"
    terrain.rock_under.return_value = rock
    ctrl = MagicMock()
    handler = BehaviorTreeHandler(analyzer, ctrl, {})
    handler.set_terrain_service(terrain)
    handler._escape = None
    return handler, terrain, ctrl


def test_each_fix_hands_the_rock_under_it_to_the_controller():
    from wingman.state import GameState
    handler, terrain, ctrl = _terrain_handler()
    act = handler._observe_terrain(np.zeros((1200, 1920, 3), np.uint8), GameState.GAME_BATTLE,
                                   1196.0, -84.0)
    assert act == "climb"
    terrain.rock_under.assert_called_once_with("CRUCIBLE", 1104.0, 780.0, 1196.0)
    rock, ts = ctrl.set_rock_under_m.call_args.args
    assert rock == _ROCK and abs(ts - time.time()) < 5.0


def test_a_failing_rock_lookup_never_costs_the_terrain_act():
    from wingman.state import GameState
    handler, terrain, ctrl = _terrain_handler()
    terrain.rock_under.side_effect = RuntimeError("no rock")
    act = handler._observe_terrain(np.zeros((1200, 1920, 3), np.uint8), GameState.GAME_BATTLE,
                                   1196.0, -84.0)
    assert act == "climb" and not ctrl.set_rock_under_m.called
