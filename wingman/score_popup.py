"""The game's score popup, read as events (ADR 238, Design 022 Phase 7). Shadow.

When the player scores, the game shows a popup right of the reticle: a running
total for the streak in large white text (``+350``) over the latest event's
label (``CAPTURED Point C``, ``DEFENDED Point A``, ``HOLDING Point B``,
``DESTROYED`` for a kill). The total climbs as the streak goes on
(+325, +350, +375 about a second apart on 2026-11-04) and the popup stays up
for several seconds after the last event.

The reader takes the popup's crop from a picture at most every
``min_interval_s`` (1 s) during battle, reads it on the analyzer's OCR pool
(``GameStateAnalyzer.run_ocr``) and logs each step of the total:

    SCOREPOP: +100 DESTROYED (total +100) 'DESTROYED Su-27'

A step counts once ``confirm_reads`` reads agree on the new total, so one
misread digit makes no event. A popup gone for ``gap_s`` ends the streak; the
next total starts a new one. Nothing steers on it.
"""
from __future__ import annotations

import difflib
import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass

import cv2
import numpy as np

from pathlib import Path

from . import capture_budget
from .config_schema import schema_default
from .fast_pullout import in_battle_fn
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

# The popup and the stack of lines under its total as (x1, y1, x2, y2) fractions
# of the frame. The total and first line were measured on the 960x600
# demonstration frames of 2026-11-04 (total about y 280-300, first line about
# y 315, from x 545); the depth for a kill's stack (bonus lines over DESTROYED,
# 2026-12-13 08:04) is a named guess that the saved crops (audit_dir) check.
POPUP_BOX = (0.53, 0.44, 0.80, 0.66)
# On the 2026-11-04 frames the total read 0.032-0.042 of the frame high and the
# lines under it 0.017-0.020 (0.030 for one with a descender).
_MIN_TOTAL_HEIGHT = 0.022
# Where the popup sits in POPUP_BOX, as fractions of the frame from the box's
# top-left corner, measured on six popups of 2026-11-04: the total's top at
# 0.023-0.029 and its left edge at 0.035-0.050; its lines from 0.074, left edges
# 0.056-0.071, one under another. The box also takes in enemy labels: on
# 2026-12-13 at 09:02 an "F-14" at x 0.181, y 0.115 was read as a total of 14,
# and a player's name at x 0.001 joined the lines.
_TOTAL_MAX_TOP = 0.06
_TOTAL_MAX_LEFT = 0.10
_LINE_LEFT = (-0.02, 0.12)   # a line's left edge, from the total's
# The most space between a line and the one above it. A bonus line carries a
# medal icon, so a kill's stack is looser: Avenger, Revenge and DESTROYED started
# 0.053-0.055 apart, 0.031-0.034 between one line's bottom and the next one's
# top, while the HUD's fuel line came 0.045 or more under the last line
# (2026-12-13 15:11 and 14:59).
_LINE_GAP = 0.04
LABELS = ("DESTROYED", "CAPTURED", "HOLDING", "DEFENDED", "ASSIST")
# Bonus lines the game stacks over a kill's DESTROYED (2026-12-13 08:04): each
# means a kill. Matched on their letters, spaces dropped. A line with a word that
# reads KILL is one too: KILL STREAK x2, Double Kill, Triple Kill, Priority Kill
# (2026-12-13 08:42-08:46, read as Iouble KKill). Avenger came over Revenge and
# DESTROYED (2026-12-13 15:11).
KILL_BONUSES = ("KILLSTREAK", "FIRSTBLOOD", "REVENGE", "SAVIOR", "AVENGER")
_MIN_CONF = 0.3
# A line's own floor is lower: it must also sit under a total, in line with it.
# A kill line with a red name over mist read at 0.10 (2026-12-13 09:04); junk
# reads of a line at 960 px came at 0.05 and under (2026-11-04).
_MIN_LINE_CONF = 0.08
_MIN_LABEL_RATIO = 0.6   # OCR read DEFENDED as OLFENDEO (0.625) on 2026-11-04


@dataclass(frozen=True)
class PopupEvent:
    """One step of the popup's running total."""
    t: float
    step: int           # points this step added
    total: int          # the popup's total after it
    kind: str           # one of LABELS, or "" when the label was not recognised
    label: str          # the label as read


def label_kind(text: str) -> str:
    """The known label a read label line starts with, or "": OCR reads DEFENDED
    as DLFENdEd and HOLDING as holdino, so the first word is matched loosely."""
    words = re.findall(r"[A-Za-z]+", text or "")
    if not words:
        return ""
    first = words[0].upper()
    best, ratio = "", 0.0
    for label in LABELS:
        r = difflib.SequenceMatcher(None, first, label).ratio()
        if r > ratio:
            best, ratio = label, r
    return best if ratio >= _MIN_LABEL_RATIO else ""


def is_kill_bonus(text: str) -> bool:
    """True when a line is one of the bonuses stacked over a kill (KILL STREAK
    x2, Double Kill, First Blood, Revenge, Savior), read loosely: FFirst Blood,
    KILL SIREAK, Iouble KKill."""
    words = re.findall(r"[A-Z]+", (text or "").upper())
    if any(difflib.SequenceMatcher(None, w, "KILL").ratio() >= 0.75 for w in words):
        return True
    letters = "".join(words)
    return any(difflib.SequenceMatcher(None, letters[:len(b) + 1], b).ratio() >= 0.75
               for b in KILL_BONUSES)


def is_assist(text: str) -> bool:
    """True when a line has a word that reads ASSIST: ASSIST, Suppression Assist
    (2026-12-13), read as Syppression Assista or SuppressioniASsist."""
    words = re.findall(r"[A-Z]+", (text or "").upper())
    return any("ASSIST" in w or difflib.SequenceMatcher(None, w, "ASSIST").ratio() >= 0.8
               for w in words)


def stack_kind(label: str) -> str:
    """The event a popup's stack of lines (``label``, lines joined by `` | ``)
    stands for: DESTROYED when any line is DESTROYED or a kill bonus, else the
    first line's objective, else ASSIST when a line reads it, else ""."""
    lines = [line for line in (label or "").split(" | ") if line]
    kinds = [label_kind(line) for line in lines]
    if "DESTROYED" in kinds or any(is_kill_bonus(line) for line in lines):
        return "DESTROYED"
    kind = next((k for k in kinds if k), "")
    if not kind and any(is_assist(line) for line in lines):
        return "ASSIST"
    return kind


def parse_popup(items, frame_w: float = 1.0, frame_h: float = 1.0) -> "tuple[int | None, str]":
    """(total, label) from EasyOCR's ``(box, text, conf)`` items for the crop,
    whose pixels are ``frame_w`` by ``frame_h`` to the whole frame.

    The total is the last run of digits in the tallest item where the popup puts
    it (``_TOTAL_MAX_TOP``, ``_TOTAL_MAX_LEFT``), at least ``_MIN_TOTAL_HEIGHT``
    high, with no letters: a misread plus comes out as ``4 101`` or ``~180``,
    while enemy labels (``F-14``, ``7.4km``) and the HUD's ``68% FUEL`` have
    letters. The label is the lines stacked under the total, aligned with it and
    no more than ``_LINE_GAP`` apart, top to bottom, joined by `` | ``.
    """
    rows = []
    for box, text, conf in items:
        if conf <= _MIN_LINE_CONF or not str(text).strip():
            continue
        xs = [p[0] / frame_w for p in box]
        ys = [p[1] / frame_h for p in box]
        rows.append((min(ys), max(ys), min(xs), str(text).strip(), conf))
    totals = [r for r in rows
              if r[4] > _MIN_CONF and re.search(r"\d", r[3]) and not re.search(r"[A-Za-z]", r[3])
              and r[1] - r[0] >= _MIN_TOTAL_HEIGHT
              and r[0] <= _TOTAL_MAX_TOP and r[2] <= _TOTAL_MAX_LEFT]
    if not totals:
        return None, ""
    found = max(totals, key=lambda r: r[1] - r[0])
    top, edge, left, text, _conf = found
    lines = []
    # Below the total's middle: a misread plus beside it ("7" next to "110") is not a line.
    middle = (top + edge) / 2
    for r in sorted((r for r in rows if r is not found and r[0] > middle), key=lambda r: r[0]):
        if r[0] > edge + _LINE_GAP:
            break
        if _LINE_LEFT[0] <= r[2] - left <= _LINE_LEFT[1]:
            lines.append(r[3])
            edge = max(edge, r[1])
    return int(re.findall(r"\d+", text)[-1]), " | ".join(lines)


def read_popup(reader, crop) -> "tuple[int | None, str]":
    """Read one popup crop with ``reader`` (EasyOCR). The crop is scaled to the
    1920 px frame the box's text height was judged at."""
    if crop is None or crop.size == 0:
        return None, ""
    scale = 1920.0 / max(1.0, crop.shape[1] / (POPUP_BOX[2] - POPUP_BOX[0]))
    if scale > 1.0:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return parse_popup(reader.readtext(crop, detail=1, paragraph=False),
                       frame_w=crop.shape[1] / (POPUP_BOX[2] - POPUP_BOX[0]),
                       frame_h=crop.shape[0] / (POPUP_BOX[3] - POPUP_BOX[1]))


class PopupTracker:
    """Readings of the popup in, steps of its total out. No I/O."""

    def __init__(self, confirm_reads: int = 2, gap_s: float = 1.2, max_step: int = 1000):
        self._confirm = max(1, int(confirm_reads))
        self._gap_s = float(gap_s)
        self._max_step = int(max_step)
        self._total = None          # the streak's confirmed total; None between streaks
        self._seen_at = None        # the last read with a total
        self._pending = None        # (total, reads, label)

    def update(self, t: float, total: "int | None", label: str = "") -> "PopupEvent | None":
        if self._seen_at is not None and t - self._seen_at >= self._gap_s:
            # Gone for gap_s, or not read for that long (a respawn): the streak is over.
            self._total, self._seen_at, self._pending = None, None, None
        if total is None:
            return None
        self._seen_at = t
        if self._pending is not None and self._pending[0] == total:
            reads, kept = self._pending[1] + 1, label or self._pending[2]
        else:
            reads, kept = 1, label
        self._pending = (total, reads, kept)
        if reads < self._confirm or total == self._total:
            return None
        # A total under the streak's is a new streak shown without a gap.
        step = total if self._total is None or total < self._total else total - self._total
        if step > self._max_step:
            # A misread plus: +375 read as 4375 at 1920 px on 2026-11-04's frames.
            logger.debug("SCOREPOP: step +%d over max_step, taken as a misread of %r", step, kept)
            return None
        self._total = total
        return PopupEvent(t, step, total, stack_kind(kept), kept)


class ScorePopupReader:
    """Reads the popup on its own thread (ADR 238). ``offer`` is the capture's
    frame observer; ``read_fn(crop)`` returns ``read_popup``'s answer, or None
    when it could not read, and blocks."""

    def __init__(self, read_fn, active_fn, *, min_interval_s: float = 1.0,
                 confirm_reads: int = 2, gap_s: float = 2.5, max_step: int = 1000,
                 audit_dir=None, clock=time.time):
        self._read_fn = read_fn
        # Each step's crop is saved here (under the capture budget), to check the
        # crop and the labels against real popups. None: not saved.
        self._audit_dir = Path(audit_dir) if audit_dir else None
        self._active_fn = active_fn
        self._min_interval_s = float(min_interval_s)
        self._tracker = PopupTracker(confirm_reads, gap_s, max_step)
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._pending = None
        self._taken_at = None
        self.events: Counter = Counter()
        self.points: Counter = Counter()
        self.reads = 0

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="score-popup", daemon=True)
        self._thread.start()
        logger.info("SCOREPOP: on — the score popup read every %.1fs in battle "
                    "[SHADOW - not actuating] (ADR 238)", self._min_interval_s)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        if self.reads:
            kinds = ", ".join(f"{k or 'other'} {n} (+{self.points[k]})"
                              for k, n in self.events.most_common())
            logger.info("SCOREPOPS: %d event(s) in %d reads: %s (ADR 238)",
                        sum(self.events.values()), self.reads, kinds or "none")

    def offer(self, frame, grabbed_at: float, repeat=None) -> None:
        """One grabbed picture. Cheap: it runs on the grabbing thread."""
        if self._thread is None or repeat or frame is None or getattr(frame, "ndim", 0) != 3:
            return
        now = self._clock()
        if self._taken_at is not None and now - self._taken_at < self._min_interval_s:
            return
        if not self._active_fn():
            return
        self._taken_at = now
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = POPUP_BOX
        crop = np.array(frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)])
        with self._lock:
            self._pending = (crop, float(grabbed_at))
        self._wake.set()

    def process(self, crop, grabbed_at: float) -> "PopupEvent | None":
        answer = self._read_fn(crop)
        if answer is None:
            return None
        self.reads += 1
        event = self._tracker.update(grabbed_at, *answer)
        if event is not None:
            self.events[event.kind] += 1
            self.points[event.kind] += event.step
            logger.info("SCOREPOP: +%d %s (total +%d) '%s' [SHADOW] (ADR 238)",
                        event.step, event.kind or "?", event.total, event.label)
            self._save(crop, event, self._clock())
        return event

    def _save(self, crop, event: PopupEvent, now: float) -> None:
        if self._audit_dir is None:
            return
        try:
            self._audit_dir.mkdir(parents=True, exist_ok=True)
            if not capture_budget.admit(self._audit_dir, "Score popup crops"):
                return
            # The wall clock: event.t is the capture's clock, which is not (1970 on 2026-12-13).
            stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
            name = f"{stamp}_{int(now * 1000) % 1000:03d}_{event.kind or 'other'}_{event.total}.png"
            cv2.imwrite(str(self._audit_dir / name), crop)
        except Exception as exc:  # noqa: BLE001 - shadow: a lost crop is not a lost event
            log_suppressed(logger, "score_popup_save", exc)

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._wake.wait(timeout=0.5):
                continue
            self._wake.clear()
            with self._lock:
                item, self._pending = self._pending, None
            if item is None:
                continue
            try:
                self.process(*item)
            except Exception as exc:  # noqa: BLE001 - shadow: never ends the thread
                log_suppressed(logger, "score_popup_process", exc)


def start_score_popup(cfg: dict, capture, analyzer) -> "ScorePopupReader | None":
    """ADR 238: build the reader, attach it to the capture and start it, when
    ``score_popup.enabled``. None when it is off or the capture has no observer
    hook (replay)."""
    section = (cfg or {}).get("score_popup") or {}

    def get(key):
        return section.get(key, schema_default("score_popup." + key))

    if not bool(get("enabled")) or not hasattr(capture, "add_frame_observer"):
        return None
    reader = ScorePopupReader(
        lambda crop: analyzer.run_ocr(read_popup, crop), in_battle_fn(analyzer),
        min_interval_s=float(get("min_interval_s")), confirm_reads=int(get("confirm_reads")),
        gap_s=float(get("gap_s")), max_step=int(get("max_step")),
        audit_dir=get("audit_dir") or None)
    capture.add_frame_observer(reader.offer)
    reader.start()
    return reader
