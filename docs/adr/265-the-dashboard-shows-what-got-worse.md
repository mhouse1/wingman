# ADR 265 — The Dashboard Shows What Got Worse: Deaths, Crashes, Stalls and Arena Exits

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

Operator, 2026-12-25: "we need to also visualize and track regression such as how often it stalls,
flies out of areana, deaths, etc".

## Decision

- **D1. Each round carries four counts.** A round that never recorded one is empty, not zero.

  | Figure | What it counts |
  |--------|----------------|
  | Deaths | The game's own count, from the PERFORMANCE panel |
  | Crashes | Deaths the kill card named nobody for: mostly the ground, sometimes a missed card |
  | Stalls | Spells under 300 KPH on two readings or more ([ADR 264](264-a-sudden-fall-in-speed-waits-for-a-second-reading.md)) |
  | Arena exits | RETURN TO BATTLE, confirmed by reading it. New in the run file, as `arena_exits` |

- **D2. A regression is the last 3 days against the 14 before, on the same host.** The four counts,
  score and kills are compared. The days count back from the host's own newest round, so a host that
  has not flown lately is still judged. Rounds with a manual takeover are left out.
- **D3. The jet is taken out.** Each round is measured against what its jet did in the 14 days, with
  [ADR 255](255-each-hosts-moving-average-score-is-adjusted-for-the-jet-it-flew.md)'s weight of 5
  rounds toward the mean of every jet.
- **D4. "Worse" needs an interval that leaves out zero,** resampling whole sessions through
  `wingman/session_compare.py`, from four sessions a side. With under 5 events both seen and
  expected, the verdict is "too rare to say".
- **D5. The ingest works it out** on each load and replaces the `regressions` table, as
  [ADR 259](259-the-dashboard-ranks-the-teams-by-the-score-of-the-rounds-they-flew-together.md) does
  for the teams. Its last line names what got worse.
- **D6. Five panels, under the teams'.** A table shows both hosts, what got worse first. Four charts
  draw each count's mean a round by host, over the time range and by the Granularity box.

## Consequences

- **A verdict says that a figure moved, not why.** Machine, lobbies and parties change too. The
  change markers on the charts are the first place to look.
- **About 1 figure in 16 is flagged by chance** (Evidence), so with 12 figures expect a false one now
  and then. One that stays for days is worth a look.
- **A slow decline over weeks is not caught** by D2. The charts show it.
- **Compare stalls within a host only.** A spell needs two speed readings, so a host that reads the
  speed more often finds more. A change in the reading rate would pass for a regression.
- **The old `STALL PREVENTION` log lines are not charted.** About a third were misreads (ADR 264).
- Wingman flies as before: `wingman/` gains one count.

## Evidence

The dashboard's Postgres, 2026-12-25 at 10:52. Every figure not listed shows no change or is too rare.

| Host | Figure | Last 3 days | Before, same jets | Change, 95% interval | Verdict |
|------|--------|------------:|------------------:|----------------------|---------|
| Impulse | Deaths | 4.68 | 3.85 | +0.54 to +1.14 | Worse |
| Impulse | Stalls | 1.33 | none | none | Nothing to compare |
| VEDA | Deaths | 3.78 | 3.86 | -0.36 to +0.21 | No change shown |
| VEDA | Stalls | 1.32 | 1.55 | -0.49 to +0.05 | No change shown |

**Past rounds.** Crashes go back to 2026-11-04 in the run files. Stalls and arena exits were worked out
from the logs that remain: stalls for 1,332 rounds on VEDA and 219 on Impulse, exits for 1,356 and
2,736. Impulse's stalls start on 2026-12-23. Before that it read the speed about 8 times a minute,
against 16 from 2026-12-24 and 30 on VEDA. With those rounds in, its stalls looked twice as common as
before while the seconds spent slow had hardly moved. Rounds under 12 readings a minute are left out.

**False alarms.** With sessions shuffled between the two periods 300 times, the method called a change
6.3% of the time, against 5% in theory.

## Validation

- **V1.** The backfill gives the stalls a round
  [Performance 020](../performance/020-how-often-wingman-flies-too-slowly-to-fight.md) found by hand.
- **V2.** The panels draw on the live dashboard with no query error, for one host and for all.
- **V3.** A session flown with this code writes `arena_exits`, and it reaches the dashboard with no
  hand-run ingest.
- **V4.** `make lint` and `make test` pass.

| Check | Result |
|-------|--------|
| V1 | Met, 2026-12-25: 1.30 a round on VEDA, against 1.29. |
| V2 | Met, 2026-12-25, in headless Chromium over the last 30 days. "All" in the Host box failed on every panel until its value was quoted, a fault older than this ADR. |
| V3 | Open |
| V4 | 2026-12-25: `make lint` clean. The suite, run as its fast and slow halves, passed 6,807 with 2 skipped and 20 failed. Another change to `config.yaml`, its schema and `tick_handlers.py` landed in this tree during the run. Every file with a failure passed when rerun after it, 812 tests in all. A full run on a tree at rest is still owed. |
