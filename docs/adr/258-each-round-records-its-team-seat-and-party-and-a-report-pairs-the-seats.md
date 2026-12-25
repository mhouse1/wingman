# ADR 258 — Each Round Records Its Team, Seat and Party, and a Report Pairs the Two Seats

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

From [Action Item 008](../action-item/008-analysis-performance.md): a repeatable report on a team's
session, for any team ([ADR 256](256-each-teams-leader-invites-its-member-from-each-solo-lobby.md)),
with no code edits between sessions. The operator had it flown with `make alpha`, not the
`make bravo` the action item names.

## Decision

- **D1. A round's party is the button it started from.** A party's lobby shows READY where a solo
  one shows PLAY ([Anomaly 031](../anomaly/031-team-alphas-first-launch-read-no-names-and-its-member-never-stopped-waiting.md)).
  Each round takes a `party` tag at its start: `yes` after READY, `no` after PLAY, `unknown` when
  no click of wingman's started it. The leader's `joined` line is not used: a party that outlives
  a restart never logs it (2026-12-23 20:56). Every live session records it, team or not.
- **D2. The seat goes on the session and on each round.** `tags.team` and `tags.seat` stand at the
  top of the stats file, so a session that flew nothing still names its seat, and in each round's
  tags beside `party`. They come from `teams.roster` as the session started.
- **D3. Each round counts its deaths by cause.** `died_armed` holds
  [ADR 143](143-classify-died-armed-deaths-enemy-fire-vs-terrain.md)'s four causes for the
  round. Until now only the session's totals did, which mix paired and unpaired rounds.
- **D4. Two rounds are one when they start together.** `team_rounds.pair_rounds` matches a leader's
  round to a member's of the same team, one to one, the closest starts first, within
  `teams.pair_within_s` (60 s). A round started from PLAY never pairs. Rounds are paired, not
  sessions: ADR 202 ends each seat's session after its own rounds.
- **D5. Rounds flown before this are tagged off their logs, in a side file.** `make team-backfill`
  writes `test_screenshots/trials/backfill/team_rounds.json`, as
  [ADR 236](236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md) did for a trial's arms.
  A peer's stats file is not edited, because the next `make fleet-pull` would put it back. A
  round's own tags win over the side file.
- **D6. Postgres keeps the tags, and a `pair` column.** `pair` is the leader's
  `run_id:mission_index` on both seats' rows. Two Fleet panels read it: the score by seat, and the
  rounds flown together.
- **D7. `make team-report` is the report.** It runs on VEDA, pulls the peers' finished sessions, and
  reports on the latest team session with a round, on a team's with `TEAM=`, or on the one that
  holds `RUN=<run id>`. A team session is a chain of the seats' sessions no more than
  `teams.session_gap_s` (900 s) apart. Every round of it is paired or listed with the reason it is
  not. It goes to the terminal and to `docs/performance/current/team-report.md`, untracked.
- **D8. One rule for intervals, shared with `make fleet-compare`.** `wingman/session_compare.py`
  resamples whole sessions
  ([ADR 252](252-each-host-reports-its-own-session-figures-and-veda-compares-them.md) D5). With k
  sessions, a resample is all one session with chance 1 in k to the power k. For three sessions or
  fewer that is more than the interval's 2.5% tail, so the interval is only the range of the
  session means. The report marks it, and gives no verdict from it other than "no change shown".
  ADR 252's report is not built yet; it is to use this module.

## Consequences

- **Wingman flies as before.** The change records; no control path reads the new tags.
- **A session's figures appear once it ends and is pulled.** Until then the partner's rounds are
  listed as "no finished session covers it".
- **A seat that crashes leaves no stats file**, so its rounds are missing and its partner's are
  listed. The dashboard still rebuilds such a session from its log, without a pair.
- **"Solo" now means solo.** 17 of the 55 rounds counted by hand as the member's solo rounds in the
  SU-33 were flown in someone else's party. Its baseline is 192 over 38 rounds, not 194 over 55.
- **`party` does not say whose party.** A third player in the team's party is not recorded.
- **`config_hash` changes** with the two new `teams` keys. Both hosts take them in the same deploy.

## Validation

The baseline and each live session's figures are in
[Performance 017](../performance/017-team-sessions-paired-round-by-round.md).

- **V1.** The report gives the action item's hand-counted table for bravo's 14 rounds.
- **V2.** Running the ingest twice adds no rows.
- **V3.** A live team session's stats files carry D1 to D3 on both seats, with no backfill.
- **V4.** Every round of that session is paired or listed with its reason, and three rounds match
  both seats' logs by hand.
- **V5.** A second live team session is reported with no code change in between.

| Check | Result |
|-------|--------|
| V1 | Met, 2026-12-23: 772 / 4.00 / 4.29 / 2.57 (SD 354) and 186 / 0.64 / 4.71 / 1.57 (SD 200), 14 pairs. Pinned in `tests/test_team_rounds.py`. |
| V2 | Met, 2026-12-23: 0 new rows on the second run; 21 pairs. |
| V3 | Open |
| V4 | Open |
| V5 | Open |

## Alternatives

- **Record the party from the `joined` line.** Rejected: it is missing whenever a party outlives a
  restart.
- **Pair by session.** Rejected: on 2026-12-23 the leader's sessions held 7 and 7 rounds, the
  member's 8 and 6.
- **Resample single rounds.** Rejected: rounds of one session share a jet, a lobby and an hour, so
  the interval comes out too narrow
  ([ADR 216](216-the-start-climb-trial-compares-its-arms-within-each-session.md)).
