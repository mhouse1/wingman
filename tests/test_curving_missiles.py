"""The YF-23's curving missiles: `q` held from a pursuit's target in view until a shot has
had a second for each km to it (ADR 276).

Operator, 2026-12-28, on the `v` screenshot of 02:54:25 (two missiles bending over on
their trails): "hold 'q' down because we've engaged a target, wingman detects missile
ammo decreased by 1 and since target is 1km away 'q' is held down for 1 second, but if
target is 3km away 'q' should be held down for 3 seconds and release". Under
unknown_trigger it was tapped on every READY.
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
import wingman.special_weapon as special_weapon
from tests.test_special_weapon import _Ctrl, _Stats
from wingman.config_schema import SPECIAL_WEAPON_TRIGGERS
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.crop_region import load_crops
from wingman.shot_hold import ShotHold
from wingman.special_weapon import (
    HOLD_TRIGGERS,
    TRIGGERS,
    RingGeometry,
    SpecialWeaponPresser,
    glyph_iou,
    glyph_mask,
    load_glyph_template,
    resolve_profile,
    special_hold_plan,
)
from wingman.state import GameState

_ROOT = Path(__file__).parents[1]
_CFG = yaml.safe_load((_ROOT / "wingman" / "config.yaml").read_text(encoding="utf-8"))
_SW = _CFG["special_weapon"]
_ROW = {"ability": "curving_missiles", "trigger": "hold_until_shot", "s_per_km": 1.0,
        "shots": 3, "shots_half": 2}
_READY = _ROOT / "tests" / "fixtures" / "curving_missiles" / "ready_025425.png"


# --- the row ------------------------------------------------------------------

def test_the_row_holds_it_a_second_for_each_km():
    assert resolve_profile(None, "curving_missiles", _SW) == _ROW


def test_hold_until_shot_is_a_hold_trigger_in_code_and_schema():
    assert "hold_until_shot" in TRIGGERS
    assert "hold_until_shot" in HOLD_TRIGGERS
    assert "hold_until_shot" in SPECIAL_WEAPON_TRIGGERS


# --- when to let go -----------------------------------------------------------

class _Flight:
    """A ShotHold driven every 0.05 s, as the hold's thread does, off settable values."""

    def __init__(self, **over):
        self.now = 100.0
        self.hold = ShotHold(self.now, **{"s_per_km": 1.0, "target_memory_s": 5.0,
                                          "unread_km": 3.0, "wait_max_s": 30.0, **over})
        self.tracked, self.km, self.missiles = True, 2.0, 6

    def run(self, seconds: float) -> "tuple[float, str | None]":
        """(seconds until it let go or `seconds`, the reason)."""
        started = self.now
        while self.now - started < seconds:
            why = self.hold.observe(self.now, tracked=self.tracked, km=self.km,
                                    missiles=self.missiles)
            if why:
                return self.now - started, why
            self.now += 0.05
        return seconds, None


@pytest.mark.parametrize("km", [1.0, 3.0, 6.2])
def test_a_shot_holds_a_second_for_each_km_and_lets_go(km, caplog):
    caplog.set_level("INFO", logger="wingman.shot_hold")
    f = _Flight()
    f.km = km
    assert f.run(10.0) == (10.0, None), "no countdown before the shot"
    f.missiles = 5
    held, why = f.run(20.0)
    assert held == pytest.approx(km, abs=0.11)
    assert why == f"{km:.1f} s after a shot at {km:.1f} km"
    assert "missile fired (5 left) at %.1f km, q up in %.1f s" % (km, km) in caplog.text


def test_the_range_is_the_one_at_the_shot_not_later():
    f = _Flight()
    f.km = 3.0
    f.run(1.0)
    f.missiles = 5
    f.run(0.1)
    f.km = 0.5
    held, _why = f.run(20.0)
    assert held == pytest.approx(2.9, abs=0.11)


def test_a_target_gone_from_view_before_the_count_is_read_still_gives_the_range():
    """02:58:03: the newest range was 1.4 s old when the count showed the shot; others
    that night were up to 3 s old."""
    f = _Flight()
    f.km = 4.0
    f.run(1.0)
    f.tracked, f.km = False, None
    f.run(3.0)
    f.missiles = 5
    held, why = f.run(20.0)
    assert held == pytest.approx(4.0, abs=0.11) and "at 4.0 km" in why


def test_a_shot_with_no_range_read_counts_as_the_configured_range():
    f = _Flight()
    f.km = None
    f.run(1.0)
    f.missiles = 5
    held, why = f.run(20.0)
    assert held == pytest.approx(3.0, abs=0.11) and "range unread" in why


def test_a_second_shot_runs_its_own_countdown():
    """02:48:55 and 02:48:57: two missiles 1.4 s apart."""
    f = _Flight()
    f.km = 3.0
    f.run(1.0)
    f.missiles = 5
    assert f.run(1.4)[1] is None
    f.missiles = 4
    held, _why = f.run(20.0)
    assert held == pytest.approx(3.0, abs=0.11)


def test_a_second_shot_from_close_in_does_not_cut_the_first_short():
    f = _Flight()
    f.km = 6.0
    f.run(1.0)
    f.missiles = 5
    f.run(1.0)
    f.km, f.missiles = 1.0, 4
    held, why = f.run(20.0)
    assert held == pytest.approx(5.0, abs=0.11) and "6.0 km" in why


def test_the_target_lost_with_no_shot_lets_go_after_its_memory():
    f = _Flight()
    f.run(1.0)
    f.tracked, f.km = False, None
    held, why = f.run(20.0)
    assert held == pytest.approx(5.0, abs=0.16) and why == "target lost, no shot"


def test_the_target_back_in_view_keeps_the_hold():
    f = _Flight()
    f.tracked = False
    f.run(4.0)
    f.tracked = True
    f.run(0.1)
    f.tracked = False
    assert f.run(4.0) == (4.0, None)


def test_no_shot_lets_go_at_the_longest_wait():
    held, why = _Flight().run(60.0)
    assert held == pytest.approx(30.0, abs=0.11) and why == "no shot in 30 s"


@pytest.mark.parametrize("counts", [
    (6, 6, 6),           # nothing fired
    (2, 22),             # 02:58:21, a misread up
    (22, 2),             # 02:58:23, and back down
    (3, None, 6),        # the respawn screen, then a full rack
    (3, None, 2),        # no comparing across it
    (0, 2),              # the empty rack switched for the other
    (6, 2),              # a rack switched with missiles left
])
def test_these_counts_are_no_shot(counts):
    f = _Flight()
    for missiles in counts:
        f.missiles = missiles
        assert f.run(1.0) == (1.0, None)
    assert f.run(8.0) == (8.0, None)


def test_the_last_missile_counts():
    f = _Flight()
    f.missiles = 1
    f.run(1.0)
    f.missiles = 0
    assert f.run(8.0)[1] == "2.0 s after a shot at 2.0 km"


# --- the tick handler ---------------------------------------------------------

class _Analyzer:
    game_state = GameState.GAME_BATTLE_EJECT

    def __init__(self, ready=True, missiles=6):
        self.ready = ready
        self.missiles = missiles
        self.low_flares_event = threading.Event()
        self.no_missiles_event = threading.Event()

    def special_weapon_ready(self):
        return self.ready

    def special_weapon_glyph(self):
        return "curving_missiles"

    def get_ammo_flares(self):
        return 10

    def get_ammo_missiles(self):
        return self.missiles

    def get_ammo_missiles_read_seq(self):
        return self.missiles

    def note_special_weapon_press(self):
        pass


class _PursuitCtrl(_Ctrl):
    """The controller as the trigger and the hold's release check read it."""

    def __init__(self, km=2.0, pursuing=True, cluster=(960.0, 600.0)):
        super().__init__(None)
        self.km = km
        self.holds = []
        self.active = False
        self._pursuing = threading.Event()
        if pursuing:
            self._pursuing.set()
        self._gun_cluster = cluster
        self._gun_range_max_age_s = 1.5
        self._target_range = self
        self.shot_gate = special_weapon.ShotGate()
        self.health = 1.0

    def latest_health(self, cluster, max_age_s):
        return self.health

    def latest(self, cluster, max_age_s):
        return None if self.km is None else types.SimpleNamespace(km=self.km)

    def special_hold_active(self):
        return self.active

    def hold_special_weapon(self, until, max_s, label="", cap_reason="cap"):
        self.holds.append((until, max_s, label))
        return True


def _handler(analyzer, ctrl, sw=_SW):
    from wingman.tick_handlers import AmmoEventsHandler

    return AmmoEventsHandler(analyzer, ctrl, {}, stats_tracker=_Stats(), special_weapon_cfg=sw)


@pytest.mark.parametrize("km, said", [(8.1, "at 8.1 km"), (None, "at an unread range")])
def test_a_target_in_a_pursuit_holds_q_at_any_range(km, said, caplog):
    caplog.set_level("INFO", logger="wingman.tick_handlers")
    ctrl = _PursuitCtrl(km=km)
    _handler(_Analyzer(), ctrl).tick_events()
    assert ctrl.keys == [], "no tap"
    until, max_s, label = ctrl.holds[0]
    assert until() is None
    assert max_s > _SW["hold_max_s"], "room for the countdown of a late shot"
    assert label == "special_weapon_curving_missiles"
    assert "trigger hold_until_shot " + said in caplog.text


@pytest.mark.parametrize("analyzer, ctrl", [
    (_Analyzer(), _PursuitCtrl(pursuing=False)),
    (_Analyzer(), _PursuitCtrl(cluster=None)),
    (_Analyzer(ready=False), _PursuitCtrl()),
    (_Analyzer(missiles=0), _PursuitCtrl()),
    (_Analyzer(missiles=None), _PursuitCtrl()),
], ids=["no pursuit", "no target in view", "icon not ready", "no missiles", "respawn screen"])
def test_nothing_is_held(analyzer, ctrl):
    _handler(analyzer, ctrl).tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


def test_no_second_hold_while_one_is_held():
    ctrl = _PursuitCtrl()
    ctrl.active = True
    _handler(_Analyzer(), ctrl).tick_events()
    assert ctrl.holds == []


def test_a_row_without_its_seconds_per_km_holds_nothing():
    sw = dict(_SW, abilities={"curving_missiles": {"glyph": "x.png",
                                                   "trigger": "hold_until_shot"}})
    ctrl = _PursuitCtrl()
    _handler(_Analyzer(), ctrl, sw).tick_events()
    assert ctrl.holds == [] and ctrl.keys == []


def test_the_presser_never_gives_up_on_a_hold_until_a_shot():
    """The cooldown can run out during the hold, so the icon can read READY at every
    look the presser gets; two holds must not be the last of the round."""
    p = SpecialWeaponPresser("hold_until_shot", retry_s=3.0, max_presses=2)
    assert [p.tick(t, True, True) for t in (0.0, 10.0, 20.0, 30.0)] == [True] * 4
    assert p.tick(31.0, True, True) is False, "but not twice within the retry time"


# --- through the controller ---------------------------------------------------

def test_the_controller_holds_q_from_the_target_to_the_end_of_the_countdown(monkeypatch, caplog):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    analyzer = _Analyzer()
    ctrl = Controller((0, 0, 1920, 1200), analyzer=analyzer, exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True))
    until, max_s, _cap = special_hold_plan("hold_until_shot", _ROW, analyzer, _SW,
                                           ctrl=_PursuitCtrl(km=0.4))
    with caplog.at_level("INFO"):
        assert ctrl.hold_special_weapon(until, max_s)
        time.sleep(0.5)
        assert ctrl.special_hold_active(), "held while the target is engaged"
        analyzer.missiles = 5
        fired = time.time()
        while ctrl.special_hold_active() and time.time() - fired < 5.0:
            time.sleep(0.01)
    assert 0.4 <= time.time() - fired < 2.0
    assert [i["action_type"] for i in ctrl.get_action_intents() if i.get("key") == "q"] == [
        "key_press", "key_release"]
    assert "Special weapon released (0.4 s after a shot at 0.4 km" in caplog.text


# --- the glyph ----------------------------------------------------------------

def test_the_screenshot_names_the_glyph_ready():
    path = _ROOT / _SW["abilities"]["curving_missiles"]["glyph"]
    if not _READY.exists() or not path.exists():
        pytest.skip("screenshot or glyph crop not on this machine (both untracked)")
    box = load_crops(_CFG["crops"])["SPECIAL_WEAPON"][:4]
    frame = cv2.imread(str(_READY))
    g = RingGeometry(box, frame.shape, 16)
    template = load_glyph_template(str(path), box)
    assert glyph_iou(glyph_mask(frame, g.cx, g.cy, g.radius), template) >= _SW["glyph_min_iou"]
    assert special_weapon.lit_sectors(frame, g) >= _SW["min_lit_sectors"]
    for other, row in _SW["abilities"].items():
        other_t = load_glyph_template(str(_ROOT / row["glyph"]), box)
        if other != "curving_missiles" and other_t is not None:
            assert glyph_iou(other_t, template) < 0.5, other
