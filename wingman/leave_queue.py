"""ADR 270: a stop asked for in matchmaking leaves the queue before it closes the game.

ADR 094's stop took GAME_WAITING and GAME_STARTING for safe moments: no aircraft is in flight.
But the account is in the game's queue, and closing the game does not take it out. On 2026-12-25
21:02:26 Finish round closed R4's game ten seconds after PLAY, the server put R4 in a match all the
same, and its aircraft would have sat there with nobody on it.

`QueueExit.holds(state)` is asked by the main loop on every tick on which the stop could close the
game (`LobbyErrands.delays_stop`). Each ask starts a look at the lobby's one button on a thread of
its own, and acts on the last one:

- CANCEL (queueing) or UNREADY (readied, the party is not): it is clicked, and the stop waits;
- PLAY or READY: out of the queue once it has stayed for STEADY_S, since a PLAY clicked just before
  the stop shows for up to 2.3 s more;
- none of them: the match has been found, and the click came too late. The round is flown and the
  stop fires in the lobby after it, as for any round. Outside matchmaking it means nothing is to be
  left, and the stop goes ahead at once.

It clicks nothing while the operator holds the lobby (SAF-001.5), and waits GIVE_UP_S at most.
"""

from __future__ import annotations

import logging
import threading
import time

from .state import GameState

logger = logging.getLogger(__name__)

PLAY, READY, UNREADY, CANCEL = "PLAY", "READY", "UNREADY", "CANCEL"
# In this order: UNREADY holds READY's letters, and its button reads WAITING, CLICK TO UNREADY.
WORDS = ((UNREADY, UNREADY), ("WAITING", UNREADY), (CANCEL, CANCEL), (READY, READY), (PLAY, PLAY))
BUTTON_CROP = READY                 # the whole button, whatever it reads (ADR 102 rev 2)
IN_QUEUE = (CANCEL, UNREADY)
QUEUE_STATES = (GameState.GAME_WAITING, GameState.GAME_STARTING, GameState.GAME_STARTING_STALLED)

STEADY_S = 3.0
CLICK_AGAIN_S = 5.0                 # a second click on a button that has changed would queue again
FOUND_AFTER_S = 5.0                 # no button for this long is a match found, not a redraw
# GAME_STARTING gives up after 150 s and is read afresh 20 s later; a match has begun by then.
GIVE_UP_S = 300.0
NEW_STOP_S = 5.0                    # not asked for this long: the next ask is another stop's


def button_in(text: "str | None") -> "str | None":
    """The lobby button that OCR's `text`, upper case and without spaces, stands for."""
    return next((button for word, button in WORDS if text and word in text), None)


class QueueExit:
    """`read()` gives the lobby's button now, or None; `click(button)` clicks it; `wanted()` is
    true while the stop is still asked for; `hands_off()` while the operator holds the lobby."""

    def __init__(self, read, click, wanted, hands_off, clock=time.monotonic):
        self._read, self._click = read, click
        self._wanted, self._hands_off = wanted, hands_off
        self._clock = clock
        self._thread: "threading.Thread | None" = None
        self._asked_at = float("-inf")
        self._begin(0.0)

    def _begin(self, now: float) -> None:
        self._began = now
        self._queued = False
        self._was_in_queue = False
        self._look: "tuple[str | None, float] | None" = None     # what the last look read, when
        self._free_since: "float | None" = None
        self._none_since: "float | None" = None
        self._clicked_at = float("-inf")
        self._told: "set[str]" = set()

    def holds(self, state) -> bool:
        """Whether the stop must wait. Main loop only. The looking thread writes its fields and
        this reads them only when it has ended, so they need no lock."""
        now = self._clock()
        if self._thread is not None and self._thread.is_alive():
            self._asked_at = now
            return True
        if now - self._asked_at > NEW_STOP_S:
            self._begin(now)
        self._asked_at = now
        in_queue = state in QUEUE_STATES
        if in_queue and not self._was_in_queue:
            self._free_since = None         # PLAY has been clicked since it was last read
        self._was_in_queue = in_queue
        self._queued = self._queued or in_queue
        if self._look is not None and self._may_close(now):
            return False
        self._thread = threading.Thread(target=self._take_a_look, daemon=True, name="leave-queue")
        self._thread.start()
        return True

    @property
    def left_a_queue(self) -> bool:
        """The last `holds` that answered False found the account out of a queue."""
        return self._queued and self._free_since is not None

    def _may_close(self, now: float) -> bool:
        button, at = self._look
        if not self._queued:
            return True                     # the lobby's button, or a screen without one
        if button in (PLAY, READY) and self._free_since is not None \
                and at - self._free_since >= STEADY_S:
            logger.info("🏁 FINISH ROUND: out of the queue, %s on screen (ADR 270)", button)
            return True
        if self._hands_off():
            self._began = now               # the operator's lobby, and their time
            self._tell("hands off", "the operator holds the lobby, so the stop waits and "
                       "leaves the queue alone")
            return False
        if button is None and at - self._none_since >= FOUND_AFTER_S:
            self._tell("found", "no lobby button on screen, so the match has been found. Its "
                       "round is flown first")
        if now - self._began >= GIVE_UP_S:
            logger.warning("🏁 FINISH ROUND: not seen out of the queue in %.0f s, last button %s. "
                           "Closing all the same; the account may be put in a match (ADR 270)",
                           GIVE_UP_S, button)
            self._free_since = None
            return True
        return False

    def _tell(self, key: str, what: str) -> None:
        if key not in self._told:
            self._told.add(key)
            logger.info("🏁 FINISH ROUND: %s (ADR 270)", what)

    def _take_a_look(self) -> None:
        try:
            button = self._read()
        except Exception:
            logger.exception("FINISH ROUND: the lobby's button could not be read")
            button = None
        now = self._clock()
        if button in (PLAY, READY):
            self._free_since = now if self._free_since is None else self._free_since
        else:
            self._free_since = None
        if button is None:
            self._none_since = now if self._none_since is None else self._none_since
        else:
            self._none_since = None
        if button in IN_QUEUE:
            self._queued = True
            self._leave(button, now)
        self._look = (button, now)

    def _leave(self, button: str, now: float) -> None:
        if now - self._clicked_at < CLICK_AGAIN_S or not self._wanted() or self._hands_off():
            return
        self._clicked_at = now
        logger.info("\033[93m🏁 FINISH ROUND: the lobby reads %s, so the account is still queued. "
                    "Clicking it to leave before the game closes (ADR 270)\033[0m", button)
        try:
            self._click(button)
        except Exception:
            logger.exception("FINISH ROUND: the click on %s failed", button)


def read_button(_reader, frame, crop) -> "str | None":
    """The lobby's button, as the quick-scan reads it. Runs on an OCR pool thread, whose own
    reader `_process_text_region` uses, not the one run_ocr passes."""
    from .analyzer import _crop_for_ocr, _process_text_region
    _found, _took, text = _process_text_region(_crop_for_ocr(frame, crop[:4]),
                                               [word for word, _button in WORDS])
    return button_in(text)


def build(analyzer, cap, ctrl, click, live: bool) -> "QueueExit | None":
    """The session's queue exit; None in a replay or capture run, and without the button's crop."""
    if not live:
        return None
    if BUTTON_CROP not in analyzer.crops:
        logger.warning("FINISH ROUND: the %s crop is not calibrated, so a stop in matchmaking "
                       "cannot leave the queue first (ADR 270)", BUTTON_CROP)
        return None
    where = analyzer.crops[BUTTON_CROP]

    def read():
        frame = cap.grab_from_thread()
        return None if frame is None else analyzer.run_ocr(read_button, frame, where)

    return QueueExit(read, lambda button: click(button, where), ctrl.finish_round_requested,
                     ctrl.lobby_manual_active)
