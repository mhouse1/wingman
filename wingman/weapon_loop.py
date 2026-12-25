"""The 'x' key's weapon loop: taps the active weapon at an interval until told to stop.

It runs only in a battle state. On 2026-12-25 05:17:28 an 'x' typed into the party
chat in GAME_STARTING turned it on, and it tapped 'f' about once a second for 57 s
(operator: "weapon loop should not run in GAME_LOBBY").
"""

import logging
import threading

from .keybindings import TOGGLE_WEAPON_LOOP_KEY
from .state import BATTLE_STATES

logger = logging.getLogger(__name__)


class WeaponLoop:
    """`fire` taps the weapon once. `game_state` returns the FSM state now, or None
    when there is no analyzer to ask; the loop then runs unchecked."""

    def __init__(self, fire, game_state, interval_s: float):
        self._fire = fire
        self._game_state = game_state
        self._interval_s = interval_s
        self._thread = None
        self._stop = threading.Event()
        self.active = False

    def _state_outside_battle(self):
        """The current state when it is not a battle state, else None."""
        state = self._game_state()
        return None if state is None or state in BATTLE_STATES else state

    def start(self) -> None:
        """Start firing, unless the loop already runs or there is no battle."""
        if self.active:
            logger.debug("Controller: weapon loop already running")
            return
        outside = self._state_outside_battle()
        if outside is not None:
            logger.info("Controller: '%s' ignored in %s — the weapon loop runs only in "
                        "a battle", TOGGLE_WEAPON_LOOP_KEY, outside.name)
            return
        # An event of its own, so a loop that outlives stop()'s join stays stopped.
        self._stop = threading.Event()
        self.active = True
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self._thread.start()

    def _run(self, stop: threading.Event) -> None:
        logger.info("Controller: weapon loop started (interval=%.2fs)", self._interval_s)
        try:
            while not stop.is_set():
                outside = self._state_outside_battle()
                if outside is not None:
                    logger.info("Controller: weapon loop ends — %s is no battle", outside.name)
                    break
                try:
                    self._fire()
                except Exception as e:
                    logger.warning("Controller: weapon loop fire failed: %s", e)
                if stop.wait(timeout=self._interval_s):
                    break
        except Exception:
            logger.exception("Controller: weapon loop error")
        finally:
            if stop is self._stop:
                self.active = False
            logger.info("Controller: weapon loop stopped")

    def stop(self) -> None:
        """Stop firing and wait briefly for the tap in hand to end."""
        if not self.active:
            logger.debug("Controller: weapon loop not running")
            return
        logger.info("Controller: stopping weapon loop")
        self._stop.set()
        self.active = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def toggle(self) -> None:
        """Turn the loop on or off; off works in every state."""
        logger.info("Controller: toggling weapon loop %s", "OFF" if self.active else "ON")
        if self.active:
            self.stop()
        else:
            self.start()
