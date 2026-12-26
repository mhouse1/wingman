"""Air superiority: the red control points A, B and C (operator, 2026-10-09).

"similar to prioritytarget ... implement steering towards air superiority
icons A, B, or C, if the icons are red, the small icons indicates the direction
to steer towards ... it flies towards the A mark because it is a target on
screen and closer rather than steer towards B, it should fly through A then
proceed with B."

The fixtures are crops of the operator's screenshots of that day
(tests/test-output/air-superiority), put back where they were, and two
look-alikes the first version found on the archived frames.
"""

from pathlib import Path

import cv2
import numpy as np
import pytest

from wingman.air_superiority import (
    find_control_point_marker,
    find_control_point_markers,
    find_control_point_pins,
    find_control_point_ring_icons,
    read_letter,
    read_score_bar,
)
from wingman.priority_target import find_priority_marker, find_priority_ring_icons
from wingman.resupply import find_resupply_marker, find_resupply_ring_icons
from tests.pin_ring import on_new_ring

FIXTURES = Path(__file__).parent / "fixtures"
# What the pursuit passes: the tracker's acquisition region.
ACQUISITION = (0.0, 0.09, 1.0, 0.95)


def _crop(name):
    crop = cv2.imread(str(FIXTURES / name))
    assert crop is not None, name
    return crop


def _frame(*placed):
    """A 1920x1200 frame holding each (name, origin) crop at its own place."""
    frame = np.zeros((1200, 1920, 3), dtype=np.uint8)
    for name, (left, top) in placed:
        crop = _crop(name)
        frame[top:top + crop.shape[0], left:left + crop.shape[1]] = crop
    return frame


# 22 to 56 px across. The first is prioritize_direct_target.png: the A disc
# inside its ring of arcs, with the crosshair drawn across its outline. In the
# third the letter touches the outline, so the two are one red component.
@pytest.mark.parametrize("name, origin, expected", [
    ("airsup_marker_reticle.png", (836, 502), (936, 602)),
    ("airsup_marker_far.png", (1064, 406), (1104, 446)),
    ("airsup_marker_letter_touching.png", (600, 410), (660, 470)),
    ("airsup_marker_mid.png", (804, 432), (874, 502)),
])
def test_a_red_control_point_in_view_is_found_at_its_disc(name, origin, expected):
    marker = find_control_point_marker(_frame((name, origin)), region_pct=ACQUISITION)

    assert marker is not None
    assert marker.x == pytest.approx(expected[0], abs=3)
    assert marker.y == pytest.approx(expected[1], abs=3)


def test_of_two_points_in_view_the_larger_is_the_one_to_fly_at():
    """The nearer point is drawn larger (operator: "a target on screen and
    closer")."""
    frame = _frame(("airsup_marker_far.png", (1064, 406)),
                   ("airsup_marker_mid.png", (504, 432)))

    marker = find_control_point_marker(frame, region_pct=ACQUISITION)

    assert (round(marker.x), round(marker.y)) == (574, 502)
    assert marker.width == 45


def test_the_arcs_around_the_disc_are_not_markers_of_their_own():
    """Each arc is as red as the disc and has a square box; it is one corner
    of a circle."""
    frame = _frame(("airsup_marker_reticle.png", (836, 502)))
    frame[572:632, 906:966] = 0                # the disc gone, the four arcs left

    assert find_control_point_marker(frame, region_pct=ACQUISITION) is None


@pytest.mark.parametrize("name, origin", [
    ("airsup_neg_squad_tag.png", (1102, 920)),    # a squad tag's boxed letter
    ("airsup_neg_red_crown.png", (0, 75)),        # an enemy's crown, drawn in the same red
])
def test_red_lookalikes_are_not_control_points(name, origin):
    frame = _frame((name, origin))

    assert find_control_point_marker(frame, region_pct=ACQUISITION) is None
    assert find_control_point_ring_icons(frame) == []


def test_the_score_bars_circled_letters_are_not_markers():
    """The score bar shows A, B and C in the same circles, above the region."""
    frame = _frame(("airsup_marker_far.png", (920, 0)))

    assert find_control_point_marker(frame, region_pct=ACQUISITION) is None


def test_the_minimaps_circled_letters_are_not_markers():
    frame = _frame(("airsup_marker_far.png", (1700, 150)))

    assert find_control_point_marker(frame, region_pct=ACQUISITION) is None


def test_what_is_not_a_color_frame_has_no_control_point():
    assert find_control_point_marker(object()) is None
    assert find_control_point_marker(np.zeros((1200, 1920), dtype=np.uint8)) is None
    assert find_control_point_ring_icons(object()) == []


# The red pin on the indicator ring: a circle around the letter and a pointer.
@pytest.mark.parametrize("name, origin, angle", [
    ("airsup_pin_right.png", (1126, 625), 16),
    ("airsup_pin_lower_right.png", (1115, 653), 24),
    ("airsup_pin_below_beside_blue.png", (865, 763), 108),
    ("airsup_pin_left.png", (728, 536), -170),
])
def test_a_red_pin_on_the_ring_gives_the_direction(name, origin, angle):
    icons = find_control_point_ring_icons(_frame((name, on_new_ring(name, origin))))

    assert len(icons) == 1
    assert icons[0].angle_deg == pytest.approx(angle, abs=2)


def test_every_red_pin_on_the_ring_is_returned():
    """Two points the enemy holds, two pins: the icon law picks one and keeps
    to it."""
    frame = _frame(*((name, on_new_ring(name, origin)) for name, origin in (
        ("airsup_pin_lower_right.png", (1115, 653)),
        ("airsup_pin_below_beside_blue.png", (865, 763)))))

    assert sorted(icon.angle_deg for icon in find_control_point_ring_icons(frame)) == [
        pytest.approx(24, abs=2), pytest.approx(108, abs=2)]


def test_a_blue_pin_is_not_a_point_to_take():
    """Blue is a point the own team holds (operator: "if the icons are red")."""
    name = "airsup_pin_blue.png"
    assert find_control_point_ring_icons(_frame((name, on_new_ring(name, (1129, 553))))) == []


@pytest.mark.parametrize("name, origin", [
    ("airsup_pin_under_blue_pin.png", (728, 586)),   # prioritize_direct_target.png: B under C
    ("airsup_pin_touching_jet.png", (724, 612)),     # B merged with an aircraft icon
])
def test_a_pin_another_icon_covers_is_not_read(name, origin):
    """Known limit: the circle is no longer closed, or no longer its own
    component. The aircraft icon over it points the same way."""
    assert find_control_point_ring_icons(_frame((name, on_new_ring(name, origin)))) == []


def test_a_red_pin_off_the_ring_is_not_a_direction():
    # The same crop 120 px further out: the pin's shape, not on the ring.
    left, top = on_new_ring("airsup_pin_left.png", (728, 536))
    assert find_control_point_ring_icons(_frame(("airsup_pin_left.png", (left - 120, top)))) == []


def test_control_points_are_neither_the_crown_nor_the_resupply_point():
    frame = _frame(("airsup_marker_mid.png", (804, 432)),
                   ("airsup_pin_left.png", on_new_ring("airsup_pin_left.png", (728, 536))))

    assert find_priority_marker(frame, region_pct=ACQUISITION) is None
    assert find_priority_ring_icons(frame) == []
    assert find_resupply_marker(frame, region_pct=ACQUISITION) is None
    assert find_resupply_ring_icons(frame) == []


@pytest.mark.parametrize("name, origin", [
    ("priority_marker_near.png", (1056, 579)),
    ("priority_marker_mid.png", (752, 578)),
    ("priority_pin_cloud.png", (852, 748)),
    ("priority_pin_beside_resupply_pin.png", (916, 360)),
    ("resupply_pos_ring_near.png", (827, 760)),
    ("resupply_pin_left.png", (716, 557)),
    ("icon_ring_nose_down.png", (0, 0)),          # the reference red aircraft icon
    ("icon_ring_near_jet.png", (0, 0)),
    ("icon_ring_lower_right.png", (0, 0)),
])
def test_the_yellow_objectives_and_the_red_aircraft_icons_are_not_control_points(name, origin):
    frame = _frame((name, on_new_ring(name, origin) if "_pin" in name else origin))

    assert find_control_point_marker(frame, region_pct=ACQUISITION) is None
    assert find_control_point_ring_icons(frame) == []



# ---------------------------------------------------------------------------
# Behind terrain (operator, 2026-10-16): "it flew into terrain trying to capture
# 'B' ... when objectives are shaded in that color it means its behind terrain,
# in that case it should ignore that target". Drawn behind terrain the disc is
# its outline and letter only, paler, with the ground showing through: cut from
# the operator's two screenshots of that flight (20:49:30 and 20:49:31), one
# over the desert and one over the own aircraft's tail.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["airsup_marker_behind_terrain.png",
                                  "airsup_marker_behind_terrain_over_jet.png"])
def test_a_control_point_behind_terrain_is_not_returned(name):
    behind = []
    frame = _frame((name, (900, 500)))
    assert find_control_point_marker(frame, region_pct=ACQUISITION, occluded=behind) is None
    if name == "airsup_marker_behind_terrain.png":
        assert len(behind) == 1 and behind[0].fill < 0.5
        assert behind[0].x == pytest.approx(950, abs=4)


def test_an_objective_in_view_wins_over_a_larger_one_behind_terrain():
    behind = []
    frame = _frame(("airsup_marker_behind_terrain.png", (900, 500)),
                   ("airsup_marker_far.png", (1300, 406)))
    marker = find_control_point_marker(frame, region_pct=ACQUISITION, occluded=behind)
    assert marker is not None and marker.x == pytest.approx(1340, abs=3)
    assert len(behind) == 1


@pytest.mark.parametrize("name, origin", [
    ("airsup_marker_reticle.png", (836, 502)), ("airsup_marker_far.png", (1064, 406)),
    ("airsup_marker_letter_touching.png", (600, 410)), ("airsup_marker_mid.png", (804, 432))])
def test_a_disc_in_view_is_its_dark_fill_inside(name, origin):
    marker = find_control_point_marker(_frame((name, origin)), region_pct=ACQUISITION)
    assert marker.fill >= 0.9


def test_the_pursuit_logs_a_control_point_behind_terrain_and_flies_on(monkeypatch, caplog):
    from test_pursuit_mode import _make_ctrl
    ctrl = _make_ctrl(monkeypatch, air_superiority={"enabled": True, "actuate": True})
    frame = _frame(("airsup_marker_behind_terrain.png", (900, 500)))
    with caplog.at_level("INFO", logger="wingman.controller"):
        kind, marker, pins = ctrl._scan_marked_objective(frame)
        ctrl._scan_marked_objective(frame)            # rate-limited: one line
    assert marker is None and kind is None
    lines = [r.getMessage() for r in caplog.records if "behind terrain" in r.getMessage()]
    assert len(lines) == 1 and lines[0].startswith("AIRSUP: control point at (950,550)")


# -- ADR 263: which point it is, a neutral point, and the score bar ---------------------
# Crops of the pictures of 2026-12-15 to 23, put back where they were.

MARKERS = [
    ("marker_a_far.png", (1295, 568), "A", 24, "red"),
    ("marker_a_near.png", (794, 433), "A", 73, "red"),
    ("marker_b_far.png", (437, 449), "B", 27, "red"),
    ("marker_b_near.png", (954, 545), "B", 84, "red"),
    ("marker_c_mid.png", (1366, 622), "C", 49, "red"),
    ("marker_c_near.png", (655, 404), "C", 64, "red"),
    ("marker_b_neutral.png", (1036, 563), "B", 47, "white"),
    ("marker_b_neutral_near.png", (727, 557), "B", 61, "white"),
]


@pytest.mark.parametrize("name, origin, letter, size, owner", MARKERS)
def test_a_marker_says_which_point_it_is_and_whose(name, origin, letter, size, owner):
    frame = _frame(("airsup_points/" + name, origin))
    (marker,) = find_control_point_markers(frame, ACQUISITION, owners=("red", "white"))
    assert (max(marker.width, marker.height), marker.owner) == (size, owner)
    assert read_letter(frame, marker.x, marker.y, size) == letter
    found = find_control_point_marker(frame, region_pct=ACQUISITION)
    assert (found is None) == (owner == "white"), "a neutral point is only for a run"


@pytest.mark.parametrize("name, origin, letter", [
    ("hidden_a.png", (1315, 437), "A"), ("hidden_b.png", (268, 655), "B"),
    ("hidden_c.png", (300, 790), "C")])
def test_a_point_behind_terrain_still_says_which_it_is(name, origin, letter):
    behind = []
    frame = _frame(("airsup_points/" + name, origin))
    assert find_control_point_markers(frame, ACQUISITION, behind, ("red", "white")) == []
    (disc,) = behind
    assert read_letter(frame, disc.x, disc.y, max(disc.width, disc.height)) == letter


@pytest.mark.parametrize("name, origin, letter, angle, owner", [
    ("pin_a.png", (688, 531), "A", -170, "red"), ("pin_b.png", (686, 596), "B", 175, "red"),
    ("pin_c.png", (686, 596), "C", 175, "red"),
    ("pin_b_neutral.png", (958, 821), "B", 84, "white")])
def test_a_pin_says_which_point_it_is(name, origin, letter, angle, owner):
    frame = _frame(("airsup_points/" + name, origin))
    pins = find_control_point_pins(frame, ("red", "white"))
    assert list(pins) == [letter] and pins[letter].angle_deg == pytest.approx(angle, abs=3)
    other = "white" if owner == "red" else "red"
    assert find_control_point_pins(frame, (other,)) == {}


@pytest.mark.parametrize("name, expected", [
    ("bar_ringed_neutral_red.png", {"A": "blue", "B": "white", "C": "red"}),
    ("bar_red_ringed_blue.png", {"A": "red", "B": "blue", "C": "blue"}),
    ("bar_all_red.png", {"A": "red", "B": "red", "C": "red"}),
    ("bar_blue_ringed_ringed.png", {"A": "blue", "B": "blue", "C": "blue"}),
    ("bar_team_deathmatch.png", None), ("bar_priority_target.png", None)])
def test_the_score_bar_says_who_holds_each_point(name, expected):
    """The game rings some of the team's points in white, as white as a neutral letter, and
    a neighbour's ring touches a letter."""
    assert read_score_bar(_frame(("airsup_points/" + name, (900, 0)))) == expected


def test_nothing_is_read_off_a_blank_or_a_smaller_picture():
    blank = np.zeros((1200, 1920, 3), dtype=np.uint8)
    assert read_score_bar(blank) is None and read_letter(blank, 960, 600, 40) is None
    bar = _frame(("airsup_points/bar_all_red.png", (900, 0)))
    assert read_score_bar(bar[:1080]) is None and read_score_bar(None) is None
    assert find_control_point_pins(None) == {} and find_control_point_markers(None) == []
