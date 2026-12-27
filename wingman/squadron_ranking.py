"""The squadron's place on the game's squadron leaderboard (Design 018 Phase 3, ADR 166).

Between rounds, in the lobby, wingman opens the menu at the top right, then
LEADERBOARDS, then the SQUADRONS tab, reads its own squadron's row (pinned at
the bottom of the list, highlighted: rank and trophies), and goes back with the
page's own back arrow (operator, 2026-10-31, from four screenshots taken by
hand). ESC is never pressed: on the lobby it opens Exit to Desktop.

Each step is clicked only once the screen shows the step before it, and the
reading takes two frames alike, as the PERFORMANCE panel's does.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from typing import NamedTuple

import cv2

from .crop_region import CropCoords

logger = logging.getLogger(__name__)

# The crops in wingman/config.yaml `crops:`.
MENU = "SQ_MENU"                          # the lobby's menu button, top right
MENU_LEADERBOARDS = "SQ_MENU_LEADERBOARDS"  # LEADERBOARDS in the open menu
BOARD_TITLE = "SQ_BOARD_TITLE"            # LEADERBOARDS, the page's title
BACK = "SQ_BACK"                          # the page's back arrow, left of its title
TAB_SQUADRONS = "SQ_TAB_SQUADRONS"        # the SQUADRONS tab
BOARD_HEADER = "SQ_BOARD_HEADER"          # CURRENT TOP SQUADRONS (PLAYERS on the first tab)
OWN_RANK = "SQ_OWN_RANK"                  # our row: the rank,
OWN_NAME = "SQ_OWN_NAME"                  # the squadron's name,
OWN_TROPHIES = "SQ_OWN_TROPHIES"          # and its trophies
PLAY = "PLAY"                             # the lobby's own crop: the lobby is up
CROPS = (MENU, MENU_LEADERBOARDS, BOARD_TITLE, BACK, TAB_SQUADRONS, BOARD_HEADER,
         OWN_RANK, OWN_NAME, OWN_TROPHIES, PLAY)

# Where `squadron_ranking.capture` saves the frames: the one each reading was
# taken from, and the last one of a navigation that gave up.
CAPTURE_DIR = "test_screenshots/squadron_ranking"

# The day of the last reading (ADR 170). Per machine, and one file for every
# account: the figures are the squadron's, whoever reads them.
LAST_READ_FILE = os.path.expanduser("~/.config/wingman/squadron_ranking.json")

# A navigation that read nothing is tried again at once, with PLAY held, up to
# TRIES_PER_LOBBY tries. Then PLAY goes ahead, so a route that fails cannot hold
# up the rounds, and the first lobby RETRY_AFTER_S later tries again. A session
# stops at MAX_TRIES and waits for the next day (ADR 170).
TRIES_PER_LOBBY = 3
RETRY_AFTER_S = 120.0
MAX_TRIES = 9

# A step's screen is looked for this often, until the step's time is up.
POLL_S = 0.4
# Frames read for one reading, this far apart; two alike make the reading.
MAX_READS = 6
READ_INTERVAL_S = 0.5

_NUMBER_ALLOWLIST = "0123456789,."
# A count is one run of digits, or thousands groups with a separator between
# each. OCR splits "358,032" at the comma, and lists the pieces in no set order
# (Action Item 005, 2026-10-30: a 1,255 read as 25513).
_COUNT_RE = re.compile(r"0|[1-9]\d{0,7}|[1-9]\d{0,2}(?:,\d{3})+")


class SquadronReading(NamedTuple):
    rank: int
    trophies: int


class RowRead(NamedTuple):
    """One frame's read of the squadron leaderboard: the reading, or None, and
    what OCR returned for each crop it read."""

    reading: "SquadronReading | None"
    header: str
    name: str = ""
    rank_text: str = ""
    trophies_text: str = ""


def letters(text: str) -> str:
    """Upper-case letters only: OCR spaces "LEADERBOARDS" and "MOBIUS" apart."""
    return "".join(c for c in text.upper() if c.isalpha())


def parse_count(text: str) -> "int | None":
    """A rank or a trophy count from its crop's text, separators dropped; None
    unless its digit groups are those of a number."""
    grouped = re.sub(r",+", ",", "".join(text.split()).replace("O", "0").replace(".", ","))
    return int(grouped.replace(",", "")) if _COUNT_RE.fullmatch(grouped) else None


def load_last_read(path: str) -> "date | None":
    """The day of the last reading, or None. A damaged file reads as None: the
    worst of that is a second reading that day."""
    try:
        with open(path, encoding="utf-8") as f:
            return date.fromisoformat(json.load(f)["last_read"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.warning("SQUADRON RANKING: could not read %s (%s)", path, e)
        return None


def save_last_read(path: str, day: date) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"last_read": day.isoformat()}, f)


def _crop(frame, crop, scale: float = 1.0):
    h, w = frame.shape[:2]
    region = frame[int(crop.y1 * h):int(crop.y2 * h), int(crop.x1 * w):int(crop.x2 * w)]
    if region.size == 0:
        return None
    # Read at the 1920 px width the crops were measured at, or larger.
    scale *= max(1.0, 1920.0 / max(1, w))
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    if scale != 1.0:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return gray


def crop_text(reader, frame, crop) -> str:
    """The crop's words, left to right."""
    gray = _crop(frame, crop)
    if gray is None:
        return ""
    boxes = reader.readtext(gray, detail=1, paragraph=False, workers=0)
    return " ".join(str(text) for _x, text in
                    sorted((min(p[0] for p in box), text) for box, text, _conf in boxes))


def count_text(reader, frame, crop) -> str:
    """A number's crop, doubled, its boxes left to right with a separator between
    them, so that a box out of place cannot pass as a digit group."""
    gray = _crop(frame, crop, scale=2.0)
    if gray is None:
        return ""
    boxes = reader.readtext(gray, detail=1, paragraph=False, workers=0,
                            allowlist=_NUMBER_ALLOWLIST)
    return ",".join(str(text) for _x, text in
                    sorted((min(p[0] for p in box), text) for box, text, _conf in boxes))


def shows(reader, frame, crop, word: str) -> bool:
    """True when the crop reads the word, spaces and case aside."""
    return letters(word) in letters(crop_text(reader, frame, crop))


def word_box(reader, frame, crop, word: str) -> "CropCoords | None":
    """Where the word reads inside the crop, as fractions of the frame, or None.

    The open menu is drawn at more than one size: on 2026-11-06 LEADERBOARDS sat
    at y 0.19-0.21, above the crop measured on 2026-10-31 (0.255-0.305), and every
    reading failed. The crop now spans the menu's column, and the click goes where
    the word is, not to the crop's middle."""
    gray = _crop(frame, crop)
    if gray is None:
        return None
    h, w = frame.shape[:2]
    factor = max(1.0, 1920.0 / max(1, w))      # _crop's own scale
    left, top = int(crop.x1 * w), int(crop.y1 * h)
    target = letters(word)
    for box, text, _conf in reader.readtext(gray, detail=1, paragraph=False, workers=0):
        if target in letters(str(text)):
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            return CropCoords((left + min(xs) / factor) / w, (top + min(ys) / factor) / h,
                              (left + max(xs) / factor) / w, (top + max(ys) / factor) / h)
    return None


def read_row(reader, frame, crops, squadron: str) -> RowRead:
    """One frame's read of our squadron's row: only on the SQUADRONS tab (the
    first tab, TOTAL TROPHIES, pins our own player's row in the same place) and
    only with the squadron's name in the row."""
    header = crop_text(reader, frame, crops[BOARD_HEADER])
    if "SQUADRONS" not in letters(header):
        return RowRead(None, header)
    name = crop_text(reader, frame, crops[OWN_NAME])
    if letters(squadron) not in letters(name):
        return RowRead(None, header, name)
    rank_text = count_text(reader, frame, crops[OWN_RANK])
    trophies_text = count_text(reader, frame, crops[OWN_TROPHIES])
    rank, trophies = parse_count(rank_text), parse_count(trophies_text)
    reading = (SquadronReading(rank, trophies)
               if rank is not None and rank > 0 and trophies is not None else None)
    return RowRead(reading, header, name, rank_text, trophies_text)


def describe(row: "RowRead | None") -> str:
    """One frame's read for the log."""
    if row is None:
        return "no OCR"
    return (f"header {row.header!r} name {row.name!r} rank {row.rank_text!r} "
            f"trophies {row.trophies_text!r}")


class _Stopped(Exception):
    """The operator stopped wingman or took the lobby, or a stop is pending: leave the
    screen as it is, at once."""


class Navigation:
    """One trip from the lobby to the squadron leaderboard and back.

    `grab_frame()` gives a fresh frame or None; `ocr(fn, *args)` runs
    `fn(reader, *args)` with an EasyOCR reader and returns its answer, or None;
    `click(crop_name, coords=None)` clicks a crop, or `coords` inside it where
    OCR found the word; `stop()` is true once wingman must leave.
    """

    def __init__(self, crops, grab_frame, ocr, click, stop, squadron: str,
                 step_timeout_s: float = 8.0, sleep_fn=time.sleep, clock=time.monotonic):
        self.crops = crops
        self.grab_frame = grab_frame
        self.ocr = ocr
        self.click = click
        self.stop = stop
        self.squadron = squadron
        self.step_timeout_s = step_timeout_s
        self.sleep_fn = sleep_fn
        self.clock = clock
        self.last_frame = None
        self.reads: list = []

    def _shows(self, frame, crop: str, word: str) -> bool:
        return bool(self.ocr(shows, frame, self.crops[crop], word))

    def _in_lobby(self, frame) -> bool:
        """PLAY, with the menu shut: the open menu leaves most of PLAY in view."""
        return self._shows(frame, PLAY, "PLAY") and not self._shows(
            frame, MENU_LEADERBOARDS, "LEADERBOARDS")

    def _wait_until(self, check, timeout_s: "float | None" = None) -> bool:
        """True once a fresh frame passes `check`; False when the step's time
        runs out (one frame at a timeout of 0)."""
        deadline = self.clock() + (self.step_timeout_s if timeout_s is None else timeout_s)
        while True:
            if self.stop():
                raise _Stopped
            frame = self.grab_frame()
            if frame is not None:
                self.last_frame = frame
                if check(frame):
                    return True
            if self.clock() >= deadline:
                return False
            self.sleep_fn(POLL_S)

    def _wait_for(self, crop: str, word: str) -> bool:
        return self._wait_until(lambda frame: self._shows(frame, crop, word))

    def _wait_for_box(self, crop: str, word: str) -> "CropCoords | None":
        """Where the word shows once a fresh frame shows it; None when the step's
        time runs out."""
        found = []

        def check(frame) -> bool:
            box = self.ocr(word_box, frame, self.crops[crop], word)
            if box is not None:
                found.append(box)
            return box is not None
        return found[-1] if self._wait_until(check) else None

    def _read(self) -> "SquadronReading | None":
        previous = None
        for i in range(MAX_READS):
            if i:
                self.sleep_fn(READ_INTERVAL_S)
            if self.stop():
                raise _Stopped
            frame = self.grab_frame()
            if frame is None:
                continue
            self.last_frame = frame
            row = self.ocr(read_row, frame, self.crops, self.squadron)
            self.reads.append((frame, row))
            reading = None if row is None else row.reading
            if reading is not None and reading == previous:
                return reading
            previous = reading
        return None

    def _go_back(self) -> bool:
        """Back to the lobby by the screens' own controls: the back arrow on the
        leaderboard, the menu button again on the open menu. True once the lobby
        shows."""
        for _attempt in range(3):
            frame = self.grab_frame()
            if frame is None:
                self.sleep_fn(POLL_S)
                continue
            self.last_frame = frame
            if self._in_lobby(frame):
                return True
            if self._shows(frame, BOARD_TITLE, "LEADERBOARDS"):
                self.click(BACK)
            elif self._shows(frame, MENU_LEADERBOARDS, "LEADERBOARDS"):
                self.click(MENU)
            if self._wait_until(self._in_lobby):
                return True
        return False

    def run(self) -> "tuple[SquadronReading | None, str]":
        """(the reading or None, what happened). Never raises for a screen that
        is not what it should be: it goes back and says why."""
        try:
            if not self._wait_until(self._in_lobby, timeout_s=0.0):
                return None, "the lobby is not on screen"
            self.click(MENU)
            entry = self._wait_for_box(MENU_LEADERBOARDS, "LEADERBOARDS")
            if entry is None:
                return None, self._back("the menu did not open")
            self.click(MENU_LEADERBOARDS, entry)
            if not self._wait_for(BOARD_TITLE, "LEADERBOARDS"):
                return None, self._back("the leaderboards did not open")
            self.click(TAB_SQUADRONS)
            reading = self._read()
            reason = "read" if reading is not None else (
                f"no two of {len(self.reads)} frames read alike")
            return reading, self._back(reason)
        except _Stopped:
            return None, "stopped before it was done"

    def _back(self, reason: str) -> str:
        if self._go_back():
            return reason
        return f"{reason}; NOT back in the lobby"


class SquadronRanking:
    """When the next reading is queued, and the one navigation in flight.

    One reading a calendar day (operator, 2026-10-31): `queue_at`, local time,
    queues it, and it stays queued until a lobby takes it, so a round being flown
    ends first. A reading books the next day's; a navigation that read nothing is
    tried again (`_book_next`).

    `last_read_file` keeps the day of the last reading between sessions (ADR
    170), so a day's reading no session has taken is owed to the next session
    that day, from its first lobby, and a restart cannot read twice. Only a
    reading counts, so a day a session gave up on is still owed to a new one.
    Without the file (None), nothing carries over.

    While one is due or running, the lobby's PLAY click waits (`holds_play`);
    while one runs, the lobby quick-scan, the escape loop and the deferred exit
    wait too (`active`)."""

    def __init__(self, enabled: bool, queue_at: str, now=datetime.now,
                 last_read_file: "str | None" = None):
        self.enabled = enabled
        self.queue_at = datetime.strptime(queue_at, "%H:%M:%S").time()
        self.now = now
        self.last_read_file = last_read_file
        today = now().date()
        read_today = last_read_file is not None and load_last_read(last_read_file) == today
        self.next_queue = self._queue_on(today + timedelta(days=1) if read_today else today)
        self._tries = 0
        self._active = threading.Event()

    def _queue_on(self, day: date) -> datetime:
        return datetime.combine(day, self.queue_at)

    def _book_next(self, day: date, read: bool) -> str:
        """Queue what follows a navigation started on `day`, and say what that is
        for the log. Called while the navigation still counts as active: a moment
        later, a navigation just finished would look due and could start another."""
        self._tries += 1
        tries = self._tries
        if read or tries >= MAX_TRIES:
            self._tries = 0
            self.next_queue = self._queue_on(day + timedelta(days=1))
            return f"try {tries} of {MAX_TRIES} did not read; next at {self.next_queue}"
        if tries % TRIES_PER_LOBBY:
            self.next_queue = self.now()
            return f"try {tries} of {MAX_TRIES} did not read; due again now"
        self.next_queue = self.now() + timedelta(seconds=RETRY_AFTER_S)
        return (f"try {tries} of {MAX_TRIES} did not read; PLAY goes ahead and a lobby "
                f"after {self.next_queue:%H:%M:%S} tries again")

    def due(self) -> bool:
        return self.enabled and not self._active.is_set() and self.now() >= self.next_queue

    def active(self) -> bool:
        return self._active.is_set()

    def holds_play(self) -> bool:
        return self.active() or self.due()

    def holds_lobby(self) -> bool:
        """The leaderboard is up: the lobby's 45 s ESC waits (ADR 256's errands)."""
        return self.active()

    def holds_ready(self) -> bool:
        """A party's lobby holds no READY for a reading, and starts none (ADR 267's
        errands): its rounds are the whole party's."""
        return False

    due_in_party = holds_unready = holds_ready

    def start(self, navigation: Navigation, on_done) -> threading.Thread:
        """Run the navigation on a thread of its own; `on_done(reading, why,
        navigation)` gets its answer. Active first: `holds_play` must not drop for
        an instant between a reading being due and its navigation running
        (2026-10-31, the quick-scan clicked PLAY in that gap)."""
        self._active.set()
        day = self.now().date()

        def _run():
            reading, why = None, "the navigation failed"
            try:
                reading, why = navigation.run()
            except Exception:
                logger.exception("SQUADRON RANKING: the navigation failed")
            finally:
                next_step = self._book_next(day, reading is not None)
                self._active.clear()
            on_done(reading, why, navigation)
            if reading is None:
                logger.info("SQUADRON RANKING: %s (ADR 170)", next_step)
            # After on_done: a day saved over a reading that was lost would stop
            # the next session from taking it.
            elif self.last_read_file is not None:
                try:
                    save_last_read(self.last_read_file, day)
                except OSError as e:
                    logger.warning("SQUADRON RANKING: could not save the day of this "
                                   "reading (%s); a restart reads again", e)

        thread = threading.Thread(target=_run, daemon=True, name="squadron-ranking")
        thread.start()
        return thread
