"""Unit tests for the spawn-attitude guard (ADR 076 d1/d2, SAF-009).

Controller-side: press-and-hold under the programmatic bracket, the alive
handoff with overlap, the state-exit and tactic-preempt releases, the
max-hold backstop, ownership-aware release while a climb hold is active,
and the SAF-001 takeover stop. No real keyboard, no OCR.
"""

import threading
import time

import wingman.controller as controller_module
from wingman.controller_config import ControllerConfig
from wingman.analyzer import GameState
from wingman.controller import Controller, NOSE_UP_KEY
from tests.perception_fake import PerceptionFake


class _FakeKeyboard:
    def __init__(self):
        self.events = []

    def press(self, key):
        self.events.append(("press", key, time.time()))

    def release(self, key):
        self.events.append(("release", key, time.time()))


class _FakeStateAnalyzer(PerceptionFake):
    def __init__(self, state=GameState.GAME_BATTLE):
        self.game_state = state


SG_CFG = {"enabled": True, "exit_above_alt": 1000,
          "spawn_guard": {"enabled": True, "max_hold_s": 5.0,
                          "release_overlap_s": 0.3}}


def _make_ctrl(monkeypatch, kb, analyzer, climb_cfg=None):
    monkeypatch.setattr(controller_module, "keyboard_module", kb)
    return Controller(
        (0, 0, 1920, 1200),
        analyzer=analyzer,
        exit_event=threading.Event(),
        capture=None,
        config=ControllerConfig(
            disable_hotkeys=True,
            climb=climb_cfg or SG_CFG,
        )
    )


def _wait_done(ctrl, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ctrl.is_spawn_guarding():
            return True
        time.sleep(0.02)
    return False


def _presses(kb):
    return [e for e in kb.events if e[0] == "press" and e[1] == NOSE_UP_KEY]


def _releases(kb):
    return [e for e in kb.events if e[0] == "release" and e[1] == NOSE_UP_KEY]


def test_guard_holds_nose_up_under_bracket(monkeypatch):
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())

    ctrl.start_spawn_guard()
    assert ctrl.is_spawn_guarding()
    time.sleep(0.1)
    assert _presses(kb), "nose-up never pressed"
    with ctrl._programmatic_key_lock:
        assert ctrl._programmatic_key_counts.get(NOSE_UP_KEY, 0) > 0, \
            "hold not bracketed — auto-repeats would read as manual takeover"
    ctrl._sg_stop.set()
    assert _wait_done(ctrl)
    assert _releases(kb), "nose-up never released"


def test_alive_handoff_releases_after_overlap(monkeypatch):
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())

    t0 = time.time()
    ctrl.start_spawn_guard()
    time.sleep(0.1)
    ctrl.notify_spawn_alive()
    assert _wait_done(ctrl, timeout=3.0), "guard did not release on alive handoff"
    held = time.time() - t0
    assert held < 3.0, f"guard ran {held:.1f}s — ended by cap, not handoff"
    assert held >= 0.3, "guard released before the overlap window"
    assert _releases(kb)


def test_notify_without_guard_is_noop(monkeypatch):
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())
    ctrl.notify_spawn_alive()   # no guard running — must not blow up
    assert not kb.events


def test_state_exit_releases(monkeypatch):
    kb = _FakeKeyboard()
    analyzer = _FakeStateAnalyzer()
    ctrl = _make_ctrl(monkeypatch, kb, analyzer)

    ctrl.start_spawn_guard()
    time.sleep(0.1)
    analyzer.game_state = GameState.GAME_END_B   # match end mid-hold
    assert _wait_done(ctrl, timeout=2.0), "guard did not release on state exit"
    assert _releases(kb)


def test_guard_presses_nothing_in_manual(monkeypatch):
    """SAF-001: a respawn in manual is the operator's life. The guard started
    anyway and pressed nose-up once before its state check stopped it
    (2026-12-06 07:31:27 and 07:32:00, 0.3 s each)."""
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer(GameState.GAME_BATTLE_MANUAL))
    ctrl.start_spawn_guard()
    assert not ctrl.is_spawn_guarding()
    time.sleep(0.1)
    assert not _presses(kb), "nose-up pressed in manual"


def test_max_hold_backstop(monkeypatch):
    kb = _FakeKeyboard()
    cfg = {"enabled": True, "exit_above_alt": 1000,
           "spawn_guard": {"enabled": True, "max_hold_s": 0.5,
                           "release_overlap_s": 0.3}}
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer(), cfg)

    ctrl.start_spawn_guard()
    assert _wait_done(ctrl, timeout=3.0), "guard did not end at the backstop"
    assert _releases(kb)


def test_eject_preempt_releases(monkeypatch):
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())

    ctrl.start_spawn_guard()
    time.sleep(0.1)
    ctrl._ejecting.set()
    assert _wait_done(ctrl, timeout=2.0), "guard did not yield to the eject"
    assert _releases(kb)


def test_guard_ending_under_a_climb_keeps_the_climbs_key_and_ends_its_lease(monkeypatch):
    """ADR 076 d2 ownership rule, through the ADR 151 D6 lease: with a climb
    holding the pitch key, the guard's end must not lift it, and must not leave
    its own lease behind either. 2026-10-24 02:10:25: the guard skipped its
    release, its lease stayed, and every later climb release left nose-up held
    (the aircraft looped from +16 to -90 deg). The bracket is still decremented."""
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())

    ctrl.start_spawn_guard()
    time.sleep(0.1)
    ctrl._climbing.set()
    try:
        ctrl._climb_key(NOSE_UP_KEY, press=True, action="climb")
        ctrl._sg_stop.set()
        assert _wait_done(ctrl)
        assert not _releases(kb), \
            "guard released the pitch key out from under an active climb hold"
        assert controller_module._actuator.held() == {NOSE_UP_KEY: ("climb",)}, \
            "the guard's lease outlived the guard"
        with ctrl._programmatic_key_lock:
            assert ctrl._programmatic_key_counts.get(NOSE_UP_KEY, 0) == 0, \
                "bracket not decremented on ownership-aware release"
        ctrl._climb_key(NOSE_UP_KEY, press=False, action="climb")
        assert _releases(kb), "the climb's release did not lift nose-up"
    finally:
        ctrl._climbing.clear()


def test_takeover_stops_guard(monkeypatch):
    """SAF-001: a physical maneuver key during the guard hold triggers
    takeover (even with no mission running) and stops the guard."""
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())

    ctrl.start_spawn_guard()
    time.sleep(0.1)
    assert not ctrl.is_mission_running()
    took_over = ctrl._handle_maneuver_key_press("l")
    assert took_over, "maneuver key did not trigger takeover during the guard hold"
    assert _wait_done(ctrl, timeout=2.0), "takeover did not stop the guard"
    assert _releases(kb)


def test_disabled_config_is_noop(monkeypatch):
    kb = _FakeKeyboard()
    cfg = {"enabled": True, "exit_above_alt": 1000,
           "spawn_guard": {"enabled": False}}
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer(), cfg)

    ctrl.start_spawn_guard()
    assert not ctrl.is_spawn_guarding()
    assert not kb.events


def test_duplicate_start_suppressed(monkeypatch):
    kb = _FakeKeyboard()
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer())

    ctrl.start_spawn_guard()
    ctrl.start_spawn_guard()
    time.sleep(0.15)
    assert len(_presses(kb)) == 1, "second start pressed the key again"
    ctrl._sg_stop.set()
    assert _wait_done(ctrl)


# ---------------------------------------------------------------------------
# ADR 078: pulsed application + telemetry handoff
# ---------------------------------------------------------------------------

class _AltSignal:
    def __init__(self, stable_value, ts):
        self.stable_value = stable_value
        self.ts = ts


class _TelemetrySnap:
    def __init__(self, stable_value, ts, fresh=True):
        self.altitude = _AltSignal(stable_value, ts)
        self._fresh = fresh

    def altitude_fresh(self):
        return self._fresh


class _FakeTelemetryStateAnalyzer(_FakeStateAnalyzer):
    """State fake plus a settable telemetry snapshot (the ADR 078 d2 feed)."""

    def __init__(self, state=GameState.GAME_BATTLE):
        super().__init__(state)
        self._snap = _TelemetrySnap(None, None, fresh=False)

    def set_telemetry(self, stable_value, ts, fresh=True):
        self._snap = _TelemetrySnap(stable_value, ts, fresh)

    def get_telemetry(self):
        return self._snap


def test_guard_pulses_instead_of_holding(monkeypatch):
    """ADR 078 d1: NOSE_UP cycles on the pulse cadence — a continuous hold
    looped the live aircraft at spawn (2026-08-17 14:22)."""
    kb = _FakeKeyboard()
    cfg = {"enabled": True, "exit_above_alt": 1000,
           "spawn_guard": {"enabled": True, "max_hold_s": 5.0,
                           "release_overlap_s": 0.3,
                           "pulse_s": 0.2, "observe_s": 0.2}}
    ctrl = _make_ctrl(monkeypatch, kb, _FakeStateAnalyzer(), cfg)

    ctrl.start_spawn_guard()
    time.sleep(1.2)
    ctrl._sg_stop.set()
    assert _wait_done(ctrl)
    assert len(_presses(kb)) >= 2, \
        f"guard held instead of pulsing ({len(_presses(kb))} presses)"
    assert len(_releases(kb)) >= 2, "pulse releases never fired"


def test_fresh_telemetry_releases_guard(monkeypatch):
    """ADR 078 d2: an advancing telemetry timestamp means the aircraft
    exists — the guard releases without waiting for health confirm."""
    kb = _FakeKeyboard()
    analyzer = _FakeTelemetryStateAnalyzer()
    ctrl = _make_ctrl(monkeypatch, kb, analyzer)

    t0 = time.time()
    ctrl.start_spawn_guard()
    time.sleep(0.3)
    assert ctrl.is_spawn_guarding()
    analyzer.set_telemetry(1500.0, t0 + 1.0, fresh=True)   # HUD came back
    assert _wait_done(ctrl, timeout=2.0), \
        "guard did not release on fresh telemetry"
    assert time.time() - t0 < 3.0
    assert _releases(kb)


def test_stale_telemetry_does_not_release(monkeypatch):
    """A frozen timestamp (same value re-read) is not evidence of a spawn —
    only an ADVANCING timestamp releases."""
    kb = _FakeKeyboard()
    analyzer = _FakeTelemetryStateAnalyzer()
    t0 = time.time()
    analyzer.set_telemetry(1500.0, t0, fresh=True)   # fresh at guard START
    ctrl = _make_ctrl(monkeypatch, kb, analyzer)

    ctrl.start_spawn_guard()
    time.sleep(0.8)   # several poll ticks, timestamp never advances
    assert ctrl.is_spawn_guarding(), \
        "guard released on a frozen pre-death telemetry timestamp"
    ctrl._sg_stop.set()
    assert _wait_done(ctrl)
