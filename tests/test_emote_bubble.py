"""ADR 245: the "Moving To" bubble detector, on curated crops of 2026-12-20's
frames (tests/fixtures/emote/, PNG: a JPEG copy loses the yellow)."""

from pathlib import Path

import cv2
import pytest

from wingman.emote_bubble import find_moving_to_bubble

_FIX = Path("tests/fixtures/emote")


@pytest.mark.parametrize("name", [
    "bubble_off_target_170214.png",
    "bubble_low_fill_170742.png",          # the lowest dark fill measured, 0.28
    "bubble_under_health_171337.png",      # pinned at the bottom edge, half hidden
    "bubble_on_resupply_ring_175026.png",  # its pointer joins the yellow ring below
    "bubble_on_resupply_ring_183526.png",  # the same, over a canyon
    "bubble_edge_hidden_180411.png",       # the ring hides part of its bottom edge
    "bubble_inside_resupply_ring_193720.png",  # the ring's top marker joins it from above
])
def test_the_bubble_is_found(name):
    box = find_moving_to_bubble(cv2.imread(str(_FIX / name)), scale=1.0)
    assert box is not None
    assert 140 <= box[2] <= 160 and 40 <= box[3] <= 50


@pytest.mark.parametrize("name", [
    "none_yellow_icon_164528.png",         # the yellow objective icon and its ring
    "none_minimap_line_170214.png",        # the minimap's yellow heading line
    "none_caret_and_rings_164437.png",     # yellow carets, the lock ring, a nameplate
    "none_terrain_arrow_225304.png",       # the top of a solid terrain-warning arrow
])
def test_other_yellow_is_not_the_bubble(name):
    assert find_moving_to_bubble(cv2.imread(str(_FIX / name)), scale=1.0) is None


def test_a_jpeg_copy_loses_it():
    """Why the fixtures are PNG, and why the check needs a raw frame."""
    frame = cv2.imread(str(_FIX / "bubble_off_target_170214.png"))
    _, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
    assert find_moving_to_bubble(cv2.imdecode(jpg, cv2.IMREAD_COLOR), scale=1.0) is None


def test_no_frame_is_no_bubble():
    assert find_moving_to_bubble(None) is None
