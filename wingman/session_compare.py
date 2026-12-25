"""How a comparison of rounds is judged: whole sessions resampled (ADR 252 D5, ADR 258).

Rounds of one session share its jet, lobby, hour and code, so they are not independent, and
an interval that resamples single rounds is too narrow (ADR 216). Each function here takes
one list of values per session and resamples the sessions, never the rounds.

A resample of k sessions is all one session with chance k^-k. While that is above the
interval's tail (k of 3 or less, for 95%) the interval is only the range of the session
means, so it is marked not `firm`, and `verdict` draws no conclusion from it.

Standard library only.
"""

from __future__ import annotations

import random
from typing import NamedTuple

LEVEL = 0.95
DRAWS = 4000


class Interval(NamedTuple):
    """A mean, or a difference of two, with the interval that resamples whole sessions."""

    mean: float
    low: "float | None"         # None: a single session has no interval
    high: "float | None"
    firm: bool                  # enough sessions for the interval to be a 95% one


def _firm(sessions) -> bool:
    k = len(sessions)
    return k > 0 and float(k) ** -k < (1.0 - LEVEL) / 2.0


def _filled(sessions) -> "list[tuple[float, int]]":
    """(sum, count) of each session that has a value."""
    return [(float(sum(v)), len(v)) for v in sessions if len(v)]


def _mean(sums) -> float:
    return sum(s for s, _n in sums) / sum(n for _s, n in sums)


def _resample(rng, sums) -> float:
    return _mean([sums[rng.randrange(len(sums))] for _ in sums])


def _ends(values) -> "tuple[float, float]":
    values = sorted(values)
    tail = int(len(values) * (1.0 - LEVEL) / 2.0)
    return values[tail], values[-1 - tail]


def mean_interval(sessions, draws: int = DRAWS, seed: int = 0) -> "Interval | None":
    """The mean over every round, one list of values per session. None with no value."""
    sums = _filled(sessions)
    if not sums:
        return None
    if len(sums) == 1:
        return Interval(_mean(sums), None, None, False)
    rng = random.Random(seed)
    low, high = _ends([_resample(rng, sums) for _ in range(draws)])
    return Interval(_mean(sums), low, high, _firm(sums))


def difference(first, second, draws: int = DRAWS, seed: int = 0) -> "Interval | None":
    """The mean of `first` less that of `second`, each side's sessions resampled on their
    own. None when either side has no value."""
    a, b = _filled(first), _filled(second)
    if not a or not b:
        return None
    mean = _mean(a) - _mean(b)
    if len(a) == 1 and len(b) == 1:
        return Interval(mean, None, None, False)
    rng = random.Random(seed)
    low, high = _ends([_resample(rng, a) - _resample(rng, b) for _ in range(draws)])
    return Interval(mean, low, high, _firm(a) and _firm(b))


def verdict(diff: "Interval | None") -> str:
    """What a difference shows. An interval too narrow for its few sessions that still
    holds zero shows no change; one that leaves zero out says nothing yet."""
    if diff is None:
        return "nothing to compare"
    if diff.low is not None and diff.low <= 0.0 <= diff.high:
        return "no change shown"
    if not diff.firm:
        return "too few sessions to say"
    return "higher" if diff.mean > 0.0 else "lower"
