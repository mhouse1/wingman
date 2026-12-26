"""ADR 248: the swing-wing jets sweep their wings back to run and spread them to turn.

Fixtures (tests/fixtures/wing_sweep/) are the W slot cropped at the WING_SWEEP box
from the operator's demonstration pictures (test_screenshots/demonstrations, ADR 241),
one per jet and wing state, plus the live Su-22 grab of 2026-12-22 02:42:02. The
negatives are the Lightning's missile glyph, a flash over the slot, and the KF-21's
drone glyphs, which read as wings and are kept out by the jet profile only.
"""

import logging
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import yaml

from tests.perception_fake import PerceptionFake
from wingman.jet_name import profile_for_jet
from wingman.state import GameState
from wingman.telemetry import TelemetrySignal, TelemetrySnapshot
from wingman.wing_sweep import (
    SPREAD,
    SWEPT,
    RangeBand,
    WingSweepHandler,
    WingSweepPresser,
    WingSweepReader,
    altitude_rising,
    pursued_target_range,
    read_glyph,
    sweep_climb,
    sweep_jet,
    speed_fast,
    wanted_state,
)

FIX = Path(__file__).parent / "fixtures" / "wing_sweep"
CONFIG = Path(__file__).parent.parent / "wingman" / "config.yaml"


def _cfg():
    return yaml.safe_load(CONFIG.read_text())


def _crop(name):
    image = cv2.imread(str(FIX / f"{name}.png"))
    assert image is not None, name
    return image


# --- the glyph --------------------------------------------------------------------

@pytest.mark.parametrize("name,state", [
    ("f14_swept", SWEPT), ("f14_spread", SPREAD),
    ("tornado_swept", SWEPT), ("tornado_spread", SPREAD),
    ("f111_swept", SWEPT), ("f111_spread", SPREAD),
    ("mig23_swept", SWEPT), ("mig23_spread", SPREAD),
    ("su22_swept", SWEPT), ("su22_spread", SPREAD),
])
def test_every_swing_wing_airframe_reads_by_one_ratio(name, state):
    # The grey cooldown fill is on f111_swept, tornado_spread and mig23_spread.
    assert read_glyph(_crop(name))[0] == state


@pytest.mark.parametrize("name", ["lightning_missile", "flash"])
def test_a_glyph_that_is_not_wings_is_no_reading(name):
    assert read_glyph(_crop(name))[0] is None


def test_the_kf21_drone_reads_as_wings_so_only_the_profile_keeps_it_out():
    """The reason ADR 248 D1 gates on the jet profile: the drone with its missiles
    and the X of a lost drone have the widths of swept and spread wings."""
    assert read_glyph(_crop("kf21_drone_missiles"))[0] == SWEPT
    assert read_glyph(_crop("kf21_drone_x"))[0] == SPREAD


def test_the_reader_finds_the_slot_through_the_shipped_crop():
    box = _cfg()["crops"]["WING_SWEEP"]["coords"]
    frame = np.zeros((1200, 1920, 3), np.uint8)
    frame[1086:1152, 1440:1506] = _crop("f14_swept")
    reader = WingSweepReader((*box[0], *box[1]), {})
    reader.update(frame)
    reader.update(frame)
    assert reader.state() == SWEPT


# --- the reader's confirmation and staleness --------------------------------------

class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_a_state_needs_two_reads_in_a_row():
    clock = _Clock()
    reader = WingSweepReader(None, {}, clock=clock)
    reader.note(SPREAD)
    assert reader.state() is None and reader.latest() == SPREAD
    reader.note(SPREAD)
    assert reader.state() == SPREAD
    reader.note(SWEPT)                      # a press just taken: seen once
    assert reader.state() == SPREAD and reader.latest() == SWEPT
    reader.note(SWEPT)
    assert reader.state() == SWEPT


def test_no_reading_or_a_stale_read_is_unknown():
    clock = _Clock()
    reader = WingSweepReader(None, {}, clock=clock)
    reader.note(SWEPT)
    reader.note(SWEPT)
    reader.note(None)
    assert reader.state() is None
    reader.note(SWEPT)
    assert reader.state() == SWEPT          # the confirmed state is kept
    clock.t += 10.0
    assert reader.state() is None and reader.latest() is None


# --- the range band ---------------------------------------------------------------

def test_near_takes_one_reading_far_takes_two_and_the_band_holds():
    band = RangeBand(2.0, 2.5, far_reads=2)
    assert band.observe(3.4, 1.0) is None
    assert band.observe(3.4, 1.0) is None   # the same reading counts once
    assert band.observe(3.1, 2.0) == "far"
    assert band.observe(2.2, 3.0) == "far"  # in the band: unchanged
    assert band.observe(1.9, 4.0) == "near"
    assert band.observe(2.3, 5.0) == "near"
    assert band.observe(2.6, 6.0) == "near"
    assert band.observe(2.7, 7.0) == "far"
    assert band.observe(None, None) == "far"
    band.reset()
    assert band.observe(None, None) is None


def test_a_near_reading_holds_the_near_side_for_the_hold():
    """11:37:27: 1.5 km, far twice, then 2.4 and 1.9 km gave spread, swept, spread in
    9.2 s. Far now also waits near_hold_s after the last near reading."""
    band = RangeBand(2.0, 2.5, far_reads=2, near_hold_s=10.0)
    assert band.observe(1.5, 100.0) == "near"
    assert band.observe(2.7, 103.0) == "near"
    assert band.observe(2.9, 105.0) == "near"   # two far readings, inside the hold
    assert band.observe(3.0, 110.0) == "far"    # the hold is over
    assert band.observe(1.8, 111.0) == "near"
    band.reset()
    assert band.observe(2.6, 112.0) is None     # a new pursuit holds nothing over
    assert band.observe(2.7, 113.0) == "far"


def test_a_far_misread_inside_a_close_fight_does_not_sweep():
    band = RangeBand(2.0, 2.5, far_reads=2)
    band.observe(1.3, 1.0)
    assert band.observe(13.0, 2.0) == "near"   # "1.3km" read as "13km"
    assert band.observe(1.2, 3.0) == "near"


# --- the rules --------------------------------------------------------------------

@pytest.mark.parametrize("alert,pursuing,side,climbing,fast,want", [
    (True, True, "far", True, False, SPREAD),      # 1: a lock warning beats everything
    (False, True, "near", True, True, SPREAD),     # 2: a close target beats a climb
    (False, True, "near", False, False, SPREAD),   # 2: slow or not
    (False, False, None, True, True, SWEPT),       # 3: a climb, going fast
    (False, True, "far", False, True, SWEPT),      # 4: a far target, going fast
    (False, True, "far", True, False, None),       # slow: nothing sweeps back, nothing spreads
    (False, True, None, False, True, None),        # 5: in a pursuit with no reading yet
    (False, False, "far", False, True, None),      # a side left over from no pursuit
    (False, False, None, False, False, None),
])
def test_the_first_rule_that_matches_wins(alert, pursuing, side, climbing, fast, want):
    assert wanted_state(alert=alert, pursuing=pursuing, side=side,
                        climbing=climbing, fast=fast)[0] == want


# --- the presser ------------------------------------------------------------------

def _presser():
    return WingSweepPresser(min_interval_s=3.5, retry_s=4.5, max_presses=2)


def test_press_then_wait_then_retry_then_give_up_once():
    p = _presser()
    assert p.decide(0.0, SPREAD, SPREAD, SWEPT) == "press"
    p.note_press(0.0)
    assert p.decide(1.5, SPREAD, SPREAD, SWEPT) is None     # min interval
    assert p.decide(4.0, SPREAD, SPREAD, SWEPT) is None     # before retry_s
    assert p.decide(4.6, SPREAD, SPREAD, SWEPT) == "retry"
    p.note_press(4.6)
    assert p.decide(9.2, SPREAD, SPREAD, SWEPT) == "give_up"
    assert p.decide(20.0, SPREAD, SPREAD, SWEPT) is None
    assert p.decide(21.0, SWEPT, SWEPT, SPREAD) == "press"  # a new wanted state


def test_a_flip_seen_once_is_not_pressed_over():
    p = _presser()
    p.note_press(0.0)
    assert p.decide(5.0, SPREAD, SWEPT, SWEPT) is None


def test_nothing_is_pressed_without_a_reading_or_a_rule():
    p = _presser()
    assert p.decide(0.0, None, SPREAD, SWEPT) is None
    assert p.decide(0.0, SPREAD, None, SWEPT) is None
    assert p.decide(0.0, SPREAD, SPREAD, None) is None
    assert p.decide(0.0, SWEPT, SWEPT, SWEPT) is None


# --- the shipped config -----------------------------------------------------------

@pytest.mark.parametrize("label", ["F-14 TOMCAT", "TORNADO ADV", "F-111 AARDVARK",
                                   "SU-22 FITTER", "MIG-23 FLOGGER"])
def test_the_swing_wing_jets_have_the_profile(label):
    profiles = _cfg()["jet_profile"]["profiles"]
    assert (profile_for_jet(label, profiles) or {}).get("wing_sweep") is True


@pytest.mark.parametrize("label", ["KF-21 BORAMAE", "F-100 SUPER SABRE", "F-10O SUPER SABRE",
                                   "LIGHTNING F53", "J-20 MIGHTY DRAGON"])
def test_other_jets_do_not_sweep(label):
    profiles = _cfg()["jet_profile"]["profiles"]
    assert not (profile_for_jet(label, profiles) or {}).get("wing_sweep")


def test_no_profile_has_both_uses_of_w():
    for name, profile in _cfg()["jet_profile"]["profiles"].items():
        assert not (profile.get("wing_sweep") and profile.get("auxiliary_feature")), name


# --- what the handler reads off the controller -----------------------------------

_PROFILES = {"f14": {"match": "F-14", "wing_sweep": True},
             "kf21": {"match": "KF-21", "wing_sweep": True,
                      "auxiliary_feature": {"trigger": "low_missiles", "missiles_at": 3}}}


def test_the_private_controller_state_it_reads_exists():
    """The handler reads the controller's state from outside the class (ADR 229, as
    ADR 243's pursuit_target_km): a rename there must fail here, not go quiet."""
    src = (Path(__file__).parent.parent / "wingman" / "controller.py").read_text()
    for pattern in (r"def _jet_on_record\(self\)", r"self\._jet_profiles = ",
                    r"def is_climbing\(self\)", r"self\._climb_emergency_requested = ",
                    r"def is_pursuing\(self\)", r"self\._pursuing = threading\.Event\(\)",
                    r"self\._target_range = ", r"self\._gun_cluster: ",
                    r"self\._gun_range_max_age_s = ", r"def activate_auxiliary_feature\(self"):
        assert re.search(pattern, src), pattern


def test_sweep_jet_refuses_a_profile_that_also_sets_the_auxiliary_feature():
    def ns(jet):
        return SimpleNamespace(_jet_on_record=lambda: jet, _jet_profiles=_PROFILES)

    assert sweep_jet(ns("F-14 TOMCAT")) is True
    assert sweep_jet(ns("KF-21 BORAMAE")) is False
    assert sweep_jet(ns(None)) is False


def test_a_dive_recovery_is_not_a_sweeping_climb():
    ns = SimpleNamespace(is_climbing=lambda: True, _climb_emergency_requested=False)
    assert sweep_climb(ns) is True
    ns._climb_emergency_requested = True
    assert sweep_climb(ns) is False


class _Range:
    def __init__(self):
        self.reading = None

    def latest(self, cluster, max_age):
        return self.reading


def test_the_range_is_only_the_pursuits():
    rng = _Range()
    rng.reading = SimpleNamespace(km=3.1, ts=12.5)
    ns = SimpleNamespace(_pursuing=threading.Event(), _target_range=rng,
                         _gun_cluster=(960, 500), _gun_range_max_age_s=1.0)
    assert pursued_target_range(ns) is None
    ns._pursuing.set()
    assert pursued_target_range(ns) == (3.1, 12.5)
    ns._gun_cluster = None
    assert pursued_target_range(ns) is None


# --- the tick ---------------------------------------------------------------------

def _frame(name):
    frame = np.zeros((1200, 1920, 3), np.uint8)
    frame[1086:1152, 1440:1506] = _crop(name)
    return frame


SPREAD_FRAME, SWEPT_FRAME = _frame("f14_spread"), _frame("f14_swept")
NO_GLYPH = np.zeros((1200, 1920, 3), np.uint8)


def _telemetry(rate, age_s=0.0, speed=900):
    """A real snapshot: an altitude read `age_s` ago at `rate` m/s, and the HUD speed
    (kph) read at the same time; speed None is no speed reading."""
    kph = TelemetrySignal() if speed is None else TelemetrySignal(value=speed, ts=100.0)
    return TelemetrySnapshot(speed=kph,
                             altitude=TelemetrySignal(value=3000, ts=100.0, rate=rate),
                             taken_at_s=100.0 + age_s, stale_after_s=6.0)


def test_only_a_fresh_rising_altitude_is_rising():
    assert altitude_rising(_telemetry(12.0)) is True
    assert altitude_rising(_telemetry(0.0)) is True
    assert altitude_rising(_telemetry(-61.0)) is False     # the 04:11:04 pull-up
    assert altitude_rising(_telemetry(12.0, age_s=10.0)) is False
    assert altitude_rising(_telemetry(None)) is False
    assert altitude_rising(None) is False


def test_only_a_fresh_reading_at_the_line_is_fast():
    assert speed_fast(_telemetry(0.0, speed=650), 650) is True
    assert speed_fast(_telemetry(0.0, speed=649), 650) is False
    assert speed_fast(_telemetry(0.0, age_s=10.0, speed=900), 650) is False
    assert speed_fast(_telemetry(0.0, speed=None), 650) is False
    assert speed_fast(None, 650) is False


class _Analyzer(PerceptionFake):
    game_state = GameState.GAME_BATTLE_EJECT

    def __init__(self):
        self.seen_ts = 0.0
        self.pass_ts = 0.0
        self.rate = 15.0
        self.speed = 900

    def get_telemetry(self):
        return _telemetry(self.rate, speed=self.speed)

    def incoming_last_seen_ts(self):
        return self.seen_ts

    def get_incoming_cache_timestamp(self):
        return self.pass_ts


class _Ctrl:
    """The controller state the handler reads, under the real names (checked above)."""

    def __init__(self, jet="F-14 TOMCAT"):
        self._jet_profiles = _PROFILES
        self.jet = jet
        self._pursuing = threading.Event()
        self._pursuing.set()
        self._target_range = _Range()
        self._gun_cluster = (960, 500)
        self._gun_range_max_age_s = 1.0
        self._climb_emergency_requested = False
        self.climbing = False
        self.presses = 0

    def _jet_on_record(self):
        return self.jet

    def is_pursuing(self):
        return self._pursuing.is_set()

    def is_climbing(self):
        return self.climbing

    def activate_auxiliary_feature(self, **kw):
        self.presses += 1

    def target(self, km, ts):
        self._target_range.reading = SimpleNamespace(km=km, ts=ts)


def _handler(jet="F-14 TOMCAT", ws=None):
    clock = _Clock()
    cfg = _cfg()
    if ws is not None:
        cfg["wing_sweep"] = {**cfg["wing_sweep"], **ws}
    analyzer, ctrl = _Analyzer(), _Ctrl(jet)
    return WingSweepHandler(analyzer, ctrl, cfg, clock=clock), analyzer, ctrl, clock


def _ticks(h, clock, frame, n=1, step=1.5):
    went = []
    for _ in range(n):
        went.append(h.tick(frame))
        clock.t += step
    return went


def test_a_far_target_sweeps_spread_wings_once():
    h, a, c, clock = _handler()
    c.target(3.4, 1.0)
    assert _ticks(h, clock, SPREAD_FRAME) == [False]   # one read, one far reading
    c.target(3.2, 2.0)
    assert _ticks(h, clock, SPREAD_FRAME) == [True]    # confirmed spread, far twice
    assert _ticks(h, clock, SWEPT_FRAME, 3) == [False, False, False]
    assert c.presses == 1


def test_a_close_target_spreads_swept_wings_on_one_reading():
    h, a, c, clock = _handler()
    c.target(1.6, 1.0)
    assert _ticks(h, clock, SWEPT_FRAME, 2) == [False, True]


def test_a_lock_warning_spreads_swept_wings_and_ends_after_two_passes():
    h, a, c, clock = _handler()
    c._pursuing.clear()
    c.climbing = True
    a.seen_ts, a.pass_ts = 50.0, 49.9          # the pass that saw it
    assert _ticks(h, clock, SWEPT_FRAME, 2) == [False, True]
    a.pass_ts = 51.4                            # one pass without it
    assert _ticks(h, clock, SPREAD_FRAME, 2) == [False, False]
    a.pass_ts = 52.9                            # gone: the climb sweeps
    assert _ticks(h, clock, SPREAD_FRAME, 3) == [True, False, False]


def test_a_climb_sweeps_only_once_the_altitude_rises():
    h, a, c, clock = _handler()
    c._pursuing.clear()
    c.climbing = True
    a.rate = -61.0                             # the pull-up: falling
    assert _ticks(h, clock, SPREAD_FRAME, 3) == [False, False, False]
    a.rate = 8.0                               # climbing now
    assert _ticks(h, clock, SPREAD_FRAME) == [True]


def test_a_slow_jet_keeps_its_wings():
    """The operator never spread for speed: their spread presses came at 786 kph and
    up (10th percentile), and a spread-when-slow rule toggled live on single reads
    (2026-12-22 11:17:47, 593 kph between reads of 728 and 725)."""
    h, a, c, clock = _handler()
    c._pursuing.clear()
    a.speed = 540
    assert _ticks(h, clock, SWEPT_FRAME, 4) == [False] * 4
    assert c.presses == 0


def test_a_far_target_waits_for_the_speed_to_sweep_back():
    h, a, c, clock = _handler()
    a.speed = 620                              # under the line: no sweep-back
    c.target(3.4, 1.0)
    _ticks(h, clock, SPREAD_FRAME)
    c.target(3.2, 2.0)
    assert _ticks(h, clock, SPREAD_FRAME, 3) == [False] * 3
    a.speed = 700
    assert _ticks(h, clock, SPREAD_FRAME) == [True]


def test_a_press_logs_the_read_that_answered_it(caplog):
    h, a, c, clock = _handler()
    c.target(3.4, 1.0)
    _ticks(h, clock, SPREAD_FRAME)
    c.target(3.2, 2.0)
    with caplog.at_level(logging.DEBUG, logger="wingman.wing_sweep"):
        assert _ticks(h, clock, SPREAD_FRAME) == [True]
        _ticks(h, clock, SPREAD_FRAME)               # read 1: not yet
        _ticks(h, clock, SWEPT_FRAME, 2)             # read 2 answers it
    lines = [r.getMessage() for r in caplog.records if "answered on read" in r.getMessage()]
    assert lines == ["WINGSWEEP: answered on read 2, 3.0 s after the press"]


@pytest.mark.parametrize("ending", ["death", "round end"])
def test_a_press_its_life_did_not_outlive_is_never_answered(caplog, ending):
    """A spread press, then the jet dies or the round ends. The next life spawns spread
    whatever was pressed, so its first read does not answer the press (2026-12-22/23:
    27 presses whose jet died within a tick were "answered" 7 to 129 s late)."""
    h, a, c, clock = _handler()
    c.target(1.2, 1.0)
    with caplog.at_level(logging.DEBUG, logger="wingman.wing_sweep"):
        assert _ticks(h, clock, SWEPT_FRAME, 2) == [False, True]   # near: spread
        if ending == "death":
            _ticks(h, clock, NO_GLYPH, 3)
        else:
            a.game_state = GameState.GAME_END_B
            _ticks(h, clock, SPREAD_FRAME)
            a.game_state = GameState.GAME_BATTLE_EJECT
        _ticks(h, clock, SPREAD_FRAME, 2)                         # spawned spread
    assert not [r for r in caplog.records if "answered on read" in r.getMessage()]


def test_a_new_life_forgets_the_last_lifes_wings(caplog):
    h, a, c, clock = _handler()
    c._pursuing.clear()
    with caplog.at_level(logging.INFO, logger="wingman.wing_sweep"):
        _ticks(h, clock, SWEPT_FRAME, 2)       # died swept
        _ticks(h, clock, NO_GLYPH, 3)
        assert h.reader.state() is None
        _ticks(h, clock, SPREAD_FRAME, 2)      # respawned spread
    lines = [r.getMessage() for r in caplog.records if "this life" in r.getMessage()]
    assert lines == ["WINGSWEEP: this life reads the wings swept (ratio 0.60)",
                     "WINGSWEEP: this life reads the wings spread (ratio 1.00)"]


def test_an_unanswered_press_is_repeated_then_given_up(caplog):
    h, a, c, clock = _handler()
    c.target(1.2, 1.0)
    with caplog.at_level(logging.INFO, logger="wingman.wing_sweep"):
        went = _ticks(h, clock, SWEPT_FRAME, 12)
    assert went.count(True) == 2 and c.presses == 2
    assert sum("no more until the wanted state changes" in r.getMessage()
               for r in caplog.records) == 1


@pytest.mark.parametrize("why", ["not a sweep jet", "kf21", "no jet read", "takeover", "disabled"])
def test_no_press(why):
    jet = {"not a sweep jet": "MIG-21 FISHBED", "kf21": "KF-21 BORAMAE",
           "no jet read": None}.get(why, "F-14 TOMCAT")
    h, a, c, clock = _handler(jet, {"enabled": False} if why == "disabled" else None)
    if why == "takeover":
        a.game_state = GameState.GAME_BATTLE_MANUAL
    c.target(3.4, 1.0)
    _ticks(h, clock, SPREAD_FRAME)
    c.target(3.2, 2.0)
    assert _ticks(h, clock, SPREAD_FRAME, 4) == [False] * 4
    assert c.presses == 0


def test_a_controller_without_the_state_costs_nothing():
    h = WingSweepHandler(_Analyzer(), object(), _cfg())
    a = h._analyzer
    a.game_state = GameState.GAME_BATTLE
    assert h.tick(SPREAD_FRAME) is False


def test_the_life_and_round_lines(caplog):
    h, a, c, clock = _handler()
    c._pursuing.clear()
    with caplog.at_level(logging.INFO, logger="wingman.wing_sweep"):
        _ticks(h, clock, SPREAD_FRAME, 3)
        _ticks(h, clock, NO_GLYPH, 3)            # dead: a new life
        _ticks(h, clock, SPREAD_FRAME, 2)
        a.game_state = GameState.GAME_END_B
        h.tick(None)
    lines = [r.getMessage() for r in caplog.records]
    assert sum("this life reads the wings spread (ratio 1.00)" in m for m in lines) == 2
    assert any(m.startswith("WINGSWEEP: round - swept 0% of") and m.endswith(
        "0 presses, 0 unanswered") for m in lines)


def test_main_ticks_it_after_the_ammo_events():
    src = (Path(__file__).parent.parent / "wingman" / "main.py").read_text()
    assert "ammo_events.tick_events()\n            wing_sweep.tick(frame)" in src
    assert "ammo_events.tick_events()\n                    wing_sweep.tick()" in src
