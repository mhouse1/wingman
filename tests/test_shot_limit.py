"""At most three missiles in one hold of `q`, two at a target at half health (ADR 277).

Operator, 2026-12-28, after the YF-23's six-missile rack emptied in one hold: "limit it to
3 missiles per hold if enemy health is 100% and 2 missiles if health is 50%".
"""

from __future__ import annotations

import threading
import time
import types
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

import wingman.controller as controller_module
from tests.test_curving_missiles import _ROW, _Analyzer, _PursuitCtrl
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.shot_hold import ShotHold
from wingman.special_weapon import ShotGate, special_hold_plan
from wingman.target_health import read_health
from wingman.target_range import RangeReading, TargetRangeReader

_ROOT = Path(__file__).parents[1]
_SW = yaml.safe_load((_ROOT / "wingman" / "config.yaml").read_text(encoding="utf-8"))["special_weapon"]
_PLATES = _ROOT / "tests" / "fixtures" / "target_health"


# --- the limit ----------------------------------------------------------------

class _Game:
    """The panel, the taps and the count as they were on 2026-12-28: `f` tapped every
    `tap_s`, a missile gone with a tap once `gap_s` has passed since the last, the count
    read every 1.5 s off a picture `lag_s` old."""

    def __init__(self, *, health=1.0, tap_s=0.5, gap_s=1.2, lag_s=0.6, missiles=6, phase=0.0,
                 lock_at=0.0, unread=(), **over):
        self.hold = ShotHold(0.0, **{"s_per_km": 1.0, "target_memory_s": 5.0,
                                     "unread_km": 3.0, "wait_max_s": 30.0, "shots": 3,
                                     "shots_half": 2, **over})
        self.health, self.missiles = health, missiles
        self.tap_s, self.gap_s, self.lag_s, self.phase = tap_s, gap_s, lag_s, phase
        self.lock_at, self.unread, self.passes = lock_at, unread, 0
        self.launches, self.taps = [], 0

    def fly(self, seconds=25.0, km=9.0):
        """Missiles gone by the time `q` goes up, or in `seconds`."""
        count, seq, next_tap = self.missiles, 0, 0.0
        for i in range(int(seconds * 20)):
            now = i * 0.05
            if (now + self.phase) % 1.5 < 0.05:
                self.passes += 1
                if self.passes not in self.unread:
                    count = self.missiles - sum(t <= now - self.lag_s for t in self.launches)
                    seq += 1
            if self.hold.observe(now, tracked=True, km=km, missiles=count,
                                 health=self.health, read_seq=seq):
                break
            if now >= next_tap:
                next_tap = now + self.tap_s
                if self.hold.may_fire(now):
                    self.taps += 1
                    if now >= self.lock_at and len(self.launches) < self.missiles and (
                            not self.launches or now - self.launches[-1] >= self.gap_s):
                        self.launches.append(now)
        return len(self.launches)


@pytest.mark.parametrize("phase", [0.0, 0.4, 0.8, 1.2])
@pytest.mark.parametrize("tap_s", [0.3, 0.5, 0.7])
@pytest.mark.parametrize("health, missiles", [(1.0, 3), (0.75, 3), (0.5, 2), (0.2, 2), (None, 3)])
def test_exactly_the_limit_goes_whatever_the_timing(health, missiles, tap_s, phase):
    for gap_s in (0.9, 1.0, 1.2, 1.4):
        for lag_s in (0.4, 0.7, 1.0):
            game = _Game(health=health, tap_s=tap_s, phase=phase, gap_s=gap_s, lag_s=lag_s)
            assert game.fly() == missiles, (gap_s, lag_s)


@pytest.mark.parametrize("unread", [(2,), (2, 3), (2, 3, 4), (3, 4), (4, 5)])
def test_counts_that_cannot_be_read_do_not_let_more_go(unread):
    """03:07:21: the panel's "1" was not read, and the next count was two down."""
    for phase in (0.0, 0.5, 1.0):
        assert _Game(unread=unread, phase=phase).fly() == 3, phase


def test_without_the_uncounted_taps_the_count_would_let_a_fourth_go():
    """The count alone is up to two missiles behind: stopping when it shows three down
    is too late."""
    game = _Game()
    game.hold._shots_allowed = lambda: (None, "")
    game.fly(seconds=4.8)
    assert len(game.launches) >= 4


def test_taps_that_let_nothing_go_do_not_use_up_the_limit():
    """No lock for 8 s: the taps go on, and three missiles still follow."""
    game = _Game(lock_at=8.0)
    assert game.fly() == 3
    assert game.launches[0] < 9.6


def test_two_missiles_left_both_go():
    assert _Game(missiles=2).fly() == 2


def test_a_row_with_no_limit_empties_the_rack():
    assert _Game(shots=None, shots_half=None).fly() == 6


def test_the_health_before_the_first_shot_sets_the_limit(caplog):
    """The first missile taking it to half does not cut the hold to two."""
    caplog.set_level("INFO", logger="wingman.shot_hold")
    h = _Game().hold
    look = dict(tracked=True, km=2.0)
    h.observe(0.0, missiles=6, health=1.0, read_seq=1, **look)
    h.observe(2.0, missiles=5, health=1.0, read_seq=2, **look)
    h.observe(3.5, missiles=4, health=0.5, read_seq=3, **look)
    assert h.may_fire(3.6) is True
    h.observe(5.0, missiles=3, health=0.1, read_seq=4, **look)
    assert h.may_fire(5.1) is False
    assert "3 missiles gone at a target with 100% health, no more this hold" in caplog.text
    assert h.may_fire(5.2) is False and caplog.text.count("no more this hold") == 1


def test_a_health_read_too_long_ago_counts_as_unread():
    h = _Game().hold
    h.observe(0.0, tracked=True, km=2.0, missiles=6, health=0.4, read_seq=1)
    h.observe(5.5, tracked=True, km=2.0, missiles=6, read_seq=2)
    assert h._shots_allowed() == (3, "health unread")


def test_a_hold_that_is_over_limits_nothing():
    """Takeover and leaving battle end the hold from outside: nobody looks any more."""
    h = _Game().hold
    h.observe(0.0, tracked=True, km=2.0, missiles=6, health=0.4, read_seq=1)
    h.observe(1.5, tracked=True, km=2.0, missiles=4, health=0.4, read_seq=2)
    assert h.may_fire(1.6) is False
    assert h.may_fire(2.1) is True


# --- through the controller ---------------------------------------------------

def test_the_controller_taps_f_only_inside_the_limit(monkeypatch):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    analyzer = _Analyzer()
    ctrl = Controller((0, 0, 1920, 1200), analyzer=analyzer, exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True))
    presses = []
    monkeypatch.setattr(ctrl, "_execute_key_press", lambda key, **kw: presses.append(key))
    ctrl.fire_active_weapon()
    assert presses == ["f"], "no hold, no limit"
    pursuit = _PursuitCtrl(km=1.0)
    pursuit.health, pursuit.shot_gate = 0.5, ctrl.shot_gate
    until, _max_s, _cap = special_hold_plan("hold_until_shot", _ROW, analyzer, _SW, ctrl=pursuit)
    until()
    analyzer.missiles = 4
    until()
    ctrl.fire_active_weapon()
    assert presses == ["f"], "two gone at half health"


def test_a_gate_with_no_hold_lets_every_tap_out():
    assert ShotGate().may_fire(time.monotonic()) is True


# --- the health bar -----------------------------------------------------------

def _plate(health, width=66, y=57, dx=0):
    """A nameplate's bar on sky: the grey box, the red, a tick in the middle."""
    img = np.full((260, 340, 3), (238, 218, 197), np.uint8)
    x = 170 + dx - width // 2
    img[120 + y:126 + y, x:x + width] = (64, 64, 64)
    img[120 + y:125 + y, x + 1:x + 1 + int(round(health * (width - 2)))] = (88, 105, 255)
    img[120 + y:125 + y, x + width // 2] = (64, 64, 64)
    return img


@pytest.mark.parametrize("width, y", [(62, 52), (66, 57), (74, 78)])
@pytest.mark.parametrize("health", [0.05, 0.25, 0.5, 0.75, 1.0])
def test_the_red_of_the_bar_is_the_health(health, width, y):
    assert read_health(_plate(health, width, y), (170, 120)) == pytest.approx(health, abs=0.04)


@pytest.mark.parametrize("img", [
    np.full((260, 340, 3), (238, 218, 197), np.uint8),
    np.full((260, 340, 3), (64, 64, 64), np.uint8),       # rock the colour of the box
    np.full((260, 340, 3), (88, 105, 255), np.uint8),
    _plate(1.0, dx=40),                                   # another contact's bar
    np.zeros((20, 20, 3), np.uint8),
], ids=["sky", "grey rock", "red", "another contact", "too small"])
def test_no_bar_reads_nothing(img):
    assert read_health(img, (min(170, img.shape[1] // 2), min(120, img.shape[0] // 2))) is None


@pytest.mark.parametrize("name, health", [
    ("third_health.png", 0.35), ("f4_4p8km.png", 0.54), ("f15_2p6km.png", 0.68),
    ("a4_0p33km.png", 0.17), ("su25_0p67km_bright.png", 1.0), ("kf21_1p1km_dark.png", 1.0)])
def test_the_games_own_bars(name, health):
    path = _PLATES / name
    if not path.exists():
        pytest.skip("nameplate crop not on this machine (untracked)")
    assert read_health(cv2.imread(str(path)), (170, 120)) == pytest.approx(health, abs=0.03)


def test_a_point_between_two_nameplates_reads_neither():
    path = _PLATES / "between_two_plates.png"
    if not path.exists():
        pytest.skip("nameplate crop not on this machine (untracked)")
    assert read_health(cv2.imread(str(path)), (170, 120)) is None


def test_the_range_worker_keeps_the_health_of_the_plate_it_reads():
    reader = TargetRangeReader(reader_factory=lambda: types.SimpleNamespace(
        recognize=lambda *a, **k: []))
    try:
        reader.submit(_plate(0.5), (170.0, 120.0), time.monotonic())
        deadline = time.monotonic() + 3.0
        while reader.latest_health((170.0, 120.0), 1.5) is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert reader.latest_health((170.0, 120.0), 1.5) == pytest.approx(0.5, abs=0.04)
        assert reader.latest_health((900.0, 120.0), 1.5) is None, "another nameplate"
        assert reader.latest_health((170.0, 120.0), 1.5, now=time.monotonic() + 5) is None
        assert reader.latest((170.0, 120.0), 1.5) is None, "no range read"
        assert RangeReading(1.0, "", (0.0, 0.0), 0.0, 0.0).km == 1.0
    finally:
        reader.stop()
