"""Yellow resupply-marker detection and per-pursuit missile urgency."""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .icon_steering import RingIcon
from .weapon_name import same_weapon


@dataclass(frozen=True)
class ResupplyMarker:
    x: float
    y: float
    width: int
    height: int
    area: int
    angle_deg: float
    fill: float = 1.0       # share of the disc's inside that is its dark fill


# Operator, 2026-10-16: "when resupply is that color it means its behind
# terrain, in that case it should ignore that target". In view the icon's disc
# is filled in one dark olive whatever lies behind it: hue 26 to 27, saturation
# 255, value 54 on the six archived icons. Behind terrain the outline and glyph
# are duller and the ground shows through: hue 20 to 105, saturation 10 to 167
# (2026-10-16 23:34). A disc whose inside is less of that fill than
# _MIN_FILL is not returned.
_FILL_LO = np.array([22, 200, 35], dtype=np.uint8)
_FILL_HI = np.array([31, 255, 95], dtype=np.uint8)
_MIN_FILL = 0.5


@dataclass(frozen=True)
class MissilePriority:
    missiles_spent: int
    empty: bool
    rearmed: bool = False
    # The count read just now shows a rearm that is not confirmed yet: the
    # first of the reads `rearmed` waits for.
    rearm_seen: bool = False


RESUPPLY_MIN_MISSILES_SPENT = 2
# The counts one read may show and still be taken as the first sign of a rearm:
# the loads a refill gives. The single reads that jumped up and straight back in
# the sessions of 2026-10-11 and 10-13 showed 9, 10, 14, 18, 19 and 47 (35 of 37;
# the other two read 6 and 5). Over 2026-11-01 to 11-09 the 508 confirmed rearms
# read 6, 4 or 2 (501), 9 (3) or a misread (4), never 8, 7, 3 or 1, while first
# reads of 8 (28), 3 (13), 7 (10) and 1 (10) started a climb-out no confirmation
# followed (inferred: an empty rack's 0 read as 8). A refill to another count still
# rearms; its climb-out waits for the confirmation, about 3 s.
REARM_SIGN_COUNTS = frozenset({2, 4, 6})
# No rack carries more missiles than this; a larger count is a misread and is
# treated as no read. Over 2026-11-01 to 11-09 the largest confirmed refill read 9,
# and four confirmations read 19, 76, 79 and (2026-11-09 11:00:40) 76 again: the
# gun counter ("59/76"), which reset the urgency while every rack stayed empty.
MISSILE_COUNT_MAX = 12
RESUPPLY_MARKER_HOLD_S = 0.5
# Where a marker counts when the caller names no region: [x1, y1, x2, y2] in
# frame fractions. The pursuit passes the tracker's acquisition region.
_DEFAULT_REGION_PCT = (0.08, 0.08, 0.92, 0.92)


def find_resupply_marker(frame, region_pct=None,
                         occluded: "list | None" = None) -> "ResupplyMarker | None":
    """Find the resupply icon's yellow disc in a color capture.

    A disc without its dark fill is behind terrain and is not returned; when
    `occluded` is a list, each such disc is appended to it.

    The icon is a disc in one saturated yellow: a circular outline around a
    crossed-missiles glyph, which fills about 18% of a square box and spreads
    evenly over its four quarters. The dashed ring around it is not used: it
    grows from about 70 to 190 px as the aircraft closes, so its arcs break
    apart and none of them is centred on the icon. Terrain, exhaust flame,
    explosions and flares are a duller or redder yellow and fail the color
    band; ring arcs and the glyph alone fail the quarter balance; the
    minimap's own 20 px copies of the icon fail the size floor. Icon-colored
    things that are not the icon (exhaust behind an indicator, glare, the
    squad arrow, the crown icon) fail the outline and glyph checks (sessions
    of 2026-10-02, docs/anomaly/011).
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return None
    frame_height, frame_width = frame.shape[:2]
    if frame_height < 1 or frame_width < 1:
        return None
    region_x1, region_y1, region_x2, region_y2 = (
        float(value) for value in (region_pct or _DEFAULT_REGION_PCT))

    hsv = cv2.cvtColor(np.ascontiguousarray(frame[:, :, :3]), cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(
        hsv,
        np.array([24, 140, 200], dtype=np.uint8),
        np.array([30, 255, 255], dtype=np.uint8),
    )
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(
        mask, connectivity=8)

    # The disc measured 21 to 58 px across on a 1920 px wide frame.
    min_size = 0.0125 * frame_width
    max_size = 0.036 * frame_width
    candidates = []
    for index in range(1, count):
        left, top, width, height, area = map(int, stats[index, :5])
        if not (min_size <= width <= max_size and min_size <= height <= max_size):
            continue
        aspect = width / height
        fill = area / (width * height)
        if not 0.85 <= aspect <= 1.18 or not 0.12 <= fill <= 0.28:
            continue

        x = left + width / 2
        y = top + height / 2
        if not (region_x1 * frame_width <= x <= region_x2 * frame_width
                and region_y1 * frame_height <= y <= region_y2 * frame_height):
            continue
        component = labels[top:top + height, left:left + width] == index
        half_w, half_h = width // 2, height // 2
        quarters = (
            component[:half_h, :half_w].sum(),
            component[:half_h, width - half_w:].sum(),
            component[height - half_h:, :half_w].sum(),
            component[height - half_h:, width - half_w:].sum(),
        )
        if min(quarters) < 0.10 * sum(quarters):
            continue
        # The component must be the bare outline, and the yellow inside it the
        # crossed missiles: four arms that reach the corners. Exhaust, glare
        # and HUD arrows put yellow through the middle of the component (29%
        # or more of it, the icon 4% or less); the crown icon's glyph is
        # larger (13% of the box against 4% to 10%) and sits on the axes (9%
        # and 18% of it in the corners against 26% or more).
        rows, cols = np.mgrid[0:height, 0:width]
        dx = (cols - (width - 1) / 2) / (width / 2)
        dy = (rows - (height - 1) / 2) / (height / 2)
        radius = np.hypot(dx, dy)
        if (component & (radius < 0.62)).sum() > 0.10 * area:
            continue
        glyph = ((mask[top:top + height, left:left + width] > 0)
                 & ~component & (radius < 0.70))
        glyph_area = int(glyph.sum())
        if not 0.03 <= glyph_area / (width * height) <= 0.115:
            continue
        corners = (glyph & (np.abs(dx) > 0.22) & (np.abs(dy) > 0.22)).sum()
        if corners < 0.22 * glyph_area:
            continue
        inside = hsv[top:top + height, left:left + width][
            (mask[top:top + height, left:left + width] == 0) & (radius < 0.70)]
        fill = (float((cv2.inRange(inside.reshape(-1, 1, 3), _FILL_LO, _FILL_HI) > 0).mean())
                if inside.size else 0.0)
        angle = math.degrees(math.atan2(y - frame_height / 2, x - frame_width / 2))
        marker = ResupplyMarker(x, y, width, height, area, angle, fill)
        if fill < _MIN_FILL:
            if occluded is not None:
                occluded.append(marker)
            continue
        candidates.append(marker)

    return max(candidates, key=lambda marker: marker.area, default=None)


# The ring the game draws an off-screen objective's pin on, as fractions of the
# frame height from its centre. On 2026-10-02 the pin's centroid measured 199 to
# 208 px from the centre of a 1920 x 1200 frame (median 203, 0.170). From
# 2026-12-02 the game draws it further out: 0.207 to 0.212 in 20 operator
# screenshots from 12-02 05:36 to 12-20 23:20 (none at 0.170 after 12-01 03:48).
# The old band (0.158 to 0.18) read no pin from then on: 19 of about 17,000
# empty-rack search ticks from 12-15 to 12-20 named one, and the search circled
# blind with the pin on screen (Anomaly 027).
_INDICATOR_RADIUS_PCT = (0.198, 0.222)

# The pin's yellow (hue, saturation, value floors). Since 2026-12-02 the pointer
# is a pale, see-through yellow and the outline fades over bright or red ground:
# over Crimson Canyon's rock at 23:20:58 on 12-20 the outline measured S 130 to
# 160 and V 176 to 203, under the 150 and 190 the 2026-10-02 pins were found with.
_PIN_YELLOW_STRICT_LO = (22, 150, 190)
_PIN_YELLOW_LO = (17, 110, 160)
_PIN_YELLOW_HI = (32, 255, 255)
# How far out the pins' discs sit, in px at 1200 px of frame height (248 to 251 on eight
# red, blue and grey pins, 2026-12-16 to 23).
INDICATOR_RADIUS_PX = 249.0
_PIN_SAME_PX = 10.0     # two masks' pins this close (at 1200 px) are one pin


# The crossed missiles put 40% or more of their glyph in the corners of the
# pin's hole, the crown 5% to 22% (96 pins in the frames of 2026-10-02, 6 of
# them crowns; 3 more crowns on 2026-10-09 at 11% to 16%).
RESUPPLY_PIN_MIN_CORNER_SHARE = 0.30
# The outline alone, without the pale pointer, is 50 to 56 px (2026-12 frames);
# with the pointer about 100. The crown's pin already used 45 (priority_target).
_PIN_MIN_AREA_PX = 45.0


def red_mask(hsv):
    """The red the game draws an enemy's objectives in: hue 2 to 3 for the
    outline and the letter of a control point, measured on 4 discs and 6
    pins (2026-10-09). The dark red inside the disc (hue 175 to 179) is too dim to
    pass, as is the blue of a point the own team holds (hue 113 to 118)."""
    return (cv2.inRange(hsv, np.array([0, 110, 150], dtype=np.uint8),
                        np.array([6, 255, 255], dtype=np.uint8))
            | cv2.inRange(hsv, np.array([172, 110, 150], dtype=np.uint8),
                          np.array([180, 255, 255], dtype=np.uint8)))


def grey_mask(hsv, lo: int, hi: int, max_sat: int):
    """A grey between two values. The game draws a control point nobody holds in one
    (ADR 263): flat on its marker, and see-through on its pin."""
    return cv2.inRange(hsv, np.array([0, 0, lo], dtype=np.uint8),
                       np.array([180, max_sat, hi], dtype=np.uint8))


def ring_pins(frame, min_area_px: float = _PIN_MIN_AREA_PX,
              color: str = "yellow") -> "list[tuple[RingIcon, float]]":
    """Pins of one color on the indicator ring, with each one's glyph corner share.

    The game draws a small pin on a ring around the centre for an objective
    that is off screen: a circle around a glyph, with a pointer (solid until
    2026-12-01, pale since). Its place on the ring is the direction. Since
    2026-12-02 that ring is 0.21 of the frame height out, outside the red
    aircraft icons' (Anomaly 027). A pin is told from
    exhaust glow and from the aircraft icons on the ring by the hole its
    circle encloses. Which objective it is, the color and the glyph say:
    yellow for the resupply point and the crown, red for a control point the
    enemy holds (`air_superiority`), grey for one nobody holds. The second value is the share of the
    glyph's pixels in the corners of the hole. `min_area_px` is the outline's
    area floor at 1200 px of frame height.
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return []
    frame_height, frame_width = frame.shape[:2]
    scale = frame_height / 1200.0
    centre_x, centre_y = frame_width / 2, frame_height / 2
    r_min = frame_height * _INDICATOR_RADIUS_PCT[0]
    r_max = frame_height * _INDICATOR_RADIUS_PCT[1]
    reach = int(math.ceil(r_max + 30 * scale))
    x1, y1 = max(0, int(centre_x) - reach), max(0, int(centre_y) - reach)
    x2 = min(frame_width, int(centre_x) + reach + 1)
    y2 = min(frame_height, int(centre_y) + reach + 1)
    if x2 <= x1 or y2 <= y1:
        return []
    hsv = cv2.cvtColor(np.ascontiguousarray(frame[y1:y2, x1:x2, :3]), cv2.COLOR_BGR2HSV)
    if color == "red":
        masks = [red_mask(hsv)]
    elif color == "grey":
        masks = [grey_mask(hsv, 130, 215, 40)]
    else:
        # The 2026-10-02 yellow first, then the faded one. Over exhaust glow the faded
        # yellow joins the pin to the glow (12-06 09:39:44), so each mask's pins count,
        # and a pin both find is kept once.
        masks = [cv2.inRange(hsv, np.array(lo, dtype=np.uint8),
                             np.array(_PIN_YELLOW_HI, dtype=np.uint8))
                 for lo in (_PIN_YELLOW_STRICT_LO, _PIN_YELLOW_LO)]
    pins: "list[tuple[RingIcon, float]]" = []
    for mask in masks:
        for pin in _pins_in_mask(hsv, mask, x1, y1, centre_x, centre_y, r_min, r_max,
                                 scale, min_area_px):
            if all(math.hypot(pin[0].x - kept.x, pin[0].y - kept.y) > _PIN_SAME_PX * scale
                   for kept, _share in pins):
                pins.append(pin)
    return pins


def _pins_in_mask(hsv, mask, x1: int, y1: int, centre_x: float, centre_y: float,
                  r_min: float, r_max: float, scale: float,
                  min_area_px: float) -> "list[tuple[RingIcon, float]]":
    """`ring_pins` on one colour mask of the crop at (x1, y1)."""
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    pins: "list[tuple[RingIcon, float]]" = []
    for index in range(1, count):
        left, top, width, height, area = map(int, stats[index, :5])
        if not (14 * scale <= width <= 28 * scale and 14 * scale <= height <= 28 * scale
                and min_area_px * scale * scale <= area <= 170 * scale * scale):
            continue
        x = x1 + float(centroids[index][0])
        y = y1 + float(centroids[index][1])
        if not r_min <= math.hypot(x - centre_x, y - centre_y) <= r_max:
            continue
        # The inside of the circle: what a fill from outside the box cannot reach.
        component = (labels[top:top + height, left:left + width] == index).astype(np.uint8)
        padded = cv2.copyMakeBorder(component, 1, 1, 1, 1, cv2.BORDER_CONSTANT)
        cv2.floodFill(padded, None, (0, 0), 2)
        hole = padded[1:-1, 1:-1] == 0
        hole_area = int(hole.sum())
        if hole_area < 0.35 * width * height:
            continue
        # The glyph is the brighter part of the hole.
        value = hsv[top:top + height, left:left + width, 2].astype(np.int32)
        inside = value[hole]
        glyph = hole & (value >= (np.percentile(inside, 20) + np.percentile(inside, 95)) / 2)
        glyph_area = int(glyph.sum())
        if glyph_area == 0:
            continue
        hole_rows, hole_cols = np.nonzero(hole)
        rows, cols = np.mgrid[0:height, 0:width]
        dx = (cols - (hole_cols.min() + hole_cols.max()) / 2) / (
            (hole_cols.max() - hole_cols.min() + 1) / 2)
        dy = (rows - (hole_rows.min() + hole_rows.max()) / 2) / (
            (hole_rows.max() - hole_rows.min() + 1) / 2)
        corners = int((glyph & (np.abs(dx) > 0.3) & (np.abs(dy) > 0.3)).sum())
        pins.append((RingIcon(
            x, y, area, width, height,
            math.degrees(math.atan2(y - centre_y, x - centre_x)),
            int(np.median(hsv[labels == index][:, 0]))), corners / glyph_area))
    return pins


def find_resupply_ring_icons(frame, _cfg=None) -> "list[RingIcon]":
    """The resupply direction icon on the indicator ring, as ring icons.

    With the resupply point off screen the game draws a small yellow pin on
    the ring the red aircraft icons use, pointing toward it (operator,
    2026-10-02): a circle around the crossed missiles with a solid pointer.
    Its place on the ring is the direction, as for the red icons, so the
    result feeds the same points law. `ring_pins` finds the pins; this keeps
    the ones whose glyph is the crossed missiles, which leaves out the crown
    pin of the priority target (`priority_target.find_priority_ring_icons`).
    The second argument is ignored; it gives this the signature of
    `find_ring_icons`.
    """
    icons = [icon for icon, corner_share in ring_pins(frame)
             if corner_share >= RESUPPLY_PIN_MIN_CORNER_SHARE]
    icons.sort(key=lambda icon: icon.area, reverse=True)
    return icons


class ResupplyMarkerMemory:
    """Hold a detected marker target briefly across scan dropouts."""

    def __init__(self, hold_s: float = RESUPPLY_MARKER_HOLD_S) -> None:
        self._hold_s = max(0.0, float(hold_s))
        self._marker: "ResupplyMarker | None" = None
        self._seen_at: "float | None" = None

    def resolve(self, marker: "ResupplyMarker | None", now: float, *,
                seeking: bool) -> tuple["ResupplyMarker | None", bool]:
        if marker is not None:
            self._marker = marker
            self._seen_at = now
            return marker, False
        if (seeking and self._marker is not None and self._seen_at is not None
                and now - self._seen_at <= self._hold_s):
            return self._marker, True
        return None, False

    def clear(self) -> None:
        self._marker = None
        self._seen_at = None


@dataclass(frozen=True)
class ResupplyPass:
    """The resupply marker was passed. Pixels are at 1200 px of frame height."""
    off_centre_px: float      # its last sighting, from the frame centre
    outward_px: float         # how far out it moved in the second before that
    since_seen_s: float       # how long ago that sighting was


class ResupplyPassWatch:
    """Says when the resupply marker the pursuit was flying at has just been passed.

    The marker going missing is not enough. In the session of 2026-10-13 08:00 to
    18:15 the steered marker went missing for 0.9 s or more 162 times: 49 were
    pickups, and 73 times it was back within 4 s, having sat a median 20 px from
    the centre without moving (-2 px in its last second). At a pickup it was a
    median 60 px out and had moved 28 px outward in its last second. So a pass
    is the marker lost while it was off the centre and moving outward. On that
    session the rule below fires on 36 of the 49 pickups and 5 of the 73
    dropouts; of its 21 other firings, 15 came with the missile count already
    at 4 or more (inferred: a full selected rack, where no count can show the
    pickup).

    The marker must also have been lined up before it moved out. First flight,
    2026-10-13 19:51:52: the marker had just taken the steering 597 px from the
    centre, blinked out for 0.6 s 5 px further out, and the rule above signed
    a pass; the marker was back 0.9 s later and the climb-out had broken the
    approach. The pickups the rule signs on the baseline had the marker a
    median 33 px from the centre a second before (130 at most), so 120 px
    costs one of the 36.

    The marker must also be near enough to fly through. 2026-10-15 12:58:24: the
    marker sat 55 px from the centre, 40 px across, and dropped out for half a
    second; the rule signed a pass, no rearm came, and the climb-out pulled the
    aircraft off it.
    On that day's and the day before's logs, the 9 passes a rearm followed had
    the marker last seen 53 to 67 px across; 16 of the 20 with no rearm after
    them had it under 50 px. Of the 19 rearms there with a marker size, 17 had
    it last seen 53 px across or more; the other two (26 and 34 px) were not
    signed as passes either.

    And the floor is 53 px, not 50. 2026-11-08 17:13:32, Crimson Canyon: the
    marker dropped out 52 px across, about 1 km short of the ring, the pass was
    signed, and the climb-out broke the dive; the marker was back below the nose
    half a second later. Over the logs of 2026-11-01 to 11-08, the climb-outs
    with the marker back within 3 s had it 49 to 52 px across in 34 of 59 with a
    size; of 196 followed by a rearm, one had it under 53 (50 px).

    No I/O and no clock of its own: `update` is called once per steering tick.
    """

    _KEEP_S = 6.0             # sightings older than this are forgotten
    _STEER_WINDOW_S = 2.0     # the marker must have had the steering over this long
    _STEER_SHARE = 0.6
    _BEFORE_S = (1.6, 0.6)    # the outward move is against the sightings this long before the last

    def __init__(self, *, missing_s: float = 0.5, min_off_centre_px: float = 35.0,
                 min_outward_px: float = 5.0, lined_up_px: float = 120.0,
                 min_size_px: float = 53.0, min_approach_s: float = 2.0) -> None:
        self.missing_s = max(0.0, float(missing_s))
        self.min_off_centre_px = float(min_off_centre_px)
        self.min_outward_px = float(min_outward_px)
        self.lined_up_px = float(lined_up_px)
        self.min_size_px = max(0.0, float(min_size_px))
        self.min_approach_s = max(0.0, float(min_approach_s))
        # (time, px off centre, px across, steering)
        self._sightings: "list[tuple[float, float, float, bool]]" = []
        self._judged = False      # this loss has been judged, pass or not

    def update(self, now: float, marker: "ResupplyMarker | None", *, steering: bool,
               active: bool, frame_width: int, frame_height: int) -> "ResupplyPass | None":
        """`marker` is this frame's own detection, or None. `steering`: the
        marker has the steering. `active`: the pursuit is steering at all (no
        dive recovery, no climb-out). Returns the pass once, on the tick the
        marker has been missing `missing_s`."""
        if marker is not None:
            off = math.hypot(marker.x - frame_width / 2,
                             marker.y - frame_height / 2) * 1200.0 / frame_height
            self._sightings = [s for s in self._sightings if now - s[0] <= self._KEEP_S]
            size = max(marker.width, marker.height) * 1200.0 / frame_height
            self._sightings.append((now, off, size, bool(steering and active)))
            self._judged = False
            return None
        if not self._sightings or self._judged:
            return None
        last_t, last_off, last_size, last_steering = self._sightings[-1]
        if now - last_t < self.missing_s:
            return None
        self._judged = True
        if not (active and last_steering):
            return None
        if last_t - self._sightings[0][0] < self.min_approach_s:
            return None
        recent = [s for s in self._sightings if s[0] >= last_t - self._STEER_WINDOW_S]
        if sum(1 for s in recent if s[3]) < self._STEER_SHARE * len(recent):
            return None
        before = sorted(s[1] for s in self._sightings
                        if last_t - self._BEFORE_S[0] <= s[0] <= last_t - self._BEFORE_S[1])
        if not before:
            return None
        was_at = before[len(before) // 2]
        outward = last_off - was_at
        if (last_off < self.min_off_centre_px or outward < self.min_outward_px
                or was_at > self.lined_up_px or last_size < self.min_size_px):
            return None
        self._sightings = []      # the next pass needs its own approach
        return ResupplyPass(last_off, outward, now - last_t)


class ControlledDescent:
    """What the pitch does on the way down to where ACS flies, and the level-off
    there (ADR 171).

    mission_j20 runs out of primaries at 5000 to 7000 m and the pursuit it hands to
    was made at 3000 m. On 2026-11-01 it followed its target down from there with
    nothing to stop it: the dive brake acts under 3000 m and the crash recovery
    waits while a target is in view, so of four pursuits three passed -300 m/s,
    against 8% of the 5,381 pursuits begun under 3500 m. The worst reached -791 m/s
    at 2,978 KPH with the pull-out predicted to end at -9,688 m, and crashed. So the
    aircraft is brought down first, and the pursuit starts where it always has.

    The flight-path angle lands about every 3 s, so this asks for one pulse per new
    sample and never a hold: a held key overshoots on a lagging reading (ADR
    068/069). And no sooner than `min_gap_s` after the last: at 2,035 KPH on
    2026-11-02 05:21:31 five pulses in 6 s all read +17 to +24 deg, and the aircraft
    lost 4,000 m in the next 10 s. With no fresh altitude it presses nothing and
    waits, up to `max_s`:
    the chase it would hand to is what a blind aircraft at 6000 m must not start.

    Nothing pulls up under `min_pull_kph`. Slow, a steep path means a stalling wing,
    not a low nose, and a pull adds drag and steepens it. On 2026-11-01 three of four
    descents did that, UP pulses under about 330 KPH with the path running from -7 to
    -77 deg (17:49:33), and the fourth sent none and stayed under -94 m/s. So the nose
    is left to fall and the speed to come back.

    No I/O and no clock of its own: `update` is called once per steering tick.
    """

    def __init__(self, *, target_alt_m: float, angle_deg: float, tolerance_deg: float,
                 level_angle_deg: float, max_s: float, now: float,
                 min_pull_kph: float = 0.0, min_gap_s: float = 0.0) -> None:
        self.target_alt_m = float(target_alt_m)
        self.angle_deg = float(angle_deg)
        self.tolerance_deg = float(tolerance_deg)
        self.level_angle_deg = float(level_angle_deg)
        self.min_pull_kph = float(min_pull_kph)
        self.min_gap_s = float(min_gap_s)
        self._last_pulse_at: "float | None" = None
        self.pulls_withheld = 0
        self._deadline = now + float(max_s)
        self._sample_ts: "float | None" = None
        self._levelling = False
        self.ended: "str | None" = None   # why it is over

    def update(self, now: float, alt: "float | None", angle: "float | None",
               sample_ts: "float | None", speed_kph: "float | None" = None) -> "str | None":
        """`alt`, `angle` and `speed_kph` are fresh readings or None. "down" or "up":
        one pulse for this new sample. "hold": still flying the descent, with
        nothing to press this tick. None: it is over, and `ended` says why."""
        if self.ended is not None:
            return None
        if now >= self._deadline:
            self.ended = "time limit" + ("" if alt is None else " at %.0f m" % alt)
            return None
        if alt is None or angle is None:
            return "hold"
        self._levelling = self._levelling or alt <= self.target_alt_m
        if self._levelling and angle >= self.level_angle_deg:
            self.ended = "level at %.0f m" % alt
            return None
        if self._last_pulse_at is not None and now - self._last_pulse_at < self.min_gap_s:
            return "hold"
        if sample_ts == self._sample_ts:
            return "hold"
        self._sample_ts = sample_ts
        if not self._levelling and angle > self.angle_deg:
            self._last_pulse_at = now
            return "down"
        if not self._levelling and angle >= self.angle_deg - self.tolerance_deg:
            return "hold"
        if speed_kph is not None and speed_kph < self.min_pull_kph:
            self.pulls_withheld += 1
            return "hold"
        self._last_pulse_at = now
        return "up"


class MissileUrgency:
    """Confirm ammo changes and retain spent-missile urgency for one pursuit."""

    def __init__(self, confirm_reads: int = 3) -> None:
        self._confirm_reads = max(1, int(confirm_reads))
        self._rack = None
        self._candidate: "int | None" = None
        self._candidate_reads = 0
        self._read_id: "int | None" = None
        self._ammo_by_rack: dict[object, int] = {}
        self._last_positive: dict[object, int] = {}
        # The positive count read from each rack before its latest different
        # one. A rearm must rise above it: a stale confirmed 0 compared with a
        # falling count is the rack being fired, not refilled (2026-10-25
        # 18:17:58: 28, 25, ... 9, 5 read as a rearm after a switch-away 0).
        # A confirmed zero forgets it, so a misread that jumped up and back to
        # an empty rack's 0 cannot hold off the rearm that follows.
        self._positive_before: dict[object, int] = {}
        self._missiles_spent = 0
        self._empty = False

    def observe(self, ammo: "int | None", rack: object, *,
                terminal_zero: bool = False,
                resupply_seeking: bool = False,
                read_id: "int | None" = None) -> MissilePriority:
        """Record only stable counts; a rack change does not clear urgency.

        `read_id` identifies the OCR read `ammo` came from. A count seen again
        under the same id is the same read polled twice and does not advance
        the confirmation run; without an id every call counts as a read.

        `terminal_zero` is false for the first rack while a deferred switch is
        pending and during the post-switch HUD grace period. A stable ammo
        increase while actively seeking resupply represents a rearm and starts
        a new priority cycle without requiring a prior zero.
        """
        rearmed = False
        if rack != self._rack:
            self._rack = rack
            self._candidate = None
            self._candidate_reads = 0
        if ammo is None or int(ammo) < 0 or int(ammo) > MISSILE_COUNT_MAX:
            self._candidate = None
            self._candidate_reads = 0
            return self.snapshot()

        ammo = int(ammo)
        if ammo > 0:
            if rack in self._last_positive and self._last_positive[rack] != ammo:
                self._positive_before[rack] = self._last_positive[rack]
            self._last_positive[rack] = ammo
        before = self._positive_before.get(rack)
        rises = before is None or ammo > before
        new_read = read_id is None or read_id != self._read_id
        self._read_id = read_id
        if ammo != self._candidate:
            self._candidate = ammo
            self._candidate_reads = 1
        elif new_read:
            self._candidate_reads += 1
        previous = self._ammo_by_rack.get(rack)
        # The same test the confirmed rearm makes below, on this one read.
        rearm_seen = (ammo in REARM_SIGN_COUNTS and rises
                      and (self._empty or (resupply_seeking and previous is not None
                                           and ammo > previous)))
        if self._candidate_reads < self._confirm_reads:
            return self.snapshot(rearm_seen=rearm_seen)

        if ammo == 0:
            self._last_positive.pop(rack, None)
            self._positive_before.pop(rack, None)
            if terminal_zero:
                self._empty = True

        if ammo > 0 and rises and (self._empty or (resupply_seeking and previous is not None
                                                   and ammo > previous)):
            self._missiles_spent = 0
            self._empty = False
            self._ammo_by_rack.clear()
            self._ammo_by_rack[rack] = ammo
            self._last_positive = {rack: ammo}
            self._positive_before = {}
            rearmed = True
        elif previous is None:
            self._ammo_by_rack[rack] = ammo
        elif ammo < previous:
            self._missiles_spent += previous - ammo
            self._ammo_by_rack[rack] = ammo
        # An increase without an active resupply seek is treated as OCR noise.
        return self.snapshot(rearmed=rearmed)

    def rack_emptied(self, rack: object) -> MissilePriority:
        """The caller confirmed `rack` empty and is switching away from it.

        The pursuit switches racks after a second of zero readings, before
        `observe` has seen the three OCR reads it needs, so the rack's last
        missiles would never be counted. Credit what the rack still held: its
        confirmed count, or the last positive count read from it when none
        was confirmed.
        """
        remaining = self._ammo_by_rack.get(rack)
        if remaining is None:
            remaining = self._last_positive.get(rack, 0)
        self._missiles_spent += max(0, remaining)
        self._ammo_by_rack[rack] = 0
        self._last_positive.pop(rack, None)
        self._positive_before.pop(rack, None)
        return self.snapshot()

    def snapshot(self, *, rearmed: bool = False, rearm_seen: bool = False) -> MissilePriority:
        return MissilePriority(self._missiles_spent, self._empty, rearmed, rearm_seen)


@dataclass(frozen=True)
class HandRearm:
    was: int        # the count confirmed on the rack before the rise
    now: int        # the count it rose to
    weapon: str     # the rack's name as first read
    rose_at: "float | None" = None  # `at` of the first read above `was` in the run that ended here


class HandRearmWatch:
    """Re-arms flown by hand (GAME_BATTLE_MANUAL), confirmed as MissileUrgency
    confirms wingman's own: a count on `confirm_reads` OCR reads in a row, above
    the count last confirmed on the same rack, both at most `max_count`.

    Wingman knows its rack because it presses the switch itself. By hand the
    operator does, so the rack is the weapon panel's name (ADR 180), and a new
    rack starts with no count: another rack's count is not a re-arm (2026-12-01
    06:57:45, a rocket pod's falling count read as one). The rack must stay
    selected from the lower count to the higher one, so a rack refilled at the
    ring and selected later is not dated to the switch.

    - A name unread, or unlike the rack's on a single read (OCR slips such as
      "KIM-ZE spew"), skips the read. A different name read twice running is a
      new rack.
    - An unread count forgets the rack's count: the count is unread through a
      death, and the next life's full racks are not a re-arm (2026-12-01
      06:56:28, a respawn read as one). The caller also resets on the respawn
      screen and outside GAME_BATTLE_MANUAL.
    - A count above `max_count` is no read, as in MissileUrgency: rocket pods
      and the gun counter carry 70 and more.
    - The re-arm is dated by its first read above the old count, not by the
      confirmation: by hand the operator may fire the new missiles at once, and
      the count that confirms comes later and further from the ring (2026-12-01
      07:10:39, 1 rose to 6 and was fired to 5; 3 confirmed 11 s later).
    """

    def __init__(self, confirm_reads: int = 3, max_count: int = MISSILE_COUNT_MAX) -> None:
        self._confirm_reads = max(1, int(confirm_reads))
        self._max_count = int(max_count)
        self.reset()

    def reset(self) -> None:
        self._rack: "str | None" = None
        self._other: "str | None" = None    # a different name read once
        self._confirmed: "int | None" = None
        self._candidate: "int | None" = None
        self._reads = 0
        self._read_id = None
        self._rose_at: "float | None" = None

    def observe(self, ammo: "int | None", weapon: "str | None",
                read_id: "int | None" = None, at: "float | None" = None) -> "HandRearm | None":
        """One tick's count and weapon name, read at `at`; the re-arm it confirms, else None.

        `read_id` as in MissileUrgency.observe: a count seen again under the same
        id is one OCR read polled twice and does not advance the confirmation."""
        if ammo is None:
            self._confirmed = self._rose_at = None
            self._candidate, self._reads = None, 0
            return None
        name = " ".join(str(weapon or "").replace("_", " ").split())
        if not name:
            return None
        if self._rack is None or same_weapon(name, self._rack):
            self._rack = self._rack or name
            self._other = None
        elif self._other is not None and same_weapon(name, self._other):
            self._rack, self._other = name, None
            self._confirmed = self._rose_at = None
            self._candidate, self._reads = None, 0
        else:
            self._other = name
            return None
        ammo = int(ammo)
        if ammo < 0 or ammo > self._max_count:
            self._candidate, self._reads = None, 0
            return None
        if self._confirmed is None or ammo <= self._confirmed:
            self._rose_at = None
        elif self._rose_at is None:
            self._rose_at = at
        new_read = read_id is None or read_id != self._read_id
        self._read_id = read_id
        if ammo != self._candidate:
            self._candidate, self._reads = ammo, 1
        elif new_read:
            self._reads += 1
        if self._reads < self._confirm_reads or ammo == self._confirmed:
            return None
        was, rose_at = self._confirmed, self._rose_at
        self._confirmed, self._rose_at = ammo, None
        if was is not None and ammo > was:
            return HandRearm(was, ammo, self._rack, rose_at)
        return None


def resupply_preempts(*, priority: MissilePriority,
                      marker_visible: bool) -> bool:
    """Whether a visible marker takes priority after two confirmed missiles."""
    if not marker_visible:
        return False
    return (priority.empty
            or priority.missiles_spent >= RESUPPLY_MIN_MISSILES_SPENT)


def marker_nearer_than_target(marker: ResupplyMarker, target_error_x: "float | None",
                              target_error_y: "float | None",
                              frame_width: int, frame_height: int) -> bool:
    """Whether the marker is nearer the screen centre than the visible target.

    While weapons remain, the pursuit goes for whichever of the two is nearer
    the centre (operator, 2026-10-02). The target errors are the tracker's,
    in half-frame units; a target with no error on an axis counts as centred
    on it, and no target at all leaves the marker nearer.
    """
    if target_error_x is None and target_error_y is None:
        return True
    marker_px = math.hypot(marker.x - frame_width / 2, marker.y - frame_height / 2)
    target_px = math.hypot((target_error_x or 0.0) * frame_width / 2,
                           (target_error_y or 0.0) * frame_height / 2)
    return marker_px <= target_px
