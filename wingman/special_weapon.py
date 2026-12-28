"""The special weapon's HUD icon, and when to spend the weapon (ADR 173).

Every jet that has a special weapon draws one icon above the `Q` key cap, left of the
speed and altitude readout. Its states, from live MiG-23 frames on 2026-11-07:

- ready: a thin white ring, all the way round, around the jet's own glyph;
- active, just after a press: the glyph with the ring draining as an arc, for about
  3.5 s;
- cooldown: a grey disc with the seconds left (60 down to 0);
- not unlocked: nothing at all, not even the key cap.

Only the full ring means a press will be taken, so the reader answers one question:
is the ring lit all the way round? The glyph differs per jet and the ring does not,
so the reader looks at the ring only. The disc behind it is translucent, so its
inside says nothing on its own. A sector of the ring counts as lit when the ring's
brightest pixels there are white and stand above both the disc just inside the ring
and the background just outside it. A bright cloud behind the icon lifts the
outside too, so the outside margin is small and the inside margin large.

`SpecialWeaponPresser` decides when the press goes out. It has no I/O and takes the
clock as an argument, so its rules are tested without a game.
"""

from __future__ import annotations

import logging
import math
import threading
import time

import numpy as np

from .keybindings import FLIGHT_CONTROL_KEYS
from .shot_hold import ShotHold
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

# Bands as fractions of the ring's radius, measured on the 1920x1200 frames of
# 2026-11-07 (ring centre 570.5, 717.2 px, radius 34.4 px) and the 960x600 path
# black-box frames of the same session.
_RING_BAND = (0.85, 1.15)
_INSIDE_BAND = (0.55, 0.78)
_OUTSIDE_BAND = (1.22, 1.45)

TRIGGERS = ("incoming", "low_flares", "low_fuel", "gun_heat", "ready", "lead_aligned",
            "charged", "hold_to_empty", "hold_for", "hold_while_incoming",
            "hold_while_steering", "pursuit_in_range", "hold_until_shot")
# pursuit_in_range (ADR 243): a tap, only while a pursuit's tracked target reads under
# the row's `max_range_km` on its nameplate.
# Triggers that hold `q` down rather than tap it: hold_to_empty until the fuel reads
# empty (ADR 203), hold_for for the row's `hold_s` seconds (ADR 207),
# hold_while_incoming until the incoming warning has gone (ADR 234),
# hold_while_steering while wingman holds a flight control key (ADR 239),
# hold_until_shot from a pursuit's target in view until a missile has gone and had its
# time to fly (ADR 276).
HOLD_TRIGGERS = ("hold_to_empty", "hold_for", "hold_while_incoming",
                 "hold_while_steering", "hold_until_shot")
# Triggers the pursuit answers on its own pictures (aimed_ability.py), several
# times a second, not the battle tick: the ability has to be aimed first (ADR 186).
AIMED_TRIGGERS = ("lead_aligned",)


def abilities(cfg: "dict | None") -> "dict[str, dict]":
    """`special_weapon.abilities`: the abilities known by their glyph on any jet,
    name -> row ({glyph, trigger, ...}). ADR 186: an ability is a row here, not
    a jet's profile, so every jet that draws the glyph gets the same rule."""
    table = (cfg or {}).get("abilities") or {}
    return {str(name): dict(row) for name, row in table.items() if isinstance(row, dict)}


def resolve_profile(jet_section: "dict | None", glyph: "str | None",
                    cfg: "dict | None") -> "dict | None":
    """The special weapon this jet spends, and how: its own profile section when it
    has one, else the row of the ability its glyph names (ADR 186). One answer for
    the battle tick (tick_handlers) and the pursuit (aimed abilities), so the two
    cannot disagree about the jet."""
    if jet_section:
        # ADR 197: `trigger: none` on a jet keeps `q` unpressed on that jet, ahead
        # of its glyph's row and of `unknown_trigger` (the KF-21).
        if jet_section.get("trigger") == "none":
            return None
        return dict(jet_section)
    return ability_profile(glyph, cfg)


def ability_profile(glyph: "str | None", cfg: "dict | None") -> "dict | None":
    """What the ability named by `glyph` does: its row without the template path,
    plus `ability`. None for a glyph with no row.

    'other' (a lit ring round a glyph no row knows) gets `unknown_trigger`
    (ADR 190: "anytime an undefined special weapon appears activate it
    automatically"), as ability 'unknown'; "none" leaves it unpressed."""
    if glyph == "other":
        trigger = _setting(cfg or {}, "unknown_trigger")
        if not trigger or trigger == "none" or trigger in AIMED_TRIGGERS:
            return None
        return {"ability": "unknown", "trigger": str(trigger)}
    row = abilities(cfg).get(glyph) if glyph else None
    if not row or not row.get("trigger"):
        return None
    profile = {key: value for key, value in row.items() if key != "glyph"}
    profile["ability"] = glyph
    return profile


def _setting(cfg: dict, key: str):
    """`special_weapon.<key>` from the config, or the schema's one default (CR-018-16)."""
    from .config_schema import schema_default

    value = cfg.get(key)
    return schema_default(f"special_weapon.{key}") if value is None else value


class RingGeometry:
    """Per-sector pixel indices for one frame size, built once and reused."""

    def __init__(self, crop_box, frame_shape, sectors: int):
        h, w = frame_shape[:2]
        x1, y1, x2, y2 = crop_box[:4]
        cx = (x1 + x2) / 2.0 * w
        cy = (y1 + y2) / 2.0 * h
        # The crop hugs the ring, so its half-height is the ring's radius; the
        # height, not the width, so a frame with another aspect keeps a circle.
        r = (y2 - y1) / 2.0 * h
        self.radius = r
        self.cx, self.cy = cx, cy
        half = int(math.ceil(r * _OUTSIDE_BAND[1])) + 1
        self.x0 = int(round(cx)) - half
        self.y0 = int(round(cy)) - half
        self.size = 2 * half
        self.valid = (r >= 6 and self.x0 >= 0 and self.y0 >= 0
                      and self.x0 + self.size <= w and self.y0 + self.size <= h)
        yy, xx = np.mgrid[0:self.size, 0:self.size]
        dy = yy - (cy - self.y0)
        dx = xx - (cx - self.x0)
        d = np.hypot(dy, dx) / max(r, 1e-6)
        sector = (((np.arctan2(dy, dx) + np.pi) / (2 * np.pi) * sectors).astype(int)
                  % sectors)
        self.ring, self.inside, self.outside = [], [], []
        for k in range(sectors):
            sk = sector == k
            self.ring.append(np.flatnonzero(sk & (d >= _RING_BAND[0]) & (d <= _RING_BAND[1])))
            self.inside.append(np.flatnonzero(sk & (d >= _INSIDE_BAND[0]) & (d < _INSIDE_BAND[1])))
            self.outside.append(np.flatnonzero(sk & (d > _OUTSIDE_BAND[0]) & (d <= _OUTSIDE_BAND[1])))


# A sector whose ring pixels are mostly strongly coloured is covered by a HUD
# overlay (2026-11-07: both misreads caught on camera were a yellow target marker
# across the ring), not unlit. The ring itself is white.
_COVERED_MIN_SATURATION = 120
_COVERED_MIN_VALUE = 120
_COVERED_FRACTION = 0.3


def lit_sectors(frame, geometry: RingGeometry, **thresholds) -> int:
    """How many of the ring's sectors are lit in this BGR frame."""
    return ring_sectors(frame, geometry, **thresholds)[0]


def ring_sectors(frame, geometry: RingGeometry, *, min_value: float = 200.0,
                 max_saturation: float = 60.0, inside_margin: float = 40.0,
                 outside_margin: float = 8.0) -> "tuple[int, int]":
    """(lit, covered): the ring's sectors that are lit, and those that are not lit
    but covered by a coloured overlay, in this BGR frame."""
    import cv2

    g = geometry
    crop = frame[g.y0:g.y0 + g.size, g.x0:g.x0 + g.size]
    hsv = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_BGR2HSV)
    v = hsv[..., 2].reshape(-1).astype(np.float32)
    s = hsv[..., 1].reshape(-1).astype(np.float32)
    lit = covered = 0
    for ring, inside, outside in zip(g.ring, g.inside, g.outside, strict=True):
        if ring.size == 0 or inside.size == 0 or outside.size == 0:
            continue
        rv = v[ring]
        rs = s[ring]
        peak = float(np.percentile(rv, 90))
        if (peak >= min_value
                and float(np.median(rs[rv >= peak - 1])) <= max_saturation
                and peak - float(np.median(v[inside])) >= inside_margin
                and peak - float(np.median(v[outside])) >= outside_margin):
            lit += 1
        elif float(np.mean((rs >= _COVERED_MIN_SATURATION)
                           & (rv >= _COVERED_MIN_VALUE))) >= _COVERED_FRACTION:
            covered += 1
    return lit, covered


# The ability's glyph inside the ring (operator, 2026-11-15: "whenever a jet has the
# refuel special ability ... activate it when afterburner fuel reaches 50% or
# lower"). The HUD draws each glyph pixel for pixel the same, so its white pixels
# inside the disc are compared with a template's. Measured on 689 saved crops of
# 2026-11-07..15: the refuel glyph scores 0.95-1.00 against the refuel template, the
# missiles-and-arrow glyph (F-100) 0.67-0.68, every other glyph 0.26 or less.
_PRESS_CAPTURE_S = 5.0     # a drop or a second press this soon after a press is saved
_UNKNOWN_LOG_S = 10.0      # GLYPH: line while the glyph is unknown, this often
_UNKNOWN_SAVE_S = 30.0     # and one icon crop per round once it has been unknown this long
_GLYPH_FORGET_S = 20.0     # no reads this long (the lobby): the next round starts unknown
_GLYPH_RADIUS = 0.62       # of the ring's radius: the glyph, not the disc's edge
_GLYPH_SIZE = 40           # the mask is compared at this size, so any resolution works


def glyph_mask(image, cx: float, cy: float, r: float):
    """The glyph's white pixels inside the disc around (cx, cy), radius r, as a
    _GLYPH_SIZE square boolean mask, or None when the square leaves the image."""
    import cv2

    half = r * _GLYPH_RADIUS
    x0, y0 = int(round(cx - half)), int(round(cy - half))
    x1, y1 = int(round(cx + half)), int(round(cy + half))
    if x0 < 0 or y0 < 0 or x1 > image.shape[1] or y1 > image.shape[0]:
        return None
    hsv = cv2.cvtColor(np.ascontiguousarray(image[y0:y1, x0:x1]), cv2.COLOR_BGR2HSV)
    v = hsv[..., 2].astype(np.int16)
    s = hsv[..., 1].astype(np.int16)
    yy, xx = np.mgrid[0:v.shape[0], 0:v.shape[1]]
    d = np.hypot(yy - (cy - y0), xx - (cx - x0)) / max(r, 1e-6)
    inside = d < _GLYPH_RADIUS
    disc = (d >= _GLYPH_RADIUS * 0.85) & inside
    # Relative to the disc, not an absolute white: an ability that is not available
    # yet (gun cool-down on a cold gun, 2026-11-15 06:58) draws its glyph dim, with
    # no lit ring. Halfway from the disc to the glyph's brightest pixels.
    base = float(np.median(v[disc])) if disc.any() else 0.0
    top = float(np.percentile(v[inside], 98)) if inside.any() else 0.0
    if top - base < 25:
        mask = np.zeros(v.shape, dtype=bool)
    else:
        mask = inside & (v >= base + 0.5 * (top - base)) & (s <= 110)
    return cv2.resize(mask.astype(np.uint8), (_GLYPH_SIZE, _GLYPH_SIZE),
                      interpolation=cv2.INTER_NEAREST).astype(bool)


def glyph_iou(a, b) -> float:
    """Overlap of two glyph masks, 0..1; 0 when either is empty."""
    if a is None or b is None:
        return 0.0
    union = int((a | b).sum())
    return float((a & b).sum()) / union if union else 0.0


def load_glyph_template(path: str, crop_box, frame_shape=(1200, 1920)):
    """The glyph mask from a saved drop crop (the capture's 2x-ring square cut from
    a `frame_shape` frame), or None when the file is missing."""
    import os

    import cv2

    if not path or not os.path.exists(path):
        return None
    image = cv2.imread(path)
    if image is None:
        return None
    g = RingGeometry(crop_box, frame_shape, 16)
    pad = g.size // 2
    return glyph_mask(image, g.cx - (g.x0 - pad), g.cy - (g.y0 - pad), g.radius)


class SpecialWeaponReader:
    """The ring's state, read each battle tick, for the handlers to ask.

    READY needs two reads in a row; anything else takes effect on one, so a taken
    press shows on the next read and a single misread cannot cost a press. A read
    older than `stale_after_s` answers None (unknown), never READY.
    """

    def __init__(self, crop_box, cfg: dict | None = None, clock=time.time):
        cfg = cfg or {}
        self._box = crop_box
        self._sectors = int(_setting(cfg, "sectors"))
        self._min_lit = int(_setting(cfg, "min_lit_sectors"))
        self._min_lit_covered = int(_setting(cfg, "min_lit_when_covered"))
        self._stale_after_s = float(_setting(cfg, "stale_after_s"))
        self._thresholds = {
            "min_value": float(_setting(cfg, "min_value")),
            "max_saturation": float(_setting(cfg, "max_saturation")),
            "inside_margin": float(_setting(cfg, "inside_margin")),
            "outside_margin": float(_setting(cfg, "outside_margin")),
        }
        self._clock = clock
        self._geometry: RingGeometry | None = None
        self._geometry_shape = None
        self._lock = threading.Lock()
        self._ready = False
        self._ready_streak = 0
        self._lit = 0
        self._ts = 0.0
        # A READY that drops to a partial ring is either a taken press (the arc) or
        # a misread; the crop is saved so the two can be told apart against the
        # press log (2026-11-07: 8 one-read drops to 11-14/16 in 7 rounds).
        self._capture_dir = str(_setting(cfg, "capture_dir"))
        self._capture_left = int(_setting(cfg, "capture_max"))
        # The ability glyphs recognised on any jet (the `abilities` table: refuel,
        # gun cool-down, nuke): two reads in a row agreeing. The best template at
        # glyph_min_iou or more names it; none, 'other'.
        self._glyph_min_iou = float(_setting(cfg, "glyph_min_iou"))
        self._templates = {}
        if crop_box is not None:
            for name, row in abilities(cfg).items():
                path = str(row.get("glyph") or "")
                try:
                    template = load_glyph_template(path, crop_box)
                except Exception as exc:
                    logger.debug("Special weapon: %s glyph template not loaded: %s",
                                 name, exc)
                    template = None
                if template is None:
                    logger.warning("Special weapon: no %s glyph template at %s; that "
                                   "ability will not be recognised", name, path)
                else:
                    self._templates[name] = template
        self._glyph = None
        self._glyph_candidate = None
        self._glyph_streak = 0
        self._glyph_read_ts = clock()
        self._unknown_since = None
        self._unknown_last = 0.0
        self._unknown_logged = 0.0
        self._unknown_saved = False
        self._last_lit = 0
        # Presses, for the capture: a drop of any depth within _PRESS_CAPTURE_S of a
        # press, and the picture at a retry, are saved (2026-11-15: 2 of 7 Tornado
        # presses were not taken, and its taken presses read 0/16 or 13/16).
        self._last_press_ts = 0.0
        self._last_frame = None

    def update(self, frame) -> None:
        """Read the ring in this frame. Never raises."""
        if self._box is None or frame is None or getattr(frame, "ndim", 0) != 3:
            return
        try:
            if self._geometry_shape != frame.shape[:2]:
                self._geometry = RingGeometry(self._box, frame.shape, self._sectors)
                self._geometry_shape = frame.shape[:2]
            if not self._geometry.valid:
                return
            lit, covered = ring_sectors(frame, self._geometry, **self._thresholds)
        except Exception as exc:  # perception must not cost the tick
            logger.debug("Special weapon: ring read failed: %s", exc)
            return
        self._last_frame = frame
        self._last_lit = lit
        dropped = self.note_lit(lit, covered)
        if dropped and (lit >= self._sectors // 2
                        or self._clock() - self._last_press_ts <= _PRESS_CAPTURE_S):
            self._capture_drop(frame, lit)
        if self._templates:
            g = self._geometry
            try:
                mask = glyph_mask(frame, g.cx, g.cy, g.radius)
                scores = {name: glyph_iou(mask, t) for name, t in self._templates.items()}
            except Exception as exc:
                logger.debug("Special weapon: glyph read failed: %s", exc)
                return
            best = max(scores, key=scores.get)
            iou = scores[best]
            self._note_unknown(frame, best, iou)
            if iou >= self._glyph_min_iou:
                self.note_glyph(best, iou)
            elif self._ready_streak > 0:
                self.note_glyph("other", iou)       # a lit ring round another glyph
            else:
                self.note_glyph(None, iou)          # unlit and unmatched: says nothing

    def _note_unknown(self, frame, best: str, iou: float) -> None:
        """ADR 173 D2e: while the glyph is still unknown in a round, log the best match
        every _UNKNOWN_LOG_S, and save the icon once after _UNKNOWN_SAVE_S (an A-4
        round on 2026-11-15 went 90 s unrecognised, where two others took 2-6 s)."""
        now = self._clock()
        if self._glyph is not None:
            self._unknown_since = None
            return
        if self._unknown_since is None or now - self._unknown_last > _GLYPH_FORGET_S:
            self._unknown_since, self._unknown_logged, self._unknown_saved = now, 0.0, False
        self._unknown_last = now
        if now - self._unknown_logged >= _UNKNOWN_LOG_S:
            self._unknown_logged = now
            logger.debug("GLYPH: unknown for %.0fs, best %s %.2f, ring %d/%d lit",
                         now - self._unknown_since, best, iou,
                         self._last_lit, self._sectors)
        if not self._unknown_saved and now - self._unknown_since >= _UNKNOWN_SAVE_S:
            self._unknown_saved = True
            self._capture_drop(frame, -1, tag=f"unknown_{best}{int(round(iou * 100)):02d}")

    def note_glyph(self, glyph: "str | None", iou: float = 0.0) -> None:
        """Record the glyph one read saw; two in a row set it.

        A named glyph is read lit or dim. 'other' comes from lit reads only (a dim,
        unmatched disc is a cooldown count or no icon, and says nothing: None), and
        never replaces a named glyph: the cooldown digits and the active state hide
        the glyph, and the jet keeps its ability. The glyph is forgotten when the
        reads stop for _GLYPH_FORGET_S (the lobby between rounds), so the next
        round's jet starts unknown."""
        now = self._clock()
        with self._lock:
            if now - self._glyph_read_ts > _GLYPH_FORGET_S:
                self._glyph = self._glyph_candidate = None
                self._glyph_streak = 0
            self._glyph_read_ts = now
            if glyph is None:
                self._glyph_candidate, self._glyph_streak = None, 0
                return
            if glyph == self._glyph_candidate:
                self._glyph_streak += 1
            else:
                self._glyph_candidate, self._glyph_streak = glyph, 1
            was = self._glyph
            if self._glyph_streak >= 2 and not (
                    glyph == "other" and was not in (None, "other")):
                self._glyph = glyph
            changed = self._glyph != was
        if changed:
            logger.info("Special weapon glyph: %s (best match %.2f)", self._glyph, iou)

    def glyph(self) -> "str | None":
        """The ring's glyph by its ability's name in the `abilities` table ('refuel',
        'gun_cooldown', 'nuke'), 'other' for any other glyph, None before two reads
        agree."""
        with self._lock:
            return self._glyph

    def note_press(self) -> None:
        """A `q` press went out. A second press within _PRESS_CAPTURE_S is a retry,
        the first not taken: its picture is saved. Never raises."""
        now = self._clock()
        retry = now - self._last_press_ts <= _PRESS_CAPTURE_S
        self._last_press_ts = now
        if retry and self._last_frame is not None and self._geometry is not None:
            self._capture_drop(self._last_frame, -1, tag="retry")

    def _capture_drop(self, frame, lit: int, tag: str = "") -> None:
        """Save the icon from a READY that dropped to a partial ring, or (`tag`
        retry) the ring still lit at a retry. Never raises."""
        if self._capture_left <= 0:
            return
        self._capture_left -= 1
        try:
            import os

            import cv2

            g = self._geometry
            pad = g.size // 2
            y0, x0 = max(0, g.y0 - pad), max(0, g.x0 - pad)
            crop = frame[y0:g.y0 + g.size + pad, x0:g.x0 + g.size + pad]
            os.makedirs(self._capture_dir, exist_ok=True)
            now = self._clock()
            stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
            what = tag if tag else f"lit{lit:02d}"
            name = f"{stamp}.{int(now * 1000) % 1000:03d}_{what}.png"
            cv2.imwrite(os.path.join(self._capture_dir, name), crop)
            logger.debug("Special weapon icon: drop to %d/%d saved as %s",
                         lit, self._sectors, name)
        except Exception as exc:
            logger.debug("Special weapon: drop capture failed: %s", exc)

    def note_lit(self, lit: int, covered: int = 0) -> bool:
        """Record one read of `lit` sectors, `covered` more under a coloured overlay.
        True when this read ended a READY.

        A full ring is `min_lit_sectors` lit. A ring partly under a HUD marker is
        READY too when at least `min_lit_when_covered` are lit and the covered ones
        make up the rest; a taken press's draining arc (12-13 lit on its first read,
        fewer after) cannot hold that for the two reads READY needs."""
        lit_now = lit >= self._min_lit or (
            lit >= self._min_lit_covered and lit + covered >= self._min_lit)
        with self._lock:
            self._lit = lit
            self._ready_streak = self._ready_streak + 1 if lit_now else 0
            was = self._ready
            self._ready = self._ready_streak >= 2
            self._ts = self._clock()
        if self._ready != was:
            logger.debug("Special weapon icon: %s (lit %d/%d)",
                         "READY" if self._ready else "not ready", lit, self._sectors)
        return was and not self._ready

    def ready(self) -> "bool | None":
        """True when the ring is lit, False when not, None when there is no fresh read."""
        with self._lock:
            if self._ts == 0.0 or self._clock() - self._ts > self._stale_after_s:
                return None
            return self._ready

    def charge(self) -> "int | None":
        """ADR 199: the ring's lit sectors on the last read (its charge level, 0 to
        `sectors`), None when there is no fresh read."""
        with self._lock:
            if self._ts == 0.0 or self._clock() - self._ts > self._stale_after_s:
                return None
            return self._lit

    def reset(self) -> None:
        """Forget the reading: a new life or a new round starts unknown."""
        with self._lock:
            self._lit = 0
            self._ready = False
            self._ready_streak = 0
            self._ts = 0.0


class FuelEmptyWatch:
    """ADR 203: when a `q` held for a hold_to_empty ability may be let go.

    `observe(pct, ts)` with the afterburner fuel reading and its time: True once two
    fresh readings in a row are at or under `at` (0, "until fuel reports 0%").
    Counted per reading, not per call, as _low_fuel counts the refuel: the fuel OCR
    misreads now and then, and one misread must not cut the hold short."""

    def __init__(self, at: float = 0.0):
        self._at = float(at)
        self._last_ts = None
        self._streak = 0

    def observe(self, pct, ts) -> bool:
        if pct is None:
            return False
        if ts != self._last_ts:
            self._last_ts = ts
            self._streak = self._streak + 1 if pct <= self._at else 0
        return self._streak >= 2


class IncomingClearWatch:
    """ADR 234: when the incoming warning has gone, for a hold_while_incoming ability.

    `observe(pass_ts, last_seen_ts)` with the analyzer's latest incoming pass (its
    start time, `get_incoming_cache_timestamp`) and the warning's last sighting
    (`incoming_last_seen_ts`). A pass that saw the warning wrote its sighting after
    its own start, so a pass that started after the last sighting did not see it.
    True once `passes` such passes in a row have gone by. Counted per pass, not per
    call or by the clock: passes come about every 1.5 s, and inside an alert one now
    and then misses the warning (2026-12-11: between two sightings, no pass missed
    877 times and one pass missed 37 times). One miss must not let go.

    The caller asks at least once a pass: the hold's thread every 0.05 s, the battle
    tick once a pass. A pass never asked about goes uncounted, so a missed ask makes
    the alert last longer, never shorter."""

    def __init__(self, passes: int = 2):
        self._passes = max(1, int(passes))
        self._last_seen = None
        self._last_pass = None
        self._empty = 0

    def observe(self, pass_ts, last_seen_ts) -> bool:
        seen = float(last_seen_ts or 0.0)
        if seen != self._last_seen:
            # A new sighting: the passes before it count for nothing.
            self._last_seen = seen
            self._empty = 0
        if pass_ts and pass_ts > seen and pass_ts != self._last_pass:
            self._last_pass = pass_ts
            self._empty += 1
        return self._empty >= self._passes


class MissileAlert:
    """ADR 234: the INCOMING alert a hold_while_incoming ability answers, from its
    edge until its warning has gone (`IncomingClearWatch`, over
    `incoming_clear_passes` passes).

    `inbound(missile_edge)` once a battle tick: True while the alert lasts, so an
    icon that comes READY halfway through a missile's flight is still held.
    `until()` is the hold's release check. It watches the alert's own count, so the
    alert ends with the hold's release and no second hold starts off it. Only the
    hold's thread asks meanwhile: the battle tick asks a hold trigger nothing while
    a hold runs."""

    def __init__(self, analyzer, cfg: "dict | None" = None):
        self._analyzer = analyzer
        self._passes = int(_setting(cfg or {}, "incoming_clear_passes"))
        self._watch = None

    def _gone(self, watch: IncomingClearWatch) -> bool:
        # An unreadable analyzer is no reason to let go; hold_max_s is.
        try:
            pass_ts = self._analyzer.get_incoming_cache_timestamp()
            seen = self._analyzer.incoming_last_seen_ts()
        except Exception as exc:
            logger.debug("Special weapon: incoming warning unread: %s", exc)
            return False
        return watch.observe(pass_ts, seen)

    def inbound(self, missile_edge: bool) -> bool:
        if missile_edge:
            self._watch = IncomingClearWatch(self._passes)
        watch = self._watch
        if watch is None:
            return False
        if self._gone(watch):
            self._watch = None
            return False
        return True

    def until(self):
        watch = self._watch or IncomingClearWatch(self._passes)
        reason = f"no incoming for {self._passes} passes"
        return lambda: reason if self._gone(watch) else None


def special_hold_plan(trigger: str, sw: dict, analyzer, cfg: "dict | None",
                      alert: "MissileAlert | None" = None, ctrl=None):
    """How long a hold trigger holds `q`: (until, max_s, cap_reason).

    `until()` names a reason to let go or None; `max_s` is the cap; `cap_reason`
    names the cap in the release line, or None for the controller's "cap".
    - hold_to_empty (ADR 203): until two fuel readings in a row are at or under the
      row's `fuel_at` (operator, 2026-11-24: "held until fuel reports 0%");
    - hold_for (ADR 207): the row's `hold_s`, named "held for 4 s";
    - hold_while_incoming (ADR 234): until the incoming warning has gone (operator,
      2026-12-11: "held down until incoming missile is no longer detected");
    - hold_while_steering (ADR 239): nothing here; the hold presses `q` alongside
      the flight control keys (`hold_alongside`), and ends when the last goes up;
    - hold_until_shot (ADR 276): `ShotHold`, which waits hold_max_s for the shot itself,
      so the cap here leaves the countdown after a late shot room.
    The other untimed holds stop at hold_max_s."""
    if trigger == "hold_for":
        hold_s = float(sw["hold_s"])
        return (lambda: None), hold_s, f"held for {hold_s:g} s"
    max_s = float(_setting(cfg or {}, "hold_max_s"))
    if trigger == "hold_while_steering":
        return (lambda: None), max_s, None
    if trigger == "hold_while_incoming":
        return (alert or MissileAlert(analyzer, cfg)).until(), max_s, None
    if trigger == "hold_until_shot":
        return _until_shot(sw, analyzer, cfg, ctrl, max_s), 2 * max_s, None
    watch = FuelEmptyWatch(float(sw.get("fuel_at") or 0))

    def _until():
        pct, ts = analyzer.get_afterburner_fuel_reading()
        return f"fuel {pct}%" if watch.observe(pct, ts) else None

    return _until, max_s, None


class ShotGate:
    """The controller's side of the limit: the running `ShotHold`, asked before `f` is
    tapped. With none, or one that is over, every tap goes out."""

    def __init__(self):
        self._hold = None

    def watch(self, hold: "ShotHold") -> None:
        self._hold = hold

    def may_fire(self, now: float) -> bool:
        hold = self._hold
        return hold is None or hold.may_fire(now)


def _until_shot(sw: dict, analyzer, cfg: "dict | None", ctrl, wait_max_s: float):
    """ADR 276: `ShotHold` over the pursuit's target and the missile count, as the
    hold's release check. The controller's `shot_gate` asks it before each `f` (ADR 277)."""
    hold = ShotHold(time.monotonic(), s_per_km=float(sw["s_per_km"]), wait_max_s=wait_max_s,
                    shots=sw.get("shots"), shots_half=sw.get("shots_half"),
                    target_memory_s=float(_setting(cfg or {}, "shot_target_memory_s")),
                    unread_km=float(_setting(cfg or {}, "shot_unread_km")))

    def _until():
        # The read number first: a read landing between the two is taken as not seen yet.
        seq = analyzer.get_ammo_missiles_read_seq()
        return hold.observe(time.monotonic(), tracked=tracked_nameplate(ctrl) is not None,
                            km=pursuit_target_km(ctrl), missiles=analyzer.get_ammo_missiles(),
                            health=pursuit_target_health(ctrl), read_seq=seq)

    ctrl.shot_gate.watch(hold)

    return _until


def hold_alongside(trigger: str) -> "tuple[str, ...] | None":
    """ADR 239: the keys a hold trigger's `q` must go down with, or None.

    hold_while_steering (operator, 2026-12-13, the SU-47's loop): "should be only
    activated by holding the 'q' button when holding down any flight control key".
    Their six uses that afternoon each pressed `q` with i, j, k or l already down and
    let it go at or before that key; wingman's bare taps spent the ring every time."""
    return FLIGHT_CONTROL_KEYS if trigger == "hold_while_steering" else None


class SpecialWeaponPresser:
    """When a jet's special weapon is pressed (ADR 173 D3).

    `tick(now, ready, fired)`: `fired` is the jet's trigger this tick, an edge for
    `incoming` and a level for the others. Returns True when `q` should
    go out now. A press that the icon does not answer (it stays READY) is repeated
    after `retry_s`, up to `max_presses` presses for one trigger; a new edge, or the
    icon leaving READY, starts the count again. A trigger that fires while the icon
    is not READY is dropped, not queued.
    """

    def __init__(self, trigger: str, *, retry_s: float = 3.0, max_presses: int = 2):
        if trigger not in TRIGGERS:
            raise ValueError(f"special weapon trigger {trigger!r} not one of {TRIGGERS}")
        self.trigger = trigger
        self._retry_s = float(retry_s)
        self._max_presses = int(max_presses)
        self._pending = False
        self._presses = 0
        self._last_press = None
        self.skipped_not_ready = 0
        self.gave_up = 0

    @classmethod
    def from_config(cls, trigger: str, cfg: dict | None) -> "SpecialWeaponPresser":
        cfg = cfg or {}
        return cls(trigger, retry_s=float(_setting(cfg, "press_retry_s")),
                   max_presses=int(_setting(cfg, "max_presses")))

    def tick(self, now: float, ready: "bool | None", fired: bool) -> bool:
        if ready is not True:
            # Not READY: a press went through, or there is nothing to press.
            self._presses = 0
            self._pending = False
            if fired and self.trigger == "incoming":
                self.skipped_not_ready += 1
            return False
        if self.trigger == "incoming":
            if fired:
                self._pending = True
                self._presses = 0
        else:
            self._pending = fired
            if self.trigger == "hold_until_shot" or (
                    not fired and self.trigger in AIMED_TRIGGERS):
                # The aim came off: the next time it is on is a new attempt. A hold until a
                # shot is one each time: its own end, not the icon, says it is over (ADR 276).
                self._presses = 0
        if not self._pending:
            return False
        if self._last_press is not None and now - self._last_press < self._retry_s:
            return False
        if self._presses >= self._max_presses:
            if self._pending and self.trigger == "incoming":
                self._pending = False
            self.gave_up += 1
            if self.gave_up == 1 or self.gave_up % 20 == 0:
                logger.warning("Special weapon: %d presses and the icon still reads "
                               "READY; waiting for it to change (%s trigger)",
                               self._presses, self.trigger)
            return False
        self._last_press = now
        self._presses += 1
        return True


def tracked_nameplate(ctrl) -> "tuple[float, float] | None":
    """Where the target a pursuit is tracking now has its nameplate; None with no
    pursuit or no target in view."""
    return ctrl._gun_cluster if ctrl._pursuing.is_set() else None


def _target_reader(ctrl):
    """(reader, nameplate, oldest reading allowed) for the target a pursuit is tracking
    now, or None."""
    cluster, reader = tracked_nameplate(ctrl), ctrl._target_range
    if cluster is None or reader is None:
        return None
    return reader, cluster, ctrl._gun_range_max_age_s


def pursuit_target_health(ctrl) -> "float | None":
    """ADR 277: the health of the target a pursuit is tracking now, 0 to 1, off the bar
    under its nameplate; None as `pursuit_target_km`."""
    target = _target_reader(ctrl)
    return None if target is None else target[0].latest_health(*target[1:])


def pursuit_target_km(ctrl) -> "float | None":
    """ADR 243: the range of the target a pursuit is tracking now, off its nameplate
    (target_range.py, the gun's 2 km gate's reading), at most `gun_range_max_age_s`
    old. None with no pursuit, no target in view, or no fresh reading of its
    nameplate. Reads the controller's pursuit state; outside the class for the size
    ratchet (ADR 229)."""
    target = _target_reader(ctrl)
    reading = None if target is None else target[0].latest(*target[1:])
    return reading.km if reading is not None else None


def pursuit_in_range(sw: dict, ctrl) -> "tuple[bool, str]":
    """ADR 243's trigger: (fire, log detail). Only in a pursuit, with its target read
    under the row's `max_range_km`; no reading is out of range, as for the gun
    (operator, 2026-11-13)."""
    limit = sw.get("max_range_km")
    try:
        km = pursuit_target_km(ctrl)
    except Exception as exc:
        log_suppressed(logger, "pursuit_target_km", exc)
        return False, ""
    if limit is None or km is None or km >= float(limit):
        return False, ""
    return True, " at %.1f km" % km


def pursuit_fires(trigger: str, sw: dict, ctrl, analyzer) -> "tuple[bool, str]":
    """The triggers a pursuit's target sets off: (fire, log detail).

    hold_until_shot (ADR 276): a target tracked and a missile left to fire at it, at any
    range, read or not. pursuit_in_range: ADR 243's."""
    if trigger != "hold_until_shot":
        return pursuit_in_range(sw, ctrl)
    try:
        if (sw.get("s_per_km") is None or tracked_nameplate(ctrl) is None
                or not analyzer.get_ammo_missiles()):
            return False, ""
        km = pursuit_target_km(ctrl)
    except Exception as exc:
        log_suppressed(logger, "hold_until_shot", exc)
        return False, ""
    return True, " at an unread range" if km is None else " at %.1f km" % km
