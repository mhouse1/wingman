"""ADR 263: the point run. Fly low through a control point, check the capture, come round again.

Most tests set what the perception reads off each picture, in the real readers' own types,
and hold a lost marker in the pursuit's real marker memory. The last one flies a small
aircraft through painted pictures that the real readers read.
"""

import math

import cv2
import numpy as np
import pytest

from wingman import point_run
from wingman.air_superiority import _LETTER_ROWS, ControlPointMarker
from wingman.icon_steering import RingIcon
from wingman.point_run import KIND, PointRun, PointRunTrial, drop_deg, marker_distance_m
from wingman.resupply import INDICATOR_RADIUS_PX, ResupplyMarkerMemory
from wingman.telemetry import TelemetrySignal, TelemetrySnapshot

RED, OURS, NOBODY = "red", "blue", "white"


def hud(kph=850, path=0.0, alt=1000.0, ts=0.0):
    """The HUD's telemetry with this airspeed, flight path (degrees) and altitude."""
    rate = kph / 3.6 * math.sin(math.radians(path))
    return TelemetrySnapshot(TelemetrySignal(kph, ts, float(kph), 0.0),
                             TelemetrySignal(int(alt), ts, float(alt), rate), taken_at_s=ts)


LEVEL = hud()


class Rng:
    """Draws the arm asked for."""

    def __init__(self, first: bool) -> None:
        self.first = first

    def random(self) -> float:
        return 0.0 if self.first else 0.999


def disc(letter, size, x=960.0, y=600.0, owner="red"):
    """A marker as the finder returns it; its letter is kept for the fake reader."""
    marker = ControlPointMarker(x, y, size, size, size * size // 3, 0.0, 0.95, owner)
    LETTERS[id(marker)] = (marker, letter)
    return marker


def pin(angle, area=90):
    turn = math.radians(angle)
    return RingIcon(960 + 249 * math.cos(turn), 600 + 249 * math.sin(turn), area, 20, 20,
                    float(angle), 2)


LETTERS: dict = {}


class Flight:
    """One pursuit's cycles: what each picture shows goes in, what it steers at comes out."""

    def __init__(self, monkeypatch, run_arm=True, **settings) -> None:
        LETTERS.clear()
        self.run = PointRun.from_config({"point_run": {"share": 0.5, **settings}})
        self.run.trial = PointRunTrial(0.5, rng=Rng(run_arm))
        self.run.new_round(None)
        self.memory = ResupplyMarkerMemory(hold_s=1.5)
        self.bar = {"A": RED, "B": RED, "C": RED}
        self.shown: list = []
        self.behind: list = []
        self.pins: dict = {}
        self.noted: list = []
        self.pulls: list = []
        self.frame = np.zeros((1200, 1920, 3), dtype=np.uint8)
        monkeypatch.setattr(point_run, "read_score_bar", lambda frame: self.bar)
        monkeypatch.setattr(point_run, "find_control_point_markers", self._markers)
        monkeypatch.setattr(point_run, "find_control_point_pins", lambda frame, owners: {
            k: v for k, v in self.pins.items() if self.bar[k] in owners})
        monkeypatch.setattr(point_run, "read_letter", self._letter)

    def _markers(self, frame, region_pct, occluded, owners):
        occluded.extend(m for m in self.behind if m.owner in owners)
        return [m for m in self.shown if m.owner in owners]

    def _letter(self, frame, x, y, diameter):
        return next(letter for marker, letter in LETTERS.values()
                    if (marker.x, marker.y, marker.width) == (x, y, diameter))

    def cycle(self, now, *shown, behind=(), pins=None, own=LEVEL, free=True, empty=False):
        self.shown, self.behind, self.pins = list(shown), list(behind), pins or {}
        seen = self.run.scan(self.frame, None, empty, self.noted.append, now=now)
        self.kind, marker, self.seen_pins = seen or (None, None, [])
        marker, stale = self.memory.resolve(marker, now, seeking=True)
        marker, stale, self.steer_pins, held = self.run.steer(
            marker, stale, self.seen_pins, lambda: own, free=free, now=now)
        pull = self.run.take_pull()
        if pull:
            self.pulls.append((pull[0], round(pull[1], 2)))
        assert self.run.take_pull() is None, "a pull is started once"
        return marker, stale, held

    def cycles(self, start, stop, *shown, step=0.25, **kw):
        """The same picture every `step` from `start` until `stop`; the last cycle's answer."""
        got, t = None, start
        while t < stop - 1e-9:
            got = self.cycle(t, *shown, **kw)
            t += step
        return got

    @property
    def phase(self):
        return self.run._run.phase if self.run._run else None


@pytest.fixture
def flight(monkeypatch):
    return Flight(monkeypatch)


# --- the trial ------------------------------------------------------------------------


def test_with_the_trial_off_no_picture_is_read(monkeypatch, caplog):
    run = PointRun.from_config({"point_run": {"share": 0.0}})
    monkeypatch.setattr(point_run, "read_score_bar", lambda frame: pytest.fail("read"))
    notes = []
    with caplog.at_level("DEBUG", logger="wingman"):
        run.new_round(lambda event, ts: notes.append(event))
        assert run.scan(None, None, False) is None
        marker = disc("A", 60)
        assert run.steer(marker, False, [], lambda: LEVEL, free=True) == (marker, False, [], False)
    assert (run.aim_y(700.0), run.take_pull(), run.pitch) == (700.0, None, None)
    assert run.summary_lines() == []
    assert notes == [] and caplog.messages == []


def test_a_missing_section_takes_the_schemas_defaults_and_is_off():
    run = PointRun.from_config({})
    assert not run.trial.enabled
    assert (run.start_within_m, run.level_m, run.max_passes, run.rest_s) == (4500, 1000, 3, 30)


@pytest.mark.parametrize("points, on", [({}, True), ({"enabled": True, "actuate": True}, True),
                                        ({"enabled": False}, False), ({"actuate": False}, False)])
def test_the_trial_is_off_where_no_control_point_is_flown_at(points, on):
    run = PointRun.from_config({**points, "point_run": {"share": 0.5}})
    assert run.trial.enabled is on


def test_a_round_is_drawn_logged_and_tagged(caplog):
    run = PointRun.from_config({"point_run": {"share": 0.5}})
    run.trial = PointRunTrial(0.5, rng=Rng(True))
    events = []
    with caplog.at_level("INFO", logger="wingman.point_run"):
        run.new_round(lambda event, ts: events.append(event))
        run.new_round(None)
        run.new_round(lambda event, ts: 1 / 0)          # a failed tag costs the tag alone
    assert events == ["point_arm_run"]
    assert caplog.messages[0] == "POINTRUN TRIAL: round 1 — run arm (ADR 263, share 0.50)"
    assert run.trial.rounds == 3


def test_a_pass_round_flies_as_before_and_reads_no_score_bar(monkeypatch, caplog):
    f = Flight(monkeypatch, run_arm=False)
    monkeypatch.setattr(point_run, "read_score_bar", lambda frame: pytest.fail("read"))
    with caplog.at_level("INFO", logger="wingman.point_run"):
        assert f.cycle(0.0, disc("A", 70)) == (None, False, False) and f.kind is None
    assert caplog.messages == []
    assert f.run.summary_lines() == ["POINTRUN: rounds drawn 1; runs: none"]


def test_the_other_modes_and_an_empty_aircraft_use_the_pursuits_own_scan(flight):
    flight.bar = None
    assert flight.cycle(0.0, disc("A", 60)) == (None, False, False) and flight.kind is None
    flight.bar = {"A": RED, "B": RED, "C": RED}
    assert flight.cycle(0.2, disc("A", 60), empty=True) == (None, False, False)
    assert flight.kind is None and flight.phase is None


# --- how a run starts and what it flies at ------------------------------------------------


def test_a_marker_says_how_far_off_its_point_is():
    """The median distance of 4,421 sightings, by size, to points placed by their bearings."""
    for size, away in ((25.5, 5522), (33.5, 4250), (41.5, 3291), (49.5, 2466), (57.5, 1669),
                       (65.5, 1241), (73.5, 822)):
        assert marker_distance_m(size) == pytest.approx(away, rel=0.1), size
    assert marker_distance_m(80) == marker_distance_m(95) == 550


def test_a_run_starts_on_a_near_marker(flight, caplog):
    far, near = disc("A", 31, y=700.0), disc("A", 32, y=700.0)
    assert flight.cycle(0.0, far) == (far, False, False), "4.6 km out: any other objective"
    with caplog.at_level("INFO", logger="wingman.point_run"):
        assert flight.cycle(0.2, near, own=hud(path=-5.0)) == (near, False, True)
    # 100 px under the centre is 5 deg, and the path is 5 deg down: 10 deg, over 4,488 m.
    assert caplog.messages == ["POINTRUN: run at A (the enemy's) starts, its marker 32 px "
                               "across: about 4.5 km out, 777 m above it (ADR 263)"]
    assert flight.kind == KIND and flight.phase == "approach"


def test_a_neutral_point_starts_one_too(flight, caplog):
    flight.bar = {"A": OURS, "B": NOBODY, "C": RED}
    marker = disc("B", 60, owner="white")
    with caplog.at_level("INFO", logger="wingman.point_run"):
        assert flight.cycle(0.0, marker)[2] is True
    assert "run at B (neutral) starts" in caplog.text


def test_no_run_starts_on_another_flyer_or_an_unread_letter(flight):
    marker = disc("A", 60)
    assert flight.cycle(0.0, marker, free=False) == (marker, False, False)
    unread = disc(None, 60, x=700.0)
    assert flight.cycle(0.2, unread) == (unread, False, False)
    flight.bar = {"A": OURS, "B": RED, "C": RED}        # an A drawn red while A is the team's
    assert flight.cycle(0.4, marker) == (marker, False, False)
    assert flight.phase is None


def test_a_run_keeps_to_its_own_point(flight):
    a, b = disc("A", 45, x=800.0), disc("B", 60, x=1200.0)
    flight.cycle(0.0, a)
    assert flight.cycle(0.2, a, b)[0] is a, "B is nearer, and waits"
    flight.cycle(0.4, b, pins={"A": pin(180), "B": pin(0)})
    assert [p.angle_deg for p in flight.seen_pins] == [180.0]


def test_with_no_run_the_nearest_point_and_every_pin_are_the_pursuits(flight):
    a, b = disc("A", 25, x=800.0), disc("B", 30, x=1200.0)
    assert flight.cycle(0.0, a, b) == (b, False, False)
    flight.cycle(2.0, pins={"A": pin(180, area=80), "C": pin(0, area=95)})
    assert [p.angle_deg for p in flight.seen_pins] == [0.0, 180.0]


# --- low --------------------------------------------------------------------------------


def _drop(distance, up, **over):
    return drop_deg(distance, up, **{"level_m": 1200, "above_m": 150, "max_dive_deg": 25,
                                     "max_below_deg": 8, **over})


def test_how_far_below_the_point_the_nose_goes():
    # 695 m over a point 4,000 m off: down to 150 m over the 2,739 m that are left before it
    # has to be level is 11.3 deg, 1.3 deg below the 10 deg the point is at.
    assert _drop(4000, -10) == pytest.approx(1.25, abs=0.05)
    assert _drop(4000, -20) == pytest.approx(5.0), "never steeper than 25 deg"
    assert _drop(2000, -14, max_dive_deg=60) == pytest.approx(8.0), "nor 8 deg below it"
    assert _drop(4000, -2) == 0.0, "140 m over it is low enough"
    assert _drop(1100, -30) == 0.0 and _drop(4000, 5) == 0.0 and _drop(4000, -40) == 0.0


def test_the_nose_goes_below_the_marker_while_the_aircraft_is_high(flight):
    marker = disc("A", 41)                              # 3,318 m off, dead ahead
    flight.cycle(0.0, marker, own=hud(path=-20.0))      # 1,135 m over it: 23.8 deg down is
    assert flight.run.aim_y(600.0) == pytest.approx(    # 200 m over it 1,000 m before it
        600 + 1150 * math.tan(math.radians(3.8)), abs=1)
    flight.cycle(0.2, own=hud(path=-20.0))              # one scan misses it
    assert flight.run.aim_y(600.0) > 660, "held with the marker in memory"
    flight.cycle(0.4, marker, own=hud(path=-1.0))
    assert flight.run.aim_y(600.0) == 600.0, "58 m over it"
    flight.cycle(0.6, marker, own=None)
    assert flight.run.aim_y(600.0) == 600.0, "no path to reckon from"


# --- through, and captured -----------------------------------------------------------------


def test_a_marker_lost_close_in_is_flown_through_and_the_nose_comes_up_before_it(flight, caplog):
    """70 px is 903 m by its size and 713 m at a last sight: over it 3.0 s on, at 236 m/s."""
    diving = hud(path=-5.0)
    flight.cycle(0.0, disc("A", 70), own=diving)
    assert flight.cycle(0.3, own=diving)[1:] == (True, True), "a flicker: the marker in memory"
    through, stale, on = flight.cycle(0.6, own=diving)
    assert (through.x, through.y, stale, on) == (960.0, 600.0, True, True)
    assert flight.phase == "through" and flight.cycles(0.8, 1.7, own=diving)[2] is True
    assert flight.pulls == [], "more than 300 m to go"
    with caplog.at_level("INFO", logger="wingman.point_run"):
        assert flight.cycle(1.8, own=diving) == (None, False, True)
    assert flight.pulls == [("control point A passed", 1.0)], "from -5 to +15 at 20 deg/s"
    assert flight.phase == "away" and flight.steer_pins == [] and flight.run.pitch == "hold"
    assert caplog.messages == ["POINTRUN: A passed (1 of 3), its marker last 70 px across, "
                               "0 m above it: climbing away"]


def test_the_pull_is_as_long_as_the_nose_needs(flight):
    for t, own, seconds in ((0.0, hud(path=-25.0), 2.0), (20.0, hud(path=-60.0), 2.5),
                            (40.0, None, 1.25)):
        flight.cycle(t, disc("A", 76, y=600.0), own=own)
        flight.cycles(t + 0.5, t + 3.0, own=own)
        assert flight.pulls.pop()[1] == seconds
        flight.bar = {**flight.bar, "A": OURS}
        flight.cycle(t + 3.0)
        flight.bar = {**flight.bar, "A": RED}


def test_a_pass_far_over_the_point_needs_no_pull(flight, caplog):
    flight.cycle(0.0, disc("A", 63, y=1000.0))          # 1,297 m off, 19 deg down, path level
    with caplog.at_level("INFO", logger="wingman.point_run"):
        flight.cycles(0.25, 5.0)
    assert flight.pulls == [] and "426 m above it: coming down" in caplog.text


def test_the_teams_color_ends_the_run_and_brings_the_nose_up(flight, caplog):
    flight.cycle(0.0, disc("A", 76))
    flight.bar = {**flight.bar, "A": OURS}
    with caplog.at_level("INFO", logger="wingman.point_run"):
        assert flight.cycle(0.6, own=hud(path=-5.0)) == (None, False, False)
    assert flight.pulls == [("control point A captured", 1.0)]
    assert caplog.messages == ["POINTRUN: run at A captured after 0.6s and 1 pass (ADR 263)"]
    assert flight.run.ends == {"captured": 1}
    assert flight.run.summary_lines() == ["POINTRUN: rounds drawn 1; runs: captured 1"]


def test_a_capture_after_the_pull_starts_no_second_one(flight):
    flight.cycle(0.0, disc("A", 76))
    flight.cycles(0.5, 2.5)
    flight.bar = {**flight.bar, "A": OURS}
    flight.cycle(2.5)
    assert [why for why, _s in flight.pulls] == ["control point A passed"]
    assert flight.run.ends == {"captured": 1}


@pytest.mark.parametrize("size, turns_at, how", [
    (68, 0.2, "captured"),              # 3.4 s before the point, as early as it was seen
    (45, 0.2, "taken by a teammate"),   # 11 s before it
    (76, 5.8, "captured"),              # 3.8 s after it: the reckoning may be late
    (76, 6.2, "taken by a teammate")])
def test_whose_capture_it_was_goes_by_the_time_over_the_point(flight, size, turns_at, how):
    flight.cycle(0.0, disc("A", size))
    flight.cycles(0.2, turns_at)
    flight.pulls.clear()
    flight.bar = {**flight.bar, "A": OURS}
    flight.cycle(turns_at)
    assert flight.run.ends == {how: 1}
    assert len(flight.pulls) == (size == 68), "it climbs away from its own capture alone"


# --- or again -----------------------------------------------------------------------------


def _passed(flight, at=0.0, **sight):
    """A pass over A with no capture, its marker last seen at `at`; when the straight leg ends."""
    flight.cycle(at, disc("A", 76, **sight), pins={})   # 662 m, 472 m to go: over it at 2.0 s
    flight.cycles(at + 0.5, at + 2.5)
    assert flight.phase == "away"
    return at + 472 / (850 / 3.6) + 1400 / (850 / 3.6)


def test_straight_on_first_then_a_flat_turn_to_the_pins_side(flight):
    turn_at = _passed(flight)                           # 7.9 s
    behind = {"A": pin(150), "B": pin(0)}
    assert flight.cycles(2.5, turn_at, pins=behind) == (None, False, True)
    assert flight.phase == "away" and flight.steer_pins == [], "the pin does not steer yet"
    flight.cycle(turn_at + 0.1, pins=behind)
    assert flight.phase == "turn"
    assert [p.angle_deg for p in flight.steer_pins] == [180.0], "level left: a bank, no pull"
    flight.cycle(turn_at + 1.0, pins={"A": pin(60)})
    assert [p.angle_deg for p in flight.steer_pins] == [180.0], "one side for the whole turn"
    near = disc("A", 50, x=300.0)
    assert flight.cycle(turn_at + 9.0, near) == (near, False, True), "in view: the next approach"
    assert flight.phase == "approach" and flight.run.pitch is None


@pytest.mark.parametrize("angle, x, side", [(-20, 900.0, 0.0), (95, 900.0, 180.0),
                                            (95, 1000.0, 0.0)])
def test_the_side_is_the_pins_and_the_markers_when_the_pin_gives_none(flight, angle, x, side):
    turn_at = _passed(flight, x=x)
    flight.cycles(2.5, turn_at + 0.5, pins={"A": pin(angle)})
    assert [p.angle_deg for p in flight.steer_pins] == [side]


def test_the_way_round_is_flown_400_m_over_the_point(flight):
    """The marker is dead ahead 662 m off on a level path at 1,000 m: the point's own height."""
    _passed(flight)
    behind = {"A": pin(180)}

    def pitch(at, alt, path):
        flight.cycle(at, pins=behind, own=hud(path=path, alt=alt, ts=at))
        return flight.run.pitch
    assert pitch(2.6, 1000, -10) == "hold", "the pull does not show yet"
    assert pitch(3.4, 1100, 2) == "up", "300 m to climb: 11 deg wanted"
    assert pitch(3.6, 1100, 2) == "hold", "one pulse, then a new reading and a gap"
    assert pitch(6.2, 1400, 12) == "down"
    assert pitch(9.0, 1410, 3) == "hold", "near enough"
    assert flight.phase == "turn"
    assert pitch(11.8, 1900, 0) == "down", "and from above it comes down"
    flight.cycle(12.0, pins=behind, own=None)
    assert flight.run.pitch == "hold", "no altitude: the bank alone"


def test_a_dive_on_the_way_round_is_pulled_level_at_once(flight):
    _passed(flight)
    flight.pulls.clear()
    dive = hud(path=-35.0, alt=1300, ts=4.0)
    flight.cycle(4.0, pins={"A": pin(180)}, own=dive)
    flight.cycle(4.2, pins={"A": pin(180)}, own=dive)
    assert flight.pulls == [("control point A coming round in a dive", 1.75)], "once a pull"


def test_a_marker_lost_far_out_is_no_pass(flight):
    flight.cycle(0.0, disc("A", 40, y=900.0))
    ahead, stale, held = flight.cycles(0.5, 1.5)
    assert (ahead.x, ahead.y, stale, held) == (960.0, 600.0, True, True), \
        "straight on, not down to where it was"
    assert flight.cycles(1.75, 2.5) == (None, False, False)
    assert flight.phase == "turn" and flight.run._run.passes == 0
    assert flight.cycle(2.5, pins={"A": pin(-170)}) == (None, False, True)
    assert [p.angle_deg for p in flight.steer_pins] == [180.0]


def test_a_point_inside_the_turns_circle_is_left_behind_first(flight):
    flight.cycle(0.0, disc("A", 45))
    abeam = {"A": pin(180)}
    flight.cycles(0.25, 20.0, pins=abeam)
    assert flight.phase == "turn"
    flight.cycles(20.0, 21.0, pins=abeam)
    assert flight.phase == "away" and flight.steer_pins == []
    flight.cycles(21.0, 27.0, pins=abeam)
    assert flight.phase == "turn"


def test_after_the_last_pass_the_point_is_given_up(flight, caplog):
    with caplog.at_level("INFO", logger="wingman.point_run"):
        for attempt in range(3):
            _passed(flight, at=10.0 * attempt)
            assert flight.run._run.passes == attempt + 1
            flight.cycles(10.0 * attempt + 2.5, 10.0 * attempt + (10 if attempt < 2 else 5.9),
                          pins={"A": pin(150)})
        assert flight.phase == "away", "over it at 22.0 s: its color may still change"
        flight.cycle(26.1, pins={"A": pin(150)})
    assert flight.phase is None and flight.run.ends == {"given up": 1}
    assert caplog.messages[-1] == ("POINTRUN: run at A given up, not captured after 26.1s "
                                   "and 3 passes (ADR 263)")


def test_a_covered_pin_is_held_for_a_moment(flight):
    flight.cycle(0.0, disc("A", 40))
    flight.cycles(0.25, 2.0)
    flight.cycle(2.0, pins={"A": pin(150)})
    assert flight.cycle(3.0) == (None, False, True)
    assert flight.cycle(3.6) == (None, False, False), "the target may have the steering now"
    assert flight.run.pitch is None


# --- behind terrain ---------------------------------------------------------------------


def test_a_point_behind_terrain_is_let_go_and_is_no_pass(flight):
    """Lost within the pass distance, but to a hill: straight ahead is into it."""
    flight.cycle(0.0, disc("A", 65))
    hill = disc("A", 64, x=970.0)
    assert flight.cycle(0.2, behind=[hill]) == (None, False, False)
    assert flight.noted == [[hill]]
    assert flight.cycles(0.5, 3.0, behind=[hill]) == (None, False, False)
    assert flight.run._run.passes == 0 and flight.pulls == [] and flight.run.pitch is None
    clear = disc("A", 66)
    assert flight.cycle(3.0, clear) == (clear, False, True), "clear again: the run goes on"


def test_a_point_behind_terrain_ahead_does_not_turn_the_way_out_back(flight):
    _passed(flight)
    assert flight.cycle(2.6, pins={"A": pin(90)}, behind=[disc(None, 30)]) == (None, False, True)
    assert flight.phase == "away"


def test_only_its_own_point_or_an_unread_one_hides_a_run(flight):
    flight.cycle(0.0, disc("A", 65))
    assert flight.cycle(0.2, behind=[disc("B", 40, x=300.0)])[2] is True
    assert flight.cycle(0.3, behind=[disc(None, 40, x=400.0)]) == (None, False, False)


# --- the other ends -----------------------------------------------------------------------


def test_a_point_given_up_on_is_flown_at_as_before_for_a_while(monkeypatch):
    flight = Flight(monkeypatch, max_s=2, rest_s=5)
    a, b = disc("A", 60, x=800.0), disc("B", 50, x=1200.0)
    flight.cycles(0.0, 2.5, a)
    assert flight.run.ends == {"given up": 1}
    assert flight.cycle(2.5, a) == (a, False, False), "any other objective for now"
    assert flight.cycle(3.0, a, b) == (b, False, True), "another point may start one"
    flight.cycles(3.25, 5.5, b)
    assert flight.cycles(5.5, 8.0, a)[2] is True, "its rest is over"


def test_a_point_out_of_sight_ends_the_run_without_a_rest(flight):
    a = disc("A", 45)
    flight.cycle(0.0, a)
    flight.cycles(0.5, 11.0, step=0.5)
    assert flight.run.ends == {"lost from sight": 1}
    assert flight.cycle(11.0, a)[2] is True


def test_empty_racks_a_new_round_and_a_new_pursuit_end_the_run(flight, caplog):
    a = disc("A", 45)
    with caplog.at_level("INFO", logger="wingman.point_run"):
        flight.cycle(0.0, a)
        assert flight.cycle(0.2, a, empty=True) == (None, False, False) or flight.phase is None
        flight.cycle(0.4, a)
        flight.run.new_round(None)
        flight.cycle(0.6)
        flight.cycle(0.8, a)
        flight.cycle(4.0)
    ends = [m.split(" after")[0] for m in caplog.messages if "broken off" in m]
    assert ends == ["POINTRUN: run at A broken off, every rack empty",
                    "POINTRUN: run at A broken off, the round is over",
                    "POINTRUN: run at A broken off, the pursuit ended"]
    assert flight.run.ends == {"broken off": 3}


def test_a_low_or_missing_airspeed_never_stretches_the_straight_run(flight):
    for t, own in ((0.0, hud(kph=18)), (20.0, None)):
        flight.cycle(t, disc("A", 63), own=own)         # 1,297 m
        flight.cycles(t + 0.5, t + 7.0, own=own)
        assert flight.run._run.passes == 1


# --- one flight through painted pictures ----------------------------------------------------


def _bgr(h, s, v):
    return cv2.cvtColor(np.uint8([[[h, s, v]]]), cv2.COLOR_HSV2BGR)[0, 0]


PAINT = {"red": (_bgr(2, 165, 255), _bgr(2, 195, 60)), "white": ((178,) * 3, (34,) * 3),
         "blue": (_bgr(114, 240, 255), _bgr(114, 240, 60))}


def _paint_disc(frame, x, y, diameter, letter, owner, rim=0.82):
    color, fill = PAINT[owner]
    r = diameter / 2
    left, top, side = int(x - r) - 1, int(y - r) - 1, int(diameter) + 3
    rows, cols = np.mgrid[top:top + side, left:left + side]
    radius = np.hypot(cols - x, rows - y) / r
    box = frame[top:top + side, left:left + side]
    box[radius <= 1.0] = fill
    drawn = np.array([[int(digit) for digit in row] for row in _LETTER_ROWS[letter]], np.uint8)
    w, h = max(3, round(diameter * 8 / 17)), max(4, round(diameter * 10 / 17))
    ink = cv2.resize(drawn, (w, h), interpolation=cv2.INTER_LINEAR) >= 5
    x0, y0 = round(x - w / 2) - left, round(y - h / 2) - top
    box[y0:y0 + h, x0:x0 + w][ink] = color
    box[(radius <= 1.0) & (radius >= rim)] = color


def paint(bar, marker=None, pin_deg=None):
    """A picture: the score bar, and A's marker (x, y, size) or its pin on the ring."""
    frame = np.full((1200, 1920, 3), (150, 120, 90), dtype=np.uint8)
    for letter, x in zip("ABC", (934.0, 960.0, 986.0), strict=True):
        _paint_disc(frame, x, 25.5, 20, letter, bar[letter], rim=0.74)
    if marker is not None:
        _paint_disc(frame, *marker, "A", bar["A"])
    if pin_deg is not None:
        turn = math.radians(pin_deg)
        x, y = 960 + INDICATOR_RADIUS_PX * math.cos(turn), 600 + INDICATOR_RADIUS_PX * math.sin(turn)
        _paint_disc(frame, x, y, 18, "A", bar["A"])
    return frame


class Aircraft:
    """Constant speed; the view is along the flight path. The game draws no marker nearer
    than 400 m."""

    def __init__(self, x, y, z, heading=0.0, path=0.0, speed=236.0) -> None:
        self.at = np.array([x, y, z], dtype=float)
        self.heading, self.path, self.speed = heading, path, speed

    def sees(self):
        """(distance, marker (x, y, size) or None, pin's direction or None) of a point at 0."""
        h, p = math.radians(self.heading), math.radians(self.path)
        ahead = np.array([math.cos(h) * math.cos(p), math.sin(h) * math.cos(p), math.sin(p)])
        right = np.array([-math.sin(h), math.cos(h), 0.0])
        up = np.cross(ahead, right)
        to = -self.at
        f, r, u = to @ ahead, to @ right, to @ up
        distance = float(np.linalg.norm(to))
        if f > 0:
            x, y = 960 + 1150 * r / f, 600 - 1150 * u / f
            if 160 < x < 1760 and 110 < y < 1090:
                size = next(px for px in range(80, 18, -1) if marker_distance_m(px) >= distance)
                return distance, (x, y, size) if distance > 400 else None, None
        return distance, None, math.degrees(math.atan2(-u, r))

    def fly(self, turn, pitch, dt):
        """Turn and pitch rates, deg/s."""
        self.heading += turn * dt
        self.path = max(-60.0, min(60.0, self.path + pitch * dt))
        h, p = math.radians(self.heading), math.radians(self.path)
        self.at += self.speed * dt * np.array(
            [math.cos(h) * math.cos(p), math.sin(h) * math.cos(p), math.sin(p)])


def _rate(error_px, limit):
    return 0.0 if abs(error_px) < 30 else math.copysign(min(limit, abs(error_px) / 20), error_px)


def test_a_flight_comes_down_misses_comes_round_and_captures(caplog):
    """From 3.6 km out and 900 m up. The first pass is no capture (someone contests the
    point), so the aircraft flies on, turns back flat, and the second is one."""
    run = PointRun.from_config({"point_run": {"share": 0.5}})
    run.trial = PointRunTrial(0.5, rng=Rng(True))
    run.new_round(None)
    memory = ResupplyMarkerMemory(hold_s=1.5)
    jet = Aircraft(-3500.0, 200.0, 900.0, path=-5.0)
    bar = {"A": RED, "B": OURS, "C": OURS}
    pull_until, nose, pulls, lowest, nearest, came_back = 0.0, 0.0, [], 1e9, [1e9], False
    dt, t = 0.3, 0.0
    with caplog.at_level("INFO", logger="wingman.point_run"):
        while t < 90.0 and "captured after" not in caplog.text:
            distance, marker, pin_deg = jet.sees()
            lowest = min(lowest, jet.at[2])
            if pulls and not came_back and distance > 1000:
                came_back = True
                nearest.append(1e9)
            nearest[-1] = min(nearest[-1], distance)
            if came_back and distance < 400:
                bar["A"] = OURS
            _kind, seen, pins = run.scan(paint(bar, marker, pin_deg), None, False, now=t)
            target, stale = memory.resolve(seen, t, seeking=True)
            own = hud(path=jet.path, alt=2000 + jet.at[2], ts=t)
            target, stale, pins, held = run.steer(target, stale, pins, lambda own=own: own,
                                                  free=t >= pull_until, now=t)
            pull = run.take_pull()
            if pull:
                pulls.append((pull[0], round(jet.path)))
                pull_until, nose = t + pull[1], 0.0
            assert held or bar["A"] == OURS
            if t < pull_until:
                jet.fly(0.0, 20.0, dt)
            elif target is not None:
                jet.fly(_rate(target.x - 960, 15), -_rate(run.aim_y(target.y) - 600, 15), dt)
            else:                       # the bank alone, and 0.6 s of pitch key a pulse
                nose = {"up": 0.6, "down": -0.6}.get(run.pitch, nose)
                bank = 0.0 if not pins else 15.0 if pins[0].angle_deg == 0.0 else -15.0
                jet.fly(bank, math.copysign(20.0, nose) if nose else 0.0, dt)
                nose = 0.0 if abs(nose) <= dt + 1e-9 else nose - math.copysign(dt, nose)
            t += dt
    text = caplog.text
    assert "run at A (the enemy's) starts" in text and "A passed (1 of 3)" in text
    assert "and 2 passes" in text and run.ends == {"captured": 1}
    assert [why for why, _path in pulls] == ["control point A passed", "control point A captured"]
    assert all(path > -16 for _why, path in pulls), "from 14 deg above it, no steeper"
    assert nearest[0] < 200 and nearest[1] < 400 and lowest > -30, (nearest, lowest)


# --- in the pursuit's own loop --------------------------------------------------------------


def _pursuit(monkeypatch, caplog, eyes, *, run_arm=True, rate=0.0, target=(0.2, 0.0),
             run_s=1.0, **kwargs):
    """The real steering loop. `eyes(seconds)` gives A's marker and its pin, each or None;
    a target is in view all the time, `target` from the centre."""
    import time

    import wingman.controller as controller_module
    from test_pursuit_mode import (_ICON_ALL, _PT_ON, _BlankCapture, _keys, _make_ctrl,
                                   _quiet_search, _TelemetryAnalyzer, _TrackerStub,
                                   _wait_for_pursuit_to_settle)
    _quiet_search(monkeypatch)
    began = time.monotonic()

    def seen(which):
        return eyes(time.monotonic() - began)[which]
    monkeypatch.setattr(point_run, "read_score_bar", lambda frame: dict.fromkeys("ABC", RED))
    monkeypatch.setattr(point_run, "find_control_point_markers",
                        lambda *_a: [marker for marker in (seen(0),) if marker])
    monkeypatch.setattr(point_run, "find_control_point_pins",
                        lambda *_a: {"A": pin} if (pin := seen(1)) else {})
    monkeypatch.setattr(point_run, "read_letter", lambda *_a: "A")
    # What the pursuit looks with in a `pass` round.
    monkeypatch.setattr(controller_module, "find_control_point_marker", lambda _f, **_kw: seen(0))
    monkeypatch.setattr(controller_module, "find_control_point_ring_icons", lambda _f, _c=None: [])
    ctrl = _make_ctrl(monkeypatch, analyzer=kwargs.pop("analyzer", None)
                      or _TelemetryAnalyzer(alt=1000.0, rate=rate),
                      capture=_BlankCapture(), pursuit_enabled=True, pursuit_max_duration_s=0.0,
                      sustained_hold_enabled=True, icon_steering=_ICON_ALL,
                      air_superiority={**_PT_ON, "point_run": {"share": 0.5}}, **kwargs)
    ctrl._point_run.trial = PointRunTrial(0.5, rng=Rng(run_arm))
    ctrl.point_run_new_round()
    ctrl.set_target_tracker(_TrackerStub(visible=True, error_norm=target[0],
                                         error_norm_y=target[1]))
    with caplog.at_level("DEBUG", logger="wingman"):
        ctrl.pursue_and_engage(defer_switch_until_empty=True, weapon_already_switched=True)
        time.sleep(run_s)
        ctrl.stop_eject_sequence("respawn_detected")
        _wait_for_pursuit_to_settle(ctrl)
    return _keys(ctrl), [record.getMessage() for record in caplog.records]


@pytest.mark.parametrize("run_arm, pressed, not_pressed", [(True, "j", "l"), (False, "l", "j")])
def test_the_run_flies_at_its_marker_past_a_nearer_target(monkeypatch, caplog, run_arm, pressed,
                                                          not_pressed):
    """The marker is to the left, a target nearer the centre to the right."""
    marker = disc("A", 45, x=600.0, y=600.0)
    keys, messages = _pursuit(monkeypatch, caplog, lambda t: (marker, None), run_arm=run_arm)
    assert ("key_press", pressed) in keys and ("key_press", not_pressed) not in keys
    assert any("AIRSUP: marker=(600,600)" in m and f"control={run_arm}" in m for m in messages)


def test_the_way_round_is_the_bank_alone_past_a_target_and_the_resupply(monkeypatch, caplog):
    """A is lost 3.4 km out, 360 m below, and its pin is to the left; the target and the
    resupply's marker are to the right. No pull: the turn is flat."""
    import wingman.controller as controller_module
    from test_pursuit_mode import _TelemetryAnalyzer

    from wingman.resupply import ResupplyMarker

    class Spent(_TelemetryAnalyzer):
        """Two of four missiles gone: the resupply is wanted, not needed."""
        reads = 0

        def get_ammo_missiles(self):
            self.reads += 1
            return 4 if self.reads < 3 else 2
    monkeypatch.setattr(controller_module, "find_resupply_marker",
                        lambda _frame, **_kw: ResupplyMarker(1400, 600, 40, 40, 300, 180))
    marker = disc("A", 40, y=722.0)
    keys, messages = _pursuit(
        monkeypatch, caplog, lambda t: (marker, None) if t < 0.5 else (None, pin(170)),
        analyzer=Spent(alt=1000.0), empty_confirm_reads=1, resupply_priority_actuate=True,
        target=(0.5, 0.0), run_s=3.2)
    turned = next(i for i, m in enumerate(messages) if "POINTRUN: at=A phase=turn" in m)
    assert any("act=bankleft" in m and "act=bankleft+" not in m for m in messages[turned:])
    assert ("key_press", "j") in keys and ("key_press", "l") not in keys
    assert ("key_press", "i") not in keys, "no pull"
    assert not any("rearm focus begins" in m for m in messages)
    assert any("keeps the steering; resupply marker at (1400,600) waits" in m for m in messages)


def test_the_pull_before_a_point_is_timed_from_the_flight_path(monkeypatch, caplog):
    """20 m/s down at 900 KPH is a path of -4.6 deg: 1.0 s of nose-up to +15."""
    marker = disc("A", 80)
    keys, messages = _pursuit(monkeypatch, caplog, rate=-20.0, run_s=2.4,
                              eyes=lambda t: (marker, None) if t < 0.3 else (None, pin(90)))
    assert ("POINTRUN: pull, nose up and afterburner for 1.0s (control point A passed)"
            in messages)
    assert any("A passed (1 of 3), its marker last 80 px across" in m for m in messages)
    up = [kind for kind, key in keys if key == "i"]
    assert up[:2] == ["key_press", "key_release"], up
    assert ("key_press", "l") not in keys, "the target waits"


def test_the_marked_objectives_two_log_lines(caplog):
    """What the pursuit logs of the objective it flies at, moved out of the loop unchanged."""
    import logging

    from wingman import objective_log
    log = objective_log.MarkedObjectiveLog(logging.getLogger("wingman.test"))
    clock = [100.0]
    with caplog.at_level("DEBUG", logger="wingman.test"):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(objective_log.time, "time", lambda: clock[0])
            marker = disc("A", 40, x=600.0, y=300.0)
            log.view("AIR SUPERIORITY", marker, [], False, True)
            log.view("AIR SUPERIORITY", None, [pin(180)], True, True)
            clock[0] = 101.9
            log.view("AIR SUPERIORITY", None, [], False, True)
            clock[0] = 102.0
            log.view("AIR SUPERIORITY", None, [], False, True)
            log.view("AIR SUPERIORITY", None, [pin(180)], False, False)
        log.state("AIRSUP", marker, "40x40", [pin(180)], stale=False, proposed=True, control=True,
                  search=False, steering=True)
        log.state("AIRSUP", None, "-", [], stale=False, proposed=False, control=False,
                  search=False, steering=True)
    assert caplog.messages == [
        "AIR SUPERIORITY: marker in view at (600,300) (steering to it)",
        "AIR SUPERIORITY: out of view for 2.0s",
        "AIR SUPERIORITY: pin on the ring at +180 deg (shadow)",
        "AIRSUP: marker=(600,300) stale=False pin=+180 proposed=True control=True search=False "
        "mode=actuate size=40x40"]
