# ADR 255 — Each Host's Moving-Average Score Is Adjusted for the Jet It Flew

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Accepted | 2026-12-23 | 1.10.0        |

Operator, 2026-12-23: "we need a way to see the performance of wingman on the veda dashboard, a
show of the moving average score on veda vs impulse would be a good way to do this, but keep in
mind different jets will be flying at any time so we should agreggate the score data to be jet
agnostic".

## Decision

- **D1. A round is scored against its airframe.** The airframe is the account and the jet, the jet
  by its one name in the `jet_names` view. Accounts differ in their jets' levels as well as their
  types ([ADR 252](252-each-host-reports-its-own-session-figures-and-veda-compares-them.md) D5):
  on VEDA an SU-33 averages 319 a round on mobius0 and 729 on mobius2.
- **D2. VEDA's rounds set each airframe's expected score.** An airframe VEDA has flown little is
  pulled toward its jet:
  - an airframe VEDA flew n times with a mean of m expects
    (n × m + 16 × its jet's expectation) / (n + 16);
  - a jet VEDA flew n times, on any account, with a mean of m expects
    (n × m + 5 × VEDA's mean) / (n + 5);
  - so an airframe VEDA never flew takes its jet's expectation, and a jet VEDA never flew takes
    VEDA's mean;
  - the weights, 16 and 5 rounds, are the measured ratios of the spread of rounds within an
    airframe to the spread of airframes within a jet and of jets (Evidence).
- **D3. The jet-adjusted score is in points.** It is the round's score × VEDA's mean ÷ its
  airframe's expected score: what the round would have scored in an airframe of VEDA's average.
  - It is a ratio, not a difference, because an airframe's spread grows with its mean
    (Evidence).
  - Over all its rounds, VEDA's adjusted mean stays within 1% of its raw mean (465 against 468).
- **D4. Only VEDA sets the expectation.** If Impulse's rounds set it too, an airframe that only
  Impulse flies would be measured against Impulse's own rounds, and its gap would read as zero.
  Impulse has flown mobius2's MiG-21 67 times; VEDA never has.
- **D5. Wingman's own read rounds with a jet.** Rounds with a manual takeover or an unread score
  are left out, as they are from Score per round's moving average. Rounds whose jet was not read
  are left out too, because they have no airframe: 543 of VEDA's 9,163 read rounds and 13 of
  Impulse's 666.
  - The takeovers matter most to VEDA. Its 751 read rounds with a jet and a takeover average
    1,042, against 468 for its own. With them, its line on 2026-12-23 would have read 579, not
    542. Impulse has 3.
  - Backspace standby is not a takeover, but in December none of VEDA's 13 standby entries fell
    inside a round.
- **D6. One panel, at the top of the dashboard.** "Fleet: jet-adjusted score, moving average by
  host" sits under the totals, at full width.
  - One line per host: the mean adjusted score of that host's last `$fleet_window` rounds. The
    box offers 50, 100 and 200, and starts at 100.
  - Every point is the mean of a full window. It is taken over all of a host's rounds before the
    time range cuts them, and a host's first rounds, before it has a full window, are not drawn.
  - The line holds each value until the host's next round, so it is flat while the host flies
    none. Impulse often flies nothing for days, and a line sloped across such a gap would draw
    values no window ever had.
  - The legend shows each line's last value.
  - Like the other Fleet panels it shows every host, whatever the host box says. It follows the
    tag filter.
- **D7. A view computes it.** `jet_adjusted_rounds` in `grafana/schema.sql` is replaced on every
  load, as `jet_names` is. Nothing is stored, so each airframe's expectation follows VEDA's rounds
  as they come in.

## Consequences

- The jet mix leaves the chart. VEDA's weekly raw mean ran from 363 to 568 between late October
  and December, mostly because of the jets it drew. Against each round's airframe mean it stayed
  between 0.94 and 1.05 (Evidence).
- The gap between hosts reads in points. From 2026-12-01, Impulse scored 208 a round
  jet-adjusted, against VEDA's 475.
- The panel shows a trend, not a verdict. Whether one host flies better is ADR 252 D5's test,
  within account and jet in the same hours.
- A round in a weak airframe counts for up to about 3 times its points: the lowest expectation is
  143, against VEDA's mean of 468. The highest adjusted round so far is 2,688. In a window of 100
  it lifts the line by about 22.
- Rounds whose score went unread drop out. A host that loses its poor rounds' scores more often
  reads high: Impulse did from 2026-12-23 07:43
  ([Anomaly 030](../anomaly/030-impulse-lost-round-scores-once-each-ocr-reader-had-two-threads.md)).
- An airframe whose level rises scores more against an expectation set mostly by its earlier
  rounds. Until VEDA's later rounds raise that expectation, the rise reads as wingman flying
  better.
- Every panel below moves down by the new panel's height. The order the operator set under Score
  per round is unchanged.

## Evidence

Measured on 2026-12-23 at 14:25 in the dashboard's Postgres, over wingman's own read rounds with a
jet read.

VEDA's mean score by week, raw and as a ratio to its rounds' airframe means (each airframe's mean
over all of VEDA's rounds in it):

| Week of | Rounds | Raw mean | Against the airframe |
|---|---:|---:|---:|
| 2026-10-26 | 254 | 430 | 1.03 |
| 2026-11-02 | 956 | 420 | 1.01 |
| 2026-11-09 | 1,163 | 425 | 0.99 |
| 2026-11-16 | 1,107 | 451 | 1.01 |
| 2026-11-23 | 1,286 | 363 | 0.94 |
| 2026-11-30 | 1,173 | 568 | 1.01 |
| 2026-12-07 | 1,106 | 491 | 0.96 |
| 2026-12-14 | 1,156 | 566 | 1.05 |
| 2026-12-21 (to date) | 419 | 479 | 1.01 |

Spread of VEDA's scores, over airframes with 10 rounds or more, with each mean's sampling noise
taken out:

| Spread | Standard deviation | Weight, 304² ÷ SD² |
|---|---:|---:|
| A round around its airframe's mean | 304 | |
| An account's airframe around its jet's mean (84 airframes) | 77 | 16 |
| A jet around VEDA's mean (38 jets with 30 rounds or more) | 141 | 5 |

Across the airframes with 30 rounds or more, the standard deviation follows the mean: the
correlation is 0.92, and the deviation averages 0.68 of the mean.

The method of D2 and D3, by host:

| Host | Rounds | Raw mean | Jet-adjusted mean |
|---|---:|---:|---:|
| VEDA, all | 8,620 | 468 | 465 |
| Impulse, all | 653 | 241 | 230 |
| VEDA, from 2026-12-01 | 3,706 | 539 | 475 |
| Impulse, from 2026-12-01 | 452 | 230 | 208 |

## Implementation

- `grafana/schema.sql`: the `jet_adjusted_rounds` view.
- `grafana/dashboards/score-per-round.json`: the panel and the `fleet_window` box. Each host's
  line connects across the other host's rounds, which leave it a gap at every timestamp it does
  not share.
- `tests/test_fleet_ingest.py`: the view's weights and its VEDA-only expectation; the panel's
  window, per host and taken before the time filter; the box.
- [Design 018](../hldd/018-score-per-round-in-grafana-hldd.md): a line pointing here.

## Validation

- **V1.** On the live database, VEDA's mean adjusted score over all its rounds is within 1% of its
  raw mean (D3).
- **V2.** The view's means by host match the method's, computed the same day (the Evidence table
  on 2026-12-23).
- **V3.** The live dashboard draws one unbroken line per host. Each legend value matches the
  view's mean of that host's last `$fleet_window` rounds.
- **V4.** `make lint` and `make test` pass.

Recorded 2026-12-23:

- V1: at 14:30 VEDA's adjusted mean over its 8,620 rounds was 465, against a raw 468 (−0.71%).
- V2: before Impulse's 13:23 session came in, the view gave the Evidence table's figures exactly.
- V3: in headless Chromium over the last 30 days, the panel drew one stepped line per host.
  - The legend read impulse 214 and veda 542, the view's means of each host's last 100 rounds
    (214.1 and 542.0).
  - Grafana's query API returned one frame of time, impulse and veda.
  - After Impulse's 13:23 session came in (659 rounds), the legend read 224 and the view 224.2.
- V4: `make lint` clean, and `make test` passed 6,235 with 2 skipped (14:29 to 14:47). The two
  dashboard test files passed again after the line became steps.
