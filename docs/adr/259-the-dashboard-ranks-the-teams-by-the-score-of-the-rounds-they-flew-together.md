# ADR 259 — The Dashboard Ranks the Teams by the Score of the Rounds They Flew Together

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-24 | 1.10.0          |

Operator, 2026-12-24: "implement performance tracking such that the grafana dashboard shows
performance of the teams alpha, bravo, charlie the idea is to identify which team performs better".

## Decision

- **D1. A team is ranked by its team score.** That is both seats' scores added up, a round, over
  the rounds the two seats flew together
  ([ADR 258](258-each-round-records-its-team-seat-and-party-and-a-report-pairs-the-seats.md) D4).
  A round counts when both scores were read and neither seat was taken over. The rest are counted
  as left out.
- **D2. The verdict resamples whole sessions.** Each team is compared with the one that has the
  highest mean, through `wingman/session_compare.py` (ADR 258 D8). It says "lower" only from four
  of the leader's sessions a team, and "best" only when every other team is lower.
- **D3. A jet-adjusted score stands beside it, and says when it cannot be given.** The team score
  includes the jets a team flew. The adjusted one is
  [ADR 255](255-each-hosts-moving-average-score-is-adjusted-for-the-jet-it-flew.md)'s, with two
  differences:
  - Rounds a team flew together set no expectation. A jet flown only in a team would otherwise be
    measured against that team's own rounds, and the team's lead would vanish (Evidence).
  - It is empty unless VEDA has flown both seats' jets for 5 rounds or more outside a team. Below
    ADR 255's weight of 5, VEDA's mean counts for more than the jet's own rounds.
- **D4. The ingest works the standings out.** `scripts/round-scores.py` reads the `team_rounds` view
  after each load and replaces the `team_standings` table. SQL does not repeat the resampling, so
  the rule stays in one place. Every team in `teams.roster` is listed, flown or not.
- **D5. Two panels, under the hosts' moving average.**
  - "Fleet: which team performs better" is the table: verdict, team score, interval, each seat,
    K/D/A, rounds, sessions, the jet-adjusted figures and the jets.
  - "Fleet: team score by round flown together, moving average" draws a line per team over its last
    `window` rounds. Its axis counts each team's own rounds, because the teams take turns on the
    same two machines and their hours never overlap.

## Consequences

- **The table covers every round on record.** The time range and the tags box change the chart and
  not the table.
- **The teams never fly at the same time.** A change to wingman between two teams' sessions reads as
  a difference between the teams. Flying them in turn, a session each, spreads it over all of them.
- **The machines do not favour a team.** Every team has its leader on VEDA and its member on Impulse.
- **Alpha and charlie share a member account,** acct3. Their gap is the leader's and the jets'.
- **The figures are as fresh as the last load:** after each session on VEDA, and after each fleet
  pull for the member's.
- The panels below move down by the two new panels' height. Their order is unchanged.
- Wingman flies as before. No file under `wingman/` changes.

## Evidence

The dashboard's Postgres, 2026-12-24 at 01:24, over the rounds that count:

| Team | Rounds in sessions | Team score | Interval | Jet-adjusted | Verdict |
|------|--------------------|-----------:|----------|-------------:|---------|
| Bravo | 14 in 2 | 958 | 764 to 1152, a range of 2 | none | Leads, not shown to be best |
| Charlie | 10 in 2 | 849 | 500 to 936, a range of 2 | 872 | No difference from bravo shown |
| Alpha | 13 in 4 | 408 | 272 to 578 | 622 | Too few sessions to say |

Why D3 leaves team rounds out of the expectation, measured before charlie's rounds were in:

| Jet adjustment | Alpha | Bravo |
|----------------|------:|------:|
| None | 408 | 958 |
| ADR 255's, team rounds included | 622 | 618 |
| ADR 255's, team rounds left out | 622 | 894, but the YF-23 has no baseline |

Bravo's leader flies the YF-23, which VEDA has flown 14 times, all of them in bravo. With those
rounds included the two teams look level.

## Validation

- **V1.** The table's means match the `team_rounds` view's, and ADR 258 V1's hand count for bravo.
- **V2.** Both panels draw on the live dashboard with no query error.
- **V3.** A finished session reaches the table with no hand-run ingest.
- **V4.** `make lint` and `make test` pass.
- **V5.** A verdict of "best" or "lower" appears once each team has four sessions, or the table still
  says no difference is shown.

| Check | Result |
|-------|--------|
| V1 | Met, 2026-12-24: 958, 849 and 408 in both; bravo's seats 772 and 186, as counted by hand. |
| V2 | Met, 2026-12-24, in headless Chromium over the last 30 days. |
| V3 | Met, 2026-12-24: charlie's leader session closed at 01:22:33, the run recipe pulled the member's file at 01:22:34, and the table held both sessions' 10 rounds at 01:23:16. |
| V4 | 2026-12-24: `make lint` clean. `make test` passed 6,498 with 2 skipped and 1 failed: `test_the_timed_release_logs_its_own_reason` in `tests/test_hold_model.py`, which read the log before the release was logged, with the machine's load at 45. That file is unchanged here and passed 5 of 5 runs on its own. |
| V5 | Open |

## Alternatives

- **Rank by the jet-adjusted score.** Rejected for now: bravo has none until the YF-23 flies outside
  a team, and the operator chooses between teams with the jets they fly.
- **Work the interval out in SQL.** Rejected: a second version of the rule in `session_compare.py`.
- **Draw the chart over time.** Rejected: each team's rounds fall in a few hours, which a 30-day
  range squeezes into a sliver.
