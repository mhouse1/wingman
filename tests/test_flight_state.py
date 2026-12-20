"""ADR 240: the aircraft's state on every picture, in shadow (wingman/flight_state.py)."""

import logging
import math

import numpy as np
import pytest

from wingman.fast_pullout import FastPulloutCheck
from wingman.crop_region import get_crop
from wingman.flight_state import (FlightStateEstimator, FlightStateMonitor, MAX_SPEED_MPS,
                                  relay_fixes, start_flight_state)
from wingman.state import GameState
from wingman.terrain_service import Fix, TerrainReading


def _estimator(**kw):
    return FlightStateEstimator(vertical=FastPulloutCheck(reaction_s=0.0), **kw)


def _truth(t, *, speed, turn, hdg0, x0=0.0, z0=0.0, step=0.001):
    """Where an aircraft flying at `speed` m/s, turning at `turn` deg/s from `hdg0`, is at t."""
    x, z = x0, z0
    n = int(round(t / step))
    for i in range(n):
        h = math.radians(hdg0 + turn * (i + 0.5) * step)
        x += speed * step * math.sin(h)
        z += speed * step * math.cos(h)
    return x, z


def _fly(est, *, speed=250.0, turn=0.0, hdg0=90.0, t_end=6.0, picture_dt=0.25, fix_dt=1.5,
         compass=True, hud_speed_kph=None, altitude=1000.0, vz=0.0, fix_offset=None, nose_lead=0.0):
    """Pictures every picture_dt (compass heading and HUD reading), a fix every fix_dt.
    `nose_lead`: degrees the compass (the nose) leads the track into the turn. Returns the
    FixResults in order."""
    results = []
    steps = int(round(t_end / picture_dt))
    every = int(round(fix_dt / picture_dt))
    kph = speed * 3.6 if hud_speed_kph is None else hud_speed_kph
    for k in range(steps + 1):
        t = 100.0 + k * picture_dt
        if compass:
            lead = math.copysign(nose_lead, turn) if turn else 0.0
            est.add_heading(t, (hdg0 + turn * k * picture_dt + lead) % 360.0)
        est.add_hud(t, kph, altitude + vz * k * picture_dt)
        if k % every == 0:
            x, z = _truth(k * picture_dt, speed=speed, turn=turn, hdg0=hdg0)
            if fix_offset is not None:
                x, z = fix_offset(k, x, z)
            results.append(est.add_fix(t, x, z))
    return results


# --- the estimator -----------------------------------------------------------------------


def test_straight_flight_is_carried_onto_the_next_fix():
    est = _estimator()
    results = _fly(est)
    last = results[-1]
    assert not last.jump
    assert [m.back for m in last.misses] == [1, 2]
    assert last.misses[0].horizon_s == pytest.approx(1.5)
    assert last.misses[1].horizon_s == pytest.approx(3.0)
    for m in last.misses:
        assert m.carry_m == pytest.approx(0.0, abs=1.0)
        assert m.straight_m == pytest.approx(0.0, abs=1.0)
        assert m.nose_m == pytest.approx(0.0, abs=1.0)
    state = est.state(106.5)
    assert state.speed_source == "hud" and state.heading_source == "turned"
    assert state.ground_speed_mps == pytest.approx(250.0)
    assert state.heading_deg == pytest.approx(90.0)
    assert (state.x, state.z) == pytest.approx((1625.0, 0.0), abs=1.0)
    assert state.fix_age_s == pytest.approx(0.5)


def test_a_turn_is_followed_by_the_compass_where_the_straight_carry_misses():
    est = _estimator()
    last = _fly(est, turn=20.0)[-1]
    one, two = last.misses
    # The straight carry flies on along the last two fixes' chord, which lags the heading.
    assert one.straight_m > 150.0 and two.straight_m > 450.0
    assert one.carry_m < 30.0 and two.carry_m < 80.0
    assert est.state(106.0).turn_deg_s == pytest.approx(20.0, abs=0.5)


def test_the_nose_leading_the_track_in_a_turn_does_not_bend_the_carry():
    # Live, 2026-12-13: in turns of 8 deg/s and more the compass led the track flown by a median
    # of 16 deg. The carry takes the compass's turn, not its direction; the first version (nose)
    # flew the compass itself and overshot inside the turn.
    est = _estimator()
    one, two = _fly(est, turn=20.0, nose_lead=16.0)[-1].misses
    assert one.carry_m < 30.0 and two.carry_m < 80.0
    assert one.nose_m > 80.0 and two.nose_m > 2 * two.carry_m
    assert two.chord_m < two.nose_m / 2                    # the turned track, at the fixes' speed
    assert est.state(106.0).heading_source == "turned"


def test_the_speed_is_the_huds_within_its_ratio_of_the_fixes():
    # Live, 2026-12-13: the straight carry, at ADR 230's HUD speed, beat the last three fixes'
    # speed in level flight (59 m against 66 m at 1.5 s). The HUD says 300 m/s; the fixes, 220.
    est = _estimator()
    one = _fly(est, speed=220.0, hud_speed_kph=300.0 * 3.6)[-1].misses[0]
    assert one.carry_m == pytest.approx(80.0 * 1.5, abs=2.0)      # flown at the HUD's 300
    assert one.straight_m == pytest.approx(one.carry_m, abs=1.0)
    assert one.nose_m == pytest.approx(0.0, abs=1.0)               # the fixes' own speed
    assert one.chord_m == pytest.approx(0.0, abs=1.0)
    assert est.state(106.0).speed_source == "hud"


def test_a_hud_speed_out_of_ratio_gives_way_to_the_fixes():
    est = _estimator()
    one = _fly(est, speed=220.0, hud_speed_kph=600.0 * 3.6)[-1].misses[0]   # 2.7 times
    assert one.carry_m == pytest.approx(0.0, abs=1.0)
    assert est.state(106.0).speed_source == "fixes"


def test_the_first_fix_carries_at_the_huds_speed():
    est = _estimator()
    for k in range(6):
        est.add_heading(100.0 + 0.2 * k, 0.0)
        est.add_hud(100.0 + 0.2 * k, 720.0, 1000.0)
    est.add_fix(101.0, 0.0, 0.0)
    state = est.state(102.0)
    assert state.speed_source == "hud" and state.ground_speed_mps == pytest.approx(200.0)
    assert (state.x, state.z) == pytest.approx((0.0, 200.0), abs=1.0)


def test_without_a_compass_the_carry_follows_the_fixes_track():
    est = _estimator()
    _fly(est, compass=False, hdg0=0.0)
    state = est.state(106.5)
    assert state.heading_source == "track" and state.heading_deg == pytest.approx(0.0, abs=0.1)
    assert (state.x, state.z) == pytest.approx((0.0, 1625.0), abs=1.0)
    assert state.turn_deg_s is None


def test_a_stale_heading_holds_its_turn():
    est = _estimator(max_heading_age_s=1.0)
    est.add_heading(100.75, 0.0)              # the compass at the middle of the two fixes
    est.add_fix(100.0, 0.0, 0.0)
    est.add_fix(101.5, 0.0, 300.0)            # north at 200 m/s
    est.add_heading(101.5, 30.0)              # turned 30 deg since, then nothing
    state = est.state(103.5)
    assert state.heading_source == "turned" and state.heading_deg == pytest.approx(30.0)
    s30, c30 = math.sin(math.radians(30.0)), math.cos(math.radians(30.0))
    assert (state.x, state.z) == pytest.approx((400.0 * s30, 300.0 + 400.0 * c30), abs=1.0)
    # The first version flew the compass while it was fresh, then the track.
    anchor = est._anchors[-1]
    x, z, direction, source = est._carry(anchor, 103.5, chord_speed=True, compass=True)
    assert source == "track" and direction == pytest.approx(0.0)
    assert (x, z) == pytest.approx((200.0 * s30, 300.0 + 200.0 * c30 + 200.0), abs=1.0)


def test_the_compass_between_two_readings_is_interpolated_across_north():
    est = _estimator()
    est.add_heading(100.0, 350.0)
    est.add_heading(101.0, 10.0)
    assert est._heading_at(100.5) == pytest.approx(0.0)
    assert est._heading_at(100.25) == pytest.approx(355.0)
    assert est._heading_at(102.5) is None                     # 1.5 s from the nearest
    assert est._heading_at(101.8) == pytest.approx(10.0)      # only the later one is near


def test_no_direction_and_no_speed_give_no_state():
    est = _estimator()
    assert est.state(100.0) is None
    est.add_fix(100.0, 0.0, 0.0)              # one fix: no speed, no track, no compass
    assert est.state(100.5) is None


def test_no_state_past_max_carry():
    est = _estimator(max_carry_s=4.0)
    _fly(est, t_end=3.0)
    assert est.state(103.0 + 3.9) is not None
    assert est.state(103.0 + 4.1) is None


def test_a_jump_is_not_scored_and_starts_over():
    est = _estimator()
    results = _fly(est, fix_offset=lambda k, x, z: (x + 5000.0, z) if k == 24 else (x, z))
    jump = results[-1]
    assert jump.jump and not jump.misses and est.jumps == 1
    assert MAX_SPEED_MPS < 5000.0 / 1.5
    assert est.state(106.2).speed_source == "hud"       # the fixes start over from it


def test_a_gap_between_fixes_starts_the_speed_over():
    est = _estimator(max_fix_gap_s=3.0)
    est.add_hud(100.0, 720.0, 1000.0)
    est.add_fix(100.0, 0.0, 0.0)
    est.add_fix(101.5, 0.0, 300.0)
    est.add_fix(105.0, 0.0, 9000.0)           # 3.5 s on: not one flight with the others
    assert not est.add_fix(106.5, 0.0, 9300.0).jump
    assert est.state(106.5).ground_speed_mps == pytest.approx(200.0)


def test_a_new_map_forgets_the_fixes_but_not_the_compass():
    est = _estimator()
    _fly(est)
    est.reset_position()
    assert est.state(106.2) is None
    assert est.turn_rate(106.0) == pytest.approx(0.0)


def test_the_turn_rate_crosses_north():
    est = _estimator()
    for k, h in enumerate((350.0, 354.0, 358.0, 2.0, 6.0)):
        est.add_heading(100.0 + 0.2 * k, h)
    assert est.turn_rate(100.8) == pytest.approx(20.0)


def test_a_compass_misread_is_refused_until_it_repeats():
    est = _estimator()
    for k in range(5):
        assert est.add_heading(100.0 + 0.2 * k, 90.0)
    assert not est.add_heading(101.0, 270.0)          # 180 deg in 0.2 s
    assert est.turn_rate(101.0) == pytest.approx(0.0)
    assert not est.add_heading(101.2, 270.0)
    assert est.add_heading(101.4, 270.0)              # the third in a row starts over


def test_the_altitude_is_carried_at_its_rate_and_scored():
    est = _estimator()
    last = _fly(est, altitude=1000.0, vz=-50.0)[-1]
    assert last.alt_miss_m == pytest.approx(0.0, abs=1.0)
    state = est.state(106.0)
    assert state.altitude_m == pytest.approx(1000.0 - 50.0 * 6.0, abs=1.0)
    assert state.vz_mps == pytest.approx(-50.0)
    assert state.path_deg == pytest.approx(math.degrees(math.asin(-50.0 / 250.0)), abs=0.1)


def test_the_log_text_names_its_sources():
    est = _estimator()
    _fly(est)
    text = est.state(106.5).log_text()
    assert "gs=250(hud)" in text and "hdg=90(turned)" in text and "alt=1000" in text


# --- the monitor -------------------------------------------------------------------------


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class _Reader:
    ready = True

    def __init__(self, reading=(900, 1000)):
        self.reading = reading

    def read(self, crop):
        return self.reading


class _Compass:
    def __init__(self, heading=90.0):
        self.value = heading
        self.calls = 0

    def heading(self, crop):
        self.calls += 1
        return self.value


def _frame():
    return np.zeros((40, 40, 3), np.uint8)


def _monitor(*, active=None, padlock=False, keys=None, log_every_s=600.0):
    clock = _Clock()
    m = FlightStateMonitor((0.0, 0.0, 0.5, 0.5), (0.5, 0.5, 1.0, 1.0), estimator=_estimator(),
                           compass=_Compass(), reader=_Reader(), active_fn=active,
                           padlock_fn=lambda: padlock, keys_fn=keys, clock=clock,
                           log_every_s=log_every_s)
    return m, clock


def _crops():
    return np.zeros((20, 20, 3), np.uint8), np.zeros((20, 20, 3), np.uint8)


def _lines(caplog, text):
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


def test_a_fix_is_timed_by_the_picture_it_was_read_from():
    m, clock = _monitor()
    m._thread = object()                      # offer() runs only with the thread up
    frame = _frame()
    m.offer(frame, 42.0, None)                # the main loop's grab: the tick's frame
    m.offer(_frame(), 42.1, False)            # a pursuit grab after it
    clock.now = 50.0
    m.add_fix(frame, 0.0, 0.0, "MAP")
    assert m._est._fixes[-1][0] == 42.0
    # The terrain service is handed the minimap crop, a view of the frame: the same picture.
    m.add_fix(get_crop(frame, 0.8, 0.0, 1.0, 0.2), 1.0, 0.0, "MAP")
    assert m._est._fixes[-1][0] == 42.0 and m.counts()["untimed"] == 0
    m.add_fix(_frame(), 10.0, 0.0, "MAP")     # not the main loop's frame: the clock's time
    assert m._est._fixes[-1][0] == 50.0 and m.counts()["untimed"] == 1
    m.add_fix(get_crop(frame, 0.8, 0.0, 1.0, 0.2).copy(), 20.0, 0.0, "MAP")   # a copy is not
    assert m.counts()["untimed"] == 2


class _Terrain:
    """`observe` as the terrain service's: the reading for the crop it is handed."""

    def __init__(self, reading):
        self.reading = reading
        self.seen = []

    def observe(self, map_name, crop, bearing, altitude, altitude_rate, now, hud_horizontal=None):
        self.seen.append((map_name, crop, hud_horizontal))
        return self.reading


class _FixSink:
    def __init__(self, fail=False):
        self.fail = fail
        self.fixes = []

    def add_fix(self, picture, x, z, map_name):
        if self.fail:
            raise RuntimeError("busy")
        self.fixes.append((picture, x, z, map_name))


def _reading(fix=True):
    return TerrainReading(Fix(1.0, 120.0, -340.0, 0.9, 0.3) if fix else None, None if fix else "weak-match")


def test_the_relay_hands_each_fix_on_with_its_crop():
    reading = _reading()
    terrain, sink = _Terrain(reading), _FixSink()
    relay_fixes(terrain, sink)
    crop = np.zeros((4, 4, 3), np.uint8)
    assert terrain.observe("MAP", crop, 10.0, 900.0, -5.0, 1.0, hud_horizontal=250.0) is reading
    assert terrain.seen == [("MAP", crop, 250.0)]
    assert len(sink.fixes) == 1
    picture, x, z, map_name = sink.fixes[0]
    assert picture is crop and (x, z, map_name) == (120.0, -340.0, "MAP")


def test_the_relay_passes_no_fix_and_a_failure_never_costs_the_reading():
    terrain, sink = _Terrain(_reading(fix=False)), _FixSink()
    relay_fixes(terrain, sink)
    terrain.observe("MAP", None, None, None, None, 1.0)
    assert sink.fixes == []
    terrain = _Terrain(_reading())
    relay_fixes(terrain, _FixSink(fail=True))
    assert terrain.observe("MAP", None, 1.0, 900.0, 0.0, 1.0) is terrain.reading


def test_the_relay_wraps_a_real_terrain_service():
    from wingman.terrain_service import TerrainService
    terrain, sink = TerrainService({"enabled": False}), _FixSink()
    relay_fixes(terrain, sink)
    assert terrain.observe("MAP", np.zeros((4, 4, 3), np.uint8), 0.0, 900.0, 0.0, 1.0) is None
    assert sink.fixes == []


def test_no_monitor_leaves_observe_alone():
    terrain = _Terrain(_reading())
    original = terrain.observe
    relay_fixes(terrain, None)
    assert terrain.observe == original


def test_a_repeated_picture_is_counted_not_read():
    m, _clock = _monitor()
    m._thread = object()
    m.offer(_frame(), 1.0, True)
    assert m._pending is None and m.counts()["repeats"] == 1
    m.offer(_frame(), 1.1, False)
    m.offer(_frame(), 1.2, False)
    assert m._pending[2] == 1.2 and m.counts()["dropped"] == 1


def test_each_picture_gives_a_heading_and_a_reading():
    m, clock = _monitor()
    for k in range(5):
        m.process(*_crops(), 100.0 + 0.2 * k)
    c = m.counts()
    assert c["pictures"] == 5 and c["compass"] == 5 and c["altitude"] == 5
    assert m._est.turn_rate(100.8) == pytest.approx(0.0)


def test_the_compass_is_not_read_unless_the_padlock_is_known_off():
    m, _clock = _monitor(padlock=None)
    m.process(*_crops(), 100.0)
    assert m._compass.calls == 0 and m.counts()["padlock"] == 1 and m.counts()["compass"] == 0


def test_out_of_battle_the_state_starts_over():
    active = {"on": True}
    m, _clock = _monitor(active=lambda: active["on"])
    for k in range(5):
        m.process(*_crops(), 100.0 + 0.2 * k)
    m.add_fix(None, 0.0, 0.0, "MAP")
    active["on"] = False
    m.process(*_crops(), 101.0)
    assert m.current(101.0) is None and not m._est._headings


def test_a_new_map_starts_the_fixes_over():
    m, clock = _monitor()
    clock.now = 100.0
    m.add_fix(None, 0.0, 0.0, "A")
    clock.now = 101.5
    m.add_fix(None, 0.0, 300.0, "A")
    clock.now = 103.0
    m.add_fix(None, 5000.0, 5000.0, "B")
    assert len(m._est._fixes) == 1 and m.counts()["jumps"] == 0


def test_a_held_roll_key_is_judged_against_the_turn():
    held = {"keys": ("j",)}
    m, _clock = _monitor(keys=lambda: held["keys"])
    for k in range(12):                       # turning left at 20 deg/s
        m._compass.value = (90.0 - 20.0 * 0.2 * k) % 360.0
        m.process(*_crops(), 100.0 + 0.2 * k)
    assert m._roll_judged["agree"] >= 3 and m._roll_judged["against"] == 0
    held["keys"] = ("l",)                     # the other key: the turn has not reversed yet
    for k in range(12, 24):
        m._compass.value = (90.0 - 20.0 * 0.2 * k) % 360.0
        m.process(*_crops(), 100.0 + 0.2 * k)
    assert m._roll_judged["against"] >= 3


def test_the_fix_line_and_the_summary(caplog):
    caplog.set_level(logging.DEBUG, logger="wingman.flight_state")
    m, clock = _monitor(log_every_s=10.0)
    m._reader.reading = (900, 1000)
    t = 100.0
    for k in range(31):
        t = 100.0 + 0.2 * k
        clock.now = t
        m.process(*_crops(), t)
        if k % 5 == 0:
            m.add_fix(None, 250.0 * (t - 100.0), 0.0, "MAP")
    lines = _lines(caplog, "STATE: pos=")
    assert lines and ("miss 1.0s carry=0 straight=0 nose=0 chord=0 2.0s carry=0 straight=0 nose=0 "
                      "chord=0" in lines[-1])
    clock.now = 111.0
    m._summary(clock.now)
    summary = _lines(caplog, "FLIGHTSTATE: ")
    assert summary and "7 fixes" in summary[-1] and "1 back (1.0 s, 5): carried 0 m" in summary[-1]
    # The first fix has no speed yet (three readings make the HUD's), so it carries nothing.
    assert "2 back (2.0 s, 4)" in summary[-1] and "(ADR 240)" in summary[-1]
    assert "straight 0 m p90 0, nose 0 m p90 0, chord 0 m p90 0" in summary[-1]


def test_a_busy_estimator_skips_the_fix(caplog):
    m, _clock = _monitor(log_every_s=600.0)
    m._lock_timeout_s = 0.01
    m._est_lock.acquire()
    try:
        assert m.add_fix(None, 0.0, 0.0, "MAP") is None
        assert m.current() is None
    finally:
        m._est_lock.release()
    assert m.counts()["skipped"] == 1


# --- start -------------------------------------------------------------------------------


class _Analyzer:
    def __init__(self, crops=None):
        self.game_state = GameState.GAME_BATTLE
        self.crops = crops if crops is not None else {"MINIMAP": (0.8, 0.0, 1.0, 0.2),
                                                      "ALTITUDE_SPEED": (0.3, 0.6, 0.4, 0.7)}

    def get_respawn_cache_result(self):
        return (False, 0.0, "none")


class _Cap:
    def __init__(self):
        self.observers = []

    def add_frame_observer(self, fn):
        self.observers.append(fn)


def test_start_attaches_and_starts_the_monitor(caplog):
    caplog.set_level(logging.INFO, logger="wingman.flight_state")
    cap = _Cap()
    monitor = start_flight_state({"flight_state": {"enabled": True, "speed_fixes": 4}}, cap,
                                 _Analyzer(), padlock_fn=lambda: False)
    try:
        assert monitor is not None and cap.observers == [monitor.offer]
        assert monitor._est._speed_fixes == 4
        assert _lines(caplog, "FLIGHTSTATE: on")
    finally:
        monitor.stop()


def test_start_returns_none_when_off_or_unable():
    on = {"flight_state": {"enabled": True}}
    assert start_flight_state({}, _Cap(), _Analyzer()) is None             # off by default
    assert start_flight_state(on, object(), _Analyzer()) is None           # replay: no hook
    assert start_flight_state(on, _Cap(), _Analyzer(crops={"MINIMAP": (0, 0, 1, 1)})) is None
