# Performance 015 — The OCR Pool's Threads, Before and After ADR 253

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

The evidence behind
[ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md): how long
the OCR took on VEDA and on Impulse with torch's default threads, a benchmark of the
alternatives on VEDA, and the live figures after the change. Timings only: this repository is
public, and [Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md) keeps the hosts'
hardware out of it.

## Before: torch's default threads

Each OCR pool thread owns an EasyOCR reader. torch runs a reader's work on a team of threads
that belongs to the calling thread, and its default team has one thread for each physical core.
The battle pass submits eight jobs together (respawn, incoming, health, both ammo counts, fuel,
telemetry and the weapon name), so eight teams, each as large as the machine, ran at once beside
the game and the rest of wingman.

### Run files, by half month

The median over sessions of each session's p50: a health crop's read, and the flare reaction
(incoming warning to flare). Sessions with at least 100 health reads.

| Half month | VEDA sessions | VEDA health read | VEDA reaction | Impulse sessions | Impulse health read | Impulse reaction |
|---|---|---|---|---|---|---|
| 2026-08, second half | — | — | — | 5 | 1.02 s | 1.19 s |
| 2026-09, first half | — | — | — | 8 | 1.31 s | 1.25 s |
| 2026-09, second half | — | — | — | 38 | 1.27 s | 1.20 s |
| 2026-10, first half | 107 | 0.31 s | 0.60 s | 20 | 1.40 s | 1.63 s |
| 2026-10, second half | 123 | 0.36 s | 0.38 s | 19 | 1.74 s | 2.34 s |
| 2026-11, first half | 169 | 0.35 s | 0.32 s | 10 | 1.82 s | 2.41 s |
| 2026-11, second half | 162 | 0.55 s | 0.52 s | 9 | 2.56 s | 3.44 s |
| 2026-12, first half | 169 | 0.57 s | 0.56 s | 15 | 2.55 s | 3.19 s |
| 2026-12, second half | 83 | 0.68 s | 0.64 s | 16 | 2.83 s | 3.74 s |

Both hosts slowed as features added threads beside the pool. The VEDA column starts in October
because the table reads only `docs/performance/current/`, where VEDA's files begin on
2026-10-03.

### Log excerpts

`ADR096 reaction split` lines, one per flare reaction. `detect` is the background pass that saw
the warning.

```
VEDA     2026-12-23 01:49:45,089 [DEBUG] ADR096 reaction split: capture->pass 0.000s, detect 0.607s, dispatch 0.011s (total 0.618s)
Impulse  2026-12-23 06:31:44,581 [DEBUG] ADR096 reaction split: capture->pass 0.012s, detect 3.153s, dispatch 1.407s (total 4.572s)
```

| Session | Reactions | Detect p50 | Detect p90 | Total p50 | Total p90 |
|---|---|---|---|---|---|
| VEDA, acct3, 2026-12-23 01:45 to 05:36 | 251 | 0.625 s | 0.752 s | 0.661 s | 1.422 s |
| Impulse, acct2, 2026-12-23 from 06:21 (to 06:55) | 9 | 2.955 s | 3.153 s | 4.572 s | 16.151 s |

Impulse's session over the same half hour:

- **Terrain query** (`TERRAIN: … ms=`): p50 327 ms, p90 613 ms, over 486 queries.
- **Path view** (`PATHVIEW SUMMARY`): `cost_median` 639 and 645 ms in the last two summaries.
- **Load per hardware thread**, one-minute average: median 4.4, from 1.7 to 5.0, over the eight
  five-minute `RESOURCE` samples after the start.
- **Threads:** at one instant (06:48), wingman alone had about 4.75 runnable threads for each
  hardware thread, and used 871% CPU.

## Benchmark on VEDA

**Method.** A scratch script ran the battle pass's jobs through a pool of real EasyOCR readers,
with wingman's own job functions, crops and shipped config, on four 1920×1200 battle frames in
turn. Each tick submitted the six jobs the pass waits for, plus telemetry and the weapon name
whenever the previous one had finished, waited for the six, and slept out the rest of 1.5 s.
There were 40 ticks a setting, each setting in a fresh process, and VEDA was otherwise idle.

- **Busy processes** stand in for the game and the rest of wingman. Each is a Python loop that
  keeps one core busy.
- **The smaller set** is a subset of VEDA's slower cores (`taskset`), standing in for a smaller
  machine. Its default column gives each reader torch's default for a machine of that size.

The pass time runs from submitting the jobs to the last of the six results, as p50 / p95 in
seconds:

| Setting | torch default | 1 thread | 2 threads | 4 threads |
|---|---|---|---|---|
| All cores, none busy | 0.314 / 0.449 | 0.270 / 0.297 | **0.195 / 0.220** | 0.228 / 0.259 |
| All cores, 6 busy | 0.494 / 0.667 | 0.336 / 0.397 | **0.246 / 0.303** | — |
| Smaller set, 2 busy | 0.375 / 0.518 | 0.369 / 0.382 | **0.273 / 0.314** | — |
| Smaller set, 4 busy | 0.421 / 0.590 | 0.368 / 0.407 | **0.303 / 0.372** | — |
| Smaller set, 6 busy | 0.477 / 0.665 | 0.400 / 0.512 | **0.359 / 0.423** | — |

- **Two threads a reader were fastest in every setting**, and four were slower than two.
- **The CPU spent on OCR fell** from 2.8 cores to 1.6 with every core free.
- **The process ran a third to two fifths as many OS threads** with two threads a reader as with
  the default: a third with every core free, two fifths on the smaller set.
- **Eight pool workers matched thirteen.** With one thread a reader on the smaller set with
  2 busy, the pass took 0.371 / 0.398 s against 0.369 / 0.382 s.

The benchmark measures the pass alone. The real hosts also run the game and wingman's other
threads, so the live figures below decide.

## After: the sized pool

### Impulse, first half hour

At 07:36:30 the operator's finish-round stop (`z`) ended the acct2 session after its round. The
relaunch at 07:43 applied the pushed tree (`fleet: apply: applied, tree 865c16eea574`), and the new
session logged its pool:

```
2026-12-23 07:43:08,697 [INFO] OCR mode: CPU, a pool of 13 workers with … torch threads each (…)
2026-12-23 08:08:04,747 [DEBUG] ADR096 reaction split: capture->pass 0.001s, detect 1.485s, dispatch 1.681s (total 3.167s)
2026-12-23 08:09:20,604 [DEBUG] ADR096 reaction split: capture->pass 0.001s, detect 2.417s, dispatch 1.934s (total 4.353s)
```

The first line's thread and CPU counts are left out here: together with the rule, they would say how
many CPUs Impulse has.

| Figure, Impulse | Before, 06:21 to 07:04 | After, 07:43 to 08:14 | Change |
|---|---|---|---|
| Reactions | 9 | 11 | |
| Detect p50 / p90 | 2.955 / 3.153 s | 2.192 / 2.438 s | p50 −26% |
| Total reaction p50 | 4.572 s | 3.610 s | −21% |
| Dispatch p50 (both windows together) | 1.668 s | 1.668 s | none |
| Path view `cost_median`, median of the summaries | 614 ms | 552 ms | −10% |
| Pursuit scans a second, median | 1.21 | 1.39 | +15% |
| Terrain query p50 / p90 | 327 / 613 ms | 375 / 762 ms | not comparable (maps) |
| Load per hardware thread, median | 4.41 | 1.76 | −60% |

- **The process ran less than half as many OS threads** in battle, about 4.75 runnable threads per
  hardware thread at one instant before and under 2 after.
- **The two windows flew different maps:** STONE and COUNTDOWN before, CRIMSON and ICEBOUND
  after. On VEDA those four maps cost 18 to 24 ms a terrain query (p50), so the map change cannot
  explain Impulse's 330 to 375 ms, and the sized pool did not shorten it.
- **Nearly half of Impulse's reaction is dispatch,** 1.7 s against about 0.02 s on VEDA, and the
  OCR pool does not touch it.

So the sized pool cut the load by 60% and shortened detection by a quarter. Impulse's remaining
gap to VEDA lies elsewhere: dispatch, the terrain query, and detection still 3.5 times VEDA's. A
later document takes those up.

### VEDA, first session on the sized pool

VEDA's `make r3` session of 10:57 to 11:55 on 2026-12-23 (8 rounds) was its first on the sized
pool. [ADR 254](../adr/254-flares-go-out-when-the-warning-is-read-not-when-the-main-loop-comes-round.md)'s
flare trigger ran beside it, and the trigger reads only a finished detection.

| Figure | Before | First session on the sized pool | Change |
|---|---|---|---|
| Detect p50, `ADR096 reaction split` | 0.625 s (01:45 to 05:36) | 0.294 s (29 reactions) | −53% |
| Health read p50, run file | 0.68 s (December's second half) | 0.325 s (1,411 reads) | −52% |
| Battle tick p50 | 1.53 s (01:45 to 05:36) | 1.50 s | −2% |

- Two `make test` runs loaded the machine for half the session (10:50 to 11:07 and 11:09 to
  11:28). The detect and tick rows leave them out. The run file's figures cover the whole
  session, and its detect p50 is 0.293 s, so the load did not hide the change.
- On two threads a reader, VEDA reads its crops in half the time they took on torch's default
  threads. The oversubscription Impulse showed was costing VEDA too.

### Impulse's run files

The run files Impulse wrote on 2026-12-23 (`make r2`). Each session's health reads are counted
over the whole session.

| Session | Code | Rounds | Health read p50, run file | Card's `torch_threads` |
|---|---|---:|---|---|
| 06:21 | torch's default threads | 10 | 2.93 s (936 reads) | not recorded |
| 07:43 | ADR 253 | 25 | 2.20 s (2,181 reads) | 2 |
| 10:24 | ADR 253 and ADR 254 | 9 | 2.17 s (815 reads) | 2 |
| 11:30 | ADR 253, ADR 254 and Performance 016's capture-time fix | 8 | 2.31 s (657 reads) | 2 |
| 12:23 | the same and Anomaly 029's fix | 8 | 2.18 s (782 reads) | 2 |

- Against December's second half (2.83 s), Impulse's health read p50 fell 18 to 23% on the sized
  pool. VEDA's fell 52% (above).
- The 06:21 session, on torch's default, read at 2.93 s, close to December's 2.83 s.
- The cards carry `ocr_workers` (the config's 13 on both hosts) beside `torch_threads`.

### ADR 253 V3: one torch thread a reader on Impulse

Impulse's 13:23 session ran on `torch_threads: 1`, set in its overlay, against the two-thread
session before it. Both flew 8 rounds.

| Figure | Two threads (12:23) | One thread (13:23) |
|---|---|---|
| Detect p50, `ADR096 reaction split` | 1.920 s (40) | 1.891 s (35) |
| Health crop per pass p50, `Parallel OCR Timings` | 2.18 s (782 passes) | 2.05 s (755) |
| Score-popup reads timed out (ADR 238, one read a second in battle) | 0 | 91 |
| End-of-round panel reads timed out | 4 | 7 |
| Rounds whose score went unread | 2 of 8 | 2 of 8 |

- One thread costs the missile warning nothing and reads the health crop about 6% faster. But the
  score-popup reader's jobs then wait behind the pass past `run_ocr`'s 10 s timeout: 91 failed in
  the session, about 30% of the reads in its first four rounds. On two threads none did.
- Both sessions lost two rounds' scores the same way: the end-of-round reader still had no frames
  after 15 s (ADR 208). The thread count does not explain it.
- **Kept: two threads**, the start-time sizing. The overlay's `torch_threads: 1` came out at
  13:50, and Impulse's 14:21 session logged two threads a reader again.
