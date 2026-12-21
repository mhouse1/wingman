"""ADR 245: find the game's "Moving To" emote bubble on a frame.

The bubble is a rounded box, 150 x 45 px at 1200 high: a saturated yellow
outline and yellow text (OpenCV hue 27-28) around a dark fill. It was found in
all 8 pictures taken 1 s after a held press on 2026-12-20 (17:02-17:10), always
150 x 45 (11 of 11 by 17:14). One of them was pinned at the bottom edge behind
the health number, which hid half its outline. It was found in none of 335
full-frame PNG captures without an emote (`v` screenshots, score popups,
anomaly frames) and none of 1,000 black-box frames. Yellow objective icons and
the minimap's heading line are round or thin, and fail the size gate. A JPEG
copy loses it: chroma subsampling washes the yellow out, so feed it raw frames.
"""

from __future__ import annotations

import cv2
import numpy as np

# HSV range of the bubble's yellow (OpenCV hue is degrees / 2).
_YELLOW_LO = (22, 150, 150)
_YELLOW_HI = (34, 255, 255)
# The outline's bounding box at 1200 px high, with room for scaling and blur.
_W_RANGE = (110, 260)
_H_RANGE = (30, 65)
# The share of the box's middle that is dark fill (measured 0.28-0.64), and of
# the box that is yellow (measured 0.20-0.23, and 0.11 for a bubble pinned at
# the bottom edge behind the health number, 17:13:37).
_MIN_DARK = 0.2
_YELLOW_SHARE = (0.08, 0.35)
# A row of the outline's top or bottom edge spans most of the box (106-113 of
# 150 px, 62 where the marker below hides part of it, 18:04:11); the hollow
# rule in _bubble_box, not this, keeps solid yellow shapes out.
_EDGE_ROW = 0.35
_HOLLOW_ROW = 0.2


def find_moving_to_bubble(frame: np.ndarray,
                          scale: "float | None" = None) -> "tuple[int, int, int, int] | None":
    """The bubble's box (x, y, w, h) in frame pixels, or None.

    ``scale``: the frame's size against a 1200-high game frame; by default its
    height over 1200 (give 1.0 for a crop of a 1200-high frame). With more than
    one candidate, the one with the most dark fill."""
    if frame is None or frame.size == 0:
        return None
    if scale is None:
        scale = frame.shape[0] / 1200.0
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, _YELLOW_LO, _YELLOW_HI)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    best, best_dark = None, -1.0
    for i in range(1, count):
        x, y, bw, bh, _area = (int(v) for v in stats[i])
        if bh > _H_RANGE[1] * scale:
            box = _bubble_box(labels[y:y + bh, x:x + bw] == i, _H_RANGE, scale)
            if box is None:
                continue
            x, y, bw, bh = x + box[0], y + box[1], box[2], box[3]
        if not (_W_RANGE[0] * scale <= bw <= _W_RANGE[1] * scale
                and _H_RANGE[0] * scale <= bh <= _H_RANGE[1] * scale):
            continue
        inner = hsv[y + bh // 4: y + 3 * bh // 4, x + bw // 10: x + 9 * bw // 10]
        if inner.size == 0:
            continue
        dark = float((inner[..., 2] < 100).mean())
        yellow = float((mask[y:y + bh, x:x + bw] > 0).mean())
        if dark < _MIN_DARK or not (_YELLOW_SHARE[0] <= yellow <= _YELLOW_SHARE[1]):
            continue
        if dark > best_dark:
            best, best_dark = (x, y, bw, bh), dark
    return best


def _bubble_box(component: np.ndarray, h_range: "tuple[int, int]",
                scale: float) -> "tuple[int, int, int, int] | None":
    """The box (x, y, w, h), within a component too tall to be one, or None.

    Pinned over the resupply ring, the bubble touches the ring's yellow and the
    two form one component: its pointer joins the ring below (17:50:26, 81 px
    high), or the ring's top marker joins it from above (19:37:20, the box 12
    rows down a 177 px wide component). The box is two edge rows that span most
    of its width (62-113 of 150 px measured) ``h_range`` apart, hollow between
    them: middle rows of 3-6% of the width. The top of a solid yellow shape,
    such as a terrain warning's arrow, is 20-50% wide through the middle. The
    first such pair from the top wins; its width spans its rows."""
    bw = component.shape[1]
    rows = component.sum(axis=1)
    edges = [r for r in range(len(rows)) if rows[r] >= _EDGE_ROW * bw]
    lo, hi = h_range[0] * scale, h_range[1] * scale
    for top in edges:
        if top > 0 and rows[top - 1] >= _EDGE_ROW * bw:
            continue                        # the second row of an edge
        for bottom in reversed(edges):
            if not lo <= bottom - top + 1 <= hi:
                continue
            middle = rows[top + 3: bottom - 2]
            if middle.size and float(np.median(middle)) <= _HOLLOW_ROW * bw:
                cols = np.flatnonzero(component[top:bottom + 1].any(axis=0))
                return int(cols[0]), top, int(cols[-1] - cols[0] + 1), bottom - top + 1
    return None
