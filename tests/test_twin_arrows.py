"""The F-5 Tiger's arrows ability: `q` only in a pursuit of a target under 3 km (ADR 243).

Operator, 2026-12-15, on the `v` screenshots of 04:18:31 and 04:19:26 (two red arrows
over a white one): "the special weapon should only activate when pursuing a target
that is less than 3km away". Under unknown_trigger it was tapped on every READY.
"""

from __future__ import annotations

import threading
import types
from pathlib import Path

import cv2
import pytest
import yaml

from tests.test_special_weapon import _Ctrl, _Stats
from wingman.config_schema import SPECIAL_WEAPON_TRIGGERS
from wingman.controller import Controller
from wingman.crop_region import load_crops
from wingman.special_weapon import (
    HOLD_TRIGGERS,
    TRIGGERS,
    pursuit_target_km,
    RingGeometry,
    glyph_iou,
    glyph_mask,
    load_glyph_template,
    resolve_profile,
)
from wingman.state import GameState

_ROOT = Path(__file__).parents[1]
_CFG = yaml.safe_load((_ROOT / "wingman" / "config.yaml").read_text(encoding="utf-8"))
_SW = _CFG["special_weapon"]
_FIXTURES = _ROOT / "tests" / "fixtures" / "twin_arrows"
_READY = (_FIXTURES / "ready_041831.png", _FIXTURES / "ready_041926.png")


# --- the row ------------------------------------------------------------------

def test_the_row_presses_it_in_a_pursuit_under_three_km():
    assert resolve_profile(None, "twin_arrows", _SW) == {
        "ability": "twin_arrows", "trigger": "pursuit_in_range", "max_range_km": 3.0}


def test_pursuit_in_range_is_a_tap_trigger_in_code_and_schema():
    assert "pursuit_in_range" in TRIGGERS
    assert "pursuit_in_range" in SPECIAL_WEAPON_TRIGGERS
    assert "pursuit_in_range" not in HOLD_TRIGGERS


# --- the tick handler ---------------------------------------------------------

class _Analyzer:
    game_state = GameState.GAME_BATTLE

    def __init__(self, ready=True, glyph="twin_arrows"):
        self.ready = ready
        self.glyph = glyph
        self.low_flares_event = threading.Event()
        self.no_missiles_event = threading.Event()
        self.presses = 0

    def special_weapon_ready(self):
        return self.ready

    def special_weapon_glyph(self):
        return self.glyph

    def get_ammo_flares(self):
        return 10

    def note_special_weapon_press(self):
        self.presses += 1


class _RangeCtrl(_Ctrl):
    """The controller as the tick handler sees it: no profile of the jet's own, and
    the pursuit state special_weapon.pursuit_target_km reads, with the pursued
    target's range (None: no pursuit, or no fresh reading)."""

    def __init__(self, km=None):
        super().__init__(None)
        self.km = km
        self._pursuing = threading.Event()
        self._pursuing.set()
        self._gun_cluster = (960.0, 600.0)
        self._gun_range_max_age_s = 1.5
        self._target_range = self

    def latest(self, cluster, max_age_s):
        if isinstance(self.km, Exception):
            raise self.km
        return None if self.km is None else types.SimpleNamespace(km=self.km)


def _handler(analyzer, ctrl, sw=_SW):
    from wingman.tick_handlers import AmmoEventsHandler

    return AmmoEventsHandler(analyzer, ctrl, {}, stats_tracker=_Stats(),
                             special_weapon_cfg=sw)


def test_ready_with_no_pursuit_presses_nothing():
    """The 04:07:32, 04:11:36 and 04:15:52 taps came with no pursuit at all."""
    ctrl = _RangeCtrl(km=None)
    h = _handler(_Analyzer(), ctrl)
    for _ in range(5):
        h.tick_events()
    assert ctrl.keys == []


@pytest.mark.parametrize("km", [3.0, 4.1, 5.5])
def test_a_target_at_three_km_or_further_presses_nothing(km):
    """04:12:04 (4.1 km) and 04:16:44 (5.5 km) were tapped; "less than 3km" is not."""
    ctrl = _RangeCtrl(km=km)
    h = _handler(_Analyzer(), ctrl)
    assert h.tick_special_weapon() is False
    assert ctrl.keys == []


@pytest.mark.parametrize("km", [0.2, 1.2, 2.9])
def test_a_target_under_three_km_taps_q(km, caplog):
    caplog.set_level("INFO", logger="wingman.tick_handlers")
    analyzer = _Analyzer()
    ctrl = _RangeCtrl(km=km)
    h = _handler(analyzer, ctrl)
    assert h.tick_special_weapon() is True
    assert ctrl.keys == ["q"]
    assert analyzer.presses == 1
    assert "twin_arrows: trigger pursuit_in_range at %.1f km" % km in caplog.text


def test_in_range_with_the_icon_not_ready_presses_nothing():
    ctrl = _RangeCtrl(km=1.0)
    h = _handler(_Analyzer(ready=False), ctrl)
    assert h.tick_special_weapon() is False
    assert ctrl.keys == []


def test_the_target_closing_into_range_presses_on_that_tick():
    ctrl = _RangeCtrl(km=4.0)
    h = _handler(_Analyzer(), ctrl)
    assert h.tick_special_weapon() is False
    ctrl.km = 2.5
    assert h.tick_special_weapon() is True
    assert ctrl.keys == ["q"]


def test_a_row_without_a_range_presses_nothing():
    sw = dict(_SW)
    sw["abilities"] = {"twin_arrows": {"glyph": "x.png", "trigger": "pursuit_in_range"}}
    ctrl = _RangeCtrl(km=0.5)
    h = _handler(_Analyzer(), ctrl, sw)
    assert h.tick_special_weapon() is False


def test_an_unreadable_controller_presses_nothing_and_raises_nothing():
    ctrl = _RangeCtrl(km=RuntimeError("no range"))
    h = _handler(_Analyzer(), ctrl)
    assert h.tick_special_weapon() is False
    assert ctrl.keys == []


# --- the controller's reading -------------------------------------------------

class _Ranges:
    def __init__(self, km):
        self.km = km
        self.asked = []

    def latest(self, cluster, max_age_s):
        self.asked.append((cluster, max_age_s))
        if self.km is None:
            return None
        return types.SimpleNamespace(km=self.km)


def _ctrl(pursuing=True, cluster=(900.0, 500.0), km=2.0, ranges=True):
    c = Controller.__new__(Controller)
    c._pursuing = threading.Event()
    if pursuing:
        c._pursuing.set()
    c._gun_cluster = cluster
    c._gun_range_max_age_s = 1.5
    c._target_range = _Ranges(km) if ranges else None
    return c


def test_the_pursued_targets_fresh_reading_is_its_range():
    c = _ctrl()
    assert pursuit_target_km(c) == 2.0
    assert c._target_range.asked == [((900.0, 500.0), 1.5)], \
        "the gun's own nameplate and freshness"


@pytest.mark.parametrize("kw", [{"pursuing": False}, {"cluster": None}, {"km": None},
                                {"ranges": False}],
                         ids=["no pursuit", "no target in view", "no fresh reading",
                              "no range reader"])
def test_no_range_without_a_pursued_target_read(kw):
    assert pursuit_target_km(_ctrl(**kw)) is None


# --- the glyph ----------------------------------------------------------------

def _box():
    return load_crops(_CFG["crops"])["SPECIAL_WEAPON"][:4]


def _template():
    path = _ROOT / _SW["abilities"]["twin_arrows"]["glyph"]
    if not path.exists():
        pytest.skip("glyph crop not on this machine (untracked)")
    return load_glyph_template(str(path), _box())


@pytest.mark.parametrize("shot", _READY, ids=lambda p: p.stem)
def test_the_screenshots_name_the_glyph(shot):
    template = _template()
    if not shot.exists():
        pytest.skip("screenshot not on this machine (untracked)")
    frame = cv2.imread(str(shot))
    g = RingGeometry(_box(), frame.shape, 16)
    assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) >= _SW["glyph_min_iou"]


def test_no_other_glyph_reads_as_this_one():
    template = _template()
    for other, row in _SW["abilities"].items():
        if other == "twin_arrows":
            continue
        other_t = load_glyph_template(str(_ROOT / row["glyph"]), _box())
        if other_t is not None:
            assert glyph_iou(other_t, template) < _SW["glyph_min_iou"], other
