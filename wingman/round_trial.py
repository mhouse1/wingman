"""Design 022 Phase 4: the per-round trial draw, in one place.

Ten trials drew their arm the same way, each with its own copy: `first` with
probability `share`, `second` otherwise, once a round. The eight trial classes
now inherit `RoundTrial`; the two draws inside larger classes (`TerrainService`,
ADR 174, and the ADR 171 mission draw in `Controller`) call `draw`. Nothing
changes in what they draw or log.

Phase 5 (an adaptive share, one trial and one ADR at a time) changes the share
here, so every trial reports the probability its arm was drawn with
(`probability`). ADR 211 is the first: after each session a script sets the
next share from the chance that the `first` arm does better (`p_first_better`,
whole sessions resampled, the arms compared within each session since ADR 216),
kept inside `floor` and moved at most `max_step`
(`next_share`), which the script scales by the rounds the newest sessions
flew. A live run reads it back (`read_share`). ADR 221 is the second, on score
per round: the chance that the `first` arm scores more (`p_first_higher`, the
same resampling, the means compared within each session).

ADR 235: every per-round trial is one row of `TRIAL_SPECS`: its round tag, the
prefix of the event that tags a round with its arm, its two arms, and, for a
trial whose share follows its outcome, where its settings live. The stats
tracker's tag table, `scripts/trial-shares.py` and the live run's share files
all read it, so a trial cannot draw an arm that no round records (the turn
brake did, from 2026-11-21 to 2026-12-12).

Standard library only. `read_share` is the only I/O.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import NamedTuple

# ADR 211: learned trial shares, one JSON file per trial. Untracked
# (test_screenshots/ is git-ignored); only a live run reads it.
TRIALS_DIR = Path(__file__).resolve().parent.parent / "test_screenshots" / "trials"

# Design 022 Phase 5: the outcome an adaptive share follows.
CRASHES, SCORE = "crashes", "score"
# The settings an adaptive trial keeps in its config section, each after its prefix.
ADAPTIVE_SETTINGS = ("share", "allocation", "floor", "max_step", "step_rounds")


class Adaptive(NamedTuple):
    """How a trial's share follows its outcome (Design 022 Phase 5). `adr` made it
    adaptive. Its settings are `prefix` + ADAPTIVE_SETTINGS in the config section at
    `section`. `outcome` is CRASHES (no-card deaths a round, fewer is better) or
    SCORE (score a round, more is better). A live run logs the share it read as
    `<log_label>: share ...`."""
    adr: int
    section: "tuple[str, ...]"
    prefix: str
    outcome: str
    log_label: str

    def schema_key(self, what: str) -> str:
        """The dotted config key of one of its settings."""
        return ".".join(self.section + (self.prefix + what,))


class TrialSpec(NamedTuple):
    """One per-round trial (ADR 235). `tag` is its round tag in the stats files and
    names its share file. A round is tagged by the event `<event>_arm_<arm>`.
    `decision` names the document that set the trial up, and `name` is how lines
    and summaries call it. `adaptive` is None while its share is fixed."""
    tag: str
    event: str
    first: str
    second: str
    decision: str
    name: str
    adaptive: "Adaptive | None" = None

    @property
    def arms(self) -> "tuple[str, str]":
        return self.first, self.second

    def event_name(self, arm: str) -> str:
        """The event that tags a round with `arm`."""
        return f"{self.event}_arm_{arm}"

    @property
    def share_file(self) -> Path:
        """Where scripts/trial-shares.py writes its learned share (ADR 211)."""
        return TRIALS_DIR / f"{self.tag}.json"


TRIAL_SPECS = (
    TrialSpec("mission", "mission", "j20", "acs", "ADR 171", "J-20 mission"),
    TrialSpec("agree_resupply", "agree", "holdoff", "override", "ADR 172", "resupply holdoff",
              Adaptive(221, ("behavior_tree", "climb", "warning_agreement"), "resupply_holdoff_",
                       SCORE, "RESUPPLY HOLDOFF TRIAL")),
    TrialSpec("map_warning", "map", "map", "control", "ADR 174", "map warning",
              Adaptive(223, ("terrain_service",), "trial_", SCORE, "MAP TRIAL")),
    TrialSpec("known_air", "escape", "escape", "control", "ADR 214", "known-air escape"),
    TrialSpec("close_brake", "brake", "brake", "control", "ADR 179", "closing brake"),
    TrialSpec("pullout_floor", "pullout", "rock", "fixed", "ADR 222", "pull-out rock",
              Adaptive(231, ("behavior_tree", "climb", "pullout"), "rock_", SCORE, "PULL-OUT TRIAL")),
    TrialSpec("hold_target", "hold", "hold", "evade", "ADR 181", "chase hold"),
    TrialSpec("start_climb", "start", "skip", "climb", "ADR 204", "start climb",
              Adaptive(211, ("acs_mission",), "start_skip_", CRASHES, "START CLIMB TRIAL")),
    TrialSpec("golden_follow", "follow", "follow", "control", "ADR 205", "golden-path follower"),
    TrialSpec("gun_aim", "gun", "ring", "marker", "Design 021 Phase 3", "gun lead ring"),
    TrialSpec("lead_aim", "lead", "lead", "marker", "ADR 247", "lead aim"),
    TrialSpec("chase_roll", "roll", "short", "full", "ADR 250", "chase roll"),
    TrialSpec("overhang", "overhang", "way_out", "climb", "ADR 232", "overhang way out"),
    TrialSpec("turn_brake", "turn", "brake", "control", "operator 2026-11-21", "turn brake",
              Adaptive(236, ("pursuit_mode", "turn_brake"), "", SCORE, "TURNBRAKE TRIAL")),
    TrialSpec("point_run", "point", "run", "pass", "ADR 263", "point run"),
)


def trial_spec(tag: str) -> TrialSpec:
    """The registry's row for `tag`; KeyError names an unknown one."""
    for spec in TRIAL_SPECS:
        if spec.tag == tag:
            return spec
    raise KeyError(f"no per-round trial tagged {tag!r} in TRIAL_SPECS")


def round_arm_events() -> "dict[str, tuple[str, str]]":
    """Every arm event, mapped to the round tag and arm it records."""
    return {spec.event_name(arm): (spec.tag, arm) for spec in TRIAL_SPECS for arm in spec.arms}


# ADR 236: arms recovered from a trial's draw lines for rounds its tag never reached,
# one JSON file per trial (scripts/trial-backfill.py writes it; trial-shares reads it).
BACKFILL_DIR = TRIALS_DIR / "backfill"


def round_key(position: int, mission: dict) -> str:
    """How a backfill file names a round of a stats file: its `index`, else its place."""
    return str(mission.get("index", position))


def check_share(share: float, label: str) -> float:
    """`share` as a float, or ValueError naming the config key when it is outside 0 to 1."""
    if not 0.0 <= share <= 1.0:
        raise ValueError(f"{label} {share!r} is outside 0 to 1")
    return float(share)


def draw(rng: "random.Random", share: float, first: str, second: str) -> str:
    """One round's arm: `first` with probability `share`, `second` otherwise."""
    return first if rng.random() < share else second


class RoundTrial:
    """A trial whose arm is drawn once a round. The round start draws it on the
    main loop; other threads read `arm`."""

    def __init__(self, share: float, first: str, second: str, *, label: str,
                 rng: "random.Random | None" = None) -> None:
        self.share = check_share(share, label)
        self.first = first
        self.second = second
        self._rng = rng if rng is not None else random.Random()
        self.arm: "str | None" = None
        self.rounds = 0             # rounds whose arm was drawn

    @property
    def enabled(self) -> bool:
        return self.share > 0.0

    @property
    def probability(self) -> "float | None":
        """The probability the current arm was drawn with; None with no arm."""
        if self.arm is None:
            return None
        return self.share if self.arm == self.first else 1.0 - self.share

    def draw(self) -> str:
        """Draw an arm now, whether or not the trial is on, and count the round."""
        self.arm = draw(self._rng, self.share, self.first, self.second)
        self.rounds += 1
        return self.arm

    def new_round(self) -> "str | None":
        """Draw this round's arm, or None while the trial is off."""
        if not self.enabled:
            self.arm = None
            return None
        return self.draw()


def rate_ratio_within(sessions) -> "float | None":
    """ADR 216: the `first` arm's event rate over the `second` arm's, compared inside each
    session and pooled across them (the Mantel-Haenszel rate ratio, rounds as the exposure).

    `sessions` holds one (first_rounds, first_events, second_rounds, second_events) per session.
    Only sessions that drew both arms count: one that flew a single arm says nothing about the
    difference. None when no session drew both, or neither arm had an event in them; infinity
    when only the `first` arm had events."""
    num = den = 0.0
    both = False
    for a, b, c, d in sessions:
        if a <= 0 or c <= 0:
            continue
        both = True
        rounds = a + c
        num += b * c / rounds
        den += d * a / rounds
    if not both or (num == 0.0 and den == 0.0):
        return None
    return math.inf if den == 0.0 else num / den


def p_first_better(sessions, lower_is_better: bool, draws: int = 4000, seed: int = 0) -> float:
    """ADR 211 D2, compared within sessions (ADR 216): the chance that the `first`
    arm's rate is the better one.

    `sessions` holds one (first_rounds, first_events, second_rounds, second_events)
    per session. Whole sessions are resampled with replacement, so a session's jet
    and lobby stay with its rounds. Each resample compares the arms inside its
    sessions (`rate_ratio_within`), never by rates pooled across them: once the
    share moves, an arm's pooled rate leans toward the sessions that drew it most,
    and three sessions with no difference between the arms moved the pooled answer
    from 0.904 to 0.736 (CR-020-04). A resample with no ratio, or a ratio of 1,
    counts half. No sessions: 0.5."""
    sessions = [tuple(float(v) for v in s) for s in sessions]

    def first_wins(sample) -> "bool | None":
        ratio = rate_ratio_within(sample)
        if ratio is None or math.isclose(ratio, 1.0):
            return None
        return (ratio < 1.0) == lower_is_better
    return _resampled_chance(sessions, first_wins, draws, seed)


def mean_difference_within(sessions) -> "float | None":
    """ADR 221: the `first` arm's mean per round less the `second` arm's (score per
    round), taken inside each session and pooled across them. Each session weighs
    n1 n2 / (n1 + n2), the inverse of its difference's variance when both arms'
    rounds spread alike, so a session with one round of an arm counts little.

    `sessions` holds one (first_values, second_values) per session, each a list of
    its rounds' values. Only sessions that drew both arms count. None when none did."""
    return _weighted_difference([_means(first, second) for first, second in sessions])


def p_first_higher(sessions, draws: int = 4000, seed: int = 0) -> float:
    """ADR 221: the chance that the `first` arm's mean per round is the higher one
    (score), with whole sessions resampled as `p_first_better` resamples them and
    the arms compared within each (`mean_difference_within`). A resample with no
    session that drew both arms, or no difference, counts half. No sessions: 0.5."""
    summaries = [_means(first, second) for first, second in sessions]

    def first_wins(sample) -> "bool | None":
        difference = _weighted_difference(sample)
        if difference is None or math.isclose(difference, 0.0, abs_tol=1e-9):
            return None
        return difference > 0.0
    return _resampled_chance(summaries, first_wins, draws, seed)


def _means(first, second) -> "tuple[int, float, int, float]":
    """(n1, mean1, n2, mean2) of one session's two lists of values; a mean of an
    empty list is 0 and is never used."""
    first, second = [float(v) for v in first], [float(v) for v in second]
    return (len(first), sum(first) / len(first) if first else 0.0,
            len(second), sum(second) / len(second) if second else 0.0)


def _weighted_difference(summaries) -> "float | None":
    num = den = 0.0
    for n1, mean1, n2, mean2 in summaries:
        if n1 <= 0 or n2 <= 0:
            continue
        weight = n1 * n2 / (n1 + n2)
        num += weight * (mean1 - mean2)
        den += weight
    return None if den == 0.0 else num / den


def _resampled_chance(sessions, first_wins, draws: int, seed: int) -> float:
    """The share of `draws` resamples of whole sessions, drawn with replacement, in
    which `first_wins` says the `first` arm is the better; None from it is a tie
    and counts half. No sessions: 0.5."""
    if not sessions:
        return 0.5
    rng = random.Random(seed)
    n = len(sessions)
    wins = 0.0
    for _ in range(draws):
        verdict = first_wins([sessions[rng.randrange(n)] for _k in range(n)])
        wins += 0.5 if verdict is None else float(verdict)
    return wins / draws


def next_share(p_first: float, last: float, floor: float, max_step: float) -> float:
    """ADR 211 D3: the next share of the `first` arm. It heads for `p_first`, kept
    inside floor .. 1 - floor, and moves at most `max_step` from `last`."""
    lo, hi = floor, 1.0 - floor
    target = min(max(p_first, lo), hi)
    step = min(max(target - last, -max_step), max_step)
    return round(min(max(last + step, lo), hi), 4)


def read_share(path, fallback: float) -> "tuple[float, bool, str]":
    """ADR 211 D4: the share a live run draws with, whether it came from the
    file, and a note saying where it came from or why it did not."""
    name = Path(path).name
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        share = check_share(float(data["share"]), "share")
    except FileNotFoundError:
        return fallback, False, f"no {name}"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return fallback, False, f"{name} unreadable ({exc})"
    return share, True, (f"{name}, written {data.get('written', '?')}, "
                         f"P(first better) {data.get('p_first_better', '?')}")
