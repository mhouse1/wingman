"""The HUD's numbers read by glyph templates, not EasyOCR (Future 020 item 3, ADR 225).

The speed and altitude beside the crosshair are one fixed font: light green with
a dark outline, right-aligned before their unit (KPH and m), the same over
cloud, sky and terrain. EasyOCR reads the crop in 0.64 s at p50 on the CPU, so a
new altitude reaches the flight code every 1.5 s (p90 3.0 s). A reader that
costs a millisecond can read every frame the pursuit already grabs.

How a crop is read (`HudDigitReader.read`):

1. The corpus-tuned green mask the OCR path uses (`analyzer._TELEMETRY_HSV_*`).
2. Connected components, split into the speed row (top half) and the altitude
   row (bottom half) by their vertical centre.
3. In each row, the digit band is the leftmost group of glyphs that share a top
   and a height. The unit's letters are shorter and start lower, so they fall
   outside it. A blob taller than the band that crosses it, by even a pixel,
   is cut to the band's rows: a digit merged with terrain above or below. A
   glyph's stray rows above the band's top are dropped (Anomaly 022).
4. The number is the largest run of band glyphs with no gap of half a digit's
   height; the junk of a merged blob beside it falls away. If anything touches
   the run's last digit the number may go on under it, and the row is not read.
5. A glyph wider than 1.1 digits may be touching digits. The reader tries every way
   to cut it into digit-wide pieces and keeps the one whose worst piece matches
   best; `segment_rows`, which builds the templates, cuts at the emptiest
   column instead.
6. Each digit is scaled to the template height, centred on the template canvas,
   and named by the best normalised correlation against `hud_digit_glyphs`.
7. In the altitude row, a flat, wide blob just left of the first digit at its
   mid-height is a minus sign. The HUD's altitude is the map mesh's signed
   height (Design 020) and EasyOCR drops the sign.

A row whose worst digit scores under `min_score`, or that has no digits, reads
None. numpy and OpenCV only; no state, so any thread may call it.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - OpenCV ships with every lane
    cv2 = None

logger = logging.getLogger(__name__)

# The OCR path's mask, repeated so this module does not import the analyzer
# (which loads EasyOCR). tests/test_hud_digits.py holds the two equal.
HSV_LOWER = np.array([30, 40, 80], dtype=np.uint8)
HSV_UPPER = np.array([90, 255, 255], dtype=np.uint8)

GLYPH_W, GLYPH_H = 12, 16       # the template canvas

_MIN_GLYPH_H = 8        # px: shorter components are strokes, minus signs or noise
_DIGIT_W_PER_H = 0.7    # a digit other than 1 is about 0.7 of its height wide
_SPLIT_W = 1.45         # segment_rows: a blob wider than this many digits is cut
_RESPLIT_W = 1.1        # the reader: a glyph wider than this many digits may be two
_HEIGHT_MATCH = 0.9     # a digit is at least this share of the band's height
_GAP_ENDS_RUN = 0.5     # a gap this many digit heights wide ends the number
_MINUS_CENTRE = 0.15    # a minus's centre is within this share of the height of the digits'
_PIECE_W = (0.25, 1.05)  # a cut piece's width, in digit heights
# A cut piece must be the width its label is, in digit heights: a slice of a
# stroke is as narrow as a 1 but not as wide as a 0 (blind frame 162157 read
# 151111111 for 1514 before this).
_ONE_W = (0.28, 0.55)
_DIGIT_W = (0.5, 1.0)
_MAX_BAND_SHARE = 0.45  # a digit band is at most this share of the crop's height
_SPANS_ROWS = 0.6       # a blob taller than this share of the crop crosses both rows
_CLEAR_AFTER = 2        # px: the columns after the number's last digit must be empty
_MAX_SPLIT_DIGITS = 4.5  # a glyph wider than this many digits is not cut (a unit or line fused on)


def _components(mask):
    n, labels, stats, _cent = cv2.connectedComponentsWithStats(mask, connectivity=8)
    return labels, [(i, *map(int, stats[i])) for i in range(1, n) if stats[i][4] >= 4]


def normalise(glyph_mask) -> "np.ndarray":
    """A glyph's binary mask on the template canvas: scaled to GLYPH_H rows,
    width scaled the same (a narrow 1 stays narrow), centred. float32 in 0..1."""
    h, w = glyph_mask.shape[:2]
    canvas = np.zeros((GLYPH_H, GLYPH_W), np.float32)
    if h == 0 or w == 0:
        return canvas
    scale = GLYPH_H / float(h)
    nw = max(1, min(GLYPH_W, int(round(w * scale))))
    resized = cv2.resize(glyph_mask.astype(np.float32), (nw, GLYPH_H),
                         interpolation=cv2.INTER_AREA)
    x0 = (GLYPH_W - nw) // 2
    canvas[:, x0:x0 + nw] = resized / max(1.0, float(resized.max()))
    return canvas


def _unit(v) -> "np.ndarray":
    """v flattened, mean removed, scaled to length 1 (zeros stay zeros)."""
    v = np.asarray(v, np.float32).ravel()
    v = v - v.mean()
    n = float(np.sqrt((v * v).sum()))
    return v / n if n > 0 else v


def _trim(piece) -> "np.ndarray":
    """The piece cut to the box around its set pixels (an empty piece unchanged)."""
    ys, xs = np.nonzero(piece)
    if ys.size == 0:
        return piece
    return piece[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _cuts(piece, k) -> "list[tuple[int, int]]":
    """k column spans that cut a blob of touching digits: each cut at the
    emptiest column within a third of a digit of the even cut."""
    w = piece.shape[1]
    if k <= 1:
        return [(0, w)]
    cols = piece.sum(axis=0)
    step = w / float(k)
    reach = max(1, int(step / 3))
    edges = [0]
    for j in range(1, k):
        even = int(round(j * step))
        lo, hi = max(edges[-1] + 1, even - reach), min(w - 1, even + reach)
        if lo > hi:
            edges.append(even)
            continue
        edges.append(min(range(lo, hi + 1), key=lambda c: (cols[c], abs(c - even))))
    edges.append(w)
    return [(edges[i], edges[i + 1]) for i in range(k)]


def _digit_band(row) -> "tuple[int, int] | None":
    """(top, height) of the row's digits, or None.

    The number sits left of its unit and its digits share a top and a height;
    the unit's letters are shorter and start lower. So the band is the leftmost
    glyph that shares its top and height with another glyph (any glyph, for a
    one-digit row), and the band is that group's median top and height. A blob
    merged with the background is usually alone in its size, so it does not
    set the band (corpus frame C); a number fused into one wide blob does."""
    cands = [c for c in row if c[4] >= _MIN_GLYPH_H]
    if not cands:
        return None
    groups = []
    for c in cands:
        group = [d for d in cands if abs(d[2] - c[2]) <= 1 and abs(d[4] - c[4]) <= 1]
        groups.append((c, group))
    shared = [(c, g) for c, g in groups if len(g) >= 2]
    _seed, group = min(shared or groups, key=lambda cg: cg[0][1])
    tops = sorted(d[2] for d in group)
    heights = sorted(d[4] for d in group)
    top, height = tops[len(tops) // 2], heights[len(heights) // 2]
    # The unit's capitals sit on the digits' baseline. A wide glyph on that
    # baseline, taller than the group, is the whole number fused into one blob
    # and the group was the unit's letters.
    fused = [c for c in cands
             if abs(c[2] + c[4] - (top + height)) <= 1 and height + 1 < c[4] <= 1.6 * height
             and c[3] > 1.2 * c[4]]
    if fused:
        tallest = max(fused, key=lambda c: c[4])
        return tallest[2], tallest[4]
    return top, height


def _band_pieces(labels, row, top, digit_h):
    """(x, mask) of every glyph in the band, left to right.

    A glyph at the band's top and height is taken without any row above the
    band's top: a stray row fused there made a 5 a 6 (live crop 224622 read 640
    for 540, Anomaly 022). A component taller than the band that crosses it, by
    even a pixel, is cut to the band's rows and split into the components it
    leaves there: a digit merged with terrain above or below. Only blobs over
    2 px taller were cut before, and 1821 read 18 (live crop 224009)."""
    pieces = []
    for (i, x, y, w, h, _a) in row:
        if abs(y - top) <= 1 and _HEIGHT_MATCH * digit_h <= h <= digit_h + 2:
            glyph = (labels[max(y, top):y + h, x:x + w] == i).astype(np.uint8)
            cols = np.flatnonzero(glyph.any(axis=0))
            if cols.size:
                pieces.append((x + int(cols[0]), _trim(glyph)))
            continue
        if h > digit_h and y <= top + 1 and y + h >= top + digit_h - 1:
            band = (labels[top:top + digit_h, x:x + w] == i).astype(np.uint8)
            sub_labels, sub = _components(band)
            for (j, sx, sy, sw, sh, _sa) in sub:
                if sh >= _HEIGHT_MATCH * digit_h - 1:
                    pieces.append((x + sx, (sub_labels[sy:sy + sh, sx:sx + sw] == j).astype(np.uint8)))
    pieces.sort(key=lambda p: p[0])
    return pieces


def _number_run(pieces, digit_h):
    """The largest run of pieces with no gap wider than half a digit's height
    (on a tie, the rightmost: the number ends at its unit)."""
    runs = [[pieces[0]]]
    for p in pieces[1:]:
        px, pm = runs[-1][-1]
        if p[0] - (px + pm.shape[1]) > _GAP_ENDS_RUN * digit_h:
            runs.append([])
        runs[-1].append(p)
    return max(reversed(runs), key=lambda r: sum(m.shape[1] for _x, m in r))


def _minus_before(row, first_x, top, digit_h) -> bool:
    """A flat, wide blob just left of the number, at its mid-height."""
    centre_band = top + digit_h / 2.0
    for (_i, x, y, w, h, _a) in row:
        if x + w > first_x:
            break
        if (h <= 0.35 * digit_h and w >= 1.5 * h
                and first_x - (x + w) <= 0.5 * digit_h
                and abs(y + h / 2.0 - centre_band) <= _MINUS_CENTRE * digit_h):
            return True
    return False


def number_pieces(crop) -> "dict[str, tuple[list, int, bool]]":
    """{'speed': (band glyph masks of the number, digit height, minus seen), ...}.

    A mask may hold touching digits; `segment_rows` and the reader cut them."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, HSV_LOWER, HSV_UPPER)
    labels, comps = _components(mask)
    mid = crop.shape[0] / 2.0
    rows = {"speed": [], "altitude": []}
    for comp in comps:
        _i, _x, y, _w, h, _a = comp
        if h > _SPANS_ROWS * crop.shape[0]:
            # Terrain fused to both numbers: each row cuts it to its band.
            rows["speed"].append(comp)
            rows["altitude"].append(comp)
            continue
        rows["speed" if y + h / 2.0 < mid else "altitude"].append(comp)
    out = {}
    for name, row in rows.items():
        row.sort(key=lambda c: c[1])
        band = _digit_band(row)
        if band and band[1] > _MAX_BAND_SHARE * crop.shape[0]:
            band = None     # taller than its half of the crop: a flash, not digits
        pieces = _band_pieces(labels, row, *band) if band else []
        if not pieces:
            out[name] = ([], 0, False)
            continue
        top, digit_h = band
        run = _number_run(pieces, digit_h)
        end = run[-1][0] + run[-1][1].shape[1]
        if mask[top:top + digit_h, end:end + _CLEAR_AFTER].any():
            # Something touches the last digit: the number may go on under it
            # (blind frame 192204 read 2 for 290), so the row is not read.
            out[name] = ([], digit_h, False)
            continue
        negative = name == "altitude" and _minus_before(row, run[0][0], top, digit_h)
        out[name] = ([m for _x, m in run], digit_h, negative)
    return out


def segment_rows(crop) -> "dict[str, tuple[list, bool]]":
    """{'speed': (digit masks left to right, minus seen), 'altitude': (...)}.

    For the template builder, which labels these glyphs from known values: a
    blob wider than 1.45 digits is cut at the emptiest column near each even
    cut (the reader cuts by its templates instead)."""
    out = {}
    for name, (pieces, digit_h, negative) in number_pieces(crop).items():
        digit_w = _DIGIT_W_PER_H * digit_h
        glyphs = []
        for piece in pieces:
            w = piece.shape[1]
            # The width is set by the height, not by the row's glyphs, so a row
            # of narrow 1s does not cut its 0 in two (corpus frames E and O).
            k = max(2, int(round(w / digit_w))) if w > _SPLIT_W * digit_w else 1
            glyphs.extend(_trim(piece[:, a:b]) for a, b in _cuts(piece, k))
        out[name] = (glyphs, negative)
    return out


class RowRead:
    """One row's reading: the value, its digits and their match scores."""

    __slots__ = ("value", "digits", "scores", "negative")

    def __init__(self, value, digits, scores, negative):
        self.value = value
        self.digits = digits
        self.scores = scores
        self.negative = negative

    @property
    def min_score(self) -> float:
        return min(self.scores) if self.scores else 0.0


class HudDigitReader:
    """Reads the ALTITUDE_SPEED crop by templates. `templates` maps '0'..'9' to
    GLYPH_H x GLYPH_W arrays (see `hud_digit_glyphs.templates()`)."""

    def __init__(self, templates: "dict[str, np.ndarray] | None" = None, *,
                 min_score: float = 0.6):
        if templates is None:
            from .hud_digit_glyphs import templates as _load
            templates = _load()
        items = sorted(templates.items())
        self._labels = [k for k, _v in items]
        self._matrix = np.stack([_unit(v) for _k, v in items]) if items else np.zeros((0, 0))
        self.min_score = float(min_score)

    @property
    def ready(self) -> bool:
        return cv2 is not None and len(self._labels) == 10

    def classify(self, glyph_mask) -> "tuple[str, float]":
        """The best template's label and its normalised correlation."""
        scores = self._matrix @ _unit(normalise(glyph_mask))
        best = int(np.argmax(scores))
        return self._labels[best], float(scores[best])

    def _classify_cut(self, glyph, digit_h) -> "tuple[str, float]":
        """classify, scoring 0 a cut piece of the wrong size for its label:
        shorter than the band (a fragment of a stroke), or too narrow or too
        wide for the digit it looks like."""
        h, w = glyph.shape[:2]
        if (h < _HEIGHT_MATCH * digit_h - 1
                or not _ONE_W[0] * digit_h <= w <= _DIGIT_W[1] * digit_h):
            return "?", 0.0         # no digit is this size: skip the match
        label, score = self.classify(glyph)
        lo, hi = _ONE_W if label == "1" else _DIGIT_W
        if not lo * digit_h <= w <= hi * digit_h:
            return label, 0.0
        return label, score

    def _split(self, piece, digit_h) -> "list[tuple[str, float]]":
        """The cut of piece into digit-wide glyphs whose worst match is best
        (on a tie, the fewest glyphs). One glyph is one of the cuts."""
        w = piece.shape[1]
        if w > _MAX_SPLIT_DIGITS * _DIGIT_W_PER_H * digit_h:
            return [("?", 0.0)]     # a unit or a HUD line fused to the digits
        lo = max(2, int(_PIECE_W[0] * digit_h))
        hi = max(lo, int(round(_PIECE_W[1] * digit_h)))
        # best[j]: (worst score, -glyphs, labels) over cuts of columns [0, j).
        best = [None] * (w + 1)
        best[0] = (1.0, 0, [])
        filled = np.flatnonzero(piece.any(axis=0))
        memo = {}       # by the cut's set columns: cuts that trim alike match alike
        for j in range(1, w + 1):
            for i in range(max(0, j - hi), j - lo + 1):
                if best[i] is None:
                    continue
                inside = filled[(filled >= i) & (filled < j)]
                key = (int(inside[0]), int(inside[-1])) if inside.size else (i, i)
                if key not in memo:
                    memo[key] = (self._classify_cut(_trim(piece[:, key[0]:key[1] + 1]), digit_h)
                                 if inside.size else ("?", 0.0))
                label, s = memo[key]
                worst, neg_n, labels = best[i]
                cand = (min(worst, s), neg_n - 1, labels + [(label, s)])
                if best[j] is None or cand[:2] > best[j][:2]:
                    best[j] = cand
        if best[w] is None:
            return [self.classify(piece)]
        return best[w][2]

    def read_rows(self, crop) -> "dict[str, RowRead | None]":
        if not self.ready or crop is None or getattr(crop, "size", 0) == 0:
            return {"speed": None, "altitude": None}
        out = {}
        for name, (pieces, digit_h, negative) in number_pieces(crop).items():
            labelled = []
            for piece in pieces:
                if piece.shape[1] > _RESPLIT_W * _DIGIT_W_PER_H * digit_h:
                    labelled.extend(self._split(piece, digit_h))
                else:
                    labelled.append(self.classify(piece))
            if not labelled:
                out[name] = None
                continue
            digits = "".join(lbl for lbl, _ in labelled)
            scores = [s for _, s in labelled]
            if min(scores) < self.min_score or not digits.isdigit():
                out[name] = None
                continue
            value = int(digits)
            out[name] = RowRead(-value if negative else value, digits, scores, negative)
        return out

    def read(self, crop) -> "tuple[int | None, int | None]":
        """(speed, altitude) from the ALTITUDE_SPEED crop; None for a row not read."""
        rows = self.read_rows(crop)
        spd, alt = rows.get("speed"), rows.get("altitude")
        return (None if spd is None else spd.value, None if alt is None else alt.value)


class GlyphShadow:
    """Reads every crop the telemetry OCR read and tallies how the two compare
    (ADR 225, shadow: nothing reads its values).

    Called from the OCR pass's done-callback, on a pool thread. Logs a DEBUG
    ``HUDDIGITS:`` line per pass and an INFO summary every `log_every_s`. The
    OCR drops the altitude's sign, so rows compare unsigned.
    """

    ROWS = ("speed", "altitude")
    OUTCOMES = ("agree", "differ", "glyph_only", "ocr_only", "neither")

    def __init__(self, reader: "HudDigitReader | None" = None, *,
                 log_every_s: float = 600.0, clock=time.monotonic, on_disagree=None):
        self._reader = reader if reader is not None else HudDigitReader()
        self._clock = clock
        # on_disagree(crop, glyph, ocr): called for a pass with a row that
        # differs, or that the glyphs read and the OCR did not, so a person can
        # say which was right (the analyzer saves the crop).
        self._on_disagree = on_disagree
        self._log_every_s = float(log_every_s)
        self._lock = threading.Lock()
        self._counts = {(r, o): 0 for r in self.ROWS for o in self.OUTCOMES}
        self._ms: "list[float]" = []
        self._minus = 0
        self._since = clock()

    @property
    def ready(self) -> bool:
        return self._reader.ready

    @staticmethod
    def outcome(glyph, ocr) -> str:
        if glyph is None and ocr is None:
            return "neither"
        if glyph is None:
            return "ocr_only"
        if ocr is None:
            return "glyph_only"
        return "agree" if abs(glyph) == abs(ocr) else "differ"

    def compare(self, crop, ocr_speed, ocr_altitude) -> "tuple[int | None, int | None]":
        """Read crop and tally it against the OCR's reading; returns the glyph reading."""
        t0 = time.perf_counter()
        spd, alt = self._reader.read(crop)
        ms = 1000.0 * (time.perf_counter() - t0)
        outcomes = (self.outcome(spd, ocr_speed), self.outcome(alt, ocr_altitude))
        logger.debug("HUDDIGITS: glyph spd=%s alt=%s ocr spd=%s alt=%s %s/%s %.2f ms",
                     spd, alt, ocr_speed, ocr_altitude, outcomes[0], outcomes[1], ms)
        summary = None
        with self._lock:
            for row, o in zip(self.ROWS, outcomes, strict=True):
                self._counts[(row, o)] += 1
            self._ms.append(ms)
            self._minus += alt is not None and alt < 0
            now = self._clock()
            if now - self._since >= self._log_every_s:
                summary = self._summary_locked(now)
        if summary:
            logger.info(*summary)
        if self._on_disagree is not None and any(o in ("differ", "glyph_only") for o in outcomes):
            self._on_disagree(crop, (spd, alt), (ocr_speed, ocr_altitude))
        return spd, alt

    def counts(self) -> "dict[tuple[str, str], int]":
        with self._lock:
            return dict(self._counts)

    def _summary_locked(self, now):
        """The INFO line's arguments, then a fresh window."""
        c = self._counts
        per_row = ", ".join(
            f"{row} {c[(row, 'agree')]} agree {c[(row, 'differ')]} differ "
            f"{c[(row, 'glyph_only')]} glyph-only {c[(row, 'ocr_only')]} ocr-only"
            for row in self.ROWS)
        ms = sorted(self._ms)
        p50 = ms[len(ms) // 2] if ms else 0.0
        p99 = ms[min(len(ms) - 1, int(0.99 * len(ms)))] if ms else 0.0
        args = ("HUDDIGITS: %.0f s: %d passes; %s; %d minus; glyph read p50 %.2f ms p99 %.2f ms (ADR 225)",
                now - self._since, len(ms), per_row, self._minus, p50, p99)
        self._counts = {k: 0 for k in self._counts}
        self._ms = []
        self._minus = 0
        self._since = now
        return args
