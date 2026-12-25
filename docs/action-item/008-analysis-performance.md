# Action Item 008 — A Repeatable Performance Report for Team Sessions

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

## Goal

Build a report on how team bravo performs, prove its figures are right, and leave it as one
command that works after any team session, bravo or alpha, with no code edits.

`make bravo` supplies the data. It is not the analysis: it flies a live session, with the leader
(`main`) on VEDA and the member (`acct2`) on Impulse
([ADR 256](../adr/256-each-teams-leader-invites-its-member-from-each-solo-lobby.md)). No team
report exists yet.

The report answers three questions:

1. **How did the team do?** For each round flown together: both seats' score, kills, deaths,
   assists and jet, and the team's total.
2. **What held each seat back?** Tick time, OCR time, missile warning to flares, and how each
   seat died, beside its score.
3. **Is it changing?** This session against earlier team sessions, and each seat against the same
   account, jet and host flown solo.

## What is already known

Measured on 2026-12-23 from the run files of bravo's first two leader sessions, 20:10 and 20:56.
Use this as the first test case: the report must reproduce it.

| Seat | Rounds together | Score | Kills | Deaths | Assists | Score, standard deviation |
|------|-----------------|-------|-------|--------|---------|---------------------------|
| Leader, YF-23 | 14 | 772 | 4.00 | 4.29 | 2.57 | 354 |
| Member, SU-33 | 14 | 186 | 0.64 | 4.71 | 1.57 | 200 |

- **Pair rounds, not sessions.** The leader's two sessions held 7 and 7 rounds, the member's 8 and
  6. Paired by start time, all 14 match one to one: starts 1 to 5 s apart, ends within 7 s, and
  the leader's own rounds never start closer than 269 s.
- **Nothing records the team.** No run file, database column or dashboard panel says that a round
  was flown in a party, for which team, or in which seat.
- **The `joined` log line is not enough.** In the 20:56 session the party had outlived the
  restart, so the leader went straight to READY and never logged `joined`.
- **Seat, host, account and jet are tied together.** The leader's lead over the member cannot be
  put down to any one of them. The member's 186 is level with the 194 it averaged over 55 solo
  rounds in that jet on Impulse. The leader has no solo rounds in the YF-23 to compare with.
- **14 rounds is a small sample.** The leader's mean is known only to about ±200 points.

## Build on what exists

| Need | Already there |
|------|---------------|
| Rounds, deaths, jet, trial arms | `run_*_stats.json` in `docs/performance/current/`; the member's in `fleet/<host>/performance/` after `make fleet-pull` |
| Tick, OCR, reaction, machine card | `run_*.json`, same folders |
| History over time | Postgres and Grafana: `scripts/round-scores.py`, `grafana/schema.sql`, `make grafana-ingest` ([Design 018](../hldd/018-score-per-round-in-grafana-hldd.md)) |
| Fair comparison between jets | The `jet_adjusted_rounds` view ([ADR 255](../adr/255-each-hosts-moving-average-score-is-adjusted-for-the-jet-it-flew.md)) |
| Comparison between hosts | [ADR 252](../adr/252-each-host-reports-its-own-session-figures-and-veda-compares-them.md), drafted; its `make fleet-compare` is not built. Share its code and rules; do not write a second version of them |

## Steps

1. **Report on the 14 rounds first, without flying.** Write the smallest report that reproduces
   the table above from the files on disk.
2. **List the gaps.** For each question the report cannot answer, name the missing figure, where
   it would come from, and which question it serves. Rank them by how much they would change a
   conclusion. Start from the gaps above.
3. **Close the top gaps.** Prefer a field in the run file over parsing logs. Record the team, the
   seat and whether the round was flown in a party on each round, carry them into Postgres, and
   backfill the rounds already flown.
4. **Fly and check.** Run `make bravo` for at least one full session of 8 rounds, pull the
   member's files, and run the report. Check three rounds by hand against both seats' logs.
5. **Compare the reports, old and new, on the same rounds.** Say what the new one answers that the
   old one could not, and which figures changed and why. A better report is not a higher score:
   judge this work on the report.
6. **Repeat from step 2** until "Done when" holds. After three flights, stop and report what is
   still open.

## Rules

- Running `make bravo` is part of this task. It refuses to start while a session runs on either
  machine; leave that session alone and work from the files on disk. Stopping the leader does not
  stop the member, so press z in each game and confirm that both have exited.
- Give every mean its round count and a 95% interval that resamples whole sessions. When the
  interval includes no change, say "no change shown".
- Count what is missing: rounds with no partner, unread scores and rounds with a manual takeover.
  Show the counts, and never drop a round silently.
- Show each session's code and config hash, so that a change in wingman is not read as a trend.
- Take teams, accounts and hosts from `teams.roster` and the run files. Put no names, addresses or
  thresholds in the code; a new setting goes in `wingman/config_schema.py`.
- Change what wingman records, not how it flies. Write a flight improvement down as a finding.

## Done when

- One make target, run on VEDA, reports on the latest team session of either team, and on an
  earlier one when given its run id.
- It reproduces the table above, and its figures for the three hand-checked rounds match the logs.
- Every round of a new `make bravo` session is either paired or listed with the reason it is not.
- Team and seat are in the run file, Postgres and at least one dashboard panel, and running the
  ingest twice adds no rows.
- A second `make bravo` session is reported with no code change in between.
- Tests cover pairing across different session boundaries, a missing partner, an unread score, and
  a party that outlived a restart. `make test` passes.

## Hand over

- An ADR for what is recorded and how rounds are paired.
- A numbered `docs/performance/` document with the baseline: both seats' figures, their intervals,
  and what the data cannot yet show.
- The new target in `CLAUDE.md`'s Commands section, with when to run it.
- A short summary: what the report says about team bravo, what changed in wingman, and the gaps
  still open.
