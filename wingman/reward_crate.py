"""The reward crate's glowing '?' mark, which identifies the crate screen whatever
reward card it shows.

Why it exists: the crate screen is the reward summary REVEAL ALL leaves (the
REVEAL ALL screen with its button gone), and it also follows a CHOOSE REWARDS
pick. It shows one card on the left, naming the reward, and the crate with its
'?' on the right. Operator, 2026-12-12: stuck there, one click on the screen
shows the lobby. STALL_PARTS_CRATE's action is that click, on the '?', and the
stall-recovery cooldown keeps it to one. The crop recognised the screen only by
reading the card, so each new
reward type stranded the lobby until its word was added to the crop's list: SILVER
(2026-11-19), IDEAL MANEUVERING TOKEN and TOKEN DOUBLERS (2026-12-04), an F-35
"READY TO UPGRADE" card (2026-12-10), and "F-100 KILL CHAIN BLUEPRINT"
(2026-12-11 20:32, 900 s to the liveness limit). The card changes. The crate
does not: its '?' white-pixel mask is identical, pixel for pixel, on all six
archived crate frames.

Matching is on a white-pixel mask, as in close_button.py, at a fifth of full
resolution. CRATE_MARK_THRESHOLD is set from the archive in the module's test.
"""

import cv2
import numpy as np

# The '?' as cut from the 1920 x 1200 frame of 2026-12-11 20:32:51
# (test_screenshots/STALL_PARTS_CRATE_BLUEPRINT.png): x 1210-1350, y 665-885 px,
# one cell per 5 x 5 px, '#' where at least half the pixels are white.
_MARK_ROWS = (
    "............................",
    "............................",
    ".........##########.........",
    ".......##############.......",
    "......#################.....",
    ".....###################....",
    "....#####################...",
    "...##########..###########..",
    "...########......#########..",
    "...#######........########..",
    "...######..........########.",
    "...######..........########.",
    "...................########.",
    "...................########.",
    "...................########.",
    "...................########.",
    "..................#########.",
    ".................##########.",
    "...........###############..",
    "...........##############...",
    "...........##############...",
    "...........#############....",
    "...........############.....",
    "...........##########.......",
    "...........########.........",
    "...........#######..........",
    "...........#######..........",
    "...........#######..........",
    "...........#######..........",
    ".............####...........",
    "............................",
    "............................",
    "............................",
    "............####............",
    "...........######...........",
    "...........#######..........",
    "..........#########.........",
    "..........#########.........",
    "..........#########.........",
    "...........########.........",
    "............#######.........",
    ".............#####..........",
    "..............##............",
    "............................",
)
_MARK = np.array([[1.0 if c == "#" else 0.0 for c in row] for row in _MARK_ROWS],
                 dtype=np.float32)
_CELL_PX = 5            # full-resolution pixels per sprite cell, at 1920 px wide
_REFERENCE_WIDTH = 1920
_WHITE = 200            # a pixel is white when its darkest channel is above this
# Where the mark is looked for, as fractions of the frame (x1, y1, x2, y2): the
# sprite's own box with 40 px to spare on each side.
SEARCH_BOX = (1170 / 1920, 625 / 1200, 1390 / 1920, 925 / 1200)
CRATE_MARK_THRESHOLD = 0.80


def crate_mark_score(frame) -> float:
    """The best match of the crate's '?' in its search box, from -1 to 1.

    0.0 for a frame too small to hold the mark, and for a box with no contrast
    at all, where the normalised correlation is undefined.
    """
    if frame is None or frame.ndim != 3:
        return 0.0
    h, w = frame.shape[:2]
    x1, y1 = int(SEARCH_BOX[0] * w), int(SEARCH_BOX[1] * h)
    x2, y2 = int(SEARCH_BOX[2] * w), int(SEARCH_BOX[3] * h)
    window = frame[y1:y2, x1:x2]
    if window.size == 0:
        return 0.0
    mask = (window.min(axis=2) > _WHITE).astype(np.float32)
    cell = _CELL_PX * w / _REFERENCE_WIDTH
    size = (round(mask.shape[1] / cell), round(mask.shape[0] / cell))
    if size[0] < _MARK.shape[1] or size[1] < _MARK.shape[0]:
        return 0.0
    small = cv2.resize(mask, size, interpolation=cv2.INTER_AREA)
    if float(small.max()) == float(small.min()):
        return 0.0
    response = cv2.matchTemplate(small, _MARK, cv2.TM_CCOEFF_NORMED)
    return float(np.nan_to_num(response, nan=0.0).max())


def crate_mark_seen(frame, threshold: float = CRATE_MARK_THRESHOLD) -> tuple[bool, float]:
    """Whether the crate's '?' is on screen, and its score."""
    score = crate_mark_score(frame)
    return score >= threshold, score
