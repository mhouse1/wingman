"""ADR 269: a session that flies solo leaves the party its account is still in from a team's
session.

A party outlives the games in it. On 2026-12-25 19:09 a plain `make r3` found acct3 still in
team alpha's party, whose leader had closed its game: READY in place of PLAY, 1 of 2 ready, and
no match could ever start. Wingman readied up and went round every 25 s, and its own way out of
such a squad (`squad_no_battle_s`) is 15 minutes away.

`OldParty` is a lobby errand (wingman/lobby_errands.py). It looks once a session, at the first
lobby: PLAY there means there is no party, and a party that lists none of our own accounts
(`teams.names`) is somebody else's and is left alone. One that does is left by the red X under
INVITE TO PARTY, and the quick-scan then finds PLAY.
"""

from __future__ import annotations

import logging
import threading
import time

from . import teams
from .config_schema import schema_default
from .squadron_ranking import word_box
from .teams import FAILED, InvitePlayersTrip, PartnerName, in_party, party_size

logger = logging.getLogger(__name__)

RED_X = "STALL_MULTI_PLAYER"        # its column and its size; the X moves with the panel
LEAVE = "LEAVE"                     # the confirmation some parties ask for
CROPS = (teams.PARTY_PANEL, RED_X, LEAVE, teams.PLAY, teams.READY)

LEFT, SOLO = "left the party", "no party"
# The X is in the bar right under INVITE TO PARTY: 50 px below its words at 1200 px
# (screenshot_20261225_190940). Red further down is a friend's picture or a banner.
X_BELOW = 0.07
MAX_TRIES = 3
RETRY_AFTER_S = 5.0
# Reads that must find none of our accounts before the party counts as somebody else's: one
# misread name would leave this session in the loop for 15 minutes.
OTHERS_READS = 3
READ_TIMEOUT_S = 30.0               # the panel's names, beside a pool that is still starting


class LeaveParty(InvitePlayersTrip):
    """Leave the party by its red X, and by LEAVE if the game asks. `ours` are our other
    accounts; `find_x(frame, search_y)` gives the X's crop in that band, or None."""

    def __init__(self, crops, grab_frame, ocr, click, stop, ours, find_x, **kw):
        super().__init__(crops, grab_frame, ocr, click, stop, **kw)
        self.ours, self.find_x = ours, find_x

    def _solo(self, frame) -> bool:
        return self._shows(frame, teams.PLAY, "PLAY")

    def _run(self) -> "tuple[str, str]":
        frame = self._grab()
        if frame is None:
            return FAILED, "no frame"
        if self._solo(frame):
            return SOLO, "PLAY is on screen"
        # Again, on a frame of its own: the click is this read's, not an older one's.
        who = self.ocr(in_party, frame, self.crops[teams.PARTY_PANEL], self.ours,
                       timeout=READ_TIMEOUT_S)
        if not who:
            return FAILED, "none of our accounts read in the PARTY panel"
        names = " and ".join(p.name for p in who)
        entry = self.ocr(word_box, frame, self.crops[teams.PARTY_PANEL], "INVITE TO PARTY")
        x = entry and self.find_x(frame, (entry.y2, entry.y2 + X_BELOW))
        if x is None:
            return FAILED, f"in a party with {names}, and no red X under INVITE TO PARTY"
        self.click(RED_X, x)
        asked = []

        def out(frame) -> bool:
            if self._solo(frame):
                return True
            if not asked and self._shows(frame, LEAVE, "LEAVE"):
                asked.append(True)
                self.click(LEAVE)
            return False

        if not self._wait_until(out):
            return FAILED, f"still in the party with {names} after the red X"
        return LEFT, f"it was with {names}{', by LEAVE' if asked else ''}"


class OldParty:
    """The errand. `read_party()` reads the lobby on screen: our other accounts in the party,
    or None when the PARTY header does not read. Off (`enabled` False) it holds nothing."""

    def __init__(self, enabled: bool, read_party=lambda: None, clock=time.monotonic):
        self._looking = enabled             # until the first lobby has given its answer
        self._read_party = read_party
        self._clock = clock
        self._active = threading.Event()
        self._found_at: "float | None" = None
        self._next_try = 0.0
        self._tries = self._unread = self._others = 0

    def due(self) -> bool:
        return False                        # from a solo lobby there is nothing to leave

    def active(self) -> bool:
        return self._active.is_set()

    def holds_play(self) -> bool:
        """Asked while PLAY is on screen: no party, so nothing to look for any more."""
        if not self.active():
            self._looking = False
        return self.active()

    def holds_ready(self) -> bool:
        """Asked while READY, or WAITING once readied, is on screen: whether the party is one
        to leave, or is not known yet."""
        if self.active():
            return True
        if not self._looking:
            return False
        if self._fresh():
            return True                     # found, and the trip is about to start
        who = self._read_party()
        if who:
            if self._found_at is None:
                logger.warning("OLD PARTY: this session flies solo, and its account is still in "
                               "a party with %s — leaving it (ADR 269)",
                               " and ".join(p.name for p in who))
            self._found_at = self._clock()
            return True
        if who is None:
            self._unread += 1
        else:
            self._others += 1
        if self._others >= OTHERS_READS or self._unread >= teams.MAX_UNREAD:
            self._looking = False
            logger.info("OLD PARTY: %s — staying in it (ADR 269)",
                        "the PARTY panel does not read" if who is None
                        else "none of our accounts is in this party")
        return self._looking

    # WAITING, CLICK TO UNREADY: the same party, already readied.
    holds_unready = holds_ready

    def _fresh(self) -> bool:
        return (self._found_at is not None
                and self._clock() - self._found_at <= teams.READY_HELD_S)

    def due_in_party(self) -> bool:
        return (self._looking and not self.active() and self._fresh()
                and self._clock() >= self._next_try)

    def holds_lobby(self) -> bool:
        return self.active() or (self._looking and self._fresh())

    def _book(self, outcome: str) -> None:
        self._tries += 1
        self._next_try = self._clock() + RETRY_AFTER_S
        # Stopped: the operator took the lobby, and what party it has now is theirs.
        if outcome != FAILED or self._tries >= MAX_TRIES:
            self._looking = False

    def start(self, navigation: LeaveParty) -> threading.Thread:
        """Run the trip on a thread of its own. Active first, so READY stays held between
        due and run."""
        self._active.set()

        def _run():
            outcome, why = FAILED, "the trip raised"
            try:
                outcome, why = navigation.run()
            except Exception:
                logger.exception("OLD PARTY: the trip failed")
            finally:
                self._book(outcome)
                self._active.clear()
            given_up = outcome == FAILED and not self._looking
            logger.log(logging.WARNING if outcome == FAILED else logging.INFO,
                       "OLD PARTY: %s — %s%s (ADR 269)", outcome, why,
                       f"; {self._tries} tries, no more this session" if given_up else "")

        thread = threading.Thread(target=_run, daemon=True, name="old-party")
        thread.start()
        return thread


def our_others(cfg, account: str) -> "tuple[PartnerName, ...]":
    """Every account of ours but this session's, by `teams.names`."""
    names = (cfg.get("teams") or {}).get("names") or {}
    parsed = (PartnerName.parse(str(name)) for who, name in names.items() if who != account)
    return tuple(name for name in parsed if name is not None)


def build(cfg, crops, grab_frame, ocr, click, stop, find_x, live: bool, account: str):
    """The errand for this session, and what starts its trip. On in a live session started for
    no team, with our names in config.local.yaml: a team's seat belongs in its party."""
    ours = our_others(cfg, account)
    missing = [c for c in CROPS if c not in crops]
    wanted = live and teams.session_team() is None and bool(ours)
    if wanted and missing:
        logger.warning("OLD PARTY: off — crops not calibrated: %s", ", ".join(missing))

    def read_party():
        frame = grab_frame()
        if frame is None:
            return None
        who = ocr(in_party, frame, crops[teams.PARTY_PANEL], ours, timeout=READ_TIMEOUT_S)
        if who:
            return who
        size = ocr(party_size, frame, crops[teams.PARTY_PANEL])
        return [] if size is not None and size > 1 else None

    errand = OldParty(wanted and not missing, read_party)
    step_s = float((cfg.get("teams") or {}).get("step_timeout_s",
                                                schema_default("teams.step_timeout_s")))

    def start() -> threading.Thread:
        return errand.start(LeaveParty(crops, grab_frame, ocr, click, stop, ours, find_x,
                                       step_timeout_s=step_s))
    return errand, start
