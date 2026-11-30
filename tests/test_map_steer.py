"""ADR 205: steering toward a point on the map (wingman/map_steer.py, scripts/airspace-steer.py)."""

import importlib.util
import sys
from pathlib import Path

import pytest

from wingman.map_steer import MapPointSteer, relative_bearing

_SPEC = importlib.util.spec_from_file_location("airspace_steer", Path("scripts/airspace-steer.py"))
st = importlib.util.module_from_spec(_SPEC)
sys.modules["airspace_steer"] = st
_SPEC.loader.exec_module(st)


def test_relative_bearing_is_positive_right_of_the_nose_and_wraps():
    assert relative_bearing(0.0, 90.0) == 90.0             # facing north, east is to the right
    assert relative_bearing(90.0, 0.0) == -90.0            # facing east, north is to the left
    assert relative_bearing(350.0, 10.0) == pytest.approx(20.0)
    assert relative_bearing(10.0, 350.0) == pytest.approx(-20.0)
    assert relative_bearing(0.0, 180.0) == -180.0          # dead astern is one value, not two


def test_a_point_off_the_nose_gives_the_engage_steering_error():
    steer = MapPointSteer()
    cmd = steer.command(0.0, 0.0, 0.0, 1000.0, 1000.0)    # facing north (+z), the point to the north-east
    assert cmd.kind == "steer" and cmd.reason == "steering"
    assert cmd.relative_deg == pytest.approx(45.0) and cmd.error_norm == pytest.approx(0.5)
    assert cmd.distance_m == pytest.approx(1414.2, abs=0.1)
    left = steer.command(0.0, 0.0, 90.0, 0.0, 1000.0)     # facing east, the point to the north
    assert left.error_norm == pytest.approx(-1.0)          # 90 deg left is full deflection


def test_a_point_ahead_or_no_heading_gives_no_command():
    steer = MapPointSteer()
    ahead = steer.command(0.0, 0.0, 5.0, 0.0, 3000.0)
    assert (ahead.kind, ahead.reason, ahead.error_norm) == ("none", "on-course", None)
    blind = steer.command(0.0, 0.0, None, 0.0, 3000.0)
    assert (blind.kind, blind.reason, blind.relative_deg) == ("none", "no-heading", None)


def test_a_point_astern_commits_the_turn_until_it_is_forward():
    """A point near 180 deg has an unstable sign: the turn keeps its side through the tail."""
    steer = MapPointSteer()
    first = steer.command(0.0, 0.0, 0.0, 300.0, -3000.0)  # behind, a little right: +174 deg
    assert first.reason == "steering-rear-commit" and first.error_norm == 1.0
    across = steer.command(0.0, 0.0, 0.0, -300.0, -3000.0)  # now a little left: -174 deg
    assert across.error_norm == 1.0                          # still turning right
    forward = steer.command(0.0, 0.0, 0.0, -3000.0, 300.0)  # -84 deg: forward, released
    assert forward.reason == "steering" and forward.error_norm == pytest.approx(-84.3 / 90.0, abs=0.01)
    steer.reset()
    assert steer.command(0.0, 0.0, 0.0, -300.0, -3000.0).error_norm == -1.0


def _ms_line(t, text, level="DEBUG"):
    whole = int(t)
    return f"2026-11-28 01:{whole // 60:02d}:{whole % 60:02d},{int(round((t - whole) * 1000)):03d} [{level}] {text}\n"


def _log(tmp_path, mirror=False):
    """A run banking right from north onto the re-arm point at (1500, 2400), confirmed at 14 s."""
    track = [(0.0, 0.0, 0.0, 0.0), (1.5, 0.0, 300.0, 10.0), (3.0, 60.0, 600.0, 25.0),
             (4.5, 200.0, 880.0, 40.0), (6.0, 420.0, 1150.0, 48.0), (7.5, 700.0, 1450.0, 50.0),
             (9.0, 1000.0, 1800.0, 45.0), (10.5, 1500.0, 2400.0, 40.0)]
    lines = []
    for t, x, z, h in track:
        hdg = (360.0 - h) % 360.0 if mirror else h
        lines.append(_ms_line(t, f"TERRAIN: map=CRUCIBLE fix={x:.0f},{z:.0f} score=0.96/0.54 ground=0"))
        lines.append(_ms_line(t + 0.01, f"BT[active]: selected=Pursuit missiles=0 alt=1500 hdg={hdg:.0f}"))
    lines.append(_ms_line(14.0, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit", "INFO"))
    log = tmp_path / "wingman_x.log"
    log.write_text("".join(lines))
    return str(log)


def test_on_a_logged_approach_the_command_agrees_with_the_turn_flown(tmp_path):
    turns, offs = st.checks(_log(tmp_path))
    assert turns and all((err > 0) == (turn > 0) for _, _, err, turn in turns)
    s = st.tally(turns, offs, MapPointSteer().deadzone_deg)
    assert s["agree"] == s["n"] and s["fixes"] == len(offs) == 7   # every fix before the point itself
    assert "agreed in sign on" in st.report(s)


def test_a_mirrored_heading_fails_the_check(tmp_path):
    """The check can fail: with the compass read anticlockwise most turns disagree."""
    turns, offs = st.checks(_log(tmp_path, mirror=True))
    s = st.tally(turns, offs, MapPointSteer().deadzone_deg)
    assert s["n"] >= 4 and s["agree"] < s["n"] / 2
