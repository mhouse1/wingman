"""ADR 266: the aircraft turns back from the arena's edge whatever it is flying at, and flies
toward the centre of the map with nothing to fly at (operator, 2026-12-25)."""

import logging
import math
import time
import types

import pytest
import yaml

from test_pursuit_mode import (
    _BlankCapture, _FrameCapture, _MISS, _SEEN, _TelemetryAnalyzer, _keys, _make_ctrl,
    _ScriptedTracker, _wait_for_pursuit_to_settle,
)
from wingman.arena import FORGET_S, ArenaGuide, CentreSteer, EdgeTurn, seconds_to_edge
from wingman.behavior_tree import (
    TACTIC_BOUNDARY_TURN, AnalyzerSnapshot, build_tree, make_boundary_condition,
    make_snapshot_writer, selected_tactic,
)
from wingman.blind_search import BlindSearch
from wingman.config_schema import validate_config
from wingman.keybindings import NOSE_UP_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY
from wingman.state import GameState

R = 9000.0


class _Monitor:
    """ADR 240's monitor, at a place the test sets."""

    map_name = "TEST"

    def __init__(self, x=0.0, z=0.0, heading=0.0, speed=250.0):
        self.x, self.z, self.heading, self.speed = x, z, heading, speed
        self.t, self.fix_age, self.known = 100.0, 0.0, True

    def current(self):
        if not self.known:
            return None
        return types.SimpleNamespace(t=self.t, x=self.x, z=self.z, fix_age_s=self.fix_age,
                                     heading_deg=self.heading, ground_speed_mps=self.speed)


def _guide(monitor, **settings):
    guide = ArenaGuide(True, **settings)
    guide.follow(monitor, {"TEST": {"arena_radius_m": R}, "OTHER": {"minimap": "x"}})
    return guide


def _edge(monitor, **settings):
    clock = types.SimpleNamespace(t=1000.0)
    turn = EdgeTurn(_guide(monitor, **settings), clock=lambda: clock.t)
    return turn, clock


# --- where the aircraft is ---------------------------------------------------------------

@pytest.mark.parametrize("x,z,heading,seconds", [
    (0, 0, 0, R / 250), (0, 8000, 0, 4.0), (0, 8000, 180, 17000 / 250), (8000, 0, 90, 4.0),
    (0, 9500, 180, 0.0)])
def test_seconds_to_the_edge(x, z, heading, seconds):
    assert seconds_to_edge(x, z, heading, 250.0, R) == pytest.approx(seconds)


def test_the_centre_is_to_the_right_of_an_aircraft_that_must_turn_right():
    # North of the centre, flying west: the centre (south) is on the left hand.
    view = _guide(_Monitor(z=5000, heading=270)).look()
    assert view.off_deg == pytest.approx(-90)
    assert _guide(_Monitor(z=5000, heading=90)).look().off_deg == pytest.approx(90)


def test_nothing_is_known_without_a_position_a_radius_or_the_setting():
    monitor = _Monitor()
    monitor.known = False
    assert _guide(monitor).look() is None
    monitor = _Monitor()
    monitor.map_name = "OTHER"
    assert _guide(monitor).look() is None
    off = ArenaGuide(False)
    off.follow(_Monitor(), {"TEST": {"arena_radius_m": R}})
    assert off.look() is None
    assert EdgeTurn(off).verdict() is None and CentreSteer(off).turn() is None


def test_a_crossing_takes_two_fixes_outside(caplog):
    monitor = _Monitor(z=R + 200)
    guide = _guide(monitor)
    with caplog.at_level(logging.INFO, logger="wingman.arena"):
        guide.look()
        monitor.t, monitor.fix_age = 101.0, 1.0            # the same fix, carried on
        guide.look()
        assert guide.crossings == 0
        monitor.t, monitor.fix_age = 101.5, 0.0
        guide.look()
        guide.look()
        monitor.t, monitor.z = 104.0, R - 100
        guide.look()
    assert guide.crossings == 1
    assert "crossed the edge, 200 m outside" in caplog.text and "back inside" in caplog.text


# --- the turn back from the edge -----------------------------------------------------------

def test_it_turns_only_when_the_track_leaves_soon():
    turn, _ = _edge(_Monitor(z=7000, heading=0))              # 8 s away
    assert turn.verdict() is False
    turn, _ = _edge(_Monitor(z=7600, heading=0))              # 5.6 s
    assert turn.verdict() is True and turn.banking in ("left", "right")
    turn, _ = _edge(_Monitor(z=8900, heading=180))            # at the edge, flying in
    assert turn.verdict() is False


def test_a_position_lost_in_the_turn_keeps_it_going_until_the_cap(caplog):
    monitor = _Monitor(z=8000, heading=90 - 30)
    turn, clock = _edge(monitor)
    assert turn.verdict() is True
    side = turn.banking
    monitor.known = False
    for _ in range(6):
        clock.t += 3.0
        assert turn.verdict() is True and turn.banking == side
    clock.t += 3.0
    assert turn.verdict() is False
    monitor.known = True
    clock.t += 1.0
    assert turn.verdict() is False, "it rests before it tries again"


def test_a_turn_from_the_last_life_is_forgotten():
    monitor = _Monitor(z=8000)
    turn, clock = _edge(monitor)
    assert turn.verdict() is True
    monitor.z, monitor.heading = 2000, 0
    clock.t += FORGET_S + 1
    assert turn.verdict() is False and turn.banking is None


def _fly(monitor, decide, seconds, rate=28.0, lag=2.0, step=0.2, clock=None):
    """Fly the aircraft by `decide()` with the turn measured in the chase: `rate` deg/s, reached
    `lag` s after the key goes down. Returns the furthest it got from the centre."""
    turn_rate, furthest = 0.0, 0.0
    for _ in range(int(seconds / step)):
        want = {"left": -rate, "right": rate}.get(decide(), 0.0)
        turn_rate += max(-rate * step / lag, min(rate * step / lag, want - turn_rate))
        monitor.heading = (monitor.heading + turn_rate * step) % 360
        monitor.x += monitor.speed * step * math.sin(math.radians(monitor.heading))
        monitor.z += monitor.speed * step * math.cos(math.radians(monitor.heading))
        monitor.t += step
        if clock is not None:
            clock.t += step
        furthest = max(furthest, math.hypot(monitor.x, monitor.z))
    return furthest


@pytest.mark.parametrize("heading", [0, 20, 60, 179, 300, 340])
@pytest.mark.parametrize("speed,rate", [(180, 27), (250, 28), (320, 21)])
def test_flown_straight_out_it_never_crosses(heading, speed, rate):
    monitor = _Monitor(z=3000, heading=heading, speed=speed)
    turn, clock = _edge(monitor)
    furthest = _fly(monitor, lambda: turn.banking if turn.verdict() else None, 180, rate=rate,
                    clock=clock)
    assert furthest < R
    assert turn._guide.crossings == 0


# --- toward the centre ------------------------------------------------------------------------

def test_with_nothing_to_fly_at_it_comes_to_the_centre():
    monitor = _Monitor(z=7000, heading=10)
    steer = CentreSteer(_guide(monitor))
    _fly(monitor, steer.turn, 25)
    assert math.hypot(monitor.x, monitor.z) < 4500
    furthest = _fly(monitor, steer.turn, 180)
    assert furthest < 5500, "and it stays round it"


def test_near_the_centre_the_search_is_left_alone():
    assert CentreSteer(_guide(_Monitor(z=2500, heading=0))).turn() is None
    assert CentreSteer(_guide(_Monitor(z=5000, heading=190))).turn() == "level"
    assert CentreSteer(_guide(_Monitor(z=5000, heading=90))).turn() == "right"


def _blind(monitor, alt=4000.0, alt_m=7000):
    snap = types.SimpleNamespace(altitude=types.SimpleNamespace(stable_value=alt))
    return BlindSearch({"search_climb_alt_m": alt_m}, CentreSteer(_guide(monitor)),
                       lambda: snap, lambda _err: 2.0)


def test_the_blind_search_turns_first_and_climbs_on_course():
    go = {"descending": False, "may_climb": True}
    out = _blind(_Monitor(z=5000, heading=90)).step(None, None, **go)
    assert out.roll == "right" and not out.climb
    out = _blind(_Monitor(z=5000, heading=180)).step(None, None, **go)
    assert out.roll is None and out.climb
    # At its altitude: still toward the centre, wings level, not the roll search.
    out = _blind(_Monitor(z=5000, heading=180), alt=7200).step(None, None, **go)
    assert out.roll is None and not out.climb
    out = _blind(_Monitor(z=1000, heading=0), alt=7200).step(None, None, **go)
    assert out.roll == "search"


def test_the_blind_search_waits_after_a_lock_and_leaves_a_point_run_alone():
    away = _Monitor(z=5000, heading=0)
    go = {"descending": False, "may_climb": True}
    assert _blind(away).step(time.time(), 0.1, **go).roll == "search", "roll_on_miss is neutral"
    out = _blind(away).step(None, None, descending=True, may_climb=True, may_turn=False)
    assert out.roll is None and out.why == "descent"


# --- in the chase ---------------------------------------------------------------------------------

def _chase(monkeypatch, monitor, script, capture=None, seconds=0.7):
    ctrl = _make_ctrl(monkeypatch, analyzer=_TelemetryAnalyzer(alt=4000.0),
                      capture=capture or _BlankCapture(), pursuit_enabled=True,
                      pursuit_max_duration_s=0.0, sustained_hold_enabled=True,
                      search_climb_alt_m=7000)
    ctrl.arena.enabled = True
    ctrl.arena.follow(monitor, {"TEST": {"arena_radius_m": R}})
    ctrl.set_target_tracker(_ScriptedTracker(script))
    monkeypatch.setattr(ctrl, "_telemetry_path_angle_deg", lambda: 0.0)
    ctrl.pursue_and_engage(defer_switch_until_empty=True)
    time.sleep(seconds)
    ctrl.stop_eject_sequence("respawn_detected")
    _wait_for_pursuit_to_settle(ctrl)
    return _keys(ctrl)


def test_the_chase_leaves_its_target_to_turn_back_from_the_edge(monkeypatch):
    """11 of the 48 crossings had a target. _SEEN is on the right; the centre is on the left."""
    keys = _chase(monkeypatch, _Monitor(z=8200, heading=300), [_SEEN], _FrameCapture())
    assert ("key_press", ROLL_LEFT_KEY) in keys
    assert ("key_press", ROLL_RIGHT_KEY) not in keys
    assert ("key_press", NOSE_UP_KEY) not in keys, "the bank alone"
    assert keys[-1][0] != "key_press" and ("key_release", ROLL_LEFT_KEY) in keys


def test_the_chase_steers_at_its_target_away_from_the_edge(monkeypatch):
    keys = _chase(monkeypatch, _Monitor(z=5000, heading=300), [_SEEN], _FrameCapture())
    assert ("key_press", ROLL_RIGHT_KEY) in keys


def test_the_blind_chase_banks_toward_the_centre(monkeypatch):
    """31 of the 44 crossings: the search climb flew straight on, whatever the heading."""
    keys = _chase(monkeypatch, _Monitor(z=5000, heading=60), [_MISS])
    assert ("key_press", ROLL_RIGHT_KEY) in keys
    assert ("key_press", NOSE_UP_KEY) not in keys


def test_the_blind_chase_climbs_on_course_for_the_centre(monkeypatch):
    keys = _chase(monkeypatch, _Monitor(z=5000, heading=180), [_MISS])
    assert ("key_press", NOSE_UP_KEY) in keys
    assert ("key_press", ROLL_LEFT_KEY) not in keys and ("key_press", ROLL_RIGHT_KEY) not in keys


def test_the_ground_and_a_missile_come_before_the_edge(monkeypatch):
    ctrl = _make_ctrl(monkeypatch)
    monkeypatch.setattr(ctrl._edge_turn, "verdict", lambda: True)
    assert ctrl._chase_yields_to() == "arena edge turn"
    ctrl._missile_evading.set()
    assert ctrl._chase_yields_to() == "missile evade"
    monkeypatch.setattr(ctrl, "pursuit_recovery_active", lambda: True)
    assert ctrl._chase_yields_to() == "dive recovery"


# --- in the tree ------------------------------------------------------------------------------------

def _snap(**kw):
    base = dict(health=90, missiles=4, flares=8, ring_short=0, ring_mid=0, ring_long=0,
                enemy_absent_seconds=0.0, altitude=5000.0, is_respawning=False,
                incoming_detected=False, mission_running=True, game_state=GameState.GAME_BATTLE)
    return AnalyzerSnapshot(**{**base, **kw})


def test_the_position_outranks_the_arc_both_ways():
    verdict = [None]
    cond = make_boundary_condition(0.5, edge_fn=lambda: verdict[0])
    arc = _snap(boundary_dist=0.1, boundary_forward=0.1)
    assert cond(arc) is True, "position unknown: the arc decides, as before"
    verdict[0] = False
    assert cond(arc) is False and cond.clear_by_position
    verdict[0] = True
    assert cond(_snap()) is True
    assert cond(_snap(mission_running=False)) is False
    assert cond(_snap(is_respawning=True)) is False


def test_a_turn_the_position_calls_done_is_not_held_on():
    verdict, clock = [True], types.SimpleNamespace(t=50.0)
    tree = build_tree({"boundary": {"turn_frac": 0.5, "hold_s": 3.0}}, clock=lambda: clock.t,
                      boundary_edge_fn=lambda: verdict[0])
    make_snapshot_writer().set("snapshot", _snap())
    tree.tick()
    assert selected_tactic(tree) == TACTIC_BOUNDARY_TURN
    verdict[0] = False
    clock.t += 1.5
    tree.tick()
    assert selected_tactic(tree) != TACTIC_BOUNDARY_TURN


@pytest.mark.parametrize("from_fix", [True, False])
def test_the_trees_turn_is_the_bank_alone_and_the_spawn_guard_does_not_hold_it(
        monkeypatch, from_fix):
    ctrl = _make_ctrl(monkeypatch, analyzer=_TelemetryAnalyzer(alt=4000.0))
    pressed = []
    monkeypatch.setattr(ctrl, "_climb_key", lambda key, press, action="": pressed.append(key)
                        if press else None)
    if from_fix:
        ctrl.arm_turn_guard(10.0)
    ctrl.boundary_turn_mode(lateral=1.0, from_fix=from_fix)
    time.sleep(0.1)
    ctrl.stop_boundary_turn()
    ctrl._boundary_turn_thread.join(timeout=5.0)
    assert ROLL_LEFT_KEY in pressed
    assert (NOSE_UP_KEY in pressed) is not from_fix


# --- at the spawn --------------------------------------------------------------------------------------

def test_an_ordinary_climb_waits_for_the_spawn_guard_and_an_emergency_does_not(monkeypatch):
    """286 of 4,825 respawns: the tree's climb started on the tick the guard ended."""
    ctrl = _make_ctrl(monkeypatch, analyzer=_TelemetryAnalyzer(alt=900.0))
    flown = []
    monkeypatch.setattr(ctrl, "_run_climb_hold", lambda *a, **k: flown.append(k["emergency"]))
    ctrl._spawn_guarding.set()
    ctrl.climb_mode(target_alt=3000)
    assert not ctrl.is_climbing() and flown == []
    ctrl.climb_mode(target_alt=3000, emergency=True)
    ctrl._climb_thread.join(timeout=2.0)
    assert flown == [True]


# --- the shipped config -----------------------------------------------------------------------------------

def test_every_map_has_its_edge_and_the_guide_is_on():
    with open("wingman/config.yaml") as fh:
        cfg = yaml.safe_load(fh)
    validate_config(cfg)
    maps = cfg["terrain_service"]["maps"]
    assert all(6500 <= m["arena_radius_m"] <= 10500 for m in maps.values())
    assert cfg["pursuit_mode"]["arena"]["enabled"] and cfg["flight_state"]["enabled"]
    assert ArenaGuide.from_config(cfg["pursuit_mode"]["arena"]).edge_turn_s == 7.0
