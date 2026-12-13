"""A main-loop backstop for the GAME_STARTING timeout. Code Review 006 DESIGN-3.

The timeout that moves GAME_STARTING to GAME_STARTING_STALLED belongs to the
controller's starting loop (`_game_starting_hud_loop`, or the Good-Luck loop),
which fires `starting_timeout` once `mission.starting_max_wait_s` has passed.
Nothing else watched the state. A loop that never started, or died on an
exception, left the FSM in GAME_STARTING with nothing to move it on.

`StartingBackstop` notes each entry into GAME_STARTING from the FSM's own
transition events. Ticked by the main loop, it fires `starting_timeout` once the
state has outlived the loop's own limit by `STARTING_BACKSTOP_MARGIN_S`. While
the loop works it never fires: the loop times out first, or launches the
mission. Firing takes the loop's own trigger, so the main loop's
GAME_STARTING_STALLED guard reclassifies the screen afterwards, as it does after
the loop's timeout.
"""

import logging
import time

from .controller_config import ControllerConfig
from .state import GameEvent, GameState

logger = logging.getLogger(__name__)

# Slack past the loop's own deadline before the backstop calls the loop dead. The
# loop checks its deadline once a pass, and a pass lasts at most 5 s (the
# Good-Luck loop's press interval), so 30 s is several passes. A chosen margin,
# not a measurement.
STARTING_BACKSTOP_MARGIN_S = 30.0


class StartingBackstop:
    """Fires `starting_timeout` once per GAME_STARTING entry that outlives the loop.

    `limit_s` is the loop's own limit: `starting_max_wait_s`, plus the Good-Luck
    wait when the Good-Luck loop runs, as that wait can start just inside the
    limit. Times are wall-clock (`time.time()`), the clock the FSM's transition
    events carry.
    """

    def __init__(self, analyzer, limit_s: float, *,
                 margin_s: float = STARTING_BACKSTOP_MARGIN_S,
                 name: str = "starting_backstop"):
        self._analyzer = analyzer
        self._limit_s = float(limit_s)
        self._fire_after_s = self._limit_s + float(margin_s)
        self._entered = 0.0               # when GAME_STARTING was entered; 0 when not in it
        analyzer.subscribe(GameEvent.FSM_TRANSITION, self._on_transition, name=name)

    @classmethod
    def from_config(cls, analyzer, cfg, **kwargs) -> "StartingBackstop":
        """The limit the controller's loop reads, from the same config reader."""
        c = ControllerConfig.from_config(cfg)
        good_luck = c.good_luck_wait_s if c.starting_signal == "good_luck" else 0.0
        return cls(analyzer, c.starting_max_wait_s + good_luck, **kwargs)

    def _on_transition(self, _trigger, _prev_name, next_name, ts) -> None:
        self._entered = float(ts) if next_name == GameState.GAME_STARTING.name else 0.0

    def tick(self, now: "float | None" = None) -> bool:
        """Fire the timeout if it is overdue; True when it fired."""
        entered = self._entered
        if not entered or self._analyzer.game_state != GameState.GAME_STARTING:
            return False
        now = time.time() if now is None else now
        if now - entered < self._fire_after_s:
            return False
        self._entered = 0.0
        logger.warning(
            "GAME_STARTING for %.0fs: the starting loop did not end it at its %.0fs "
            "limit; firing starting_timeout (CR-006 DESIGN-3)", now - entered, self._limit_s)
        self._analyzer.trigger_event("starting_timeout")
        return True
