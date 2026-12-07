"""ADR 205 D2 and D3, and ADR 206: the golden-path follower (wingman/golden_follow.py) and its wiring.

The ADR 205 tests fly a follower with ADR 205's engage rule (`_ADR205`): their aircraft engages a
path 510 m out of its way, which ADR 206's default limit (500 m) declines. The mechanisms they
test, the ring kept, the compass check, the releases and the wiring, are ADR 206's too."""

import logging
import math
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
_ADR205 = {"max_detour_m": math.inf, "rearm_handback_m": 0.0, "behind_deg": 360.0}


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
    f = GoldenFollower(_ADR205)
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
    assert GoldenFollower(_ADR205).step(reading, 0.0, -2500.0, heading) is None, why


def test_near_the_entry_it_follows_the_path_toward_the_ring():
    f = GoldenFollower(_ADR205)
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    step = f.step(_reading(1700.0), 1300.0, -200.0, 80.0)                # 283 m from the entry
    assert step.leg == "path" and step.aim == pytest.approx((1900.0, 0.0))  # 600 m on from (1300, 0)


def test_on_the_final_stretch_on_its_heading_counts_as_on_the_path():
    f = GoldenFollower(_ADR205)
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    assert f.step(_reading(1300.0 + 900.0), 2100.0, 250.0, 95.0).leg == "path"


@pytest.mark.parametrize("why,reading", [
    ("within handback of the ring", _reading(700.0)),
    ("another ring", _reading(3000.0, ring=1)),
    ("another best path", _reading(3000.0, best=dict(_BEST, id=9))),
])
def test_it_lets_go(why, reading):
    f = GoldenFollower(_ADR205)
    f.step(_reading(3900.0), 0.0, -2500.0, 30.0)
    step = f.step(reading, 0.0, -2000.0, 30.0)
    assert step.state == "release" and step.steer is None and not f.engaged, why
    assert f.step(_reading(600.0), 0.0, -2000.0, 30.0) is None


def _engaged_with_site():
    f = GoldenFollower(_ADR205)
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
    f = GoldenFollower(_ADR205)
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
    f = GoldenFollower(_ADR205)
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


def test_the_shipped_config_flies_adr_206s_follower_not_adr_205s():
    """ADR 205's follower cost re-arms (Verdict, 2026-11-30) and its arm was turned off. ADR 206's
    flies in half the rounds; the shipped config must not set ADR 205's rule back."""
    import yaml
    from pathlib import Path
    from wingman.config_schema import schema_default
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "wingman" / "config.yaml").read_text())
    follow = cfg["terrain_service"]["golden_paths"]["follow"]
    assert follow["share"] == 0.5
    f = GoldenFollower(follow)
    assert f.max_detour_m == schema_default("terrain_service.golden_paths.follow.max_detour_m") == 500.0
    assert f.rearm_handback_m > 0 and f.behind_deg <= 90.0
    assert f.capture_between_fixes, "ADR 206 D5"
    assert f.closest_path, "ADR 206 D7"
    assert schema_default("terrain_service.golden_paths.follow.closest_path") is False


def test_the_shipped_roll_tap_corrects_a_quarter_of_the_error_per_fix(monkeypatch):
    """ADR 206 D6. Measured over 131 fix intervals with the follower holding the roll, the turn is
    about 7 deg/s per second of tap in a 3 s window and grows with the tap up to the longest seen.
    At kp 0.6 a fix corrected about 14% of the heading error (2026-12-02 04:15: an aim 45 deg off
    and 2.1 km away flown past at 6 deg/s). The tap stays short of the 1.5 s between fixes."""
    import yaml
    from pathlib import Path
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "wingman" / "config.yaml").read_text())
    ctrl, _ = _ctrl_for_tick(monkeypatch)
    ctrl.configure_golden_follow(cfg["terrain_service"]["golden_paths"]["follow"])
    tap = ctrl._golden_follow_tap
    assert tap["kp"] == 1.2 and tap["max_hold_sec"] == 1.2 < 1.5
    # 45 deg off the nose (error 0.5): a 0.6 s tap, against 0.3 s before.
    assert min(max(tap["kp"] * 0.5, tap["min_hold_sec"]), tap["max_hold_sec"]) == pytest.approx(0.6)


def test_segment_distance():
    from wingman.golden_follow import segment_m
    assert segment_m(0.0, 300.0, -500.0, 0.0, 500.0, 0.0) == pytest.approx(300.0)
    assert segment_m(900.0, 0.0, -500.0, 0.0, 500.0, 0.0) == pytest.approx(400.0)   # past the end
    assert segment_m(3.0, 4.0, 0.0, 0.0, 0.0, 0.0) == pytest.approx(5.0)            # no movement


def _pass_beside_the_entry(capture_between_fixes):
    """Engage, then two fixes each 421 m from the entry point (1500, 0) whose way between passes
    295 m from it, as at 21:50:22 on 2026-12-01 (403 m, then the entry 108 deg behind)."""
    f = GoldenFollower({"capture_between_fixes": capture_between_fixes})
    assert f.step(_reading206(), 0.0, -1000.0, 56.0).state == "engage"
    before = f.step(_reading206(), 1094.9, -112.5, 30.0)
    assert before.state == "follow" and before.leg == "entry"
    return f.step(_reading206(), 1394.9, 407.1, 70.0)


def test_a_pass_beside_the_entry_between_two_fixes_reaches_the_path():
    step = _pass_beside_the_entry(True)
    assert step.state == "follow" and step.leg == "path"
    assert abs(step.steer.relative_deg) < 90.0


def test_without_d5_the_same_pass_lets_go_as_no_longer_on_the_way():
    step = _pass_beside_the_entry(False)
    assert step.state == "release" and "no longer on the way" in step.reason


# --- ADR 206 D7: the closest path at the ring, not only the best -----------------------------
#
# Replayed over 819 resupply runs (2026-12-02), the best path alone engaged 160 within the 500 m
# limit, at a median detour of 275 m; every path at the ring offered, the one with the smallest
# detour taken, engaged 459 at 117 m. Every golden path is a re-arm with no crash after it.

_P = (0.0, -2500.0)                       # the aircraft; ring 0's site is at (3000, 0)
_TO_RING = (3000.0 / math.hypot(3000.0, 2500.0), 2500.0 / math.hypot(3000.0, 2500.0))
_HDG_TO_RING = math.degrees(math.atan2(_TO_RING[0], _TO_RING[1]))     # 50 deg
# Path #8 comes in along the aircraft's own line to the ring, from 2 km behind it: on the way.
_ONWAY_PTS = np.array([(T0 + k, _P[0] + (s - 2000.0) * _TO_RING[0], _P[1] + (s - 2000.0) * _TO_RING[1],
                        1500.0)
                       for k, s in enumerate(np.linspace(0.0, 2000.0 + math.hypot(3000.0, 2500.0), 11))])
_ONWAY = {"id": 8, "site": 0, "side": "NE", "score": 0.4, "pinned": False, "pts": _ONWAY_PTS,
          "rearm": (3000.0, 0.0)}


def _ring_reading(paths=(_BEST, _ONWAY)):
    """Ring 0 ahead, 3.9 km off; _BEST (#3) is its best path, 510 m out of the way from _P."""
    r = _reading(math.hypot(3000.0, 2500.0), heading="N", ring_off=20.0, ring_xz=_RING0)
    return GoldenReading(ring=r.ring, ring_m=r.ring_m, ring_off_deg=r.ring_off_deg, heading=r.heading,
                         best=r.best, off_m=r.off_m, paths_at_ring=len(paths), ring_xz=r.ring_xz,
                         ring_paths=tuple(paths))


def test_d7_engages_a_path_on_the_way_when_the_best_one_is_not():
    assert GoldenFollower({}).step(_ring_reading(), *_P, _HDG_TO_RING) is None, \
        "the best path alone is 510 m out of the way: no engage without D7"
    step = GoldenFollower({"closest_path": True}).step(_ring_reading(), *_P, _HDG_TO_RING)
    assert step.state == "engage" and step.path_id == 8 and step.detour < 50.0
    assert abs(step.steer.relative_deg) < 5.0
    assert "path=#8" in step.log_text() and "best=#3" in step.log_text()


def test_d7_takes_the_path_with_the_smallest_detour():
    wide = {"max_detour_m": 1000.0}
    assert GoldenFollower(wide).step(_ring_reading(), *_P, _HDG_TO_RING).path_id == 3
    step = GoldenFollower({**wide, "closest_path": True}).step(_ring_reading(), *_P, _HDG_TO_RING)
    assert step.path_id == 8
    # The best path taken logs no best=: it is the one followed.
    only_best = GoldenFollower({**wide, "closest_path": True}).step(_ring_reading((_BEST,)), *_P,
                                                                      _HDG_TO_RING)
    assert only_best.path_id == 3 and "best=" not in only_best.log_text()


def test_d7_skips_a_path_the_aircraft_is_already_on_the_heading_of():
    on_its_heading = dict(_ONWAY, side="N")       # the reading's own heading sector
    f = GoldenFollower({"closest_path": True})
    assert f.step(_ring_reading((_BEST, on_its_heading)), *_P, _HDG_TO_RING) is None


def test_d7_keeps_a_path_that_is_not_the_best_and_lets_go_when_the_file_drops_it():
    f = GoldenFollower({"closest_path": True})
    assert f.step(_ring_reading(), *_P, _HDG_TO_RING).path_id == 8
    x, z = _P[0] + 300.0 * _TO_RING[0], _P[1] + 300.0 * _TO_RING[1]
    step = f.step(_ring_reading(), x, z, _HDG_TO_RING)
    assert step.state == "follow" and step.path_id == 8, "let go because #8 is not the best path"
    x, z = x + 300.0 * _TO_RING[0], z + 300.0 * _TO_RING[1]
    gone = f.step(_ring_reading((_BEST,)), x, z, _HDG_TO_RING)
    assert gone.state == "release" and "no longer in the golden file" in gone.reason


def test_the_reading_carries_every_path_at_its_ring(tmp_path):
    from tests.test_golden_path import _path
    golden = GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7), _east_path(5, 0, 0.4, z=200.0),
                                            _path(9, 1, "W", 0.9, [(T0, -2000.0, 0.0, 1500.0),
                                                                   (T0 + 1, -3000.0, 0.0, 1500.0)])]))
    for k, x in enumerate((-2100.0, -1800.0, -1500.0)):
        golden.note_fix("TEST MAP", T0 + 1.5 * k, x, 50.0)
    seen = golden.observe("TEST MAP", -1500.0, 50.0, 1620.0)
    assert seen.ring == 0 and [p["id"] for p in seen.ring_paths] == [3, 5]
    assert seen.ring_paths[0] is seen.best and seen.paths_at_ring == 2
    assert "ring_paths" not in seen.log_text("TEST MAP")


# --- ADR 206 D8: the ring return ---------------------------------------------------------------
#
# Anomaly 017 (2026-12-03 02:44, Crimson Canyon): every rack empty, the follower handed back 750 m
# from ring 5 about 1,850 m above it, and the search circled 80 s without seeing the marker.

_RING_ON = {"ring_return": True}


def _near_ring(ring_m=707.0, ring_off=45.0, best=_BEST, paths=(_BEST,)):
    return GoldenReading(ring=0, ring_m=ring_m, ring_off_deg=ring_off, heading="N", best=best,
                         off_m=500.0, paths_at_ring=len(paths), ring_xz=_RING0, ring_paths=tuple(paths))


def test_d8_with_no_path_it_steers_for_the_ring_and_down_toward_its_height():
    # 707 m from the ring, inside the entry point: no golden path can engage.
    assert GoldenFollower({}).step(_near_ring(), 2500.0, -500.0, 0.0) is None, "off by default"
    step = GoldenFollower(_RING_ON).step(_near_ring(), 2500.0, -500.0, 0.0)
    assert step.state == "return-start" and step.leg == "ring" and step.path_id is None
    assert step.aim == pytest.approx(_RING0) and step.steer.relative_deg == pytest.approx(45.0)
    assert step.steer.error_norm == pytest.approx(0.5)
    # 45 deg off the nose is a hard turn: up only (revised 2026-12-03, below).
    assert step.target_alt == pytest.approx(1500.0) and step.down_ok is False
    text = step.log_text()
    assert text.startswith("state=return-start ring=0 leg=ring aim=3000,0") and "path=#" not in text
    # Nearly on course, the same ring may be followed down to its height.
    on_course = GoldenFollower(_RING_ON).step(_near_ring(), 2500.0, -500.0, 40.0)
    assert abs(on_course.steer.relative_deg) < 10.0 and on_course.down_ok is True


def test_d8_no_nose_down_while_turning_hard_toward_the_ring():
    """2026-12-03 09:29:53, Crimson Canyon Sunrise: a 0.98 s right roll and a down pulse at +54 deg
    and 600 KPH took the aircraft to -42 deg in 1.3 s; it hit the ground 4 s later. At 08:58:04 a
    down pulse began three hard left rolls (-6 to -53 deg)."""
    f = GoldenFollower(_RING_ON)
    hard = f.step(_near_ring(), 2500.0, -500.0, 315.0)          # the ring 90 deg right
    assert abs(hard.steer.error_norm) >= 0.5 and hard.down_ok is False
    assert "talt=1500^" in hard.log_text()


def test_d8_farther_out_it_only_climbs_toward_the_ring_height():
    # 3 km off and not ahead: no path engages; the way down to the ring is not proven free air.
    step = GoldenFollower(_RING_ON).step(_near_ring(3000.0, ring_off=60.0), 0.0, -2000.0, 0.0)
    assert step.state == "return-start" and step.down_ok is False and "talt=1500^" in step.log_text()


def test_d8_a_path_that_comes_on_the_way_takes_over_from_the_ring_return():
    f = GoldenFollower({**_ADR205, **_RING_ON})
    first = f.step(_reading(3900.0, ring_off=60.0, ring_xz=_RING0), 0.0, -2500.0, 30.0)
    assert first.state == "return-start"
    step = f.step(_reading(3800.0, ring_xz=_RING0), 0.0, -2400.0, 30.0)
    assert step.state == "engage" and step.path_id == 3 and f._ring_return is None


def test_d8_it_ends_with_the_run_or_far_from_the_ring():
    f = GoldenFollower(_RING_ON)
    f.step(_near_ring(), 2500.0, -500.0, 0.0)
    end = f.reset()
    assert end.state == "return-end" and end.reason == "the resupply run is over"
    assert f.reset() is None
    f.step(_near_ring(3000.0, ring_off=60.0), 0.0, -2000.0, 0.0)
    gone = f.step(_near_ring(6500.0, ring_off=60.0), -3000.0, -5700.0, 180.0)
    assert gone.state == "return-end" and "m from the ring" in gone.reason


def test_d8_a_ring_with_no_golden_path_and_no_height_is_steered_for_in_plan_only():
    step = GoldenFollower(_RING_ON).step(_near_ring(best=None, paths=()), 2500.0, -500.0, 0.0)
    assert step.state == "return-start" and step.target_alt is None and "talt=" not in step.log_text()


def test_d8_the_rings_own_height_comes_before_its_paths_rearm_points():
    """2026-12-03 04:36, Crucible ring 4: its one path's re-arm point lay at 1,940 m, its re-arms at
    a median 1,164 m; the ring return pulsed up toward 1,940 m from below the ring."""
    import dataclasses
    with_height = dataclasses.replace(_near_ring(), ring_alt=1164.0)
    step = GoldenFollower(_RING_ON).step(with_height, 2500.0, -500.0, 0.0)
    assert step.target_alt == pytest.approx(1164.0), "the paths' 1,500 m is the fallback only"
    # A ring with no golden path at all still has its re-arms' height (Crucible ring 0: 54 re-arms).
    no_path = dataclasses.replace(_near_ring(best=None, paths=()), ring_alt=646.0)
    assert GoldenFollower(_RING_ON).step(no_path, 2500.0, -500.0, 0.0).target_alt == pytest.approx(646.0)


def test_d8_the_ring_height_is_the_median_of_its_paths_rearm_altitudes():
    from wingman.golden_follow import ring_altitude
    paths = [dict(_BEST, pts=np.array([(T0 + k, -3000.0 + 600.0 * k, 0.0, alt) for k in range(14)]))
             for alt in (1500.0, 1700.0, 1900.0)]
    assert ring_altitude(paths) == pytest.approx(1700.0)
    assert ring_altitude([]) is None and ring_altitude([None]) is None


def test_d8_the_tick_hands_the_ring_return_over_as_blind_only_and_clears_it_at_the_end(
        tmp_path, monkeypatch, caplog):
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    handler = BehaviorTreeHandler(None, ctrl, {})
    handler.set_golden_paths(GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)])))
    handler.set_golden_follower(GoldenFollower(_RING_ON))
    ctrl._resupply_run_active = True
    with caplog.at_level(logging.INFO, logger="wingman.tick_handlers"):
        for k, z in enumerate((-1100.0, -800.0, -500.0)):     # north at x=2900, 510 m from ring 0
            handler._observe_golden("TEST MAP", TerrainReading(fix=Fix(T0 + 1.5 * k, 2900.0, z, 0.9, 0.4)),
                                    3200.0, 0.0)
            handler._step_golden_follower()
    *_head, down_ok, blind_only = ctrl._golden_follow_cmd
    assert blind_only is True and down_ok is True          # the ring 11 deg right: not a hard turn
    assert any("GOLDENFOLLOW[follow]: state=return-start ring=0 leg=ring" in r.getMessage()
               for r in caplog.records)
    ctrl._resupply_run_active = False
    handler._observe_golden("TEST MAP", TerrainReading(fix=Fix(T0 + 6.0, 2500.0, -200.0, 0.9, 0.4)),
                            3200.0, 0.0)
    assert ctrl._golden_follow_cmd is None


_CLOSING_LEFT = {"hold": 3.8, "climb": 2.9, "left": 3.2, "right": None, "left+climb": 3.2,
                 "right+climb": None}     # 2026-12-03 08:58:07, Stone Forest: way_out=right


@pytest.mark.parametrize("error,way_out,kept", [
    (-0.6, _CLOSING_LEFT, False),                                  # left closes, right clear
    (+0.6, _CLOSING_LEFT, True),                                   # toward the clear side
    (-0.6, {"left": 4.9, "right": 3.6}, True),                     # left closes later than right
    (-0.6, {"left": 3.0, "right": 3.0}, True),                     # no better side
    (-0.6, None, True),                                            # the path ahead is clear
    (-0.6, {"hold": 2.0}, True),                                   # no side times in the table
])
def test_d8_the_ring_return_does_not_roll_toward_the_side_that_closes_first(error, way_out, kept):
    from wingman.golden_follow import closing_side_guard
    from wingman.map_steer import MapSteer
    cmd = MapSteer("steer", error, error * 90.0, 800.0, "steering")
    out = closing_side_guard(cmd, way_out)
    if kept:
        assert out is cmd
    else:
        assert out.kind == "none" and out.error_norm is None and out.reason == "terrain-left"
        assert out.distance_m == 800.0


def test_d8_a_ring_to_the_left_with_the_left_closing_gets_no_roll():
    """The 08:58:07 case: the ring left of the nose, the map's way out to the right."""
    f = GoldenFollower(_RING_ON)
    # Heading 90 (east) at (2500, -500): ring 0 at (3000, 0) lies 45 deg left.
    step = f.step(_near_ring(), 2500.0, -500.0, 90.0, way_out=_CLOSING_LEFT)
    assert step.state == "return-start" and step.steer.kind == "none"
    assert "(terrain-left)" in step.log_text()
    assert f.step(_near_ring(), 2500.0, -500.0, 90.0).steer.kind == "steer", "clear: it steers"


def test_d8_the_tick_hands_the_maps_way_out_to_the_ring_return(tmp_path, monkeypatch):
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    handler = BehaviorTreeHandler(None, ctrl, {})
    handler.set_golden_paths(GoldenPaths(_golden(tmp_path, [_east_path(3, 0, 0.7)])))
    handler.set_golden_follower(GoldenFollower(_RING_ON))
    ctrl._resupply_run_active = True
    for k, x in enumerate((1900.0, 2200.0, 2500.0)):          # east at z=-500: ring 0 ahead-left
        handler._observe_golden(
            "TEST MAP", TerrainReading(fix=Fix(T0 + 1.5 * k, x, -500.0, 0.9, 0.4), way_out=_CLOSING_LEFT),
            3200.0, 90.0)
        handler._step_golden_follower()
    err, *_rest = ctrl._golden_follow_cmd[2:]
    assert err is None, "the left roll toward the closing side was withheld"


def test_d8_the_ring_return_keeps_its_shipped_reach_while_switched_off():
    """ADR 210 (2026-12-06) switched the ring return off: its arm re-armed less (p 0.032)."""
    import yaml
    from pathlib import Path
    from wingman.config_schema import schema_default
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "wingman" / "config.yaml").read_text())
    f = GoldenFollower(cfg["terrain_service"]["golden_paths"]["follow"])
    assert not f.ring_return and f.ring_return_max_m == 4000.0 and f.ring_return_descend_m == 1500.0
    assert schema_default("terrain_service.golden_paths.follow.ring_return") is False


# --- ADR 206 verdict (2026-12-04): golden paths off, the ring return stays ---------------------
#
# Over 218 rounds from 2026-12-03 04:20 to 12-04 06:06 (D7 and D8), the follow arm re-armed 49
# times in 111 rounds against 79 in 107 (p 0.012, rounds permuted within sessions). In the runs a
# golden path engaged it was 24 against 62 (p < 0.001); in the runs none did, 25 against 17.

def test_the_shipped_config_follows_no_golden_path_and_no_longer_returns_to_the_ring():
    import yaml
    from pathlib import Path
    from wingman.config_schema import schema_default
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "wingman" / "config.yaml").read_text())
    follow = cfg["terrain_service"]["golden_paths"]["follow"]
    f = GoldenFollower(follow)
    assert follow["share"] == 0.5, "the trial still draws: the ring descent (ADR 210) now"
    assert f.follow_paths is False and f.ring_return is False
    assert schema_default("terrain_service.golden_paths.follow.follow_paths") is True


def test_with_paths_off_a_path_on_the_way_is_not_engaged_and_the_ring_return_flies():
    reading = _ring_reading()                                # path #8 on the way, ring 3.9 km off
    with_paths = GoldenFollower({"closest_path": True, **_RING_ON})
    assert with_paths.step(reading, *_P, _HDG_TO_RING).state == "engage"
    no_paths = GoldenFollower({"closest_path": True, "follow_paths": False, **_RING_ON})
    step = no_paths.step(reading, *_P, _HDG_TO_RING)
    assert step.state == "return-start" and step.leg == "ring" and not no_paths.engaged
    assert GoldenFollower({"follow_paths": False}).step(reading, *_P, _HDG_TO_RING) is None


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
    handler.set_golden_follower(GoldenFollower(_ADR205))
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
    seq, _t, err, talt, aim_m, down_ok, blind_only = ctrl._golden_follow_cmd
    assert err is not None and err > 0 and ctrl._golden_follow_fresh() is not None
    # ADR 206 D3: the path's altitude at the entry point, followed up only on the entry leg.
    assert talt == pytest.approx(1500.0) and aim_m > 0 and down_ok is False
    assert blind_only is False, "a golden path flies with the marker on screen too (D8 is the ring's)"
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
    seq, t, *rest = ctrl._golden_follow_cmd
    ctrl._golden_follow_cmd = (seq, t - ctrl._golden_follow_max_age_s - 0.1, *rest)
    assert ctrl._golden_follow_fresh() is None


# --- the pursuit loop: the follower's roll in place of the marker's -----------------------

def _pursuit_with_marker_right(monkeypatch, caplog, follow_err, *, blind_only=False,
                               marker_seen=True):
    caplog.set_level("DEBUG", logger="wingman.controller")
    marker = ResupplyMarker(1400, 600, 40, 40, 300, 0)      # right of centre: the run rolls right
    monkeypatch.setattr(controller_module, "find_resupply_marker",
                        lambda _frame, **_kw: marker if marker_seen else None)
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
                ctrl.set_golden_follow(follow_err, blind_only=blind_only)
    feeder = threading.Thread(target=feed, daemon=True)
    if follow_err is not None:
        ctrl.set_golden_follow(follow_err, blind_only=blind_only)   # a fix already in hand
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


def test_d8_the_ring_return_has_the_roll_while_no_marker_is_on_screen(monkeypatch, caplog):
    """Anomaly 017: every rack empty and the marker below the view; the ring return turns for
    the ring instead of the search circling."""
    keys = _pursuit_with_marker_right(monkeypatch, caplog, follow_err=-0.8, blind_only=True,
                                      marker_seen=False)
    assert ("key_press", ROLL_LEFT_KEY) in keys, "the ring return's left turn"
    assert "the ring return has the roll (ADR 206 D8)" in caplog.text
    assert "the golden-path follower has the roll" not in caplog.text


def test_d8_a_marker_on_screen_has_the_roll_not_the_ring_return(monkeypatch, caplog):
    keys = _pursuit_with_marker_right(monkeypatch, caplog, follow_err=-0.8, blind_only=True)
    assert ("key_press", ROLL_RIGHT_KEY) in keys, "the marker to the right is steered at"
    assert ("key_press", ROLL_LEFT_KEY) not in keys
    assert "the ring return has the roll" not in caplog.text


def _pursuit_seeking_unseen(monkeypatch, caplog, *, unseen, target_visible=False):
    """A run with missiles left (4 then 2): the marker in view starts the run, then is lost two
    scans later; the follower commands a hard left the whole time."""
    caplog.set_level("DEBUG", logger="wingman.controller")
    marker = ResupplyMarker(1400, 600, 40, 40, 300, 0)
    analyzer = _AnalyzerStub(ammo=4)
    after_drop = []

    def scan(_frame, **_kw):                 # in view until two scans after the drop, then lost
        if analyzer.ammo == 2:
            after_drop.append(1)
        return marker if len(after_drop) <= 2 else None
    monkeypatch.setattr(controller_module, "find_resupply_marker", scan)
    monkeypatch.setattr(controller_module.cv2, "imwrite", lambda path, frame: True)
    ctrl = _make_ctrl(monkeypatch, analyzer=analyzer, capture=_FrameCapture(),
                      pursuit_enabled=True, pursuit_max_duration_s=5.0,
                      empty_confirm_reads=1, resupply_priority_actuate=True)
    ctrl.set_target_tracker(_TrackerStub(visible=target_visible))
    ctrl.configure_golden_follow({"share": 1.0, "roll_without_marker": unseen})
    stop = threading.Event()

    def feed():
        while not stop.wait(0.2):
            ctrl.set_golden_follow(-0.8)
    feeder = threading.Thread(target=feed, daemon=True)
    ctrl.set_golden_follow(-0.8)
    feeder.start()
    ctrl.pursue_and_engage(weapon_already_switched=True)
    try:
        time.sleep(0.4)
        analyzer.ammo = 2                         # two spent: the run may start
        time.sleep(3.0)
    finally:
        stop.set()
        ctrl._eject_stop.set()
        _wait_for_pursuit_to_settle(ctrl)
        feeder.join(timeout=2.0)
    return caplog.text


def _after_the_marker_is_lost(text):
    """The log from the first tick the run seeks with no marker in view."""
    started = text.index("urgency overtook pursuit")
    return text[text.index("marker=- weight", started):]


def test_the_follower_has_the_roll_while_the_run_seeks_with_nothing_on_screen(monkeypatch, caplog):
    """ADR 206 D4. 2026-11-30 to 12-01: in 8 follow stretches the follower never had the roll; on
    66 of their ticks nothing was on screen and the run was seeking (`marker=- seeking=True`)."""
    text = _pursuit_seeking_unseen(monkeypatch, caplog, unseen=True)
    lost = _after_the_marker_is_lost(text)
    assert "follower has the roll" in text and "let go of the roll" not in lost
    assert "roll_left - pressing" in lost


def test_without_the_switch_the_follower_lets_go_when_the_marker_is_lost(monkeypatch, caplog):
    """As before D4: the roll only with the marker in view (or the racks empty)."""
    text = _pursuit_seeking_unseen(monkeypatch, caplog, unseen=False)
    lost = _after_the_marker_is_lost(text)
    assert "has the roll" in text[:len(text) - len(lost)]          # with the marker in view
    assert "has the roll" not in lost and "roll_left - pressing" not in lost


def test_a_target_in_view_keeps_the_chase_not_the_follower(monkeypatch, caplog):
    """ADR 181: with a target in view and no marker, the chase holds the roll."""
    lost = _after_the_marker_is_lost(
        _pursuit_seeking_unseen(monkeypatch, caplog, unseen=True, target_visible=True))
    tail = lost[lost.index("let go of the roll"):] if "let go of the roll" in lost else lost
    assert "has the roll" not in tail


# --- ADR 206: only on the way, hand back at the path's re-arm point, follow its altitude ------

def _reading206(ring_xz=_RING0, best=_BEST):
    """Ring 0 ahead and 3.2 km off, the shadow's heading NE: engageable by ADR 205's rule."""
    return _reading(3162.0, heading="NE", ring_off=15.0, ring_xz=ring_xz, best=best)


def test_the_detour_is_the_extra_way_via_the_entry_point_and_along_the_path():
    from wingman.golden_follow import detour_m
    # From (0, -2500): 2,915 m to the entry point, 1,500 m along the path, against 3,905 m direct.
    assert detour_m(_PTS, 7, 10, (1500.0, 0.0), 0.0, -2500.0) == pytest.approx(510.4, abs=0.5)
    # From behind the entry point on the path's own line it costs nothing.
    assert detour_m(_PTS, 7, 10, (1500.0, 0.0), 0.0, 0.0) == pytest.approx(0.0, abs=1e-6)


def test_it_engages_only_a_path_nearly_on_the_way():
    """ADR 205's follower engaged at a median 1,166 m of detour (replayed over the trial's logs) and
    the follow rounds re-armed less; ADR 206 engages at most max_detour_m (500 m) out of the way."""
    assert GoldenFollower().step(_reading(3900.0), 0.0, -2500.0, 0.0) is None        # 510 m
    assert GoldenFollower({"max_detour_m": 600.0}).step(_reading(3900.0), 0.0, -2500.0, 0.0).state == "engage"
    step = GoldenFollower().step(_reading206(), 0.0, -1000.0, 56.0)                   # 140 m
    assert step.state == "engage" and step.detour == pytest.approx(140.5, abs=0.5)
    assert "detour=140 " in step.log_text() and step.steer.reason == "on-course"


def test_it_hands_back_at_the_paths_own_rearm_point_short_of_the_ring_site():
    """The path re-arms at x=3000 and the ring site's centre is 1.2 km further on, as on Icebound
    Snow at 01:37 on 2026-11-30: ADR 205 never came within 800 m of the site, aimed at the re-arm
    point once past it, and turned back for 6 s. ADR 206 lets go 300 m before the point."""
    ring_far = (4200.0, 0.0)
    f, old = GoldenFollower(), GoldenFollower(_ADR205)
    for x, z, hdg in ((0.0, -1000.0, 56.0), (1400.0, -50.0, 90.0), (2200.0, 30.0, 90.0)):
        assert f.step(_reading206(ring_far), x, z, hdg).state in ("engage", "follow")
        old.step(_reading206(ring_far), x, z, hdg)
    step = f.step(_reading206(ring_far), 2800.0, 30.0, 90.0)
    assert step.state == "release" and "200 m from the path's re-arm point" in step.reason
    old.step(_reading206(ring_far), 2800.0, 30.0, 90.0)
    past = old.step(_reading206(ring_far), 3200.0, 30.0, 90.0)
    assert past.state == "follow" and abs(past.steer.relative_deg) > 150      # ADR 205: the turn back


def test_once_the_aim_falls_behind_it_lets_go():
    """Replayed over the trial's logs, 4 runs drifted 400 to 1,100 m off the path after the capture
    and the path leg aimed behind them."""
    f = GoldenFollower()
    assert f.step(_reading206(), 0.0, -1000.0, 56.0).state == "engage"
    assert f.step(_reading206(), 1400.0, -50.0, 90.0).leg == "path"
    assert f.step(_reading206(), 1700.0, 300.0, 45.0).state == "follow"
    step = f.step(_reading206(), 2000.0, 600.0, 30.0)                     # the aim 105 deg right
    assert step.state == "release" and "no longer on the way" in step.reason and not f.engaged


def test_it_hands_the_paths_altitude_at_the_aim_and_follows_it_down_only_on_the_path_leg():
    falling = np.array([(T0 + k, -3000.0 + 600.0 * k, 0.0, 2000.0 - 50.0 * k) for k in range(14)])
    best = dict(_BEST, pts=falling)
    f = GoldenFollower()
    step = f.step(_reading206(best=best), 0.0, -1000.0, 56.0)
    assert step.leg == "entry" and step.target_alt == pytest.approx(1625.0) and not step.down_ok
    assert "talt=1625^ " in step.log_text()
    step = f.step(_reading206(best=best), 1400.0, -50.0, 90.0)
    assert step.leg == "path" and step.aim == pytest.approx((2000.0, 0.0))
    assert step.target_alt == pytest.approx(2000.0 - 50.0 * 25.0 / 3.0) and step.down_ok


def _alt_law(**kw):
    from wingman.golden_follow import PathAltitude
    cfg = dict(tolerance_deg=5.0, max_up_deg=20.0, max_down_deg=15.0, min_gap_s=3.0, floor_m=50.0)
    cfg.update(kw)
    return PathAltitude(**cfg)


def test_the_altitude_law_pulses_once_per_sample_toward_the_paths_altitude():
    law = _alt_law()
    # 500 m above the path 1 km ahead wants -27 deg, clamped to -15: level flight is too high.
    assert law.update(0.0, 2000.0, 0.0, 1.0, 1500.0, 1000.0, True) == ("down", -15.0)
    assert law.update(0.5, 2000.0, 0.0, 1.0, 1500.0, 1000.0, True)[0] == "hold"     # same sample
    assert law.update(2.0, 2000.0, 0.0, 2.0, 1500.0, 1000.0, True)[0] == "hold"     # within 3 s
    assert law.update(3.5, 1950.0, -12.0, 3.0, 1500.0, 1000.0, True)[0] == "hold"   # on the angle
    assert law.update(7.0, 1900.0, -25.0, 4.0, 1500.0, 1000.0, True)[0] == "up"     # too steep
    # Below the path: up, on either leg.
    assert _alt_law().update(0.0, 1000.0, 0.0, 1.0, 1500.0, 1000.0, False)[0] == "up"


def test_on_the_entry_leg_above_the_path_the_run_keeps_its_own_pitch():
    action, want = _alt_law().update(0.0, 2000.0, 0.0, 1.0, 1500.0, 1000.0, False)
    assert action is None and want == -15.0


def test_on_the_entry_leg_below_the_path_it_keeps_the_pitch_between_its_pulses():
    """2026-11-30 12:02:51 to 12:02:58: between three up pulses the marker seek, given the pitch
    back, pressed the nose down 7 times (holds up to 4.9 s), and the jet fell from 1,657 to
    1,124 m under a path at 1,800 m. Below the path the law holds between pulses."""
    law = _alt_law()
    assert law.update(0.0, 1657.0, -14.0, 1.0, 1800.0, 1846.0, False)[0] == "up"
    assert law.update(1.0, 1600.0, -14.0, 1.0, 1800.0, 1700.0, False)[0] == "hold"   # same sample
    assert law.update(2.0, 1550.0, -12.0, 2.0, 1800.0, 1600.0, False)[0] == "hold"   # within 3 s
    assert law.update(9.0, 1790.0, 0.0, 5.0, 1800.0, 1000.0, False)[0] == "hold"     # on the angle
    assert law.update(9.0, 1790.0, None, 5.0, 1800.0, 1000.0, False)[0] == "hold"    # no angle yet
    # At the path's altitude the run's own pitch flies again.
    assert law.update(12.0, 1810.0, 0.0, 6.0, 1800.0, 1000.0, False)[0] is None


def test_the_altitude_law_never_dives_toward_a_path_or_from_a_reading_near_zero():
    """The HUD drops the minus sign below 0 m: a river path at -200 m reads as 200 m above it."""
    assert _alt_law().update(0.0, 400.0, 0.0, 1.0, 30.0, 1000.0, True)[0] is None
    assert _alt_law().update(0.0, 40.0, 0.0, 1.0, 20.0, 1000.0, True)[0] is None
    assert _alt_law().update(0.0, None, 0.0, 1.0, 1500.0, 1000.0, True) == (None, None)


def _telemetry_analyzer(alt, rate, speed=700.0):
    from wingman.telemetry import TelemetrySignal, TelemetrySnapshot

    class _Flying(_AnalyzerStub):
        def __init__(self):
            super().__init__(ammo=0)

        def get_telemetry(self):
            now = time.time()
            return TelemetrySnapshot(
                speed=TelemetrySignal(value=speed, stable_value=speed, ts=now, rate=0.0),
                altitude=TelemetrySignal(value=alt, stable_value=alt, ts=now, rate=rate),
                taken_at_s=now, stale_after_s=6.0)
    return _Flying()


def test_the_controller_turns_a_dive_guard_down_into_hold(monkeypatch, caplog):
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    ctrl._analyzer = _telemetry_analyzer(2000.0, 0.0)
    ctrl.set_golden_follow(0.0, target_alt=1500.0, aim_m=1000.0, down_ok=True)
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        assert ctrl._golden_follow_pitch(ctrl._golden_follow_cmd, guard="low") == "hold"
    assert "withheld by the dive guard" in caplog.text
    ctrl.clear_golden_follow()
    ctrl.set_golden_follow(0.0, target_alt=1500.0, aim_m=1000.0, down_ok=True)
    assert ctrl._golden_follow_pitch(ctrl._golden_follow_cmd, guard=None) == "down"
    assert ctrl._golden_follow_pitch((1, 0.0, 0.0), guard=None) is None       # no altitude: no say


@pytest.mark.parametrize("down_ok", [True, False], ids=["path_leg", "entry_leg"])
def test_on_the_follow_arm_the_paths_altitude_has_the_pitch_not_the_marker(monkeypatch, caplog, down_ok):
    """The marker below the centre would pitch the run down; the path 600 m above pulls up, on
    either leg (the entry leg: 2026-11-30 12:02, the marker dived the jet between up pulses)."""
    from wingman.controller import NOSE_DOWN_KEY, NOSE_UP_KEY
    caplog.set_level("DEBUG", logger="wingman.controller")
    marker = ResupplyMarker(960, 1000, 40, 40, 300, 0)
    monkeypatch.setattr(controller_module, "find_resupply_marker", lambda _frame, **_kw: marker)
    monkeypatch.setattr(controller_module.cv2, "imwrite", lambda path, frame: True)
    ctrl = _make_ctrl(monkeypatch, analyzer=_telemetry_analyzer(1500.0, 0.0), capture=_FrameCapture(),
                      pursuit_enabled=True, pursuit_max_duration_s=5.0,
                      empty_confirm_reads=1, resupply_priority_actuate=True)
    ctrl.set_target_tracker(_TrackerStub(visible=False))
    ctrl.configure_golden_follow({"share": 1.0})
    stop = threading.Event()

    def feed():
        while not stop.wait(0.3):
            ctrl.set_golden_follow(None, target_alt=2100.0, aim_m=1000.0, down_ok=down_ok)
    ctrl.set_golden_follow(None, target_alt=2100.0, aim_m=1000.0, down_ok=down_ok)
    feeder = threading.Thread(target=feed, daemon=True)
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
    took = caplog.text.index("follower has the roll (ADR 205)")
    assert ("key_press", NOSE_UP_KEY) in keys and "altitude up pulse" in caplog.text[took:]
    after = caplog.text[took:]
    assert "nose_down" not in after.lower().replace("nose_down_key", ""), "the marker below is not followed"
    assert ("key_press", NOSE_DOWN_KEY) not in keys[[k for k in keys].index(("key_press", NOSE_UP_KEY)):]
