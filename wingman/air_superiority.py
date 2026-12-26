"""Air superiority: the control points A, B and C the enemy holds.

Operator, 2026-10-09: "similar to prioritytarget ... implement steering
towards air superiority icons A, B, or C, if the icons are red, the small
icons indicates the direction to steer towards ... it flies towards the A mark
because it is a target on screen and closer rather than steer towards B, it
should fly through A then proceed with B."

The game marks a control point as it marks the crown objective and the
resupply point, in the color of the team that holds it:

- In view: a dark disc with an outline and its letter, ringed by four arcs
  with arrowheads. `find_control_point_marker` finds the red discs and returns
  the largest, which is the nearest.
- Behind terrain: the outline and its letter only, in a paler red, with no
  disc (the ground shows through it) and no arcs. Operator, 2026-10-16: "it
  flew into terrain trying to capture 'B' ... when objectives are shaded in
  that color it means its behind terrain, in that case it should ignore that
  target". Not returned: the pursuit flies at another objective or the
  target instead, and with neither its search climbs.
- Off screen: a small pin on the ring the red aircraft icons use, a circle
  around the letter with a pointer. Its place on the ring is the direction.
  `find_control_point_ring_icons` finds the red pins.

Red is a point the enemy holds, and the only kind `find_control_point_marker` and
`find_control_point_ring_icons` find. Flown through, the point turns blue, its
marker and its pin stop being found, and the next red one is what is left to
steer at.

ADR 263's point run (`point_run`) needs three things more, checked on 751 pictures
of 16 sessions, 2026-12-15 to 23:

- **A neutral point**, which nobody holds yet (B, for the first half minute of a
  round): the same marker and pin in grey. `find_control_point_markers` and
  `find_control_point_pins` take the colors to look for.
- **Which point it is.** `read_letter` tells A, B and C apart on a marker and on a pin.
- **Who holds each point.** The score bar shows A, B and C in their holders' colors
  (`read_score_bar`). The white ring it draws around some of the team's points is not
  read: it goes with the HOLDING points being paid just then, not with a capture
  (Performance 019).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .icon_steering import RingIcon
from .resupply import INDICATOR_RADIUS_PX, grey_mask, red_mask, ring_pins


@dataclass(frozen=True)
class ControlPointMarker:
    x: float
    y: float
    width: int
    height: int
    area: int
    angle_deg: float
    fill: float = 1.0       # share of the disc's inside that is its dark fill
    owner: str = "red"      # whose color it is drawn in: "red", or "white" while neutral


# The dark fill of a disc in view, one color whatever is behind it: hue 2 to
# 3, saturation 190 to 200, value 52 to 75 on the four archived discs. Behind
# terrain the inside shows the ground: hue 6 to 12, saturation 120 to 150
# (two discs, 2026-10-16).
_FILL_LO = np.array([0, 170, 35], dtype=np.uint8)
_FILL_HI = np.array([4, 255, 95], dtype=np.uint8)
# A disc whose inside is less of its fill than this is behind terrain: 0.96
# to 1.00 on the four in view, 0.24 and 0.0 on the two behind.
_MIN_FILL = 0.5
# A neutral point's disc is drawn in two flat greys: 178 for the outline and the
# letter, 34 for the fill, saturation 0 (eight discs, 2026-12-16 to 23).
_GREY_FILL_LO = np.array([0, 0, 26], dtype=np.uint8)
_GREY_FILL_HI = np.array([180, 16, 44], dtype=np.uint8)
# How each owner's marker is drawn: its color's mask, and its fill's range.
_DRAWN = {"red": (red_mask, _FILL_LO, _FILL_HI),
          "white": (lambda hsv: grey_mask(hsv, 168, 188, 10), _GREY_FILL_LO, _GREY_FILL_HI)}


# Where a marker counts when the caller names no region: [x1, y1, x2, y2] in
# frame fractions. The pursuit passes the tracker's acquisition region, which
# also keeps out the score bar's own row of circled letters.
_DEFAULT_REGION_PCT = (0.08, 0.08, 0.92, 0.92)
# The minimap draws the same circled letters: [x1, y1, x2, y2] in frame fractions.
_MINIMAP_PCT = (0.82, 0.0, 1.0, 0.28)
# The pin's outline measured 96 to 103 px (6 pins, 2026-10-09).
_PIN_MIN_AREA_PX = 60.0


def find_control_point_marker(frame, region_pct=None,
                              occluded: "list | None" = None) -> "ControlPointMarker | None":
    """Find the nearest enemy-held control point's disc in a color capture: the
    largest of `find_control_point_markers`."""
    return max(find_control_point_markers(frame, region_pct, occluded),
               key=lambda marker: marker.width * marker.height, default=None)


def find_control_point_markers(frame, region_pct=None, occluded: "list | None" = None,
                               owners=("red",)) -> "list[ControlPointMarker]":
    """Every disc in view of a control point `owners` hold ("red" the enemy, "white"
    nobody) in a color capture.

    A disc without its dark fill is behind terrain and is not returned; when
    `occluded` is a list, each such disc is appended to it.

    Measured on four discs, 22 to 56 px across (2026-10-09): a red circle
    whose outline fills 18% to 20% of its box, around a red letter that fills
    14% to 16% of the box and sits in its middle; the rest of the disc is
    dark. The letter can touch the outline and the crosshair can cut it, so
    neither is asked to be a component of its own: the red at the rim has to
    go all the way round, and the red inside has to be the letter's share.
    The four arcs around the disc are each one corner of a circle and fail
    the first; an aircraft icon is solid and fails the second.
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return []
    frame_height, frame_width = frame.shape[:2]
    if frame_height < 1 or frame_width < 1:
        return []
    region_x1, region_y1, region_x2, region_y2 = (
        float(value) for value in (region_pct or _DEFAULT_REGION_PCT))
    hsv = cv2.cvtColor(np.ascontiguousarray(frame[:, :, :3]), cv2.COLOR_BGR2HSV)

    # The disc measured 22 to 56 px across on a 1920 px wide frame.
    min_size = 0.0094 * frame_width
    max_size = 0.045 * frame_width
    found = []
    for owner in owners:
        mask_of, fill_lo, fill_hi = _DRAWN[owner]
        mask = mask_of(hsv)
        count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(
            mask, connectivity=8)
        for index in range(1, count):
            left, top, width, height, area = map(int, stats[index, :5])
            if not (min_size <= width <= max_size and min_size <= height <= max_size):
                continue
            if not 0.85 <= width / height <= 1.18:
                continue
            x = left + width / 2
            y = top + height / 2
            if not (region_x1 * frame_width <= x <= region_x2 * frame_width
                    and region_y1 * frame_height <= y <= region_y2 * frame_height):
                continue
            if (_MINIMAP_PCT[0] * frame_width <= x <= _MINIMAP_PCT[2] * frame_width
                    and _MINIMAP_PCT[1] * frame_height <= y <= _MINIMAP_PCT[3] * frame_height):
                continue
            fill = _disc_fill(mask[top:top + height, left:left + width] > 0,
                              hsv[top:top + height, left:left + width], fill_lo, fill_hi)
            if fill is None:
                continue
            angle = math.degrees(math.atan2(y - frame_height / 2, x - frame_width / 2))
            marker = ControlPointMarker(x, y, width, height, area, angle, fill, owner)
            if fill >= _MIN_FILL:
                found.append(marker)
            elif occluded is not None:
                occluded.append(marker)
    return found


def _disc_fill(box, box_hsv, fill_lo, fill_hi) -> "float | None":
    """The share of a control point's disc that is its dark fill, or None when what
    `box` holds (True where the picture has the owner's color) is no such disc."""
    height, width = box.shape
    rows, cols = np.mgrid[0:height, 0:width]
    dx = (cols - (width - 1) / 2) / (width / 2)
    dy = (rows - (height - 1) / 2) / (height / 2)
    radius = np.hypot(dx, dy)
    # The rim: colored most of the way round, in every quarter.
    rim = (radius >= 0.80) & (radius <= 1.02)
    on_rim = box & rim
    if on_rim.sum() < 0.45 * rim.sum():
        return None
    half_w, half_h = width // 2, height // 2
    quarters = (
        on_rim[:half_h, :half_w].sum(),
        on_rim[:half_h, width - half_w:].sum(),
        on_rim[height - half_h:, :half_w].sum(),
        on_rim[height - half_h:, width - half_w:].sum(),
    )
    if min(quarters) < 0.15 * sum(quarters):
        return None
    # A circle leaves the corners of its box empty. A squad tag's boxed
    # letter does not (one of 39 hits on the archived frames).
    corners = radius >= 1.12
    if (box & corners).sum() > 0.10 * corners.sum():
        return None
    # The letter: colored in the middle, neither missing nor filling the disc.
    letter = box & (radius < 0.62)
    if not 0.08 <= int(letter.sum()) / (width * height) <= 0.24:
        return None
    if abs(float(dx[letter].mean())) > 0.2 or abs(float(dy[letter].mean())) > 0.2:
        return None
    # A, B and C are no wider than they are tall. The crown is, and an
    # enemy's crown is drawn in this red (one of the 39).
    letter_rows, letter_cols = np.nonzero(letter)
    if (letter_cols.max() - letter_cols.min() + 1) > 1.15 * (
            letter_rows.max() - letter_rows.min() + 1):
        return None
    # Between the rim and the letter, and in the letter's gaps, the disc
    # is dark.
    inside = box_hsv[~box & (radius < 0.70)]
    if inside.size == 0:
        return None
    return float((cv2.inRange(inside.reshape(-1, 1, 3), fill_lo, fill_hi) > 0).mean())


def find_control_point_ring_icons(frame, _cfg=None) -> "list[RingIcon]":
    """The red control-point pins on the indicator ring, as ring icons.

    The pin is the resupply pin in red with a letter in it
    (`resupply.ring_pins` finds both), so the result feeds the same points law
    the red aircraft icons do. An aircraft icon on the ring is as red, and is
    not a pin: solid ones enclose no hole and outlined ones are twice the
    size. A pin that touches an aircraft icon, or lies under another pin, is
    not found. The second argument is ignored; it gives this the signature of
    `find_ring_icons`.
    """
    icons = [icon for icon, _corner_share in ring_pins(
        frame, min_area_px=_PIN_MIN_AREA_PX, color="red")]
    icons.sort(key=lambda icon: icon.area, reverse=True)
    return icons


# --- which point it is ----------------------------------------------------------------

POINTS = ("A", "B", "C")
# The letters as the game draws them on a disc, 0 to 9 from fill to letter, each the mean
# of its discs (13 A, 20 B and 6 C, 2026-12-16 to 23), 10 wide and 12 high.
_LETTER_ROWS = {
    "A": ("0003882000", "0006995000", "0018998100", "0039779300", "0069459600", "0189129810",
          "0397008930", "0698778960", "1899999981", "3983333893", "6950000597", "9920000299"),
    "B": ("8888888620", "8988889971", "8951113994", "8940001894", "8952225981", "8999999930",
          "8987778983", "8940001798", "8940000498", "8951112798", "8999999994", "8999998730"),
    "C": ("0037999610", "0499989981", "2995113996", "6970000464", "8950000000", "9930000000",
          "9930000000", "8950000231", "6970000697", "2996215994", "0499999970", "0026887400"),
}
# The window a letter is read in: 13 cells across, 17 of them the disc's diameter. The
# letter is 8 cells wide and 10 high in the middle, on markers and on pins alike.
_WINDOW, _DISC_CELLS = 13, 17
_IN_WINDOW = np.hypot(*(np.mgrid[0:_WINDOW, 0:_WINDOW] - _WINDOW // 2)) <= 6.3
# The least correlation with the best letter, and its least lead over the next. All 97
# markers in view gave 0.79 or more and a lead of 0.15 or more, and 276 of 285 pins were
# read: 373 letters, each at a point the score bar gives to the color it was drawn in.
_LETTER_MIN, _LETTER_LEAD = 0.45, 0.06


def _letter_windows() -> "dict[str, np.ndarray]":
    windows = {}
    for letter, rows in _LETTER_ROWS.items():
        drawn = np.array([[int(digit) for digit in row] for row in rows], dtype=np.float32)
        window = np.zeros((_WINDOW, _WINDOW), dtype=np.float32)
        window[1:11, 2:10] = cv2.resize(drawn, (8, 10), interpolation=cv2.INTER_AREA)
        window = window[_IN_WINDOW] - window[_IN_WINDOW].mean()
        windows[letter] = window / np.linalg.norm(window)
    return windows


_LETTERS = _letter_windows()


def read_letter(frame, x: float, y: float, diameter: float) -> "str | None":
    """Which point the disc at (x, y) is, "A", "B" or "C", or None when no letter fits it.

    The disc is put on a grid of its own size, so a 17 px pin and a 78 px marker are read
    the same way: the letter's shape, one grid cell of play either way."""
    cells = _WINDOW + 2
    size = max(3, int(round(diameter * cells / _DISC_CELLS)))
    patch = cv2.getRectSubPix(np.ascontiguousarray(frame[:, :, :3]), (size, size),
                              (float(x), float(y))).max(axis=2)
    grid = cv2.resize(patch, (cells, cells), interpolation=cv2.INTER_AREA).astype(np.float32)
    best = dict.fromkeys(_LETTERS, -1.0)
    for oy in range(3):
        for ox in range(3):
            window = grid[oy:oy + _WINDOW, ox:ox + _WINDOW][_IN_WINDOW]
            window = window - window.mean()
            norm = float(np.linalg.norm(window))
            if norm < 1.0:
                continue
            for letter, drawn in _LETTERS.items():
                best[letter] = max(best[letter], float(window @ drawn) / norm)
    (first, letter), (second, _next) = sorted(
        ((value, name) for name, value in best.items()), reverse=True)[:2]
    return letter if first >= _LETTER_MIN and first - second >= _LETTER_LEAD else None


def find_control_point_pins(frame, owners=("red",)) -> "dict[str, RingIcon]":
    """The pins on the indicator ring of the points `owners` hold ("red", "white"), by
    letter. A pin whose letter cannot be read is left out."""
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return {}
    height, width = frame.shape[:2]
    scale = height / 1200.0
    pins = {}
    for owner in owners:
        for icon, _corner_share in ring_pins(frame, min_area_px=_PIN_MIN_AREA_PX,
                                             color="red" if owner == "red" else "grey"):
            # The pointer pulls the outline's centroid outward; the disc is on the ring.
            turn = math.radians(icon.angle_deg)
            letter = read_letter(frame, width / 2 + INDICATOR_RADIUS_PX * scale * math.cos(turn),
                                 height / 2 + INDICATOR_RADIUS_PX * scale * math.sin(turn),
                                 _DISC_CELLS * scale)
            if letter is not None:
                pins.setdefault(letter, icon)
    return pins


# --- the score bar --------------------------------------------------------------------

# The centres of A, B and C, and how far around each one is read, in px at 1200 px of
# frame height.
_BAR_X, _BAR_Y = (934.0, 960.0, 986.0), 25.5
_BAR_REACH = 11
_BAR_YY, _BAR_XX = np.mgrid[0:2 * _BAR_REACH + 1, 0:2 * _BAR_REACH + 1]
# The least share of a letter's outline in its owner's color: 0.47 or more on 751 pictures,
# and at most 0.04 in either of the other two.
_OWNER_MIN = 0.35


def read_score_bar(frame) -> "dict[str, str] | None":
    """Who holds A, B and C ("red" the enemy, "blue" the team, "white" nobody yet), or None
    when the picture's score bar does not show all three (another game mode, a menu, a
    picture that is not the game's 1920 x 1200).

    On 751 pictures of the mode all three were read every time. On 547 pictures of the
    other two modes three letters were never read."""
    if (not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3
            or frame.shape[:2] != (1200, 1920)):
        return None
    points = {}
    for letter, centre in zip(POINTS, _BAR_X, strict=True):
        left, top = int(centre - _BAR_REACH), int(_BAR_Y - _BAR_REACH)
        box = frame[top:top + 2 * _BAR_REACH + 1, left:left + 2 * _BAR_REACH + 1, :3]
        hue, sat, value = np.moveaxis(
            cv2.cvtColor(np.ascontiguousarray(box), cv2.COLOR_BGR2HSV), 2, 0)
        radius = np.hypot(_BAR_XX - (centre - left), _BAR_YY - (_BAR_Y - top))
        outline = (radius >= 7.5) & (radius <= 10.0)
        shares = {
            "red": (((hue <= 8) | (hue >= 172)) & (sat > 110) & (value > 150))[outline].mean(),
            "blue": ((hue >= 105) & (hue <= 125) & (sat > 140) & (value > 120))[outline].mean(),
            "white": ((sat < 60) & (value > 185))[outline].mean()}
        owner = max(shares, key=shares.get)
        if shares[owner] <= _OWNER_MIN:
            return None
        points[letter] = owner
    return points
