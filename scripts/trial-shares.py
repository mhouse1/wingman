#!/usr/bin/env python3
"""ADR 211 and ADR 221: after a session, set the next share of each per-round trial
whose share follows its own outcome (Design 022 Phase 5).

    trial-shares.py              write test_screenshots/trials/<trial>.json
    trial-shares.py --dry-run    print what it would write

The trials (TRIALS) and their outcomes, read in each round that reached the
end-of-round screen (outcome click_to) by the trial's round tag, from every
session stats file (docs/performance/current and release):

- ADR 204's start climb (ADR 211): crashes per round, `no_card_deaths` (a death
  card with no kill card). The share is the chance that `skip` crashes less a
  round (`wingman.round_trial.p_first_better`).
- ADR 172's resupply holdoff (ADR 221): score per round, the end-of-round
  screen's score. The share is the chance that `holdoff` scores more a round
  (`wingman.round_trial.p_first_higher`).
- ADR 174's map warning (ADR 223) and ADR 222's pull-out rock floor (ADR 231):
  score per round, as ADR 221's.

All resample whole sessions and compare the arms within each session (ADR 216).
The share is kept inside the trial's floor (`next_share`). It moves at most the
trial's max_step for every step_rounds rounds in sessions newer than the last
write counted, in proportion and never more than one step: a 4-round session
moves it 4/30 of a step, and a run with no new session keeps it. (It stepped once
per session until 2026-12-08, and a session the operator stopped after 4 rounds
moved it a whole step.)

Nothing is written for a trial whose allocation is `fixed` or whose share is 0
(off). The config is the one a live run reads: config.yaml with the untracked
config.local.yaml over it. One trial's failure is printed and leaves the other
trials' files.

The trials are the rows of `wingman.round_trial.TRIAL_SPECS` with an adaptive share
(ADR 235), the registry the live run and the stats tracker read.

The Makefile runs it before the airspace rebuild, which the ADR 202 loop runs
after every session. Standard library and PyYAML only.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.config_schema import schema_default  # noqa: E402
from wingman.round_trial import (ADAPTIVE_SETTINGS, BACKFILL_DIR, CRASHES,  # noqa: E402
                                 SCORE, TRIAL_SPECS, TRIALS_DIR, mean_difference_within,
                                 next_share, p_first_better, p_first_higher,
                                 rate_ratio_within, round_key)

CONFIG = REPO / "wingman" / "config.yaml"
STATS_DIRS = (REPO / "docs" / "performance" / "current", REPO / "docs" / "performance" / "release")
DRAWS = 4000
SETTINGS = ADAPTIVE_SETTINGS


class Trial(NamedTuple):
    """A per-round trial whose share follows its outcome. `tag` is its round tag in
    the stats files and names its file. Its settings are `prefix` + SETTINGS in the
    config section at `section`. `outcome` is CRASHES (no-card deaths a round, fewer
    is better) or SCORE (score a round, more is better)."""
    tag: str
    adr: int
    name: str
    first: str
    second: str
    section: "tuple[str, ...]"
    prefix: str
    outcome: str = CRASHES

    @property
    def out(self) -> Path:
        return TRIALS_DIR / f"{self.tag}.json"

    def schema_key(self, what: str) -> str:
        return ".".join(self.section + (self.prefix + what,))


def _from_spec(spec) -> Trial:
    """A registry row with an adaptive share (ADR 235), as this script reads it."""
    a = spec.adaptive
    return Trial(spec.tag, a.adr, spec.name, spec.first, spec.second, a.section, a.prefix, a.outcome)


# Every trial whose share follows its outcome, by the ADR that made it adaptive.
TRIALS = tuple(sorted((_from_spec(s) for s in TRIAL_SPECS if s.adaptive is not None),
                      key=lambda t: t.adr))
_BY_TAG = {t.tag: t for t in TRIALS}
START_CLIMB, AGREE_RESUPPLY = _BY_TAG["start_climb"], _BY_TAG["agree_resupply"]
MAP_WARNING, PULLOUT_FLOOR = _BY_TAG["map_warning"], _BY_TAG["pullout_floor"]

OUTCOME_TEXT = {CRASHES: "crashes per round (no kill card), lower is better",
                SCORE: "score per round (end-of-round screen), higher is better"}


def session_rows(stats: dict, trial: Trial = START_CLIMB, backfilled: "dict | None" = None):
    """One session's rounds (outcome click_to) that carry the trial's tag, or whose
    arm `backfilled` gives (ADR 236: {round key: arm}, for rounds with no tag).
    CRASHES: (first rounds, first crashes, second rounds, second crashes).
    SCORE: (first scores, second scores), a list each; a round with no score read
    is left out."""
    if trial.outcome == SCORE:
        scores = {trial.first: [], trial.second: []}
        for arm, mission in _tagged_rounds(stats, trial, backfilled):
            score = (mission.get("performance") or {}).get("score")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                scores[arm].append(score)
        return scores[trial.first], scores[trial.second]
    counts = {trial.first: [0, 0], trial.second: [0, 0]}
    for arm, mission in _tagged_rounds(stats, trial, backfilled):
        counts[arm][0] += 1
        counts[arm][1] += int(mission.get("no_card_deaths") or 0)
    first, second = counts[trial.first], counts[trial.second]
    return first[0], first[1], second[0], second[1]


def _tagged_rounds(stats: dict, trial: Trial, backfilled: "dict | None" = None):
    for position, mission in enumerate(stats.get("missions") or []):
        arm = (mission.get("tags") or {}).get(trial.tag)
        if arm is None and backfilled:
            arm = backfilled.get(round_key(position, mission))
        if arm in (trial.first, trial.second) and mission.get("outcome") == "click_to":
            yield arm, mission


def _rounds(rows, trial: Trial) -> int:
    """The rounds a session's rows count, both arms."""
    if trial.outcome == SCORE:
        return len(rows[0]) + len(rows[1])
    return int(rows[0] + rows[2])


def read_sessions(dirs=STATS_DIRS, trial: Trial = START_CLIMB,
                  backfill: "dict | None" = None) -> "list[tuple[str, tuple]]":
    """Each session with rounds in the trial, oldest first, by stats file name;
    a name in both directories counts once. `backfill` maps a stats file name to
    its rounds' recovered arms (ADR 236)."""
    seen = {}
    for d in dirs:
        for path in sorted(Path(d).glob("run_*_stats.json")):
            if path.name in seen:
                continue
            try:
                rows = session_rows(json.loads(path.read_text(encoding="utf-8")), trial,
                                    (backfill or {}).get(path.name))
            except (OSError, ValueError):
                continue
            if _rounds(rows, trial):
                seen[path.name] = rows
    return sorted(seen.items())


def decide(sessions, previous: "dict | None", fixed_share: float, floor: float,
           max_step: float, step_rounds: float, draws: int = DRAWS,
           trial: Trial = START_CLIMB) -> dict:
    """The file's content. The share may move max_step for every step_rounds
    rounds in sessions newer than the newest one the previous file counted, in
    proportion and at most one step; with no previous file, one whole step from
    the fixed share. Sessions are compared by name, which starts with the time:
    a stats file is written when its session ends, and old files may be pruned."""
    data = [rows for _name, rows in sessions]
    if trial.outcome == SCORE:
        p = p_first_higher(data, draws=draws)
    else:
        p = p_first_better(data, lower_is_better=True, draws=draws)
    newest = sessions[-1][0] if sessions else None
    last, new_rounds = fixed_share, None
    if previous is not None:
        try:
            last = float(previous["share"])
        except (KeyError, TypeError, ValueError):
            previous = None
    if previous is not None:
        counted = previous.get("last_session")
        counted = counted if isinstance(counted, str) else ""
        new_rounds = sum(_rounds(rows, trial) for name, rows in sessions if name > counted)
    fraction = 1.0 if new_rounds is None else min(1.0, new_rounds / step_rounds)
    share = next_share(p, last, floor, max_step * fraction)
    content = {
        "trial": trial.tag, "adr": trial.adr, "first": trial.first, "second": trial.second,
        "outcome": OUTCOME_TEXT[trial.outcome],
        "share": share, "last_share": last, "p_first_better": round(p, 3),
        "compared": "within sessions (ADR 216)",
    }
    content.update(_totals(data, trial))
    content.update({
        "floor": floor, "max_step": max_step, "step_rounds": step_rounds,
        "new_rounds": new_rounds, "draws": draws,
        "sessions": len(sessions), "last_session": newest,
        "written": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })
    return content


def _totals(data, trial: Trial) -> dict:
    """The within-session comparison and each arm's totals, for the file."""
    first, second = trial.first, trial.second
    if trial.outcome == SCORE:
        difference = mean_difference_within(data)
        firsts = [v for rows in data for v in rows[0]]
        seconds = [v for rows in data for v in rows[1]]
        return {
            "mean_difference_within": None if difference is None else round(difference, 1),
            "rounds": {first: len(firsts), second: len(seconds)},
            "mean_score": {first: round(sum(firsts) / len(firsts), 1) if firsts else None,
                           second: round(sum(seconds) / len(seconds), 1) if seconds else None},
        }
    ratio = rate_ratio_within(data)
    totals = [sum(rows[i] for rows in data) for i in range(4)]
    return {
        "rate_ratio_within": None if ratio is None else round(ratio, 3),
        "rounds": {first: totals[0], second: totals[2]},
        "crashes": {first: totals[1], second: totals[3]},
    }


def summary_line(data: dict, trial: Trial) -> str:
    """The one line a run prints for a trial it wrote (or would write)."""
    first, second = trial.first, trial.second
    new = "all" if data["new_rounds"] is None else data["new_rounds"]
    head = (f"trial-shares: {trial.name} share {data['last_share']:.3f} -> {data['share']:.3f} "
            f"on {new} new rounds; ")
    if trial.outcome == SCORE:
        diff = data["mean_difference_within"]
        mean = data["mean_score"]
        return head + (
            f"P({first} scores more) {data['p_first_better']:.3f} over {data['sessions']} sessions, "
            f"{first} less {second} {'n/a' if diff is None else f'{diff:+.1f}'} a round within sessions; "
            f"{first} {data['rounds'][first]} rounds (mean {mean[first]}), "
            f"{second} {data['rounds'][second]} (mean {mean[second]}) (ADR {trial.adr})")
    ratio = data["rate_ratio_within"]
    return head + (
        f"P({first} crashes less) {data['p_first_better']:.3f} over {data['sessions']} sessions, "
        f"{first} to {second} crash rate {'n/a' if ratio is None else f'{ratio:.3f}'} within sessions; "
        f"{first} {data['crashes'][first]} crashes in {data['rounds'][first]} rounds, "
        f"{second} {data['crashes'][second]} in {data['rounds'][second]} (ADR {trial.adr})")


def load_backfill(trial: Trial) -> "tuple[dict, dict | None]":
    """ADR 236: the trial's recovered arms ({stats file name: {round key: arm}}) and
    the file's summary, from BACKFILL_DIR/<tag>.json; ({}, None) with no file."""
    path = BACKFILL_DIR / f"{trial.tag}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rounds = data["rounds"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}, None
    return rounds, {"file": path.name, "rounds_listed": data.get("rounds_listed"),
                    "written": data.get("written")}


def live_config(path=CONFIG) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    overlay = read_overlay(path)
    return merge(cfg, overlay) if overlay else cfg


def trial_config(cfg: dict, trial: Trial) -> dict:
    """The trial's settings, each from the config or else its schema default."""
    section = cfg
    for part in trial.section:
        section = (section or {}).get(part) or {}
    return {what: section.get(trial.prefix + what, schema_default(trial.schema_key(what)))
            for what in SETTINGS}


def run_trial(trial: Trial, cfg: dict, dry_run: bool, dirs=STATS_DIRS) -> None:
    """Write one trial's file, or say why not; one line either way."""
    tc = trial_config(cfg, trial)
    fixed_share = float(tc["share"])
    if tc["allocation"] != "thompson" or fixed_share <= 0.0:
        print(f"trial-shares: {trial.name} allocation {tc['allocation']}, share {fixed_share:.2f}: "
              f"nothing written (ADR {trial.adr})")
        return
    previous = None
    if trial.out.exists():
        try:
            previous = json.loads(trial.out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
    backfill, backfill_note = load_backfill(trial)
    data = decide(read_sessions(dirs, trial, backfill), previous, fixed_share, float(tc["floor"]),
                  float(tc["max_step"]), float(tc["step_rounds"]), trial=trial)
    line = summary_line(data, trial)
    if backfill_note is not None:
        data["backfill"] = backfill_note
        line += f"; untagged rounds from {backfill_note['file']} ({backfill_note['rounds_listed']} listed)"
    if dry_run:
        print(line + " [dry run]")
        return
    trial.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = trial.out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(trial.out)
    print(line)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print, do not write")
    args = ap.parse_args(argv)
    cfg = live_config()
    for trial in TRIALS:
        try:
            run_trial(trial, cfg, args.dry_run)
        except Exception as exc:      # one trial's failure leaves the others' files
            print(f"trial-shares: {trial.name} failed ({exc}); its file is unchanged (ADR {trial.adr})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
