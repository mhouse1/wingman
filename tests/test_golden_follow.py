"""ADR 205 D2 and D3: the golden-path follower (wingman/golden_follow.py) and its wiring."""

import logging
import random
import threading
import time

import numpy as np
import pytest

from tests.test_golden_path import T0, _east_path, _golden
from tests.test_pursuit_mode import (_AnalyzerStub, _FrameCapture, _keys, _make_ctrl,
                                     _TrackerStub, _wait_for_pursuit_to_settle)
from wingman import controller as controller_module
from wingman.controller import ROLL_LEFT_KEY, ROLL_RIGHT_KEY
from wingman.golden_follow import (CONTROL, FOLLOW, GoldenFollower, GoldenFollowTrial,
                                   approach_end, point_ahead, point_back, project)
from wingman.golden_path import GoldenPaths, GoldenReading
from wingman.resupply import ResupplyMarker
from wingman.terrain_service import Fix, TerrainReading
from wingman.tick_handlers import BehaviorTreeHandler

# A path flying east along z=0 from x=-3000, re-arming at x=3000 (k=10), climbing out past it.
_PTS = np.array([(T0 + k, -3000.0 + 600.0 * k, 0.0, 1500.0) for k in range(14)])
_BEST = {"id": 3, "site": 0, "side": "E", "score": 0.7, "pinned": False, "pts": _PTS,
         "rearm": (3000.0, 0.0)}


def _reading(ring_m, heading="N", ring_off=20.0, ring=0, best=_BEST, ring_xz=None):
    return GoldenReading(ring=ring, ring_m=ring_m, ring_off_deg=ring_off, heading=heading,
                         best=best, off_m=500.0, paths_at_ring=1, ring_xz=ring_xz)


_RING0 = (3000.0, 0.0)      # _BEST's ring site


# --- the path's geometry ------------------------------------------------------------------

def test_the_approach_ends_at_the_rearm_not_at_the_end_of_the_climb_out():
    assert approach_end(_PTS, (3000.0, 0.0)) == 10
    assert approach_end(_PTS, None) == len(_PTS) - 1


def test_points_back_and_ahead_walk_the_path():
    entry, k = point_back(_PTS, 10, 1500.0)
    assert entry == pytest.approx((1500.0, 0.0)) and k == 7
    assert point_back(_PTS, 10, 1e6) == ((-3000.0, 0.0), 0)       # shorter than asked
    d, k, u = project(_PTS, 7, 10, 2000.0, 300.0)
    assert d == pytest.approx(300.0) and (k, u) == (8, pytest.approx(1.0 / 3.0))
    assert point_ahead(_PTS, k, u, 10, 600.0) == pytest.approx((2600.0, 0.0))
    assert point_ahead(_PTS, k, u, 10, 5000.0) == pytest.approx((3000.0, 0.0))   # not past the re-arm


# --- the follower's decisions ---------------------------------------------------------------

def test_it_engages_on_a_ring_ahead_with_a_path_from_another_heading_and_steers_for_the_entry():
    f = GoldenFollower()
    # At (0, -2500) flying north; the ring at (3000, 0) is 3.9 km off, and its path comes in heading E.
    step = f.step(_reading(3900.0), 0.0, -2500.0, 0.0)
    assert step.state == "engage" and step.leg == "entry" and step.aim == pytest.approx((1500.0, 0.0))
    assert step.steer.kind == "steer" and step.steer.error_norm > 0     # the entry, 31 deg right
    assert f.step(_reading(3800.0), 0.0, -2400.0, 31.0).steer.reason == "on-course"
    assert "state=engage ring=0 path=#3 leg=entry aim=1500,0" in step.log_text()
    assert f.step(_reading(3500.0), 0.0, -2000.0, 30.0).state == "follow"


@pytest.mark.parametrize("why,reading,heading", [
    ("already on the path's heading", _reading(3000.0, heading="E"), 90.0),
    ("the ring too far", _reading(4500.0), 30.0),
    ("the ring nearer than the entry point", _reading(1400.0), 30.0),
    ("the ring not ahead", _reading(3000.0, ring_off=60.0), 30.0),
    ("no compass heading", _reading(3000.0), None),
    ("no golden path at the ring", _reading(3000.0, best=None), 30.0),
])
def test_it_leaves_the_run_alone(why, reading, heading):
    assert GoldenFollower().step(reading, 0.0, -2500.0, heading) is None, why


def test_near_the_entry_it_follows_the_path_toward_the_ring():
    f = GoldenFollower()
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    step = f.step(_reading(1700.0), 1300.0, -200.0, 80.0)                # 283 m from the entry
    assert step.leg == "path" and step.aim == pytest.approx((1900.0, 0.0))  # 600 m on from (1300, 0)


def test_on_the_final_stretch_on_its_heading_counts_as_on_the_path():
    f = GoldenFollower()
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    assert f.step(_reading(1300.0 + 900.0), 2100.0, 250.0, 95.0).leg == "path"


@pytest.mark.parametrize("why,reading", [
    ("within handback of the ring", _reading(700.0)),
    ("another ring", _reading(3000.0, ring=1)),
    ("another best path", _reading(3000.0, best=dict(_BEST, id=9))),
])
def test_it_lets_go(why, reading):
    f = GoldenFollower()
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    step = f.step(reading, 0.0, -2000.0, 30.0)
    assert step.state == "release" and step.steer is None and not f.engaged, why
    assert f.step(_reading(600.0), 0.0, -2000.0, 30.0) is None


def _engaged_with_site():
    f = GoldenFollower()
    # From (0, -2500) the ring at (3000, 0) bears 50 deg: 20 deg right of a 30 deg heading.
    assert f.step(_reading(3900.0, ring_xz=_RING0), 0.0, -2500.0, 30.0).state == "engage"
    return f


def test_it_keeps_its_ring_and_path_when_the_shadow_names_another():
    """2026-11-28: 5 of 17 follow releases were 'the ring headed for is now N'. The follower's own
    turn moves the track the shadow picks its ring from, so it keeps the ring it engaged."""
    f = _engaged_with_site()
    other = dict(_BEST, id=9, site=1, pts=_PTS + np.array([0.0, 0.0, 5000.0, 0.0]))
    step = f.step(_reading(2500.0, ring=1, best=other, ring_xz=(0.0, 5000.0)), 500.0, -2000.0, 30.0)
    assert step.state == "follow" and (step.ring, step.path_id) == (0, 3)
    assert step.aim == pytest.approx((1500.0, 0.0))                     # its own path's entry point


@pytest.mark.parametrize("why,x,z,heading,reading,reason", [
    ("the ring well off the nose", 0.0, -2500.0, 200.0, _reading(3900.0, ring_xz=_RING0), "deg off the nose"),
    ("within handback by its own distance, the shadow naming another ring", 2500.0, -300.0, 80.0,
     _reading(3000.0, ring=1, ring_xz=(0.0, 5000.0)), "m from the ring"),
    ("the same ring's best path changed", 500.0, -2000.0, 30.0,
     _reading(3000.0, best=dict(_BEST, id=9), ring_xz=_RING0), "the best path changed"),
])
def test_with_the_site_known_it_still_lets_go(why, x, z, heading, reading, reason):
    f = _engaged_with_site()
    step = f.step(reading, x, z, heading)
    assert step.state == "release" and reason in step.reason and not f.engaged, why


def test_a_compass_flipped_against_the_track_holds_the_ring_and_steers_nothing():
    """2026-11-29 05:01:51, pulling out of a -205 m/s dive: the compass read 51 deg on a 265 deg
    track, and the follower let go of a ring 18 deg off the nose as '169 deg off'."""
    f = _engaged_with_site()                                            # at (0, -2500), heading 30
    step = f.step(_reading(3700.0, ring_xz=_RING0), 150.0, -2240.0, 210.0)   # track 30, compass 210
    assert step.state == "follow" and f.engaged
    assert step.steer.kind == "none" and step.steer.reason == "compass-off-track"
    # The compass back on the track: steering resumes on the same ring.
    step = f.step(_reading(3500.0, ring_xz=_RING0), 300.0, -1980.0, 30.0)
    assert step.state == "follow" and step.steer.reason in ("steering", "on-course")


def test_a_real_turn_away_still_lets_go():
    """2026-11-29 04:59:35: the compass went 175 to 49 deg in a hard turn and the fixes turned with
    it, so the ring really was behind: that release stands."""
    f = _engaged_with_site()
    step = f.step(_reading(3700.0, ring_xz=_RING0), -150.0, -2760.0, 210.0)  # track 210, compass 210
    assert step.state == "release" and "deg off the nose" in step.reason


def test_it_does_not_engage_on_a_compass_off_the_track():
    f = GoldenFollower()
    assert f.step(None, 0.0, -2700.0, 30.0) is None                    # the previous fix
    assert f.step(_reading(3900.0, ring_xz=_RING0), 0.0, -2500.0, 200.0) is None   # track 0, compass 200


def test_the_shadow_reading_carries_the_rings_site_and_logs_the_same_line(tmp_path):
    """The follower's site comes from the real GoldenPaths.observe; the shadow line is unchanged."""
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)]))
    for k, x in enumerate((-2100.0, -1800.0, -1500.0)):
        golden.note_fix("TEST MAP", T0 + 1.5 * k, x, 50.0)
    seen = golden.observe("TEST MAP", -1500.0, 50.0, 1620.0)
    assert seen.ring == 0 and seen.ring_xz == pytest.approx((3000.0, 0.0))
    assert "ring_xz" not in seen.log_text("TEST MAP") and "3000" not in seen.log_text("TEST MAP")


def test_the_end_of_the_run_releases_it():
    f = GoldenFollower()
    assert f.reset() is None
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    assert f.reset().state == "release" and not f.engaged


def test_the_trial_draws_per_round_and_is_off_by_default():
    from wingman.config_schema import schema_default
    assert schema_default("terrain_service.golden_paths.follow.share") == 0.0
    assert GoldenFollowTrial(0.0).new_round() is None
    trial = GoldenFollowTrial(0.5, rng=random.Random(4))
    arms = [trial.new_round() for _ in range(40)]
    assert set(arms) == {FOLLOW, CONTROL} and trial.rounds == 40
    with pytest.raises(ValueError):
        GoldenFollowTrial(1.5)


# --- the tick: decides on each fix, hands the error to the controller --------------------

def _ctrl_for_tick(monkeypatch, share=1.0):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    from wingman.controller import Controller
    from wingman.controller_config import ControllerConfig
    ctrl = Controller((0, 0, 1920, 1200), exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True))
    ctrl.configure_golden_follow({"share": share})
    ctrl._padlock_engaged = False          # confirmed off, as note_padlock_center_dot leaves it
    notes = []
    ctrl._round_note = lambda name, ts: notes.append(name)
    ctrl.golden_follow_new_round()
    return ctrl, notes


def _tick_handler(tmp_path, ctrl):
    handler = BehaviorTreeHandler(None, ctrl, {})
    handler.set_golden_paths(GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)])))
    handler.set_golden_follower(GoldenFollower())
    return handler


def _fixes(handler, heading):
    """Flying north at x=700: ring 0 at (3000, 0) is 43 deg right and 3.4 km off, ring 1 behind
    the left wing; the entry point (1500, 0) is 18 deg right."""
    for k, z in enumerate((-3100.0, -2800.0, -2500.0)):
        handler._observe_golden("TEST MAP", TerrainReading(fix=Fix(T0 + 1.5 * k, 700.0, z, 0.9, 0.4)),
                                1500.0, heading)
        handler._step_golden_follower()             # as tick() does, after the padlock dot


def test_the_follow_arm_hands_the_roll_error_to_the_controller(tmp_path, monkeypatch, caplog):
    ctrl, notes = _ctrl_for_tick(monkeypatch, share=1.0)
    assert notes == ["follow_arm_follow"] and ctrl.golden_follow_arm() == FOLLOW
    handler = _tick_handler(tmp_path, ctrl)
    ctrl._resupply_run_active = True
    with caplog.at_level(logging.DEBUG, logger="wingman.tick_handlers"):
        _fixes(handler, 0.0)
    seq, _t, err = ctrl._golden_follow_cmd
    assert err is not None and err > 0 and ctrl._golden_follow_fresh() is not None
    assert any("GOLDENFOLLOW[follow]: state=engage ring=0 path=#3" in r.getMessage() for r in caplog.records)
    ctrl._resupply_run_active = False                     # a re-arm: the run is over
    with caplog.at_level(logging.INFO, logger="wingman.tick_handlers"):
        _fixes(handler, 0.0)
    assert ctrl._golden_follow_cmd is None
    assert any("state=release" in r.getMessage() for r in caplog.records)


def test_the_control_arm_only_logs_what_it_would_have_steered(tmp_path, monkeypatch, caplog):
    ctrl, notes = _ctrl_for_tick(monkeypatch, share=1.0)
    ctrl._golden_follow_trial.arm = CONTROL
    handler = _tick_handler(tmp_path, ctrl)
    ctrl._resupply_run_active = True
    with caplog.at_level(logging.INFO, logger="wingman.tick_handlers"):
        _fixes(handler, 0.0)
    assert ctrl._golden_follow_cmd is None
    assert any("GOLDENFOLLOW[control]: state=engage" in r.getMessage() for r in caplog.records)


def test_with_the_trial_off_nothing_is_decided(tmp_path, monkeypatch, caplog):
    ctrl, notes = _ctrl_for_tick(monkeypatch, share=0.0)
    assert notes == [] and ctrl.golden_follow_arm() is None
    handler = _tick_handler(tmp_path, ctrl)
    ctrl._resupply_run_active = True
    with caplog.at_level(logging.DEBUG, logger="wingman.tick_handlers"):
        _fixes(handler, 0.0)
    assert ctrl._golden_follow_cmd is None
    assert not any("GOLDENFOLLOW" in r.getMessage() for r in caplog.records)


def test_with_the_padlock_not_confirmed_off_the_follower_has_no_heading(tmp_path, monkeypatch):
    """The compass reads the camera then, not the nose (ADR 140: unknown is untrusted)."""
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    ctrl._padlock_engaged = None
    handler = _tick_handler(tmp_path, ctrl)
    ctrl._resupply_run_active = True
    _fixes(handler, 0.0)
    assert ctrl._golden_follow_cmd is None and not handler._golden_follower.engaged


def test_the_follower_steps_after_the_tick_refreshes_the_padlock_state():
    import inspect
    src = inspect.getsource(BehaviorTreeHandler.tick)
    assert src.index("self._ctrl.note_padlock_center_dot(") < src.index("self._step_golden_follower()")


def test_a_command_older_than_max_fix_age_is_not_applied(monkeypatch):
    ctrl, _ = _ctrl_for_tick(monkeypatch)
    ctrl.set_golden_follow(0.5)
    assert ctrl._golden_follow_fresh() is not None
    seq, t, err = ctrl._golden_follow_cmd
    ctrl._golden_follow_cmd = (seq, t - ctrl._golden_follow_max_age_s - 0.1, err)
    assert ctrl._golden_follow_fresh() is None


# --- the pursuit loop: the follower's roll in place of the marker's -----------------------

def _pursuit_with_marker_right(monkeypatch, caplog, follow_err):
    caplog.set_level("DEBUG", logger="wingman.controller")
    marker = ResupplyMarker(1400, 600, 40, 40, 300, 0)      # right of centre: the run rolls right
    monkeypatch.setattr(controller_module, "find_resupply_marker", lambda _frame, **_kw: marker)
    monkeypatch.setattr(controller_module.cv2, "imwrite", lambda path, frame: True)
    ctrl = _make_ctrl(monkeypatch, analyzer=_AnalyzerStub(ammo=0), capture=_FrameCapture(),
                      pursuit_enabled=True, pursuit_max_duration_s=5.0,
                      empty_confirm_reads=1, resupply_priority_actuate=True)
    ctrl.set_target_tracker(_TrackerStub(visible=False))
    ctrl.configure_golden_follow({"share": 1.0})
    stop = threading.Event()

    def feed():                                  # a fix every 0.3 s, as the tick would
        while not stop.wait(0.3):
            if follow_err is not None:
                ctrl.set_golden_follow(follow_err)
    feeder = threading.Thread(target=feed, daemon=True)
    if follow_err is not None:
        ctrl.set_golden_follow(follow_err)       # a fix already in hand
    feeder.start()
    ctrl.pursue_and_engage(weapon_already_switched=True)
    try:
        time.sleep(1.2)
        keys = _keys(ctrl)
    finally:
        stop.set()
        ctrl._eject_stop.set()
        _wait_for_pursuit_to_settle(ctrl)
        feeder.join(timeout=2.0)
    return keys


def test_on_the_follow_arm_the_follower_has_the_roll_not_the_marker(monkeypatch, caplog):
    """Before the run's resupply steering starts (the first cycle, missiles not yet confirmed
    empty) the run steers as before; from then on the follower has the roll."""
    keys = _pursuit_with_marker_right(monkeypatch, caplog, follow_err=-0.8)
    assert ("key_press", ROLL_LEFT_KEY) in keys, "the follower's left turn"
    took = caplog.text.index("follower has the roll (ADR 205)")
    assert "roll_left - pressing" in caplog.text[took:]
    assert "roll_right - pressing" not in caplog.text[took:], "the marker to the right is not steered at"


def test_without_a_follower_command_the_marker_has_the_roll(monkeypatch, caplog):
    keys = _pursuit_with_marker_right(monkeypatch, caplog, follow_err=None)
    assert ("key_press", ROLL_RIGHT_KEY) in keys
    assert ("key_press", ROLL_LEFT_KEY) not in keys
