"""ADR 148: a dive recovery must be able to fly a pursuit.

Measured 2026-09-25 (the operator's session, two lives): both chases ended by flying
into the ground. The tree's emergency selected Climb at 29 s to ground and again every
1.5 s to the impact, and every hold ended `climb complete (state_exit, 0.3s)`: the hold
releases on any game state other than GAME_BATTLE (the SAF-001 backstop) and a pursuit
lives in GAME_BATTLE_EJECT. The recovery was a 0.3 s nudge in every 1.5 s, and the chase
kept writing pitch and roll on top of it.

What is pinned here, with a REAL Controller, a real hold thread and the real GameState:
- a hard-emergency hold keeps flying while a pursuit runs in GAME_BATTLE_EJECT,
- every other release path still works (no pursuit, a soft hold, any other state, the
  operator's takeover, the cap, `recovery_max_s: 0`),
- the chase writes neither axis while the recovery flies, and steers again after it.
"""

import logging
import random
import threading
import time

import pytest

import wingman.controller as controller_module
from wingman.analyzer import GameState
from wingman.controller import (
    AFTERBURNER_KEY, AIRBRAKE_KEY, Controller, FIRE_ACTIVE_WEAPON, NOSE_DOWN_KEY, NOSE_UP_KEY,
    ROLL_LEFT_KEY, ROLL_RIGHT_KEY,
)
from wingman.controller_config import ControllerConfig
from wingman.telemetry import TelemetrySignal
from tests.perception_fake import PerceptionFake

_STEER_KEYS = {NOSE_UP_KEY, NOSE_DOWN_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY}


def _Alt(value):
    """The real TelemetrySignal, level flight: the dive guard reads `rate` too."""
    return TelemetrySignal(value=int(value), ts=time.time(), stable_value=value, rate=0.0)


class _Snapshot:
    """Real shape of what the hold reads: a fresh altitude every call, an optional angle."""

    def __init__(self, altitude, angle=None):
        self.altitude = _Alt(altitude)
        self._angle = angle
        # TelemetrySnapshot.taken_at_s: hud_altitude_age_s (ADR 200) reads it.
        self.taken_at_s = time.time()

    def altitude_fresh(self):
        return True

    def pitch_angle_deg(self):
        return self._angle


class _Analyzer(PerceptionFake):
    def __init__(self, state=GameState.GAME_BATTLE_EJECT, altitude=3200.0, angle=None):
        self.game_state = state
        self._altitude = altitude
        self.angle = angle
        self.ammo = 2

    def get_telemetry(self):
        return _Snapshot(self._altitude, self.angle)

    def get_afterburner_fuel_pct(self):
        return 80

    def get_ammo_missiles(self):
        return self.ammo

    def get_ammo_flares(self):
        return 4

    def get_health(self):
        return 100

    def mark_health_dead_synthetic(self):
        pass


class _Capture:
    def grab_from_thread(self):
        return object()


class _Tracker:
    """A target right of centre and above it: the chase wants roll right and nose up."""

    def update(self, frame):
        return {"visible": True, "error_norm": 0.5, "error_norm_y": -0.3, "mode": "TRACKING"}


_CLIMB = {"enabled": True, "enter_below_alt": 500, "exit_above_alt": 1000,
          "confirm_reads": 2, "max_climb_s": 5.0}


def _ctrl(monkeypatch, analyzer, recovery_max_s=30.0, **pursuit_extra):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    return Controller(
        (0, 0, 1920, 1200),
        analyzer=analyzer,
        exit_event=threading.Event(),
        capture=_Capture(),
        config=ControllerConfig(
            simulate_os_input=True,
            disable_hotkeys=True,
            climb=_CLIMB,
            tracking={"sustained_hold_enabled": True},
            pursuit_mode={"enabled": True, "pursuit_max_duration_s": 0.0,
                          "pursuit_padlock_verify": False, "ammo_zero_grace_s": 0.0,
                          "search_resume_delay_s": 0.0, "search_resume_centre_delay_s": 0.0,
                          "empty_confirm_reads": 3, "recovery_max_s": recovery_max_s,
                          **pursuit_extra},
        ),
    )


def _keys(ctrl):
    with ctrl._action_intents_lock:
        return [(i["action_type"], i["key"]) for i in ctrl._action_intents]


def _wait(pred, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _stop(ctrl):
    ctrl._climb_stop.set()
    ctrl._pursuing.clear()
    _wait(lambda: not ctrl.is_climbing())


# --- the hold -------------------------------------------------------------------

def test_a_hard_emergency_hold_keeps_flying_through_a_pursuit(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active), "the hold never entered recovery mode"
        time.sleep(0.8)   # three polls past the 0.25 s at which it used to release
        assert ctrl.is_climbing(), "released after 0.25 s in GAME_BATTLE_EJECT, as it did before"
    finally:
        _stop(ctrl)


def test_the_same_hold_releases_when_no_pursuit_is_running(monkeypatch, caplog):
    """eject_and_dive is a deliberate dive to die: it has no pursuit, so the backstop stands."""
    ctrl = _ctrl(monkeypatch, _Analyzer())
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
        assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0)
    assert any("state_exit" in r.getMessage() for r in caplog.records)
    assert not ctrl.pursuit_recovery_active()


def test_a_soft_hold_still_releases_inside_a_pursuit(monkeypatch, caplog):
    """The altitude floor's climb is not a hard emergency: in a chase it stays a nudge."""
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=False)
        assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0)
    assert any("state_exit" in r.getMessage() for r in caplog.records)
    assert not ctrl.pursuit_recovery_active()


def test_any_other_state_still_releases_the_hold(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer(state=GameState.GAME_LOBBY))
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0)


def test_the_operators_takeover_still_ends_the_recovery(monkeypatch):
    """SAF-001: takeover moves the state to GAME_BATTLE_MANUAL, which is not exempt."""
    analyzer = _Analyzer()
    ctrl = _ctrl(monkeypatch, analyzer)
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        analyzer.game_state = GameState.GAME_BATTLE_MANUAL
        assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0), "the takeover did not end the hold"
    finally:
        _stop(ctrl)


def test_the_pursuit_ending_ends_the_recovery(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl._pursuing.clear()          # respawn, shutdown or an external stop
        assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0)
    finally:
        _stop(ctrl)


def test_the_recovery_is_capped(monkeypatch, caplog):
    ctrl = _ctrl(monkeypatch, _Analyzer(), recovery_max_s=0.6)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
        assert _wait(lambda: not ctrl.is_climbing(), timeout=3.0), "the cap never ended the hold"
    assert any("recovery_cap" in r.getMessage() for r in caplog.records)
    _stop(ctrl)


def test_recovery_max_s_zero_restores_the_old_release(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer(), recovery_max_s=0.0)
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0)
    assert not ctrl.pursuit_recovery_active()


def test_an_emergency_that_clears_mid_recovery_keeps_the_hold_flying(monkeypatch):
    """Releasing the instant the descent stops would hand a low aircraft straight back to a
    chase that dives, so recovery mode latches until the hold finishes or the cap."""
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl.set_climb_emergency(False)
        time.sleep(0.8)
        assert ctrl.is_climbing() and ctrl.pursuit_recovery_active()
    finally:
        _stop(ctrl)


def test_a_soft_hold_that_escalates_in_the_pursuit_state_recovers(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=False)
    ctrl.set_climb_emergency(True)      # before the hold's first poll
    try:
        assert _wait(ctrl.pursuit_recovery_active, timeout=2.0)
    finally:
        _stop(ctrl)


def test_the_flag_clears_when_the_hold_ends(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuing.set()
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
    assert _wait(ctrl.pursuit_recovery_active)
    _stop(ctrl)
    assert not ctrl._pursuit_recovery.is_set()


def test_the_predicate_needs_the_pursuit_too(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl._pursuit_recovery.set()
    assert ctrl.pursuit_recovery_active() is False
    ctrl._pursuing.set()
    assert ctrl.pursuit_recovery_active() is True
    ctrl._pursuit_recovery.clear()
    ctrl._pursuing.clear()


# --- pursuit_mode.crash_recovery (operator, 2026-10-02) ---------------------------
# Over 16 s: with dive_safety off the tree requested the emergency climb from
# 30 s to ground down to the impact, and every request was refused because the pursuit
# owned the airframe ("dive recovery suppressed"); the resupply search kept pushing the
# nose down. The hard emergency now flies through with dive_safety off and gives the
# chase back only once it has cleared with the path pointing up. ADR 159 (operator,
# 2026-10-05): its nose-up carries the afterburner, and the airbrake is for a dive
# steeper than `emergency_airbrake_below_deg` only.

def _crash_ctrl(monkeypatch, analyzer, **extra):
    return _ctrl(monkeypatch, analyzer, dive_safety=False, **extra)


def test_a_predicted_crash_pulls_up_on_the_afterburner_inside_a_pursuit_with_dive_safety_off(
        monkeypatch):
    """47 times that night: a chase diving at about -20 deg was
    braked from 1100 kph to 250 kph while the hold pulled up, and stalled."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-19.0))
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active), "the emergency was suppressed again"
        assert _wait(lambda: ("key_press", NOSE_UP_KEY) in _keys(ctrl))
        assert ("key_press", AFTERBURNER_KEY) in _keys(ctrl), "nose-up without the afterburner"
        assert ("key_press", AIRBRAKE_KEY) not in _keys(ctrl), "braked a shallow dive"
    finally:
        _stop(ctrl)


def test_a_predicted_crash_in_a_steep_dive_still_brakes_inside_a_pursuit(monkeypatch):
    """Over 9 s: -70 deg at 166 m and 910 kph, out at 59 m. The airbrake stays
    for that dive."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-70.0))
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active), "the emergency was suppressed again"
        assert _wait(lambda: ("key_press", NOSE_UP_KEY) in _keys(ctrl))
        assert ("key_press", AIRBRAKE_KEY) in _keys(ctrl)
        assert ("key_press", AFTERBURNER_KEY) not in _keys(ctrl)
    finally:
        _stop(ctrl)


def test_crash_recovery_off_restores_the_suppression(monkeypatch, caplog):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-19.0),
                       crash_recovery=False)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert any("dive recovery suppressed" in r.getMessage() for r in caplog.records)


def test_crash_recovery_does_not_let_the_floor_climb_through(monkeypatch):
    """Only the hard emergency: the floor climb stays out of the chase (2026-09-26)."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-19.0))
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=False)
    assert not ctrl.is_climbing()


def test_a_cleared_emergency_still_falling_keeps_the_recovery(monkeypatch):
    analyzer = _Analyzer(altitude=900.0, angle=-10.0)
    ctrl = _crash_ctrl(monkeypatch, analyzer)
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl.set_climb_emergency(False)
        time.sleep(0.8)
        assert ctrl.is_climbing() and ctrl.pursuit_recovery_active()
    finally:
        _stop(ctrl)


def test_a_cleared_emergency_climbing_hands_the_chase_back(monkeypatch, caplog):
    analyzer = _Analyzer(altitude=900.0, angle=-19.0)
    ctrl = _crash_ctrl(monkeypatch, analyzer)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active)
            analyzer.angle = 8.0
            ctrl.set_climb_emergency(False)
            assert _wait(lambda: not ctrl.is_climbing(), timeout=3.0)
        finally:
            _stop(ctrl)
    assert not ctrl._pursuit_recovery.is_set()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "crash no longer predicted" in text and "crash_cleared" in text


def test_the_airbrake_comes_off_as_the_dive_shallows_while_the_emergency_lasts(
        monkeypatch, caplog):
    """Over 9 s: the tree's 3-read mean kept the emergency on after the path
    turned up, the airbrake stayed held at +24 deg and the aircraft stalled at 45 kph and
    143 m. ADR 159 moved the line from level to the steep-dive limit: brake in a steep
    dive only, let go while the path is still below level, and brake again if it steepens."""
    analyzer = _Analyzer(altitude=300.0, angle=-60.0)
    # dive_safety on: the latched recovery keeps flying above level, so the
    # airbrake rule is seen apart from the crash-recovery hand-back.
    ctrl = _ctrl(monkeypatch, analyzer)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active)
            assert ctrl._climb_emergency_active, "no airbrake in the steep dive"
            analyzer.angle = -20.0
            assert _wait(lambda: not ctrl._climb_emergency_active), \
                "airbrake still held in a shallow dive"
            assert ctrl.is_climbing() and ctrl._climb_emergency_requested, \
                "the emergency itself must not be cleared by this"
            assert ("key_release", AIRBRAKE_KEY) in _keys(ctrl)
            assert _wait(lambda: ("key_press", AFTERBURNER_KEY) in _keys(ctrl)), \
                "the burner never lit under the nose-up"
            analyzer.angle = -64.0
            assert _wait(lambda: ctrl._climb_emergency_active), "no airbrake back in the dive"
        finally:
            _stop(ctrl)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "no longer a steep dive: airbrake released, afterburner allowed" in text
    assert "is a steep dive: airbrake on, afterburner off" in text


def test_a_missing_angle_does_not_put_the_airbrake_back_on(monkeypatch):
    """The HUD read `Nose: n/a` at 18 kph just after +90 deg, and the
    hold took no angle for below level and braked again."""
    analyzer = _Analyzer(altitude=300.0, angle=-60.0)   # below the 1000 m exit
    ctrl = _ctrl(monkeypatch, analyzer)                    # latched: see above
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        assert ctrl._climb_emergency_active, "no airbrake in the steep dive"
        analyzer.angle = 90.0
        assert _wait(lambda: not ctrl._climb_emergency_active)
        analyzer.angle = None
        time.sleep(0.8)
        assert not ctrl._climb_emergency_active, "braked again on a missing angle"
        assert ctrl.is_climbing()
    finally:
        _stop(ctrl)


def test_a_fresh_path_above_level_hands_back_while_the_mean_still_says_emergency(
        monkeypatch, caplog):
    """A reading of -39 deg, then +12 at 700 kph, then +90 at 224 kph: the tree's
    3-read mean kept the emergency on and the hold kept pulling."""
    analyzer = _Analyzer(altitude=900.0, angle=-30.0)
    ctrl = _crash_ctrl(monkeypatch, analyzer)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active)
            analyzer.angle = 12.0                       # the emergency is still requested
            assert _wait(lambda: not ctrl.is_climbing(), timeout=3.0)
        finally:
            _stop(ctrl)
    assert ctrl._climb_emergency_requested
    assert "crash_cleared" in "\n".join(r.getMessage() for r in caplog.records)


def test_no_recovery_starts_on_a_level_or_climbing_path(monkeypatch, caplog):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=5.0))
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert any("crash recovery not started" in r.getMessage() for r in caplog.records)


class _MapSaysClimb:
    """A real TerrainService whose last action was "climb" (ADR 174 revision 2)."""

    def __new__(cls, now=True):
        from wingman.terrain_service import TerrainService
        service = TerrainService({"enabled": True})
        if now:
            service._climb_at = time.monotonic()
        return service


def test_a_map_climb_starts_the_recovery_on_a_climbing_path(monkeypatch, caplog):
    """2026-11-08 17:30:51: climbing at +18 deg up the north-west canyon of Crimson
    Canyon, the map saw the 1,061 m wall 2.9 s out and said climb; the recovery was
    refused as "level or climbing" and the aircraft hit the wall 2.6 s later."""
    analyzer = _Analyzer(altitude=900.0, angle=18.0)
    ctrl = _crash_ctrl(monkeypatch, analyzer)
    service = _MapSaysClimb()
    ctrl.set_terrain_service(service)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active)
            # While the map keeps saying climb, a path above level is not a hand-back.
            for _ in range(8):
                service._climb_at = time.monotonic()
                time.sleep(0.1)
            assert ctrl.is_climbing()
            # The map clears (no climb for 2 s): the path above level hands back.
            service._climb_at = time.monotonic() - 5.0
            assert _wait(lambda: not ctrl.is_climbing(), timeout=3.0)
        finally:
            _stop(ctrl)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "the map's ground rises faster" in text and "crash_cleared" in text


def test_a_stale_map_climb_does_not_start_the_recovery_on_a_climbing_path(monkeypatch, caplog):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=5.0))
    service = _MapSaysClimb()
    service._climb_at = time.monotonic() - 5.0
    ctrl.set_terrain_service(service)
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert any("crash recovery not started" in r.getMessage() for r in caplog.records)


def test_every_map_climb_held_off_for_an_objective_is_logged(monkeypatch, caplog):
    """ADR 174: the hold-off for a target or the resupply marker in view still stands for a map
    climb, and each one is logged (the throttled line logged one in four), so the trade can be
    counted. 2026-11-08 19:36:53 and 19:38:16, Stormbreak: both held off, both crashed."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-20.0))
    ctrl.set_terrain_service(_MapSaysClimb())
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("resupply marker")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        for _ in range(3):
            ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    held = [r.getMessage() for r in caplog.records if "map climb held off" in r.getMessage()]
    assert len(held) == 3 and "resupply marker" in held[0]


def test_a_known_air_escape_climb_starts_with_the_target_in_view(monkeypatch, caplog):
    """ADR 214 D4 (operator, 2026-12-08: "chases too"). Live, 2026-12-08 22:32:16 to 22:32:24 on
    Crucible: the escape asked for six climbs with the target in view, each was held off for it
    (ADR 174), the chase steered the nose down at its target and the aircraft flew level into
    rising ground. 35 of the first session's 47 escape climbs were held off that way."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-20.0))
    ctrl.set_terrain_service(_MapSaysClimb())
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    ctrl.hold_terrain_escape(time.time() + 4.0)
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active)
        finally:
            _stop(ctrl)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "map climb held off" not in text
    assert "climb starts with the target in view — the known-air escape holds" in text


def test_the_escape_hold_alone_does_not_start_a_recovery_with_the_target_in_view(
        monkeypatch, caplog):
    """ADR 214: only the escape's own climb (the map's climb request) starts with an objective in
    view. Another emergency during the hold is still held off for it."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-20.0))
    ctrl.set_terrain_service(_MapSaysClimb(now=False))
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    ctrl.hold_terrain_escape(time.time() + 4.0)
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "crash recovery held off" in text and "ADR 214" not in text


def test_the_shipped_config_enables_crash_recovery():
    import pathlib

    import yaml
    cfg = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1] / "wingman" / "config.yaml")
                         .read_text(encoding="utf-8"))
    assert cfg["pursuit_mode"]["crash_recovery"] is True


# --- pursuit_mode.crash_recovery_clear_view_s (operator, 2026-10-08) ---------------
# "the climb we added last week is causing missed resupply and pursuit, change the climb
# to execute only after target or resupply disappears". 2026-10-05 to 2026-10-08
# 657 recoveries flew 97 min of pursuit. 460 of them started with a target (316)
# or the resupply marker (144) in view, at a median 2070 m and 20 s to ground; 310 of
# the 316 handed back with the target gone, and a marker approach of 4 s or more ended
# in a rearm 8% of the time when the climb took over, 22% when it did not.

def _held_off(caplog):
    return [r.getMessage() for r in caplog.records
            if "crash recovery held off" in r.getMessage()]


def test_no_recovery_starts_while_the_pursuit_has_its_target_in_view(monkeypatch, caplog):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        ctrl.climb_mode(emergency=True)      # the tree asks again every tick
    assert not ctrl.is_climbing()
    assert _held_off(caplog) == [
        "Controller: crash recovery held off — the pursuit has the target in view"], \
        "logged once, not once per tick"


def test_no_recovery_starts_while_the_pursuit_flies_to_a_resupply_marker(monkeypatch, caplog):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("resupply marker")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert "the resupply marker in view" in _held_off(caplog)[0]


def test_the_recovery_starts_once_the_view_has_been_clear_long_enough(monkeypatch):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0),
                       crash_recovery_clear_view_s=0.3)
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing(), "started with the target just seen"
    time.sleep(0.4)                          # the target has disappeared
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active), "no recovery with nothing in view"
        assert _wait(lambda: ("key_press", NOSE_UP_KEY) in _keys(ctrl))
    finally:
        _stop(ctrl)


def test_a_target_coming_into_view_takes_the_airframe_back(monkeypatch, caplog):
    """A recovery that started with nothing in view does not fly the chase away
    from a target that then appears."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    ctrl._pursuing.set()
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active)
            time.sleep(0.6)
            assert ctrl.is_climbing(), "handed back with nothing in view and the path down"
            ctrl._note_pursuit_objective("target")
            assert _wait(lambda: not ctrl.is_climbing(), timeout=2.0), \
                "the recovery kept the airframe with the target in view"
        finally:
            _stop(ctrl)
    assert not ctrl._pursuit_recovery.is_set()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "the pursuit has the target in view after" in text
    assert "objective_in_view" in text


def test_clear_view_null_restores_the_recovery_that_does_not_wait(monkeypatch):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0),
                       crash_recovery_clear_view_s=None)
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl._note_pursuit_objective("target")
        time.sleep(0.8)
        assert ctrl.is_climbing(), "handed back although the rule is off"
    finally:
        _stop(ctrl)


def test_dive_safety_on_still_recovers_with_a_target_in_view(monkeypatch):
    """`dive_safety: true` is the setting that puts the recovery first."""
    ctrl = _ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl._note_pursuit_objective("target")
        time.sleep(0.8)
        assert ctrl.is_climbing()
    finally:
        _stop(ctrl)


class _TogglingTracker(_Tracker):
    seen = True

    def update(self, frame):
        obs = super().update(frame)
        obs["visible"] = self.seen
        return obs


def test_the_real_chase_holds_the_recovery_off_until_its_target_disappears(monkeypatch):
    """End to end: the pursuit loop reports what it sees, the climb reads it."""
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0),
                       crash_recovery_clear_view_s=0.5)
    tracker = _TogglingTracker()
    ctrl.set_target_tracker(tracker)
    ctrl.pursue_and_engage(defer_switch_until_empty=True)
    try:
        assert _wait(lambda: ctrl._pursuit_objective_in_view() == "target"), \
            "the chase never reported its target"
        ctrl.climb_mode(emergency=True)
        assert not ctrl.is_climbing(), "the recovery took a chase that had its target"
        tracker.seen = False
        assert _wait(lambda: ctrl._pursuit_objective_in_view() is None, timeout=3.0)
        ctrl.climb_mode(emergency=True)
        assert _wait(ctrl.pursuit_recovery_active, timeout=2.0), \
            "no recovery after the target disappeared"
        tracker.seen = True
        assert _wait(lambda: not ctrl.is_climbing(), timeout=3.0), \
            "the recovery kept flying after the target came back"
    finally:
        _stop(ctrl)
        _end_chase(ctrl)


def test_the_shipped_config_makes_the_recovery_wait_for_a_clear_view():
    import pathlib

    import yaml
    cfg = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1] / "wingman" / "config.yaml")
                         .read_text(encoding="utf-8"))
    assert cfg["pursuit_mode"]["crash_recovery_clear_view_s"] > 0


# --- the chase ------------------------------------------------------------------

def _start_chase(monkeypatch):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    ctrl.set_target_tracker(_Tracker())
    ctrl.pursue_and_engage(defer_switch_until_empty=True)
    assert _wait(ctrl.is_pursuing)
    return ctrl


def _end_chase(ctrl):
    ctrl._pursuit_recovery.clear()
    ctrl.stop_eject_sequence("respawn_detected")
    _wait(lambda: not ctrl.is_pursuing())


def test_the_chase_steers_when_no_recovery_is_running(monkeypatch):
    ctrl = _start_chase(monkeypatch)
    try:
        time.sleep(0.7)
        keys = _keys(ctrl)
        assert ("key_press", ROLL_RIGHT_KEY) in keys and ("key_press", NOSE_UP_KEY) in keys
    finally:
        _end_chase(ctrl)


def test_the_chase_writes_neither_axis_while_the_recovery_flies(monkeypatch):
    ctrl = _start_chase(monkeypatch)
    try:
        time.sleep(0.5)                                  # steering is running
        ctrl._pursuit_recovery.set()                     # a dive recovery takes the airframe
        time.sleep(0.4)                                  # let the loop notice and release
        mark = len(_keys(ctrl))
        time.sleep(0.9)                                  # at least two more loop cycles
        during = _keys(ctrl)[mark:]
        assert not [k for k in during if k[1] in _STEER_KEYS and k[0] == "key_press"], during
        assert ("key_press", FIRE_ACTIVE_WEAPON) in during, "firing carries on"
        assert ctrl._roll_held is None and ctrl._pitch_held is None
    finally:
        _end_chase(ctrl)


def test_the_chase_steers_again_when_the_recovery_ends(monkeypatch):
    ctrl = _start_chase(monkeypatch)
    try:
        ctrl._pursuit_recovery.set()
        time.sleep(0.9)
        ctrl._pursuit_recovery.clear()
        mark = len(_keys(ctrl))
        time.sleep(0.9)
        after = _keys(ctrl)[mark:]
        assert ("key_press", ROLL_RIGHT_KEY) in after and ("key_press", NOSE_UP_KEY) in after
    finally:
        _end_chase(ctrl)


def test_the_chase_says_when_it_yields_and_resumes(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl = _start_chase(monkeypatch)
        try:
            ctrl._pursuit_recovery.set()
            time.sleep(0.7)
            ctrl._pursuit_recovery.clear()
            time.sleep(0.7)
        finally:
            _end_chase(ctrl)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "yielding pitch and roll to the dive recovery" in text
    assert "dive recovery over, steering resumes" in text


def test_a_real_recovery_hold_makes_the_real_chase_yield(monkeypatch):
    """End to end inside the controller: the hold sets its own flag, the loop reads it."""
    ctrl = _start_chase(monkeypatch)
    try:
        time.sleep(0.4)
        ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=True)
        assert _wait(ctrl.pursuit_recovery_active, timeout=2.0)
        time.sleep(0.5)
        mark = len(_keys(ctrl))
        time.sleep(0.9)
        during = [k for k in _keys(ctrl)[mark:] if k[0] == "key_press" and k[1] in (ROLL_LEFT_KEY, ROLL_RIGHT_KEY)]
        assert during == [], "the chase pressed roll while the recovery was flying"
        assert ctrl._roll_held is None and ctrl._pitch_held is None, \
            "the chase kept a roll or pitch key held under the recovery"
    finally:
        _stop(ctrl)
        _end_chase(ctrl)


# --- a climb already running when the chase starts -------------------------------
#
# 2026-12-02 03:18:45 (Countdown, F-5): the map warning started the emergency climb at
# 45.735, the ADR 204 nose step timed out into the chase at 45.92, and the chase's
# start stopped the climb at 45.974 ("pursuit took the airframe — climb stopped").
# The next climb began at 47.33, 65 m over the ground at -33 deg, and the jet hit the
# mesa. 58 emergency climbs were stopped that way in 41 logs.

class _StateFollowsTheChase(_Analyzer):
    """GAME_BATTLE until the chase runs, GAME_BATTLE_EJECT from then on: the mission's
    hand-off moves both together (eject_started, then the chase)."""
    ctrl = None

    @property
    def game_state(self):
        ctrl = self.ctrl
        return (GameState.GAME_BATTLE_EJECT if ctrl is not None and ctrl._pursuing.is_set()
                else GameState.GAME_BATTLE)

    @game_state.setter
    def game_state(self, value):
        pass


class _NoTarget(_Tracker):
    def update(self, frame):
        obs = super().update(frame)
        obs["visible"] = False
        return obs


def _climb_then_chase(monkeypatch, *, emergency, **extra):
    analyzer = _StateFollowsTheChase(altitude=900.0, angle=-25.0)
    ctrl = _crash_ctrl(monkeypatch, analyzer, **extra)
    analyzer.ctrl = ctrl
    ctrl.set_target_tracker(_NoTarget())
    ctrl.climb_mode(target_alt=5000, max_s=5.0, emergency=emergency)
    assert _wait(ctrl.is_climbing), "the climb never started"
    time.sleep(0.3)   # the hold is flying in GAME_BATTLE
    assert ctrl.is_climbing()
    ctrl.pursue_and_engage(defer_switch_until_empty=True)
    assert _wait(ctrl.is_pursuing)
    return ctrl


def test_a_hard_emergency_climb_running_when_the_chase_starts_flies_on_as_its_recovery(
        monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl = _climb_then_chase(monkeypatch, emergency=True)
        try:
            assert _wait(ctrl.pursuit_recovery_active, timeout=2.0), \
                "the chase's start ended the emergency climb"
            mark = len(_keys(ctrl))
            time.sleep(0.8)
            assert ctrl.is_climbing(), "the emergency climb stopped after the chase started"
            rolls = [k for k in _keys(ctrl)[mark:]
                     if k[0] == "key_press" and k[1] in (ROLL_LEFT_KEY, ROLL_RIGHT_KEY)]
            assert rolls == [], "the chase steered under the recovery"
            assert ctrl._roll_held is None and ctrl._pitch_held is None
        finally:
            _stop(ctrl)
            _end_chase(ctrl)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "the hard-emergency climb keeps the airframe" in text
    assert "pursuit took the airframe — climb stopped" not in text


def test_a_routine_climb_running_when_the_chase_starts_still_ends(monkeypatch):
    """HLDD 015 (2026-09-26): a routine climb flown on under the chase dropped its keys."""
    ctrl = _climb_then_chase(monkeypatch, emergency=False)
    try:
        assert _wait(lambda: not ctrl.is_climbing(), timeout=2.5), \
            "a routine climb kept flying under the chase"
        assert not ctrl.pursuit_recovery_active()
    finally:
        _stop(ctrl)
        _end_chase(ctrl)


def test_with_crash_recovery_off_the_chase_still_ends_an_emergency_climb(monkeypatch, caplog):
    """crash_recovery off refuses an emergency climb inside a chase; it ends one that
    was running when the chase starts the same way."""
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl = _climb_then_chase(monkeypatch, emergency=True, crash_recovery=False)
        try:
            assert _wait(lambda: not ctrl.is_climbing(), timeout=2.5), \
                "the emergency climb flew a chase with crash_recovery off"
            assert not ctrl.pursuit_recovery_active()
        finally:
            _stop(ctrl)
            _end_chase(ctrl)
    assert "the hard-emergency climb keeps the airframe" not in "\n".join(
        r.getMessage() for r in caplog.records)


# --- the instrumentation added with it ------------------------------------------

def test_pitch_holds_are_logged_like_roll_holds(monkeypatch, caplog):
    ctrl = _ctrl(monkeypatch, _Analyzer())
    with caplog.at_level(logging.DEBUG, logger="wingman.controller"):
        ctrl.orient_pitch_to_target(0.4, sustained_hold=True)      # down
        ctrl.orient_pitch_to_target(0.4, sustained_hold=True)      # unchanged: no line
        ctrl.orient_pitch_to_target(-0.4, sustained_hold=True)     # up
        ctrl.orient_pitch_to_target(0.0, sustained_hold=True)      # into the deadband
    lines = [r.getMessage() for r in caplog.records if "HOLD[pitch]" in r.getMessage()]
    assert lines == [
        "HOLD[pitch]: None -> down (target err_y=+0.400)",
        "HOLD[pitch]: down -> up (target err_y=-0.400)",
        "HOLD[pitch]: up -> None (deadband err_y=+0.000)",
    ]


def test_the_shipped_config_enables_the_recovery(monkeypatch):
    import pathlib

    import yaml
    cfg = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1] / "wingman" / "config.yaml")
                         .read_text(encoding="utf-8"))
    assert cfg["pursuit_mode"]["recovery_max_s"] > 0
    cc = ControllerConfig.from_config(cfg)
    assert cc.pursuit_mode["recovery_max_s"] == cfg["pursuit_mode"]["recovery_max_s"]


# --- Code Review 019 cycle 25 (operator, 2026-10-18) -----------------------------
# Two agreeing terrain warnings break off the chase or objective run: the hold-off
# above does not apply while they agree.

def test_agreeing_warnings_start_the_recovery_with_the_target_in_view(monkeypatch, caplog):
    from wingman.warning_agreement import WarningAgreement
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    agreement = WarningAgreement()
    agreement.note("LOOM")
    agreement.note("ESCAPE")
    ctrl.set_warning_agreement(agreement)
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
        assert not _held_off(caplog)
        assert any("crash recovery starts with the target in view — two terrain warnings agree"
                   in r.getMessage() for r in caplog.records)
    finally:
        _stop(ctrl)


def test_without_an_agreement_the_target_still_holds_it_off(monkeypatch, caplog):
    from wingman.warning_agreement import WarningAgreement
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    agreement = WarningAgreement()
    agreement.note("LOOM")                     # one warning is not agreement
    ctrl.set_warning_agreement(agreement)
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert _held_off(caplog)



def test_agreeing_warnings_keep_the_recovery_when_a_goal_comes_into_view(monkeypatch):
    """Live: the agreement's recovery was handed back after 0.3 s for the
    resupply marker in view, and the tree restarted it a second later."""
    from wingman.warning_agreement import WarningAgreement
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    agreement = WarningAgreement(hold_s=3.0)
    agreement.note("LOOM")
    agreement.note("SHAPE")
    ctrl.set_warning_agreement(agreement)
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl._note_pursuit_objective("resupply marker")
        time.sleep(0.8)
        assert ctrl.is_climbing(), "handed back while the warnings agree"
    finally:
        _stop(ctrl)


def test_a_shadow_agreement_leaves_the_hold_off_in_place(monkeypatch, caplog):
    """Live 2026-10-18: the shadow trigger still broke off the chase."""
    from wingman.warning_agreement import WarningAgreement
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    agreement = WarningAgreement(shadow=True)
    agreement.note("LOOM")
    agreement.note("ESCAPE")
    ctrl.set_warning_agreement(agreement)
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert _held_off(caplog)


# --- ADR 172 --------------------------------------------------------------------
# In a `holdoff` round the agreement does not break off a resupply approach: the
# operator's screenshot, a clear path to the marker, nosed up and missed.

def _agreeing_ctrl(monkeypatch, arm):
    from wingman.agreement_trial import AgreementTrial
    from wingman.warning_agreement import WarningAgreement
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    agreement = WarningAgreement(hold_s=3.0)
    agreement.note("LOOM")
    agreement.note("ESCAPE")
    ctrl.set_warning_agreement(agreement)
    trial = AgreementTrial(1.0 if arm == "holdoff" else 0.5, rng=random.Random(0))
    while trial.new_round() != arm:
        pass
    ctrl.set_agreement_trial(trial)
    return ctrl


def test_a_holdoff_round_keeps_the_resupply_approach(monkeypatch, caplog):
    ctrl = _agreeing_ctrl(monkeypatch, "holdoff")
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("resupply marker")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert _held_off(caplog)
    assert any("this round's trial arm keeps the hold-off (ADR 172)" in r.getMessage()
               for r in caplog.records)


def test_an_override_round_breaks_off_the_resupply_approach(monkeypatch, caplog):
    ctrl = _agreeing_ctrl(monkeypatch, "override")
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("resupply marker")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
        assert any("crash recovery starts with the resupply marker in view — two terrain "
                   "warnings agree" in r.getMessage() for r in caplog.records)
    finally:
        _stop(ctrl)


def test_a_holdoff_round_still_breaks_off_the_chase(monkeypatch):
    """Only the resupply approach is in the trial: a target in view breaks off as before."""
    ctrl = _agreeing_ctrl(monkeypatch, "holdoff")
    ctrl._pursuing.set()
    ctrl._note_pursuit_objective("target")
    ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
    finally:
        _stop(ctrl)


def test_a_holdoff_round_hands_the_recovery_back_to_the_resupply_marker(monkeypatch):
    """The other side of that case: in a holdoff round the marker coming into view
    takes the airframe back while the warnings agree."""
    ctrl = _agreeing_ctrl(monkeypatch, "holdoff")
    ctrl._pursuing.set()
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl._note_pursuit_objective("resupply marker")
        assert _wait(lambda: not ctrl.is_climbing()), "kept climbing for the agreement"
    finally:
        _stop(ctrl)


def test_the_round_start_draws_and_tags_the_arm(monkeypatch, caplog):
    from wingman.agreement_trial import AgreementTrial
    ctrl = _crash_ctrl(monkeypatch, _Analyzer())
    notes = []
    ctrl.set_round_note(lambda name, ts: notes.append(name))
    ctrl.set_agreement_trial(AgreementTrial(1.0))
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.agreement_trial_new_round()
    assert notes == ["agree_arm_holdoff"]
    assert "TERRAIN TRIAL: round 1 — holdoff arm (ADR 172, share 1.00)" in [
        r.getMessage() for r in caplog.records]


def test_with_the_trial_off_the_round_start_notes_nothing(monkeypatch):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer())
    notes = []
    ctrl.set_round_note(lambda name, ts: notes.append(name))
    ctrl.agreement_trial_new_round()            # the default trial, share 0
    assert notes == []


# --- Code Review 019 cycle 36 ---------------------------------------------------
# A live pull-out alarm predicting a lowest point under bypass_holdoff_below_m
# breaks the objective hold-off, as two agreeing warnings do. Over 401 missions
# the hold-off acted within 10 s before 55% of the kill-card crashes; alarms
# under 300 m during it were followed by a crash 24% of the time.

def _bypass_ctrl(monkeypatch, lowest, limit=300.0):
    ctrl = _crash_ctrl(monkeypatch, _Analyzer(altitude=900.0, angle=-25.0))
    ctrl._pullout_bypass_below_m = limit
    ctrl.set_pullout_lowest_m(lowest)
    ctrl._pursuing.set()
    return ctrl


def test_a_severe_pull_out_alarm_starts_the_recovery_with_the_target_in_view(monkeypatch, caplog):
    ctrl = _bypass_ctrl(monkeypatch, 200.0)
    ctrl._note_pursuit_objective("target")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    try:
        assert ctrl.is_climbing()
        assert not _held_off(caplog)
        assert any("crash recovery starts with the target in view — a pull-out would bottom "
                   "out at 200 m" in r.getMessage() for r in caplog.records)
    finally:
        _stop(ctrl)


@pytest.mark.parametrize("lowest, limit", [(450.0, 300.0), (-500.0, None), (None, 300.0)])
def test_a_milder_alarm_none_or_no_threshold_leaves_the_hold_off(monkeypatch, caplog, lowest, limit):
    ctrl = _bypass_ctrl(monkeypatch, lowest, limit)
    ctrl._note_pursuit_objective("target")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        ctrl.climb_mode(emergency=True)
    assert not ctrl.is_climbing()
    assert _held_off(caplog)


def test_a_severe_alarm_keeps_the_recovery_when_a_goal_comes_into_view(monkeypatch):
    ctrl = _bypass_ctrl(monkeypatch, 150.0)
    ctrl.climb_mode(emergency=True)
    try:
        assert _wait(ctrl.pursuit_recovery_active)
        ctrl._note_pursuit_objective("control point")
        time.sleep(0.8)
        assert ctrl.is_climbing(), "handed back while the pull-out alarm stands"
    finally:
        _stop(ctrl)


def test_the_threshold_comes_from_the_climb_config(monkeypatch):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    ctrl = Controller((0, 0, 1920, 1200), analyzer=_Analyzer(), exit_event=threading.Event(),
                      capture=_Capture(),
                      config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True,
                                              climb=dict(_CLIMB, pullout={"bypass_holdoff_below_m": 250})))
    assert ctrl._pullout_bypass_below_m == 250


# --- ADR 159 for the rearm climb-out (2026-11-08) ------------------------------------

class _TelemetryAnalyzer(_Analyzer):
    """The real TelemetrySnapshot: the path angle from speed and altitude rate."""

    def __init__(self, speed_kph, path_deg):
        super().__init__(state=GameState.GAME_BATTLE)
        import math as _m
        from wingman.telemetry import TelemetrySignal, TelemetrySnapshot
        now = time.time()
        rate = speed_kph / 3.6 * _m.sin(_m.radians(path_deg))
        self._snap = TelemetrySnapshot(
            speed=TelemetrySignal(value=int(speed_kph), ts=now, stable_value=speed_kph),
            altitude=TelemetrySignal(value=1500, ts=now, stable_value=1500.0, rate=rate),
            taken_at_s=now)

    def get_telemetry(self):
        return self._snap


@pytest.mark.parametrize("speed_kph, path_deg, brakes", [
    (826, -42.0, True),    # Stormbreak 00:19:28.9: steeper than the -40 deg limit
    (1000, -15.0, True),   # a shallow dive at 900 kph or more is a fast dive
    (650, -15.0, False),   # a mild dive keeps the afterburner
    (650, 10.0, False),    # climbing
])
def test_the_climb_out_brakes_in_a_steep_or_fast_dive(monkeypatch, speed_kph, path_deg, brakes):
    """2026-11-08: climb-outs started at the pass in a dive steeper than -20 deg were
    followed by a crash 18 to 28% of the time against 4% from a shallower path, with the
    afterburner lit at once; at 00:19:28.9 the nose went from -42 to -61 deg under it.
    The climb-out now takes the emergency climb's ADR 159 rule."""
    ctrl = _ctrl(monkeypatch, _TelemetryAnalyzer(speed_kph, path_deg))
    # The shipped thresholds (config.yaml): the schema's default leaves the fast dive off.
    ctrl._climb_brake_above_kph, ctrl._climb_brake_release_kph = 900, 750
    ctrl._rearm_climb_throttle(True)
    keys = _keys(ctrl)
    assert (("key_press", AIRBRAKE_KEY) in keys) is brakes
    assert (("key_press", AFTERBURNER_KEY) in keys) is (not brakes)
    ctrl._rearm_climb_throttle(False)                      # the climb-out is over
    keys = _keys(ctrl)
    if brakes:
        assert keys[-1] == ("key_release", AIRBRAKE_KEY)
    assert not ctrl._rearm_brake_held and not ctrl._rearm_ab_held


# --- Design 020 Phase 7 (ADR 176): the steer guard logs, flies nothing ---------------------

def _wall_service(tmp_path):
    """A real TerrainService on a 1,400 m wall 800 m east, the chase at the origin flying east."""
    import numpy as np
    from tests.test_terrain_service import _write_map
    from wingman.terrain_service import TerrainService
    rng = np.random.default_rng(3)
    texture = (rng.random((512, 512)) * 255).astype(np.uint8)
    top = np.full((1600, 1600), -232.3, np.float32)
    top[:, 850:] = 1400.0
    svc = TerrainService({"maps": {"M": _write_map(tmp_path, texture, top)},
                          "steer_guard": {"decide_s": 5.0}})
    svc._steer_state = ("M", time.time(), 0.0, 0.0, 250.0, 0.0)
    return svc


def test_the_steer_guard_shadow_logs_the_verdict_and_presses_nothing(monkeypatch, caplog, tmp_path):
    """Level at 1,500 m, a held nose-down meets the 1,400 m wall within 5 s: the guard says
    it would withhold the push, once, and says so again only when the verdict changes."""
    ctrl = _ctrl(monkeypatch, _TelemetryAnalyzer(700, 0.0))
    ctrl.set_terrain_service(_wall_service(tmp_path))
    before = len(_keys(ctrl))
    with caplog.at_level(logging.DEBUG, logger="wingman.controller"):
        ctrl._pitch_held, ctrl._roll_held = "down", None
        ctrl._steer_guard_shadow()
        ctrl._steer_guard_shadow()
        ctrl._pitch_held = None
        ctrl._steer_guard_shadow()                 # nothing held: no line, verdict reset
        ctrl._pitch_held = "down"
        ctrl._steer_guard_shadow()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text.count("STEER GUARD would withhold nose-down") == 2
    assert text.count("STEERGUARD: pitch=down") == 3
    assert len(_keys(ctrl)) == before, "the shadow pressed a key"


def test_the_steer_guard_shadow_is_quiet_without_a_service_or_a_command(monkeypatch, caplog):
    ctrl = _ctrl(monkeypatch, _TelemetryAnalyzer(700, 0.0))
    with caplog.at_level(logging.DEBUG, logger="wingman.controller"):
        ctrl._pitch_held = "down"
        ctrl._steer_guard_shadow()                 # no terrain service wired
    assert "STEERGUARD" not in caplog.text
