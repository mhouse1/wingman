"""
Pytest unit tests for GameStateAnalyzer.
Usage: uv run pytest tests/test_analyzer.py -q -rs --html=tests/test-output/report.html --self-contained-html
"""

from pathlib import Path
import time

import cv2
import numpy as np
import pytest
import yaml
import wingman.analyzer as analyzer_module

from wingman.analyzer import (
    GameStateAnalyzer,
    GameState,
    _process_incoming_region,
    _respawn_text_matches,
    _split_telemetry_rows,
)
from wingman.crop_region import get_crop
from wingman.state import GameEvent
from constants import (
    CONFIG_PATH,
    TEST_SCREENSHOT,
    TEST_SCREENSHOT_B,
    TEST_SCREENSHOT_D,
    TEST_SCREENSHOT_INCOMING,
)


def load_config(path: Path = CONFIG_PATH) -> dict:
    with path.open("r", encoding="utf-8") as file_handle:
        return yaml.safe_load(file_handle)


@pytest.fixture
def analyzer() -> GameStateAnalyzer:
    a = GameStateAnalyzer(load_config())
    a.state = GameState.GAME_BATTLE.name  # Tests use static screenshots; force GAME_BATTLE
    try:
        yield a
    finally:
        a.cleanup()


def test_event_refresh_holds_lobby_until_30_second_recheck(analyzer: GameStateAnalyzer):
    popup_crops = ["INVITED", "event_refresh", "FINAL_CONTINUE"]
    analyzer._event_refresh_recheck_after = 130.0

    assert analyzer._event_refresh_holds_lobby(GameState.GAME_LOBBY)
    assert not analyzer._event_refresh_holds_lobby(GameState.GAME_WAITING)
    assert analyzer._popup_crops_for_scan(popup_crops, now=129.9) == [
        "INVITED", "FINAL_CONTINUE"
    ]
    assert analyzer._popup_crops_for_scan(popup_crops, now=130.0) == popup_crops


@pytest.fixture
def require_easyocr():
    pytest.importorskip("easyocr", reason="EasyOCR not installed")


@pytest.fixture
def require_analyzer_easyocr(require_easyocr):
    if analyzer_module.easyocr is None:
        pytest.skip("wingman.analyzer EasyOCR backend unavailable in current environment")


def _run_respawn_ocr_detection(analyzer: GameStateAnalyzer, frame, attempts: int = 3):
    """Run bounded OCR attempts and return the first OCR-backed respawn state.

    EasyOCR on the discolored respawn fixture is occasionally nondeterministic on the
    first async pass, so tests poll via a few full cache-reset attempts instead of
    assuming a single background worker completion is sufficient.
    """
    last_state = analyzer._empty_state()
    for _ in range(attempts):
        analyzer.reset_cache()
        analyzer.analyze_frame(frame)

        if analyzer._background_ocr_thread and analyzer._background_ocr_thread.is_alive():
            analyzer._background_ocr_thread.join(timeout=30)

        last_state = analyzer.analyze_frame(frame)
        if last_state["respawn_method"] == "ocr":
            return last_state

    return last_state


def _load_image(image_path: Path):
    if not image_path.exists():
        pytest.skip(f"{image_path} not present (untracked test corpus, ADR 100 D7)")
    frame = cv2.imread(str(image_path))
    assert frame is not None, f"Could not load image: {image_path}"
    return frame



@pytest.mark.slow   # reads with the real EasyOCR (CR-021-01)
@pytest.mark.parametrize(
    "image_path, description",
    [
        (TEST_SCREENSHOT, "normal quality"),  # P1_050 gate frame (ADR 072)
        # Respawn variants retired, no recapture — ADR 072 decision 3
        # (discolored-frame coverage is an accepted loss, CR-015-04).
    ],
)
def test_respawn_detection_positive(analyzer: GameStateAnalyzer, require_analyzer_easyocr, image_path: Path, description: str):
    frame = _load_image(image_path)

    state = _run_respawn_ocr_detection(analyzer, frame)

    assert state["is_respawning"] is True, f"Failed to detect RESPA in {description} image"
    assert state["respawn_method"] == "ocr"
    assert state["respawn_confidence"] > 0.0


@pytest.mark.slow   # reads with the real EasyOCR; without it a negative passes on nothing read (CR-021-01)
@pytest.mark.parametrize(
    "image_path",
    [
        TEST_SCREENSHOT_B,  # P1_030 battle HUD — no respawn text
        TEST_SCREENSHOT_D,  # P1_060 battle HUD — no respawn text
        # Levenshtein-distractor negative retired with the variant set —
        # ADR 072 decision 3 (accepted loss, CR-015-03). The token-level
        # rejection cases live in test_respawn_text_matches below.
    ],
)
def test_respawn_detection_negative(analyzer: GameStateAnalyzer, require_analyzer_easyocr, image_path: Path):
    frame = _load_image(image_path)
    analyzer.reset_cache()

    # First call schedules background OCR
    state = analyzer.analyze_frame(frame)

    # Wait for background OCR thread to complete
    if analyzer._background_ocr_thread and analyzer._background_ocr_thread.is_alive():
        analyzer._background_ocr_thread.join(timeout=30)

    # Re-analyze to get updated cache result
    state = analyzer.analyze_frame(frame)

    assert state["is_respawning"] is False


# ---------------------------------------------------------------------------
# _respawn_text_matches — tests for the function actually used in detection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text_clean, expected",
    [
        # --- must detect (real OCR outputs from the respawn screen) ---
        ("REPA",   True),   # EasyOCR at 0.7x scale reads this from RESPAWN.png;
                            # raising min-length to 5 would silently break detection
        ("RESPA",  True),   # Exact in-game label
        ("RESP",   True),   # 4-char read, last char dropped
        ("RESPAW", True),   # 6-char read within tolerance
        ("RESPAWN", True),  # Full word
        # --- must NOT detect (unrelated text) ---
        ("GREAT",  False),
        ("NATETHEGREAT", False),
        ("RPA",    False),  # Too short (< 4 chars)
        ("",       False),
    ],
)
def test_respawn_text_matches(text_clean: str, expected: bool):
    """Guards the actual detection logic used by _process_respawn_region.

    _is_respawn_text is dead code; this test covers _respawn_text_matches which
    is the function that runs inside the OCR worker process.
    """
    assert _respawn_text_matches(text_clean) is expected


# ---------------------------------------------------------------------------
# _game_starting state blocks respawn OCR
# ---------------------------------------------------------------------------

def test_game_starting_blocks_respawn_detection(analyzer: GameStateAnalyzer):
    """Respawn must not be reported while in GAME_STARTING state.

    Regression guard: commit 8ba01c9 added GAME_STARTING but there was no
    timeout on the loop.  If Good Luck detection fails, _game_starting stays
    True forever and all respawn OCR is silently skipped.
    """
    analyzer.state = GameState.GAME_STARTING.name
    assert analyzer.game_state == GameState.GAME_STARTING

    # Seed the OCR cache as if a respawn was previously detected
    with analyzer._ocr_cache_lock:
        analyzer._ocr_cache["result"] = (True, 1.0, "ocr")
        analyzer._ocr_cache["timestamp"] = time.time()

    frame = _load_image(TEST_SCREENSHOT)
    state = analyzer.analyze_frame(frame)

    assert state["is_respawning"] is False, (
        "Respawn should be suppressed in GAME_STARTING — "
        "if this fails, _game_starting is no longer blocking OCR"
    )


def test_game_battle_does_not_block_respawn_detection(analyzer: GameStateAnalyzer, require_analyzer_easyocr):
    """Respawn cache result must be surfaced normally in GAME_BATTLE state."""
    assert analyzer.game_state == GameState.GAME_BATTLE

    with analyzer._ocr_cache_lock:
        analyzer._ocr_cache["result"] = (True, 1.0, "ocr")
        analyzer._ocr_cache["timestamp"] = time.time()

    frame = _load_image(TEST_SCREENSHOT)
    state = analyzer.analyze_frame(frame)

    assert state["is_respawning"] is True


def test_game_end_b_blocks_background_ocr_scheduling(analyzer: GameStateAnalyzer):
    """GAME_END_B must skip OCR scheduling, including INCOMING region work."""
    analyzer.state = GameState.GAME_END_B.name
    assert analyzer.game_state == GameState.GAME_END_B

    frame = _load_image(TEST_SCREENSHOT)
    result = analyzer._detect_respawn_ocr(frame)

    assert result == (False, 0.0, None)
    assert analyzer._background_ocr_running is False
    assert analyzer._background_ocr_thread is None


@pytest.mark.parametrize(
    "image_path",
    [
        TEST_SCREENSHOT_INCOMING,
    ],
)
def test_incoming_template_detection_positive(analyzer: GameStateAnalyzer, image_path: Path):
    frame = _load_image(image_path)
    incoming_crop = get_crop(frame, *analyzer.crops["incoming"][:4])

    result = _process_incoming_region(
        incoming_crop,
        analyzer._incoming_templates,
        True,
        analyzer._incoming_template_threshold,
        analyzer._incoming_template_near_threshold_low,
        analyzer._incoming_template_near_threshold_high,
        False,
    )

    assert analyzer._incoming_templates, "Expected incoming templates to load from test_screenshots"
    assert result["template_hit"] is True
    assert result["template_score"] >= analyzer._incoming_template_threshold
    assert result["fallback_used"] is False


def test_incoming_template_detection_negative_blank(analyzer: GameStateAnalyzer):
    frame = _load_image(TEST_SCREENSHOT_INCOMING)
    incoming_crop = get_crop(frame, *analyzer.crops["incoming"][:4])
    blank_crop = np.zeros_like(incoming_crop)

    result = _process_incoming_region(
        blank_crop,
        analyzer._incoming_templates,
        True,
        analyzer._incoming_template_threshold,
        analyzer._incoming_template_near_threshold_low,
        analyzer._incoming_template_near_threshold_high,
        False,
    )

    assert result["template_hit"] is False
    assert result["fallback_used"] is False


def test_incoming_ocr_fallback_when_template_disabled(analyzer: GameStateAnalyzer, monkeypatch):
    class _StubReader:
        def readtext(self, _img, detail=0, paragraph=True, workers=0):
            return ["INCOMING"]

    monkeypatch.setattr(analyzer_module, "_get_thread_ocr_reader", lambda: _StubReader())

    frame = _load_image(TEST_SCREENSHOT_INCOMING)
    incoming_crop = get_crop(frame, *analyzer.crops["incoming"][:4])

    result = _process_incoming_region(
        incoming_crop,
        analyzer._incoming_templates,
        False,
        analyzer._incoming_template_threshold,
        analyzer._incoming_template_near_threshold_low,
        analyzer._incoming_template_near_threshold_high,
        True,
    )

    assert result["template_hit"] is False
    assert result["fallback_used"] is True
    assert result["fallback_hit"] is True


@pytest.mark.parametrize(
    "ocr_text,expected_hit",
    [
        # Clean reads from a correctly calibrated crop must trigger.
        ("INCOMING", True),
        ("WARNING", True),
        ("INCOMINGMISSILE", True),
        # Degraded reads with mangled edge characters (pre-recalibration
        # 2026-08-13 session) must NOT trigger with the strict tokens — if
        # these reappear in the log, the crop is clipping the text again:
        # recalibrate the incoming crop rather than loosening the tokens.
        ("NCOMIN", False),
        ("VCOMIN", False),
        ("MIOOMIN", False),
        # Non-warning HUD text must not trigger.
        ("LSELISI", False),
        ("HRUST", False),
        ("1.8KM", False),
    ],
)
def test_incoming_ocr_fallback_degraded_reads(
    analyzer: GameStateAnalyzer, monkeypatch, ocr_text: str, expected_hit: bool
):
    class _StubReader:
        def readtext(self, _img, detail=0, paragraph=True, workers=0):
            return [ocr_text]

    monkeypatch.setattr(analyzer_module, "_get_thread_ocr_reader", lambda: _StubReader())

    frame = _load_image(TEST_SCREENSHOT_INCOMING)
    incoming_crop = get_crop(frame, *analyzer.crops["incoming"][:4])

    result = _process_incoming_region(
        incoming_crop,
        analyzer._incoming_templates,
        False,
        analyzer._incoming_template_threshold,
        analyzer._incoming_template_near_threshold_low,
        analyzer._incoming_template_near_threshold_high,
        True,
        analyzer._incoming_fallback_tokens,
    )

    assert result["fallback_used"] is True
    assert result["fallback_hit"] is expected_hit


def test_waiting_cancel_baseline_capture_and_diff(analyzer: GameStateAnalyzer):
    if "CANCEL" not in analyzer.crops:
        pytest.skip("CANCEL crop not configured")

    h = 3600
    w = 3200
    frame_a = np.zeros((h, w, 3), dtype=np.uint8)
    frame_b = np.zeros((h, w, 3), dtype=np.uint8)

    x1, y1, x2, y2 = analyzer.crops["CANCEL"][:4]
    x1 = int(x1 * w)
    x2 = int(x2 * w)
    y1 = int(y1 * h)
    y2 = int(y2 * h)
    frame_b[y1:y2, x1:x2] = 255

    assert analyzer.capture_waiting_cancel_baseline(frame_a) is True

    diff_same = analyzer.compute_waiting_cancel_diff(frame_a)
    diff_changed = analyzer.compute_waiting_cancel_diff(frame_b)

    assert diff_same is not None
    assert diff_changed is not None
    assert diff_same <= 0.01
    assert diff_changed > diff_same


def test_waiting_cancel_diff_none_without_baseline(analyzer: GameStateAnalyzer):
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    with analyzer._waiting_cancel_baseline_lock:
        analyzer._waiting_cancel_baseline_gray = None
        analyzer._waiting_cancel_baseline_shape = None

    diff = analyzer.compute_waiting_cancel_diff(frame)
    assert diff is None


def test_unknown_starts_and_classifies_to_lobby_with_debounce(monkeypatch):
    a = GameStateAnalyzer(load_config())
    transitions = []
    a.subscribe(GameEvent.FSM_TRANSITION,
                lambda trigger, _prev, _next, _ts: transitions.append(trigger), name="test")
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    monkeypatch.setattr(a, "scan_region_for_click_to", lambda _frame: False)
    monkeypatch.setattr(a, "scan_region_for_play_button", lambda _frame: "PLAY")
    monkeypatch.setattr(a, "_scan_region_for_health_value", lambda _frame: None)

    try:
        assert a.game_state == GameState.GAME_UNKNOWN
        a.analyze_frame(frame)
        assert a.game_state == GameState.GAME_UNKNOWN
        a.analyze_frame(frame)
        assert a.game_state == GameState.GAME_LOBBY
        assert "unknown_to_lobby_detected" in transitions
    finally:
        a.cleanup()


def test_unknown_precedence_prefers_end_over_lobby_and_battle(monkeypatch):
    a = GameStateAnalyzer(load_config())
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    monkeypatch.setattr(a, "scan_region_for_click_to", lambda _frame: True)
    monkeypatch.setattr(a, "scan_region_for_play_button", lambda _frame: "PLAY")
    monkeypatch.setattr(a, "_scan_region_for_health_value", lambda _frame: 100)

    try:
        a.analyze_frame(frame)
        assert a.game_state == GameState.GAME_UNKNOWN
        a.analyze_frame(frame)
        assert a.game_state == GameState.GAME_END_B
    finally:
        a.cleanup()


def test_unknown_stays_unknown_without_classifier_hit(monkeypatch):
    a = GameStateAnalyzer(load_config())
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    monkeypatch.setattr(a, "scan_region_for_click_to", lambda _frame: False)
    monkeypatch.setattr(a, "scan_region_for_play_button", lambda _frame: None)
    monkeypatch.setattr(a, "_scan_region_for_health_value", lambda _frame: None)

    try:
        for _ in range(3):
            a.analyze_frame(frame)
            assert a.game_state == GameState.GAME_UNKNOWN
    finally:
        a.cleanup()


# --- ALTITUDE_SPEED telemetry row splitter (ADR 038) ---------------------------

def _tbox(x0, y0, x1, y1, text):
    """detail=1 OCR result: (4-point bbox, text, confidence)."""
    return ([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], text, 0.9)


def test_telemetry_split_labels_in_same_box():
    # Number and MPH/feet label share one detection box; leading digits win.
    results = [_tbox(10, 5, 120, 25, "957 MPH"), _tbox(10, 35, 140, 55, "27123 feet")]
    assert _split_telemetry_rows(results, img_height=60) == (957, 27123, 0.9, 0.9)


def test_telemetry_split_number_and_label_separate_boxes():
    results = [
        _tbox(10, 5, 60, 25, "530"), _tbox(70, 5, 120, 25, "MPH"),
        _tbox(10, 35, 90, 55, "27681"), _tbox(100, 35, 140, 55, "feet"),
    ]
    assert _split_telemetry_rows(results, img_height=60) == (530, 27681, 0.9, 0.9)


def test_telemetry_split_single_line_assigned_by_crop_half():
    # Only the speed line visible (upper half) → altitude None, and vice versa.
    assert _split_telemetry_rows([_tbox(10, 5, 120, 25, "530 MPH")], 60) == (530, None, 0.9, 0.0)
    assert _split_telemetry_rows([_tbox(10, 40, 140, 58, "27681 feet")], 60) == (None, 27681, 0.0, 0.9)


@pytest.mark.parametrize("alt_text, expected", [
    # Design 020, the operator's river skim of 2026-11-07 19:48 (raw EasyOCR text): the
    # HUD read -206, -195 and -220 m and the minus came back as '-', '+' and '"'.
    ("-206 m", -206), ("+195m", -195), ('"220m', -220),
    # Positive rows: no glyph. A garbled token is unreadable, not a shorter number
    # (2026-11-08 raw reads: '1B10 m' was 1,810 and parsed as 1; 'Y78 m' was 1,878).
    ("2905 m", 2905), ("5332m", 5332), ("27681 feet", 27681), ("- 206 m", -206),
    ("i7/933", None), ("'8487&8", None), ("1B10 m", None), ("38*6m", None), ("Y78 m", None),
    ("'270m", None), ("1g03 m", None), ("17M7 m", None), ("208Bm", None), ("12o56 -", None),
    # A bare number with no unit is a fragment (12:36:06: a lone '3' after a respawn).
    ("3", None), ("41", None), ("201m", 201), ("27681 feet", 27681),
])
def test_the_altitude_row_keeps_the_hud_minus_sign(alt_text, expected):
    results = [_tbox(10, 5, 120, 25, "1141 KPH"), _tbox(10, 35, 140, 55, alt_text)]
    speed, alt, _, _ = _split_telemetry_rows(results, img_height=60)
    assert (speed, alt) == (1141, expected)
    # Alone on the line (lower half), it is still the altitude, still signed.
    assert _split_telemetry_rows([_tbox(10, 40, 140, 58, alt_text)], 60)[1] == expected


def test_the_speed_row_is_never_signed():
    results = [_tbox(10, 5, 120, 25, "-903 KPH"), _tbox(10, 35, 140, 55, "-220m")]
    assert _split_telemetry_rows(results, img_height=60)[:2] == (903, -220)


def test_telemetry_split_ignores_boxes_without_digits_and_empty():
    assert _split_telemetry_rows([], 60) == (None, None, 0.0, 0.0)
    assert _split_telemetry_rows([_tbox(10, 5, 60, 25, "MPH")], 60) == (None, None, 0.0, 0.0)


def test_telemetry_harvest_never_blocks_and_feeds_filter(analyzer):
    """ADR 038 safety rule: the tick harvests finished telemetry OCR without
    waiting; pending futures are left in flight."""
    from concurrent.futures import Future

    pending = Future()  # never resolved — a slow OCR pass still running
    analyzer._telemetry_future = pending
    assert analyzer._harvest_telemetry_future() == 0.0
    assert analyzer._telemetry_future is pending  # left in flight, not dropped

    done = Future()
    done.set_result((600, 12000, 0.42))
    analyzer._telemetry_future = done
    assert analyzer._harvest_telemetry_future() == 0.42
    assert analyzer._telemetry_future is None

    snap = analyzer.get_telemetry()
    assert snap.speed.value == 600
    assert snap.altitude.value == 12000


class _FakePadlockController:
    def __init__(self, state):
        self._state = state

    def padlock_state(self):
        return self._state


@pytest.mark.parametrize("state,label", [(True, "ON"), (False, "OFF"), (None, "UNKNOWN")])
def test_telemetry_log_includes_padlock_state(analyzer, caplog, state, label):
    """ADR 140: the telemetry INFO line the operator watches live must show
    padlock_state() every time it prints — ON/OFF/UNKNOWN mapped from
    True/False/None, never coerced (Unknown must not read as OFF)."""
    from concurrent.futures import Future

    analyzer.set_controller(_FakePadlockController(state))
    done = Future()
    done.set_result((600, 12000, 0.42))
    analyzer._telemetry_future = done

    with caplog.at_level("INFO"):
        analyzer._harvest_telemetry_future()

    lines = [r.getMessage() for r in caplog.records]
    matches = [ln for ln in lines if "PADLOCK:" in ln]
    assert len(matches) == 1, f"expected exactly one PADLOCK line, got: {lines}"
    assert f"PADLOCK: {label} | Altitude:" in matches[0]


def test_telemetry_log_padlock_unknown_without_a_wired_controller(analyzer, caplog):
    """No set_controller() call at all (e.g. a test harness, or startup
    order not yet reached) must read UNKNOWN, not raise or default to OFF."""
    from concurrent.futures import Future

    done = Future()
    done.set_result((600, 12000, 0.42))
    analyzer._telemetry_future = done

    with caplog.at_level("INFO"):
        analyzer._harvest_telemetry_future()

    lines = [r.getMessage() for r in caplog.records]
    matches = [ln for ln in lines if "PADLOCK:" in ln]
    assert len(matches) == 1
    assert "PADLOCK: UNKNOWN | Altitude:" in matches[0]


class _PendingExecutor:
    """submit() hands back a Future the test resolves by hand."""

    def __init__(self):
        from concurrent.futures import Future
        self.future = Future()

    def submit(self, fn, *args):
        return self.future


def test_a_telemetry_reading_lands_when_its_ocr_finishes(analyzer):
    """Code Review 019 cycle 38: the reading is in the filter the moment its OCR
    finishes, not at the next background pass 1.5 s later — no harvest call."""
    import time as _time
    pool = _PendingExecutor()
    t0 = _time.time()
    analyzer._submit_telemetry(pool, object())
    assert analyzer.telemetry_in_flight_since(t0)
    assert not analyzer.telemetry_landed_since(t0)

    pool.future.set_result((600, 12000, 0.41))

    snap = analyzer.get_telemetry()
    assert snap.speed.value == 600
    assert snap.altitude.value == 12000
    assert analyzer.telemetry_landed_since(t0)
    assert not analyzer.telemetry_in_flight_since(t0)
    assert analyzer.telemetry_event.is_set()
    assert analyzer._telemetry_future is None


@pytest.mark.parametrize("reset", ["reset_health_for_respawn", "on_enter_GAME_BATTLE"])
def test_a_reset_drops_the_telemetry_reading_in_flight(analyzer, reset):
    """A reading of a frame from before a respawn or a battle entry must not seed
    the freshly reset filter, however soon its OCR finishes."""
    import time as _time
    pool = _PendingExecutor()
    t0 = _time.time()
    analyzer._submit_telemetry(pool, object())
    getattr(analyzer, reset)()

    pool.future.set_result((600, 12000, 0.41))

    snap = analyzer.get_telemetry()
    assert snap.speed.value is None
    assert snap.altitude.value is None
    assert not analyzer.telemetry_landed_since(t0)


def test_a_cancelled_telemetry_pass_is_quiet_and_frees_the_slot(analyzer, caplog):
    """cleanup() cancels the passes still queued; that is not an OCR failure."""
    pool = _PendingExecutor()
    analyzer._submit_telemetry(pool, object())
    with caplog.at_level("ERROR"):
        assert pool.future.cancel()
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert analyzer._telemetry_future is None


def test_telemetry_split_row_confidence_is_minimum_of_digit_boxes():
    # One doubtful digit box taints the whole row (conservative min), while
    # the other row keeps its own confidence. The row value stays the leading
    # digit run of the joined text.
    results = [
        _tbox(10, 5, 60, 25, "530"),
        ([[70, 5], [110, 5], [110, 25], [70, 25]], "4", 0.3),  # stray low-conf digit box
        _tbox(10, 35, 140, 55, "27123 feet"),
    ]
    speed, alt, speed_conf, alt_conf = _split_telemetry_rows(results, img_height=60)
    assert (speed, alt) == (530, 27123)
    assert speed_conf == pytest.approx(0.3)
    assert alt_conf == pytest.approx(0.9)


# ---------------------------------------------------------------------------
# ADR 075: afterburner fuel reading (FUEL_100 crop)
# ---------------------------------------------------------------------------

def test_fuel_reading_range_gate_and_staleness(analyzer: GameStateAnalyzer):
    """Readings outside 0-100 are OCR garbage and must not enter the cache;
    a stale reading must read back as None (fuel changes continuously while
    the burner is held, so old values say nothing)."""
    # Garbage (digit bleed) rejected — cache stays empty.
    analyzer._process_fuel_reading(8100)
    assert analyzer.get_afterburner_fuel_pct() is None

    # Valid value stored.
    analyzer._process_fuel_reading(87)
    assert analyzer.get_afterburner_fuel_pct() == 87

    # None (no digits) leaves the last value in place.
    analyzer._process_fuel_reading(None)
    assert analyzer.get_afterburner_fuel_pct() == 87

    # Boundary values are valid.
    analyzer._process_fuel_reading(0)
    assert analyzer.get_afterburner_fuel_pct() == 0
    analyzer._process_fuel_reading(100)
    assert analyzer.get_afterburner_fuel_pct() == 100

    # Stale: age the timestamp past the freshness window.
    analyzer._fuel_ts -= analyzer._fuel_stale_after_s + 1.0
    assert analyzer.get_afterburner_fuel_pct() is None


# ---------------------------------------------------------------------------
# ADR 080 d3 — green-digit hue mask and variant ordering
# ---------------------------------------------------------------------------

def _green_digit_frame():
    """Synthetic HUD crop: pale-green digit strokes over sky blue — the
    measured dropout background where Otsu collapses."""
    import numpy as np
    frame = np.full((30, 64, 3), (220, 180, 150), dtype=np.uint8)  # BGR sky
    frame[10:24, 20:26] = (170, 230, 180)   # pale-green strokes (BGR)
    frame[10:24, 30:36] = (170, 230, 180)
    return frame


def test_hsv_mask_isolates_green_on_sky():
    from wingman.analyzer import _hsv_green_digit_mask
    mask = _hsv_green_digit_mask(_green_digit_frame())
    # Inverted mask: digit strokes dark (0), background white (255).
    assert mask.min() == 0 and mask.max() == 255
    # Strokes cover a small fraction — the mask must not smear the background.
    dark_frac = (mask < 128).mean()
    assert 0.02 < dark_frac < 0.30


class _OrderRecordingReader:
    """Stub reader that records how many variants were tried and returns
    digits only on the requested attempt."""

    def __init__(self, digits_on_attempt=None):
        self.calls = 0
        self._digits_on = digits_on_attempt

    def readtext(self, _img, detail=0, paragraph=False, workers=0):
        self.calls += 1
        if self._digits_on is not None and self.calls == self._digits_on:
            return ["250"]
        return []


def test_green_label_tries_three_variants(monkeypatch):
    from wingman.analyzer import _process_health_region
    reader = _OrderRecordingReader(digits_on_attempt=None)
    monkeypatch.setattr(analyzer_module, "_get_thread_ocr_reader", lambda: reader)
    value, _ = _process_health_region(_green_digit_frame(), label="health")
    assert value is None
    assert reader.calls == 3, "health should try hsv, gray, binary"


def test_ammo_label_keeps_legacy_two_variants(monkeypatch):
    from wingman.analyzer import _process_health_region
    reader = _OrderRecordingReader(digits_on_attempt=None)
    monkeypatch.setattr(analyzer_module, "_get_thread_ocr_reader", lambda: reader)
    value, _ = _process_health_region(_green_digit_frame(), label="ammo_missiles")
    assert value is None
    assert reader.calls == 2, "ammo must keep the original binary+gray order"


def test_green_label_first_variant_wins_early(monkeypatch):
    from wingman.analyzer import _process_health_region
    reader = _OrderRecordingReader(digits_on_attempt=1)
    monkeypatch.setattr(analyzer_module, "_get_thread_ocr_reader", lambda: reader)
    value, _ = _process_health_region(_green_digit_frame(), label="fuel")
    assert value == 250
    assert reader.calls == 1, "hsv variant read must early-return"


# HLDD 001 Phase 1 — forward sky-occlusion terrain-ahead detector.
def _hsv_fill_frame(h, s, v, height=300, width=400):
    hsv = np.full((height, width, 3), (h, s, v), dtype=np.uint8)
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


def test_detect_terrain_ahead_clear_sky_reads_high_fraction(analyzer):
    """Filled with a color inside the real production
    terrain_avoidance.sky_hsv range (measured against
    terrain_blackout_20260914_063746_stuck30s.png and
    terrain2_screenshot_20260916_024055.png, not re-guessed here) — must
    read as almost entirely sky."""
    frame = _hsv_fill_frame(105, 50, 220)
    frac = analyzer.detect_terrain_ahead(frame)
    assert frac is not None
    assert frac > 0.9, f"clear sky should read as mostly sky, got {frac}"


def test_detect_terrain_ahead_terrain_reads_low_fraction(analyzer):
    """A rock/terrain-toned frame (brown-orange hue) sits well outside the
    measured sky band and must read low — this is the absence-of-sky signal
    the whole detector is built on, not a per-terrain-color match."""
    frame = _hsv_fill_frame(15, 150, 90)
    frac = analyzer.detect_terrain_ahead(frame)
    assert frac is not None
    assert frac < 0.1, f"terrain-toned frame should read as mostly not-sky, got {frac}"


def test_detect_terrain_ahead_missing_crop_returns_none(analyzer):
    analyzer.crops = {k: v for k, v in analyzer.crops.items() if k != "TERRAIN_FORWARD"}
    frame = _hsv_fill_frame(105, 50, 220)
    assert analyzer.detect_terrain_ahead(frame) is None


def test_a_low_altitude_read_logs_its_raw_ocr_text(monkeypatch, caplog):
    """Design 020: a parsed altitude under 300 m logs the raw rows, so a missed minus glyph
    shows in the session log; a high one does not."""
    import logging as _logging
    import numpy as _np
    from wingman import analyzer as A

    class _Reader:
        def __init__(self, texts):
            self.texts = texts

        def readtext(self, img, **kw):
            return [([[0, 5], [80, 5], [80, 25], [0, 25]], self.texts[0], 0.9),
                    ([[0, 40], [80, 40], [80, 58], [0, 58]], self.texts[1], 0.9)]

    frame = _np.zeros((20, 60, 3), _np.uint8)
    for texts, logged in ((["903 KPH", "45 m"], True), (["903 KPH", "2905 m"], False)):
        monkeypatch.setattr(A, "_get_thread_ocr_reader", lambda t=texts: _Reader(t))
        caplog.clear()
        with caplog.at_level(_logging.DEBUG, logger="wingman.analyzer"):
            A._process_telemetry_region(frame)
        assert any("ALT RAW" in r.getMessage() for r in caplog.records) is logged
