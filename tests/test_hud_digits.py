"""The glyph-template HUD digit reader (Future 020 item 3, ADR 225).

Synthetic crops are drawn from the shipped templates themselves, in the HUD's
layout: two rows, the number right-aligned before shorter unit letters, light
green on a dark ground. The labelled corpus in test_screenshots/telemetry/ is
untracked; its test runs where the corpus is present and skips elsewhere.
"""

import re
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from wingman import hud_digits
from wingman.hud_digit_glyphs import templates
from wingman.hud_digits import GLYPH_H, GLYPH_W, HudDigitReader, normalise, segment_rows

REPO = Path(__file__).resolve().parent.parent
GREEN = (140, 235, 140)     # BGR inside the telemetry mask
GROUND = (60, 45, 40)
DIGIT_H = 14
SPEED_TOP, ALT_TOP = 3, 31
NUMBER_END = 51             # the right edge of both numbers, as on the live HUD


def _glyph(ch: str) -> np.ndarray:
    """A digit's binary mask DIGIT_H tall, cut from its template."""
    tpl = templates()[ch] > 0.5
    cols = np.nonzero(tpl.any(axis=0))[0]
    tpl = tpl[:, cols.min():cols.max() + 1].astype(np.uint8)
    w = max(1, int(round(tpl.shape[1] * DIGIT_H / GLYPH_H)))
    return (cv2.resize(tpl * 255, (w, DIGIT_H), interpolation=cv2.INTER_AREA) > 127).astype(np.uint8)


def _draw(crop, mask, x, y):
    h, w = mask.shape
    crop[y:y + h, x:x + w][mask.astype(bool)] = GREEN


def _number(crop, text: str, top: int, *, gap: int = 1, end: int = NUMBER_END) -> int:
    """Draw text right-aligned to end; return its left edge."""
    glyphs = [_glyph(c) for c in text]
    x = end - sum(g.shape[1] for g in glyphs) - gap * (len(glyphs) - 1)
    left = x
    for g in glyphs:
        _draw(crop, g, x, top)
        x += g.shape[1] + gap
    return left


def _unit(crop, top: int, letters: int):
    """Unit letters: shorter than a digit and starting lower, after the number."""
    for i in range(letters):
        crop[top + 3:top + 13, 55 + 8 * i:55 + 8 * i + 6] = GREEN


def _crop(speed: str = "1948", altitude: str = "6034", **kw) -> np.ndarray:
    crop = np.zeros((47, 83, 3), np.uint8)
    crop[:] = GROUND
    _number(crop, speed, SPEED_TOP, **kw)
    _unit(crop, SPEED_TOP, 3)
    _number(crop, altitude, ALT_TOP, **kw)
    _unit(crop, ALT_TOP, 1)
    return crop


@pytest.fixture(scope="module")
def reader():
    r = HudDigitReader()
    assert r.ready
    return r


def test_mask_matches_the_ocr_path():
    """The reader masks the crop as the EasyOCR path does."""
    from wingman import analyzer
    assert np.array_equal(hud_digits.HSV_LOWER, analyzer._TELEMETRY_HSV_LOWER)
    assert np.array_equal(hud_digits.HSV_UPPER, analyzer._TELEMETRY_HSV_UPPER)


def test_templates_are_ten_canvases():
    t = templates()
    assert sorted(t) == list("0123456789")
    for v in t.values():
        assert v.shape == (GLYPH_H, GLYPH_W)
        assert v.min() >= 0.0 and v.max() <= 1.0


@pytest.mark.parametrize("ch", list("0123456789"))
def test_each_template_reads_as_itself(reader, ch):
    label, score = reader.classify(templates()[ch] > 0.5)
    assert label == ch
    assert score > 0.9


@pytest.mark.parametrize("speed,altitude", [
    ("1948", "6034"), ("748", "8583"), ("1110", "1811"), ("2807", "2968"), ("319", "6231"),
])
def test_reads_both_rows(reader, speed, altitude):
    assert reader.read(_crop(speed, altitude)) == (int(speed), int(altitude))


def test_unit_letters_are_not_digits():
    """The unit's letters, though tall, are not in the digit band."""
    glyphs, _neg = segment_rows(_crop("748", "8583"))["speed"]
    assert len(glyphs) == 3


def test_narrow_ones_do_not_cut_a_zero(reader):
    """Corpus frames E and O: a row of 1s once set the digit width and cut the 0."""
    assert reader.read(_crop("1110", "1011")) == (1110, 1011)


def test_touching_digits_are_cut_by_their_templates(reader):
    """Live frames: 48 and 71 drawn as one blob, the 7 and 1 narrower than two digits."""
    crop = _crop("1948", "1719", gap=0)
    assert reader.read(crop) == (1948, 1719)


def test_minus_in_the_altitude_row(reader):
    crop = _crop("1035", "206")
    left = NUMBER_END - sum(_glyph(c).shape[1] for c in "206") - 2
    mid = ALT_TOP + DIGIT_H // 2
    crop[mid - 1:mid + 1, left - 8:left - 2] = GREEN
    assert reader.read(crop) == (1035, -206)


def test_a_stroke_below_mid_height_is_not_a_minus(reader):
    """Live frame 211134: terrain at three quarters of the digit height read -3456."""
    crop = _crop("1035", "3456")
    left = NUMBER_END - sum(_glyph(c).shape[1] for c in "3456") - 3
    low = ALT_TOP + int(0.8 * DIGIT_H)
    crop[low:low + 2, left - 8:left - 2] = GREEN
    assert reader.read(crop) == (1035, 3456)


def test_speed_is_never_negative(reader):
    crop = _crop("948", "6034")
    left = NUMBER_END - sum(_glyph(c).shape[1] for c in "948") - 2
    mid = SPEED_TOP + DIGIT_H // 2
    crop[mid - 1:mid + 1, left - 8:left - 2] = GREEN
    assert reader.read(crop)[0] == 948


def test_something_touching_the_last_digit_reads_none(reader):
    """Live frame 192204: the 90 of 290 was fused to terrain and the row read 2."""
    crop = _crop("1948", "6034")
    crop[0:23, NUMBER_END:NUMBER_END + 3] = GREEN
    spd, alt = reader.read(crop)
    assert spd is None
    assert alt == 6034


def test_junk_left_of_the_number_is_dropped(reader):
    """Live frame 112957: a band-height blob well left of the number."""
    crop = _crop("379", "6161")
    crop[SPEED_TOP:SPEED_TOP + DIGIT_H, 2:7] = GREEN
    assert reader.read(crop) == (379, 6161)


def test_a_digit_fused_to_a_pixel_or_two_above_is_cut_to_the_band(reader):
    """Live crop 224009 read 18 for 1821 (Anomaly 022): green fused 2 px above
    the 2 made a blob 2 px taller than the band. That was too tall to take whole
    and, while only blobs over 2 px taller were cut, too short to cut."""
    crop = _crop("1160", "1821")
    left = NUMBER_END - sum(_glyph(c).shape[1] for c in "1821") - 3
    x2 = left + _glyph("1").shape[1] + 1 + _glyph("8").shape[1] + 1
    cols = np.flatnonzero(_glyph("2")[0])
    crop[ALT_TOP - 2:ALT_TOP, x2 + cols[0]:x2 + cols[-1] + 1] = GREEN
    assert reader.read(crop) == (1160, 1821)


def test_a_stray_row_above_a_digit_is_not_part_of_it(reader):
    """Live crop 224622 read 640 for 540 (Anomaly 022): a row of green fused one
    pixel above the 5 changed its shape. Rows above the band's top are dropped."""
    crop = _crop("540", "7331")
    left = NUMBER_END - sum(_glyph(c).shape[1] for c in "540") - 2
    cols = np.flatnonzero(_glyph("5")[0])
    crop[SPEED_TOP - 1, left + cols[0] - 3:left + cols[-1] + 1] = GREEN
    assert reader.read(crop) == (540, 7331)


# Live crops the reader misread on 2026-12-10 (Anomaly 022), as (speed,
# altitude) read by eye. Each digit was fused to a pixel or two above the band
# (cut short: 18 for 1821) or to a stray row on its top (640 for 540).
_LIVE = {
    "223622": (1006, 1755), "223738": (650, 1715), "224009": (1160, 1821),
    "224308": (1170, 2111), "224450": (1310, 1192), "224622": (540, 7331),
    "225641": (1082, 764), "225958": (1536, 2512), "230341": (1297, 1856),
    "230404": (1343, 1291),
}
# Rows the reader leaves unread, as D3 allows: green terrain behind the number.
_LIVE_UNREAD = {("224450", "speed"), ("230404", "speed")}


@pytest.mark.parametrize("stamp", sorted(_LIVE))
def test_live_crops_read_their_value(reader, stamp):
    crop = cv2.imread(str(REPO / "tests" / "fixtures" / f"hud_digits_20261210_{stamp}.png"))
    assert crop is not None
    for row, got, truth in zip(("speed", "altitude"), reader.read(crop), _LIVE[stamp], strict=True):
        assert got == (None if (stamp, row) in _LIVE_UNREAD else truth), row


def test_a_blank_crop_reads_nothing(reader):
    crop = np.zeros((47, 83, 3), np.uint8)
    assert reader.read(crop) == (None, None)
    assert reader.read(np.zeros((0, 0, 3), np.uint8)) == (None, None)
    assert reader.read(None) == (None, None)


def test_a_poor_match_reads_none():
    """A row whose worst digit scores under min_score is not read."""
    strict = HudDigitReader(min_score=1.01)
    assert strict.read(_crop()) == (None, None)


def test_normalise_centres_on_the_canvas():
    g = normalise(np.ones((DIGIT_H, 4), np.uint8))
    assert g.shape == (GLYPH_H, GLYPH_W)
    cols = np.nonzero(g.any(axis=0))[0]
    assert cols.min() > 0 and cols.max() < GLYPH_W - 1


_CORPUS = REPO / "test_screenshots" / "telemetry"
_NAME = re.compile(r"spd(\d+|na)_alt(\d+|na)")
# Research 010's hard frames: C's 4 is fused to terrain and D is drawn in the
# thin outline. The reader must not misread them; it may leave them unread.
_UNREAD_ALLOWED = {("telemetryC", "altitude"), ("telemetryD", "speed"), ("telemetryD", "altitude")}


@pytest.mark.skipif(not any(_CORPUS.glob("telemetry*.png")),
                    reason="the labelled telemetry corpus is untracked")
def test_corpus_reads_exact_or_nothing(reader):
    """Every labelled row reads its value, or None on a known-hard row; never a wrong value."""
    cfg = yaml.safe_load((REPO / "wingman" / "config.yaml").read_text(encoding="utf-8"))
    (x1, y1), (x2, y2) = cfg["crops"]["ALTITUDE_SPEED"]["coords"]
    wrong, unread = [], []
    for path in sorted(_CORPUS.glob("telemetry*.png")):
        m = _NAME.search(path.name)
        frame = cv2.imread(str(path))
        if m is None or frame is None:
            continue
        h, w = frame.shape[:2]
        crop = frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]
        got = reader.read(crop)
        for row, value, truth in zip(("speed", "altitude"), got, m.groups(), strict=True):
            if truth == "na":
                continue
            if value is None:
                if (path.name.split("_")[0], row) not in _UNREAD_ALLOWED:
                    unread.append((path.name, row))
            elif abs(value) != int(truth):
                wrong.append((path.name, row, value, truth))
    assert wrong == []
    assert unread == []


# --- the shadow (ADR 225) -------------------------------------------------

@pytest.mark.parametrize("glyph,ocr,outcome", [
    (1948, 1948, "agree"), (-206, 206, "agree"), (2988, 2980, "differ"),
    (None, 290, "ocr_only"), (2968, None, "glyph_only"), (None, None, "neither"),
])
def test_shadow_outcomes(glyph, ocr, outcome):
    assert hud_digits.GlyphShadow.outcome(glyph, ocr) == outcome


def test_shadow_tallies_and_logs_a_summary_each_window(reader, caplog):
    now = [0.0]
    shadow = hud_digits.GlyphShadow(reader, log_every_s=600.0, clock=lambda: now[0])
    with caplog.at_level("INFO", logger="wingman.hud_digits"):
        assert shadow.compare(_crop("1948", "6034"), 1948, 6034) == (1948, 6034)
        now[0] = 601.0
        shadow.compare(_crop("748", "8583"), 748, 8500)
    lines = [r.getMessage() for r in caplog.records if r.levelname == "INFO"]
    assert len(lines) == 1
    assert lines[0].startswith("HUDDIGITS: 601 s: 2 passes; speed 2 agree 0 differ")
    assert "altitude 1 agree 1 differ" in lines[0]
    assert all(v == 0 for v in shadow.counts().values())     # a fresh window


class _PendingExecutor:
    """submit() hands back a Future the test resolves by hand."""

    def __init__(self):
        from concurrent.futures import Future
        self.future = Future()

    def submit(self, fn, *args):
        return self.future


def _analyzer(glyph_shadow=True):
    from wingman.analyzer import GameStateAnalyzer
    cfg = yaml.safe_load((REPO / "wingman" / "config.yaml").read_text(encoding="utf-8"))
    cfg["telemetry"]["glyph_shadow"] = glyph_shadow
    return GameStateAnalyzer(cfg)


@pytest.fixture(scope="module")
def shadow_analyzer():
    a = _analyzer()
    try:
        yield a
    finally:
        a.cleanup()


def test_the_analyzer_reads_each_ocr_crop_by_glyph_too(shadow_analyzer):
    a = shadow_analyzer
    assert a._glyph_shadow is not None
    before = a._glyph_shadow.counts()
    pool = _PendingExecutor()
    a._submit_telemetry(pool, _crop("1948", "6034"))
    pool.future.set_result((1948, 6034, 0.41))
    after = a._glyph_shadow.counts()
    assert after[("speed", "agree")] == before[("speed", "agree")] + 1
    assert after[("altitude", "agree")] == before[("altitude", "agree")] + 1
    assert a.get_telemetry().speed.value is not None     # the OCR reading landed first


def test_a_failed_ocr_pass_is_not_compared(shadow_analyzer):
    a = shadow_analyzer
    before = a._glyph_shadow.counts()
    pool = _PendingExecutor()
    a._submit_telemetry(pool, _crop())
    pool.future.set_exception(RuntimeError("easyocr"))
    assert a._glyph_shadow.counts() == before


def test_a_failing_shadow_never_reaches_the_analyzer(shadow_analyzer, monkeypatch):
    a = shadow_analyzer

    def boom(*_a):
        raise ValueError("glyph")

    monkeypatch.setattr(a._glyph_shadow, "compare", boom)
    pool = _PendingExecutor()
    a._submit_telemetry(pool, _crop())
    pool.future.set_result((1948, 6034, 0.41))     # no exception escapes
    assert a._telemetry_future is None


def test_the_shadow_is_off_when_configured_off():
    a = _analyzer(glyph_shadow=False)
    try:
        assert a._glyph_shadow is None
    finally:
        a.cleanup()


def test_a_flash_over_the_whole_crop_reads_nothing_fast(reader):
    """Live frame blind 222526: one green blob the size of the crop took 88 ms
    and is no number."""
    import time
    crop = np.zeros((47, 83, 3), np.uint8)
    crop[:] = GREEN
    t0 = time.perf_counter()
    assert reader.read(crop) == (None, None)
    assert time.perf_counter() - t0 < 0.02


def test_a_disagreement_is_handed_on_for_review(reader):
    seen = []
    shadow = hud_digits.GlyphShadow(reader, on_disagree=lambda *a: seen.append(a[1:]))
    shadow.compare(_crop("1948", "6034"), 1948, 6034)      # agree: nothing
    shadow.compare(_crop("852", "6599"), 952, 6599)        # differ
    shadow.compare(_crop("2807", "2968"), 2807, None)      # the glyphs alone
    shadow.compare(_crop("2807", "2968"), 2807, 2968)
    assert seen == [((852, 6599), (952, 6599)), ((2807, 2968), (2807, None))]


def test_the_analyzer_saves_disagreements_up_to_its_cap(shadow_analyzer, tmp_path, monkeypatch):
    from wingman import capture_budget
    a = shadow_analyzer
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(capture_budget, "admit", lambda *_a, **_k: True)
    monkeypatch.setattr(a, "_GLYPH_SAVES_PER_SESSION", 2)
    monkeypatch.setattr(a, "_glyph_saves", 0)
    for _ in range(3):
        a._save_glyph_disagreement(_crop("852", "6599"), (852, 6599), (952, 6599))
    saved = sorted(p.name for p in (tmp_path / "test_screenshots" / "hud_digits").iterdir())
    assert len(saved) <= 2 and saved
    assert saved[0].endswith("_glyph852_6599_ocr952_6599.png")
