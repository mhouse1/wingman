"""A fall in speed that no airbrake makes waits for a second reading (ADR 264).

On 2026-12-25 05:58:55 a speed of about 900 KPH was read as 163. The filter allowed a fall of
675 KPH between two readings, so it took the 163 and then turned away the true 1,006 and 1,298
after it. The speed was wrong for 10 s. Both sequences below are VEDA's, by the frames' times.
"""

import pathlib

import yaml

from wingman.telemetry import TelemetryProcessor

SHIPPED = yaml.safe_load(pathlib.Path("wingman/config.yaml").read_text(encoding="utf-8"))["telemetry"]

# 2026-12-25, seconds after 05:58:00, one digit lost at 55.091 and 61.083, digits added twice.
MISREAD = [(52.076, 853), (53.620, 763), (55.091, 163), (56.563, 1006), (58.065, 1298),
           (59.572, 10448), (61.083, 15), (62.581, 51498), (64.067, 1472), (65.574, 1420),
           (67.088, 1344), (68.577, 962)]
# 2026-12-20 23:56:26, a real near-stall: both HUD readers read every number.
NEAR_STALL = [(0.0, 986), (1.5, 907), (3.0, 192), (4.5, 120), (6.0, 111), (7.5, 121),
              (9.0, 164), (10.5, 207), (12.0, 268), (13.5, 362), (15.0, 428)]


def _speeds(readings, **over) -> list:
    """The speed the flight code sees after each reading."""
    proc = TelemetryProcessor({**SHIPPED, **over})
    seen = []
    for at, speed in readings:
        proc.update(speed, None, at)
        seen.append(proc.snapshot(at).speed.value)
    return seen


def test_a_lost_digit_never_becomes_the_speed():
    assert _speeds(MISREAD) == [853, 763, 763, 1006, 1298, 1298, 1298, None, 1472, 1420, 1344, 962]


def test_without_the_limit_it_stood_for_ten_seconds():
    """What the change is measured against."""
    assert _speeds(MISREAD, max_speed_fall_kph_s=0) == [
        853, 763, 163, 163, 163, None, 15, 15, 15, 1420, 1344, 962]


def test_a_real_near_stall_is_taken_on_its_second_reading():
    assert _speeds(NEAR_STALL) == [986, 907, 907, 120, 111, 121, 164, 207, 268, 362, 428]


def test_the_airbrake_is_not_held_back():
    """1,344 to 962 KPH in 1.5 s, 257 KPH/s, is the airbrake at work: taken at once."""
    assert _speeds([(0.0, 1344), (1.489, 962)]) == [1344, 962]


def test_a_host_that_reads_less_often_is_allowed_a_longer_fall():
    """At 3 s between readings, 900 to 350 KPH is only 183 KPH/s. A limit on the gap capped
    at 1.5 s would hold it, and Impulse would miss twice the slow spells."""
    assert _speeds([(0.0, 900), (3.0, 350)]) == [900, 350]


def test_a_longer_gap_never_allows_more_than_the_jump_limit():
    """300 KPH/s over 3 s would let 750 KPH go. The old limit of 675 still holds."""
    assert _speeds([(0.0, 900), (3.0, 150)]) == [900, 900]


def test_a_rise_is_judged_as_before():
    assert _speeds([(0.0, 500), (1.5, 1100)]) == [500, 1100]


def test_the_altitude_has_no_such_limit():
    proc = TelemetryProcessor(SHIPPED)
    proc.update(None, 3000, 0.0)
    proc.update(None, 2200, 1.5)
    assert proc.snapshot(1.5).altitude.value == 2200


def test_a_run_without_the_key_has_the_shipped_limit():
    assert TelemetryProcessor({}).max_speed_fall_kph_s == SHIPPED["max_speed_fall_kph_s"] == 300
