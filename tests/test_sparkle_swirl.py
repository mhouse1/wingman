"""The Mirage 2000's sparkle ability: `q` held while a missile is inbound (ADR 234).

Operator, 2026-12-11, on the `v` screenshots of 18:18:26-18:19:20 (a crescent with
three sparkles): "the special weapon for this icon should only activate when incoming
missile is detected and it should be held down until incoming missile is no longer
detected". Under unknown_trigger it was tapped on every READY.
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
from wingman.config_schema import SPECIAL_WEAPON_TRIGGERS
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.crop_region import load_crops
from wingman.special_weapon import (
    HOLD_TRIGGERS,
    TRIGGERS,
    IncomingClearWatch,
    RingGeometry,
    glyph_iou,
    glyph_mask,
    load_glyph_template,
    resolve_profile,
    ring_sectors,
)
from wingman.state import GameState

_ROOT = Path(__file__).parents[1]
_CFG = yaml.safe_load((_ROOT / "wingman" / "config.yaml").read_text(encoding="utf-8"))
_SW = _CFG["special_weapon"]
_FIXTURES = _ROOT / "tests" / "fixtures" / "sparkle_swirl"
_READY = (_FIXTURES / "ready_181826.png", _FIXTURES / "ready_181920.png")
_ACTIVE = _FIXTURES / "active_181906.png"
_COOLDOWN = _FIXTURES / "cooldown_181828.png"


# --- the row ------------------------------------------------------------------

def test_the_row_holds_it_while_incoming():
    assert resolve_profile(None, "sparkle_swirl", _SW) == {
        "ability": "sparkle_swirl", "trigger": "hold_while_incoming"}


def test_hold_while_incoming_is_a_hold_trigger_in_code_and_schema():
    assert "hold_while_incoming" in TRIGGERS
    assert "hold_while_incoming" in HOLD_TRIGGERS
    assert "hold_while_incoming" in SPECIAL_WEAPON_TRIGGERS


# --- when the warning has gone ------------------------------------------------

def test_two_empty_passes_in_a_row_say_the_warning_has_gone():
    w = IncomingClearWatch(2)
    # Pass at 10.0 saw the warning (sighting 10.2, written after the pass began).
    assert w.observe(10.0, 10.2) is False
    assert w.observe(11.5, 10.2) is False, "one empty pass is not enough"
    assert w.observe(13.0, 10.2) is True


def test_a_pass_counts_once_however_often_it_is_asked():
    w = IncomingClearWatch(2)
    for _ in range(50):
        assert w.observe(11.5, 10.2) is False


def test_a_new_sighting_starts_the_count_again():
    w = IncomingClearWatch(2)
    assert w.observe(11.5, 10.2) is False
    # The pass at 13.0 saw it again: one missed pass inside an alert.
    assert w.observe(13.0, 13.2) is False
    assert w.observe(14.5, 13.2) is False
    assert w.observe(16.0, 13.2) is True


def test_one_pass_setting():
    w = IncomingClearWatch(1)
    assert w.observe(10.0, 10.2) is False
    assert w.observe(11.5, 10.2) is True


# --- the tick handler ---------------------------------------------------------

class _Analyzer:
    """The incoming detector as the tick handler reads it: one pass every 1.5 s,
    each with a start time, and the warning's last sighting."""

    game_state = GameState.GAME_BATTLE

    def __init__(self, ready=True, glyph="sparkle_swirl"):
        self.ready = ready
        self.glyph = glyph
        self.low_flares_event = threading.Event()
        self.no_missiles_event = threading.Event()
        self.pass_ts = 0.0
        self.seen_ts = 0.0
        self.lock_warning = False
        self.flares = 10

    def detection_pass(self, sees: bool, lock_warning: bool = False):
        self.pass_ts = (self.pass_ts or 100.0) + 1.5
        if sees:
            self.seen_ts = self.pass_ts + 0.2
            self.lock_warning = lock_warning

    def get_incoming_cache_timestamp(self):
        return self.pass_ts

    def incoming_last_seen_ts(self):
        return self.seen_ts

    def incoming_is_lock_warning(self):
        return self.lock_warning

    def get_incoming_cache_result(self):
        return (False, None, None)

    def special_weapon_ready(self):
        return self.ready

    def special_weapon_glyph(self):
        return self.glyph

    def get_ammo_flares(self):
        return self.flares

    def get_afterburner_fuel_reading(self):
        return (100, 1.0)

    def note_special_weapon_press(self):
        pass


def _handler(analyzer, sw_cfg=_SW):
    from tests.test_special_weapon import _Stats
    from wingman.tick_handlers import AmmoEventsHandler

    ctrl = _HoldCtrl()
    h = AmmoEventsHandler(analyzer, ctrl, {}, stats_tracker=_Stats(),
                          special_weapon_cfg=sw_cfg)
    return h, ctrl


def test_ready_with_no_missile_presses_nothing():
    """The operator's "only when incoming missile is detected": READY alone, which
    unknown_trigger tapped, now presses nothing."""
    a = _Analyzer()
    h, ctrl = _handler(a)
    for _ in range(5):
        a.detection_pass(sees=False)
        h.tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


def test_an_incoming_alert_holds_q_until_two_passes_miss_the_warning():
    a = _Analyzer()
    h, ctrl = _handler(a)
    a.detection_pass(sees=True)
    assert h.tick_special_weapon(incoming_edge=True) is True
    assert ctrl.keys == [], "held, not tapped"
    assert len(ctrl.holds) == 1
    until, max_s, label, _cap = ctrl.holds[0]
    assert max_s == _SW["hold_max_s"]
    assert label == "special_weapon_sparkle_swirl"
    assert until() is None
    a.detection_pass(sees=True)
    assert until() is None, "the warning is still up"
    a.detection_pass(sees=False)
    assert until() is None, "one missed pass does not let go"
    a.detection_pass(sees=True)
    a.detection_pass(sees=False)
    assert until() is None
    a.detection_pass(sees=False)
    assert until() == "no incoming for 2 passes"


def test_the_alert_ends_with_the_hold():
    """The hold's release ends the alert: the next tick, the icon READY again, starts
    no second hold off the alert that is over."""
    a = _Analyzer()
    h, ctrl = _handler(a)
    a.detection_pass(sees=True)
    h.tick_special_weapon(incoming_edge=True)
    until = ctrl.holds[0][0]
    for _ in range(2):
        # The hold's thread asks every 0.05 s, so it sees every pass.
        a.detection_pass(sees=False)
        result = until()
    assert result
    h.tick_events()
    assert len(ctrl.holds) == 1


def test_a_lock_warning_alone_holds_nothing():
    """ADR 201: LOCK WARNING is a lock, not a missile in the air."""
    a = _Analyzer()
    h, ctrl = _handler(a)
    a.detection_pass(sees=True, lock_warning=True)
    assert h.tick_special_weapon(incoming_edge=True) is False
    h.tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


def test_an_icon_that_comes_ready_during_the_alert_is_still_held():
    a = _Analyzer(ready=False)
    h, ctrl = _handler(a)
    a.detection_pass(sees=True)
    assert h.tick_special_weapon(incoming_edge=True) is False
    a.detection_pass(sees=True)
    a.ready = True
    h.tick_events()
    assert len(ctrl.holds) == 1


def test_an_icon_that_comes_ready_after_the_warning_has_gone_is_not_held():
    a = _Analyzer(ready=False)
    h, ctrl = _handler(a)
    a.detection_pass(sees=True)
    h.tick_special_weapon(incoming_edge=True)
    for _ in range(2):
        a.detection_pass(sees=False)
        h.tick_events()
    a.ready = True
    a.detection_pass(sees=False)
    h.tick_events()
    assert ctrl.holds == []


def test_no_second_hold_while_one_is_held():
    a = _Analyzer()
    h, ctrl = _handler(a)
    ctrl.active = True
    a.detection_pass(sees=True)
    assert h.tick_special_weapon(incoming_edge=True) is False
    assert ctrl.holds == []


def test_the_flare_burst_starts_the_hold():
    """The alert reaches the ability through the flare handler, as `incoming` does."""
    a = _Analyzer()
    h, ctrl = _handler(a)
    a.detection_pass(sees=True)
    a.get_incoming_cache_result = lambda: (True, 1.0, "template")
    a.get_incoming_latency_marks = lambda: (0.0, 0.0, 0.0)
    assert h.deploy_flares_on_new_incoming() is True
    assert len(ctrl.holds) == 1


def test_low_flares_spend_no_q_on_this_jet():
    """A jet with a special weapon of its own reloads no flares on `q` (ADR 173 D5);
    the Mirage's 18:15:52 reload press came before its glyph had a row."""
    a = _Analyzer()
    a.flares = 1
    h, ctrl = _handler(a)
    a.low_flares_event.set()
    h.handle_low_flares()
    assert "reload" not in ctrl.keys


# --- the controller's hold ----------------------------------------------------

def test_the_controller_lets_go_when_the_warning_has_gone(monkeypatch, caplog):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    ctrl = Controller(
        (0, 0, 1920, 1200),
        analyzer=types.SimpleNamespace(game_state=GameState.GAME_BATTLE),
        exit_event=threading.Event(),
        config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True),
    )
    gone = threading.Event()
    with caplog.at_level("INFO", logger="wingman.controller"):
        assert ctrl.hold_special_weapon(
            lambda: "no incoming for 2 passes" if gone.is_set() else None, 30.0)
        time.sleep(0.2)
        assert ctrl.special_hold_active(), "held while the warning is up"
        gone.set()
        deadline = time.time() + 3.0
        while ctrl.special_hold_active() and time.time() < deadline:
            time.sleep(0.01)
    assert not ctrl.special_hold_active()
    intents = [i["action_type"] for i in ctrl.get_action_intents() if i.get("key") == "q"]
    assert intents == ["key_press", "key_release"]
    assert "Special weapon released (no incoming for 2 passes" in caplog.text


# --- the glyph ----------------------------------------------------------------

def _box():
    return load_crops(_CFG["crops"])["SPECIAL_WEAPON"][:4]


def _template():
    path = _ROOT / _SW["abilities"]["sparkle_swirl"]["glyph"]
    if not path.exists():
        pytest.skip("glyph crop not on this machine (untracked)")
    return load_glyph_template(str(path), _box())


@pytest.mark.parametrize("shot", _READY, ids=lambda p: p.stem)
def test_the_ready_screenshots_name_the_glyph(shot):
    if not shot.exists():
        pytest.skip("screenshot not on this machine (untracked)")
    template = _template()
    frame = cv2.imread(str(shot))
    g = RingGeometry(_box(), frame.shape, 16)
    assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) >= _SW["glyph_min_iou"]


def test_no_other_glyph_reads_as_this_one():
    template = _template()
    for other, row in _SW["abilities"].items():
        if other == "sparkle_swirl":
            continue
        other_t = load_glyph_template(str(_ROOT / row["glyph"]), _box())
        if other_t is not None:
            assert glyph_iou(other_t, template) < _SW["glyph_min_iou"], other


def test_the_active_and_cooldown_icons_name_no_glyph():
    """Just after a press the glyph turns gold (18:19:06) and the disc shows the
    seconds left (18:18:28): neither names the ability, so neither replaces it."""
    template = _template()
    for shot in (_ACTIVE, _COOLDOWN):
        if not shot.exists():
            pytest.skip("screenshot not on this machine (untracked)")
        frame = cv2.imread(str(shot))
        g = RingGeometry(_box(), frame.shape, 16)
        assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) < 0.5, shot.stem


def test_the_cooldown_icon_reads_no_ring():
    if not _COOLDOWN.exists():
        pytest.skip("screenshot not on this machine (untracked)")
    frame = cv2.imread(str(_COOLDOWN))
    g = RingGeometry(_box(), frame.shape, 16)
    thresholds = {k: _SW[k] for k in ("min_value", "max_saturation",
                                      "inside_margin", "outside_margin")}
    lit, _covered = ring_sectors(frame, g, **thresholds)
    assert lit < _SW["min_lit_sectors"]
