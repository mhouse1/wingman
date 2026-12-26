"""Lobby manual (SAF-001.5): Enter outside a battle hands the operator the game, and
Enter again gives it back.

While it holds, wingman clicks nothing and presses nothing, and the game's window is the
operator's to type in: `input_linux.should_deliver_hotkey` lets no hotkey through from
there but Enter and the arrow keys. The party chat is why. Its letters are hotkeys, and
the Enter that sends a message is this toggle, so chatting used to end the hold. From
2026-12-17 to 2026-12-25 a typed `n` ended 30 of 91 holds and a sent message at least 9.
Wingman then clicked under the operator's hands, and the operator, who had pressed Enter
for exactly that not to happen, ended the session with Backspace.

So an Enter that sends a message leaves the hold on. An Enter on its own ends it.
"""

import logging
import threading
import time

from .state import BATTLE_STATES

logger = logging.getLogger(__name__)

# An Enter this soon after the previous one is the key's auto-repeat, not a second
# press. The same half second the other toggle hotkeys debounce with.
ENTER_REPEAT_S = 0.5
# Text typed longer ago than this is no message for Enter to send: it went out by the
# mouse, or was dropped. In the logs the last hotkey letter of a message came at most
# 10 s before the Enter that sent it.
MESSAGE_S = 30.0


class LobbyManual:
    """`typed_at` gives the time text was last typed at the game's window, 0.0 for
    never. `on_start` and `on_end` are called as a hold starts and as Enter, or a key
    that starts wingman's own work, ends it."""

    def __init__(self, typed_at, on_start, on_end, clock=time.time):
        self._typed_at = typed_at
        self._on_start = on_start
        self._on_end = on_end
        self._clock = clock
        self._hold = threading.Event()
        self._last_enter = 0.0      # every Enter seen here, the key's repeats too

    def active(self) -> bool:
        return self._hold.is_set()

    def enter(self, state) -> bool:
        """Enter was pressed in `state`. True when the press was this toggle's: any
        state but a battle, whatever screen the FSM takes it for.

        A press within ENTER_REPEAT_S of the previous one changes nothing. X repeats a
        held key at about 25 Hz and every repeat restarts the clock, so a held key
        toggles once.

        @relation(SAF-001.5, scope=function)
        """
        if state is None or state in BATTLE_STATES:
            return False
        now = self._clock()
        last, self._last_enter = self._last_enter, now
        if now - last < ENTER_REPEAT_S:
            return True
        if not self.active():
            self._hold.set()
            logger.info("\033[93mController: Enter — lobby manual (SAF-001.5): wingman clicks "
                        "and presses nothing, and no other key at the game's window is a "
                        "hotkey, so you can type. Enter on its own ends it; a battle you "
                        "start is yours.\033[0m")
            self._on_start()
        elif self._typed_at() > max(last, now - MESSAGE_S):
            logger.info("Controller: Enter sent a message — lobby manual stays on; Enter on "
                        "its own ends it")
        else:
            self.end(f"Enter again in {state.name}")
        return True

    def end(self, reason: str) -> None:
        """Wingman has the game again."""
        if self.active():
            self._hold.clear()
            logger.info("\033[93mController: lobby manual ends — %s; wingman resumes\033[0m",
                        reason)
            self._on_end()

    def battle_began(self) -> bool:
        """The hold ends with the battle. True when it was on: the round is then the
        operator's (SAF-001.4)."""
        was_on = self.active()
        self._hold.clear()
        return was_on
