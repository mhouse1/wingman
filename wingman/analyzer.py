"""Game state analyzer for detecting respawn, enemies, and other game conditions."""

import logging
import re
import cv2
import numpy as np
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import time
from pathlib import Path

HEALTH_WINDOW_SIZE  = 10   # readings kept in rolling window (~10 s at 1 Hz)
HEALTH_SPIKE_FACTOR = 1.5  # reject readings more than 50 % above the established ceiling

from transitions import Machine, MachineError

from .compass import CompassReader
from .config_schema import schema_default
from . import ocr_pool
from .full_map import FullMapReader
from .crop_region import CropCoords, get_crop, load_crops, draw_crops
from .gun_heat import GunHeatReader
from .special_weapon import SpecialWeaponReader
from .panel_read_watch import PanelReadWatch
from .reward_crate import crate_mark_seen
from .weapon_name import SelectedWeapon, WeaponNameReader, classify
from .suppressed import log_suppressed
from .telemetry import TelemetryProcessor, pitch_band_from_angle_deg
# CR-018-15: the FSM vocabulary lives in the leaf module .state, so code that
# needs only these names does not import EasyOCR through this module. Every
# name stays importable from here for existing callers.
from .state import (
    BATTLE_STATES as BATTLE_STATES,
    FSM_TRANSITIONS as _FSM_TRANSITIONS,
    NOSE_DOWN,
    NOSE_UNKNOWN,
    NOSE_UP,
    GameEvent,
    GameState,
)


# ADR 074: states where the popup quick-scan runs and dismissal actions are
# allowed. GAME_UNKNOWN is included because a modal popup there hides every
# classification marker — dismissal is the only recovery path.
# GAME_STARTING_STALLED is included because a popup (e.g. the flight-pass
# promo) can be what blocked the "Good Luck" detection in the first place —
# checking during the stall window beats waiting out the 20 s reclassify.
POPUP_DISMISS_STATES = (GameState.GAME_LOBBY, GameState.GAME_WAITING,
                        GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)

# ADR 102: states where the quick-scan re-checks whether the LOBBY is in fact
# still on screen. Separate from the popup set on purpose — this permits ONE
# lobby crop to be read, not popup dismissal. 2026-09-01: PLAY was clicked, the
# FSM went LOBBY to WAITING to STARTING on a CANCEL read, and the match never
# began; the game sat at the lobby with PLAY visible for 150 s while wingman
# pressed 'u' and probed health, until the starting timeout fired.
LOBBY_RECHECK_STATES = (GameState.GAME_STARTING,)
# Consecutive agreeing reads before the state is walked back. The quick-scan
# runs at roughly a 1 s cadence, so this is ~6 s of PLAY being continuously
# visible, still 20x faster than the 150 s timeout it replaces.
# ADR 161 (Code Review 019 cycle 29): a match that really is starting can
# show PLAY or READY for a few reads. Over 1,056 GAME_STARTING phases of
# 2026-10-15 to 10-18, 21 that went on to a battle showed it for 1 read (13)
# or 2 (8), and the 3-read rule walked back real starts whose button went dark
# on the very next read: the match then started with wingman in the lobby
# (2026-10-18 08:09:13, 09:42:39, 12:55:09). A real failed start keeps the
# button up until it is clicked, so the longer streak costs it ~3 s.
STARTING_PLAY_CONFIRM_READS = 6
# ADR 195: a battle state with no plausible speed or altitude for this long, and
# PLAY on STARTING_PLAY_CONFIRM_READS reads in a row, is the lobby. A real battle
# reads its telemetry every tick, so a PLAY misread there cannot reset the FSM
# (the ADR 102 concern this check is built around).
BATTLE_LOBBY_NO_TELEMETRY_S = 10.0
# ADR 195 backstop: all three weapon-panel crops silent (FR-012) within this
# window, with no plausible telemetry for BATTLE_HUD_LOST_NO_TELEMETRY_S, means
# the battle HUD is gone; GAME_UNKNOWN works out where the game is.
BATTLE_HUD_LOST_PANEL_WINDOW_S = 30.0
BATTLE_HUD_LOST_NO_TELEMETRY_S = 60.0
_PANEL_LABELS = ("WEAPON_NAME", "AMMO_FLARES", "AMMO_MISSILE")
# ADR 102 rev 2: the lowest health a GAME_STARTING probe may launch a mission
# on. The probe reads the HEALTH crop before the match has drawn a HUD, so on
# the lobby and on loading screens it reads digit fragments off other UI (0, 3,
# 7, 8). ADR 063's recurrence filter accepts two reads within 15 of each other,
# so 0 and 7 confirmed each other and launched a mission into the lobby
# (2026-09-25 10:54:29). A spawn starts at its aircraft's full health: of the
# 1,724 confirmations in the September logs (archive duplicates included),
# 1,718 read 160 to 312 and the other 6 read 7.
STARTING_MIN_CONFIRMED_HEALTH = 20
# ADR 189: the speed a GAME_STARTING probe may count as HUD evidence. Speed and
# altitude are drawn with health, in the same frame, on the first battle tick
# (2026-11-17 21:52:50: health 175, speed 738, altitude 940). The bounds only
# reject a digit fragment off a lobby or loading screen; a spawn flies hundreds
# of kph.
STARTING_SPEED_KPH_RANGE = (100, 4000)
# ADR 189: the altitude a probe may count. The HUD shows the mesh height, which
# is negative over low water (Design 020); the token parser already drops bare
# one- and two-digit fragments.
STARTING_ALTITUDE_M_RANGE = (-500, 15000)
# ADR 189: probes in a row that must read both speed and altitude, when health
# reads nothing, before the HUD counts as up. Health washes out against sky
# (ADR 080); the green telemetry rows are the HUD's other evidence.
STARTING_TELEMETRY_ONLY_PROBES = 2


# ADR 196 D6: a GAME_LOBBY blackout this old has its HUD crops read every
# LOBBY_HUD_INTERVAL_S; LOBBY_HUD_FRAMES reads in a row with battle-HUD evidence
# hand the FSM to GAME_STARTING. A known popup is dismissed within one popup
# pass (about 5 s), so the probe only runs once that has had its chance.
# ADR 196 D8: after "Matchmaking in progress. Unable to join." GAME_WAITING
# goes back to the lobby for this long, and the lobby holds PLAY and READY for
# JOIN_REFUSED_HOLD_S. On 2026-11-20 02:30 the solo PLAY was refused for at
# least 33 s and accepted by 44 s; a click clears the refusal it follows.
JOIN_REFUSED_WAITING_S = 15.0
JOIN_REFUSED_HOLD_S = 30.0

LOBBY_HUD_CHECK_AFTER_S = 5.0
LOBBY_HUD_INTERVAL_S = 1.0
LOBBY_HUD_FRAMES = 2


def starting_telemetry_plausible(speed: "int | None", altitude: "int | None") -> "tuple[bool, bool]":
    """(speed counts, altitude counts) as GAME_STARTING HUD evidence (ADR 189)."""
    speed_ok = (speed is not None
                and STARTING_SPEED_KPH_RANGE[0] <= speed <= STARTING_SPEED_KPH_RANGE[1])
    alt_ok = (altitude is not None
              and STARTING_ALTITUDE_M_RANGE[0] <= altitude <= STARTING_ALTITUDE_M_RANGE[1])
    return speed_ok, alt_ok


def battle_hud_evidence(health: "int | None", speed: "int | None",
                        altitude: "int | None") -> "str | None":
    """What in ONE frame shows the battle HUD, or None (ADR 189).

    Health at the spawn floor plus a speed or an altitude, or speed and altitude
    together. A lone health read never counts: the intro and loading screens put a
    '7' in the HEALTH crop for minutes on end (2026-11-18 10:02-10:05, 201 probes).
    """
    speed_ok, alt_ok = starting_telemetry_plausible(speed, altitude)
    if health is not None and health >= STARTING_MIN_CONFIRMED_HEALTH and (speed_ok or alt_ok):
        return "health+telemetry"
    if speed_ok and alt_ok:
        return "telemetry"
    return None
# If PLAY/READY remains visible after a click, retry instead of leaving the
# lobby stalled indefinitely. A successful click leaves GAME_LOBBY promptly.
LOBBY_PLAY_RETRY_S = 10.0
EVENT_REFRESH_RECHECK_S = 30.0

# ADR 208: "Click to Continue" is looked for every CLICK_TO_INTERVAL_S, and
# every CLICK_TO_FAST_INTERVAL_S once a battle's health readout has shown no
# digits for CLICK_TO_FAST_AFTER_BLANK_S: the HUD goes when the round ends.
CLICK_TO_INTERVAL_S = 5.0
CLICK_TO_FAST_INTERVAL_S = 1.0
CLICK_TO_FAST_AFTER_BLANK_S = 1.0

# ADR 209: what the click-through reads on each frame after the last "Click to
# Continue" page, in one parallel batch. Any of the lobby buttons means the
# lobby is up.
# ADR 213 adds REVEAL_ALL and TAP_HERE_TO_CONTINUE: the watcher clicks them
# instead of waiting out LOBBY_WAIT_S for the lobby scan to.
AFTER_ROUND_CROPS = ("PLAY", "READY", "UNREADY", "click_to", "FINAL_CONTINUE",
                     "REVEAL_ALL", "TAP_HERE_TO_CONTINUE")
LOBBY_BUTTONS = frozenset(("PLAY", "READY", "UNREADY"))
# ADR 209 D5: a PLAY or READY button is lit, and takes a click, when the 90th
# percentile of its crop's grey level reaches this. Measured 2026-12-06: lit
# buttons 255 in every archived lobby and in the live frames; the greyed button
# of a lobby still loading 188; the UNREADY state 172.
LOBBY_BUTTON_LIT_P90 = 230

# ADR 084: states where the FSM has lost the screen and a recovery action is
# warranted. Deliberately EXCLUDES GAME_LOBBY / GAME_WAITING — unlike the popup
# crops, these actions leave squads and close modals next to an "Exit" button,
# so they must not fire while the FSM still knows where it is.
STALL_ACTION_STATES = (GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)

# Scan order: most specific screen first. The batch stops at the first hit, so a
# generic match must never pre-empt a precise one.
# STALL_UPDATE_REQUIRED is first: nothing clears that dialog but a game update,
# so its action ends the session (ADR 093 rev 2026-12-01). STALL_UPDATE_RELOAD,
# the in-lobby reload prompt, is next: its action ends the session for a relaunch
# (ADR 093 rev 2026-12-04).
STALL_RECOVERY_CROPS = ("STALL_UPDATE_REQUIRED", "STALL_UPDATE_RELOAD",
                        "STALL_PROFILE", "STALL_INVITE_PLAYERS",
                        "STALL_SELECT_GAME_MODE", "STALL_PARTS_CRATE",
                        "STALL_CHOOSE_REWARDS", "STALL_RETRY", "STALL_EXIT_TO_DESKTOP",
                        "STALL_AIRCRAFT")

# Anomaly 004: the parts dialog is handled only once the liveness guard reports
# a stall (ADR 093 soft limit), so an operator at the desk has that long to pick
# the jet themselves (operator, 2026-11-13). These are the states it opens in.
STALL_PARTS_CROP = "STALL_PARTS_SELECT"
STALL_PARTS_STATES = (GameState.GAME_LOBBY, GameState.GAME_UNKNOWN,
                      GameState.GAME_STARTING_STALLED)

# Gated on UNREADY dwell rather than state dwell: UNREADY makes
# scan_region_for_play_button return None, which makes _classify_unknown_state
# fail forever, so this screen strands the FSM without ever looking like a popup.
STALL_UNREADY_CROP = "STALL_MULTI_PLAYER"


try:
    import easyocr
except ImportError:
    easyocr = None

logger = logging.getLogger(__name__)

_DEFAULT_INCOMING_TEMPLATE_SOURCES = (
    "test_screenshots/INCOMING.png",
)
_DEFAULT_INCOMING_TEMPLATE_SCALES = (1.0,)

# OCR fallback substrings for the INCOMING warning. Keep in sync with
# incoming_fallback_tokens in config.yaml. If detections stop while the log
# shows warning-like reads with mangled edge characters (e.g. NCOMIN), the
# crop is clipping the text — recalibrate rather than loosening these.
_DEFAULT_INCOMING_FALLBACK_TOKENS = ("MING", "ARNING")


def _binarize_template_image(image_bgr: np.ndarray) -> np.ndarray:
    """Return an Otsu-binarized template image for high-contrast matching."""
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return binary


def _resolve_template_source_paths(config_sources: "list[str] | None") -> "list[Path]":
    """Resolve template source paths relative to repository root when needed."""
    base_dir = Path(__file__).resolve().parent.parent
    sources = config_sources or list(_DEFAULT_INCOMING_TEMPLATE_SOURCES)
    resolved: "list[Path]" = []
    for entry in sources:
        p = Path(entry)
        if not p.is_absolute():
            p = (base_dir / p).resolve()
        resolved.append(p)
    return resolved


def _build_incoming_templates(
    incoming_crop: "tuple[float, float, float, float]",
    source_paths: "list[Path]",
    scales: "list[float]",
) -> "list[tuple[str, np.ndarray]]":
    """Build binary template variants from configured source screenshots."""
    templates: "list[tuple[str, np.ndarray]]" = []
    x1, y1, x2, y2 = incoming_crop
    for src in source_paths:
        frame = cv2.imread(str(src))
        if frame is None:
            logger.warning("Incoming template source unreadable: %s", src)
            continue
        crop = get_crop(frame, x1, y1, x2, y2)
        if crop.size == 0:
            logger.warning("Incoming template source crop is empty: %s", src)
            continue

        base_template_binary = _binarize_template_image(crop)
        src_stem = src.stem
        for scale in scales:
            try:
                scale_val = float(scale)
            except (TypeError, ValueError):
                continue
            if scale_val <= 0.0:
                continue
            scaled_binary = cv2.resize(base_template_binary, None, fx=scale_val, fy=scale_val, interpolation=cv2.INTER_CUBIC)
            h, w = scaled_binary.shape[:2]
            if h < 5 or w < 5:
                continue
            scale_suffix = int(round(scale_val * 100))
            templates.append((f"{src_stem}_s{scale_suffix}", scaled_binary))
    return templates


def _match_incoming_template_score(
    incoming_binary: np.ndarray,
    templates: "list[tuple[str, np.ndarray]]",
) -> "tuple[float, str | None]":
    """Return the best binary-template score and corresponding template label."""
    best_score = -1.0
    best_label: "str | None" = None
    ih, iw = incoming_binary.shape[:2]
    for label, template_binary in templates:
        th, tw = template_binary.shape[:2]
        if th > ih or tw > iw:
            continue
        response = cv2.matchTemplate(incoming_binary, template_binary, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(response)
        score = float(max_val)
        if score > best_score:
            best_score = score
            best_label = label
    return best_score, best_label


def _is_shutdown_runtime_error(exc: Exception) -> bool:
    """Return True for expected RuntimeError messages during interpreter/executor shutdown."""
    if not isinstance(exc, RuntimeError):
        return False
    msg = str(exc).lower()
    return (
        "interpreter shutdown" in msg
        or "cannot schedule new futures" in msg
        or "cannot schedule new task" in msg
        or "shutdown" in msg
    )


# ============================================================================
# OCR Worker Functions (called from thread pool — numpy arrays passed directly)
# ============================================================================

# Thread-local EasyOCR readers: each pool thread owns one reader, so calls run
# concurrently without locking while still sharing the process address space
# (no IPC serialization, and CUDA context is shared across threads on Windows).
_thread_local = threading.local()

# Serializes EasyOCR reader initialization across threads.
# EasyOCR downloads model files to a shared temp path on first run; if two threads
# initialize concurrently they race on the same temp.zip, causing FileNotFoundError.
# The lock ensures only one thread downloads at a time — subsequent threads find the
# model already on disk and initialize instantly.
_ocr_init_lock = threading.Lock()

# ADR 038 telemetry extraction: HSV bounds isolating the green HUD telemetry
# text (measured on the labeled day/night corpus), and the per-row OCR
# confidence below which the fallback preprocessing variants are consulted.
_TELEMETRY_HSV_LOWER = np.array([30, 40, 80], dtype=np.uint8)
_TELEMETRY_HSV_UPPER = np.array([90, 255, 255], dtype=np.uint8)
_TELEMETRY_ROW_CONF_MIN = 0.6

# Set from config at startup by GameStateAnalyzer.__init__.
# False (default) skips the failed GPU probe and goes straight to CPU init.
_use_gpu: bool = False


# Readers are thread-local and each holds ~300 MB of model weights, so the
# legitimate lifetime total is roughly one per LONG-LIVED thread: 13 pool
# workers plus a handful of analyzer daemons. Initialising on a transient
# thread allocates and discards a model per call — 1,138 GAME_STARTING health
# probes produced 1,213 initialisations on 2026-08-22 before that probe was
# moved onto the pool. This counter makes a recurrence self-reporting instead
# of hiding in the console at INFO.
_OCR_READER_INIT_BUDGET = 25
_ocr_reader_inits = 0


def _get_thread_ocr_reader():
    """Return the EasyOCR reader for the current thread, initializing it on first call."""
    global _ocr_reader_inits
    if not getattr(_thread_local, 'reader', None):
        with _ocr_init_lock:
            _thread_local.reader = None
            if easyocr:
                try:
                    _thread_local.reader = ocr_pool.new_reader(easyocr, gpu=_use_gpu)  # ADR 253
                    mode = "GPU" if _use_gpu else "CPU"
                    _ocr_reader_inits += 1
                    if _ocr_reader_inits > _OCR_READER_INIT_BUDGET:
                        logger.warning(
                            "OCR reader init #%d on thread '%s' — exceeds the %d expected "
                            "for long-lived threads. Something is running OCR on transient "
                            "threads; each init allocates ~300 MB (Performance 008).",
                            _ocr_reader_inits, threading.current_thread().name,
                            _OCR_READER_INIT_BUDGET)
                    logger.debug("OCR thread %d: initialized EasyOCR reader (%s)", threading.get_ident(), mode)
                except Exception as e:
                    logger.warning("OCR thread %d: EasyOCR init failed: %s", threading.get_ident(), e)
    return _thread_local.reader


def _process_respawn_region(respawn_frame):
    """Detect RESPAWN text in a pre-extracted region frame.

    Args:
        respawn_frame: numpy BGR array of the respawn grid region.

    Returns:
        tuple: (detected: bool, ocr_time: float, text_found: str or None)
    """
    reader = _get_thread_ocr_reader()
    if reader is None:
        return (False, 0.0, None)

    t_start = time.time()

    # Preprocess respawn region
    gray_respawn = cv2.cvtColor(respawn_frame, cv2.COLOR_BGR2GRAY)
    _, binary_respawn = cv2.threshold(gray_respawn, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    small_gray = cv2.resize(gray_respawn, None, fx=0.7, fy=0.7, interpolation=cv2.INTER_AREA)
    small_binary = cv2.resize(binary_respawn, None, fx=0.7, fy=0.7, interpolation=cv2.INTER_AREA)

    # Run OCR on both grayscale and thresholded images
    results = []
    for img, label in [(small_gray, 'gray'), (small_binary, 'binary')]:
        ocr_results = reader.readtext(img, detail=1, paragraph=False, workers=0)
        for (_, text, conf) in ocr_results:
            text_clean = ''.join(c for c in text.strip().upper() if c.isalpha())
            results.append((label, text_clean, conf))

    ocr_time = time.time() - t_start

    # Log all OCR results for debugging
    logger.debug(f"Respawn OCR results: {results}")

    for label, text_clean, _conf in results:
        if _respawn_text_matches(text_clean):
            logger.debug(f"Respawn detected (variant: {label}, text: {text_clean})")
            return (True, ocr_time, text_clean)

    return (False, ocr_time, None)


def _process_incoming_region(
    incoming_frame,
    incoming_templates,
    template_matching_enabled: bool,
    template_threshold: float,
    template_near_threshold_low: float,
    template_near_threshold_high: float,
    fallback_to_ocr: bool,
    fallback_tokens: "tuple[str, ...]" = _DEFAULT_INCOMING_FALLBACK_TOKENS,
):
    """
    Worker function to process incoming missile region in a thread pool thread.

    Args:
        incoming_frame: numpy array (BGR) of the incoming region — passed by reference, no copy

    Returns:
        dict with incoming template/ocr evaluation details.
    """
    t_start = time.time()

    # Template-primary detection path.
    incoming_binary = _binarize_template_image(incoming_frame)
    template_score = -1.0
    template_label = None
    template_hit = False
    near_threshold = False
    if template_matching_enabled:
        template_score, template_label = _match_incoming_template_score(incoming_binary, incoming_templates)
        template_hit = template_label is not None and template_score >= template_threshold
        near_threshold = (
            template_label is not None
            and template_near_threshold_low <= template_score <= template_near_threshold_high
        )

    result = {
        "template_score": template_score,
        "template_label": template_label,
        "template_hit": bool(template_hit),
        "near_threshold": bool(near_threshold),
        "fallback_used": False,
        "fallback_hit": False,
        "fallback_variant": None,
        "fallback_text": None,
        "fallback_raw": [],
        "processing_time": 0.0,
    }

    if template_hit or not fallback_to_ocr:
        result["processing_time"] = time.time() - t_start
        return result

    reader = _get_thread_ocr_reader()
    if reader is None:
        result["processing_time"] = time.time() - t_start
        return result

    result["fallback_used"] = True
    gray_incoming = cv2.cvtColor(incoming_frame, cv2.COLOR_BGR2GRAY)
    variants = {
        "gray_up_1p4": cv2.resize(gray_incoming, None, fx=1.4, fy=1.4, interpolation=cv2.INTER_CUBIC),
        "binary_otsu_up_1p4": cv2.resize(incoming_binary, None, fx=1.4, fy=1.4, interpolation=cv2.INTER_CUBIC),
    }

    raw_texts = []
    for variant_name, variant_img in variants.items():
        ocr_results = reader.readtext(variant_img, detail=0, paragraph=True, workers=0)
        extracted_text = " ".join(str(entry) for entry in ocr_results)
        normalized = " ".join(extracted_text.upper().split()).replace(" ", "")
        if normalized:
            raw_texts.append(f"{variant_name}={normalized!r}")
        if any(token in normalized for token in fallback_tokens):
            result["fallback_hit"] = True
            result["fallback_variant"] = variant_name
            result["fallback_text"] = normalized
            break

    result["fallback_raw"] = raw_texts
    result["processing_time"] = time.time() - t_start
    return result


# ADR 201: the fallback text that names an incoming missile. The incoming crop's
# tokens also take LOCK WARNING (`ARNING`, ADR 184 D0), which holds the flare roll
# but drops no flares (operator, 2026-11-20: "flares should not deploy on lock
# warning, it should only deploy on INCOMING detected"). OCR reads LOCK WARNING's
# N as M ("LUCKWARMING"), and INCOMING has no R, so MING after an R is not
# INCOMING's (Anomaly 029).
INCOMING_TEXT = re.compile(r"(?<!R)MING")


def is_lock_warning_only(detection_source: "str | None", text: "str | None") -> bool:
    """True when this detection is LOCK WARNING and not INCOMING (ADR 201): an OCR
    fallback read without an incoming token. A template hit is INCOMING's own."""
    if detection_source != "ocr_fallback":
        return False
    return INCOMING_TEXT.search((text or "").upper()) is None


def incoming_debounced(now: float, last_positive_ts: float, window_s: float,
                       last_was_lock_warning: bool, lock_warning: bool) -> bool:
    """Whether a detection inside the debounce window is suppressed. INCOMING
    right after a LOCK WARNING is not (ADR 201): it is the one that drops flares."""
    if now - last_positive_ts >= window_s:
        return False
    return not (last_was_lock_warning and not lock_warning)


def _process_text_region(frame, text_tokens: "list[str]"):
    """Generic OCR worker: detect any of the given text tokens in a crop region.

    Args:
        frame: numpy array (BGR) — the extracted crop region.
        text_tokens: list of uppercase substrings; returns True on the first hit.

    Returns:
        tuple: (detected: bool, ocr_time: float, text_found: str or None)
    """
    reader = _get_thread_ocr_reader()
    if reader is None:
        return (False, 0.0, None)

    t_start = time.time()
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    upscaled = cv2.resize(gray, None, fx=1.4, fy=1.4, interpolation=cv2.INTER_CUBIC)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    for img in (upscaled, binary):
        results = reader.readtext(img, detail=0, paragraph=True, workers=0)
        text = " ".join(str(r) for r in results).upper().replace(" ", "")
        if any(token in text for token in text_tokens):
            return (True, time.time() - t_start, text)

    return (False, time.time() - t_start, None)


def _lobby_crop_verdict(crop: str, text: "str | None") -> str:
    """What a lobby crop's OCR text means, as the name of the crop it stands for.

    ADR 102 rev 2. The squad lobby's one button toggles READY <-> UNREADY, and
    'UNREADY' contains 'READY', so a READY crop over the button matches both
    before the click (it reads READY) and after it (it reads UNREADY). The two
    mean opposite things to a caller that clicks: READY says "click", UNREADY
    says "this player already clicked; the squad is not ready yet". Reading
    UNREADY as READY would click a second time and un-ready the player.
    """
    if crop == "READY" and text and "UNREADY" in text:
        return "UNREADY"
    return crop


# ADR 080: crops whose digits render in the HUD's pale green (the ammo
# counters are white and stay on the legacy variant order).
_GREEN_DIGIT_LABELS = ("health", "fuel")


def _hsv_green_digit_mask(frame_bgr):
    """Isolate pale-green HUD digits by hue, inverted for OCR (ADR 080 d3).

    Luminance thresholding fails over sky: the green digits and blue sky
    share brightness, so Otsu splits mid-glyph and emits fragments. Hue
    separates them on every measured background.
    """
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (35, 30, 120), (95, 255, 255))
    upscaled = cv2.resize(mask, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    return cv2.bitwise_not(upscaled)


def _process_weapon_name_region(frame) -> str:
    """The selected weapon's name on the weapon panel (ADR 180 D1), read at twice
    the size: at 1x "AIM-9M Sidewinder" read as "AIM-9M Sidewindel" (2026-11-15).
    Empty when nothing is read.

    @relation(FR-012, scope=function)
    """
    reader = _get_thread_ocr_reader()
    if reader is None or frame is None or frame.size == 0:
        return ""
    up = cv2.resize(frame, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    return " ".join(reader.readtext(up, detail=0, paragraph=True, workers=0))


def _process_health_region(health_frame, label: str = "health") -> "tuple[int | None, float]":
    """Extract the numeric health value from the health crop via OCR.

    Upscales and thresholds the crop to maximise digit legibility, then strips
    all non-digit characters from the OCR output. Also used for the ammo
    counters (label='ammo_flares'/'ammo_missiles').

    Args:
        health_frame: numpy array (BGR) — the extracted health crop region.
        label: crop name used in the no-digits debug log.

    Returns:
        tuple: (health_value: int or None, ocr_time: float)
               health_value is None when no digits are found.

    @relation(FR-012, scope=function)
    """
    reader = _get_thread_ocr_reader()
    if reader is None:
        return (None, 0.0)

    t_start = time.time()
    gray = cv2.cvtColor(health_frame, cv2.COLOR_BGR2GRAY)
    upscaled = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    _, binary = cv2.threshold(upscaled, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    # ADR 080 d3: the HEALTH and FUEL digits are the HUD's pale green, which
    # collapses under luminance thresholding whenever the background is sky
    # (nose-up flight) — the measured source of the confirmed-read dropouts.
    # For those labels a hue mask goes FIRST (9/9 dropout frames read exactly
    # right vs 1/9 via Otsu, 2026-08-18), gray second, and the fragment-prone
    # Otsu binary last (its partial reads — '50' from 250 — otherwise win the
    # early return and feed the confirm window garbage). The ammo counters
    # are white digits (the mask sees nothing there) and keep the original
    # variant order untouched.
    if label in _GREEN_DIGIT_LABELS:
        variants = (_hsv_green_digit_mask(health_frame), upscaled, binary)
    else:
        variants = (binary, upscaled)

    raw_reads = []
    for img in variants:
        results = reader.readtext(img, detail=0, paragraph=False, workers=0)
        raw_reads.extend(str(r) for r in results)
        digits = "".join(c for r in results for c in str(r) if c.isdigit())
        if digits:
            return (int(digits), time.time() - t_start)

    # No digits in either variant — log what OCR actually saw so a dead or
    # misaligned crop is diagnosable from the session log (2026-08-13: the
    # AMMO_MISSILE crop produced 2 readings in an hour with no trace of why).
    logger.debug("Analyzer: %s OCR found no digits — raw: %r", label, raw_reads)
    return (None, time.time() - t_start)


# Design 020: how EasyOCR renders the altitude's minus sign. The HUD shows the map
# mesh's height, signed (-206 m over Crimson Canyon's water); the same glyph came
# back as '-', '+' and '"' on three frames of 2026-11-07. On 124 positive altitude
# rows only 'i' and "'" ever led the digits, both on junk reads, so neither counts.
_ALT_MINUS_GLYPHS = frozenset('-+"−–—')


def _row_value(boxes, signed: bool = False) -> "tuple[int | None, float]":
    """Parse the leading number from one row of x-ordered OCR boxes.

    Boxes are joined left-to-right into a single string, and the first contiguous
    digit run is taken as the value. Because the numbers are left-aligned and the
    'MPH'/'feet' labels follow them, this yields the number while ignoring the
    trailing label — even when the label lands in the same detection box (e.g.
    '27681 feet' → 27681). Returns (value, confidence); confidence is the
    minimum OCR confidence across the row's digit boxes (conservative — one
    doubtful box taints the row), 0.0 when the row has no digits.

    With `signed` (the altitude row), a minus glyph just before the digits makes
    the value negative (see _ALT_MINUS_GLYPHS).
    """
    boxes_sorted = sorted(boxes, key=lambda b: b[1])
    text = " ".join(str(t) for _, _, t, _ in boxes_sorted)
    match = re.search(r"\d+", text)
    if not match:
        return (None, 0.0)
    conf = min(c for _, _, _, c in boxes_sorted)
    if signed:
        return (_altitude_token_value(text), float(conf))
    return (int(match.group()), float(conf))


def _altitude_token_value(text: str) -> "int | None":
    """The altitude row's number, or None when its token is garbled.

    The token is the first whitespace-separated word holding a digit. It may carry
    a minus glyph in front (also as a separate word just before it) and an `m`
    label behind; anything else in it means a garbled read, not a shorter number.
    Of 43 raw reads under 300 m on 2026-11-08, most were high altitudes with a digit
    turned into a letter: '1B10 m' (1,810) parsed as 1, '38*6m' as 38, 'Y78 m'
    (1,878) as 78. A false low altitude can start the pull-out and time-to-ground
    climbs, so such a read is dropped, and the row's fallback passes get their turn.
    """
    words = text.split()
    for i, word in enumerate(words):
        if not any(ch.isdigit() for ch in word):
            continue
        negative = False
        if word[0] in _ALT_MINUS_GLYPHS:
            negative, word = True, word[1:]
        elif i > 0 and words[i - 1] and words[i - 1][-1] in _ALT_MINUS_GLYPHS:
            negative = True
        if word[-1:] in ("m", "M"):
            word = word[:-1]
            labelled = True
        else:
            # A bare number of one or two digits is a fragment: after a respawn on
            # 2026-11-08 12:36:06 a lone '3' seeded the altitude at 3 m (the spawn was at
            # about 900 m). The low bare reads seen live were all 1 or 2 digits ('3', '6',
            # '7', '8', '0', '30', '41'). OCR often drops the unit off a good read, and the
            # row splitter keeps only boxes with digits, so a longer bare number stands.
            nxt = words[i + 1].lower().rstrip(".,") if i + 1 < len(words) else ""
            labelled = len(word) >= 3 or nxt in ("m", "feet", "ft")
        if not word.isdigit() or not labelled:
            return None
        return -int(word) if negative else int(word)
    return None


def _split_telemetry_rows(ocr_results, img_height) -> "tuple[int | None, int | None, float, float]":
    """Split detail=1 OCR boxes from the ALTITUDE_SPEED crop into speed/altitude rows.

    The crop holds two left-aligned numeric lines — speed (MPH) on top, altitude
    (feet) below. Boxes are grouped into an upper (speed) and lower (altitude) row
    by bounding-box vertical centre, then each row's leading number is parsed. When
    only one line is visible (small vertical spread), it is assigned by the half of
    the crop it occupies. Returns (speed, altitude, speed_conf, alt_conf); values
    are None (conf 0.0) when that row produced no digits. See ADR 038.
    """
    boxes = []
    for bbox, text, conf in ocr_results:
        if not any(c.isdigit() for c in str(text)):
            continue
        ys = [pt[1] for pt in bbox]
        xs = [pt[0] for pt in bbox]
        boxes.append((sum(ys) / len(ys), min(xs), str(text), conf))
    if not boxes:
        return (None, None, 0.0, 0.0)

    y_centers = [b[0] for b in boxes]
    spread = max(y_centers) - min(y_centers)

    # Single visible line: assign by which half of the crop it sits in.
    if spread < img_height * 0.25:
        line_y = sum(y_centers) / len(y_centers)
        if line_y < img_height / 2.0:
            value, conf = _row_value(boxes)
            return (value, None, conf, 0.0)
        value, conf = _row_value(boxes, signed=True)
        return (None, value, 0.0, conf)

    mid_row = (max(y_centers) + min(y_centers)) / 2.0
    speed_boxes = [b for b in boxes if b[0] <= mid_row]
    alt_boxes = [b for b in boxes if b[0] > mid_row]
    speed, speed_conf = _row_value(speed_boxes) if speed_boxes else (None, 0.0)
    alt, alt_conf = _row_value(alt_boxes, signed=True) if alt_boxes else (None, 0.0)
    return (speed, alt, speed_conf, alt_conf)


def _process_telemetry_region(telemetry_frame) -> "tuple[int | None, int | None, float]":
    """Extract speed (MPH) and altitude (feet) from the combined ALTITUDE_SPEED crop.

    A single OCR pass reads both stacked numeric lines; the 'MPH'/'feet' labels are
    read as text and ignored by taking each row's leading digit run, so they need
    not be cropped out (a digit allowlist can't exclude them — it forces the label
    glyphs into junk digits). Boxes are split into speed/altitude rows by vertical
    position (see ADR 038). Reading both lines in one pass roughly halves the
    readtext invocations versus two separate per-value crops.

    Args:
        telemetry_frame: numpy array (BGR) — the extracted ALTITUDE_SPEED crop.

    Returns:
        tuple: (speed: int | None, altitude: int | None, ocr_time: float)
    """
    reader = _get_thread_ocr_reader()
    if reader is None:
        return (None, None, 0.0)

    t_start = time.time()

    # Preprocessing variants in corpus-tuned order (ADR 038 day/night tuning):
    # 1. HSV green-isolation mask at 3x — primary and trusted. The HUD text is
    #    the same green day and night, so masking is robust to the
    #    bright-terrain backgrounds that wash out grayscale/Otsu contrast on
    #    day maps (corpus: Otsu alone lost leading digits on 3 of 5 day
    #    frames; the HSV pass read 33 of 34 corpus rows exactly).
    # 2. Otsu binary and plain gray at 2x — fallback, consulted ONLY when an
    #    HSV row is missing entirely. Low confidence deliberately does NOT
    #    trigger fallback: live frames (motion blur, HUD flicker) sit below
    #    any usable confidence gate so often that conf-gated fallback ran the
    #    extra passes on most battle ticks — measured 1.72s mean in-loop
    #    (session run_20260728_055827), stretching the 1.5s tick to ~2.8s and
    #    doubling incoming→flare reaction latency. At runtime the ADR 030
    #    plausibility filter owns wrong-number defense (96 bogus reads
    #    rejected in that same session); a rare truncated read costs one
    #    filtered spike, not a wrong value downstream.
    #
    # Replacement rule when a fallback pass does run: a fallback row replaces
    # a present HSV row only when the fallback is confident AND strictly
    # longer in digits. Digit LOSS is this stack's characteristic error
    # (truncation: 27164 read as 2716 when the digits touch the 'feet'
    # label), while HSV row confidence does not separate correct from
    # truncated reads (corpus: a correct row at 0.40 vs a truncated one at
    # 0.45, and one correct row at 0.01) — so confidence alone must never
    # override a present HSV value with a same-length one.
    hsv = cv2.cvtColor(telemetry_frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, _TELEMETRY_HSV_LOWER, _TELEMETRY_HSV_UPPER)
    hsv_img = cv2.resize(mask, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)

    results = reader.readtext(hsv_img, detail=1, paragraph=False, workers=0)
    speed, altitude, speed_conf, alt_conf = _split_telemetry_rows(results, hsv_img.shape[0])

    if speed is None or altitude is None:
        gray = cv2.cvtColor(telemetry_frame, cv2.COLOR_BGR2GRAY)
        upscaled = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        _, binary = cv2.threshold(upscaled, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        def _adopt(current, current_conf, candidate, candidate_conf):
            if candidate is None:
                return current, current_conf
            if current is None:
                return candidate, candidate_conf
            if (candidate_conf >= _TELEMETRY_ROW_CONF_MIN
                    and len(str(abs(candidate))) > len(str(abs(current)))):
                return candidate, candidate_conf
            return current, current_conf

        for img in (binary, upscaled):
            fb = reader.readtext(img, detail=1, paragraph=False, workers=0)
            fb_speed, fb_alt, fb_speed_conf, fb_alt_conf = _split_telemetry_rows(fb, img.shape[0])
            speed, speed_conf = _adopt(speed, speed_conf, fb_speed, fb_speed_conf)
            altitude, alt_conf = _adopt(altitude, alt_conf, fb_alt, fb_alt_conf)
            if speed is not None and altitude is not None:
                break

    # Design 020: whether the HUD's minus reaches us. Since the sign fix no negative
    # altitude was accepted in ~16,000 ticks, Crimson Canyon's included (floor -165 m), and
    # the lowest reads sat at 0 to 4 m. The raw text of every low read shows whether a
    # minus glyph is there and missed, or absent.
    if altitude is not None and abs(altitude) < _ALT_RAW_LOG_BELOW_M:
        logger.debug("ALT RAW: parsed=%s hsv=%r", altitude,
                     [str(t) for _, t, _ in results])
    return (speed, altitude, time.time() - t_start)


_ALT_RAW_LOG_BELOW_M = 300


def _apply_health_ceiling_filter(
    value: int,
    window: deque,
    ceiling: "int | None",
    window_size: int,
    spike_factor: float,
    last_accepted: "int | None",
    recent_raw: "deque | None" = None,
) -> "tuple[int | None, int | None]":
    """Reject OCR health readings that are implausibly large (stray prefix digits).

    Returns (filtered_value, new_ceiling).
    filtered_value is last_accepted when the reading is rejected as a spike,
    or None when rejected and no prior accepted reading exists.

    The ceiling is the most of the last `window_size` accepted readings, so it
    falls as health drains and stays down. A restore (a health icon, a respawn
    the respawn screen detector missed) then lands far above it, and every read
    of the restored value used to be rejected until the next reset: 26 runs of 3
    or more, 808 s in all, in 98 sessions (2026-12-03 to 12-11; Code Review 009
    R2, ADR 233). `recent_raw` is the ADR 063 raw-read window. When it is full
    and every read in it is over the limit too, the reads agree: the value is
    accepted and the ceiling starts again from it.
    """
    if ceiling is None:
        window.append(value)
        new_ceiling = max(window) if len(window) == window_size else None
        return (value, new_ceiling)
    limit = ceiling * spike_factor
    if value <= limit:
        window.append(value)
        return (value, max(window))
    # A copy: the lobby entry hook clears the deque outside the health lock.
    raw = tuple(recent_raw) if recent_raw is not None else ()
    if raw and len(raw) == recent_raw.maxlen and all(r > limit for r in raw):
        logger.info(
            "Analyzer: health %d read over the spike limit %d times in a row "
            "(ceiling=%d) — a restore; the ceiling starts again from it (ADR 233)",
            value, len(raw), ceiling)
        window.clear()
        window.append(value)
        return (value, value)
    logger.warning(
        "Analyzer: Health OCR spike rejected: %d (ceiling=%d, factor=%.1f)",
        value, ceiling, spike_factor)
    return (last_accepted, ceiling)


def _crop_for_ocr(frame, crop_coords):
    """A detached copy of one crop, safe to hand to a queued OCR task.

    ADR 103. get_crop returns a numpy VIEW whose .base is the whole frame, so a
    queued task holding a view pins all 6.9 MB of it (1920x1200x3). The copy is
    the point of this function: a lobby crop is tens of KB, so a backlog costs
    megabytes instead of gigabytes.

    Cancelling the future is not an alternative. CPython leaves the _WorkItem —
    and its arguments — in the executor queue until a worker pops it, which is
    exactly what a stalled pool never does.
    """
    return np.ascontiguousarray(get_crop(frame, *crop_coords))


def locate_red_x(frame, crop: CropCoords, search_y) -> "CropCoords | None":
    """The red X crop moved to where the X is drawn in the PARTY panel.

    The X sits in the grey bar under INVITE TO PARTY, and that bar moves: each
    party member pushes it one row down, and on 2026-11-19 an event banner
    above the panel pushed it 66 px down (y 375 against the crop's 300), so
    the fixed crop never read it and the 10:16 squad leave never happened.

    Searches the crop's own column between `search_y` (top, bottom fractions)
    for the X's saturated red, takes the tallest run of red rows, and returns
    the crop, same size, centred on it. OCR of the lone X is size-sensitive
    (config.yaml), so the crop keeps its calibrated size. None when no red is
    in the column; the caller still OCRs the result, so stray red in the
    column cannot be clicked on colour alone.
    """
    h = frame.shape[0]
    top = max(0, int(h * search_y[0]))
    col = get_crop(frame, crop.x1, search_y[0], crop.x2, search_y[1]).astype(np.int16)
    b, g, r = col[..., 0], col[..., 1], col[..., 2]
    red = (r > 150) & (r - g > 80) & (r - b > 80)
    rows = np.flatnonzero(red.sum(axis=1) >= 2)
    if rows.size == 0:
        return None
    # Tallest run of consecutive red rows (gaps of one row allowed).
    runs, start = [], rows[0]
    for prev, cur in zip(rows, rows[1:], strict=False):
        if cur - prev > 2:
            runs.append((start, prev))
            start = cur
    runs.append((start, rows[-1]))
    lo, hi = max(runs, key=lambda run: run[1] - run[0])
    centre = (top + (lo + hi) / 2.0) / h
    half = (crop.y2 - crop.y1) / 2.0
    return crop._replace(y1=centre - half, y2=centre + half)


def locate_collect_button(frame, band: CropCoords) -> "CropCoords | None":
    """The COLLECT button inside the event window's button row (ADR 196 D9).

    The daily reward window draws one orange COLLECT button under whichever
    day is due (Day 6 at x 1203-1332 on 2026-11-20 02:44; Day 7 is the next
    tile), so the band's own centre is not the button. Returns a crop on the
    orange pixels in the band, or None when there are none.
    """
    h, w = frame.shape[:2]
    reg = get_crop(frame, *band[:4]).astype(np.int16)
    b, g, r = reg[..., 0], reg[..., 1], reg[..., 2]
    ys, xs = np.nonzero((r > 200) & (g > 140) & (b < 90))
    if xs.size < 50:
        return None
    x0, y0 = int(w * band.x1), int(h * band.y1)
    return band._replace(x1=(x0 + xs.min()) / w, y1=(y0 + ys.min()) / h,
                         x2=(x0 + xs.max() + 1) / w, y2=(y0 + ys.max() + 1) / h)


def _process_crop_region(frame, crop_coords, text_tokens):
    """Extract crop and run text detection entirely inside a worker thread.

    Wrapping get_crop() here puts it under the caller's future.result(timeout=N).

    ADR 103: the quick-scan no longer submits through this, because passing the
    whole frame means a queued task pins it. The timeout argument does not
    survive scrutiny anyway — get_crop is a bounded numpy slice and copy, not
    something that can block indefinitely. Retained for the callers that still
    crop a frame they are about to discard.
    """
    return _process_text_region(get_crop(frame, *crop_coords), text_tokens)


def _read_stall_crop(executor, crop: str, frame, scan_crop) -> "tuple[bool, str | None] | None":
    """One stall-recovery crop's read (ADR 084): (detected, text), or None when it failed.

    STALL_PARTS_CRATE looks for the crate's '?' first. It is the same on every reward
    card, and the card's words are not: an "F-100 KILL CHAIN BLUEPRINT" card matched
    none of them and stranded the lobby for 900 s (2026-12-11 20:32, reward_crate.py).
    """
    if crop == "STALL_PARTS_CRATE":
        seen, score = crate_mark_seen(frame)
        if seen:
            return True, f"the crate's ? mark, score {score:.2f}"
    try:
        detected, _, text = executor.submit(   # ADR 103
            _process_text_region, _crop_for_ocr(frame, scan_crop[:4]), scan_crop.text or [],
        ).result(timeout=20)
    except Exception as e:
        logger.warning("Stall recovery: '%s' scan failed: %s: %s", crop, type(e).__name__, e)
        return None
    return detected, text


def _read_text_lines(frame) -> "list[str]":
    """OCR a crop into its text lines, top to bottom, upper case (worker thread)."""
    reader = _get_thread_ocr_reader()
    if reader is None:
        return []
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    upscaled = cv2.resize(gray, None, fx=1.4, fy=1.4, interpolation=cv2.INTER_CUBIC)
    results = reader.readtext(upscaled, detail=1, paragraph=False, workers=0)
    results = sorted(results, key=lambda r: min(p[1] for p in r[0]))
    return [str(r[1]).strip().upper() for r in results if str(r[1]).strip()]


def _mode_and_map(lines: "list[str]") -> "tuple[str | None, str | None]":
    """The matchmaking panel's two lines: the mode above, the map below.

    One line read is taken as the map: the mode line is the longer, steadier
    one, and it is the map that varies from match to match.
    """
    if not lines:
        return None, None
    if len(lines) == 1:
        return None, lines[0]
    return lines[0], lines[-1]


def _levenshtein_distance_simple(a: str, b: str) -> int:
    """Simple Levenshtein distance for worker processes."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)

    prev_row = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        curr_row = [i]
        for j, char_b in enumerate(b, start=1):
            insertions = prev_row[j] + 1
            deletions = curr_row[j - 1] + 1
            substitutions = prev_row[j - 1] + (char_a != char_b)
            curr_row.append(min(insertions, deletions, substitutions))
        prev_row = curr_row
    return prev_row[-1]


def _respawn_text_matches(text_clean: str) -> bool:
    """Return True if text_clean is a plausible OCR read of the respawn label.

    This is the authoritative matching logic used by _process_respawn_region.
    Keeping it as a standalone function makes it directly unit-testable without
    needing to spin up EasyOCR or a multiprocessing pool.

    The in-game label is 'RESPA'; EasyOCR at 0.7x scale typically returns the
    4-char string 'REPA' (missing the 'S').  That read has Levenshtein distance 1
    from 'RESPA' so it must be accepted; raising the min-length to 5 would
    silently break detection.  max_dist=2 is intentional: it tolerates two-char
    OCR errors while remaining tight enough to reject unrelated words.
    """
    target = "RESPAWN"
    if not text_clean or len(text_clean) < 4:
        return False
    if len(text_clean) <= 6:
        max_dist = 2
        for i in range(len(target) - 4):  # substrings: RESPA, ESPAW, SPAWN
            if _levenshtein_distance_simple(text_clean, target[i:i + 5]) <= max_dist:
                return True
    else:
        if _levenshtein_distance_simple(text_clean, target) <= 2:
            return True
    return False


# Crops that are relevant for each game state.  Only these will be overlaid
# on debug screenshots — all others are filtered out.
_STATE_CROPS: "dict[GameState, set[str]]" = {
    GameState.GAME_UNKNOWN: {
        "PLAY", "READY", "UNREADY", "click_to", "HEALTH",
    },
    GameState.GAME_BATTLE: {
        "respawn", "incoming", "click_to",
        "HEALTH", "AMMO_FLARES", "AMMO_MISSILE", "ENEMY_CLOSE_BY", "WEAPON_NAME",
    },
    GameState.GAME_END_B: {
        "click_to", "FINAL_CONTINUE", "PERF_SCORE", "PERF_KDA",
    },
    GameState.GAME_LOBBY: {
        "PLAY", "READY", "UNREADY", "CANCEL",
        "CREATION_FAILED", "UNABLE_TO_JOIN", "EVENT_COLLECT", "INSPECT", "INVITED",
        "REVEAL_ALL", "TAP_HERE_TO_CONTINUE", "UNLOCK_CLOSE", "FINAL_CONTINUE", "SILVER",
        "PARTY_ENDED",
    },
    GameState.GAME_WAITING: {
        "PLAY", "READY", "CANCEL",
    },
    GameState.GAME_STARTING: {
        "good_luck",
    },
    GameState.GAME_STARTING_STALLED: {
        "good_luck",
    },
    GameState.GAME_BATTLE_MANUAL: {
        "respawn", "incoming", "click_to",
        "HEALTH", "AMMO_FLARES", "AMMO_MISSILE", "ENEMY_CLOSE_BY",
    },
    GameState.GAME_BATTLE_EJECT: {
        "respawn", "HEALTH", "AMMO_MISSILE",
    },
}


def _minimap_circle_mask(width: int, height: int, radius_px: float) -> np.ndarray:
    """uint8 disc mask (255 inside) centred on the crop (Design 003).

    Excludes the bounding-box corners — the live game world renders behind the
    circular minimap — and, via the configured inset radius, the rim compass
    letters.
    """
    cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
    yy, xx = np.ogrid[:height, :width]
    dist_sq = (xx - cx) ** 2 + (yy - cy) ** 2
    return ((dist_sq <= radius_px ** 2) * 255).astype(np.uint8)


def _circle_fit_quality(xs: np.ndarray, ys: np.ndarray, span: float) -> "tuple[float, float]":
    """ADR 117 D10/D11: fits a circle through (xs, ys) (Kasa algebraic fit:
    x^2+y^2 = 2ax + 2by + c is linear in (a, b, c), solved by least squares;
    center=(a,b), radius=sqrt(c+a^2+b^2)) and returns
    ``(residual_frac, fit_radius_px)``:

    - ``residual_frac``: RMS deviation from the fitted circle, as a fraction
      of the component's own span — how ARC-LIKE a shape is, independent of
      where its (possibly far-off-crop) center of curvature sits.
    - ``fit_radius_px``: the fitted circle's own radius — how BIG a circle
      the shape is a piece of. A real boundary line is a small arc of the
      much larger arena edge (52-287 px fitted, measured on this crop size);
      a circular UI marker icon's rim is a small circle in its own right
      (9-13 px fitted, measured the same night) — geometrically as clean an
      arc as a real line by curvature alone, distinguished only by scale.

    Returns ``(float("inf"), 0.0)`` on a degenerate fit (too few points, or a
    least-squares failure) — fails both checks closed rather than crashing
    or asserting bogus passing values.
    """
    if len(xs) < 3 or span <= 0:
        return float("inf"), 0.0
    try:
        design = np.column_stack([2 * xs, 2 * ys, np.ones(len(xs))])
        target = xs.astype(np.float64) ** 2 + ys.astype(np.float64) ** 2
        (a, b, c), *_ = np.linalg.lstsq(design, target, rcond=None)
        fit_r_sq = c + a * a + b * b
        if not np.isfinite(fit_r_sq) or fit_r_sq < 0:
            return float("inf"), 0.0
        fit_r = np.sqrt(fit_r_sq)
        if not np.isfinite(fit_r):
            return float("inf"), 0.0
        dists = np.hypot(xs - a, ys - b)
        residual = float(np.sqrt(np.mean((dists - fit_r) ** 2)))
        if not np.isfinite(residual):
            return float("inf"), 0.0
        return residual / span, float(fit_r)
    except np.linalg.LinAlgError:
        return float("inf"), 0.0


def _scan_minimap_components(
    crop,
    hsv_lower,
    hsv_upper,
    mask_radius_frac: float,
    min_blob_px: int,
    max_blob_px: int,
    circle_mask=None,
    hue_wraps: bool = True,
):
    """Per-component polar scan of the minimap crop (Design 003 revision 3).

    Returns a list of ``(bearing_deg, radius_frac, area_px)`` tuples, one per
    red component surviving the circle mask and the area band — the band
    rejects rim art, ring badges, and the red locked-target ring and
    route-line overlays, which are large or elongated components.
    ``bearing_deg`` is measured from the up-axis, positive clockwise, in
    (−180, 180]; on the heading-up minimap this is the bearing relative to
    the aircraft nose. Empty list when nothing survives.
    """
    height, width = crop.shape[:2]
    radius_px = mask_radius_frac * min(width, height) / 2.0
    if radius_px <= 0:
        return []
    if circle_mask is None:
        circle_mask = _minimap_circle_mask(width, height, radius_px)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, hsv_lower, hsv_upper)
    # Red straddles the hue origin, so the enemy scan must also take the
    # 170-180 band, as detect_enemy_red does. ADR 028 revision 4 reuses this
    # scan for the friendly icons, whose hue sits mid-range: adding the
    # wrap-around band there would fold red enemies into the friendly count and
    # steer the aircraft at the thing it is meant to be avoiding.
    if hue_wraps:
        wrap_lower = np.array([170, hsv_lower[1], hsv_lower[2]], dtype=np.uint8)
        wrap_upper = np.array([180, hsv_upper[1], hsv_upper[2]], dtype=np.uint8)
        mask |= cv2.inRange(hsv, wrap_lower, wrap_upper)
    mask &= circle_mask
    n_labels, _, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    centre_x = (width - 1) / 2.0
    centre_y = (height - 1) / 2.0
    components = []
    for label in range(1, n_labels):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area < min_blob_px or area > max_blob_px:
            continue
        blob_x, blob_y = centroids[label]
        dx = blob_x - centre_x
        dy = blob_y - centre_y
        bearing_deg = float(np.degrees(np.arctan2(dx, -dy)))
        radius_frac = min(1.0, float(np.hypot(dx, dy)) / radius_px)
        components.append((bearing_deg, radius_frac, area))
    return components


def _scan_minimap_red(
    crop,
    hsv_lower,
    hsv_upper,
    mask_radius_frac: float,
    min_blob_px: int,
    max_blob_px: int,
    circle_mask=None,
):
    """Whole-map red-icon centroid — the aggregate of _scan_minimap_components.

    Kept from Design 003 revision 2 for the frame regression tests and the
    planned ENEMY_CLOSE_BY consolidation. Returns
    ``(bearing_deg, radius_frac, blob_count, pixel_count)``, or
    ``(None, None, 0, 0)`` when nothing survives the filters.
    """
    components = _scan_minimap_components(
        crop, hsv_lower, hsv_upper, mask_radius_frac,
        min_blob_px, max_blob_px, circle_mask,
    )
    if not components:
        return None, None, 0, 0
    total_area = 0
    sum_x = 0.0
    sum_y = 0.0
    for bearing_deg, radius_frac, area in components:
        theta = np.radians(bearing_deg)
        sum_x += area * radius_frac * np.sin(theta)
        sum_y += area * radius_frac * np.cos(theta)
        total_area += area
    x = sum_x / total_area
    y = sum_y / total_area
    bearing_deg = float(np.degrees(np.arctan2(x, y)))
    radius_frac = min(1.0, float(np.hypot(x, y)))
    return bearing_deg, radius_frac, len(components), total_area


# ============================================================================
# GameStateAnalyzer Class
# ============================================================================


class GameStateAnalyzer:
    """Analyzes game screenshots to determine current game state."""

    def __init__(self, config, tracker=None):
        """
        Initialize analyzer with configuration.

        Args:
            config:  Dict with HSV ranges and detection thresholds
            tracker: Optional PerformanceTracker instance (ADR 031)
        """
        self._tracker = tracker
        # ADR 140: set once from main.py after both objects exist (the same
        # late-bound wiring shape as Controller.set_target_tracker) — needed
        # only to read Controller.padlock_state() for the telemetry log line
        # below, not a general dependency in either direction.
        self._controller = None
        startup_cfg = config.get("startup_state_detection", {})
        # Respawn detection config
        respawn_cfg = config.get("respawn_detection", {})

        # GPU flag — propagated to module-level so worker threads pick it up at init time
        global _use_gpu
        _use_gpu = bool(respawn_cfg.get("use_gpu", False))
        self._ocr_pool = ocr_pool.configure(config, gpu=_use_gpu)   # ADR 253, logs the OCR mode

        # OCR-based respawn detection (looks for "RESPAWN" text)
        self.use_ocr = respawn_cfg.get("use_ocr", True)

        # ADR 064 rollout mode: ocr | shadow | dual.
        # shadow — health detector scores itself, acts on nothing (Phase A′).
        # dual   — health detector fires the respawn plumbing when OCR missed (Phase B′).
        # The dead ADR 062 values (health/health_only) warn and fall back to shadow.
        mode = str(respawn_cfg.get("mode", "shadow")).lower()
        if mode not in ("ocr", "shadow", "dual"):
            log = logger.warning if mode in ("health", "health_only") else logger.error
            log("respawn_detection.mode=%r not supported (ADR 064: ocr|shadow|dual) — falling back to shadow", mode)
            mode = "shadow"
        self._respawn_detection_mode = mode

        # Named percentage-coordinate crop regions (ADR 023)
        self.crops = load_crops(config.get("crops", {}))

        # ADR 173: the special weapon's ring, read on every battle frame. No crop,
        # or `special_weapon.enabled: false`, leaves it unknown and nothing presses.
        sw_cfg = config.get("special_weapon", {}) or {}
        sw_box = self.crops.get("SPECIAL_WEAPON")
        if sw_cfg.get("enabled") is False:
            sw_box = None
        self._special_weapon = SpecialWeaponReader(sw_box, sw_cfg)
        # ADR 180 D1: the selected weapon's name, sorted by weapon.classes; one
        # OCR read in flight at a time.
        w_cfg = config.get("weapon", {}) or {}
        self._weapon_name = (WeaponNameReader(
            w_cfg.get("classes") or {},
            float(w_cfg.get("stale_after_s", schema_default("weapon.stale_after_s"))))
            if w_cfg.get("enabled", schema_default("weapon.enabled")) else None)
        self._weapon_name_future = None
        self._weapon_classes = w_cfg.get("classes") or {}
        # FR-012: a warning when the weapon panel's crops stop reading.
        self._panel_watch = PanelReadWatch(float(w_cfg.get(
            "panel_silent_warn_s", schema_default("weapon.panel_silent_warn_s"))))
        # ADR 173 D2b: the gun heat bar, for the gun cool-down ability.
        self._gun_heat = GunHeatReader(
            None if sw_cfg.get("enabled") is False else self.crops.get("GUN_HEAT"),
            hot_at=float(sw_cfg.get("gun_heat_at",
                                    schema_default("special_weapon.gun_heat_at"))))

        # Enemy HSV range for red-color detection in ENEMY_CLOSE_BY crop
        enemy_hsv_cfg = config.get("enemy_hsv", {})
        self._enemy_hsv_lower = np.array(enemy_hsv_cfg.get("lower", [0, 120, 120]), dtype=np.uint8)
        self._enemy_hsv_upper = np.array(enemy_hsv_cfg.get("upper", [10, 255, 255]), dtype=np.uint8)

        # MINIMAP red-icon scan parameters (Design 003 / ADR 028)
        minimap_cfg = config.get("minimap", {})
        self._minimap_mask_radius_frac = float(minimap_cfg.get("mask_radius_frac", 0.93))
        # Design 017 phase 4: compass heading from the rim's orange N (shadow).
        self._compass = CompassReader(minimap_cfg.get("compass"))
        # Design 017, "The full map": position from the map the m key opens.
        self._full_map = FullMapReader(config.get("full_map"))
        # ADR 028 revision 4: friendly / objective icons, used only when no
        # enemy is on the minimap. Measured on the Design 010 frames at hue
        # 40-85; deliberately NOT the enemy bounds and never hue-wrapped.
        _friendly_cfg = minimap_cfg.get("friendly_hsv", {}) or {}
        self._friendly_hsv_lower = np.array(
            _friendly_cfg.get("lower", [40, 90, 90]), dtype=np.uint8)
        self._friendly_hsv_upper = np.array(
            _friendly_cfg.get("upper", [85, 255, 255]), dtype=np.uint8)
        # Design 010 instrumentation: map-boundary polyline and the
        # RETURN TO BATTLE banner. Nothing steers on these yet.
        _b_cfg = minimap_cfg.get("boundary_hsv", {}) or {}
        self._boundary_hsv_lower = np.array(_b_cfg.get("lower", [8, 120, 120]), dtype=np.uint8)
        self._boundary_hsv_upper = np.array(_b_cfg.get("upper", [28, 255, 255]), dtype=np.uint8)
        self._boundary_min_px = int(minimap_cfg.get("boundary_min_px", 20))
        # ADR 117: floor for "a minimap is drawn at all". Measured separation on
        # the 2026-09-05 blind corpus: no-minimap frames 0-5 px, real minimaps
        # 558+. 50 sits in the gap, far from both.
        self._minimap_present_min_px = int(
            minimap_cfg.get("minimap_present_min_px", 50))
        # ADR 108: reconnection kernel and the line-vs-terrain shape gate.
        self._boundary_close_kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (5, 5))
        self._boundary_close_iters = int(
            (minimap_cfg or {}).get("boundary_close_iters", 1))
        self._boundary_max_thickness_frac = float(
            (minimap_cfg or {}).get("boundary_max_thickness_frac", 0.10))
        self._boundary_min_span_frac = float(
            minimap_cfg.get("boundary_min_span_frac", 0.5))
        # ADR 117 D9: how far from center a component's centroid may sit and
        # still count toward get_last_boundary_had_thin_component(). Measured
        # 2026-09-20 on 3 real blind frames: every compass-letter stroke
        # fragment that passed the thickness+area check (a false positive for
        # this diagnostic — letters are thin by construction, same as a real
        # line) had its centroid at radial fraction 0.86-0.91, while every
        # documented real detection (this file's own detect_map_boundary
        # docstring) sits at 0.10-0.62. 0.75 sits in that gap. Scoped to this
        # diagnostic signal only — does NOT affect the min_span/max_thickness
        # acceptance below, which already excludes letters on span alone.
        self._boundary_thin_component_max_radial_frac = float(
            minimap_cfg.get("boundary_thin_component_max_radial_frac", 0.75))
        # ADR 117 D9: a compact UI marker (a target/waypoint ring, say) is
        # also thin by the distance-transform test — a ring's stroke has the
        # same small local thickness a line does — but its bounding box is
        # roughly square, unlike even a short real line fragment. Measured
        # 2026-09-20: a yellow objective-ring icon at radial fraction 0.71-
        # 0.73 (inside the radial limit above) had a 16x17 bounding box,
        # aspect ratio 1.06. Requires elongation, not just thinness.
        self._boundary_thin_component_min_elongation = float(
            minimap_cfg.get("boundary_thin_component_min_elongation", 1.8))
        # ADR 117 D10: an aircraft flight-path trail is also thin, elongated,
        # and not near the rim — none of the checks above catch it. Measured
        # 2026-09-20: a real boundary line's own curvature fits a circle
        # tightly (RMS residual / span 0.003-0.006 on 2 confirmed detections,
        # even though the fitted center sits 0.4-2.2 minimap-radii away —
        # it is a small arc of the much larger arena edge, NOT a circle
        # centered on the minimap). A trail traces the aircraft's actual
        # maneuvering and fits no single circle well: 0.063-0.115 measured
        # across 5 fragments from 3 real trail-contaminated captures the
        # same night. 0.03 sits in that roughly 10x gap.
        self._boundary_thin_component_max_arc_residual_frac = float(
            minimap_cfg.get("boundary_thin_component_max_arc_residual_frac", 0.03))
        # ADR 117 D11: a circular UI marker's rim (e.g. a leader/MVP crown
        # badge) fits a circle just as tightly as a real line — it IS one —
        # so residual alone cannot tell them apart. What differs is SCALE: a
        # real boundary line is a small arc of the much larger arena edge
        # (fitted radius 52-287 px, measured on this crop size, D10 and
        # live validation), while a marker icon's rim is a small circle in
        # its own right. Measured 2026-09-20/21: a confirmed icon-rim
        # fragment fitted at 9.1 px radius; a second, unconfirmed-but-
        # suspect capture fitted at 12.9 px (both far below the real-line
        # floor). 0.15 (about 24 px on this crop) sits in that gap.
        self._boundary_thin_component_min_arc_radius_frac = float(
            minimap_cfg.get("boundary_thin_component_min_arc_radius_frac", 0.15))
        # ADR 133: the corroborated span and the void that corroborates it.
        self._boundary_relaxed_span_frac = float(
            minimap_cfg.get("boundary_relaxed_span_frac", 0.0))
        self._boundary_void_min_frac = float(
            minimap_cfg.get("boundary_void_min_frac", 0.01))
        self._boundary_void_v_max = int(minimap_cfg.get("boundary_void_v_max", 62))
        self._boundary_void_s_max = int(minimap_cfg.get("boundary_void_s_max", 35))
        self._boundary_void_radius_frac = float(
            minimap_cfg.get("boundary_void_radius_frac", 0.78))
        self._minimap_void_cache: "tuple[int, int, np.ndarray] | None" = None
        _rtb = config.get("return_to_battle", {}) or {}
        self._rtb_region = tuple(_rtb.get("region", [0.36, 0.32, 0.64, 0.378]))
        self._rtb_min_frac = float(_rtb.get("min_red_frac", 0.10))
        self._rtb_ocr_region = tuple(_rtb.get("ocr_region", [0.44, 0.32, 0.56, 0.378]))
        self._rtb_tokens = [str(t).upper() for t in _rtb.get(
            "text", ["RETURNTO", "TOBATTLE", "NTOBAT", "RNTOBAT", "TOBAT"])]
        self._minimap_min_blob_px = int(minimap_cfg.get("min_blob_px", 4))
        self._minimap_max_blob_px = int(minimap_cfg.get("max_blob_px", 120))
        self._minimap_circle_cache: "tuple[int, int, np.ndarray] | None" = None
        # ADR 117 D9: whether the last detect_map_boundary() call found ANY
        # component thin enough to plausibly be a real (if fragmented or
        # too-short) boundary line, independent of whether that component
        # also passed the full span+pixel-count acceptance. Superseded D8's
        # raw pixel COUNT — measured live 2026-09-20: a rocky/dirt map's
        # terrain trivially clears any pixel-count floor (terrain hue falls
        # in the same HSV range) while still being unambiguously too THICK
        # (34.5-50.2 px) to be mistaken for a line by this shape check.
        # False until the first real call.
        self._last_boundary_had_thin_component: bool = False
        # HLDD 001 Phase 1: forward sky-occlusion terrain-ahead detector.
        # Detection config (crop, sky HSV) lives here, top-level, mirroring
        # minimap.boundary_hsv — the trigger threshold/debounce that
        # CONSUMES this reading lives under behavior_tree.climb.terrain_avoidance
        # instead, next to the ttg emergency trigger it's an OR-term beside.
        _terrain_cfg = config.get("terrain_avoidance", {}) or {}
        _t_hsv = _terrain_cfg.get("sky_hsv", {}) or {}
        self._terrain_sky_hsv_lower = np.array(
            _t_hsv.get("lower", [98, 20, 180]), dtype=np.uint8)
        self._terrain_sky_hsv_upper = np.array(
            _t_hsv.get("upper", [115, 100, 255]), dtype=np.uint8)
        # ADR 123: nose direction, maintained from every telemetry update.
        self._nose_direction = NOSE_UNKNOWN
        self._nose_direction_deadband_mps = float(
            (config.get("telemetry", {}) or {}).get(
                "nose_direction_deadband_mps", 5.0))

        # OCR result caching for performance (avoid running OCR every frame)
        self._ocr_cache = {
            'result': (False, 0.0, None),  # (is_respawning, confidence, method)
            'timestamp': 0.0,
            'cooldown': respawn_cfg.get("ocr_cooldown", 0.1)  # Seconds between OCR runs
        }
        self._ocr_cache_lock = threading.Lock()  # Thread-safe cache updates

        # Incoming missile cache (separate from respawn)
        self._incoming_cache = {
            'result': (False, 0.0, None),  # (is_incoming, confidence, method)
            'timestamp': 0.0,
            # ADR 096: the reaction metric bundles detection duration with the
            # wait for tick pickup. These split it. `frame_ts` is when the frame
            # this result came from was captured; `detect_done_ts` is when the
            # detector finished. Both monotonic-free (time.time) to match
            # `timestamp` and the tick handler's clock.
            'frame_ts': 0.0,
            'detect_done_ts': 0.0,
            # ADR 201: the cached detection is LOCK WARNING, not INCOMING.
            'lock_warning': False,
        }
        self._incoming_last_positive_lock = False
        self._incoming_cache_lock = threading.Lock()
        incoming_cfg = config.get("incoming_detection", {})
        self._incoming_template_matching_enabled = bool(incoming_cfg.get("incoming_template_matching_enabled", True))
        self._incoming_template_threshold = float(incoming_cfg.get("incoming_template_threshold", 0.82))
        self._incoming_template_near_threshold_low = float(incoming_cfg.get("incoming_template_near_threshold_low", 0.76))
        self._incoming_template_near_threshold_high = float(incoming_cfg.get("incoming_template_near_threshold_high", 0.81))
        self._incoming_template_fallback_to_ocr = bool(incoming_cfg.get("incoming_template_fallback_to_ocr", True))
        fallback_tokens_cfg = incoming_cfg.get("incoming_fallback_tokens")
        self._incoming_fallback_tokens = (
            tuple(str(t).upper() for t in fallback_tokens_cfg if str(t).strip())
            if fallback_tokens_cfg else _DEFAULT_INCOMING_FALLBACK_TOKENS
        )
        self._incoming_template_telemetry_info = bool(incoming_cfg.get("incoming_template_telemetry_info", True))
        self._incoming_debounce_ms = int(incoming_cfg.get("incoming_debounce_ms", 500))
        self._incoming_debounce_window_s = max(0.0, self._incoming_debounce_ms / 1000.0)
        template_scales_cfg = incoming_cfg.get("incoming_template_scales", list(_DEFAULT_INCOMING_TEMPLATE_SCALES))
        template_scales: "list[float]" = []
        for raw_scale in (template_scales_cfg or []):
            try:
                template_scales.append(float(raw_scale))
            except (TypeError, ValueError):
                logger.warning("Invalid incoming template scale ignored: %r", raw_scale)
        if not template_scales:
            template_scales = list(_DEFAULT_INCOMING_TEMPLATE_SCALES)
        template_sources_cfg = incoming_cfg.get("incoming_template_sources", list(_DEFAULT_INCOMING_TEMPLATE_SOURCES))
        self._incoming_templates = _build_incoming_templates(
            self.crops["incoming"][:4],
            _resolve_template_source_paths(template_sources_cfg),
            template_scales,
        )
        self._incoming_last_positive_ts = 0.0
        # Operator, 2026-11-16: the flare roll holds until the warning has been
        # gone 2 s, so it needs the last pass that saw it, debounce or not.
        self._incoming_last_seen_ts = 0.0
        self._incoming_near_threshold_pending = False
        self._incoming_near_threshold_pending_ts = 0.0

        if self._incoming_template_matching_enabled:
            logger.info(
                "Incoming template matching enabled: templates=%d threshold=%.2f near=[%.2f, %.2f] fallback_to_ocr=%s",
                len(self._incoming_templates),
                self._incoming_template_threshold,
                self._incoming_template_near_threshold_low,
                self._incoming_template_near_threshold_high,
                self._incoming_template_fallback_to_ocr,
            )
            if not self._incoming_templates:
                logger.warning("Incoming template matching enabled but no templates were loaded")
        # Signalled by the background OCR thread each time a new incoming result is written.
        # The main loop waits on this event during its sleep interval to react without spinning.
        self.incoming_event = threading.Event()

        # "Click to Continue" cache (lower priority than respawn/incoming)
        self._click_to_cache = {
            'result': (False, 0.0, None),  # (is_click_to, confidence, method)
            'timestamp': 0.0,
        }
        self._click_to_cache_lock = threading.Lock()
        # Click-to runs on its own low-frequency thread; track latest frame separately
        self._click_to_latest_frame = None
        self._click_to_frame_ts = 0.0
        self._click_to_frame_lock = threading.Lock()
        self._greyed_log_ts = 0.0   # ADR 209 D5: last "greyed — not clicking yet" line
        self._click_to_thread_started = False
        self._click_to_stop = threading.Event()
        _stall_cfg = config.get("stall_recovery", {}) or {}
        self._stall_action_after_s = float(_stall_cfg.get("action_after_s", 15.0))
        # ADR 093: ceiling past which the ADR 087 ESC suppression lifts.
        _blk_cfg = config.get("lobby_blackout", {}) or {}
        self._blackout_esc_ceiling_s = float(
            _blk_cfg.get("blackout_esc_ceiling_s", 120.0))
        self._lobby_blackout_since = 0.0   # ADR 087: sustained GAME_LOBBY blackout
        self._liveness_stalled = False     # ADR 093 soft limit, set by the main loop
        self._exit_dialog_seen_ts = 0.0    # ADR 087: Exit-to-Desktop modal on screen
        self._stall_unready_dwell_s = float(_stall_cfg.get("unready_dwell_s", 30.0))
        self._stall_scan_interval_s = float(_stall_cfg.get("scan_interval_s", 5.0))
        self._unready_since = 0.0
        self._stall_squad_no_battle_s = float(_stall_cfg.get(
            "squad_no_battle_s", schema_default("stall_recovery.squad_no_battle_s")))
        self._squad_lobby_since = 0.0      # squad lobby first seen, no battle since
        self._squad_hold_log_ts = 0.0      # throttles the "not readying up" line
        self._red_x_search_y = tuple(_stall_cfg.get(
            "red_x_search_y", schema_default("stall_recovery.red_x_search_y")))
        self._red_x_crop = None            # where the last stall scan read the red X
        self._join_refused_ts = 0.0        # ADR 196 D8: last "Unable to join" dialog
        self._join_hold_log_ts = 0.0
        self._collect_crop = None          # ADR 196 D9: where COLLECT was drawn
        self._collect_miss_saved_ts = 0.0
        self._stall_state_since = 0.0
        # ADR 094: predicate that suppresses automatic round-starting clicks.
        # Set by main() to the controller's pending finish-round exit. It must be
        # consulted HERE rather than in the LOBBY_PLAY_CLICK subscriber, because
        # this site also fires _trigger("play_clicked") — a subscriber that
        # declined to click would still leave the FSM in GAME_WAITING, stranding
        # the operator's exit until a whole further round completed.
        self._suppress_round_start = None
        # ADR 166: a navigation of wingman's own away from the lobby (the squadron
        # leaderboard). `active` holds the quick-scan's whole lobby cycle while it
        # runs; `pending` holds the PLAY click while one is due to start.
        self._lobby_errand_active = None
        self._lobby_errand_pending = None
        self._lobby_errand_log_ts = 0.0
        # SAF-001.5: set by main() to the controller's lobby manual. While it
        # holds, the quick-scan reads the screen (CANCEL, UNREADY) so the FSM
        # follows the operator, and clicks nothing.
        self._lobby_manual = None
        self._play_seen_ts = 0.0           # the quick-scan's last PLAY read
        # ADR 102: consecutive PLAY reads while the FSM believes the match is
        # starting. Reset on leaving GAME_STARTING so a streak cannot span two
        # separate stalls.
        self._starting_play_streak = 0
        # ADR 195: PLAY reads in a row in a battle state, the last plausible
        # speed or altitude, and when each weapon-panel crop last went silent.
        self._battle_play_streak = 0
        self._hud_telemetry_ts = time.time()
        self._panel_silent_ts: "dict[str, float]" = {}
        self._lobby_quick_scan_thread_started = False
        self._lobby_quick_scan_stop = threading.Event()
        # Cuts the quick-scan's one-second wait short: set by wake_lobby_scan()
        # and by cleanup(), so the next cycle starts at once.
        self._lobby_quick_scan_wake = threading.Event()
        self._lobby_quick_scan_thread: "threading.Thread | None" = None
        self._shutting_down = False
        self._last_lobby_play_click_ts = 0.0  # reset on GAME_LOBBY re-entry
        self._event_refresh_recheck_after = 0.0
        self._waiting_cancel_baseline_gray: "np.ndarray | None" = None
        self._waiting_cancel_baseline_shape: "tuple[int, int] | None" = None
        self._waiting_cancel_baseline_lock = threading.Lock()

        # FSM — single authoritative state field managed by the transitions library.
        # Trigger methods (play_clicked, cancel_detected, …) are added to this instance
        # by Machine.__init__. All callers use self._trigger() for thread-safe dispatch.
        self._state_lock = threading.Lock()
        # CR-019-03: events an on_enter_* hook raises while _trigger holds
        # _state_lock, emitted by _trigger once the lock is released. Per
        # thread; `deferred` is None outside a _trigger call.
        self._trigger_ctx = threading.local()
        # ADR 060 Phase 1: orchestration subscribers, {GameEvent: [(name, callback)]}.
        # Registration happens at wiring time; emit() dispatches outside the lock
        # so a slow subscriber cannot block registration or another emit.
        self._subscribers: "dict[GameEvent, list[tuple[str, object]]]" = {}
        self._subscribers_lock = threading.Lock()
        self._unknown_debounce_required = max(1, int(startup_cfg.get("debounce_consecutive_required", 2)))
        self._unknown_candidate_state: "GameState | None" = None
        self._unknown_candidate_count = 0

        # ADR 080 d1: live-flight health-dropout histogram. The stale flag
        # taints the OPEN confirmed-read gap the moment telemetry goes stale
        # (death/menu), keeping those gaps out of the dropout distribution.
        # Starts True so the pre-first-read window can never count.
        self._dropout_buckets = {"lt2s": 0, "2to5s": 0, "5to10s": 0,
                                 "10to20s": 0, "gte20s": 0}
        self._dropout_gaps: "list[float]" = []
        self._gap_saw_stale_telemetry = True

        Machine(
            model=self,
            states=[s.name for s in GameState],
            transitions=_FSM_TRANSITIONS,
            initial=GameState.GAME_UNKNOWN.name,
            ignore_invalid_triggers=False,
        )

        # Health sub-state (GAME_BATTLE only)
        self._health: "int | None" = None  # Last known health value from OCR
        self._game_battle_alive = False    # True when health >= 1 in GAME_BATTLE
        self._health_lock = threading.Lock()
        self._health_no_digits_since = 0.0  # timestamp when health OCR started returning no digits
        # Shared no-digits window (ADR 062): alive flag clears and the shadow
        # detector's weak death tier marks after this many seconds without digits.
        health_cfg = config.get("health", {})
        self._death_no_digits_s = float(health_cfg.get("death_no_digits_s", 6.0))
        # ADR 063 value confirmation: a raw read only becomes the health value
        # when it recurs within the window; garbage fragments never recur.
        self._health_max_plausible = int(health_cfg.get("max_plausible", 500))
        self._health_confirm_tolerance = int(health_cfg.get("value_confirm_tolerance", 15))
        self._health_raw_window: deque = deque(
            maxlen=max(2, int(health_cfg.get("value_confirm_window", 3))))
        # ADR 064 composite evidence: weak tier keys on confirmed-reading absence,
        # halved when confirmed health declined sharply just before evidence began.
        self._death_no_confirmed_s = float(health_cfg.get("death_no_confirmed_s", 8.0))
        self._decline_evidence_drop = int(health_cfg.get("decline_evidence_drop", 80))
        self._decline_evidence_window_s = float(health_cfg.get("decline_evidence_window_s", 6.0))
        self._health_window: deque = deque(maxlen=HEALTH_WINDOW_SIZE)
        self._health_ceiling: "int | None" = None
        # ADR 061 death provenance: True only when health OCR read a value below
        # 1 CONFIRMED by the next reading (another sub-1 read or no digits).
        # A single 0 that bounces straight back to healthy is an OCR misread —
        # the 2026-08-01 11:01 session produced 5 such bounces in 20 minutes.
        # The eject's synthetic health-dead reset and the no-digits fallback
        # never set it.
        self._death_observed = False
        self._death_pending = False   # sub-1 read seen, awaiting confirmation
        # Latched copy of _death_observed at the moment of each alive transition,
        # so the main loop can ask "was this alive transition preceded by an
        # observed death" (respawn evidence during GAME_BATTLE_EJECT).
        self._alive_after_observed_death = False
        # ADR 062/064 health respawn detector state (shadow: log-only; dual: fires plumbing).
        self._shadow_mark_tier: "str | None" = None   # "strong" | "weak" | None
        self._shadow_mark_ts = 0.0
        # ADR 064 confirmed-absence clock: timestamp of the last ADR-063-CONFIRMED
        # health reading. Unlike the raw no-digits clock, this runs through both
        # true digit absence AND hallucinated overlay digits (which never confirm),
        # and is NOT touched by reset_health_for_respawn() — OCR plumbing wiping
        # shadow evidence caused 5 structural misses in the 11:01 session.
        self._last_confirmed_read_ts = 0.0
        # Recent confirmed (ts, value) pairs for the ADR 064 decline prior.
        self._confirmed_history: deque = deque(maxlen=10)
        # Instrumentation: worst mid-battle gap between confirmed reads, and how
        # many gaps exceeded the evidence window (checks the 8.0s default).
        self._max_confirmed_gap_s = 0.0
        self._confirmed_gap_over_threshold = 0
        self._shadow_fires: "list[tuple[float, str, float]]" = []   # (ts, tier, dead_for_s)
        self._shadow_ocr_respawn_edges: "list[float]" = []          # rising-edge timestamps
        self._shadow_prev_ocr_respawn = False
        # Respawn-latency instrumentation (measurement gate for any ADR 064
        # extension): at each OCR rising edge, how stale the health evidence
        # already was. since_confirmed_s overestimates true death duration by
        # up to the normal inter-confirm gap — read it against
        # max_confirmed_gap_s, not as an absolute.
        self._ocr_edge_latencies: "list[dict]" = []
        # ADR 064 dual mode: set when composite evidence fires while OCR has not
        # detected the episode; the main loop treats it as respawn-detected.
        self.health_respawn_event = threading.Event()
        # Signalled when _game_battle_alive transitions False → True.
        # The main loop waits on this event to restart the mission immediately.
        self.alive_event = threading.Event()
        # Instrumentation for the GAME_STARTING health probe (2026-08-05): how many
        # attempts, when the scan armed, and when a raw value first appeared. These
        # answer "how early is HEALTH readable after Good Luck", which no existing
        # measurement covers.
        self._starting_scan_attempts = 0
        self._starting_scan_armed_ts = 0.0
        self._starting_probe_last_ts = 0.0
        self._starting_probe_running = False
        self._starting_probe_interval_s = float(
            config.get("mission", {}).get("starting_health_probe_interval_s", 0.75))
        self._starting_scan_first_ts = 0.0
        self._starting_scan_first_raw_ts = 0.0
        # ADR 189: the probe's check-and-set of _starting_probe_running is shared by
        # the main loop's analyze_frame and the starting loop's own frames.
        self._starting_probe_gate = threading.Lock()
        # ADR 189: probes in a row that read speed and altitude but no health.
        self._starting_telemetry_streak = 0
        # ADR 196 D6: the HUD read during a GAME_LOBBY blackout.
        self._lobby_hud_gate = threading.Lock()
        self._lobby_hud_last_ts = 0.0
        self._lobby_hud_streak = 0
        # ADR 189: set when a probe since the last arm confirmed the HUD. Fresh
        # per arm, unlike _game_battle_alive, which can carry the last round's
        # value into GAME_STARTING (the reason ADR 032 gated its poll at 10 s).
        self._starting_battle_confirmed = threading.Event()
        # Set by _start_game_starting_loop after the 10-second gate to enable the
        # GAME_STARTING health-only OCR scan (ADR 032 battle-alive fallback).
        self._game_starting_health_scan_enabled = threading.Event()
        # Last (health, alive) pair actually logged, so unchanged readings
        # don't reprint every tick -- Health/Ammo were the majority of console
        # output with nothing new to show.
        self._last_logged_health = None

        # Ammo sub-state (GAME_BATTLE only)
        self._ammo_flares: "int | None" = None   # Last known flare count from OCR
        self._ammo_missiles: "int | None" = None  # Last known missile count from OCR
        # ADR 152 D2: one step per stored missile read. The pursuit loop polls the
        # count several times per OCR cycle and must not confirm one read as three.
        self._ammo_missiles_read_seq = 0
        self._ammo_lock = threading.Lock()
        self._last_logged_flares = None
        self._last_logged_missiles = None
        # Signalled when flares == 2 (reload needed) or missiles == 0 (end mission).
        self.low_flares_event = threading.Event()
        self.no_missiles_event = threading.Event()

        # Afterburner fuel sub-state (GAME_BATTLE only, ADR 075). The FUEL_100
        # crop shows the fuel percentage as bare digits (no '%' symbol);
        # readings outside 0-100 are OCR garbage and rejected.
        _fuel_cfg = config.get("fuel", {})
        self._fuel_pct: "int | None" = None
        self._fuel_ts = 0.0
        self._fuel_lock = threading.Lock()
        self._last_logged_fuel = None
        self._fuel_stale_after_s = float(_fuel_cfg.get("stale_after_s", 6.0))

        # Flight telemetry (GAME_BATTLE only) — speed (MPH) and altitude (feet),
        # read together from the combined ALTITUDE_SPEED crop (ADR 038).
        # ADR 038: plausibility filter + smoothing + rate live in the pure
        # telemetry module; the analyzer only serializes access.
        _telemetry_cfg = config.get("telemetry", {})
        self._telemetry = TelemetryProcessor(_telemetry_cfg)
        self._telemetry_lock = threading.Lock()
        # Non-blocking telemetry OCR (ADR 038 safety rule: never block the
        # main loop on altitude-speed OCR). The in-flight future is harvested
        # by its done-callback the moment its OCR finishes (Code Review 019
        # cycle 38); a new one is submitted only when none is pending and the
        # tick throttle allows.
        self._telemetry_future = None
        # Cycle 38: the frame time of the newest reading in the filter, and the
        # wake-up for the tick that waits on it (main._wait_for_tick_telemetry).
        self._telemetry_landed_frame_ts = 0.0
        self.telemetry_event = threading.Event()
        # Code Review 019 (2026-10-19): the mode and map the matchmaking panel
        # shows, read once per matchmaking (note_matchmaking_frame).
        self.match_mode: "str | None" = None
        self.match_map: "str | None" = None
        self._match_map_reads = 0
        self._match_map_last_read_ts = 0.0
        self._last_telemetry_ocr_s = 0.0   # for the pass timing log
        # Capture timestamp of the frame behind the in-flight future. Rates
        # must be derived from frame times, not harvest times — the async
        # harvest lands one to two ticks after capture, and rate computed on
        # harvest clocks produced physically impossible values (descent rate
        # exceeding total speed, session 2026-07-28).
        self._telemetry_frame_ts = 0.0
        self._telemetry_tick_counter = 0
        self._telemetry_every_n_ticks = max(1, int(_telemetry_cfg.get("ocr_every_n_ticks", 2)))
        # ADR 225 (shadow): the glyph-template reader reads every crop the OCR
        # reads, on the same pool thread once the OCR is done, and logs how the
        # two compare. Nothing reads its values.
        self._glyph_shadow = None
        if _telemetry_cfg.get("glyph_shadow", schema_default("telemetry.glyph_shadow")):
            try:
                from .hud_digits import GlyphShadow
                shadow = GlyphShadow(on_disagree=self._save_glyph_disagreement)
                self._glyph_shadow = shadow if shadow.ready else None
            except Exception as exc:  # noqa: BLE001 - a shadow never stops the analyzer
                log_suppressed(logger, "hud_glyph_shadow_init", exc)

        # Static frame detection: two consecutive identical incoming_region frames → GAME_END

        # Thread pool executor for parallel OCR processing
        # Use 3 workers: one each for respawn, incoming, and click_to detection
        self._ocr_executor = None
        self._ocr_executor_initialized = False
        self._background_ocr_frame = None
        self._background_ocr_frame_ts = 0.0   # ADR 096: capture time of that frame
        self._background_ocr_pending_frame = None   # (frame, capture time) parked while a pass runs
        self._background_ocr_running = False
        self._background_ocr_thread = None  # Still use a thread to coordinate async results
        self._background_ocr_lock = threading.Lock()
        self._background_ocr_stop = threading.Event()
        self._last_battle_event_ts = 0.0

        # Fallback HSV detection (if OCR unavailable)
        self.respawn_text_hsv_lower = np.array(
            respawn_cfg.get("text_hsv_lower", [0, 0, 180]),
            dtype=np.uint8
        )
        self.respawn_text_hsv_upper = np.array(
            respawn_cfg.get("text_hsv_upper", [180, 50, 255]),
            dtype=np.uint8
        )

        debug_cfg = config.get("debug", {})
        self.debug = debug_cfg.get("show_window", False)
        self.show_grid_highlighted = debug_cfg.get("show_grid_highlighted", False)

        # Debug output directory for OCR preprocessing images
        debug_output_dir = debug_cfg.get("debug_output_dir", "tests/test-output")
        self.debug_output_dir = Path(debug_output_dir)
        if not self.debug_output_dir.exists():
            self.debug_output_dir.mkdir(parents=True, exist_ok=True)


    @property
    def ocr_executor(self):
        """Lazy initialization of ThreadPoolExecutor for parallel OCR."""
        if self._shutting_down:
            return None
        if self._ocr_executor is None and easyocr and not self._ocr_executor_initialized:
            if not self._background_ocr_lock.acquire(timeout=1.0):
                return None
            try:
                if self._ocr_executor is None and not self._ocr_executor_initialized:
                    try:
                        # ADR 253: sized at init, where the size is logged.
                        self._ocr_executor = ThreadPoolExecutor(max_workers=self._ocr_pool.workers)
                        self._ocr_executor_initialized = True
                        for _ in range(self._ocr_pool.workers):
                            self._ocr_executor.submit(_get_thread_ocr_reader)
                        logger.debug("OCR worker pre-warm submitted (one task a worker)")
                    except Exception as e:
                        if _is_shutdown_runtime_error(e) or self._shutting_down:
                            logger.debug("ThreadPoolExecutor init skipped during shutdown: %s", e)
                        else:
                            logger.error("Failed to initialize ThreadPoolExecutor: %s", e)
                        self._ocr_executor_initialized = True
                        return None
            finally:
                if self._background_ocr_lock.locked():
                    self._background_ocr_lock.release()
        return self._ocr_executor

    def run_ocr(self, fn, *args, timeout: float = 10.0):
        """Run ``fn(reader, *args)`` on one of the OCR pool's threads, with that
        thread's EasyOCR reader, and return its result. None without a pool or a
        reader, on a timeout or when ``fn`` raises. Blocks: call it off the main
        loop (Code Review 019 cycle 19, the kill card reader). The pool's readers
        are reused: a reader of its own costs about 300 MB (Performance 008)."""
        executor = self.ocr_executor
        if executor is None:
            return None

        def _job():
            reader = _get_thread_ocr_reader()
            return None if reader is None else fn(reader, *args)

        try:
            return executor.submit(_job).result(timeout=timeout)
        except Exception:
            logger.debug("Analyzer: run_ocr(%s) failed", getattr(fn, "__name__", fn),
                         exc_info=True)
            return None

    def _trigger(self, trigger_name: str) -> bool:
        """Thread-safe FSM trigger dispatch. Returns False on invalid transitions.

        State mutation remains protected by _state_lock, but external side effects
        (mission cancel, starting-loop kickoff) are deferred until after the lock
        is released to avoid long critical sections.
        """
        post_callbacks = []
        hook_events: list = []
        with self._state_lock:
            fn = getattr(self, trigger_name, None)
            if fn is None:
                logger.error("FSM: unknown trigger '%s'", trigger_name)
                return False

            prev_state = self.game_state
            self._trigger_ctx.deferred = hook_events
            try:
                transitioned = bool(fn())
            except MachineError as e:
                logger.warning("FSM: ignored invalid trigger '%s' from state %s: %s",
                               trigger_name, self.game_state, e)
                return False
            finally:
                self._trigger_ctx.deferred = None

            next_state = self.game_state
            if transitioned and next_state != prev_state:
                if next_state in (GameState.GAME_LOBBY, GameState.GAME_BATTLE_MANUAL):
                    post_callbacks.append(GameEvent.CANCEL_MISSION)
                if next_state == GameState.GAME_STARTING:
                    post_callbacks.append(GameEvent.START_GAME_STARTING_LOOP)

        # CR-019-03: events the on_enter_* hooks raised, now outside the lock
        # and in the order they were raised — first, as they ran first before.
        for event in hook_events:
            self.emit(event)

        # Deferred until the state lock is released: side effects must not run
        # inside the critical section (unchanged ADR 039 ordering).
        for event in post_callbacks:
            self.emit(event)

        if transitioned and next_state != prev_state:
            self.emit(GameEvent.FSM_TRANSITION,
                      trigger_name, prev_state.name, next_state.name, time.time())
        return transitioned

    # ------------------------------------------------------------------
    # Orchestration public API (ADR 039, mechanism revised by ADR 060 Phase 1)
    # ------------------------------------------------------------------

    def subscribe(self, event: GameEvent, callback, *, name: str, replace: bool = False) -> None:
        """Register `callback` for `event` under a unique `name`.

        Unlike the single-slot setters this replaces, several subscribers may
        share one event — FSM_TRANSITION fans out to replay assertions, live
        capture, and mission stats simultaneously instead of the three being
        mutually exclusive.

        Raises TypeError for a non-GameEvent, and ValueError when `name` is
        already registered for this event unless `replace=True` — a silent
        overwrite is the failure mode this registry exists to prevent.
        """
        if not isinstance(event, GameEvent):
            raise TypeError(f"event must be a GameEvent, got {type(event).__name__}")
        if not callable(callback):
            raise TypeError(f"callback for {event.name} is not callable")
        with self._subscribers_lock:
            subs = self._subscribers.setdefault(event, [])
            for i, (existing, _) in enumerate(subs):
                if existing == name:
                    if not replace:
                        raise ValueError(
                            f"subscriber {name!r} already registered for {event.name}")
                    subs[i] = (name, callback)
                    return
            subs.append((name, callback))
        logger.debug("Event registry: %r subscribed to %s", name, event.name)

    def unsubscribe(self, event: GameEvent, *, name: str) -> bool:
        """Remove a subscriber. Returns True when one was removed."""
        with self._subscribers_lock:
            subs = self._subscribers.get(event, [])
            for i, (existing, _) in enumerate(subs):
                if existing == name:
                    del subs[i]
                    return True
        return False

    def has_subscribers(self, event: GameEvent) -> bool:
        with self._subscribers_lock:
            return bool(self._subscribers.get(event))

    def emit(self, event: GameEvent, *args) -> None:
        """Dispatch `args` to every subscriber of `event`.

        Each callback is isolated: one raising does not prevent the others from
        running (the try/except that was copy-pasted at every former `_on_*`
        call site now lives here only). Dispatch happens on a snapshot taken
        outside the registration lock, so callbacks may subscribe or emit.
        """
        with self._subscribers_lock:
            subs = list(self._subscribers.get(event, ()))
        for name, callback in subs:
            try:
                callback(*args)
            except Exception:
                logger.exception("Event %s: subscriber %r failed", event.name, name)

    def set_controller(self, controller) -> None:
        """ADR 140: wire a Controller reference in, late-bound from main.py
        after both objects exist — mirrors Controller.set_target_tracker's
        shape. Only used to read padlock_state() for the telemetry log line
        in _harvest_telemetry_future; not a general two-way dependency.
        """
        self._controller = controller

    def wake_lobby_scan(self) -> None:
        """Start the lobby quick-scan's next cycle now instead of at its next
        one-second tick. The operator's Enter that ends lobby manual calls it,
        so PLAY/READY is read and clicked within one OCR batch (about 0.3 s)
        rather than up to 1.3 s later.
        """
        self._lobby_quick_scan_wake.set()

    def offer_lobby_frame(self, frame, clear_retry: bool = False) -> None:
        """ADR 209: hand the lobby scan a frame that shows the lobby and start
        its next cycle now. The click-through calls it once a fresh frame shows
        a lit PLAY or READY, so it is clicked on that frame instead of on the
        main loop's next one, up to 1.5 s older. The click itself, and every
        rule that can hold it back, stay in the lobby scan.

        `clear_retry` lifts the 10 s retry hold after a PLAY/READY click: the
        operator's 'n' asks for a click now, and a click held back because an
        earlier one was lost is the case it is pressed for (2026-12-06 08:25)."""
        with self._click_to_frame_lock:
            self._click_to_latest_frame = frame
            self._click_to_frame_ts = time.time()
        if clear_retry:
            self._last_lobby_play_click_ts = 0.0
        self._lobby_quick_scan_wake.set()

    def claim_lobby_click(self) -> bool:
        """Take the next PLAY/READY click, unless one was made in the last 10 s.

        PLAY/READY toggles, so two clicks a second or two apart undo each
        other. After an accepted invite, main's READY click and the lobby
        quick-scan's both fired in 7 of 13 accepts from 2026-11-11 to
        2026-11-19 (one to three seconds apart, in either order), and 6 of
        the 7 sat un-readied until the GAME_WAITING missed-click re-click
        about 13 s later. A True return stamps the quick-scan's cooldown, so
        the quick-scan does not click on top of the caller.
        """
        if time.time() - self._last_lobby_play_click_ts < LOBBY_PLAY_RETRY_S:
            return False
        self._last_lobby_play_click_ts = time.time()
        self._join_refused_ts = 0.0   # ADR 196 D8: a new click, not yet refused
        return True

    def note_battle_event(self) -> None:
        """A mission started, so the aircraft is in battle now.

        CR-018-15: replaces the controller writing _last_battle_event_ts.
        """
        self._last_battle_event_ts = time.time()

    def trigger_event(self, name: str) -> bool:
        """Dispatch an FSM trigger via the thread-safe trigger wrapper."""
        return self._trigger(name)

    def get_ammo_missiles(self):
        """Return the latest missile count snapshot."""
        if not self._ammo_lock.acquire(timeout=1.0):
            logger.warning("get_ammo_missiles: _ammo_lock timeout — returning stale/no value")
            return None
        try:
            return self._ammo_missiles
        finally:
            if self._ammo_lock.locked():
                self._ammo_lock.release()

    def get_ammo_missiles_read_seq(self):
        """Return how many missile counts OCR has stored (ADR 152 D2).

        Unchanged between two calls means get_ammo_missiles() is still
        returning the same read, not a second read that agrees with it.
        """
        if not self._ammo_lock.acquire(timeout=1.0):
            logger.warning("get_ammo_missiles_read_seq: _ammo_lock timeout — returning no value")
            return None
        try:
            return self._ammo_missiles_read_seq
        finally:
            if self._ammo_lock.locked():
                self._ammo_lock.release()

    def get_ammo_flares(self):
        """Return the latest flare count snapshot."""
        if not self._ammo_lock.acquire(timeout=1.0):
            logger.warning("get_ammo_flares: _ammo_lock timeout — returning stale/no value")
            return None
        try:
            return self._ammo_flares
        finally:
            if self._ammo_lock.locked():
                self._ammo_lock.release()

    def get_health(self):
        """Return the latest health snapshot (HLDD 005 fix, 2026-09-21).

        Added so Controller's eject heatdive loop can feed HudRenderer the
        same health figure TrackingHudHandler.tick() already reads via
        game_state.get("health") — that dict isn't available inside
        Controller, so this is a direct accessor instead, matching
        get_ammo_missiles/get_ammo_flares's own shape and lock.
        """
        with self._health_lock:
            return self._health

    def _process_fuel_reading(self, value: "int | None"):
        """Range-gate and store one afterburner-fuel OCR reading (ADR 075).

        The FUEL_100 crop shows 0-100 bare digits; anything outside that range
        is an OCR misread (digit bleed from neighbouring HUD text) and must
        not enter the cache — a garbage 8100 read as "plenty of fuel" would
        keep the burner held through a genuinely empty tank.
        """
        if value is None:
            return
        if not (0 <= value <= 100):
            logger.debug("Analyzer: fuel reading %d outside 0-100 — rejected", value)
            return
        with self._fuel_lock:
            self._fuel_pct = value
            self._fuel_ts = time.time()
        if value != self._last_logged_fuel:
            logger.debug("Afterburner fuel: %d%%", value)
            self._last_logged_fuel = value

    def special_weapon_ready(self) -> "bool | None":
        """ADR 173: True while the special weapon's ring is lit, False when it is
        not, None with no fresh read (outside battle, or no SPECIAL_WEAPON crop)."""
        return self._special_weapon.ready()

    def special_weapon_charge(self) -> "int | None":
        """ADR 199: the special weapon ring's lit sectors (its charge level), None
        with no fresh read."""
        return self._special_weapon.charge()

    def note_special_weapon_press(self) -> None:
        """The special weapon was pressed (ADR 173), for the reader's capture."""
        self._special_weapon.note_press()

    def gun_hot(self) -> "bool | None":
        """True while the gun heat bar is at `gun_heat_at` (0.8) or more, or red
        (overheated); False when not; None with no fresh read (ADR 173 D2b)."""
        return self._gun_heat.hot()

    def _submit_weapon_name(self, executor, full_frame) -> None:
        """Start a read of the selected weapon's name when none is in flight
        (ADR 180 D1). Like the telemetry pass, nothing waits on it: its
        done-callback puts the name in the reader."""
        if (self._weapon_name is None or self._weapon_name_future is not None
                or "WEAPON_NAME" not in self.crops):
            return
        crop = get_crop(full_frame, *self.crops["WEAPON_NAME"][:4])
        fut = executor.submit(_process_weapon_name_region, crop)
        self._weapon_name_future = fut
        fut.add_done_callback(self._on_weapon_name_done)

    def _on_weapon_name_done(self, fut) -> None:
        self._weapon_name_future = None
        try:
            if not fut.cancelled():
                text = fut.result()
                self._weapon_name.note_text(text)
                if self._panel_watch.note_weapon_name(
                        text, classify(text or "", self._weapon_classes)[0]):
                    self._note_panel_silent("WEAPON_NAME")
        except Exception as exc:
            logger.debug("Analyzer: weapon name read failed: %s", exc)

    def selected_weapon(self) -> "SelectedWeapon | None":
        """The selected weapon (name, class, fire mode) read off the weapon panel,
        while fresh; None otherwise (ADR 180 D1)."""
        return None if self._weapon_name is None else self._weapon_name.selected()

    def special_weapon_glyph(self) -> "str | None":
        """The ability glyph in the special weapon's ring: 'refuel', 'other', or None
        before two lit reads agree (operator, 2026-11-15)."""
        return self._special_weapon.glyph()

    def get_afterburner_fuel_reading(self) -> "tuple[int | None, float]":
        """(percentage, time it was read): the same reading and staleness as
        get_afterburner_fuel_pct, with its time, so a caller can count readings
        rather than calls. (None, 0.0) when unknown or stale."""
        if not self._fuel_lock.acquire(timeout=1.0):
            logger.warning("get_afterburner_fuel_reading: _fuel_lock timeout")
            return None, 0.0
        try:
            if self._fuel_pct is None or time.time() - self._fuel_ts > self._fuel_stale_after_s:
                return None, 0.0
            return self._fuel_pct, self._fuel_ts
        finally:
            if self._fuel_lock.locked():
                self._fuel_lock.release()

    def get_afterburner_fuel_pct(self) -> "int | None":
        """Latest afterburner fuel percentage, or None when unknown/stale.

        Staleness matters here more than for ammo: fuel changes continuously
        while the burner is held, so a reading older than ``stale_after_s``
        says nothing about the current tank and must not gate the burner.
        """
        if not self._fuel_lock.acquire(timeout=1.0):
            logger.warning("get_afterburner_fuel_pct: _fuel_lock timeout — returning None")
            return None
        try:
            if self._fuel_pct is None:
                return None
            if time.time() - self._fuel_ts > self._fuel_stale_after_s:
                return None
            return self._fuel_pct
        finally:
            if self._fuel_lock.locked():
                self._fuel_lock.release()

    def _submit_telemetry(self, executor, telemetry_frame) -> None:
        """Start a telemetry OCR pass on this frame, harvested when it finishes.

        Code Review 019 cycle 38: the pass used to be harvested at the start of
        the next background pass, 1.5 s after its frame, so every climb trigger
        acted on a frame 1.54 s old (median of 409, 2026-10-18/19) while the
        OCR itself took 0.41 s. The done-callback puts the reading in the
        filter the moment it exists. Nothing waits on it here (ADR 038).
        """
        self._telemetry_frame_ts = time.time()
        fut = executor.submit(_process_telemetry_region, telemetry_frame)
        self._telemetry_future = fut
        fut.add_done_callback(self._on_telemetry_done)
        if self._glyph_shadow is not None:
            # After the harvest, so the reading reaches the filter first.
            fut.add_done_callback(
                lambda f, crop=telemetry_frame: self._glyph_shadow_compare(f, crop))

    _GLYPH_SAVES_PER_SESSION = 40
    _glyph_saves = 0

    def _save_glyph_disagreement(self, crop, glyph, ocr) -> None:
        """ADR 225: save a crop the glyph reader and the OCR read differently,
        named by both readings, at most 40 a session, under the capture budget."""
        if self._glyph_saves >= self._GLYPH_SAVES_PER_SESSION:
            return
        self._glyph_saves += 1
        from . import capture_budget
        out = Path("test_screenshots/hud_digits")
        if not capture_budget.admit(out, "HUDDIGITS disagreement"):
            return
        out.mkdir(parents=True, exist_ok=True)
        name = "%s_glyph%s_%s_ocr%s_%s.png" % (
            time.strftime("%Y%m%d_%H%M%S"), *glyph, *ocr)
        cv2.imwrite(str(out / name), crop)

    def _glyph_shadow_compare(self, fut, crop) -> None:
        """ADR 225: the glyph reader on the crop this OCR pass read."""
        shadow = self._glyph_shadow
        if shadow is None or fut.cancelled() or fut.exception(timeout=0) is not None:
            return
        try:
            speed, altitude, _ocr_s = fut.result(timeout=0)
            shadow.compare(crop, speed, altitude)
        except Exception as exc:  # noqa: BLE001 - a shadow never stops the analyzer
            log_suppressed(logger, "hud_glyph_shadow", exc)

    def _on_telemetry_done(self, fut) -> None:
        """Done-callback of a telemetry OCR pass: harvest it now."""
        try:
            self._harvest_telemetry_future(fut)
        except Exception:
            logger.exception("Analyzer: telemetry harvest failed")

    def telemetry_landed_since(self, since_ts: float) -> bool:
        """True once a reading of a frame grabbed at or after ``since_ts`` is in
        the filter (cycle 38)."""
        return self._telemetry_landed_frame_ts >= since_ts

    def telemetry_in_flight_since(self, since_ts: float) -> bool:
        """True while a telemetry OCR pass runs on a frame grabbed at or after
        ``since_ts`` (cycle 38)."""
        return (self._telemetry_future is not None
                and self._telemetry_frame_ts >= since_ts)

    _MATCH_MAP_MAX_READS = 3
    _MATCH_MAP_RETRY_S = 2.0

    def note_matchmaking_frame(self, frame) -> None:
        """Read the mode and map off the matchmaking panel (Code Review 019).

        Called each tick in GAME_WAITING. One background OCR at a time, up to
        three a matchmaking until a map is read; nothing waits on it. Logs
        ``MATCH: mode=... map=...`` once, so each match's crashes can be put
        against its map (the JA37's unwarned crashes of 2026-10-19 flew level
        into ground 1,000 to 1,600 m high, which no sea-level floor sees).
        """
        if (self.match_map is not None or frame is None
                or self._match_map_reads >= self._MATCH_MAP_MAX_READS
                or "MATCH_MAP" not in self.crops):
            return
        now = time.time()
        if now - self._match_map_last_read_ts < self._MATCH_MAP_RETRY_S:
            return
        executor = self.ocr_executor
        if executor is None:
            return
        self._match_map_reads += 1
        self._match_map_last_read_ts = now
        fut = executor.submit(_read_text_lines,
                              _crop_for_ocr(frame, self.crops["MATCH_MAP"][:4]))
        fut.add_done_callback(self._on_match_map_read)

    def _on_match_map_read(self, fut) -> None:
        try:
            lines = fut.result()
        except Exception:
            logger.debug("Analyzer: matchmaking panel read failed", exc_info=True)
            return
        mode, name = _mode_and_map(lines)
        if name is None:
            logger.debug("Analyzer: matchmaking panel read no text (attempt %d)",
                         self._match_map_reads)
            return
        self.match_mode, self.match_map = mode, name
        logger.info("MATCH: mode=%s map=%s", mode or "n/a", name)

    def _harvest_telemetry_future(self, fut=None) -> float:
        """Collect a finished telemetry OCR pass without blocking (ADR 038).

        ``fut`` is the pass its done-callback finished (cycle 38); without it,
        the pass in flight. Returns the harvested pass's OCR seconds, or 0.0
        when nothing was ready or the pass is no longer the one in flight: a
        reset (respawn, battle entry) drops it under the telemetry lock, because
        its frame shows the aircraft before the discontinuity. The filter
        timestamps the reading with its frame's capture time, so rate
        derivation stays on one consistent clock.
        """
        if fut is None:
            fut = self._telemetry_future
        if fut is None or not fut.done():
            return 0.0
        try:
            speed_value, altitude_value, telemetry_ocr_time = fut.result(timeout=1)
        except Exception:
            if not fut.cancelled():   # cleanup() cancels the passes still queued
                logger.exception("Analyzer: telemetry OCR pass failed")
            with self._telemetry_lock:
                if self._telemetry_future is fut:
                    self._telemetry_future = None
            return 0.0
        with self._telemetry_lock:
            if self._telemetry_future is not fut:
                return 0.0   # dropped by a reset, or already harvested
            # Timestamp readings with the frame's capture time so rates reflect
            # real Δaltitude/Δframe-time; signal age then honestly includes the
            # OCR latency.
            _frame_ts = self._telemetry_frame_ts or time.time()
            if any(starting_telemetry_plausible(speed_value, altitude_value)):
                self._hud_telemetry_ts = time.time()      # ADR 195
            rejected_before = self._telemetry.rejected_total
            self._telemetry.update(speed_value, altitude_value, _frame_ts)
            rejected_after = self._telemetry.rejected_total
            snap = self._telemetry.snapshot(_frame_ts)
            # Landed before the future clears: a waiter that sees nothing in
            # flight then always sees this reading (main._wait_for_tick_telemetry).
            self._telemetry_landed_frame_ts = _frame_ts
            self._telemetry_future = None
        self.telemetry_event.set()
        self._last_telemetry_ocr_s = telemetry_ocr_time
        if self._tracker:
            self._tracker.record_ocr_crop("telemetry", telemetry_ocr_time)
        if rejected_after > rejected_before:
            logger.warning(
                "Analyzer: telemetry plausibility filter rejected reading "
                "(speed_raw=%s altitude_raw=%s, total_rejected=%d)",
                speed_value, altitude_value, rejected_after)
        if speed_value is not None or altitude_value is not None:
            angle = snap.pitch_angle_deg()
            if angle is not None:
                band = pitch_band_from_angle_deg(angle)
                nose = f"{angle:+.0f}\N{DEGREE SIGN} ({band})"
            else:
                nose = "n/a"
            # ADR 140: padlock_state() is Controller-owned tri-state — None
            # means Unknown (no positive "on" detector exists yet, D4/
            # Non-Goal 1), so it must print distinctly from both ON and OFF
            # rather than being coerced into one of them.
            padlock_state = (self._controller.padlock_state()
                             if self._controller is not None else None)
            padlock_label = ("ON" if padlock_state is True
                             else "OFF" if padlock_state is False
                             else "UNKNOWN")
            logger.info("\033[93mPADLOCK: %s | Altitude: %s | Speed: %s | Nose: %s\033[0m",
                        padlock_label, altitude_value, speed_value, nose)
            self._update_nose_direction(snap)
        return telemetry_ocr_time

    def _update_nose_direction(self, snap) -> None:
        """Track NOSE_UP / NOSE_DOWN from the altitude rate. ADR 123.

        A DEADBAND, and the last known value is held inside it. Level flight
        has an altitude rate that jitters around zero, and a direction that
        flips every tick is not a direction — the consumer acts on it once, at
        an instant it did not choose.
        """
        try:
            rate = snap.altitude.rate if snap.altitude_fresh() else None
        except Exception:
            rate = None
        if rate is None:
            return
        if rate > self._nose_direction_deadband_mps:
            self._nose_direction = NOSE_UP
        elif rate < -self._nose_direction_deadband_mps:
            self._nose_direction = NOSE_DOWN
        # Inside the deadband the previous direction stands.

    def nose_direction(self) -> str:
        """NOSE_UP, NOSE_DOWN or NOSE_UNKNOWN. ADR 123."""
        return self._nose_direction

    def get_telemetry(self):
        """Return one atomic TelemetrySnapshot (speed + altitude + rates).

        Single accessor by design: consumers divide altitude rate by speed for
        nose-direction estimation, so the pair must come from the same cycle —
        separate getters could return a torn pair (ADR 038). Returns None on
        lock timeout.
        """
        if not self._telemetry_lock.acquire(timeout=1.0):
            logger.warning("get_telemetry: _telemetry_lock timeout — returning no snapshot")
            return None
        try:
            return self._telemetry.snapshot(time.time())
        finally:
            if self._telemetry_lock.locked():
                self._telemetry_lock.release()

    def get_respawn_cache_result(self):
        """Return the cached respawn tuple (is_respawning, confidence, method)."""
        with self._ocr_cache_lock:
            return self._ocr_cache['result']

    def get_incoming_cache_result(self):
        """Return the cached incoming tuple (is_incoming, confidence, method)."""
        with self._incoming_cache_lock:
            return self._incoming_cache['result']

    def get_incoming_cache_timestamp(self) -> float:
        """Return timestamp for the latest incoming cache update."""
        with self._incoming_cache_lock:
            return self._incoming_cache['timestamp']

    def incoming_is_lock_warning(self) -> bool:
        """ADR 201: True when the cached detection is LOCK WARNING, not INCOMING.
        It raises the alert (the flare roll, ADR 184) but drops no flares."""
        with self._incoming_cache_lock:
            return bool(self._incoming_cache.get('lock_warning', False))

    def incoming_last_seen_ts(self) -> float:
        """When a detection pass last saw the incoming warning (LOCK WARNING and
        the rest), including passes the debounce reports as no alert; 0.0 if never.
        The flare roll holds until this is flare_roll_after_s old (operator,
        2026-11-16)."""
        with self._incoming_cache_lock:
            return self._incoming_last_seen_ts

    def get_incoming_latency_marks(self) -> "tuple[float, float, float]":
        """(frame_ts, pass_start_ts, detect_done_ts) for the cached result (ADR 096).

        Splits what the `reaction` metric bundles: detection duration versus the
        wait for the tick handler to pick the result up. Zeros mean the marks
        predate this instrumentation or no detection has run yet.
        """
        with self._incoming_cache_lock:
            return (self._incoming_cache.get('frame_ts', 0.0),
                    self._incoming_cache['timestamp'],
                    self._incoming_cache.get('detect_done_ts', 0.0))

    def ocr_queue_depth(self) -> "int | None":
        """Work queued but not yet started in the OCR pool (Performance 008).

        Pool saturation is the mechanism FUTURE 001 item 5 predicted and the
        2026-08-14 soak measured indirectly (0.1 s polls stretched to 2-3.5 s).
        Sampling the depth makes it a first-class observation. Returns None
        when the pool has not been created or the attribute is unavailable —
        this is a diagnostic, never a correctness dependency.
        """
        executor = self._ocr_executor
        if executor is None:
            return None
        try:
            return executor._work_queue.qsize()
        except Exception:
            return None

    def get_click_to_cache_result(self):
        """Return the cached click-to tuple (detected, confidence, method)."""
        with self._click_to_cache_lock:
            return self._click_to_cache['result']

    def get_click_to_cache_timestamp(self) -> float:
        """Return timestamp for the latest click-to cache update."""
        with self._click_to_cache_lock:
            return self._click_to_cache['timestamp']

    def capture_waiting_cancel_baseline(self, frame) -> bool:
        """Capture/refresh GAME_WAITING fallback baseline from the CANCEL crop.

        Returns True when a baseline was successfully captured.
        """
        if "CANCEL" not in self.crops:
            return False
        try:
            cancel_crop = get_crop(frame, *self.crops["CANCEL"][:4])
            gray = cv2.cvtColor(cancel_crop, cv2.COLOR_BGR2GRAY)
            with self._waiting_cancel_baseline_lock:
                self._waiting_cancel_baseline_gray = gray
                self._waiting_cancel_baseline_shape = gray.shape
            return True
        except Exception as e:
            logger.debug("Analyzer: waiting baseline capture failed: %s", e)
            return False

    def compute_waiting_cancel_diff(self, frame) -> "float | None":
        """Compute normalized mean absolute diff against CANCEL baseline.

        Returns None when baseline is missing or invalid for current crop shape.
        """
        if "CANCEL" not in self.crops:
            return None
        try:
            cancel_crop = get_crop(frame, *self.crops["CANCEL"][:4])
            gray = cv2.cvtColor(cancel_crop, cv2.COLOR_BGR2GRAY)
        except Exception as e:
            logger.debug("Analyzer: waiting diff crop failed: %s", e)
            return None

        with self._waiting_cancel_baseline_lock:
            baseline = self._waiting_cancel_baseline_gray
            baseline_shape = self._waiting_cancel_baseline_shape
            if baseline is None or baseline_shape is None:
                return None
            if gray.shape != baseline_shape:
                # Invalidate baseline on shape change; recapture in GAME_LOBBY.
                self._waiting_cancel_baseline_gray = None
                self._waiting_cancel_baseline_shape = None
                logger.debug(
                    "Analyzer: waiting baseline invalidated due to shape change (%s -> %s)",
                    baseline_shape,
                    gray.shape,
                )
                return None

        diff = cv2.absdiff(gray, baseline)
        return float(np.mean(diff) / 255.0)

    def inject_respawn_ocr_result(self, detected: bool, confidence: float, method: str = "ocr") -> None:
        """Testing helper to inject a respawn OCR cache result."""
        with self._ocr_cache_lock:
            self._ocr_cache['result'] = (bool(detected), float(confidence), method)
            self._ocr_cache['timestamp'] = time.time()

    # ------------------------------------------------------------------
    # FSM entry hooks — called automatically by transitions on state entry
    # ------------------------------------------------------------------

    def on_enter_GAME_LOBBY(self):
        # A click from the last 10 s still owns the button: on 2026-11-19 18:33
        # GAME_UNKNOWN → GAME_LOBBY, 0.8 s after the invite's click, wiped its
        # stamp and the quick-scan clicked again 1.6 s later (ADR 196 D3).
        if time.time() - self._last_lobby_play_click_ts >= LOBBY_PLAY_RETRY_S:
            self._last_lobby_play_click_ts = 0.0
        # The next matchmaking reads its own mode and map.
        self.match_mode = self.match_map = None
        self._match_map_reads = 0
        self._match_map_last_read_ts = 0.0
        with self._health_lock:
            self._health_window.clear()
            self._health_ceiling = None
        self._health_raw_window.clear()
        with self._telemetry_lock:
            self._telemetry.reset()
        # The background OCR loop does not spin outside battle states, so its
        # non-battle-branch mark clear never runs — clear here instead. A mark
        # carried across the lobby fired on the next battle's first health read
        # (observed 2026-08-01 10:01 session: weak fires with dead_for 84-117s).
        self._shadow_clear_mark()

    def on_enter_GAME_UNKNOWN(self):
        self._unknown_candidate_state = None
        self._unknown_candidate_count = 0

    def on_enter_GAME_STARTING(self):
        pass

    def on_enter_GAME_BATTLE(self):
        # ADR 195: each battle gets the full no-telemetry span before its HUD
        # can be called lost.
        self._hud_telemetry_ts = time.time()
        self._battle_play_streak = 0
        self._panel_silent_ts.clear()
        with self._health_lock:
            self._health_no_digits_since = 0.0
            self._health_window.clear()
            self._health_ceiling = None
            if self._health is not None and self._health >= 1:
                self.alive_event.set()
        with self._telemetry_lock:
            self._telemetry.reset()
            # Drop any in-flight OCR from the previous battle so its stale frame
            # cannot seed the freshly reset filter when battle resumes. Under the
            # lock: the pass's done-callback claims it under the same lock.
            self._telemetry_future = None
        # A battle is the proof a squad lobby works; its clocks start over. The
        # UNREADY dwell too: no lobby scan runs in battle to clear it, so on
        # 2026-10-23 15:38 a READY that started a battle 9 s later left it
        # running, and the next lobby left the squad 12 s after the round.
        self._squad_lobby_since = 0.0
        self._unready_since = 0.0

    def reset_health_for_respawn(self):
        """Clear health spike filter after a respawn so full-health readings aren't rejected.

        The spike ceiling is set relative to health at time of death (e.g. ceiling=68 when
        the player died at 28% of 240 max health). Without this reset, the ceiling blocks
        post-respawn full-health readings (240 > 68×1.5=102) indefinitely.
        """
        with self._health_lock:
            self._health_window.clear()
            self._health_ceiling = None
            self._health_no_digits_since = 0.0
            self._game_battle_alive = False
            # ADR 063: pre-respawn raw reads must not help confirm post-respawn
            # values across the discontinuity.
            self._health_raw_window.clear()
            # The cached value is from the PREVIOUS life. Leaving it set let
            # on_enter_GAME_BATTLE (respawn_reset path) re-arm alive_event from
            # pre-death health whenever health OCR missed the 0 during the death
            # animation — silently degrading "restart when health returns" to
            # "restart when the respawn screen clears".
            self._health = None
        # ADR 080: a respawn gap is never a live-flight dropout.
        self._gap_saw_stale_telemetry = True
        # Respawn teleports the aircraft — a legitimate discontinuity the
        # telemetry plausibility filter would otherwise reject for several
        # ticks, so recalibrate it alongside the health filter.
        with self._telemetry_lock:
            self._telemetry.reset()
            # Drop any in-flight telemetry OCR: a pre-respawn frame harvested after
            # this reset would seed the freshly recalibrated filter with pre-death
            # values and delta-reject genuine post-respawn readings for ~9s
            # (mirrors the same guard in on_enter_GAME_BATTLE).
            self._telemetry_future = None
        logger.info("Analyzer: health spike filter reset for respawn")

    def on_enter_GAME_BATTLE_MANUAL(self):
        logger.info("FSM: entering GAME_BATTLE_MANUAL — manual takeover active, auto-restart suppressed")
        # SAF-001: stop every writer and release every key, however takeover was
        # reached. The transition alone leaves tactic holds running in their own
        # threads and keys already pressed still pressed — X holds key state,
        # not this process.
        self._emit_from_hook(GameEvent.MANUAL_TAKEOVER)

    def _emit_from_hook(self, event: GameEvent) -> None:
        """Emit from an on_enter_* hook without holding `_state_lock` (CR-019-03).

        Inside a `_trigger` call the hook runs under the lock, so the event is
        queued and `_trigger` emits it after releasing the lock. Before this,
        the takeover's release_for_manual_takeover — which joins four writer
        threads for up to about 5 s — ran under the lock and stalled every
        other trigger_event caller, the main loop included. A transition made
        outside `_trigger` (no queue on this thread) emits at once, so the
        hook still fires however the state was reached.
        """
        deferred = getattr(self._trigger_ctx, "deferred", None)
        if deferred is None:
            self.emit(event)
        else:
            deferred.append(event)

    def on_enter_GAME_BATTLE_EJECT(self):
        logger.info("FSM: entering GAME_BATTLE_EJECT — eject sequence active")

    def on_enter_GAME_STARTING_STALLED(self):
        logger.warning("FSM: GAME_STARTING → GAME_STARTING_STALLED (Good Luck not detected in time)")

    @property
    def game_state(self) -> GameState:
        """Current high-level game state (read from FSM)."""
        return GameState[self.state]

    @property
    def game_battle_alive(self) -> bool:
        """True when the last health reading during GAME_BATTLE was >= 1."""
        with self._health_lock:
            return self._game_battle_alive

    @property
    def alive_after_observed_death(self) -> bool:
        """True when the most recent alive transition followed an OBSERVED death.

        Observed means health OCR explicitly read a value below 1 (ADR 061) —
        the eject sequence's synthetic health-dead reset and the no-digits
        fallback do not count. Used by the main loop to distinguish a real
        respawn from the spurious eject-start alive transition.
        """
        with self._health_lock:
            return self._alive_after_observed_death

    def _schedule_starting_health_probe(self, frame):
        """Run the armed GAME_STARTING HEALTH probe on a background thread.

        Deliberately separate from the battle OCR path (ADR 032, made reachable
        2026-08-05): it scans HEALTH only, never touches the respawn/incoming
        caches, and returns nothing — so a stale battle respawn result cannot
        leak into GAME_STARTING. Self-throttled; the caller is the per-tick
        analyze_frame.

        @relation(FR-004, scope=function)
        """
        if self._shutting_down or "HEALTH" not in self.crops:
            return
        # Two callers (analyze_frame on the main loop, probe_starting_frame on the
        # starting loop): the throttle and single-flight check must be one step.
        # Non-blocking, so the main loop never waits: a caller that loses the race
        # has nothing to do, since the winner is scheduling a probe right now.
        if not self._starting_probe_gate.acquire(blocking=False):
            return
        try:
            now = time.time()
            if now - self._starting_probe_last_ts < self._starting_probe_interval_s:
                return
            if self._starting_probe_running:
                return
            executor = self.ocr_executor
            if executor is None:
                return
            self._starting_probe_last_ts = now
            self._starting_probe_running = True
        finally:
            if self._starting_probe_gate.locked():
                self._starting_probe_gate.release()

        def _probe():
            try:
                health_frame = get_crop(frame, *self.crops["HEALTH"][:4])
                raw, _ = _process_health_region(health_frame)
                # ADR 189: speed and altitude from the same frame. The HUD draws all
                # three at once, so they cross-check a health read without waiting
                # for a second frame, and stand in for health when sky washes it out.
                speed = altitude = None
                if "ALTITUDE_SPEED" in self.crops:
                    telemetry_frame = get_crop(frame, *self.crops["ALTITUDE_SPEED"][:4])
                    speed, altitude, _ = _process_telemetry_region(telemetry_frame)
                self._starting_scan_attempts += 1
                since_arm = now - (self._starting_scan_armed_ts or now)
                logger.info(
                    "GAME_STARTING health probe #%d (+%.1fs since armed): %s spd=%s alt=%s",
                    self._starting_scan_attempts, since_arm,
                    "no digits" if raw is None else f"raw={raw}", speed, altitude)
                if raw is not None and self._starting_scan_first_raw_ts == 0.0:
                    self._starting_scan_first_raw_ts = time.time()
                verdict = self._starting_hud_verdict(
                    raw, speed, altitude, self._starting_scan_attempts)
                if verdict is None:
                    return
                confirmed, evidence = verdict
                with self._health_lock:
                    prev_alive = self._game_battle_alive
                    if confirmed is not None:
                        self._health = confirmed
                    self._game_battle_alive = True
                    if not prev_alive:
                        self._alive_after_observed_death = self._death_observed
                        self._death_observed = False
                self._starting_battle_confirmed.set()
                logger.info(
                    "\033[92mAnalyzer: HUD confirmed in GAME_STARTING by %s "
                    "(health=%s spd=%s alt=%s, +%.1fs since armed) "
                    "→ game_battle_alive=True\033[0m",
                    evidence, confirmed, speed, altitude, since_arm)
                if not prev_alive:
                    self.alive_event.set()
            except Exception:
                logger.exception("Analyzer: GAME_STARTING health probe failed")
            finally:
                self._starting_probe_running = False

        # Run on the OCR pool, NOT a fresh thread. EasyOCR readers are
        # thread-local (~300 MB of model weights each), so a per-probe thread
        # built and discarded one on every probe: 1,138 probes produced 1,213
        # reader initialisations in the 2026-08-22 02:18 session against a
        # single 13-worker pool. That is ~350 GB of allocate/free churn per
        # session and a prime suspect for the Performance 008 heap growth.
        # The executor was already fetched above as a guard and then unused.
        try:
            executor.submit(_probe)
        except RuntimeError as e:
            # Pool shutting down: drop the probe rather than resurrect a thread.
            self._starting_probe_running = False
            logger.debug("Analyzer: health probe not submitted (%s)", e)

    def _schedule_lobby_hud_probe(self, frame) -> None:
        """Read the battle HUD while GAME_LOBBY is blacked out (ADR 196 D6).

        On 2026-11-19 20:08:47 the ADR 102 recheck sent a squad's GAME_STARTING
        back to GAME_LOBBY about 3 s before the match loaded. The FSM had no way
        from GAME_LOBBY into a battle: the jet sat unflown under a "lobby
        blackout" until the ADR 093 ceiling pressed ESC into the round at
        20:11:02. A dialog blackout never shows a speed or an altitude, so the
        ADR 189 one-frame rule tells the two apart.

        LOBBY_HUD_FRAMES frames in a row with HUD evidence fire cancel_detected
        (GAME_LOBBY → GAME_STARTING); GAME_STARTING's own probe then confirms the
        HUD and starts the mission as on any other start.
        """
        if (self._shutting_down or "HEALTH" not in self.crops
                or "ALTITUDE_SPEED" not in self.crops):
            return
        executor = self.ocr_executor
        if executor is None or not self._lobby_hud_gate.acquire(blocking=False):
            return
        now = time.time()
        if now - self._lobby_hud_last_ts < LOBBY_HUD_INTERVAL_S:
            self._lobby_hud_gate.release()
            return
        self._lobby_hud_last_ts = now

        def _probe():
            try:
                health, _ = _process_health_region(
                    get_crop(frame, *self.crops["HEALTH"][:4]))
                speed, altitude, _ = _process_telemetry_region(
                    get_crop(frame, *self.crops["ALTITUDE_SPEED"][:4]))
                evidence = battle_hud_evidence(health, speed, altitude)
                if evidence is None or self.game_state != GameState.GAME_LOBBY:
                    self._lobby_hud_streak = 0
                    return
                self._lobby_hud_streak += 1
                logger.info("Lobby blackout: battle HUD read by %s (health=%s spd=%s "
                            "alt=%s, %d/%d)", evidence, health, speed, altitude,
                            self._lobby_hud_streak, LOBBY_HUD_FRAMES)
                if self._lobby_hud_streak >= LOBBY_HUD_FRAMES:
                    self._lobby_hud_streak = 0
                    logger.warning(
                        "\033[93m📋 Lobby blackout %.0fs is a battle — GAME_LOBBY → "
                        "GAME_STARTING so the HUD probe starts the mission "
                        "(ADR 196 D6)\033[0m", self.lobby_blackout_age_s())
                    self._trigger("cancel_detected")
            except Exception:
                logger.exception("Analyzer: lobby HUD probe failed")
            finally:
                if self._lobby_hud_gate.locked():
                    self._lobby_hud_gate.release()

        try:
            executor.submit(_probe)
        except RuntimeError as e:
            if self._lobby_hud_gate.locked():
                self._lobby_hud_gate.release()
            logger.debug("Analyzer: lobby HUD probe not submitted (%s)", e)

    def _starting_hud_verdict(self, raw: "int | None", speed: "int | None",
                              altitude: "int | None",
                              attempt: int = 0) -> "tuple[int | None, str] | None":
        """Whether one probe's reads show the battle HUD: (health, evidence) or None.

        ADR 189. Three ways in, in order:

        1. health+telemetry: health at or above the spawn floor, and a plausible
           speed or altitude in the same frame. One frame suffices: lobby and
           loading screens give the HEALTH crop a digit fragment at most (the
           ADR 102 '7'), never that alongside a speed or an altitude.
        2. (removed, ADR 189 D6) health x2, the ADR 063 recurrence rule alone.
           On 2026-11-18/19 it confirmed 6 starts and 4 of them had no HUD; on
           11-19 07:04:11 it read '95' twice off the lobby after the match
           bounced and launched the mission there.
        3. telemetry xN: speed and altitude both read on
           STARTING_TELEMETRY_ONLY_PROBES probes in a row, with no usable health.
           The health it reports is None: nothing confirmed one.

        Every health read still enters the ADR 063 window, so the battle path's
        confirmation carries on from what the probe saw.
        """
        speed_ok, alt_ok = starting_telemetry_plausible(speed, altitude)
        if speed_ok and alt_ok:
            self._starting_telemetry_streak += 1
        else:
            self._starting_telemetry_streak = 0
        if raw is not None:
            if raw >= STARTING_MIN_CONFIRMED_HEALTH and (speed_ok or alt_ok):
                if raw <= self._health_max_plausible:
                    self._confirm_health_value(raw)
                    return (raw, "health+telemetry")
            # ADR 189 D6: a health read without speed or altitude is not the HUD,
            # whatever recurs; it only feeds the ADR 063 window.
            if raw <= self._health_max_plausible:
                self._confirm_health_value(raw)
            logger.info("GAME_STARTING health probe #%d: raw=%s with no speed or "
                        "altitude — not the HUD (ADR 189 D6)", attempt, raw)
        if self._starting_telemetry_streak >= STARTING_TELEMETRY_ONLY_PROBES:
            return (None, f"telemetry x{self._starting_telemetry_streak}")
        return None

    def _starting_health_verdict(self, raw: int, attempt: int = 0) -> "int | None":
        """The health a GAME_STARTING probe read may launch a mission on, or None.

        ADR 063's recurrence filter first (two of the last three reads agree),
        then the ADR 102 rev 2 floor. The filter tolerates 15, which is wide
        enough for real damage between reads and also for two different lobby
        digit fragments: 0 and 7 confirmed each other at 2026-09-25 10:54:29 and
        launched a mission into the lobby. The floor rejects a confirmed value
        no spawn can have. It is logged rather than silent, because a floor that
        drops reads without saying so would look like the probe hanging.
        """
        confirmed = self._confirm_health_value(raw)
        if confirmed is None:
            logger.info(
                "GAME_STARTING health probe #%d: raw=%s UNCONFIRMED "
                "(ADR 063 needs a second agreeing read)", attempt, raw)
            return None
        if confirmed < 1:
            return None
        if confirmed < STARTING_MIN_CONFIRMED_HEALTH:
            logger.info(
                "GAME_STARTING health probe #%d: raw=%s confirmed but below the "
                "%d floor — lobby or loading-screen digits, not a spawn health "
                "(ADR 102 rev 2)", attempt, raw, STARTING_MIN_CONFIRMED_HEALTH)
            return None
        return confirmed

    def arm_starting_health_scan(self):
        """Enable the GAME_STARTING health-only probe and reset its instrumentation.

        Public entry point so the controller does not poke the private Event
        (the coupling CR-013 flagged elsewhere).
        """
        self._starting_scan_attempts = 0
        self._starting_scan_armed_ts = time.time()
        self._starting_probe_last_ts = 0.0
        self._starting_scan_first_ts = 0.0
        self._starting_scan_first_raw_ts = 0.0
        self._starting_telemetry_streak = 0
        self._starting_battle_confirmed.clear()
        self._game_starting_health_scan_enabled.set()

    @property
    def starting_battle_confirmed(self) -> bool:
        """True once a probe since the last arm confirmed the battle HUD (ADR 189)."""
        return self._starting_battle_confirmed.is_set()

    def probe_starting_frame(self, frame) -> None:
        """Offer a frame the starting loop grabbed to the armed HUD probe (ADR 189).

        The main loop feeds the probe once a tick (1.5 s); the starting loop calls
        this at mission.starting_health_probe_interval_s so the HUD is seen within
        one interval of drawing. Does nothing unless armed, in GAME_STARTING.
        """
        if frame is None or not self._game_starting_health_scan_enabled.is_set():
            return
        if self.game_state != GameState.GAME_STARTING:
            return
        self._schedule_starting_health_probe(frame)

    def disarm_starting_health_scan(self):
        """Disable the probe and report what it saw (2026-08-05 instrumentation).

        The summary line is the measurement that matters: how long after arming
        the HEALTH crop first produced a raw value. Until that number exists there
        is no basis for shortening the post-Good-Luck wait.

        @relation(FR-004.1, scope=function)
        """
        was_armed = self._game_starting_health_scan_enabled.is_set()
        self._game_starting_health_scan_enabled.clear()
        if not was_armed or self._starting_scan_armed_ts == 0.0:
            return
        armed_for = time.time() - self._starting_scan_armed_ts
        if self._starting_scan_first_raw_ts > 0.0:
            first_raw = self._starting_scan_first_raw_ts - self._starting_scan_armed_ts
            logger.info(
                "GAME_STARTING health probe summary: %d attempts over %.1fs — "
                "first raw read at +%.1fs",
                self._starting_scan_attempts, armed_for, first_raw)
        else:
            logger.info(
                "GAME_STARTING health probe summary: %d attempts over %.1fs — "
                "NO raw read at any point",
                self._starting_scan_attempts, armed_for)

    def mark_health_dead_synthetic(self):
        """Force health state to dead WITHOUT marking an observed death (ADR 061).

        Called by eject_and_dive to arm the dead→alive transition that triggers
        the post-respawn mission restart. Synthetic by definition: it must never
        count as respawn evidence, so _death_observed is cleared alongside.
        """
        if not self._health_lock.acquire(timeout=1.0):
            logger.warning("mark_health_dead_synthetic: _health_lock timeout — skipping health reset")
            return
        try:
            self._game_battle_alive = False
            self._health_no_digits_since = 0.0
            self._death_observed = False
            self._death_pending = False
        finally:
            if self._health_lock.locked():
                self._health_lock.release()

    def _confirm_health_value(self, raw: int) -> "int | None":
        """ADR 063 recurrence confirmation: return raw when it recurs, else None.

        A read is confirmed when at least 2 of the last value_confirm_window raw
        reads (including this one) agree within value_confirm_tolerance. Garbage
        fragments and concatenations vary read-to-read and never confirm; the
        true value recurs constantly. Reads above max_plausible are discarded
        before entering the window so they cannot self-confirm.

        @relation(SAF-004, scope=function)
        """
        if raw > self._health_max_plausible:
            logger.debug("Analyzer: health read %d over max_plausible %d — discarded",
                         raw, self._health_max_plausible)
            return None
        self._health_raw_window.append(raw)
        agreeing = sum(
            1 for m in self._health_raw_window
            if abs(m - raw) <= self._health_confirm_tolerance
        )
        if agreeing >= 2:
            return raw
        logger.debug("Analyzer: health read %d unconfirmed (window=%s) — holding previous value",
                     raw, list(self._health_raw_window))
        return None

    def _process_health_reading(self, health_value):
        """Process one health OCR result: spike filter, alive flag, death provenance.

        Extracted from the background OCR loop (ADR 061/062) so the two-tier
        death marking and the alive-transition latch are unit-testable. Called
        from the background OCR thread; health_value None means no digits read.
        Raw values pass the ADR 063 recurrence filter first — an unconfirmed
        read counts as digits-present (clocks reset) but changes nothing else.
        """
        if health_value is not None:
            health_value = self._confirm_health_value(health_value)
            if health_value is None:
                # Digits were present but unconfirmed: reset the raw no-digits
                # clock (the alive flag claims ABSENCE of digits, and these were
                # digits) and hold every other piece of state as-is. The ADR 064
                # confirmed-absence clock deliberately keeps running — garbage
                # digits hallucinated on the respawn overlay never confirm, so
                # unconfirmed presence is still evidence-grade absence.
                with self._health_lock:
                    self._health_no_digits_since = 0.0
                self._evaluate_confirmed_absence()
                return
        if health_value is not None:
            # Evaluate the confirmed-absence gap BEFORE moving the anchor: when
            # this confirmed read is the first in a death-length while (overlay
            # just cleared), the weak mark must form now so the alive transition
            # below can fire on it.
            self._evaluate_confirmed_absence()
            self._record_confirmed_read(health_value)
            confirmed_death = False
            with self._health_lock:
                health_value, self._health_ceiling = _apply_health_ceiling_filter(
                    health_value,
                    self._health_window,
                    self._health_ceiling,
                    HEALTH_WINDOW_SIZE, HEALTH_SPIKE_FACTOR,
                    self._health,
                    self._health_raw_window,          # ADR 233: a restore the reads agree on
                )
                prev_alive = self._game_battle_alive
                alive = health_value >= 1 if health_value is not None else False
                self._health = health_value
                self._game_battle_alive = alive
                self._health_no_digits_since = 0.0
                if health_value is not None and health_value < 1:
                    # Sub-1 read: confirm on the second consecutive dead-ish
                    # reading (this one, or a no-digits follow-up below).
                    if self._death_pending:
                        self._death_pending = False
                        self._death_observed = True
                        confirmed_death = True
                    else:
                        self._death_pending = True
                elif alive and self._death_pending:
                    # Single 0 bounced straight back to healthy — OCR misread.
                    self._death_pending = False
                    logger.debug("Analyzer: single sub-1 health read bounced — death not confirmed")
            if confirmed_death:
                self._shadow_mark_death("strong")
            if (health_value, alive) != self._last_logged_health:
                logger.info("Health: %s | alive=%s", health_value, alive)
                self._last_logged_health = (health_value, alive)
            # Signal False → True transition for immediate mission restart.
            if alive and not prev_alive:
                logger.info("Analyzer: health alive transition False→True — resetting health ceiling")
                with self._health_lock:
                    self._health_window.clear()
                    self._health_ceiling = None
                    # Latch death provenance for this transition (ADR 061).
                    self._alive_after_observed_death = self._death_observed
                    self._death_observed = False
                self.alive_event.set()
            if alive:
                self._shadow_maybe_fire(transitioned=(not prev_alive))
        else:
            # No digits — only clear alive flag after the shared no-digits window.
            now_t = time.time()
            with self._health_lock:
                no_digits_since = self._health_no_digits_since
                if no_digits_since == 0.0:
                    self._health_no_digits_since = now_t
                    no_digits_since = now_t
                if self._death_pending:
                    # Sub-1 read followed by digits vanishing (death animation /
                    # respawn overlay) — that is a confirmed observed death.
                    self._death_pending = False
                    self._death_observed = True
                    confirmed_death = True
                else:
                    confirmed_death = False
            if confirmed_death:
                self._shadow_mark_death("strong")
            self._evaluate_confirmed_absence()
            if no_digits_since == now_t:
                logger.debug("Analyzer: Health OCR returned no digits (grace timer started)")
            elif now_t - no_digits_since >= self._death_no_digits_s:
                with self._health_lock:
                    self._game_battle_alive = False
                logger.debug(
                    "Analyzer: Health OCR no digits for %.1fs → game_battle_alive=False",
                    now_t - no_digits_since)
            else:
                logger.debug(
                    "Analyzer: Health OCR no digits (%.1fs elapsed, %.1fs threshold)",
                    now_t - no_digits_since, self._death_no_digits_s)

    # ------------------------------------------------------------------
    # ADR 062/064 — health respawn detector (shadow scores, dual acts)
    # ------------------------------------------------------------------

    def _record_confirmed_read(self, value: int) -> None:
        """Update the ADR 064 confirmed-read anchor, decline history, and gap stats."""
        now_t = time.time()
        if self._last_confirmed_read_ts > 0.0:
            gap = now_t - self._last_confirmed_read_ts
            if gap > self._max_confirmed_gap_s:
                self._max_confirmed_gap_s = gap
            if gap >= self._death_no_confirmed_s:
                self._confirmed_gap_over_threshold += 1
            # ADR 080 d1: live-flight dropout histogram. A gap that ever saw
            # stale telemetry is a death/menu gap (respawn screens render no
            # HUD) and stays out; what remains is health OCR failing while
            # the aircraft demonstrably flies.
            if (not self._gap_saw_stale_telemetry
                    and self.game_state == GameState.GAME_BATTLE):
                b = self._dropout_buckets
                if gap < 2.0:
                    b["lt2s"] += 1
                elif gap < 5.0:
                    b["2to5s"] += 1
                elif gap < 10.0:
                    b["5to10s"] += 1
                elif gap < 20.0:
                    b["10to20s"] += 1
                else:
                    b["gte20s"] += 1
                if len(self._dropout_gaps) < 20000:
                    self._dropout_gaps.append(round(gap, 2))
        # A confirmed read opens a new gap window, telemetry-clean until the
        # per-cycle sampling in _evaluate_confirmed_absence says otherwise.
        self._gap_saw_stale_telemetry = False
        self._last_confirmed_read_ts = now_t
        self._confirmed_history.append((now_t, value))

    def health_confirmed_gap_s(self) -> "float | None":
        """Seconds since the last confirmed health read (None before the
        first). ADR 080 d2: polled by the dropout frame recorder."""
        anchor = self._last_confirmed_read_ts
        if anchor <= 0.0:
            return None
        return time.time() - anchor

    def telemetry_hud_live(self) -> bool:
        """Public liveness accessor (ADR 079/080)."""
        return self._telemetry_hud_live()

    def health_dropout_summary(self) -> dict:
        """ADR 080 d1: session histogram of live-flight confirmed-read gaps."""
        gaps = sorted(self._dropout_gaps)
        p95 = gaps[max(0, int(len(gaps) * 0.95) - 1)] if gaps else None
        return {
            "buckets": dict(self._dropout_buckets),
            "count": len(gaps),
            "over_5s": sum(1 for g in gaps if g >= 5.0),
            "p95_s": p95,
            "max_s": gaps[-1] if gaps else None,
        }

    def _decline_before(self, evidence_start: float) -> bool:
        """True when confirmed health fell by >= decline_evidence_drop in the window before evidence began.

        Sub-1 values are excluded: a confirmed 0 is a death claim (the strong
        tier's business), not a damage-trend datapoint — including it let a
        garbage-zero dip at eject onset fake a decline and halve the window
        (2026-08-02 07:58 session false fires).
        """
        window_start = evidence_start - self._decline_evidence_window_s
        vals = [v for ts, v in self._confirmed_history
                if window_start <= ts <= evidence_start and v >= 1]
        if len(vals) < 2:
            return False
        return (max(vals) - vals[-1]) >= self._decline_evidence_drop

    def _evaluate_confirmed_absence(self) -> None:
        """ADR 064 weak tier: mark death when no CONFIRMED reading for the evidence window.

        Runs through both true digit absence and hallucinated overlay digits
        (which never confirm). The window halves when confirmed health was in
        rapid decline just before the last confirmed read — a death prior.
        """
        # ADR 080: per-cycle telemetry sampling for the open confirmed-read
        # gap — runs on every health cycle (digits or not), before any mode
        # gating. The `not` guard keeps it to one lock acquire per gap.
        if not self._gap_saw_stale_telemetry and not self._telemetry_hud_live():
            self._gap_saw_stale_telemetry = True
        if self._respawn_detection_mode not in ("shadow", "dual"):
            return
        anchor = self._last_confirmed_read_ts
        if anchor <= 0.0:
            return
        required = self._death_no_confirmed_s
        if self._decline_before(anchor):
            required /= 2.0
        if time.time() - anchor >= required:
            # ADR 079: a live HUD disproves the dead premise. Health OCR
            # drops out for 7-25s mid-flight (four false fires 2026-08-17)
            # while telemetry keeps reading — a dead aircraft renders no
            # HUD, so fresh telemetry at mark time means OCR dropout, not
            # death. Real deaths mark mid-respawn-screen where telemetry
            # has been stale for seconds (mark time separates the cases;
            # at fire time the new life's HUD is fresh for real respawns
            # too — the ADR 078 measurement).
            if self._telemetry_hud_live():
                logger.debug(
                    "Health respawn detector: weak mark suppressed — "
                    "telemetry live during the confirmed-read gap (ADR 079)")
                return
            self._shadow_mark_death("weak")

    def _telemetry_hud_live(self) -> bool:
        """True when a fresh telemetry sample exists — the HUD is rendering,
        so the aircraft exists (ADR 079).

        @relation(SAF-003, scope=function)
        """
        try:
            snap = self.get_telemetry()
        except Exception:
            return False
        return snap is not None and snap.altitude_fresh()

    def _shadow_mark_death(self, tier: str):
        """Record a death mark for the health detector. Strong upgrades weak; weak never downgrades."""
        if self._respawn_detection_mode not in ("shadow", "dual"):
            return
        if self._shadow_mark_tier is None or (tier == "strong" and self._shadow_mark_tier == "weak"):
            if self._shadow_mark_tier is None:
                self._shadow_mark_ts = time.time()
            self._shadow_mark_tier = tier
            logger.debug("Health respawn detector: death mark set (tier=%s)", tier)

    def _shadow_maybe_fire(self, transitioned: bool = True):
        """Fire the health respawn decision when a confirmed alive read follows a death mark.

        shadow mode: recorded and logged only. dual mode (ADR 064): additionally
        sets health_respawn_event so the main loop runs the respawn plumbing —
        unless respawn OCR is currently detecting the overlay (it owns the episode).

        @relation(SAF-003, scope=function)

        transitioned: whether this read is the dead→alive transition. Weak-tier
        evidence REQUIRES it (ADR 064 amendment, 2026-08-02 05:37 session): a
        confirmed-read gap alone also occurs mid-combat in garbage regimes
        (measured up to 11s, overlapping real-respawn gaps of 8-11.4s), and all
        9 of that session's false fires were transition-less weak fires while
        all 11 matches coincided with a real transition. Strong-tier evidence
        is intrinsic and fires regardless.
        """
        if self._respawn_detection_mode not in ("shadow", "dual") or self._shadow_mark_tier is None:
            return
        now_t = time.time()
        dead_for = now_t - self._shadow_mark_ts
        tier = self._shadow_mark_tier
        self._shadow_mark_tier = None
        if tier == "weak" and not transitioned:
            logger.debug(
                "Health respawn detector: weak evidence without alive transition — "
                "discarded (mid-combat confirmation gap, not a respawn)")
            return
        if tier == "weak" and self.game_state != GameState.GAME_BATTLE:
            # ADR 064 amendment 2 (2026-08-02, sessions 07:58/09:25): weak fires
            # are valid only in plain GAME_BATTLE. Eject onset deliberately
            # thrashes health state (all verified false fires triggered 1-2s
            # into GAME_BATTLE_EJECT; ADR 061's observed-death path owns eject
            # termination), and in GAME_BATTLE_MANUAL the operator owns the
            # aircraft. Real respawns fire in GAME_BATTLE: the OCR/eject paths
            # exit those states before health returns.
            logger.debug(
                "Health respawn detector: weak evidence discarded in %s (fires only in GAME_BATTLE)",
                self.game_state.name)
            return
        if dead_for > 30.0:
            # A real death→respawn cycle inside battle completes well under 30s
            # (overlay ~8s). A mark this old survived a path that skipped the
            # battle-exit clear — discard it rather than fire a phantom respawn.
            logger.debug(
                "Health respawn detector: stale death mark discarded (tier=%s, %.1fs old)",
                tier, dead_for,
            )
            return
        self._shadow_fires.append((now_t, tier, dead_for))
        if self._respawn_detection_mode == "dual":
            with self._ocr_cache_lock:
                ocr_currently_detecting = bool(self._ocr_cache['result'][0])
            last_edge = self._shadow_ocr_respawn_edges[-1] if self._shadow_ocr_respawn_edges else 0.0
            if ocr_currently_detecting or (now_t - last_edge) < 20.0:
                # OCR already owns this episode — either the overlay is on
                # screen now, or its edge fired within the episode window.
                # Without the edge check, a slow post-overlay health confirm
                # (>10s, outside the main loop's dedup cooldown) double-fired
                # the respawn plumbing (observed in the ADR 044 replay lane).
                logger.info(
                    "Health respawn detector: evidence fired (tier=%s, dead_for=%.1fs) — OCR owns the episode, standing down",
                    tier, dead_for,
                )
            else:
                # Performance 008: carry the evidence that distinguishes a real
                # respawn from an OCR-starvation artifact. A death->respawn
                # cycle cannot complete in under ~8s (the overlay alone runs
                # that long), so a short dead_for beside a long preceding OCR
                # pass is a confirmation gap, not a death — 17 of 31 weak fires
                # in the 2026-08-20 session looked like this. Logged rather
                # than acted on until the ADR 064 amendment lands.
                logger.info(
                    "\033[93m💛 HEALTH RESPAWN FALLBACK firing (tier=%s, dead_for=%.1fs) — OCR missed this respawn (ADR 064 dual)"
                    " [context: health_window=%s last_respawn_ocr=%.2fs]\033[0m",
                    tier, dead_for, list(self._health_window),
                    getattr(self, "_last_respawn_ocr_s", float("nan")),
                )
                self.health_respawn_event.set()
        else:
            logger.info(
                "SHADOW respawn detector: would fire (tier=%s, dead_for=%.1fs) — log-only, ADR 064 Phase A'",
                tier, dead_for,
            )

    def _shadow_clear_mark(self):
        """Drop any pending death mark and evidence state (called when leaving battle states)."""
        if self._shadow_mark_tier is not None:
            logger.debug("Health respawn detector: death mark cleared (left battle state)")
            self._shadow_mark_tier = None
        self._last_confirmed_read_ts = 0.0
        self._confirmed_history.clear()
        self.health_respawn_event.clear()
        with self._health_lock:
            self._death_pending = False

    def _shadow_record_ocr_respawn(self, respawn_detected: bool):
        """Record rising edges of OCR respawn detection for agreement matching.

        Each edge also snapshots how long health evidence had already been
        absent — the headroom a corroborated-absence detector could reclaim
        by firing before the RESPAWN text renders.
        """
        if self._respawn_detection_mode in ("shadow", "dual"):
            if respawn_detected and not self._shadow_prev_ocr_respawn:
                now_t = time.time()
                self._shadow_ocr_respawn_edges.append(now_t)
                since_confirmed = (round(now_t - self._last_confirmed_read_ts, 2)
                                   if self._last_confirmed_read_ts else None)
                no_digits_for = (round(now_t - self._health_no_digits_since, 2)
                                 if self._health_no_digits_since else None)
                self._ocr_edge_latencies.append(
                    {"since_confirmed_s": since_confirmed,
                     "no_digits_for_s": no_digits_for})
                logger.info(
                    "RespawnLatency: OCR edge — since_confirmed=%ss no_digits_for=%ss",
                    since_confirmed, no_digits_for)
        self._shadow_prev_ocr_respawn = respawn_detected

    def shadow_respawn_summary(self) -> "dict | None":
        """Return the agreement summary, or None when the health detector is off.

        A fire matched to an OCR rising edge within 15 s counts as agreement;
        unmatched fires are false fires; unmatched OCR edges are misses. Also
        reports the ADR 064 confirmed-gap instrumentation used to sanity-check
        the death_no_confirmed_s default against real data.
        """
        if self._respawn_detection_mode not in ("shadow", "dual"):
            return None
        edges = list(self._shadow_ocr_respawn_edges)
        fires = list(self._shadow_fires)
        deltas = []
        unmatched_fires = 0
        remaining_edges = list(edges)
        for fire_ts, _tier, _dead_for in fires:
            best = None
            for e in remaining_edges:
                d = abs(fire_ts - e)
                if d <= 15.0 and (best is None or d < abs(fire_ts - best)):
                    best = e
            if best is None:
                unmatched_fires += 1
            else:
                deltas.append(round(fire_ts - best, 2))
                remaining_edges.remove(best)
        edge_lat = [e["since_confirmed_s"] for e in self._ocr_edge_latencies
                    if e["since_confirmed_s"] is not None]
        return {
            "mode": self._respawn_detection_mode,
            "shadow_fires": len(fires),
            "ocr_respawns": len(edges),
            "matched": len(deltas),
            "matched_within_5s": sum(1 for d in deltas if abs(d) <= 5.0),
            "false_fires": unmatched_fires,
            "missed_ocr_respawns": len(remaining_edges),
            "fire_deltas_s": deltas,
            "max_confirmed_gap_s": round(self._max_confirmed_gap_s, 2),
            "confirmed_gaps_over_threshold": self._confirmed_gap_over_threshold,
            "ocr_edge_latencies": list(self._ocr_edge_latencies),
            "edge_since_confirmed_mean_s": (
                round(sum(edge_lat) / len(edge_lat), 2) if edge_lat else None),
            "edge_since_confirmed_max_s": (
                round(max(edge_lat), 2) if edge_lat else None),
        }

    def crops_for_state(self, state: "GameState | None" = None) -> "dict[str, CropCoords]":
        """Return only the crops relevant to the given game state.

        If state is None, the current game state is used.  Any crop name not
        present in the config is silently skipped.
        """
        s = state if state is not None else self.game_state
        names = _STATE_CROPS.get(s, set())
        return {k: v for k, v in self.crops.items() if k in names}

    def cleanup(self):
        """Clean up resources (call when shutting down)."""
        self._shutting_down = True
        self._click_to_stop.set()
        self._lobby_quick_scan_stop.set()
        self._lobby_quick_scan_wake.set()
        self._background_ocr_stop.set()
        if self._ocr_executor is not None:
            try:
                # Join workers during cleanup so background OCR threads do not linger
                # across test cases or process shutdown boundaries.
                self._ocr_executor.shutdown(wait=True, cancel_futures=True)
                logger.info("ThreadPoolExecutor shut down successfully")
                if self._tracker is not None:
                    try:
                        self._tracker.on_session_end()
                    except Exception as e:
                        logger.warning("PerformanceTracker: on_session_end failed: %s", e)
            except Exception as e:
                logger.warning("Error shutting down ThreadPoolExecutor: %s", e)
            self._ocr_executor = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.cleanup()
        return False

    def analyze_frame(self, frame):
        """Analyze a single frame and return game state.

        Args:
            frame: numpy array (BGR image from screen capture).

        Returns:
            dict: Game state with keys:
                - is_respawning: bool
                - respawn_confidence: float (0.0-1.0)
                - respawn_method: str or None
        """
        if frame is None or frame.size == 0:
            logger.warning("Analyzer: received invalid frame")
            return self._empty_state()

        # Keep latest full frame available for the click_to background thread
        with self._click_to_frame_lock:
            self._click_to_latest_frame = frame
            self._click_to_frame_ts = time.time()

        # Must run BEFORE the GAME_UNKNOWN branch below, which returns early:
        # ADR 074 makes GAME_UNKNOWN a popup-dismiss state, so the scanner has
        # to be alive *while* unclassified, not only after classification.
        self._ensure_lobby_quick_scan_thread()

        state = {
            'is_respawning': False,
            'respawn_confidence': 0.0,
            'respawn_method': None,
            'is_incoming': False,
            'incoming_confidence': 0.0,
            'incoming_method': None,
            'is_click_to': False,
            'click_to_method': None,
            'health': None,
            'game_battle_alive': False,
            'game_state': self.game_state,
        }

        if self.game_state == GameState.GAME_UNKNOWN:
            candidate = self._classify_unknown_state(frame)
            if candidate is None:
                self._unknown_candidate_state = None
                self._unknown_candidate_count = 0
            elif candidate == self._unknown_candidate_state:
                self._unknown_candidate_count += 1
            else:
                self._unknown_candidate_state = candidate
                self._unknown_candidate_count = 1

            if (
                self._unknown_candidate_state is not None
                and self._unknown_candidate_count >= self._unknown_debounce_required
            ):
                trigger_name = {
                    GameState.GAME_END_B: "unknown_to_end_detected",
                    GameState.GAME_LOBBY: "unknown_to_lobby_detected",
                    GameState.GAME_BATTLE: "unknown_to_battle_detected",
                }[self._unknown_candidate_state]
                if self._trigger(trigger_name):
                    logger.info(
                        "FSM: GAME_UNKNOWN classified as %s via %s",
                        self.game_state.name,
                        trigger_name,
                    )
                self._unknown_candidate_state = None
                self._unknown_candidate_count = 0

            state['game_state'] = self.game_state
            return state

        # Click-to detection is only meaningful once the state is classified.
        if not self._click_to_thread_started:
            self._click_to_thread_started = True
            threading.Thread(target=self._run_click_to_in_background, daemon=True).start()
            logger.debug("Click-to background thread started")

        respawn_detected, confidence, method = self._detect_respawn(frame)

        state['is_respawning'] = respawn_detected
        state['respawn_confidence'] = confidence
        state['respawn_method'] = method

        if self.game_state in BATTLE_STATES:
            self._special_weapon.update(frame)
            self._gun_heat.update(frame)

        # Detect incoming missiles - use cached result from background OCR
        with self._incoming_cache_lock:
            incoming_detected, incoming_conf, incoming_method = self._incoming_cache['result']

        state['is_incoming'] = incoming_detected
        state['incoming_confidence'] = incoming_conf
        state['incoming_method'] = incoming_method

        # Detect "Click to Continue" - use cached result from background OCR (lower priority)
        with self._click_to_cache_lock:
            click_to_detected, _, click_to_method = self._click_to_cache['result']

        state['is_click_to'] = click_to_detected
        state['click_to_method'] = click_to_method

        with self._health_lock:
            state['health'] = self._health
            state['game_battle_alive'] = self._game_battle_alive

        # Save crop overlay if enabled (every frame) — only state-relevant crops
        if self.show_grid_highlighted:
            try:
                output_dir = Path("tests") / "test-output"
                output_dir.mkdir(parents=True, exist_ok=True)
                output_path = str(output_dir / "output_crops.png")
                annotated = draw_crops(frame, self.crops_for_state())
                import cv2 as _cv2
                _cv2.imwrite(output_path, annotated)
                logger.debug("Saved crop overlay to %s", output_path)
            except Exception as e:
                logger.warning("Failed to save highlighted grid: %s", e)



        return state

    def _detect_respawn(self, frame):
        """
        Detect if respawn screen is visible using OCR.
        Looks for "RESPAWN" text in the frame.

        Returns:
            tuple: (is_respawning: bool, confidence: float, method: str)
        """
        if self.use_ocr and easyocr:
            return self._detect_respawn_ocr(frame)
        if not easyocr:
            logger.warning("EasyOCR not available, respawn detection disabled")
        return False, 0.0, None

    def _detect_respawn_ocr(self, frame):
        """
        Use EasyOCR to detect "RESPAWN" text in the frame.
        Non-blocking: uses caching + background thread to avoid blocking main loop.

        Returns:
            tuple: (is_respawning: bool, confidence: float, method: str)
        """
        # Skip OCR entirely outside active battle — no respawn/incoming events are
        # relevant in these states, and transitions are driven externally.
        #
        # ONE exception (2026-08-05): GAME_STARTING while the battle-alive health
        # probe is armed. Scheduling background OCR is the only path that reaches
        # _run_ocr_in_background, so this early return made ADR 032's probe
        # unreachable — it logged "0 attempts" over an 18.8s armed window. The
        # probe still scans HEALTH only; the respawn/incoming work stays skipped
        # because _run_ocr_in_background branches on state, and this call returns
        # the same negative respawn result either way.
        if (self.game_state == GameState.GAME_LOBBY
                and self.lobby_blackout_age_s() >= LOBBY_HUD_CHECK_AFTER_S):
            self._schedule_lobby_hud_probe(frame)
        if self.game_state in (GameState.GAME_END_B, GameState.GAME_LOBBY,
                               GameState.GAME_WAITING):
            return (False, 0.0, None)
        if self.game_state == GameState.GAME_STARTING:
            if not self._game_starting_health_scan_enabled.is_set():
                return (False, 0.0, None)
            self._schedule_starting_health_probe(frame)
            return (False, 0.0, None)

        # Check if we can use cached result (throttle OCR)
        current_time = time.time()
        with self._ocr_cache_lock:
            time_since_last_ocr = current_time - self._ocr_cache['timestamp']
            cached_result = self._ocr_cache['result']

            # Cache still valid - return immediately (non-blocking)
            if time_since_last_ocr < self._ocr_cache['cooldown']:
                if self.debug:
                    logger.debug("Using cached OCR result (%.2fs old)", time_since_last_ocr)
                return cached_result

        # Cache expired - schedule background OCR (non-blocking).
        # If OCR is already running, update pending frame; otherwise, start thread.
        if not self._background_ocr_lock.acquire(timeout=5.0):
            logger.warning("Analyzer: background OCR lock timeout - skipping frame")
            return cached_result
        try:
            if self._background_ocr_running:
                self._background_ocr_pending_frame = (frame, time.time())   # ADR 096: its own capture
                logger.debug("Background OCR busy; will process latest pending frame next")
            else:
                self._background_ocr_frame = frame
                self._background_ocr_frame_ts = time.time()   # ADR 096
                self._background_ocr_pending_frame = None
                self._background_ocr_running = True
                self._background_ocr_thread = threading.Thread(
                    target=self._run_ocr_in_background,
                    daemon=True
                )
                self._background_ocr_thread.start()
                logger.debug("Background OCR scheduled")
        finally:
            if self._background_ocr_lock.locked():
                self._background_ocr_lock.release()

        # Return cached result (may be stale) while background OCR runs
        return cached_result

    def _run_ocr_in_background(self):
        """Run OCR in background using thread pool for parallel region processing."""
        while not self._background_ocr_stop.is_set():
            with self._background_ocr_lock:
                full_frame = self._background_ocr_frame

            if full_frame is None:
                with self._background_ocr_lock:
                    self._background_ocr_running = False
                return

            try:
                t0 = time.time()
                current_time = t0

                executor = self.ocr_executor
                if executor is None:
                    logger.warning("OCR executor not initialized")
                    with self._background_ocr_lock:
                        self._background_ocr_running = False
                    return

                state = self.game_state
                if state in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_MANUAL, GameState.GAME_END_B, GameState.GAME_BATTLE_EJECT):
                    # Extract respawn, incoming, health, and ammo crops (click_to has its own thread)
                    respawn_frame = get_crop(full_frame, *self.crops["respawn"][:4])
                    incoming_frame = get_crop(full_frame, *self.crops["incoming"][:4])
                    health_frame = get_crop(full_frame, *self.crops["HEALTH"][:4]) if "HEALTH" in self.crops else None
                    ammo_flares_frame = get_crop(full_frame, *self.crops["AMMO_FLARES"][:4]) if "AMMO_FLARES" in self.crops else None
                    ammo_missile_frame = get_crop(full_frame, *self.crops["AMMO_MISSILE"][:4]) if "AMMO_MISSILE" in self.crops else None
                    fuel_frame = get_crop(full_frame, *self.crops["FUEL_100"][:4]) if "FUEL_100" in self.crops else None
                    telemetry_frame = get_crop(full_frame, *self.crops["ALTITUDE_SPEED"][:4]) if "ALTITUDE_SPEED" in self.crops else None
                    t1 = time.time()

                    # Submit all tasks to the thread pool for parallel processing.
                    # Numpy arrays are passed by reference — no serialization needed.
                    respawn_future = executor.submit(_process_respawn_region, respawn_frame)
                    incoming_future = executor.submit(
                        _process_incoming_region,
                        incoming_frame,
                        self._incoming_templates,
                        self._incoming_template_matching_enabled,
                        self._incoming_template_threshold,
                        self._incoming_template_near_threshold_low,
                        self._incoming_template_near_threshold_high,
                        self._incoming_template_fallback_to_ocr,
                        self._incoming_fallback_tokens,
                    )
                    health_future = executor.submit(_process_health_region, health_frame) if health_frame is not None else None
                    ammo_flares_future = executor.submit(_process_health_region, ammo_flares_frame, "ammo_flares") if ammo_flares_frame is not None else None
                    ammo_missile_future = executor.submit(_process_health_region, ammo_missile_frame, "ammo_missiles") if ammo_missile_frame is not None else None
                    fuel_future = executor.submit(_process_health_region, fuel_frame, "fuel") if fuel_frame is not None else None
                    # Telemetry is fire-and-forget: submit a fresh frame when no
                    # pass is in flight; its done-callback harvests it (cycle 38).
                    # This pass NEVER waits on telemetry (ADR 038 safety rule) —
                    # measured on session run_20260728_172933, blocking on it
                    # made telemetry the critical path on 92% of ticks.
                    telemetry_ocr_time = self._last_telemetry_ocr_s
                    self._telemetry_tick_counter += 1
                    if (telemetry_frame is not None
                            and self._telemetry_future is None
                            and self._telemetry_tick_counter >= self._telemetry_every_n_ticks):
                        self._telemetry_tick_counter = 0
                        self._submit_telemetry(executor, telemetry_frame)
                    self._submit_weapon_name(executor, full_frame)
                    t2 = time.time()

                    # Wait for respawn result first — update its cache immediately so the
                    # main loop can react without waiting for the (often slower) incoming OCR.
                    respawn_detected, respawn_ocr_time, respawn_text = respawn_future.result(timeout=120)
                    # Performance 008: the fallback-fire log reads this to show
                    # whether a "death" coincided with a starved OCR pass.
                    self._last_respawn_ocr_s = respawn_ocr_time
                    if self._tracker:
                        self._tracker.record_ocr_crop("respawn", respawn_ocr_time)

                    if respawn_detected:
                        logger.debug("Analyzer: detected 'RESPAWN' text (matched: '%s')", respawn_text)
                        if self.game_state == GameState.GAME_END_B:
                            self._trigger("respawn_detected")
                        self.emit(GameEvent.RESPAWN_DETECTED, full_frame)

                    respawn_result = (True, 1.0, "ocr") if respawn_detected else (False, 0.0, None)
                    with self._ocr_cache_lock:
                        self._ocr_cache['result'] = respawn_result
                        self._ocr_cache['timestamp'] = current_time
                    self._shadow_record_ocr_respawn(respawn_detected)

                    # Now wait for incoming — its result is independent of respawn.
                    incoming_eval = incoming_future.result(timeout=120)
                    incoming_processing_time = float(incoming_eval.get("processing_time", 0.0))
                    if self._tracker:
                        self._tracker.record_ocr_crop("incoming", incoming_processing_time)

                    template_score = float(incoming_eval.get("template_score", -1.0))
                    template_hit = bool(incoming_eval.get("template_hit", False))
                    near_threshold = bool(incoming_eval.get("near_threshold", False))
                    template_label = incoming_eval.get("template_label")
                    fallback_hit = bool(incoming_eval.get("fallback_hit", False))
                    fallback_text = incoming_eval.get("fallback_text")
                    fallback_raw = incoming_eval.get("fallback_raw") or []

                    now_t = time.time()
                    near_threshold_confirmation = False
                    if near_threshold:
                        if (
                            self._incoming_near_threshold_pending
                            and (now_t - self._incoming_near_threshold_pending_ts) <= 0.75
                        ):
                            near_threshold_confirmation = True
                            self._incoming_near_threshold_pending = False
                        else:
                            self._incoming_near_threshold_pending = True
                            self._incoming_near_threshold_pending_ts = now_t
                    elif template_hit:
                        self._incoming_near_threshold_pending = False
                    else:
                        self._incoming_near_threshold_pending = False

                    incoming_detected = False
                    detection_source = "none"
                    detected_label = None

                    if template_hit or near_threshold_confirmation:
                        incoming_detected = True
                        detection_source = "template"
                        detected_label = template_label
                    elif fallback_hit:
                        incoming_detected = True
                        detection_source = "ocr_fallback"
                        detected_label = fallback_text

                    if incoming_detected:
                        with self._incoming_cache_lock:
                            self._incoming_last_seen_ts = now_t
                    lock_warning = incoming_detected and is_lock_warning_only(
                        detection_source, detected_label)
                    debounce_suppressed = False
                    if incoming_detected and self._incoming_debounce_window_s > 0.0:
                        # ADR 201: INCOMING right after a LOCK WARNING is not
                        # debounced; the flares wait for it.
                        if incoming_debounced(now_t, self._incoming_last_positive_ts,
                                              self._incoming_debounce_window_s,
                                              self._incoming_last_positive_lock, lock_warning):
                            debounce_suppressed = True
                            incoming_detected = False
                            detection_source = "none"
                        else:
                            self._incoming_last_positive_ts = now_t
                            self._incoming_last_positive_lock = lock_warning

                    if incoming_detected:
                        logger.info(
                            "\033[95m🚀 INCOMING MISSILE DETECTED (source=%s template=%s score=%.3f text=%s)\033[0m",
                            detection_source,
                            template_label,
                            template_score,
                            detected_label,
                        )
                    elif fallback_raw:
                        logger.debug("Analyzer: No match in INCOMING region — raw OCR: %s", ", ".join(fallback_raw))
                    else:
                        logger.debug("Analyzer: No text detected in INCOMING region")

                    _incoming_log = logger.info if self._incoming_template_telemetry_info else logger.debug
                    _incoming_log(
                        "Analyzer: incoming_template detector=incoming_template template_score=%.3f "
                        "template_threshold=%.3f near_threshold_confirmation=%s detection_source=%s "
                        "detected=%s debounce_suppressed=%s incoming_processing_ms=%d",
                        template_score,
                        self._incoming_template_threshold,
                        near_threshold_confirmation,
                        detection_source,
                        incoming_detected,
                        debounce_suppressed,
                        int(incoming_processing_time * 1000),
                    )

                    incoming_method = detection_source if incoming_detected else None
                    incoming_conf = template_score if detection_source == "template" else (1.0 if detection_source == "ocr_fallback" else 0.0)
                    incoming_result = (incoming_detected, float(incoming_conf), incoming_method)
                    with self._incoming_cache_lock:
                        self._incoming_cache['result'] = incoming_result
                        self._incoming_cache['timestamp'] = current_time
                        # ADR 096: keep `timestamp` as-is so the historical
                        # `reaction` series stays comparable, and add the split.
                        self._incoming_cache['frame_ts'] = self._background_ocr_frame_ts
                        self._incoming_cache['detect_done_ts'] = time.time()
                        self._incoming_cache['lock_warning'] = bool(
                            incoming_detected and lock_warning)
                    if incoming_detected:
                        self.incoming_event.set()

                    # Wait for health result and update sub-state.
                    health_ocr_time = 0.0
                    if health_future is not None:
                        health_value, health_ocr_time = health_future.result(timeout=120)
                        if self._tracker:
                            self._tracker.record_ocr_crop("health", health_ocr_time)
                        self._process_health_reading(health_value)
                    # Resolve ammo futures and fire events.
                    ammo_flares_ocr_time = 0.0
                    ammo_missile_ocr_time = 0.0
                    if ammo_flares_future is not None:
                        flares_value, ammo_flares_ocr_time = ammo_flares_future.result(timeout=120)
                        if self._tracker:
                            self._tracker.record_ocr_crop("ammo_flares", ammo_flares_ocr_time)
                    else:
                        flares_value = None
                    if ammo_missile_future is not None:
                        missile_value, ammo_missile_ocr_time = ammo_missile_future.result(timeout=120)
                        if self._tracker:
                            self._tracker.record_ocr_crop("ammo_missiles", ammo_missile_ocr_time)
                    else:
                        missile_value = None
                    fuel_ocr_time = 0.0
                    if fuel_future is not None:
                        fuel_value, fuel_ocr_time = fuel_future.result(timeout=120)
                        if self._tracker:
                            self._tracker.record_ocr_crop("fuel", fuel_ocr_time)
                        self._process_fuel_reading(fuel_value)

                    if respawn_detected:
                        with self._ammo_lock:
                            self._ammo_flares = None
                            self._ammo_missiles = None
                        self.low_flares_event.clear()
                        self.no_missiles_event.clear()
                        self._last_logged_flares = None
                        self._last_logged_missiles = None
                        logger.debug("Analyzer: skipping ammo updates while respawn is detected")
                    else:
                        # FR-012: only frames that show the HUD count.
                        if (ammo_flares_future is not None
                                and self._panel_watch.note_count("AMMO_FLARES", flares_value)):
                            self._note_panel_silent("AMMO_FLARES")
                        if (ammo_missile_future is not None
                                and self._panel_watch.note_count("AMMO_MISSILE", missile_value)):
                            self._note_panel_silent("AMMO_MISSILE")
                        if flares_value is not None:
                            with self._ammo_lock:
                                self._ammo_flares = flares_value
                            if flares_value != self._last_logged_flares:
                                logger.info("Ammo flares: %d", flares_value)
                                self._last_logged_flares = flares_value
                            if flares_value == 2:
                                self.low_flares_event.set()
                        if missile_value is not None:
                            with self._ammo_lock:
                                self._ammo_missiles = missile_value
                                self._ammo_missiles_read_seq += 1
                            if missile_value != self._last_logged_missiles:
                                logger.info("Ammo missiles: %d", missile_value)
                                self._last_logged_missiles = missile_value
                            if missile_value == 0:
                                self.no_missiles_event.set()

                    t4 = time.time()

                    # Log timing
                    logger.debug(
                        "Analyzer: Parallel OCR Timings - Extract: %.2fs, Submit: %.2fs | "
                        "Respawn OCR: %.2fs | Incoming OCR: %.2fs | Health OCR: %.2fs | "
                        "Flares OCR: %.2fs | Missiles OCR: %.2fs | Fuel OCR: %.2fs | Telemetry OCR: %.2fs | Total: %.2fs",
                        t1-t0, t2-t1, respawn_ocr_time, incoming_processing_time, health_ocr_time,
                        ammo_flares_ocr_time, ammo_missile_ocr_time, fuel_ocr_time, telemetry_ocr_time, t4-t0
                    )
                # NOTE: the GAME_STARTING health-probe branch that used to live here
                # was removed 2026-08-05. It was unreachable — _detect_respawn_ocr
                # returns before scheduling background OCR in that state — and is now
                # served by _schedule_starting_health_probe(), which scans HEALTH only
                # and never touches the respawn/incoming caches.
                else:
                    logger.debug("Skipping GAME_BATTLE crop OCR in %s state", state.name)
                    self._shadow_clear_mark()
                    self._background_ocr_stop.wait(timeout=0.2)
            except Exception as e:
                if self._background_ocr_stop.is_set() or self._shutting_down or _is_shutdown_runtime_error(e):
                    logger.debug("Analyzer: OCR background loop exiting during shutdown: %s", e)
                    with self._background_ocr_lock:
                        self._background_ocr_frame = None
                        self._background_ocr_pending_frame = None
                        self._background_ocr_running = False
                    return
                logger.warning("Analyzer: OCR detection failed: %s", e)

            with self._background_ocr_lock:
                if self._background_ocr_pending_frame is not None:
                    # The most recent pending frame, timed from its own capture (ADR 096)
                    self._background_ocr_frame, self._background_ocr_frame_ts = self._background_ocr_pending_frame
                    self._background_ocr_pending_frame = None
                    logger.debug("Background OCR processing latest pending frame")
                    continue

                self._background_ocr_frame = None
                self._background_ocr_running = False
                return

    def _click_to_scan_due(self, now: float, last_scan_ts: float) -> bool:
        """ADR 208: whether the click_to poller looks this wake-up. Every
        CLICK_TO_INTERVAL_S; sooner in a battle state whose health readout has
        shown no digits for CLICK_TO_FAST_AFTER_BLANK_S (the round has ended,
        or the aircraft is down)."""
        if now - last_scan_ts >= CLICK_TO_INTERVAL_S:
            return True
        blank_since = self._health_no_digits_since
        return (self.game_state in BATTLE_STATES and blank_since > 0.0
                and now - blank_since >= CLICK_TO_FAST_AFTER_BLANK_S)

    def _run_click_to_in_background(self):
        """Poll for 'Click to Continue' on a low-frequency independent schedule.

        Runs in its own daemon thread so it never delays the high-priority
        respawn/incoming OCR cycle: every CLICK_TO_INTERVAL_S, and every
        CLICK_TO_FAST_INTERVAL_S while the battle HUD is blank (ADR 208,
        `_click_to_scan_due`).
        """
        last_scan_ts = 0.0
        while not self._click_to_stop.wait(timeout=CLICK_TO_FAST_INTERVAL_S):
            now = time.time()
            if not self._click_to_scan_due(now, last_scan_ts):
                continue
            last_scan_ts = now
            state = self.game_state
            if state in (GameState.GAME_UNKNOWN, GameState.GAME_STARTING, GameState.GAME_WAITING):
                continue
            if state in (GameState.GAME_END_B, GameState.GAME_LOBBY):
                # ADR 087 addendum 4: the self-suppression below assumes the FSM
                # is RIGHT about being in the lobby. "GAME_END_B timeout —
                # forcing recovery to GAME_LOBBY" can make it wrong, and then
                # the lie disables the one detector that would clear the screen
                # holding it there: on 2026-08-21 the post-match PERFORMANCE
                # panel with "Click to Continue..." sat unread for 17 minutes
                # while every lobby crop read blank.
                #
                # A lobby blackout is exactly the evidence that the premise
                # failed, so the scan resumes. In a healthy lobby the crops
                # match, no blackout is active, and the 2026-07-30 double
                # click-through stays suppressed.
                if not (state == GameState.GAME_LOBBY
                        and self.lobby_blackout_active()):
                    logger.debug("Click-to OCR skipped: %s state active", state.name)
                    continue
                logger.info(
                    "Click-to OCR re-enabled: GAME_LOBBY blackout — the forced "
                    "state may be wrong (ADR 087)")
            with self._click_to_frame_lock:
                frame = self._click_to_latest_frame
            if frame is None:
                continue
            executor = self.ocr_executor
            if executor is None:
                continue
            try:
                click_to_frame = get_crop(frame, *self.crops["click_to"][:4])
                click_to_detected, _, click_to_text = executor.submit(
                    _process_text_region, click_to_frame, self.crops["click_to"].text or []
                ).result(timeout=30)
                result = (True, 1.0, "ocr") if click_to_detected else (False, 0.0, None)
                with self._click_to_cache_lock:
                    self._click_to_cache['result'] = result
                    self._click_to_cache['timestamp'] = time.time()
                if click_to_detected:
                    # GAME_BATTLE_MANUAL is a legal source for this trigger (see the
                    # transition table above) and must be included: without it the FSM
                    # never reached GAME_END_B, so the self-suppression below (which
                    # skips the scan in GAME_END_B/GAME_LOBBY) never engaged, this
                    # poller re-detected the same on-screen prompt 5s later, and the
                    # main loop ran a second full click-through — 7 extra clicks plus a
                    # stray PLAY click while already in the lobby, followed by a long
                    # "no lobby crops detected" blackout (2026-07-30 16:39).
                    if self.game_state in (GameState.GAME_BATTLE,
                                           GameState.GAME_BATTLE_EJECT,
                                           GameState.GAME_BATTLE_MANUAL):
                        self._trigger("click_to_detected")
                    logger.debug("Analyzer: detected 'Click to' text (matched: '%s') → GAME_END_B", click_to_text)
            except RuntimeError:
                return  # executor shut down — exit the loop cleanly
            except Exception as e:
                if self._click_to_stop.is_set() or self._shutting_down or _is_shutdown_runtime_error(e):
                    logger.debug("Analyzer: click_to OCR loop exiting during shutdown: %s", e)
                    return
                logger.warning("Analyzer: click_to OCR failed: %s", e)

    def set_round_start_suppressor(self, predicate) -> None:
        """Install a predicate that, when true, blocks automatic round starts.

        Used by the FINISH_ROUND_THEN_EXIT hotkey (ADR 094) so that pressing it
        in the lobby stops there instead of racing the quick-scan into another
        round. Never raises: a failing predicate must not take perception down,
        so it is treated as "do not suppress" — the pre-existing behaviour.
        """
        self._suppress_round_start = predicate

    def set_lobby_errand(self, active, pending) -> None:
        """Install ADR 166's predicates: `active()` is true while wingman is away
        from the lobby on a navigation of its own, `pending(button)` while one holds
        PLAY or READY (ADR 267). A failing predicate counts as false, as the round-start
        suppressor's."""
        self._lobby_errand_active = active
        self._lobby_errand_pending = pending

    @staticmethod
    def _ask(predicate, name: str, *args) -> bool:
        if predicate is None:
            return False
        try:
            return bool(predicate(*args))
        except Exception:
            logger.exception("Analyzer: %s predicate raised — treated as false", name)
            return False

    def lobby_errand_active(self) -> bool:
        return self._ask(self._lobby_errand_active, "lobby errand")

    def set_lobby_manual(self, predicate) -> None:
        """Install SAF-001.5's predicate: true while the operator holds the lobby.
        A failing predicate counts as false, as the errand's does."""
        self._lobby_manual = predicate

    def lobby_manual_active(self) -> bool:
        return self._ask(self._lobby_manual, "lobby manual")

    def play_seen_within(self, seconds: float) -> bool:
        """True when the lobby quick-scan read PLAY within the last `seconds`."""
        return time.time() - self._play_seen_ts <= seconds

    def _round_start_suppressed(self) -> bool:
        """True when an automatic PLAY/READY click must not fire."""
        if self._suppress_round_start is None:
            return False
        try:
            return bool(self._suppress_round_start())
        except Exception:
            logger.exception("Analyzer: round-start suppressor raised — not suppressing")
            return False

    def _ensure_lobby_quick_scan_thread(self):
        """Start (or restart) the popup quick-scan thread.

        Called on every frame, including while still in GAME_UNKNOWN. ADR 074
        made GAME_UNKNOWN a popup-dismiss state precisely because a modal popup
        there hides every classification marker — so gating the scanner on
        successful classification defeats the recovery path it was added for.
        A session that boots straight into a popup (2026-08-19 04:29,
        NEW_FLIGHT_PASS) previously stranded until a manual 'm' press.
        """
        if self._shutting_down or self._lobby_quick_scan_stop.is_set():
            return
        thread_dead = (self._lobby_quick_scan_thread is not None
                       and not self._lobby_quick_scan_thread.is_alive())
        if not self._lobby_quick_scan_thread_started or thread_dead:
            if thread_dead:
                logger.warning("Lobby quick-scan thread died unexpectedly — restarting")
                self._lobby_quick_scan_stop.clear()
            self._lobby_quick_scan_thread_started = True
            self._lobby_quick_scan_thread = threading.Thread(
                target=self._run_game_lobby_quick_scan, daemon=True)
            self._lobby_quick_scan_thread.start()
            logger.info("Lobby quick-scan background thread started")

    def lobby_blackout_active(self) -> bool:
        """True while GAME_LOBBY has been showing no lobby crop (ADR 087).

        Gates every ESC source. During a blackout ESC has no demonstrated
        benefit and one demonstrated harm: it opens the Exit-to-Desktop modal,
        which is itself a blackout. See exit_dialog_visible for why the
        narrower dialog flag is not enough on its own.
        """
        return self._lobby_blackout_since != 0.0

    def lobby_blackout_age_s(self) -> float:
        """Seconds since the current lobby blackout began, 0.0 if none."""
        if self._lobby_blackout_since == 0.0:
            return 0.0
        return max(0.0, time.time() - self._lobby_blackout_since)

    def blackout_esc_suppressed(self) -> bool:
        """True while ESC must stay suppressed for a lobby blackout (ADR 093).

        ADR 087 suppressed ESC during a blackout because ESC opens the
        Exit-to-Desktop modal, re-creating it seconds after recovery cancels
        it. That reasoning is sound but had no ceiling, so when the blackout
        came from a screen no crop recognises the suppression became permanent
        — on 2026-08-24 a PROFILE overlay held the session inert for 110
        minutes with every recovery path ineligible.

        So the suppression is a delay, not a veto. Past the ceiling the trade
        inverts: the cancel-then-reopen cycle is bounded and self-correcting
        (STALL_EXIT_TO_DESKTOP cancels the dialog, at ~23s per iteration),
        while paralysis is terminal. Churn beats paralysis.
        """
        if not self.lobby_blackout_active():
            return False
        ceiling = self._blackout_esc_ceiling_s
        if ceiling <= 0:
            return True          # ceiling disabled — ADR 087 behaviour
        return self.lobby_blackout_age_s() < ceiling

    def exit_dialog_visible(self, stale_after_s: float = 12.0) -> bool:
        """True while the Exit-to-Desktop modal was seen recently (ADR 087).

        Every ESC source must consult this: ESC is what opens the modal, so a
        press while it is up re-opens what recovery just closed. The staleness
        window covers roughly two stall-scan intervals, so the flag lapses on
        its own if the scan stops confirming the dialog.
        """
        if not self._exit_dialog_seen_ts:
            return False
        return time.time() - self._exit_dialog_seen_ts <= stale_after_s

    def _battle_lobby_check(self, state, lobby_futures) -> None:
        """ADR 195: PLAY or READY on STARTING_PLAY_CONFIRM_READS reads in a row in a
        battle state, with no plausible speed or altitude for
        BATTLE_LOBBY_NO_TELEMETRY_S, walks the FSM back to GAME_LOBBY.

        2026-11-19 07:04:12: a false start (lobby digits read as health) left the
        FSM in GAME_BATTLE_EJECT over the PLAY button for minutes; nothing in a
        battle state looked for the lobby. The telemetry condition keeps ADR 102's
        rule that a PLAY misread mid-battle cannot reset the FSM.
        """
        seen = None
        for crop in self._lobby_recheck_crops():
            fut = lobby_futures.get(crop)
            if fut is None:
                continue
            try:
                detected, _, _ = fut.result(timeout=20)
            except Exception as e:
                logger.warning("Lobby quick-scan: %s result failed in %s: %s",
                               crop, state.name, e)
                continue
            if detected:
                seen = crop
                break
        if seen is None:
            self._battle_play_streak = 0
            return
        self._battle_play_streak += 1
        age = self.hud_telemetry_age_s()
        if (self._battle_play_streak < STARTING_PLAY_CONFIRM_READS
                or age < BATTLE_LOBBY_NO_TELEMETRY_S):
            logger.info("Lobby quick-scan: %s visible in %s (%d/%d reads, speed or "
                        "altitude %.0f s ago)", seen, state.name, self._battle_play_streak,
                        STARTING_PLAY_CONFIRM_READS, age)
            return
        logger.warning("\033[93m📋 Lobby quick-scan: %s on %d reads in %s with no speed "
                       "or altitude for %.0f s — there is no battle, returning to "
                       "GAME_LOBBY (ADR 195)\033[0m",
                       seen, self._battle_play_streak, state.name, age)
        self._battle_play_streak = 0
        self._trigger("manual_reset")

    def hud_telemetry_age_s(self) -> float:
        """Seconds since a plausible speed or altitude was read (ADR 195)."""
        return time.time() - self._hud_telemetry_ts

    def _note_panel_silent(self, label: str) -> None:
        """ADR 195 backstop: a weapon-panel crop has just gone silent (FR-012).

        All three within BATTLE_HUD_LOST_PANEL_WINDOW_S, and no plausible speed or
        altitude for BATTLE_HUD_LOST_NO_TELEMETRY_S, is a battle with no HUD:
        the FSM goes to GAME_UNKNOWN. Silent crops with live telemetry are a moved
        panel (the FR-012 case, 2026-11-18), and only the warning is logged.
        """
        now = time.time()
        self._panel_silent_ts[label] = now
        recent = [lb for lb in _PANEL_LABELS
                  if now - self._panel_silent_ts.get(lb, 0.0) <= BATTLE_HUD_LOST_PANEL_WINDOW_S]
        if len(recent) < len(_PANEL_LABELS) or self.game_state not in BATTLE_STATES:
            return
        age = self.hud_telemetry_age_s()
        if age < BATTLE_HUD_LOST_NO_TELEMETRY_S:
            logger.info("Analyzer: every weapon-panel crop is silent but speed or altitude "
                        "read %.0f s ago — the panel moved, the battle stays (ADR 195)", age)
            return
        logger.warning("\033[93m📋 Analyzer: no weapon panel and no speed or altitude for "
                       "%.0f s in %s — the battle HUD is gone, reclassifying via GAME_UNKNOWN "
                       "(ADR 195)\033[0m", age, self.game_state.name)
        self._panel_silent_ts.clear()
        self._trigger("battle_hud_lost")

    def _lobby_recheck_crops(self):
        """Return the crop names a stale lobby re-check may legitimately use.

        A match can be genuinely starting while some lobby prompts remain on the
        screen briefly, but the only safe fallback is to detect the lobby is
        still present and walk back to GAME_LOBBY. READY may persist on the
        lobby screen while the FSM already entered GAME_STARTING, so it must be
        considered equivalent evidence to PLAY for this guard.
        """
        return [crop for crop in ("PLAY", "READY") if crop in self.crops]

    def stop_if_lobby_on_screen(self) -> None:
        """ADR 169: 'z' landed in a battle state; is that battle really there?

        A GAME_STARTING health probe can confirm lobby digits and enter a battle
        that does not exist (2026-11-01 09:16:09: HP:73 over the PLAY button),
        and a stop deferred to "the next lobby" then waits while sitting in it.
        PLAY or READY on the newest frame means there is no round to finish, so
        this walks the FSM back and the main loop's safe point fires on its next
        tick.

        On the OCR pool because the caller is the key listener's thread, which
        also hears the takeover keys (SAF-001), and readers are thread-local.
        Both conditions are read again after the OCR: a second press can cancel
        the stop while it runs.
        """
        with self._click_to_frame_lock:
            frame = self._click_to_latest_frame
            frame_ts = self._click_to_frame_ts
        executor = self.ocr_executor
        if frame is None or executor is None or time.time() - frame_ts > 3.0:
            return
        images = {crop: _crop_for_ocr(frame, self.crops[crop][:4])
                  for crop in self._lobby_recheck_crops()}

        def _read():
            try:
                for crop, image in images.items():
                    detected, _, _ = _process_text_region(image, self.crops[crop].text or [])
                    if not detected:
                        continue
                    state = self.game_state
                    if state in BATTLE_STATES and self._round_start_suppressed():
                        logger.warning(
                            "\033[93m🏁 FINISH ROUND: %s is on screen in %s — no round "
                            "in progress, stopping now (ADR 169)\033[0m", crop, state.name)
                        self._trigger("manual_reset")
                    return
            except Exception:
                logger.exception("Analyzer: lobby read for the pending stop failed")

        try:
            executor.submit(_read)
        except RuntimeError as e:
            logger.debug("Analyzer: lobby read not submitted (%s)", e)

    def note_liveness_stall(self, stalled: bool) -> None:
        """Record whether the liveness guard reports a stall (ADR 093 soft limit).

        Called by the main loop every tick. Gates the parts dialog (Anomaly 004),
        which waits for this so an operator who is present picks the jet first.
        """
        self._liveness_stalled = bool(stalled)

    def _stall_recovery_targets(self, state):
        """Return the stall-recovery crops eligible to act right now (ADR 084).

        Empty during healthy operation — these actions leave squads and dismiss
        modals sitting next to an "Exit to Desktop" button, so the gate is
        deliberately tighter than the popup crops': an unclassifiable state that
        has PERSISTED, not merely occurred.
        """
        targets = []
        now = time.time()
        if (state in STALL_ACTION_STATES
                and self._stall_state_since
                and now - self._stall_state_since >= self._stall_action_after_s):
            targets.extend(c for c in STALL_RECOVERY_CROPS if c in self.crops)
        # ADR 087 independent gate: a sustained GAME_LOBBY blackout is a real
        # stall, but GAME_LOBBY is not in STALL_ACTION_STATES so the batch above
        # never runs for it. The ESC pressed on every LOBBY_STALL beat is what
        # OPENS the "Exit to Desktop" dialog, whose own crop then goes unscanned
        # — wingman deadlocks against a modal it created (2026-08-21, 8 minutes,
        # 187 blank cycles; the captured frame shows Exit highlighted as the
        # default button).
        #
        # Deliberately narrower than the batch above: ONLY the dialog wingman
        # can create itself, whose action is a Cancel click. STALL_RETRY and
        # STALL_AIRCRAFT stay gated on a genuinely unclassifiable state.
        if (self._lobby_blackout_since
                and now - self._lobby_blackout_since >= self._stall_action_after_s
                and "STALL_EXIT_TO_DESKTOP" in self.crops
                and "STALL_EXIT_TO_DESKTOP" not in targets):
            targets.append("STALL_EXIT_TO_DESKTOP")
        # ADR 093: a full-screen PROFILE overlay is neither the lobby, nor a
        # calibrated popup, nor the exit dialog, so on 2026-08-24 all three
        # recovery paths found nothing and wingman sat inert for 110 minutes.
        # Eligible on the same blackout gate and for the same reason as the
        # dialog above: the action is a close-button click, strictly
        # de-escalating, with no destructive control beside it.
        if (self._lobby_blackout_since
                and now - self._lobby_blackout_since >= self._stall_action_after_s
                and "STALL_PROFILE" in self.crops
                and "STALL_PROFILE" not in targets):
            targets.insert(0, "STALL_PROFILE")
        # Anomaly 006: the "CHOOSE REWARDS" overlay opens over a lobby that
        # still classifies as GAME_LOBBY, so it needs this gate too (2026-10-02:
        # the lobby sat behind it until the operator picked by hand).
        # It is not a de-escalating dismiss: it commits a reward. The operator
        # decided the choice on 2026-10-02 (the middle one, then accept).
        if (self._lobby_blackout_since
                and now - self._lobby_blackout_since >= self._stall_action_after_s
                and "STALL_CHOOSE_REWARDS" in self.crops
                and "STALL_CHOOSE_REWARDS" not in targets):
            targets.insert(0, "STALL_CHOOSE_REWARDS")
        # The INVITE PLAYERS screen opens over a lobby the FSM still calls
        # GAME_LOBBY (2026-10-11: a click on a party slot's "+"). Until now only
        # the ADR 093 ESC ceiling closed it, about 130 s later each time. The
        # action is that same ESC, on a screen identified by its title, so it
        # is de-escalating like the two dismisses above.
        if (self._lobby_blackout_since
                and now - self._lobby_blackout_since >= self._stall_action_after_s
                and "STALL_INVITE_PLAYERS" in self.crops
                and "STALL_INVITE_PLAYERS" not in targets):
            targets.append("STALL_INVITE_PLAYERS")
        # The SELECT GAME MODE screen, the same case: on 2026-12-04 15:57
        # REVEAL_ALL's blind second click (it has to stay blind, ADR 196 D10)
        # landed on the lobby's mode tile above PLAY and opened it. The FSM
        # still says GAME_LOBBY, so the ADR 087 suppression held ESC back
        # until the operator pressed it. ESC is the screen's own BACK.
        if (self._lobby_blackout_since
                and now - self._lobby_blackout_since >= self._stall_action_after_s
                and "STALL_SELECT_GAME_MODE" in self.crops
                and "STALL_SELECT_GAME_MODE" not in targets):
            targets.append("STALL_SELECT_GAME_MODE")
        # Anomaly 005's reward crate also opens over a lobby the FSM calls
        # GAME_LOBBY: on 2026-11-19 05:14 a "+300 SILVER" crate sat there until
        # the 900 s liveness limit ended the session, ESC every 45 s doing
        # nothing. The action opens a reward already owned and commits
        # nothing, so it is de-escalating like the dismisses above (ADR 196 D7).
        if (self._lobby_blackout_since
                and now - self._lobby_blackout_since >= self._stall_action_after_s
                and "STALL_PARTS_CRATE" in self.crops
                and "STALL_PARTS_CRATE" not in targets):
            targets.append("STALL_PARTS_CRATE")
        # Anomaly 004: the "SELECT AN AIRCRAFT TO RECEIVE PARTS" overlay opens
        # over a lobby that still classifies as GAME_LOBBY (2026-11-04, 9 min by
        # hand; 2026-11-09, the 900 s liveness limit ended the session) and at a
        # start in GAME_UNKNOWN (2026-11-10). Not de-escalating: it assigns the
        # parts, on the operator's rule of 2026-11-10 (the second jet, then
        # CONFIRM). Gated on the liveness guard's stall, not on the 15 s dwell,
        # so an operator who is present has that long to choose (2026-11-13).
        if (self._liveness_stalled
                and state in STALL_PARTS_STATES
                and STALL_PARTS_CROP in self.crops
                and STALL_PARTS_CROP not in targets):
            targets.insert(0, STALL_PARTS_CROP)
        # Independent gate: a stuck UNREADY blocks classification outright, so it
        # is timed from the UNREADY read itself rather than from the state.
        # Only in the unclassified states that reason is about: on 2026-11-19
        # 18:36 it left a 3-min-old squad from GAME_WAITING while the leader's
        # queue cycled every 25 s. A classified squad lobby waits for the
        # squad_no_battle_s gate below (ADR 196 D4).
        if (self._unready_since
                and state in STALL_ACTION_STATES
                and now - self._unready_since >= self._stall_unready_dwell_s
                and STALL_UNREADY_CROP in self.crops):
            targets.append(STALL_UNREADY_CROP)
        # Second gate for the same crop: a squad lobby that produces no battle.
        # On 2026-10-11 the lobby showed READY for 7h23m after an accepted
        # invite. The leader never launched, and for most of it a "...in
        # progress, try again" dialog rejected every READY click, so the button
        # never read UNREADY and the gate above could not open.
        if (self._squad_lobby_since
                and now - self._squad_lobby_since >= self._stall_squad_no_battle_s
                and STALL_UNREADY_CROP in self.crops
                and STALL_UNREADY_CROP not in targets):
            targets.append(STALL_UNREADY_CROP)
        return targets

    def _note_lobby_button(self, verdict: str) -> None:
        """Track how long the lobby has been a squad lobby with no battle.

        PLAY is the solo lobby's button; READY and UNREADY are the squad's. The
        clock starts on the first squad read and later ones do not restart it: a
        popup can hide the button for most of each matchmaking attempt. Only a
        PLAY read or a battle (`on_enter_GAME_BATTLE`) clears it.
        """
        if verdict == "PLAY":
            self._squad_lobby_since = 0.0
            self._play_seen_ts = time.time()
        elif self._squad_lobby_since == 0.0:
            self._squad_lobby_since = time.time()

    def squad_leave_pending(self) -> bool:
        """True once a squad lobby has gone `squad_no_battle_s` with no battle.

        The red X is armed from then on (`_stall_recovery_targets`), so nothing
        may click READY: on 2026-10-11 each READY click raised a dialog that
        dimmed the lobby for the rest of the matchmaking attempt, leaving the
        red X a few clear seconds in every three minutes.
        """
        since = self._squad_lobby_since
        return bool(since) and time.time() - since >= self._stall_squad_no_battle_s

    def note_invite_accepted(self) -> None:
        """A newly joined squad gets its own `squad_no_battle_s`.

        On 2026-11-19 the clock from a 09:12 squad that never launched was
        still running when a 10:14 invite was accepted, so 2 min into the new
        squad wingman refused READY ("no battle for 64 min") and tried to
        leave it. The UNREADY dwell belonged to the old squad too.
        """
        if self._squad_lobby_since:
            logger.info("INVITED accepted — squad clock restarted (the previous squad "
                        "had gone %.0f min without a battle)",
                        (time.time() - self._squad_lobby_since) / 60.0)
        self._squad_lobby_since = 0.0
        self._unready_since = 0.0

    def join_refused_recently(self, window_s: float = JOIN_REFUSED_WAITING_S) -> bool:
        """True if "Unable to join" refused a READY in the last `window_s` (ADR 196 D8)."""
        return bool(self._join_refused_ts) and time.time() - self._join_refused_ts < window_s

    def _save_collect_miss(self, frame) -> None:
        """Save the frame where COLLECT was read but no orange button found.

        ADR 196 D9: on 2026-11-20 06:33:33 (Day 7) the text read and the
        button search came up empty, with no frame to say why. At most one
        frame every 10 minutes, under the capture budget.
        """
        now = time.time()
        if now - self._collect_miss_saved_ts < 600.0:
            return
        self._collect_miss_saved_ts = now
        try:
            from . import capture_budget
            out = Path("test_screenshots/unknown_anomalies")
            if not capture_budget.admit(out, "EVENT_COLLECT miss"):
                return
            out.mkdir(parents=True, exist_ok=True)
            path = out / time.strftime("collect_miss_%Y%m%d_%H%M%S.png")
            cv2.imwrite(str(path), frame)
            logger.warning("EVENT_COLLECT: no orange button in the COLLECT row — "
                           "frame saved to %s", path)
        except Exception:
            logger.exception("EVENT_COLLECT: could not save the miss frame")

    def collect_crop(self) -> "CropCoords | None":
        """The COLLECT button the last popup scan found, or None (ADR 196 D9)."""
        return self._collect_crop

    def find_red_x(self, frame, search_y=None) -> "CropCoords | None":
        """The PARTY panel's red X in `frame`, in the band `search_y` (the configured one
        when None), or None (ADR 196 D2, ADR 269)."""
        return locate_red_x(frame, self.crops[STALL_UNREADY_CROP],
                            search_y or self._red_x_search_y)

    def _squad_not_ready(self, crop: str, text) -> None:
        """The lobby reads WAITING, CLICK TO UNREADY: this player is ready and the squad is
        not. GAME_WAITING, unless the squad is one to leave (ADR 269)."""
        self._note_lobby_button("UNREADY")
        if self._ask(self._lobby_errand_pending, "lobby errand", "UNREADY"):
            return
        logger.info("\033[93m📋 Lobby quick-scan: %s reads UNREADY (text='%s') → GAME_WAITING\033[0m", crop, text)
        self._last_lobby_play_click_ts = time.time()
        self._trigger("play_clicked")

    def red_x_crop(self) -> CropCoords:
        """The red X where the last stall scan read it, else the calibrated crop."""
        return self._red_x_crop or self.crops[STALL_UNREADY_CROP]

    def _note_unready(self, text) -> None:
        """Start or continue the UNREADY dwell behind the squad-leave gate.

        ADR 084: tracked here rather than per-state. An UNREADY read makes
        scan_region_for_play_button return None, which also makes
        _classify_unknown_state fail, so a stuck UNREADY strands the FSM in
        GAME_UNKNOWN indefinitely — the dwell has to accumulate across whatever
        state we are in.
        """
        if self._unready_since == 0.0:
            self._unready_since = time.time()
        self._note_lobby_button("UNREADY")
        logger.info(
            "Analyzer: UNREADY detected (text='%s') — suppressing PLAY click (%.0fs)",
            text, time.time() - self._unready_since)

    def _event_refresh_holds_lobby(self, state):
        return state == GameState.GAME_LOBBY and self._event_refresh_recheck_after > 0.0

    def _popup_crops_for_scan(self, popup_crops, now):
        if (self._event_refresh_recheck_after > 0.0
                and now < self._event_refresh_recheck_after):
            return [crop for crop in popup_crops if crop != "event_refresh"]
        return popup_crops

    def _run_game_lobby_quick_scan(self):
        """Scan lobby crops every 1s while in a POPUP_DISMISS_STATES state.

        Lobby crops and popup crops are submitted in separate batches so popup OCR
        can use a fresher frame than the one used for CANCEL / PLAY detection.

        Popup scan fires every 5s in all participating states unless a PLAY/READY
        click happened within the last 5s; CANCEL/PLAY scan fires every cycle in
        GAME_LOBBY; CANCEL alone is also scanned every cycle in GAME_WAITING so a
        brief CANCEL window is not missed between main-loop 3-second polling
        intervals. GAME_UNKNOWN runs the popup batch ONLY (ADR 074): a modal
        popup there hides every classification marker, so dismissal is the sole
        recovery path.
        """
        lobby_crops = [c for c in ("CANCEL", "UNREADY", "PLAY", "READY") if c in self.crops]
        # Must cover every dismissible crop the GAME_LOBBY state declares in
        # _STATE_CROPS, or a screen wingman has a calibrated crop for is never
        # scanned. TAP_HERE_TO_CONTINUE and FINAL_CONTINUE were declared there
        # and missing here: a PILOT LEVEL UP screen ("Tap Here to Continue")
        # stranded the lobby for 40 minutes on 2026-08-22 08:40 while the crop
        # that dismisses it sat unused. test_lobby_popup_coverage guards the
        # two lists against drifting apart again.
        popup_crop_names = ["INVITED", "CREATION_FAILED", "UNABLE_TO_JOIN", "EVENT_COLLECT",
                            "REVEAL_ALL", "SILVER",
                            "UNLOCK_CLOSE", "INSPECT", "event_refresh",
                            "NEW_FLIGHT_PASS", "TAP_HERE_TO_CONTINUE",
                            "FINAL_CONTINUE", "PARTY_ENDED"]
        popup_crops = [c for c in popup_crop_names if c in self.crops]

        if not lobby_crops and not popup_crops:
            logger.warning("Lobby quick-scan: no crops configured — thread exiting")
            return

        last_popup_scan_ts = 0.0
        last_stall_scan_ts = 0.0
        lobby_stall_since = 0.0  # timestamp when stall (no crops detected) first started

        while not self._lobby_quick_scan_stop.is_set():
            # One-second tick, cut short by wake_lobby_scan() (Enter ending
            # lobby manual) or by cleanup() setting the stop.
            self._lobby_quick_scan_wake.wait(timeout=1.0)
            self._lobby_quick_scan_wake.clear()
            if self._lobby_quick_scan_stop.is_set():
                break
            cycle_start = time.time()
            state = self.game_state
            if state != GameState.GAME_LOBBY:
                self._event_refresh_recheck_after = 0.0
            event_refresh_holds_lobby = self._event_refresh_holds_lobby(state)
            if state != GameState.GAME_LOBBY:
                # Stall tracking only applies while continuously in GAME_LOBBY — clear it
                # here so a later re-entry (e.g. after a GAME_WAITING excursion) starts
                # counting fresh instead of comparing against a stale timestamp.
                lobby_stall_since = 0.0
                self._lobby_blackout_since = 0.0
            # ADR 084: dwell in an unclassifiable state, reset on any classified state
            # so a brief GAME_UNKNOWN blip mid-transition never opens the gate.
            if state in STALL_ACTION_STATES:
                if self._stall_state_since == 0.0:
                    self._stall_state_since = time.time()
            else:
                self._stall_state_since = 0.0
            # ADR 074: GAME_UNKNOWN participates for the POPUP batch only —
            # lobby crops stay excluded there: classification owns marker
            # detection in GAME_UNKNOWN, and clicking PLAY/CANCEL from an
            # unclassified state would be wrong.
            if (state not in POPUP_DISMISS_STATES and state not in LOBBY_RECHECK_STATES
                    and state not in BATTLE_STATES):
                continue
            if state == GameState.GAME_LOBBY and self.lobby_errand_active():
                # ADR 166: wingman is on a menu page of its own. Nothing here
                # may click, dismiss or count a stall until it is back.
                lobby_stall_since = 0.0
                self._lobby_blackout_since = 0.0
                continue
            # SAF-001.5: the operator has the lobby. Read CANCEL and UNREADY so
            # the FSM follows a match they start; click, dismiss and count no
            # stall. A menu of theirs is not a stall.
            operator_holds = state not in BATTLE_STATES and self.lobby_manual_active()
            if operator_holds:
                lobby_stall_since = 0.0
                self._lobby_blackout_since = 0.0

            executor = self.ocr_executor
            if executor is None:
                continue

            # Bound to the whole try/finally below: the cleanup cancels whatever
            # is left in these, and must never raise NameError over the real
            # exception when a cycle fails before they are populated.
            lobby_futures = {}
            popup_futures = {}
            try:
                # --- CANCEL / UNREADY / PLAY / READY ---
                # GAME_LOBBY: scan all lobby crops.
                # GAME_WAITING: scan CANCEL only — provides 1-second detection cadence
                # instead of relying solely on the 3-second main-loop poll, which can
                # miss a brief CANCEL window (e.g. squad-READY → match-found flow).
                if state not in LOBBY_RECHECK_STATES and self._starting_play_streak:
                    self._starting_play_streak = 0
                if state not in BATTLE_STATES and self._battle_play_streak:
                    self._battle_play_streak = 0
                lobby_futures = {}
                lobby_scan_start = None
                handled = False
                play_clicked_this_cycle = False

                if state == GameState.GAME_LOBBY and operator_holds:
                    crops_to_scan = [c for c in ("CANCEL", "UNREADY") if c in lobby_crops]
                elif state == GameState.GAME_LOBBY:
                    crops_to_scan = [] if event_refresh_holds_lobby else lobby_crops
                elif state == GameState.GAME_WAITING:
                    crops_to_scan = [c for c in ("CANCEL",) if c in self.crops]
                elif state in BATTLE_STATES:
                    # ADR 195: read PLAY/READY only, never click from a battle state.
                    crops_to_scan = self._lobby_recheck_crops()
                elif state in LOBBY_RECHECK_STATES:
                    # ADR 102: a stale lobby prompt can still be visible while the FSM
                    # has already entered GAME_STARTING. Scan the same lobby crops the
                    # lobby itself uses for evidence, but do not click from here — the
                    # recheck walks the state back and the ordinary lobby path does the
                    # actual click once the FSM is back in GAME_LOBBY.
                    crops_to_scan = self._lobby_recheck_crops()
                else:
                    # GAME_UNKNOWN / GAME_STARTING_STALLED: popup batch only
                    # (ADR 074) — no lobby-crop clicking from those states.
                    crops_to_scan = []
                if crops_to_scan:
                    with self._click_to_frame_lock:
                        frame = self._click_to_latest_frame
                        frame_ts = self._click_to_frame_ts

                    if frame is not None:
                        frame_age = time.time() - frame_ts
                        if frame_age > 3.0:
                            logger.debug(
                                "Lobby quick-scan: skipping stale lobby frame (%.1fs old)",
                                frame_age,
                            )
                        else:
                            lobby_scan_start = time.time()
                            for crop in crops_to_scan:
                                # ADR 103: crop-and-copy HERE, so a queued task
                                # holds tens of KB instead of the 6.9 MB frame.
                                lobby_futures[crop] = executor.submit(
                                    _process_text_region,
                                    _crop_for_ocr(frame, self.crops[crop][:4]),
                                    self.crops[crop].text or [],
                                )

                if state == GameState.GAME_LOBBY:
                    for crop in ("CANCEL", "UNREADY"):
                        if crop not in lobby_futures:
                            continue
                        try:
                            detected, _, text = lobby_futures[crop].result(timeout=20)
                        except Exception as e:
                            logger.warning("Lobby quick-scan: %s result failed: %s", crop, e)
                            continue
                        if detected:
                            if crop == "UNREADY":
                                # UNREADY means this player already clicked READY and is waiting
                                # for squad members. The correct transition is play_clicked →
                                # GAME_WAITING, not cancel_detected → GAME_STARTING.
                                self._squad_not_ready(crop, text)
                            else:
                                logger.info(
                                    "\033[92m✓ Lobby quick-scan: CANCEL detected (text='%s') → GAME_STARTING\033[0m",
                                    text)
                                self._trigger("cancel_detected")
                            handled = True
                            break

                if not handled and state == GameState.GAME_WAITING and "CANCEL" in lobby_futures:
                    try:
                        detected, _, text = lobby_futures["CANCEL"].result(timeout=20)
                    except Exception as e:
                        logger.warning("Lobby quick-scan: CANCEL result failed in GAME_WAITING: %s", e)
                        detected = False
                    if detected:
                        logger.info(
                            "\033[92m✓ Lobby quick-scan: CANCEL detected in GAME_WAITING (text='%s') → GAME_STARTING\033[0m",
                            text)
                        self._trigger("cancel_detected")
                        handled = True
                    else:
                        logger.debug("Lobby quick-scan: CANCEL not found in GAME_WAITING")

                if not handled and state in LOBBY_RECHECK_STATES:
                    detected = False
                    detected_crop = None
                    for crop in self._lobby_recheck_crops():
                        if crop not in lobby_futures:
                            continue
                        try:
                            detected, _, text = lobby_futures[crop].result(timeout=20)
                        except Exception as e:
                            logger.warning(
                                "Lobby quick-scan: %s result failed in %s: %s",
                                crop, state.name, e)
                            detected = False
                        if detected:
                            detected_crop = crop
                            break
                    if detected:
                        self._starting_play_streak += 1
                        if self._starting_play_streak >= STARTING_PLAY_CONFIRM_READS:
                            logger.warning(
                                "\033[93m📋 Lobby quick-scan: %s still visible after "
                                "%d reads in %s — the match never started, "
                                "returning to GAME_LOBBY (ADR 102)\033[0m",
                                detected_crop, self._starting_play_streak, state.name)
                            # The suppression exists to stop a second click on a
                            # PLAY that worked. This is the proof it did not, so
                            # clearing it is the point — otherwise the lobby is
                            # re-entered and then sits for the rest of the 60 s
                            # window without clicking.
                            self._last_lobby_play_click_ts = 0.0
                            self._starting_play_streak = 0
                            self._trigger("starting_play_visible")
                        else:
                            logger.info(
                                "Lobby quick-scan: %s visible in %s (%d/%d reads)",
                                detected_crop, state.name, self._starting_play_streak,
                                STARTING_PLAY_CONFIRM_READS)
                    elif self._starting_play_streak:
                        logger.debug(
                            "Lobby quick-scan: stale lobby crop no longer visible in %s — "
                            "streak reset", state.name)
                        self._starting_play_streak = 0
                    handled = True

                if not handled and state in BATTLE_STATES:
                    self._battle_lobby_check(state, lobby_futures)
                    handled = True

                if not handled and state == GameState.GAME_LOBBY:
                    for crop in ("PLAY", "READY"):
                        if crop not in lobby_futures:
                            continue
                        try:
                            detected, _, text = lobby_futures[crop].result(timeout=20)
                        except Exception as e:
                            logger.warning("Lobby quick-scan: %s result failed: %s", crop, e)
                            continue
                        if not detected:
                            continue
                        self._note_lobby_button(crop)
                        if _lobby_crop_verdict(crop, text) == "UNREADY":
                            # ADR 102 rev 2: the READY crop now covers the whole
                            # button, so it also reads the UNREADY state. Same
                            # branch as the UNREADY crop above: already ready,
                            # waiting for the squad, and never a second click.
                            self._squad_not_ready(crop, text)
                            handled = True
                            break
                        click_age = time.time() - self._last_lobby_play_click_ts
                        if click_age < LOBBY_PLAY_RETRY_S:
                            logger.debug(
                                "Lobby quick-scan: %s visible but retry suppressed (%.1fs since last click)",
                                crop, click_age,
                            )
                            handled = True
                        elif self.game_state == GameState.GAME_STARTING:
                            logger.debug(
                                "Lobby quick-scan: %s visible but state is now GAME_STARTING — skipping click",
                                crop,
                            )
                            handled = True
                        elif self._round_start_suppressed():
                            # ADR 094: the operator asked to stop. Staying in
                            # GAME_LOBBY keeps the main loop's safe point true,
                            # so the deferred exit fires on the next tick.
                            logger.info(
                                "\033[93m🏁 FINISH ROUND: %s visible but exit is pending — "
                                "not starting another round\033[0m", crop,
                            )
                            handled = True
                        elif self.lobby_errand_active():
                            # ADR 166: a navigation began after this cycle's
                            # hold check; its clicks own the screen now.
                            handled = True
                        elif self._ask(self._lobby_errand_pending, "lobby errand", crop):
                            # ADR 166, ADR 256: a lobby errand goes first. ADR 267: a
                            # READY held for a missing seat is no squad that never flies.
                            self._squad_lobby_since = 0.0
                            if time.time() - self._lobby_errand_log_ts >= 10.0:
                                self._lobby_errand_log_ts = time.time()
                                logger.info("Lobby quick-scan: %s visible — held for a "
                                            "lobby errand (ADR 166, ADR 256)", crop)
                            handled = True
                        elif self.join_refused_recently(JOIN_REFUSED_HOLD_S):
                            # ADR 196 D8: each PLAY or READY raises "Unable to
                            # join" again while the server still has a queue
                            # for us (2026-11-19 22:00: three in 17 s; 2026-11-20
                            # 02:30, the solo PLAY, every 5 s). Wait it out.
                            if time.time() - self._join_hold_log_ts >= 30.0:
                                self._join_hold_log_ts = time.time()
                                logger.info(
                                    "\033[93m📋 Lobby quick-scan: %s visible but Unable to "
                                    "join refused it %.0fs ago — holding %s for %.0fs "
                                    "(ADR 196 D8)\033[0m", crop,
                                    time.time() - self._join_refused_ts, crop,
                                    JOIN_REFUSED_HOLD_S)
                            handled = True
                        elif crop == "READY" and self.squad_leave_pending():
                            # Staying in GAME_LOBBY with the lobby undimmed is
                            # what lets the stall batch below find the red X.
                            if time.time() - self._squad_hold_log_ts >= 60.0:
                                self._squad_hold_log_ts = time.time()
                                logger.info(
                                    "\033[93m📋 Lobby quick-scan: READY visible but this squad "
                                    "has produced no battle for %.0f min — not readying up, "
                                    "leaving it via the red X\033[0m",
                                    (time.time() - self._squad_lobby_since) / 60.0)
                            handled = True
                        elif not self.lobby_button_lit(frame, crop):
                            # ADR 209 D5: a lobby still loading shows the button
                            # greyed, and OCR reads it all the same; a click on it
                            # is lost, and QUEUE_FALLBACK can take the lost click
                            # for a match search (2026-12-06 08:25, 09:06). Read
                            # again next cycle.
                            if time.time() - self._greyed_log_ts >= 5.0:
                                self._greyed_log_ts = time.time()
                                logger.info("Lobby quick-scan: %s greyed — the lobby is "
                                            "still loading, not clicking yet (ADR 209)", crop)
                            handled = True
                        elif self.lobby_manual_active():
                            # SAF-001.5: operator_holds is read once, before the
                            # OCR batch. Enter pressed during the batch must still
                            # stop the click (2026-12-06 10:17:48.78: Enter, then
                            # READY clicked at 10:17:49.03 from a cycle begun before).
                            logger.info("Lobby quick-scan: %s visible but the operator "
                                        "took the lobby during the read — not clicking "
                                        "(SAF-001.5)", crop)
                            handled = True
                        else:
                            self.capture_waiting_cancel_baseline(frame)
                            logger.info(
                                "\033[93m📋 Lobby quick-scan: %s detected (text='%s') — clicking\033[0m",
                                crop, text,
                            )
                            self._last_lobby_play_click_ts = time.time()
                            # ADR 196 D8: only a dialog after this click refuses it.
                            self._join_refused_ts = 0.0
                            self.emit(GameEvent.LOBBY_PLAY_CLICK, crop, frame)
                            self._trigger("play_clicked")
                            handled = True
                            play_clicked_this_cycle = True
                        break

                    if operator_holds:
                        pass   # SAF-001.5: reset above, before the reads
                    elif not handled and lobby_futures:
                        if lobby_stall_since == 0.0:
                            lobby_stall_since = time.time()
                        if self._lobby_blackout_since == 0.0:
                            # ADR 087: total blackout duration. Separate from
                            # lobby_stall_since, which restarts on every ESC.
                            self._lobby_blackout_since = time.time()
                        elapsed_stall = time.time() - lobby_stall_since
                        logger.info(
                            "Lobby quick-scan: no lobby crops detected (stalled %.1fs)",
                            elapsed_stall,
                        )
                        if (elapsed_stall >= 10.0
                                and self.has_subscribers(GameEvent.LOBBY_STALL)):
                            logger.info("Lobby quick-scan: stall threshold reached")
                            self.emit(GameEvent.LOBBY_STALL)
                            lobby_stall_since = time.time()  # cooldown: next press after another 10s
                    elif handled:
                        lobby_stall_since = 0.0
                        self._lobby_blackout_since = 0.0

                if lobby_futures and lobby_scan_start is not None:
                    logger.debug(
                        "Lobby quick-scan: lobby batch completed in %.2fs",
                        time.time() - lobby_scan_start,
                    )

                # After a PLAY/READY click, skip popup OCR briefly so the main loop can
                # focus on GAME_WAITING CANCEL detection without spending this cycle on popups.
                popup_cooldown_remaining = 5.0 - (time.time() - self._last_lobby_play_click_ts)
                current_state_for_popup_gate = self.game_state
                do_popup_scan = (
                    bool(popup_crops)
                    and not operator_holds          # SAF-001.5
                    and not play_clicked_this_cycle
                    and popup_cooldown_remaining <= 0.0
                    and time.time() - last_popup_scan_ts >= 5.0
                    and current_state_for_popup_gate in POPUP_DISMISS_STATES
                )
                if bool(popup_crops) and popup_cooldown_remaining > 0.0:
                    logger.debug(
                        "Lobby quick-scan: popup scan suppressed for %.1fs after PLAY/READY click",
                        popup_cooldown_remaining,
                    )

                # --- Popup crops (both states, every 5s) ---
                popup_futures = {}
                popup_scan_start = None
                event_refresh_recheck_due = (
                    self._event_refresh_recheck_after > 0.0
                    and time.time() >= self._event_refresh_recheck_after
                )
                popup_scan_crops = self._popup_crops_for_scan(popup_crops, time.time())
                if do_popup_scan:
                    with self._click_to_frame_lock:
                        popup_frame = self._click_to_latest_frame
                        popup_frame_ts = self._click_to_frame_ts

                    if popup_frame is not None:
                        popup_frame_age = time.time() - popup_frame_ts
                        if popup_frame_age > 3.0:
                            logger.debug(
                                "Lobby quick-scan: skipping stale popup frame (%.1fs old)",
                                popup_frame_age,
                            )
                        else:
                            last_popup_scan_ts = time.time()
                            popup_scan_start = time.time()
                            for crop in popup_scan_crops:
                                popup_futures[crop] = executor.submit(     # ADR 103
                                    _process_text_region,
                                    _crop_for_ocr(popup_frame, self.crops[crop][:4]),
                                    self.crops[crop].text or [],
                                )

                if popup_futures:
                    # Re-check state before blocking on results. If we've transitioned out of
                    # GAME_LOBBY / GAME_WAITING while futures were queued (e.g. PLAY was clicked
                    # and we're now in GAME_STARTING), cancel queued futures and skip this batch
                    # entirely to avoid holding up the executor for 50+ seconds.
                    current_state_for_popup = self.game_state
                    if current_state_for_popup not in POPUP_DISMISS_STATES:
                        for f in popup_futures.values():
                            f.cancel()
                        logger.debug(
                            "Lobby quick-scan: popup futures cancelled — state changed to %s",
                            current_state_for_popup,
                        )
                        popup_futures = {}

                if popup_futures:
                    popup_detected = False
                    event_refresh_checked = False
                    event_refresh_detected = False
                    for crop in popup_scan_crops:
                        if crop not in popup_futures:
                            continue
                        try:
                            detected, _, text = popup_futures[crop].result(timeout=20)
                            if crop == "event_refresh":
                                event_refresh_checked = True
                            if detected:
                                logger.info(
                                    "Lobby quick-scan: popup '%s' detected (text='%s')",
                                    crop, text,
                                )
                                if crop == "event_refresh":
                                    event_refresh_detected = True
                                if crop == "UNABLE_TO_JOIN":
                                    self._join_refused_ts = time.time()
                                if crop == "EVENT_COLLECT":
                                    self._collect_crop = locate_collect_button(
                                        popup_frame, self.crops[crop])
                                    if self._collect_crop is None:
                                        self._save_collect_miss(popup_frame)
                                self.emit(GameEvent.LOBBY_POPUP_CLICK, crop)
                                if crop == "event_refresh":
                                    self._event_refresh_recheck_after = (
                                        time.time() + EVENT_REFRESH_RECHECK_S
                                    )
                                popup_detected = True
                                break
                            logger.debug("Lobby quick-scan: popup '%s' not found", crop)
                        except Exception as e:
                            logger.warning(
                                "Lobby quick-scan: popup '%s' scan failed: %s: %s",
                                crop, type(e).__name__, e,
                            )

                    if not popup_detected:
                        # The screen is popup-free: tells the ADR 074 recorder a
                        # prior dismissal actually worked, so a continuing stall
                        # is not blamed on popup handling.
                        if not self._event_refresh_recheck_after or event_refresh_checked:
                            self.emit(GameEvent.LOBBY_POPUP_ABSENT)

                    if (event_refresh_recheck_due and event_refresh_checked
                            and not event_refresh_detected):
                        self._event_refresh_recheck_after = 0.0
                        logger.info(
                            "Lobby quick-scan: event_refresh absent after 30s; "
                            "lobby scan resumed"
                        )

                    if popup_scan_start is not None:
                        logger.debug(
                            "Lobby quick-scan: popup batch completed in %.2fs%s",
                            time.time() - popup_scan_start,
                            " (detected)" if popup_detected else "",
                        )

                # --- Stall-recovery crops (ADR 084, gated on a real stall) ---
                stall_targets = [] if operator_holds else self._stall_recovery_targets(state)
                if stall_targets and time.time() - last_stall_scan_ts >= self._stall_scan_interval_s:
                    with self._click_to_frame_lock:
                        stall_frame = self._click_to_latest_frame
                        stall_frame_ts = self._click_to_frame_ts
                    if stall_frame is not None and time.time() - stall_frame_ts <= 3.0:
                        last_stall_scan_ts = time.time()
                        for crop in stall_targets:
                            scan_crop = self.crops[crop]
                            if crop == STALL_UNREADY_CROP:
                                scan_crop = self.find_red_x(stall_frame)
                                self._red_x_crop = scan_crop
                                if scan_crop is None:
                                    logger.debug("Stall recovery: '%s' not found "
                                                 "(no red in the party column)", crop)
                                    continue
                            read = _read_stall_crop(executor, crop, stall_frame, scan_crop)
                            if read is None:
                                continue
                            detected, text = read
                            if detected:
                                logger.warning(
                                    "\033[93m🔧 Stall recovery: '%s' detected (text='%s', state=%s)\033[0m",
                                    crop, text, state.name)
                                if crop == "STALL_EXIT_TO_DESKTOP":
                                    # ADR 087: ESC is what OPENS this modal, so
                                    # every ESC source must stand down while it
                                    # is up or they re-open what recovery closes.
                                    self._exit_dialog_seen_ts = time.time()
                                self.emit(GameEvent.STALL_RECOVERY_ACTION, crop)
                                break
                            if crop == "STALL_EXIT_TO_DESKTOP":
                                self._exit_dialog_seen_ts = 0.0
                            logger.debug("Stall recovery: '%s' not found", crop)

                cycle_elapsed = time.time() - cycle_start
                if cycle_elapsed > 15.0:
                    logger.warning(
                        "Lobby quick-scan: slow cycle %.1fs (OCR timeout or hung worker)",
                        cycle_elapsed,
                    )
                else:
                    logger.debug("Lobby quick-scan: cycle completed in %.2fs", cycle_elapsed)
            except RuntimeError:
                return  # executor shut down
            except Exception as e:
                logger.warning("Lobby quick-scan: scan failed: %s: %s", type(e).__name__, e)
            finally:
                # ADR 103: drop work this cycle never read. A cycle submits every
                # lobby crop but the handlers break on the first hit, so up to
                # three futures per cycle go unconsumed.
                #
                # This is NOT the memory fix and must not be mistaken for one:
                # cancel() leaves the _WorkItem in the executor queue until a
                # worker pops it, so a stalled pool releases nothing. The frames
                # are kept out of the queue by _crop_for_ocr at the submission
                # sites instead. What this buys is not running OCR that nobody
                # will read once the pool drains.
                # cancel() takes a lock, checks state and returns a bool; it does
                # not raise, so it needs no guard.
                for _fut in list(lobby_futures.values()) + list(popup_futures.values()):
                    _fut.cancel()

    def _empty_state(self):
        """Return empty game state for error cases."""
        return {
            'is_respawning': False,
            'respawn_confidence': 0.0,
            'respawn_method': None,
            'is_incoming': False,
            'incoming_confidence': 0.0,
            'incoming_method': None,
            'is_click_to': False,
            'click_to_method': None,
            'health': None,
            'game_battle_alive': False,
            'game_state': GameState.GAME_UNKNOWN,
        }

    def _classify_unknown_state(self, frame) -> "GameState | None":
        """Classify startup GAME_UNKNOWN frame into a known runtime state.

        Precedence: GAME_END_B > GAME_LOBBY > GAME_BATTLE.
        """
        if self.scan_region_for_click_to(frame):
            return GameState.GAME_END_B

        if self.scan_region_for_play_button(frame) is not None:
            return GameState.GAME_LOBBY

        # ADR 189: the battle HUD, not any digit in the HEALTH crop. A lone health
        # read called battle on the spawn intro's '7' (2026-11-18 10:05:13, 28 s
        # before the HUD) and launched the mission there: 34 of 45 November
        # classifications came over 20 s before a health of 20 or more.
        health_value = self._scan_region_for_health_value(frame)
        speed, altitude = self._scan_region_for_telemetry(frame)
        evidence = battle_hud_evidence(health_value, speed, altitude)
        if evidence is not None:
            logger.debug("Analyzer: GAME_UNKNOWN battle candidate by %s "
                         "(health=%s spd=%s alt=%s)", evidence, health_value, speed, altitude)
            return GameState.GAME_BATTLE
        if health_value is not None:
            logger.debug("Analyzer: GAME_UNKNOWN health=%s spd=%s alt=%s is no battle HUD",
                         health_value, speed, altitude)

        return None

    def _scan_region_for_telemetry(self, frame) -> "tuple[int | None, int | None]":
        """(speed, altitude) from the ALTITUDE_SPEED crop, or Nones (ADR 189)."""
        if "ALTITUDE_SPEED" not in self.crops:
            return (None, None)
        executor = self.ocr_executor
        if executor is None:
            return (None, None)
        try:
            crop = get_crop(frame, *self.crops["ALTITUDE_SPEED"][:4])
            speed, altitude, _ = executor.submit(_process_telemetry_region, crop).result(timeout=30)
            return (speed, altitude)
        except Exception as e:
            logger.debug("Analyzer: telemetry OCR failed in unknown classification: %s", e)
            return (None, None)

    def scan_region_for_click_to(self, frame) -> bool:
        """Synchronously scan the click_to crop for the end-of-round prompt."""
        if "click_to" not in self.crops:
            return False
        executor = self.ocr_executor
        if executor is None:
            return False
        try:
            region_frame = get_crop(frame, *self.crops["click_to"][:4])
            detected, _, _ = executor.submit(
                _process_text_region, region_frame, self.crops["click_to"].text or []
            ).result(timeout=30)
            return bool(detected)
        except Exception as e:
            logger.debug("Analyzer: click_to scan failed in unknown classification: %s", e)
            return False

    def _scan_region_for_health_value(self, frame) -> "int | None":
        """Return numeric health OCR value from HEALTH crop, or None if unavailable."""
        if "HEALTH" not in self.crops:
            return None
        try:
            health_frame = get_crop(frame, *self.crops["HEALTH"][:4])
            if not np.any(health_frame):
                return None
        except Exception as e:
            logger.debug("Analyzer: health crop failed in unknown classification: %s", e)
            return None

        executor = self.ocr_executor
        if executor is None:
            return None
        try:
            health_value, _ = executor.submit(_process_health_region, health_frame).result(timeout=30)
            return health_value
        except Exception as e:
            logger.debug("Analyzer: health OCR failed in unknown classification: %s", e)
            return None

    def reset_cache(self):
        """Reset OCR caches - useful when switching between different images/scenes."""
        with self._ocr_cache_lock:
            self._ocr_cache['timestamp'] = 0.0
            self._ocr_cache['result'] = (False, 0.0, None)
        with self._incoming_cache_lock:
            self._incoming_cache['timestamp'] = 0.0
            self._incoming_cache['result'] = (False, 0.0, None)
        with self._click_to_cache_lock:
            self._click_to_cache['timestamp'] = 0.0
            self._click_to_cache['result'] = (False, 0.0, None)
        self._incoming_last_positive_ts = 0.0
        # Operator, 2026-11-16: the flare roll holds until the warning has been
        # gone 2 s, so it needs the last pass that saw it, debounce or not.
        self._incoming_last_seen_ts = 0.0
        self._incoming_near_threshold_pending = False
        self._incoming_near_threshold_pending_ts = 0.0
        logger.debug("OCR caches reset")

    def detect_enemy_red(self, frame) -> bool:
        """Return True if the ENEMY_CLOSE_BY crop contains red pixels (enemy marker visible).

        Uses a pure HSV colour mask — no OCR, runs synchronously on the calling thread.
        Red wraps in HSV; the primary range [0–10] from enemy_hsv config is checked, plus
        the wrap-around range [170–180] is always included.
        """
        if "ENEMY_CLOSE_BY" not in self.crops:
            return False
        try:
            crop = get_crop(frame, *self.crops["ENEMY_CLOSE_BY"][:4])
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv, self._enemy_hsv_lower, self._enemy_hsv_upper)
            # Always include the wrap-around red range (hue 170–180)
            wrap_lower = np.array([170, self._enemy_hsv_lower[1], self._enemy_hsv_lower[2]], dtype=np.uint8)
            wrap_upper = np.array([180, self._enemy_hsv_upper[1], self._enemy_hsv_upper[2]], dtype=np.uint8)
            mask |= cv2.inRange(hsv, wrap_lower, wrap_upper)
            return bool(np.any(mask))
        except Exception as e:
            logger.warning("Analyzer: detect_enemy_red failed: %s", e)
            return False

    def detect_enemy_map_bearing(self, frame) -> dict:
        """Scan the MINIMAP crop for red enemy icons → relative bearing and distance.

        Pure HSV mask + connected components — no OCR, runs synchronously on
        the calling thread (same cost class as detect_enemy_red). The circle
        mask is cached per crop geometry. Fail-safe: missing crop or any
        exception returns bearing/radius None with zero counts.
        Design 003 / ADR 028.
        """
        empty = {"bearing_deg": None, "radius_frac": None, "blob_count": 0, "pixel_count": 0}
        if "MINIMAP" not in self.crops:
            return empty
        try:
            crop = get_crop(frame, *self.crops["MINIMAP"][:4])
            height, width = crop.shape[:2]
            cache = self._minimap_circle_cache
            if cache is None or cache[0] != width or cache[1] != height:
                radius_px = self._minimap_mask_radius_frac * min(width, height) / 2.0
                cache = (width, height, _minimap_circle_mask(width, height, radius_px))
                self._minimap_circle_cache = cache
            bearing_deg, radius_frac, blob_count, pixel_count = _scan_minimap_red(
                crop,
                self._enemy_hsv_lower,
                self._enemy_hsv_upper,
                self._minimap_mask_radius_frac,
                self._minimap_min_blob_px,
                self._minimap_max_blob_px,
                circle_mask=cache[2],
            )
            return {
                "bearing_deg": bearing_deg,
                "radius_frac": radius_frac,
                "blob_count": blob_count,
                "pixel_count": pixel_count,
            }
        except Exception as e:
            logger.warning("Analyzer: detect_enemy_map_bearing failed: %s", e)
            return empty

    def minimap_void_fraction(self, hsv, width: int, height: int,
                              radius: float) -> float:
        """Share of the minimap disc that is out-of-bounds space (ADR 133).

        Outside the arena renders dark and desaturated — measured V approx 51,
        S approx 0 on confirmed crossings, which is why an early V<45 test found
        nothing and read as "no void anywhere".

        This is an AREA measure, so unlike the span gate it does not care whether
        the boundary line arrives whole or in two hundred fragments. That is the
        entire reason it can corroborate a fragment the span gate would reject.

        Sampled inside `boundary_void_radius_frac` (0.78) of the disc to stay
        clear of the compass rim, whose dark ring would otherwise read as void on
        every frame regardless of position.
        """
        cache = self._minimap_void_cache
        if cache is None or cache[0] != width or cache[1] != height:
            cache = (width, height,
                     _minimap_circle_mask(width, height,
                                          self._boundary_void_radius_frac * radius))
            self._minimap_void_cache = cache
        disc = cache[2] > 0
        total = int(disc.sum())
        if total <= 0:
            return 0.0
        void = ((hsv[..., 2] < self._boundary_void_v_max)
                & (hsv[..., 1] < self._boundary_void_s_max) & disc)
        return float(int(void.sum()) / total)

    def minimap_present(self, frame) -> bool:
        """Is a minimap actually drawn on this frame? (ADR 117)

        GAME_BATTLE is not sufficient. Killcam, transition and cinematic frames
        are all in battle with no HUD, and 11 of the 40 blind frames captured on
        2026-09-05 were exactly that — 27.5% of a diagnostic budget spent on
        frames that cannot answer the question it was opened for.

        The test is the boundary-hue mask inside the minimap disc. It separates
        with an enormous margin and needs no new calibration: on that session's
        frames, every no-minimap frame held **5 or fewer** matching pixels and
        every real minimap held **558 or more**. The threshold sits in the gap
        and is nowhere near either edge.

        Deliberately NOT a check for the boundary itself — a minimap showing no
        boundary at all is precisely the evidence this capture wants.
        """
        if self.crops is None or "MINIMAP" not in self.crops:
            return False
        try:
            crop = get_crop(frame, *self.crops["MINIMAP"][:4])
            height, width = crop.shape[:2]
            radius = min(width, height) / 2.0
            if radius <= 0:
                return False
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv, self._boundary_hsv_lower, self._boundary_hsv_upper)
            mask &= _minimap_circle_mask(width, height,
                                         self._minimap_mask_radius_frac * radius)
            return int((mask > 0).sum()) > self._minimap_present_min_px
        except Exception as e:                # noqa: BLE001 - diagnostic only
            # Fail OPEN: a frame we cannot classify is still worth capturing.
            # The alternative silently stops the capture that exists to explain
            # a detector nobody can otherwise see failing.
            logger.debug("Analyzer: minimap_present failed: %s", e)
            return True

    def get_last_boundary_had_thin_component(self) -> bool:
        """Did the last detect_map_boundary() call find any component thin
        enough to plausibly be a real (if fragmented or too-short) boundary
        line? ADR 117 D9: distinguishes a tick with nothing line-like on
        screen at all (nothing to see — the aircraft isn't near an edge, or
        only thick terrain shares the boundary hue) from one where a
        plausible line fragment exists but didn't pass the full span+pixel-
        count acceptance — both read as `None` from detect_map_boundary()
        alone. A raw pixel COUNT (D8, superseded) could not make this
        distinction: rocky/dirt terrain trivially clears any count floor
        while never being thin enough to pass this shape check."""
        return self._last_boundary_had_thin_component

    def detect_map_boundary(self, frame) -> "tuple | None":
        """Nearest map-boundary point on the minimap, or None.

        Design 010, INSTRUMENTATION ONLY — nothing steers on this yet. Returns
        ``(nearest_dist_frac, forward_offset_frac, lateral_offset_frac)`` in
        units of the minimap radius, measured from the aircraft at the centre.
        Forward is along the nose (up): positive means the boundary lies ahead.
        Lateral is across it: positive means the nearest point is to the RIGHT.

        Measured on the Design 010 frames, across three different maps
        including a night one: Step0 (flying away) 0.59 / -0.59, Step1 (about
        to cross) 0.10 / +0.09, Step2 (outside) 0.62 / +0.61. The boundary is a
        HUD overlay drawn at a constant colour — hue 16.9-18.5 while the map
        background ranged V 66.6-118.4 — so the mask does not care which map is
        loaded.
        """
        if self.crops is None or "MINIMAP" not in self.crops:
            self._last_boundary_had_thin_component = False
            return None
        try:
            crop = get_crop(frame, *self.crops["MINIMAP"][:4])
            height, width = crop.shape[:2]
            radius = min(width, height) / 2.0
            if radius <= 0:
                self._last_boundary_had_thin_component = False
                return None
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv, self._boundary_hsv_lower, self._boundary_hsv_upper)
            cache = self._minimap_circle_cache
            if cache is None or cache[0] != width or cache[1] != height:
                r_px = self._minimap_mask_radius_frac * radius
                cache = (width, height, _minimap_circle_mask(width, height, r_px))
                self._minimap_circle_cache = cache
            mask &= cache[2]
            # ADR 108: reconnect the line before measuring it. The mask finds
            # the boundary — 550 to 1400 px of it on the nine 2026-09-03
            # crossing frames — but MetalStorm's minimap update left it thin and
            # antialiased, so it arrives as 20 to 174 fragments. The span filter
            # below then rejects every one of them, and the detector read
            # NOTHING on 81% of ticks: five of eight crossings that session had
            # no boundary reading in the 30 s before they happened.
            mask = cv2.morphologyEx(
                (mask > 0).astype(np.uint8) * 255, cv2.MORPH_CLOSE,
                self._boundary_close_kernel,
                iterations=self._boundary_close_iters)
            n_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
                (mask > 0).astype(np.uint8), connectivity=8)
            # Pick the most line-LIKE component, not the largest. Spatial
            # coherence alone is satisfied by a big terrain blob, and on the new
            # minimap that is what the largest component often is.
            #
            # The test is the component's LOCAL thickness — the largest
            # distance-to-background inside it. The boundary is a stroke of
            # fixed width, so this stays ~1.4 px however long or curved it runs;
            # a landmass is thick in the middle whatever its outline does.
            #
            # Two weaker tests were tried first and both failed on real data.
            # Bounding-box FILL rejects a straight line, which fills its own
            # thin box completely — caught by the synthetic tests. Aggregate
            # thinness (area / span^2) passes a large irregular blob, because a
            # ragged outline inflates the span: on 2026-09-03 desert terrain
            # read 0.334 against a 0.5 gate and produced 32 turns in 12 minutes,
            # one at round start with the aircraft nowhere near an edge.
            #
            # Measured on the live corpus: the real line runs 1.4-9.2 px and
            # terrain 34.5-50.2 px. Expressed as a fraction of the minimap
            # radius so it does not depend on capture resolution.
            min_span = self._boundary_min_span_frac * radius
            max_thick_px = self._boundary_max_thickness_frac * radius
            # ADR 133: accept a SHORTER fragment when the out-of-bounds void
            # says an edge is really there. The strict gate stands on its own —
            # this only ever lowers the bar, never raises it, so a frame that
            # passed before still passes.
            if self._boundary_relaxed_span_frac > 0:
                void_frac = self.minimap_void_fraction(hsv, width, height, radius)
                if void_frac > self._boundary_void_min_frac:
                    min_span = min(min_span,
                                   self._boundary_relaxed_span_frac * radius)
            # ADR 117 D9: a shape-aware "is anything line-LIKE on screen at
            # all" signal, independent of whether it passes the full
            # acceptance below (span + total pixel count). Computed for
            # EVERY component, not just ones already past the span filter —
            # a real line fragment can be thin but too short to span-qualify,
            # which is exactly the case the blind-frame capture wants to
            # keep as "worth a look," while a thick terrain blob (34.5-50.2
            # px, comment above) never qualifies regardless of its span or
            # total pixel count. Gated on the same _boundary_min_px floor
            # used below for the winning component, so a 1-2px noise speck
            # cannot masquerade as a "thin component."
            had_thin_component = False
            best = None
            cx_full = (width - 1) / 2.0
            cy_full = (height - 1) / 2.0
            thin_radial_limit = self._boundary_thin_component_max_radial_frac * radius
            for i in range(1, n_labels):
                area = int(stats[i, cv2.CC_STAT_AREA])
                comp = (labels == i).astype(np.uint8)
                thickness = cv2.distanceTransform(comp, cv2.DIST_L2, 3).max()
                if area >= self._boundary_min_px and thickness <= max_thick_px:
                    # ADR 117 D9: a thin, reasonably-sized component near the
                    # rim is very likely a compass-letter stroke fragment —
                    # letters are thin by construction, same as a real line —
                    # not evidence of one. See the radial-limit comment above.
                    cx_i, cy_i = centroids[i]
                    w_i = int(stats[i, cv2.CC_STAT_WIDTH])
                    h_i = int(stats[i, cv2.CC_STAT_HEIGHT])
                    elongation = max(w_i, h_i) / max(1, min(w_i, h_i))
                    if (np.hypot(cx_i - cx_full, cy_i - cy_full) <= thin_radial_limit
                            and elongation >= self._boundary_thin_component_min_elongation):
                        # ADR 117 D10: an aircraft flight-path trail is also
                        # thin, elongated, and can sit anywhere on the disc —
                        # none of the checks above catch it. A real boundary
                        # line curves smoothly (it is an arc of the arena
                        # edge, however far its true center of curvature
                        # sits); a trail traces the aircraft's actual
                        # maneuvering and fits no single circle well. See the
                        # residual-fraction comment on the config attribute.
                        comp_ys, comp_xs = np.nonzero(comp)
                        residual_frac, fit_r = _circle_fit_quality(
                            comp_xs, comp_ys, max(w_i, h_i))
                        # ADR 117 D11: a circular UI marker's rim is also a
                        # clean arc by curvature alone — it just belongs to a
                        # small circle (the icon itself), not the much larger
                        # arena edge. See the min-radius comment on the
                        # config attribute.
                        if (residual_frac <= self._boundary_thin_component_max_arc_residual_frac
                                and fit_r >= self._boundary_thin_component_min_arc_radius_frac * radius):
                            had_thin_component = True
                span = max(stats[i, cv2.CC_STAT_WIDTH],
                           stats[i, cv2.CC_STAT_HEIGHT])
                if span < min_span or span <= 0:
                    continue
                if thickness > max_thick_px:
                    continue
                if best is None or span > best[0]:
                    best = (span, i)
            self._last_boundary_had_thin_component = had_thin_component
            if best is None:
                return None
            ys, xs = np.nonzero(labels == best[1])
            if len(xs) < self._boundary_min_px:
                return None
            cx = (width - 1) / 2.0
            cy = (height - 1) / 2.0
            dx = xs - cx
            dy = ys - cy
            dist = np.hypot(dx, dy)
            i = int(np.argmin(dist))
            # ADR 122: the LATERAL component too, positive to the right of the
            # nose. It was computed here and thrown away, which left the turn
            # with no way to know which side the edge was on — so it always
            # rolled right, and half of those rolls turned INTO the boundary.
            return (float(dist[i] / radius), float(-dy[i] / radius),
                    float(dx[i] / radius))
        except Exception as e:
            logger.warning("Analyzer: detect_map_boundary failed: %s", e)
            self._last_boundary_had_thin_component = False
            return None

    def full_map_shown(self, frame) -> bool:
        """The game's full map is open on this frame and has finished drawing."""
        if not self._full_map.enabled:
            return False
        try:
            return self._full_map.shown(frame)
        except Exception as e:
            logger.warning("Analyzer: full_map_shown failed: %s", e)
            return False

    def full_map_covering(self, frame) -> bool:
        """Something with the full map's dark ring is on this frame, read or not."""
        if not self._full_map.enabled:
            return False
        try:
            return self._full_map.covering(frame)
        except Exception as e:
            logger.warning("Analyzer: full_map_covering failed: %s", e)
            return False

    def read_full_map(self, frame):
        """Where the aircraft is on the full map, as a `FullMapFix`, or None.

        Design 017, "The full map". INSTRUMENTATION ONLY: the survey logs it,
        nothing steers on it yet. None when the map is not open, has not
        finished drawing, or the own icon is not the one white mark in it.
        """
        if not self._full_map.enabled:
            return None
        try:
            return self._full_map.read(frame)
        except Exception as e:
            logger.warning("Analyzer: read_full_map failed: %s", e)
            return None

    def read_compass_heading(self, frame) -> "float | None":
        """Compass heading of the top of the minimap, 0 to 360, or None.

        Design 017 phase 4, INSTRUMENTATION ONLY: nothing steers on this yet.
        Read from the orange N on the minimap rim (`wingman/compass.py`). With
        the padlock camera off, the top of the minimap is the nose and this is
        the aircraft's heading; with it on, it is the camera's bearing, so the
        caller decides whether to use it.
        """
        if not self._compass.enabled or self.crops is None or "MINIMAP" not in self.crops:
            return None
        try:
            return self._compass.heading(get_crop(frame, *self.crops["MINIMAP"][:4]))
        except Exception as e:
            logger.warning("Analyzer: read_compass_heading failed: %s", e)
            return None

    def detect_terrain_ahead(self, frame) -> "float | None":
        """Sky fraction in the TERRAIN_FORWARD crop, or None if unreadable.

        HLDD 001 Phase 1 — instrumentation and (config-gated) emergency-climb
        trigger. Detects the ABSENCE of sky rather than the presence of any
        particular terrain color: terrain composition (rock, ice, grass,
        buildings) varies per map, so a positive per-color match doesn't
        generalize the way `detect_map_boundary`'s fixed-hue HUD stroke does
        — see docs/hldd/001-terrain-avoidance-hldd.md, "Why the original
        design doesn't fit."

        Returns the fraction of pixels classified as sky-like (broad blue
        hues or bright low-saturation cloud-white, `terrain_avoidance.sky_hsv`).
        A LOW fraction means the forward view is occluded by *something* —
        deliberately not classified further; see the HLDD's "Explicitly not
        attempted in Phase 1" note. The confirm-reads debounce and the
        sky_min_frac threshold live in `ClimbCondition.update_emergency`,
        not here — this method is instrumentation only, same division of
        responsibility as `detect_map_boundary`.
        """
        try:
            mask = self.terrain_sky_mask(frame)
            if mask is None:
                return None
            return float(np.count_nonzero(mask)) / float(mask.size)
        except Exception as e:
            logger.warning("Analyzer: detect_terrain_ahead failed: %s", e)
            return None

    def terrain_sky_mask(self, frame) -> "np.ndarray | None":
        """The sky-like pixels of the TERRAIN_FORWARD crop, as a 0/255 mask.

        The one place the sky test is computed: `detect_terrain_ahead` takes
        its fraction from this mask and the live HUD tints the same pixels
        (HLDD 001 Phase 1, "Overlay"), so what the operator sees is what the
        detector counted. None when the crop is missing or empty. Raises on
        a bad frame; callers own the handling. Reads only its argument and
        startup config, so the HUD's render thread may call it.
        """
        if self.crops is None or "TERRAIN_FORWARD" not in self.crops:
            return None
        crop = get_crop(frame, *self.crops["TERRAIN_FORWARD"][:4])
        if crop.size == 0:
            return None
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        return cv2.inRange(
            hsv, self._terrain_sky_hsv_lower, self._terrain_sky_hsv_upper)

    def detect_return_to_battle(self, frame) -> bool:
        """True while the RETURN TO BATTLE banner is on screen (Design 010).

        Colour test rather than OCR: the plate separates at 0.390 red fraction
        against 0.000-0.007 on frames without it, and instrumentation must not
        add an OCR crop to the tick budget. EJECTED occupies the same position
        with a dark plate and does NOT match, which is the distinction that
        matters — one is a warning, the other is the outcome.
        """
        try:
            x1, y1, x2, y2 = self._rtb_region
            h, w = frame.shape[:2]
            crop = frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]
            if crop.size == 0:
                return False
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            m = cv2.inRange(hsv, np.array([0, 90, 60], np.uint8),
                            np.array([10, 255, 200], np.uint8))
            m |= cv2.inRange(hsv, np.array([170, 90, 60], np.uint8),
                             np.array([179, 255, 200], np.uint8))
            frac = float((m > 0).mean())
            # Logged so min_red_frac can be tuned from the distribution of real
            # and false triggers rather than from the four calibration frames.
            # Raising it would cut wasted confirmations but risks MISSES, which
            # are the invisible failure here — OCR only ever retracts, never
            # adds — so it is left permissive and arbitrated instead.
            if frac >= self._rtb_min_frac:
                logger.debug("RTB: red_frac=%.3f (threshold %.3f)",
                             frac, self._rtb_min_frac)
            return bool(frac >= self._rtb_min_frac)
        except Exception as e:
            logger.warning("Analyzer: detect_return_to_battle failed: %s", e)
            return False

    def confirm_return_to_battle_async(self, frame, on_result) -> None:
        """OCR the banner ONCE per crossing to confirm the colour verdict.

        The colour test decides in 0.07 ms and drives the counting; this is the
        audit trail behind it, so a future red HUD element cannot silently
        inflate the crossing count. Submitted to the OCR pool rather than run
        inline: a read costs ~340 ms at p95, which is a fifth of the tick budget
        and must never land on the tick that detected the crossing.
        """
        try:
            # A NARROWER crop than the colour test uses. The colour test wants
            # the whole plate for a stable red fraction; the OCR only needs
            # enough of the middle to match a partial token, and the middle
            # slice reads in 63 ms against 123 ms for the full banner. Narrower
            # still (115 px) works for this banner but is not adopted: the
            # countdown digit shifts the centring, and there is only one banner
            # frame to validate against.
            x1, y1, x2, y2 = self._rtb_ocr_region
            h, w = frame.shape[:2]
            crop = frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)].copy()
            if crop.size == 0:
                return
            executor = self.ocr_executor
            if executor is None:
                return
            # Partial tokens, as the incoming crop does with MING / ARNING. A
            # narrowed crop degrades characters at the edges — measured reads
            # include 'ETURNTOBATTLE:' and 'JRNTOBATTE' — so matching the full
            # string would reject banners that are plainly present.
            fut = executor.submit(_process_text_region, crop,
                                  self._rtb_tokens)
            fut.add_done_callback(
                lambda f: on_result(f.result()[0], f.result()[2]))
        except Exception as e:
            logger.debug("Analyzer: RTB confirmation skipped: %s", e)

    def detect_friendly_map_components(self, frame) -> "list | None":
        """Friendly / objective minimap icons, same polar form as the enemy scan.

        ADR 028 revision 4. The enemy scan answers "where is the fight?"; this
        answers "where is the fight when nothing red is visible?", which on the
        measured frames is 57% of battle ticks. Same return shape, so the
        navigator can bin it through the identical ring logic.
        """
        if self.crops is None or "MINIMAP" not in self.crops:
            return None
        try:
            crop = get_crop(frame, *self.crops["MINIMAP"][:4])
            height, width = crop.shape[:2]
            cache = self._minimap_circle_cache
            if cache is None or cache[0] != width or cache[1] != height:
                radius_px = self._minimap_mask_radius_frac * min(width, height) / 2.0
                cache = (width, height, _minimap_circle_mask(width, height, radius_px))
                self._minimap_circle_cache = cache
            return _scan_minimap_components(
                crop,
                self._friendly_hsv_lower,
                self._friendly_hsv_upper,
                self._minimap_mask_radius_frac,
                self._minimap_min_blob_px,
                self._minimap_max_blob_px,
                circle_mask=cache[2],
                hue_wraps=False,   # green does not straddle the hue origin
            )
        except Exception as e:
            logger.warning("Analyzer: detect_friendly_map_components failed: %s", e)
            return None

    def detect_enemy_map_components(self, frame) -> "list | None":
        """Per-component polar scan of the MINIMAP crop (Design 003 revision 3).

        Returns a list of ``(bearing_deg, radius_frac, area_px)`` tuples —
        possibly empty (scan worked, nothing red) — or ``None`` when the crop
        is missing or the scan raises (fail-safe). Ring binning is
        policy-side: ``engage_nav.bin_rings``.
        """
        if "MINIMAP" not in self.crops:
            return None
        try:
            crop = get_crop(frame, *self.crops["MINIMAP"][:4])
            height, width = crop.shape[:2]
            cache = self._minimap_circle_cache
            if cache is None or cache[0] != width or cache[1] != height:
                radius_px = self._minimap_mask_radius_frac * min(width, height) / 2.0
                cache = (width, height, _minimap_circle_mask(width, height, radius_px))
                self._minimap_circle_cache = cache
            return _scan_minimap_components(
                crop,
                self._enemy_hsv_lower,
                self._enemy_hsv_upper,
                self._minimap_mask_radius_frac,
                self._minimap_min_blob_px,
                self._minimap_max_blob_px,
                circle_mask=cache[2],
            )
        except Exception as e:
            logger.warning("Analyzer: detect_enemy_map_components failed: %s", e)
            return None

    def scan_region_for_good_luck(self, frame) -> bool:
        """Synchronously scan the good_luck crop for 'Good Luck' text via OCR pool.

        Args:
            frame: Full BGR frame from screen capture.

        Returns:
            True if 'Good Luck' text is detected.
        """
        executor = self.ocr_executor
        if executor is None:
            logger.warning("Analyzer: OCR executor not available for Good Luck scan")
            return False
        try:
            region_frame = get_crop(frame, *self.crops["good_luck"][:4])
            # timeout=120: all the pool's workers initialize serially under _ocr_init_lock
            # (~6-8 s each = up to 104 s total). A 30 s timeout silently drops
            # detections when the assigned worker is still queued for init.
            detected, _, text = executor.submit(
                _process_text_region, region_frame, self.crops["good_luck"].text or []
            ).result(timeout=120)
            if detected:
                logger.info("Analyzer: 'Good Luck' detected in good_luck crop (text='%s')", text)
            else:
                logger.debug("Analyzer: 'Good Luck' not found in good_luck crop")
            return detected
        except Exception as e:
            logger.warning("Analyzer: Good Luck scan failed: %r", e)
            return False

    def scan_region_for_event_refresh(self, frame) -> bool:
        """Synchronously scan the event_refresh crop for 'Event refresh in progress' popup.

        Detects the popup by looking for 'again so' / 'AGAIN' in the OCR output,
        which appears in the 'try again so...' message of the popup.

        Args:
            frame: Full BGR frame from screen capture.

        Returns:
            True if the event refresh popup is detected.
        """
        executor = self.ocr_executor
        if executor is None:
            logger.warning("Analyzer: OCR executor not available for event refresh scan")
            return False
        try:
            region_frame = get_crop(frame, *self.crops["event_refresh"][:4])
            detected, _, text = executor.submit(
                _process_text_region, region_frame, self.crops["event_refresh"].text or []
            ).result(timeout=30)
            if detected:
                logger.info("Analyzer: 'Event refresh' popup detected in event_refresh crop (text='%s')", text)
            else:
                logger.debug("Analyzer: Event refresh popup not found in event_refresh crop")
            return detected
        except Exception as e:
            logger.warning("Analyzer: Event refresh scan failed: %s", e)
            return False

    def invite_dialog_shown(self, frame) -> "bool | None":
        """Whether a party-invite dialog is on `frame`, read as the quick-scan reads it.

        None when the frame or the read failed, so a caller cannot take a failed
        read for a closed dialog. On 2026-12-10 at 07:11:45 an ACCEPT click did not
        close the dialog, and the log said "accepted" anyway.
        """
        executor = self.ocr_executor
        if executor is None or frame is None or "INVITED" not in self.crops:
            return None
        try:
            crop = self.crops["INVITED"]
            detected, _, _text = executor.submit(
                _process_text_region, _crop_for_ocr(frame, crop[:4]), crop.text or []
            ).result(timeout=30)
            return bool(detected)
        except Exception as e:
            logger.warning("Analyzer: invite dialog read failed: %s: %s", type(e).__name__, e)
            return None

    def scan_region_for_play_button(self, frame) -> "str | None":
        """Scan PLAY, READY, and UNREADY crops in parallel.

        Returns the crop name (PLAY or READY) if the play button is detected,
        or None if neither is found or UNREADY is detected (suppresses clicking).
        """
        executor = self.ocr_executor
        if executor is None:
            logger.warning("Analyzer: OCR executor not available for play button scan")
            return None
        try:
            scan_crops = [c for c in ("PLAY", "READY", "UNREADY") if c in self.crops]
            futures = {
                crop: executor.submit(_process_text_region, get_crop(frame, *self.crops[crop][:4]), self.crops[crop].text or [])
                for crop in scan_crops
            }
            # Resolve UNREADY first; if detected, suppress clicking entirely
            if "UNREADY" in futures:
                detected, _, text = futures["UNREADY"].result(timeout=30)
                if detected:
                    self._note_unready(text)
                    return None
                logger.debug("Analyzer: UNREADY not found")
            for crop in ("PLAY", "READY"):
                if crop not in futures:
                    continue
                detected, _, text = futures[crop].result(timeout=30)
                if detected:
                    if _lobby_crop_verdict(crop, text) == "UNREADY":
                        # ADR 102 rev 2: the READY crop covers the whole button,
                        # so it reads the ready state too ('WAITING CLICK TO
                        # UNREADY'). Returned as READY, it had the GAME_WAITING
                        # re-click un-ready the player every 10 s and never
                        # started the dwell (2026-10-11).
                        self._note_unready(text)
                        return None
                    self._unready_since = 0.0
                    self._note_lobby_button(crop)
                    logger.info("Analyzer: '%s' detected in %s crop (text='%s')", crop, crop, text)
                    return crop
                logger.debug("Analyzer: '%s' not found in %s crop", crop, crop)
            self._unready_since = 0.0
            return None
        except Exception as e:
            logger.warning("Analyzer: Play button scan failed: %s", e)
            return None

    def read_after_round(self, frame) -> "frozenset | None":
        """ADR 209: the names of the `AFTER_ROUND_CROPS` a frame shows, read in
        one parallel batch. No side effects: the lobby scan does its own reads
        of the lobby buttons, with their bookkeeping, once the lobby is up.

        None when the frame could not be read (no OCR pool, no frame, a read
        that failed or timed out), as against an empty set for a frame read
        that shows none of the crops. ADR 217 (CR-020-03): the end-of-round
        watcher clicks the reward summary only on reads that succeeded."""
        executor = self.ocr_executor
        if executor is None or frame is None:
            return None
        try:
            futures = {
                crop: executor.submit(_process_text_region,
                                      _crop_for_ocr(frame, self.crops[crop][:4]),
                                      self.crops[crop].text or [])
                for crop in AFTER_ROUND_CROPS if crop in self.crops
            }
            return frozenset(crop for crop, fut in futures.items() if fut.result(timeout=30)[0])
        except Exception as e:
            logger.warning("Analyzer: after-round read failed: %s", e)
            return None

    def lobby_button_lit(self, frame, crop: str) -> bool:
        """ADR 209 D5: whether the PLAY or READY button in `frame` is lit. A
        lobby still loading shows the button greyed, and OCR reads its text all
        the same, but a click on it is lost (3 of the first 12 rounds on
        2026-12-06). No OCR: the grey level of the crop."""
        if frame is None or crop not in self.crops:
            return False
        try:
            region = get_crop(frame, *self.crops[crop][:4])
            if region is None or region.size == 0:
                return False
            grey = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY) if region.ndim == 3 else region
            return float(np.percentile(grey, 90)) >= LOBBY_BUTTON_LIT_P90
        except Exception as e:
            logger.debug("Analyzer: lobby button lit check failed: %s", e)
            return False

    def scan_region_for_leave(self, frame) -> bool:
        """Synchronously scan the LEAVE crop — the squad-leave confirmation
        button that can appear after clicking STALL_MULTI_PLAYER's red X.

        Returns True if LEAVE is visible, False if not found or the crop is
        not configured (e.g. not yet calibrated).
        """
        if "LEAVE" not in self.crops:
            logger.debug("Analyzer: LEAVE crop not configured — skipping scan")
            return False
        executor = self.ocr_executor
        if executor is None:
            logger.warning("Analyzer: OCR executor not available for LEAVE scan")
            return False
        try:
            region_frame = get_crop(frame, *self.crops["LEAVE"][:4])
            detected, _, text = executor.submit(
                _process_text_region, region_frame, self.crops["LEAVE"].text or []
            ).result(timeout=30)
            if detected:
                logger.info("Analyzer: LEAVE button detected (text='%s')", text)
            else:
                logger.debug("Analyzer: LEAVE button not found in LEAVE crop")
            return detected
        except Exception as e:
            logger.warning("Analyzer: LEAVE scan failed: %s", e)
            return False

    def scan_region_for_final_continue(self, frame) -> bool:
        """Synchronously scan the FINAL_CONTINUE crop — the end-of-round
        screen's lower-right CONTINUE button.

        Returns True if CONTINUE is visible, False if not found or the crop is
        not configured.
        """
        if "FINAL_CONTINUE" not in self.crops:
            logger.debug("Analyzer: FINAL_CONTINUE crop not configured — skipping scan")
            return False
        executor = self.ocr_executor
        if executor is None:
            logger.warning("Analyzer: OCR executor not available for FINAL_CONTINUE scan")
            return False
        try:
            region_frame = get_crop(frame, *self.crops["FINAL_CONTINUE"][:4])
            detected, _, text = executor.submit(
                _process_text_region, region_frame, self.crops["FINAL_CONTINUE"].text or []
            ).result(timeout=30)
            if detected:
                logger.info("Analyzer: CONTINUE button detected (text='%s')", text)
            else:
                logger.debug("Analyzer: CONTINUE button not found in FINAL_CONTINUE crop")
            return detected
        except Exception as e:
            logger.warning("Analyzer: FINAL_CONTINUE scan failed: %s", e)
            return False

    def scan_region_for_cancel(self, frame) -> bool:
        """Synchronously scan the CANCEL crop to confirm matchmaking is active.

        Returns True if the CANCEL button is visible (player is in the matchmaking
        queue), False if not found or the crop is not configured.
        """
        if "CANCEL" not in self.crops:
            logger.debug("Analyzer: CANCEL crop not configured — skipping scan")
            return False
        executor = self.ocr_executor
        if executor is None:
            logger.warning("Analyzer: OCR executor not available for CANCEL scan")
            return False
        try:
            region_frame = get_crop(frame, *self.crops["CANCEL"][:4])
            detected, _, text = executor.submit(
                _process_text_region, region_frame, self.crops["CANCEL"].text or []
            ).result(timeout=30)
            if detected:
                logger.info("Analyzer: CANCEL button detected (text='%s') → matchmaking active", text)
            else:
                logger.debug("Analyzer: CANCEL button not found in CANCEL crop")
            return detected
        except Exception as e:
            logger.warning("Analyzer: CANCEL scan failed: %s", e)
            return False

