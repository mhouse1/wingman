"""Put the game window back to borderless when it grows a frame (ADR 220).

The game toggles between borderless and a framed window on Alt+Enter. On the
nested display Wine can believe Alt is held when the X server does not
(Anomaly 010): rootful Xwayland 24.1.10 clears a key left down when focus left
its window without sending a KeyRelease, so the operator's next bare Enter, the
manual-takeover key, reaches the game as Alt+Enter. The framed window is 8 px
wider and 34 px taller than the Wine desktop it sits in, its content moves
4 px right and 30 px down, and every crop and click point is off.

ADR 157 releases a modifier that stays down in X for 1.5 s, which covers an
operator away from the window for longer than that. It cannot see a shorter
trip, because by the time it looks X has already cleared the key. On
2026-12-09 at about 06:04:20 a `mods=none` Enter framed the window with no
ADR 157 release in the session, and the weapon panel stayed unread for the rest
of the round.

This guard does not depend on the cause. It reads the game window's size every
half second. When the window is larger than the Wine desktop in both directions
on two reads in a row, it sends Alt+Enter, which puts the window back and also
gives Wine the Alt release it missed. The hotkey listener does not take that
Enter for the operator's: it carries Alt in its modifier state, and an Enter
with Alt held on the nested display is not a takeover (input_linux,
`should_deliver_hotkey`).

Every read is made on the guard's own X connection, on its own thread: an Xlib
connection is not safe to share between threads.
"""

import logging
import threading
import time

logger = logging.getLogger(__name__)

GAME_WINDOW_NAME = "Metalstorm"
_CHECK_EVERY_S = 0.5
# Reads in a row that must see the frame before the guard acts, so a window
# caught mid-resize is not toggled.
_FRAMED_READS = 2
# After an Alt+Enter, how long the game gets to redraw borderless before the
# guard may send another.
_SETTLE_S = 3.0
# Alt+Enter attempts while the window stays framed. Past this the guard stops,
# says so once, and waits for the window to be borderless again: a game that
# does not answer the toggle must not be sent it every three seconds.
_MAX_ATTEMPTS = 3


def _open_display(name: str):
    from Xlib import display as xdisplay
    return xdisplay.Display(name)


def _window_name(window) -> str:
    try:
        name = window.get_wm_name()
    except Exception:
        return ""
    if isinstance(name, bytes):
        name = name.decode("latin-1", "replace")
    return name or ""


def find_game_window(root, name: str = GAME_WINDOW_NAME, depth: int = 3):
    """The first window titled `name` under `root`, searched `depth` levels deep."""
    level = [root]
    for _ in range(depth):
        below = []
        for window in level:
            for child in window.query_tree().children:
                if _window_name(child) == name:
                    return child
                below.append(child)
        level = below
    return None


def frame_of(window) -> "tuple[int, int, int, int] | None":
    """(width, height, parent width, parent height) of a framed `window`, else None.

    Framed means larger than the window it sits in, the Wine desktop, in both
    directions: 1928x1234 in 1920x1200, measured 2026-10-02. A borderless game
    is exactly the desktop's size, and a splash or a smaller windowed mode is
    smaller, so neither is touched.
    """
    geometry = window.get_geometry()
    parent = window.query_tree().parent
    outer = parent.get_geometry()
    w, h = int(geometry.width), int(geometry.height)
    pw, ph = int(outer.width), int(outer.height)
    if w > pw and h > ph:
        return w, h, pw, ph
    return None


class WindowFrameGuard:
    """Sends Alt+Enter when the game window on `display_name` grows a frame."""

    def __init__(self, display_name: str, toggle=None, check_every_s: float = _CHECK_EVERY_S,
                 open_display=_open_display, clock=time.monotonic) -> None:
        self._display_name = display_name
        if toggle is None:
            from .input_linux import send_window_mode_toggle
            toggle = send_window_mode_toggle
        self._toggle = toggle
        self._check_every_s = float(check_every_s)
        self._open_display = open_display
        self._clock = clock
        self._window = None
        self._framed_reads = 0
        self._attempts = 0
        self._last_toggle = None
        self._first_seen_framed = None
        self._gave_up = False
        self.repairs = 0
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="window-frame-guard")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)

    def _run(self) -> None:
        display = None
        try:
            display = self._open_display(self._display_name)
            logger.info("ADR 220: putting the game window on %s back to borderless "
                        "whenever it grows a frame", self._display_name)
            while not self._stop.wait(timeout=self._check_every_s):
                try:
                    self.check_once(display)
                except Exception as exc:
                    # The game window closing or being recreated (a relaunch)
                    # is the usual cause; look it up again on the next read.
                    self._window = None
                    logger.debug("WindowFrameGuard: read on %s failed: %s",
                                 self._display_name, exc)
        except Exception as exc:
            if self._stop.is_set():
                logger.debug("WindowFrameGuard: %s closed during shutdown: %s",
                             self._display_name, exc)
            else:
                logger.warning("WindowFrameGuard: stopped on %s: %s. If the game window "
                               "grows a frame, Alt+Enter in it puts it back.",
                               self._display_name, exc)
        finally:
            try:
                if display is not None:
                    display.close()
            except Exception as exc:
                logger.debug("WindowFrameGuard: close on %s: %s", self._display_name, exc)

    def check_once(self, display) -> bool:
        """Read the window once and act on it. True when Alt+Enter was sent."""
        if self._window is None:
            self._window = find_game_window(display.screen().root)
            if self._window is None:
                return False
        frame = frame_of(self._window)
        now = self._clock()
        if frame is None:
            if self._first_seen_framed is not None and self._attempts:
                logger.info("ADR 220: game window on %s is borderless again, %.1fs after "
                            "it grew a frame", self._display_name,
                            now - self._first_seen_framed)
            self._framed_reads = 0
            self._attempts = 0
            self._first_seen_framed = None
            self._gave_up = False
            return False
        self._framed_reads += 1
        if self._first_seen_framed is None:
            self._first_seen_framed = now
        if self._framed_reads < _FRAMED_READS or self._gave_up:
            return False
        if self._last_toggle is not None and now - self._last_toggle < _SETTLE_S:
            return False
        if self._attempts >= _MAX_ATTEMPTS:
            self._gave_up = True
            logger.warning("ADR 220: game window on %s still framed (%dx%d in %dx%d) after "
                           "%d Alt+Enter; leaving it. Every crop is off until it is "
                           "borderless: press Alt+Enter in the game window.",
                           self._display_name, *frame, self._attempts)
            return False
        self._toggle(self._display_name)
        self._attempts += 1
        self._last_toggle = now
        self.repairs += 1
        logger.warning("ADR 220: game window on %s grew a frame (%dx%d in %dx%d), which "
                       "shifts every crop; sent Alt+Enter to make it borderless "
                       "(attempt %d, %d this session)",
                       self._display_name, *frame, self._attempts, self.repairs)
        return True
