"""The tracked enemy's health, read off the bar under its nameplate (ADR 277).

The game draws the bar as a solid grey box, BGR (64, 64, 64), with the health left in it as
solid red, (88, 105, 255), from the left edge; thin grey ticks divide the red. Both
colours are the same on every map and at every range, so the box is found by colour alone,
as rows of one long run with the same two ends, and the health is how far the red reaches.
No OCR: about a tenth of a millisecond.
"""

from __future__ import annotations

import numpy as np

_BOX = (64, 64, 64)
_FILL = (88, 105, 255)
_TOL = 14
# Where the bar is from the cluster the tracker gives (the middle of the label's three
# rows), px on a 1920 x 1200 frame, and what counts as one.
_HALF_W = 75
_BELOW = (28, 105)
_MIN_W, _MAX_W = 50, 110
_MIN_ROWS = 4
_OFF_CENTRE = 14        # the bar's middle from the label's


def _near(window: np.ndarray, colour: "tuple[int, int, int]") -> np.ndarray:
    return (np.abs(window.astype(np.int16) - np.array(colour, np.int16)) <= _TOL).all(axis=2)


def _longest_run(row: np.ndarray) -> "tuple[int, int] | None":
    """(first, last) column of the row's longest run of True."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], row.view(np.int8), [0]))))
    if edges.size == 0:
        return None
    starts, ends = edges[::2], edges[1::2]
    i = int(np.argmax(ends - starts))
    return int(starts[i]), int(ends[i]) - 1


def read_health(frame: np.ndarray, cluster: "tuple[float, float]") -> "float | None":
    """The health left, 0 to 1, of the enemy whose nameplate is at `cluster`; None when no
    whole bar is in view under it."""
    h, w = frame.shape[:2]
    cx, cy = int(round(cluster[0])), int(round(cluster[1]))
    x0, y0 = max(0, cx - _HALF_W), max(0, cy + _BELOW[0])
    window = frame[y0:min(h, cy + _BELOW[1]), x0:min(w, cx + _HALF_W)]
    if window.shape[0] < _MIN_ROWS or window.shape[1] < _MIN_W:
        return None
    fill = _near(window, _FILL)
    bar = fill | _near(window, _BOX)
    top, ends = 0, None
    for y in range(bar.shape[0] + 1):
        run = _longest_run(bar[y]) if y < bar.shape[0] else None
        if run is not None and ends is not None and max(
                abs(run[0] - ends[0]), abs(run[1] - ends[1])) <= 1:
            continue
        if ends is not None and y - top >= _MIN_ROWS:
            health = _bar_health(fill[top:y], ends, cx - x0)
            if health is not None:
                return health
        top, ends = y, run
    return None


def _bar_health(fill: np.ndarray, ends: "tuple[int, int]", centre: int) -> "float | None":
    """The health of the box spanning columns `ends`, or None when it is no bar of this
    label: too short or long, off to one side, or with no red from its left end."""
    left, right = ends
    if (not _MIN_W <= right - left + 1 <= _MAX_W
            or abs((left + right) / 2.0 - centre) > _OFF_CENTRE):
        return None
    red = np.flatnonzero(fill[:, left:right + 1].sum(axis=0) >= 2)
    if red.size == 0 or red[0] > 3:
        return None
    return min(1.0, float(red[-1] + 1) / (right - left))
