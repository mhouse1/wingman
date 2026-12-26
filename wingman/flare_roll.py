"""The flare roll's wait (FR-011, ADR 184), and in a chase its cap (ADR 250).

The flare roll holds the barrel roll (`;`, ADR 185) on every incoming-missile
alert, until `flare_roll_after_s` past the later of the burst's last flare and the
last sight of the warning (operator, 2026-11-16). `RollWait` keeps that count for
one roll. It moved here from `Controller._run_flare_roll` unchanged, under ADR
229's size ratchet. The controller still presses and releases the key.

ADR 250 (Design 022's step 3 of 2026-12-18, operator 2026-12-22): after a missile
warning in a chase, wingman died within 10 s after 52% of 4,198 warnings and the
operator after 29% of 313. The operator barely changes their flying on a warning,
and rolls in a third of them for about 1.4 s. Wingman rolls on 77% of them and
holds the roll a median 4.9 s. In a `short` round, a roll that begins while the
chase has its target in view lets go of the key at `chase_roll.max_s`. Its wait
goes on with the key up, so the later alerts of the same warning (78% of rolls
see one, 2026-12-18 to 22) start no second roll. In a `full` round, and for a roll
begun with no target in view, the roll holds as before.

Standard library only, apart from the config defaults. No clock: callers pass `now`.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

from .config_schema import schema_default
from .round_trial import RoundTrial
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

SHORT_ARM, FULL_ARM = "short", "full"
_SECTION = "behavior_tree.missile_evade."


class ChaseRollTrial(RoundTrial):
    """ADR 250: this round's arm. `short` (with probability `share`) lets a roll begun
    in a chase go at the cap; `full` holds it as before. Drawn once a round at the
    round start (main loop); read on the roll's thread."""

    def __init__(self, share: float, rng=None) -> None:
        super().__init__(share, SHORT_ARM, FULL_ARM, label="chase_roll.share", rng=rng)


class RollWait:
    """One flare roll's wait (FR-011). It lasts until `after_s` past the later of each
    burst's last flare and the last sight of the incoming warning, and at most `max_s`
    with a burst still unreported unless the warning still shows. With `cap_at` set
    (ADR 250), the key goes up then and the wait goes on. `chase_arm` is the trial arm
    of a roll begun in a chase, else None."""

    def __init__(self, started: float, after_s: float, max_s: float,
                 cap_at: "float | None" = None, chase_arm: "str | None" = None) -> None:
        self.started = started
        self.after_s = after_s
        self.max_s = max_s
        self.cap_at = cap_at
        self.chase_arm = chase_arm
        self.key_up = False
        self._pending: "list[threading.Event]" = []
        self._release_at = 0.0

    def over(self, now: float, bursts: "queue.SimpleQueue[threading.Event]",
             seen: float) -> "str | None":
        """Why the wait is over at `now`, or None. `bursts` holds the events of the
        bursts reported since the last look, each set once its last flare is out.
        `seen` is the warning's last sighting (0.0: never). "flares done": every burst
        is out and `after_s` has passed since it and since the warning. "cap": a burst
        is still unreported at `max_s`, with the warning gone `after_s` too."""
        while True:
            try:
                self._pending.append(bursts.get_nowait())
            except queue.Empty:
                break
        for burst in [b for b in self._pending if b.is_set()]:
            self._pending.remove(burst)
            self._release_at = max(self._release_at, now + self.after_s)
        # Operator, 2026-11-16: and until the warning has been gone 2 s.
        if seen > 0.0:
            self._release_at = max(self._release_at, seen + self.after_s)
        if not self._pending and now >= self._release_at:
            return "flares done"
        if self._pending and now - self.started >= self.max_s and now >= self._release_at:
            return "cap"
        return None

    def key_up_due(self, now: float) -> bool:
        """ADR 250: True once, when the cap has come and the key is still down."""
        if self.cap_at is None or self.key_up or now < self.cap_at:
            return False
        self.key_up = True
        return True


class FlareRollTiming:
    """The flare roll's timing settings and ADR 250's trial. `begin` and `end` run
    on the roll's thread, `new_round` on the main loop. Presses no key.

    `chase()` says whether the pursuit has a target with the steering, and when it
    last had it in view (time.time()). A roll counts as begun in a chase when that
    was under `view_s` ago. Design 022 counted a warning in a chase the same way:
    a target held in the 2 s before."""

    def __init__(self, after_s: float, max_s: float, share: float, cap_s: float,
                 view_s: float, chase: "Callable[[], tuple[bool, float]]", rng=None) -> None:
        self.after_s = float(after_s)
        self.max_s = float(max_s)
        self.cap_s = float(cap_s)
        self.view_s = float(view_s)
        self.trial = ChaseRollTrial(share, rng=rng)
        self._chase = chase
        self.wait: "RollWait | None" = None
        # By arm, the key-down seconds of each roll begun in a chase.
        self._held: "dict[str, list[float]]" = {}

    @classmethod
    def from_config(cls, missile_evade: dict, chase) -> "FlareRollTiming":
        """From `behavior_tree.missile_evade`, its `chase_roll` section included."""
        cfg = missile_evade or {}
        cr = cfg.get("chase_roll") or {}

        def get(section: dict, key: str, prefix: str = "") -> float:
            return float(section.get(key, schema_default(_SECTION + prefix + key)))
        return cls(get(cfg, "flare_roll_after_s"), get(cfg, "flare_roll_max_s"),
                   get(cr, "share", "chase_roll."), get(cr, "max_s", "chase_roll."),
                   get(cr, "view_s", "chase_roll."), chase)

    @property
    def key_up(self) -> bool:
        """True while the newest roll's key is up and its wait goes on (ADR 250)."""
        wait = self.wait
        return wait is not None and wait.key_up

    def in_chase(self, now: float) -> bool:
        """The chase had its target in view under `view_s` before `now`. Its failure
        must not cost the roll: it then counts as no chase."""
        try:
            has_target, seen_ts = self._chase()
        except Exception as exc:
            log_suppressed(logger, "chase_roll_chase", exc)
            return False
        return bool(has_target) and now - float(seen_ts) < self.view_s

    def begin(self, now: float) -> RollWait:
        """A roll starts at `now`: its wait, with ADR 250's cap in a `short` round's
        chase. A roll begun in a chase logs its arm while the trial is on."""
        arm = self.trial.arm
        cap_at = chase_arm = None
        if arm is not None and self.in_chase(now):
            chase_arm = arm
            if arm == SHORT_ARM:
                cap_at = now + self.cap_s
            logger.info("CHASEROLL: a roll in a chase, %s arm — %s (ADR 250)", arm,
                        "the key goes up at %.1fs" % self.cap_s if cap_at is not None
                        else "held as before")
        self.wait = RollWait(now, self.after_s, self.max_s, cap_at, chase_arm)
        return self.wait

    def end(self, wait: RollWait, reason: str, now: float) -> None:
        """The roll's wait is over at `now` for `reason`. Counts a roll begun in a chase
        by its key-down time, and logs the end of a wait that went on after the cap."""
        if wait.key_up:
            logger.info("CHASEROLL: the warning's wait over (%s, %.1fs), the key up since "
                        "the chase cap", reason, now - wait.started)
        if wait.chase_arm is not None:
            down = (wait.cap_at if wait.key_up else now) - wait.started
            self._held.setdefault(wait.chase_arm, []).append(down)

    def new_round(self, note) -> None:
        """A round has started: draw ADR 250's arm, log it, and tag the round through
        `note(event, ts)` (None: no tag)."""
        arm = self.trial.new_round()
        if arm is None:
            return
        logger.info("CHASEROLL TRIAL: round %d — %s arm (ADR 250, share %.2f)",
                    self.trial.rounds, arm, self.trial.share)
        if note is not None:
            try:
                note("roll_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "chase_roll_note", exc)

    def summary_lines(self) -> "list[str]":
        """The shutdown line: by arm, the rolls begun in a chase and their key-down time."""
        if not self.trial.rounds:
            return []
        parts = []
        for arm in (SHORT_ARM, FULL_ARM):
            held = sorted(self._held.get(arm, ()))
            med = held[len(held) // 2] if held else 0.0
            parts.append("%s arm %d (key down median %.1fs)" % (arm, len(held), med))
        return ["CHASEROLL: %d rounds drawn; rolls begun in a chase: %s; cap %.1fs, chase "
                "window %.1fs" % (self.trial.rounds, ", ".join(parts), self.cap_s, self.view_s)]
