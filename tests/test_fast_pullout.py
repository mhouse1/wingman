"""ADR 230: the pull-out check on every new picture, in shadow (wingman/fast_pullout.py)."""

import logging
import threading

import numpy as np
import pytest

from wingman import fast_pullout as fp
from wingman.capture import Capture, GrabCensus
from wingman.fast_pullout import FastPulloutCheck, FastPulloutMonitor, in_battle_fn, start_fast_pullout
from wingman.pullout import lowest_point_m
from wingman.state import GameState


def _dive(check, *, start=2000.0, vz=-100.0, speed=720.0, n=6, dt=0.2, t0=0.0):
    for i in range(n):
        t = t0 + i * dt
        check.add(t, speed, start + vz * (t - t0))
    return t0 + (n - 1) * dt


# --- the check --------------------------------------------------------------


def test_a_steady_dive_gives_its_path_and_lowest_point():
    c = FastPulloutCheck(reaction_s=0.75)
    newest = _dive(c)
    est = c.estimate(newest + 0.05)
    assert est.vz_mps == pytest.approx(-100.0)
    assert est.path_deg == pytest.approx(-30.0)       # asin(100 / 200)
    assert est.altitude_m == pytest.approx(1900.0)
    assert est.reads == 6 and est.span_s == pytest.approx(1.0)
    # The reaction allowance includes the newest reading's age.
    assert est.lowest_m == pytest.approx(lowest_point_m(1900.0, 720.0, -30.0, 0.80))


def test_one_misread_does_not_move_the_rate():
    c = FastPulloutCheck(reaction_s=0.75)
    for i in range(6):
        t = i * 0.2
        c.add(t, 720, 2000 - 100 * t + (60 if i == 3 else 0))   # inside the rate gate
    assert c.estimate(1.0).vz_mps == pytest.approx(-100.0)


def test_a_jump_past_the_rate_ceiling_is_refused_until_it_repeats():
    c = FastPulloutCheck(reaction_s=0.75)
    _dive(c, n=3)
    # 1,000 m in 0.2 s is 5,000 m/s: a dropped digit, not a dive.
    assert not c.add(0.6, 720, 800)
    assert not c.add(0.8, 720, 780)
    assert c.add(1.0, 720, 760)            # the third in a row starts a new window
    assert c.estimate(1.0) is None
    assert c.rejected_total == 3


def test_a_gap_starts_a_new_window():
    c = FastPulloutCheck(reaction_s=0.75)
    newest = _dive(c)
    assert c.add(newest + fp.MAX_GAP_S + 0.1, 720, 1800)
    assert c.estimate(newest + fp.MAX_GAP_S + 0.1) is None


def test_one_picture_a_tick_still_fits():
    c = FastPulloutCheck(reaction_s=0.75)
    newest = _dive(c, n=3, dt=1.5)
    est = c.estimate(newest)
    assert est.reads == 3 and est.vz_mps == pytest.approx(-100.0)


def test_readings_out_of_order_or_out_of_bounds_are_refused():
    c = FastPulloutCheck(reaction_s=0.75, min_altitude_m=-1600.0)
    assert c.add(1.0, 720, 1000)
    assert not c.add(1.0, 720, 990)        # no newer than the last
    assert not c.add(1.2, 720, None)
    assert not c.add(1.4, 720, -2000)


def test_no_estimate_without_a_flying_speed():
    c = FastPulloutCheck(reaction_s=0.75)
    newest = _dive(c, speed=20.0)
    assert c.estimate(newest) is None
    c = FastPulloutCheck(reaction_s=0.75)
    for i in range(4):
        c.add(i * 0.2, None, 1000 - 20 * i)
    assert c.estimate(0.6) is None


def test_a_climb_bottoms_out_where_it_is():
    c = FastPulloutCheck(reaction_s=0.75)
    newest = _dive(c, start=500.0, vz=+50.0)
    est = c.estimate(newest)
    assert est.path_deg > 0 and est.lowest_m == pytest.approx(est.altitude_m)


def test_the_clamp_matches_the_live_trigger():
    from wingman.behavior_tree import _PULLOUT_CLAMPED_PATH_DEG
    assert fp.CLAMPED_PATH_DEG == _PULLOUT_CLAMPED_PATH_DEG


def test_the_dropped_digit_rule_matches_the_telemetry_filter():
    from wingman.telemetry import TelemetryProcessor
    assert fp.DIGIT_DROP_MIN_ANCHOR_M == TelemetryProcessor._DIGIT_DROP_MIN_ANCHOR
    assert fp.DIGIT_DROP_MAX_FALL_MPS == TelemetryProcessor._DIGIT_DROP_MAX_FALL_MPS


def _drop_check():
    return FastPulloutCheck(reaction_s=0.75, digit_drop_ratio=0.2, digit_drop_window_s=15.0)


def test_a_dropped_digit_is_held_and_never_seeds():
    c = _drop_check()
    newest = _dive(c, start=1830.0, vz=-10.0)          # about 1,820 m
    # 2026-12-10 22:40:09: the glyph reader read 1821 as 18, and kept doing so.
    for i in range(1, 6):
        assert not c.add(newest + 0.2 * i, 1160, 18)
    # Past the gap that starts a new window, the anchor still holds it (ADR 150 D4).
    assert not c.add(newest + fp.MAX_GAP_S + 1.0, 1160, 18)
    assert c.held_total == 6 and c.rejected_total == 0
    assert c.add(newest + fp.MAX_GAP_S + 1.2, 1160, 1800)


def test_a_lost_leading_digit_needs_an_impossible_fall():
    c = _drop_check()
    newest = _dive(c, start=1200.0, vz=-10.0)          # about 1,150 m
    assert not c.add(newest + 0.2, 720, 783)           # 1,150 to 783 in 0.2 s
    c = _drop_check()
    newest = _dive(c, start=1200.0, vz=-10.0)
    assert c.add(newest + 1.5, 720, 910)                # 160 m/s: a real dive


def test_a_reset_drops_the_anchor_and_no_ratio_means_no_hold():
    c = _drop_check()
    newest = _dive(c, start=1830.0, vz=-10.0)
    c.reset()                                           # a respawn
    assert c.add(newest + 0.2, 400, 18)
    c = FastPulloutCheck(reaction_s=0.75)
    newest = _dive(c, start=1830.0, vz=-10.0)
    assert not c.add(newest + 0.2, 1160, 18)            # the rate gate, not a hold
    assert c.held_total == 0 and c.rejected_total == 1


# --- the monitor ------------------------------------------------------------


class _Reader:
    """Reads crop k (a uniform crop of value k) as readings[k]; KeyError for
    a crop it has no reading for."""

    ready = True

    def __init__(self, readings):
        self.readings = readings
        self.calls = 0
        self.called = threading.Event()

    def read(self, crop):
        self.calls += 1
        self.called.set()
        return self.readings[int(crop[0, 0, 0])]


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _crop(k):
    return np.full((4, 6, 3), k, np.uint8)


def _monitor(readings, *, active=None, log_every_s=600.0):
    clock = _Clock()
    m = FastPulloutMonitor((0.0, 0.0, 1.0, 1.0), floor_m=600.0,
                           check=FastPulloutCheck(reaction_s=0.75, digit_drop_ratio=0.2,
                                                  digit_drop_window_s=15.0),
                           reader=_Reader(readings), active_fn=active, clock=clock,
                           log_every_s=log_every_s)
    return m, clock


def _fly(m, clock, altitudes, *, speed=720.0, dt=0.2, k0=0):
    """Feed one picture per altitude, dt apart; returns the last estimate."""
    est = None
    for i, alt in enumerate(altitudes):
        k = k0 + i
        m._reader.readings[k] = (speed, alt)
        est = m.process(_crop(k), clock.now)
        clock.now += dt
    return est


def _lines(caplog, text):
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


def test_a_dive_under_the_floor_fires_once_and_a_climb_clears_it(caplog):
    caplog.set_level(logging.DEBUG, logger="wingman.fast_pullout")
    m, clock = _monitor({})
    dive = [1300 - 20 * i for i in range(31)]          # -100 m/s for 6 s, to 700 m
    climb = [700 + 10 * i for i in range(1, 16)]        # then +50 m/s
    _fly(m, clock, dive)
    assert m.firing
    _fly(m, clock, climb, k0=len(dive))
    assert not m.firing
    fires = _lines(caplog, "FASTPULLOUT: would fire")
    clears = _lines(caplog, "FASTPULLOUT: clear after")
    assert len(fires) == 1 and len(clears) == 1
    assert "under the 600m floor" in fires[0] and "[SHADOW - not actuating]" in fires[0]
    assert _lines(caplog, "FASTPULLOUT: est alt=")


def test_estimate_lines_only_near_the_floor(caplog):
    caplog.set_level(logging.DEBUG, logger="wingman.fast_pullout")
    m, clock = _monitor({})
    _fly(m, clock, [5000 - 2 * i for i in range(10)])  # high and nearly level
    assert not _lines(caplog, "FASTPULLOUT: est")


def test_a_clamped_path_neither_fires_nor_clears(caplog):
    caplog.set_level(logging.INFO, logger="wingman.fast_pullout")
    m, clock = _monitor({})
    # 300 m/s down at 200 KPH: the descent outruns the airspeed, a misread.
    _fly(m, clock, [2000 - 60 * i for i in range(8)], speed=200.0)
    assert not m.firing and not _lines(caplog, "FASTPULLOUT: would fire")


def test_an_identical_crop_is_not_read_again():
    m, clock = _monitor({1: (720.0, 1500)})
    m.process(_crop(1), clock.now)
    clock.now += 0.2
    m.process(_crop(1), clock.now)
    assert m._reader.calls == 1
    assert m.counts()["same"] == 1 and m.counts()["pictures"] == 1


def test_an_unread_altitude_is_counted_and_skipped():
    m, clock = _monitor({1: (720.0, None)})
    assert m.process(_crop(1), clock.now) is None
    assert m.counts()["unread"] == 1


def test_leaving_the_battle_ends_an_alarm_and_starts_over(caplog):
    caplog.set_level(logging.INFO, logger="wingman.fast_pullout")
    active = {"on": True}
    m, clock = _monitor({}, active=lambda: active["on"])
    _fly(m, clock, [900 - 20 * i for i in range(10)])
    assert m.firing
    active["on"] = False
    assert m.process(_crop(250), clock.now) is None
    assert not m.firing and _lines(caplog, "FASTPULLOUT: ended after")
    active["on"] = True
    assert _fly(m, clock, [1500, 1500], k0=100) is None   # the window starts over


def test_a_summary_every_window(caplog):
    caplog.set_level(logging.INFO, logger="wingman.fast_pullout")
    m, clock = _monitor({}, log_every_s=1.0)
    _fly(m, clock, [3000 - 2 * i for i in range(8)])
    lines = _lines(caplog, "pictures read in battle")
    assert lines and "(ADR 230)" in lines[0]
    assert "a second" in lines[0]


def test_offer_copies_the_crop_and_skips_repeats():
    m, _clock = _monitor({})
    m._thread = threading.current_thread()     # offer works; nothing takes the picture
    try:
        frame = np.full((10, 10, 3), 7, np.uint8)
        m.offer(frame, 1.0, repeat=True)       # the census says: the picture before
        assert m._pending is None and m.counts()["repeats"] == 1
        m.offer(frame, 1.1, repeat=False)
        frame[:] = 0                            # the grabber may reuse its frame
        crop, at = m._pending
        assert at == 1.1 and int(crop.max()) == 7
        m.offer(np.full((10, 10, 3), 9, np.uint8), 1.3)
        assert int(m._pending[0].max()) == 9 and m.counts()["dropped"] == 1
    finally:
        m._thread = None


def test_the_thread_reads_each_offered_picture():
    m, _clock = _monitor({7: (720.0, 1500), 9: (720.0, 1490)})
    m.start()
    try:
        m.offer(np.full((10, 10, 3), 7, np.uint8), 1.0)
        assert m._reader.called.wait(timeout=2.0)
        m._reader.called.clear()
        m.offer(np.full((10, 10, 3), 9, np.uint8), 1.2)
        assert m._reader.called.wait(timeout=2.0)
        assert m._reader.calls == 2
    finally:
        m.stop()
    assert m._thread is None


def test_offer_before_start_or_without_a_picture_does_nothing():
    m, _clock = _monitor({})
    m.offer(np.zeros((4, 4, 3), np.uint8), 1.0)
    m.start()
    try:
        m.offer(None, 1.0)
        m.offer(np.zeros((4, 4), np.uint8), 1.0)
        assert m._pending is None
    finally:
        m.stop()


def test_a_failed_read_does_not_end_the_thread():
    m, _clock = _monitor({})                    # no readings: every read raises
    m.start()
    try:
        m.offer(np.full((4, 4, 3), 1, np.uint8), 1.0)
        assert m._reader.called.wait(timeout=2.0)
        m._reader.called.clear()
        m.offer(np.full((4, 4, 3), 2, np.uint8), 1.2)
        assert m._reader.called.wait(timeout=2.0)
    finally:
        m.stop()


# --- wiring -----------------------------------------------------------------


def test_the_capture_tells_its_observers_of_every_grab():
    cap = Capture.__new__(Capture)
    cap.grab_census = GrabCensus()
    cap._last_frame_ts = None
    frame = np.full((48, 64, 3), 5, np.uint8)

    class _B:
        def grab_from_thread(self):
            return frame

        def get_frame(self):
            return frame

    cap._backend = _B()
    seen = []

    def _boom(_f, _t, _r):
        raise RuntimeError("observer failed")

    cap.add_frame_observer(_boom)
    cap.add_frame_observer(lambda f, t, r: seen.append((f is frame, r, isinstance(t, float))))
    assert cap.grab_from_thread() is frame
    assert cap.grab_from_thread() is frame
    assert cap.get_frame() is frame
    # The second thread grab repeats the first picture; the main loop's has no verdict.
    assert seen == [(True, False, True), (True, True, True), (True, None, True)]
    assert Capture._frame_observers == ()


class _Analyzer:
    def __init__(self, state=GameState.GAME_BATTLE, respawning=False, crops=None):
        self.game_state = state
        self._respawning = respawning
        self.crops = crops if crops is not None else {"ALTITUDE_SPEED": (0.3, 0.6, 0.4, 0.7)}

    def get_respawn_cache_result(self):
        return (self._respawning, 0.0, "none")


def test_in_battle_means_a_battle_state_and_not_respawning():
    assert in_battle_fn(_Analyzer())()
    assert in_battle_fn(_Analyzer(state=GameState.GAME_BATTLE_MANUAL))()
    assert not in_battle_fn(_Analyzer(respawning=True))()
    assert not in_battle_fn(_Analyzer(state=GameState.GAME_LOBBY))()

    class _Broken(_Analyzer):
        def get_respawn_cache_result(self):
            raise RuntimeError("lock")

    assert not in_battle_fn(_Broken())()


class _Cap:
    def __init__(self):
        self.observers = []

    def add_frame_observer(self, fn):
        self.observers.append(fn)


def _cfg(**pullout):
    return {"behavior_tree": {"climb": {"pullout": pullout}}}


def test_start_attaches_and_starts_the_monitor(caplog):
    caplog.set_level(logging.INFO, logger="wingman.fast_pullout")
    cap = _Cap()
    monitor = start_fast_pullout(_cfg(floor_m=650, fast_reaction_s=0.5), cap, _Analyzer())
    try:
        assert monitor is not None and cap.observers == [monitor.offer]
        assert monitor.floor_m == 650.0 and monitor._check.reaction_s == 0.5
        assert _lines(caplog, "FASTPULLOUT: on")
    finally:
        monitor.stop()


def test_start_returns_none_when_off_or_unable():
    assert start_fast_pullout(_cfg(fast_shadow=False), _Cap(), _Analyzer()) is None
    assert start_fast_pullout(_cfg(), _Cap(), _Analyzer(crops={})) is None
    assert start_fast_pullout(_cfg(), object(), _Analyzer()) is None


def test_the_shadow_readers_start_only_live(monkeypatch):
    from wingman import main as wm
    started = []
    monkeypatch.setattr(wm, "start_fast_pullout",
                        lambda cfg, cap, analyzer: started.append(cap) or "monitor")
    # ADR 238: the score popup reader starts with them, live only.
    monkeypatch.setattr(wm, "start_score_popup",
                        lambda cfg, cap, analyzer: started.append("popup:" + cap) or "popup")
    kill_card, fast, popup = wm._start_shadow_readers(
        {"kill_card": {"enabled": False}}, "cap", object(), None, live=True)
    assert (fast, popup) == ("monitor", "popup") and started == ["cap", "popup:cap"]
    assert not kill_card.enabled
    kill_card, fast, popup = wm._start_shadow_readers(
        {"kill_card": {"enabled": True}}, "cap", object(), None, live=False)
    assert fast is None and popup is None and started == ["cap", "popup:cap"]
    assert not kill_card.enabled
