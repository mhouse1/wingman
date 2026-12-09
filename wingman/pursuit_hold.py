"""ADR 181: whether this round's chase stays on its target through missile and
terrain warnings.

Operator, 2026-11-15: "when pursuing a target it stays on pursuit, regardless of
terrain signal or incoming missile". Leaving a target to evade costs the lock and
the time to find it again: on 2026-11-15 the target was out of view after 296 of
297 flare rolls that began with it in view, and back within 20 s after only 151 of
them, a median 8.0 s later.

The arm is drawn once a round, as ADR 172, 174 and 179 draw theirs, so that the
rule can be judged against rounds without it in the same session.
"""

from __future__ import annotations

import random

from .round_trial import RoundTrial

HOLD, EVADE = "hold", "evade"


class PursuitHoldTrial(RoundTrial):
    """This round's arm. `hold` (with probability `share`): while the chase has a
    target in view nothing takes the airframe from it. `evade`: the flare roll,
    the crash recovery's overrides and the terrain turn act as before. Drawn at
    the round start (main loop); read on the pursuit and tactic threads."""

    def __init__(self, share: float, rng: "random.Random | None" = None) -> None:
        super().__init__(share, HOLD, EVADE, label="hold_target share", rng=rng)
