# ADR 252 — Each Host Reports Its Own Session Figures, and VEDA Compares Them

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

## Decision

To compare how wingman runs on VEDA and on Impulse
([Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md) Phase 2), each host measures its own
sessions and writes the figures into its run file. VEDA compares the hosts from those run files.
It does not parse a peer's logs to compare them.

- **D1. The run file is the report.** At session end wingman writes a summary of each machine
  figure that today exists only as log lines, next to `tick` and `reaction`:
  - `terrain_ms`: the terrain service's time per query (`TERRAIN: … ms=`).
  - `pathview`: readings, repeated and dropped pictures, cost p50, p95 and max
    (`PATHVIEW SUMMARY`).
  - `pursuit`: chases, scans a second p50 and p95, and the share of time locked
    (`PURSUIT SUMMARY`).
  - `resource`: load per hardware thread p50 and max, CPU clock p50 and min, CPU temperature max,
    peak RSS, and swap max (`RESOURCE`).

  Each summary has the shape of `tick` (`n`, `p50`, `p95`, `p99`, `max`) where those apply.
  `PerformanceTracker` records each value where its line is logged, and the log lines stay.
- **D2. The machine card records what shapes the load.**
  - `ocr_workers`: the OCR pool size, a fixed 13 in `wingman/analyzer.py`.
  - `torch_threads`: `torch.get_num_threads()`.
  - `code`: the git tree hash of `wingman/` in the session's snapshot.
- **D3. Parity compares code, not the whole tree.** Two sessions form a pair when their `code`,
  `config_hash`, `trial_shares_hash` and `terrain_maps` match. An edit to a document or a test no
  longer breaks parity. On 2026-12-23 an edit to ADR 248's file changed VEDA's tree between a push
  and the check that followed it.
- **D4. Logs are evidence, kept under a budget.** VEDA keeps pulling each peer's logs, so a peer's
  sessions can be investigated while the peer is off or running Windows.
  - VEDA keeps them under the same budget as its own logs: `capture_budget.rotated_logs`, 200 files
    or 2 GB per host. Today VEDA's copy has no cap (1.8 GB after one backfill).
  - The budget deletes the oldest log first, but never one still in the peer's outbox
    (`fleet.outbox_days`), because the next pull would fetch it again. The copy may run over the
    budget until those logs leave the outbox.
- **D5. The outcome comparison is Design 023 Phase 2's, compared within account and jet.**
  - It keeps Phase 2's rules: the same hours, accounts swapped between hosts, whole sessions
    resampled
    ([ADR 216](../adr/216-the-start-climb-trial-compares-its-arms-within-each-session.md)), and
    mismatched pairs left out.
  - It compares within each account and jet, not within each jet alone. The accounts differ in
    their jets' levels as well as their types.
  - One host flies better when the session-resampled 95% interval of the weighted difference in
    score per round excludes zero.
  - Neither does, to within 10%, when the whole interval lies inside ±10% of the mean after at
    least 400 rounds a host
    ([Design 018](../hldd/018-score-per-round-in-grafana-hldd.md)).
- **D6. One report, on VEDA.** `make fleet-compare` runs only on VEDA
  ([ADR 100](../adr/100-repository-growth-and-generated-artifacts.md) D8).
  - It applies D3 to D5, prints the machine table and the outcome comparison, and writes both to
    `docs/performance/current/fleet-compare.md`, which is untracked.
  - Once a verdict is reached, it goes in a numbered `docs/performance/` document.
  - The dashboard's Fleet panels gain the D1 figures.
- **D7. The schedule.** Each account flies on one host one day and on the other host the next, and
  each host flies one account at a time. The run file names the account and the card names the
  host, so the analysis still holds on a day when the schedule is not kept.

Why VEDA does not parse Impulse's logs to compare the hosts:

- **Size.** A session's run and stats files are tiny beside its log. VEDA's acct3 session of
  2026-12-23 (29 rounds) wrote a 3.2 KB run file, a 59 KB stats file and a 50 MB log. Impulse's
  logs average 9 MB.
- **One computation.** Both hosts fly the same code (Design 023 Phase 1b), so the same summary
  code runs on each. A parser on VEDA would have to read each peer's log format as of that peer's
  code, and the format changes with the code.
- **Logs get deleted.** A host keeps only 200 rotated logs. Impulse's sessions from 2026-08-23 to
  08-26 no longer have one.

## Consequences

- **The run file grows by under 1 KB** (inferred). `session_cards` gains a `figures` column for
  the D1 blocks, and the ingest fills it for every host.
- **Only sessions with the D1 blocks enter the comparison.**
  - Impulse's sessions before 2026-12-23 06:21 flew other code, so they stay out of the verdict.
    They stay on the dashboard.
  - The comparison starts once D1 and D2 run on both hosts. The deploy carries them to Impulse at
    its next session start.
- **The machine comparison measures the configuration as well as the machine** until the thread
  counts are sized to each host (see the first look below).
  [ADR 253](253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md) sizes them, and
  D2 records the counts so the comparison can tell the two apart.
- **Comparison results carry timings and nothing about hardware.** This repository is public, and
  Design 023 keeps the hosts' hardware, addresses and paths out of it.

## First look (2026-12-23)

These figures come from the logs of one session per host, before D1 exists:

- **VEDA:** acct3, 01:45 to 05:36, 29 rounds. A full `make test` ran during its last 5 minutes.
- **Impulse:** acct2, its first 2 rounds on the fleet tree, from 06:21.

| Figure | VEDA | Impulse |
|---|---|---|
| Terrain query, p50 and p90 | 21 and 64 ms | 304 and 594 ms |
| Path view cost, median of the summaries' medians | 73 ms | 625 ms |
| Pursuit scans a second, median | 2.38 | 1.29 |
| Repeated pictures | 21% | 13% |
| Load per hardware thread, median (max) | 1.36 (2.77) | 3.44 (5.05) |
| Tick p95 (run file) | 1.73 s | at session end |

Excerpts (log, then run file):

```
VEDA     [DEBUG] TERRAIN: map=COUNTDOWN fix=none(weak-match) arm=map act=- ms=81
VEDA     [INFO] PATHVIEW SUMMARY: readings=419 ok=410 warming=9 repeats=111 dropped=0 no_health=0 cost_median=70ms cost_max=179ms
VEDA     run_20261223_014512_acct3.json  tick p95_s 1.7307, reaction p50 0.6593
Impulse  RESOURCE load per hardware thread 3.44 (median of 4 samples); wingman 857% CPU in 202 threads
```

- **Impulse runs several times slower on the steering figures**, and its load per hardware thread
  is about 2.5 times VEDA's. Impulse ran on mains power at 58 °C, so it was neither on battery nor
  thermally throttled.
- **The thread counts do not adapt to the machine.** The analyzer starts 13 OCR workers on any
  machine, each with its own EasyOCR reader, and torch gives each reader its default number of
  threads. Those counts were set on VEDA. This is the trap
  [ADR 249](../adr/249-the-terrain-service-runs-wherever-its-map-data-is.md) names for the terrain
  data: the comparison measures the configuration instead of the machine.
- **Fewer repeated pictures on Impulse are not a better result** (inferred). Its readings are
  slower, so a new picture arrives between them.

### The outcome, a first look (2026-12-23, not D5's test)

Asked by the operator when
[ADR 255](255-each-hosts-moving-average-score-is-adjusted-for-the-jet-it-flew.md)'s panel showed
VEDA far ahead. The figures are measured over wingman's own read rounds with a jet. They are
means, without D5's session resampling.

| Figure | VEDA | Impulse |
|---|---:|---:|
| Jet-adjusted score, the 102 hours both flew, airframes both flew | 486 (198 rounds) | 222 (408) |
| Jet-adjusted score, 2026-12-23, the same tree | 550 (75) | 270 (62) |
| Kills a round, shared hours | 2.54 | 1.23 |
| Deaths a round, shared hours | 3.65 | 3.68 |
| Missile warning detect p50 (Performance 016) | 0.29 s | 1.94 s |
| Tick p95, median of the day's sessions | 1.50 s | 3.99 s |
| The game's own median frame rate, and bad frames (`GAME STATS`) | 51 fps, 2% | 33 fps, 20% |

- **The gap is kills.** Impulse dies as often as VEDA and kills half as often. The gap is not the
  jets, the hours or the code.
- **Why (inferred):** a kill needs a fresh picture. The chase aims at where the target was in the
  last picture read, about 2 s old on Impulse against 0.3 s on VEDA. Flares go out within about
  0.01 s of a detection on both hosts
  ([ADR 254](254-flares-go-out-when-the-warning-is-read-not-when-the-main-loop-comes-round.md)).
- **Not separated:** Impulse's slow reading and its slow game share one busy CPU. A trial on VEDA
  that slows the reading to Impulse's in half the rounds would separate them, at a cost in VEDA's
  score.

### Where the kills are lost (2026-12-23, evening)

[Performance 018](../performance/018-why-impulse-kills-half-as-often-as-veda.md) has the evidence:

- The lost kills are missiles never launched: 13.9 a round on VEDA against 5.4 on Impulse, in the
  same jets and for the same time in a chase. Kills per missile are equal.
- The game's frame rate is not the main cause, which answers most of "Not separated" above. VEDA at
  33 fps or less keeps 0.91 of its kills.
- Impulse's chase cycle takes 745 ms against 196 ms, p50, and every stage of it is slower.

## Alternatives

- **Parse each peer's logs on VEDA.** The ingest already reads `RESOURCE` samples this way, and
  that stays for the resource panels. It is rejected as the comparison's data path, for the reasons
  under the Decision.
- **Pull only run files and stop pulling logs.** Rejected for now. A host's anomalies are
  investigated from its logs, and those are read on VEDA while the peer is off.
- **Freeze VEDA's code during a comparison.** Rejected, because VEDA's tree changes most days. The
  code hash (D3) and the measured pair yield cover it. If fewer than half the shared hours produce
  pairs, the next step is to start each peer's sessions soon after VEDA's push.

## Validation

- **V1.** One session on each host, both with the same `code`, carries the D1 blocks and the D2
  fields.
- **V2.** For one session per host, each D1 figure matches the same figure taken from that
  session's log, to rounding (the parser used for the first look).
- **V3.** After an edit to a document on VEDA, the parity panel still shows the same code.
- **V4.** VEDA's copy of a peer's logs stays within the budget, and a pull after a deletion fetches
  nothing that was deleted.
- **V5.** `make fleet-compare` reports 20 sessions a host with their machine figures, and the
  outcome interval so far.
