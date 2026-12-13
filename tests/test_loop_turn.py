"""The SU-47's loop ability: `q` held only alongside a flight control key (ADR 239).

Operator, 2026-12-13, on the `v` screenshots of 14:36:14-14:38:07 (a looping arrow):
"the 'q' special weapon when its this new icon should be only activated by holding
the 'q' button when holding down any flight control key". Under unknown_trigger it
was tapped alone on every READY, and each tap emptied the ring.
"""

from __future__ import annotations

import threading
import time
import types
from pathlib import Path

import cv2
import pytest
import yaml

import wingman.controller as controller_module
from tests.test_vertical_boost import _HoldCtrl
from wingman.actuator import Actuator
from wingman.config_schema import SPECIAL_WEAPON_TRIGGERS
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.crop_region import load_crops
from wingman.keybindings import (
    FLIGHT_CONTROL_KEYS,
    NOSE_UP_KEY,
    ROLL_RIGHT_KEY,
    SPECIAL_ABILITY,
)
from wingman.special_weapon import (
    HOLD_TRIGGERS,
    TRIGGERS,
    RingGeometry,
    glyph_iou,
    glyph_mask,
    hold_alongside,
    load_glyph_template,
    resolve_profile,
    ring_sectors,
)
from wingman.state import GameState

_ROOT = Path(__file__).parents[1]
_CFG = yaml.safe_load((_ROOT / "wingman" / "config.yaml").read_text(encoding="utf-8"))
_SW = _CFG["special_weapon"]
_FIXTURES = _ROOT / "tests" / "fixtures" / "loop_turn"
_READY = (_FIXTURES / "ready_143614.png", _FIXTURES / "ready_143749.png")
_COOLDOWN = _FIXTURES / "cooldown_143807.png"
Q = SPECIAL_ABILITY


# --- the row ------------------------------------------------------------------

def test_the_row_holds_it_while_steering():
    assert resolve_profile(None, "loop_turn", _SW) == {
        "ability": "loop_turn", "trigger": "hold_while_steering"}


def test_hold_while_steering_is_a_hold_trigger_in_code_and_schema():
    assert "hold_while_steering" in TRIGGERS
    assert "hold_while_steering" in HOLD_TRIGGERS
    assert "hold_while_steering" in SPECIAL_WEAPON_TRIGGERS


def test_its_partners_are_the_four_flight_control_keys():
    assert set(hold_alongside("hold_while_steering")) == {"i", "k", "j", "l"}
    assert ";" not in FLIGHT_CONTROL_KEYS, "the barrel roll is not a flight control key"
    for other in HOLD_TRIGGERS:
        if other != "hold_while_steering":
            assert hold_alongside(other) is None, other


# --- the tick handler ---------------------------------------------------------

class _Analyzer:
    game_state = GameState.GAME_BATTLE

    def __init__(self, ready=True, glyph="loop_turn"):
        self.ready = ready
        self.glyph = glyph
        self.low_flares_event = threading.Event()
        self.no_missiles_event = threading.Event()

    def special_weapon_ready(self):
        return self.ready

    def special_weapon_glyph(self):
        return self.glyph

    def get_ammo_flares(self):
        return 10

    def get_incoming_cache_result(self):
        return (False, None, None)

    def get_incoming_cache_timestamp(self):
        return 0.0

    def incoming_last_seen_ts(self):
        return 0.0

    def get_afterburner_fuel_reading(self):
        return (100, 1.0)

    def note_special_weapon_press(self):
        pass


class _SteerCtrl(_HoldCtrl):
    """The controller as the tick handler sees it, with the flight keys it holds."""

    def __init__(self, flight=()):
        super().__init__()
        self.flight = tuple(flight)

    def flight_keys_held(self):
        return self.flight

    def hold_special_weapon(self, until, max_s, label="", cap_reason="cap",
                            alongside=None):
        self.holds.append((until, max_s, label, cap_reason, alongside))
        return True


def _handler(analyzer, ctrl):
    from tests.test_special_weapon import _Stats
    from wingman.tick_handlers import AmmoEventsHandler

    return AmmoEventsHandler(analyzer, ctrl, {}, stats_tracker=_Stats(),
                             special_weapon_cfg=_SW)


def test_ready_with_no_flight_key_held_presses_nothing():
    """The operator's "only ... when holding down any flight control key": READY
    alone, which unknown_trigger tapped, now presses nothing."""
    ctrl = _SteerCtrl()
    h = _handler(_Analyzer(), ctrl)
    for _ in range(5):
        h.tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


@pytest.mark.parametrize("key", FLIGHT_CONTROL_KEYS)
def test_ready_with_a_flight_key_held_holds_q_alongside_the_flight_keys(key):
    ctrl = _SteerCtrl(flight=(key,))
    h = _handler(_Analyzer(), ctrl)
    assert h.tick_special_weapon() is True
    assert ctrl.keys == [], "held, not tapped"
    assert len(ctrl.holds) == 1
    until, max_s, label, _cap, alongside = ctrl.holds[0]
    assert alongside == FLIGHT_CONTROL_KEYS
    assert label == "special_weapon_loop_turn"
    assert max_s == _SW["hold_max_s"]
    assert until() is None, "the flight keys, not the plan, let go"


def test_no_hold_with_the_icon_not_ready():
    for ready in (False, None):
        ctrl = _SteerCtrl(flight=(NOSE_UP_KEY,))
        _handler(_Analyzer(ready=ready), ctrl).tick_events()
        assert ctrl.holds == [] and ctrl.keys == [], ready


def test_no_second_hold_while_one_is_held():
    ctrl = _SteerCtrl(flight=(NOSE_UP_KEY,))
    ctrl.active = True
    assert _handler(_Analyzer(), ctrl).tick_special_weapon() is False
    assert ctrl.holds == []


def test_an_unreadable_controller_holds_nothing_and_raises_nothing():
    ctrl = _SteerCtrl()

    def _broken():
        raise RuntimeError("no actuator")

    ctrl.flight_keys_held = _broken
    assert _handler(_Analyzer(), ctrl).tick_special_weapon() is False
    assert ctrl.holds == [] and ctrl.keys == []


# --- the Actuator's companion rule ---------------------------------------------

class _Kb:
    def __init__(self, fail_release=()):
        self.events = []
        self._fail = set(fail_release)

    def press(self, key):
        self.events.append(("press", key))

    def release(self, key):
        self.events.append(("release", key))
        if key in self._fail:
            raise OSError("XTest release failed")

    def press_and_release(self, key):
        self.events.append(("tap", key))


def _act(kb):
    return Actuator(lambda: kb, lambda _what: True, leased_keys=FLIGHT_CONTROL_KEYS)


def test_q_does_not_go_down_with_no_flight_key_down():
    kb = _Kb()
    act = _act(kb)
    assert act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True) is False
    assert kb.events == [] and act.held() == {}


def test_q_goes_up_before_the_last_flight_key():
    kb = _Kb()
    act = _act(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    assert act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True) is True
    act.release(ROLL_RIGHT_KEY, "tracking_roll")
    assert kb.events == [("press", "l"), ("press", Q), ("release", Q), ("release", "l")]
    assert act.held() == {}


def test_q_stays_down_while_another_flight_key_is_down():
    kb = _Kb()
    act = _act(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    act.press(NOSE_UP_KEY, "climb", focus_gate=True)
    act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True)
    act.release(ROLL_RIGHT_KEY, "tracking_roll")
    assert Q in act.held(), "the nose-up is still down"
    act.release(NOSE_UP_KEY, "climb")
    assert kb.events[-2:] == [("release", Q), ("release", "i")]


def test_q_stays_down_while_another_owner_holds_the_same_flight_key():
    kb = _Kb()
    act = _act(kb)
    act.press(NOSE_UP_KEY, "climb", focus_gate=True)
    act.press(NOSE_UP_KEY, "spawn_guard", focus_gate=True)
    act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True)
    act.release(NOSE_UP_KEY, "climb")
    assert ("release", Q) not in kb.events
    act.release(NOSE_UP_KEY, "spawn_guard")
    assert kb.events[-2:] == [("release", Q), ("release", "i")]


def test_q_released_by_its_owner_is_no_longer_a_companion():
    kb = _Kb()
    act = _act(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True)
    act.release(Q, "special")
    act.release(ROLL_RIGHT_KEY, "tracking_roll")
    assert kb.events == [("press", "l"), ("press", Q), ("release", Q), ("release", "l")]


def test_release_all_forgets_the_companion():
    kb = _Kb()
    act = _act(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True)
    act.release_all((Q, ROLL_RIGHT_KEY), "test", "latched")
    kb.events.clear()
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    act.release(ROLL_RIGHT_KEY, "tracking_roll")
    assert kb.events == [("press", "l"), ("release", "l")]


def test_a_failed_q_release_still_lets_the_flight_key_go(caplog):
    kb = _Kb(fail_release=(Q,))
    act = _act(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True)
    with caplog.at_level("ERROR", logger="wingman.actuator"):
        act.release(ROLL_RIGHT_KEY, "tracking_roll")
    assert kb.events[-1] == ("release", "l")
    assert "companion 'q' failed" in caplog.text


def test_a_vetoed_or_focus_refused_press_presses_nothing():
    kb = _Kb()
    act = _act(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=True)
    act.set_press_veto(lambda key, _owner: "manual takeover" if key == Q else None)
    assert act.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS, focus_gate=True) is False
    act.set_press_veto(None)
    refusing = Actuator(lambda: kb, lambda _what: False, leased_keys=FLIGHT_CONTROL_KEYS)
    assert refusing.press_alongside(Q, "special", FLIGHT_CONTROL_KEYS,
                                    focus_gate=True) is False
    assert ("press", Q) not in kb.events


# --- the controller's hold ----------------------------------------------------

def _wait(cond, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _controller(monkeypatch, kb):
    monkeypatch.setattr(controller_module, "keyboard_module", kb)
    return Controller(
        (0, 0, 1920, 1200),
        analyzer=types.SimpleNamespace(game_state=GameState.GAME_BATTLE),
        exit_event=threading.Event(),
        config=ControllerConfig(disable_hotkeys=True),
    )


def test_the_hold_ends_when_the_last_flight_key_goes_up(monkeypatch, caplog):
    kb = _Kb()
    ctrl = _controller(monkeypatch, kb)
    act = controller_module._actuator
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=False)
    try:
        assert ctrl.flight_keys_held() == (ROLL_RIGHT_KEY,)
        with caplog.at_level("INFO", logger="wingman.controller"):
            assert ctrl.hold_special_weapon(lambda: None, 30.0, label="special_weapon_loop_turn",
                                            alongside=FLIGHT_CONTROL_KEYS)
            assert _wait(lambda: ("press", Q) in kb.events)
            time.sleep(0.15)
            assert ctrl.special_hold_active(), "held while the roll key is down"
            act.release(ROLL_RIGHT_KEY, "tracking_roll")
            assert _wait(lambda: not ctrl.special_hold_active())
    finally:
        act.release(ROLL_RIGHT_KEY, "tracking_roll")
    order = [e for e in kb.events if e[1] in (Q, "l")]
    assert order[:4] == [("press", "l"), ("press", Q), ("release", Q), ("release", "l")]
    assert ctrl.flight_keys_held() == ()
    assert "Special weapon released (flight keys up" in caplog.text


def test_the_hold_presses_nothing_with_no_flight_key_down(monkeypatch, caplog):
    kb = _Kb()
    ctrl = _controller(monkeypatch, kb)
    with caplog.at_level("INFO", logger="wingman.controller"):
        assert ctrl.hold_special_weapon(lambda: None, 30.0, label="special_weapon_loop_turn",
                                        alongside=FLIGHT_CONTROL_KEYS)
        assert _wait(lambda: not ctrl.special_hold_active())
    assert ("press", Q) not in kb.events
    assert "Special weapon released (flight keys up" in caplog.text


# --- the glyph ----------------------------------------------------------------

def _box():
    return load_crops(_CFG["crops"])["SPECIAL_WEAPON"][:4]


def _template():
    path = _ROOT / _SW["abilities"]["loop_turn"]["glyph"]
    if not path.exists():
        pytest.skip("glyph crop not on this machine (untracked)")
    return load_glyph_template(str(path), _box())


def _frame(shot):
    if not shot.exists():
        pytest.skip("screenshot not on this machine (untracked)")
    return cv2.imread(str(shot))


@pytest.mark.parametrize("shot", _READY, ids=lambda p: p.stem)
def test_the_ready_screenshots_name_the_glyph(shot):
    """14:37:49 has the red target circle across the ring, and still names it."""
    template = _template()
    frame = _frame(shot)
    g = RingGeometry(_box(), frame.shape, 16)
    assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) >= _SW["glyph_min_iou"]


def test_no_other_glyph_reads_as_this_one():
    template = _template()
    for other, row in _SW["abilities"].items():
        if other == "loop_turn":
            continue
        other_t = load_glyph_template(str(_ROOT / row["glyph"]), _box())
        if other_t is not None:
            assert glyph_iou(other_t, template) < _SW["glyph_min_iou"], other


def test_the_cooldown_icon_names_no_glyph_and_reads_no_ring():
    """14:38:07, two seconds left after the operator's hold: the disc shows the
    count, which names no ability and lights no ring."""
    template = _template()
    frame = _frame(_COOLDOWN)
    g = RingGeometry(_box(), frame.shape, 16)
    assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) < 0.5
    thresholds = {k: _SW[k] for k in ("min_value", "max_saturation",
                                      "inside_margin", "outside_margin")}
    lit, _covered = ring_sectors(frame, g, **thresholds)
    assert lit < _SW["min_lit_sectors"]
