"""The Lightning F.53's boost, `q` held for 4 s (ADR 207).

Operator, 2026-11-30, on the `v` screenshot of 19:36:30 (a jet climbing on a plume):
"the special ability ... should be held down for 4 seconds". Under unknown_trigger it
was tapped for 0.1 s.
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
from tests.test_special_weapon import _Ctrl, _Stats
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.crop_region import load_crops
from wingman.special_weapon import (
    HOLD_TRIGGERS,
    TRIGGERS,
    RingGeometry,
    abilities,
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
_FIXTURES = _ROOT / "tests" / "fixtures" / "vertical_boost"
_READY = _FIXTURES / "ready_193630.png"
_ACTIVE = _FIXTURES / "active_193801.png"


# --- the row ------------------------------------------------------------------

def test_the_row_holds_it_for_four_seconds():
    assert resolve_profile(None, "vertical_boost", _SW) == {
        "ability": "vertical_boost", "trigger": "hold_for", "hold_s": 4.0}


def test_hold_for_is_a_hold_trigger():
    assert "hold_for" in TRIGGERS and "hold_for" in HOLD_TRIGGERS


def test_every_hold_for_row_names_its_length():
    """The schema cannot require `hold_s` only for hold_for, and a row without it
    holds nothing, so the shipped table is checked here."""
    for name, row in abilities(_SW).items():
        if row.get("trigger") == "hold_for":
            assert row.get("hold_s"), name
    profiles = _CFG["jet_profile"]["profiles"]
    assert profiles, "the jet profiles moved"
    for name, jet in profiles.items():
        sw = (jet or {}).get("special_weapon") or {}
        if sw.get("trigger") == "hold_for":
            assert sw.get("hold_s"), name


# --- the tick handler ---------------------------------------------------------

class _Analyzer:
    game_state = GameState.GAME_BATTLE

    def __init__(self, ready=True, glyph="vertical_boost"):
        self.ready = ready
        self.glyph = glyph
        self.low_flares_event = threading.Event()
        self.no_missiles_event = threading.Event()

    def get_afterburner_fuel_reading(self):
        return (100, 1.0)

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

    def note_special_weapon_press(self):
        pass


class _HoldCtrl(_Ctrl):
    def __init__(self):
        super().__init__(None)
        self.holds = []
        self.active = False

    def special_hold_active(self):
        return self.active

    def hold_special_weapon(self, until, max_s, label="", cap_reason="cap"):
        self.holds.append((until, max_s, label, cap_reason))
        return True


def _handler(analyzer, sw_cfg=_SW):
    from wingman.tick_handlers import AmmoEventsHandler

    ctrl = _HoldCtrl()
    h = AmmoEventsHandler(analyzer, ctrl, {}, stats_tracker=_Stats(),
                          special_weapon_cfg=sw_cfg)
    return h, ctrl


def test_ready_holds_q_for_four_seconds_rather_than_tapping_it():
    h, ctrl = _handler(_Analyzer())
    h.tick_events()
    assert ctrl.keys == [], "no tap"
    assert len(ctrl.holds) == 1
    until, max_s, label, cap_reason = ctrl.holds[0]
    assert max_s == 4.0
    assert until() is None, "only the time lets go"
    assert label == "special_weapon_vertical_boost"
    assert cap_reason == "held for 4 s"


def test_no_hold_with_the_icon_not_ready():
    for ready in (False, None):
        h, ctrl = _handler(_Analyzer(ready=ready))
        h.tick_events()
        assert ctrl.holds == [] and ctrl.keys == [], ready


def test_no_second_hold_while_one_is_held():
    h, ctrl = _handler(_Analyzer())
    ctrl.active = True
    h.tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


def test_a_row_without_its_length_holds_nothing():
    sw = dict(_SW)
    sw["abilities"] = {"vertical_boost": {"glyph": "x.png", "trigger": "hold_for"}}
    h, ctrl = _handler(_Analyzer(), sw)
    h.tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


# --- the controller's hold ----------------------------------------------------

def _real_ctrl(monkeypatch):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    return Controller(
        (0, 0, 1920, 1200),
        analyzer=types.SimpleNamespace(game_state=GameState.GAME_BATTLE),
        exit_event=threading.Event(),
        config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True),
    )


def test_the_controller_lets_go_at_the_length_and_names_it(monkeypatch, caplog):
    ctrl = _real_ctrl(monkeypatch)
    with caplog.at_level("INFO", logger="wingman.controller"):
        started = time.time()
        assert ctrl.hold_special_weapon(lambda: None, 0.3, cap_reason="held for 0.3 s")
        deadline = started + 3.0
        while ctrl.special_hold_active() and time.time() < deadline:
            time.sleep(0.01)
        held = time.time() - started
    assert not ctrl.special_hold_active()
    assert held >= 0.3
    intents = [i["action_type"] for i in ctrl.get_action_intents() if i.get("key") == "q"]
    assert intents == ["key_press", "key_release"]
    assert "Special weapon released (held for 0.3 s" in caplog.text


# --- the glyph ----------------------------------------------------------------

def _box():
    return load_crops(_CFG["crops"])["SPECIAL_WEAPON"][:4]


def test_the_screenshot_names_the_glyph():
    path = _ROOT / _SW["abilities"]["vertical_boost"]["glyph"]
    if not _READY.exists() or not path.exists():
        pytest.skip("screenshot or glyph crop not on this machine (both untracked)")
    box = _box()
    frame = cv2.imread(str(_READY))
    g = RingGeometry(box, frame.shape, 16)
    template = load_glyph_template(str(path), box)
    assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) >= _SW["glyph_min_iou"]
    for other, row in _SW["abilities"].items():
        if other == "vertical_boost":
            continue
        other_t = load_glyph_template(str(_ROOT / row["glyph"]), box)
        if other_t is not None:
            assert glyph_iou(other_t, template) < _SW["glyph_min_iou"], other


def test_the_active_boost_reads_no_ring():
    """With the boost running the glyph turns gold and the ring goes, so the icon
    leaves READY and the hold is not started again."""
    if not _ACTIVE.exists():
        pytest.skip("screenshot not on this machine (untracked)")
    frame = cv2.imread(str(_ACTIVE))
    g = RingGeometry(_box(), frame.shape, 16)
    thresholds = {k: _SW[k] for k in ("min_value", "max_saturation",
                                      "inside_margin", "outside_margin")}
    lit, _covered = ring_sectors(frame, g, **thresholds)
    assert lit < _SW["min_lit_sectors"]
