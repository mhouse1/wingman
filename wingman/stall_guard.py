"""The stall guard, and each round's record of how often it was flown too slowly (ADR 141 D4, ADR 264).

`StallGuard` lets go of the airbrake and holds the afterburner while the aircraft is slower
than `behavior_tree.stall_prevention.min_speed_kph` (operator directive: "if speed below
300KPH it should deactivate break and activate afterburner"). Tree-independent: the battle
tick calls it whatever tactic holds the airframe, the climb's emergency airbrake included.
A near-stall is a physical fact about the aircraft, not a tactical decision.

It engages on `confirm_reads` separate HUD readings and lets go on the first one back at the
floor. Until ADR 264 it counted its own ticks, so one misread speed counted twice while the
filter turned away the true readings after it (2026-12-25 05:58:57, 163 KPH for about 900).

`SlowSpells` counts those readings, and keeps the round's own count of slow spells and the
seconds spent in them, for the stats file. It counts with the guard switched off too, and
never while the operator flies.

Moved out of `Controller` by ADR 264 (ADR 251 D6): given its inputs, it knows nothing of the
controller or the analyzer.
"""

from __future__ import annotations

import logging
from typing import Callable

from .input_layer import InputLayer
from .keybindings import AFTERBURNER_KEY, AIRBRAKE_KEY
from .state import BATTLE_STATES, GameState

logger = logging.getLogger(__name__)


class SlowSpells:
    """How often, and for how long, wingman flew a round under `floor_kph`.

    A spell is `confirm` separate readings in a row under the floor. Its time runs from the
    first of them to the first reading back at the floor, or to its last low one when a
    death, a takeover or the round's end cuts it short."""

    def __init__(self, floor_kph: float, confirm: int):
        self._floor = floor_kph
        self._confirm = confirm
        self._read_at: "float | None" = None    # the newest reading counted
        self._low = 0                           # separate low readings in a row
        self._first_low = self._last_low = 0.0
        self._round: dict = self.new_round()

    def new_round(self) -> dict:
        """The record of the round starting now. It fills while the round is flown."""
        self._round = {"count": 0, "seconds": 0.0}
        return self._round

    def note(self, speed: "float | None", read_at: "float | None") -> int:
        """One tick: the speed in hand and when it was read, or (None, None) with no fresh
        reading or while wingman does not fly. Returns the separate low readings in a row."""
        if speed is None:
            self._end(self._last_low)
        elif read_at != self._read_at:
            self._read_at = read_at
            if speed >= self._floor:
                self._end(read_at)
            else:
                self._low += 1
                self._last_low = read_at
                if self._low == 1:
                    self._first_low = read_at
                if self._low == self._confirm:
                    self._round["count"] += 1
        return self._low

    def _end(self, at: float) -> None:
        if self._low >= self._confirm:
            self._round["seconds"] = round(self._round["seconds"] + at - self._first_low, 1)
        self._low = 0


class StallGuard:
    """Call `tick` with the game state every tick.

    `inputs` is the key bookkeeping every press goes through. `read_speed` returns the speed
    in KPH and when the HUD was read, or (None, None) with no fresh reading."""

    def __init__(self, cfg: "dict | None", *, inputs: InputLayer,
                 read_speed: Callable[[], "tuple[float | None, float | None]"]):
        cfg = cfg or {}
        self._enabled = bool(cfg.get("enabled", False))
        self._floor = float(cfg.get("min_speed_kph", 300.0))
        self._confirm = max(1, int(cfg.get("confirm_reads", 2)))
        self._inputs = inputs
        self._read_speed = read_speed
        self.spells = SlowSpells(self._floor, self._confirm)
        self.active = False     # the guard owns the airbrake and afterburner keys

    def tick(self, game_state: GameState) -> None:
        takeover = self._inputs.takeover_active()
        in_battle = game_state in BATTLE_STATES
        speed, read_at = self._read_speed() if in_battle and not takeover else (None, None)
        low_reads = self.spells.note(speed, read_at)
        if not self._enabled or takeover:
            return
        if not in_battle:
            if self.active:   # 2026-12-21 03:29:51: else 'e' stays held into the lobby
                self._release()
            return
        if not self._inputs.may_hold_key(AIRBRAKE_KEY, "stall_prevention"):
            return
        if speed is None:
            # Stale OCR: keep the state; re-assert a hold another subsystem dropped.
            if self.active:
                self._hold()
        elif speed >= self._floor:
            if self.active:
                self._release()
                logger.info("Controller: stall prevention — speed recovered to %d "
                            "KPH — afterburner released", speed)
        elif self.active:
            # Re-assert every tick, as note_afterburner_cruise does (ADR 134 D9), so a
            # key something else dropped this tick is back within one.
            self._hold()
        elif low_reads >= self._confirm:
            self.active = True
            self._hold()
            logger.warning(
                "\033[91m⚠ STALL PREVENTION — speed %d KPH below %.0f KPH — airbrake "
                "released, afterburner held (operator directive)\033[0m", speed, self._floor)

    def _hold(self) -> None:
        self._inputs.climb_key(AIRBRAKE_KEY, press=False, action="stall_prevention")
        self._inputs.climb_key(AFTERBURNER_KEY, press=True, action="stall_prevention")

    def _release(self) -> None:
        self.active = False
        self._inputs.climb_key(AFTERBURNER_KEY, press=False, action="stall_prevention")
