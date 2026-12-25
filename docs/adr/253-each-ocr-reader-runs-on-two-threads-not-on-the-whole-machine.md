# ADR 253 — Each OCR Reader Runs on Two Threads, Not on the Whole Machine

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

## Decision

wingman sizes its OCR pool to the machine at start, instead of taking torch's default. This
comes before
[ADR 252](252-each-host-reports-its-own-session-figures-and-veda-compares-them.md)'s comparison of
VEDA and Impulse, which would otherwise measure the default as much as the machines.

- **D1. Two threads a reader where the pass fits.** Each reader gets two torch threads when the
  CPUs this process may use, less `ocr_pool.reserve_cpus` (4, for the game and the rest of
  wingman), can run the battle pass's eight jobs at once. Otherwise it gets one thread. It never
  gets more than two, because four threads a reader read the pass slower than two.
- **D2. Each reader's own thread sets the count.** torch keeps the count per thread, so the thread
  that builds a reader sets it first (`ocr_pool.new_reader`). No module builds a reader any other
  way, and a test fails if one does.
- **D3. The pool keeps 13 workers** (`ocr_pool.workers`). Eight workers read the pass no faster
  than thirteen.
- **D4. The shipped config holds only the rule** (`ocr_pool.torch_threads: 0`).
  - A machine that needs other values sets them in its untracked `config.local.yaml`.
  - `ocr_pool` joins the per-machine keys that `config_hash` leaves out.
  - The machine card records what the pool came to (`ocr_workers`, `torch_threads`), as ADR 252 D2
    planned, and so does the log's `OCR mode:` line.
- **D5. The end-of-round PERFORMANCE read runs on torch's own count** (`ocr_pool.whole_machine`),
  as every reader did before this ADR.
  - No battle pass runs on the end screen.
  - On two threads, Impulse's read outran ADR 208's 15 s wait for its frames, and 6 of 58 rounds
    lost their score
    ([Anomaly 030](../anomaly/030-impulse-lost-round-scores-once-each-ocr-reader-had-two-threads.md)).
  - `configure()` reads torch's own count before any thread limits its own. The read sets it for
    its OCR, then sets the configured count again.

**Why.** torch runs a reader's work on a team of threads that belongs to the calling thread, and
its default team has one thread for each physical core. The battle pass submits eight jobs
together: respawn, incoming, health, both ammo counts, fuel, telemetry and the weapon name. So
eight teams, each as large as the machine, ran at once beside the game and the rest of wingman.

The production figures before the change
([Performance 015](../performance/015-the-ocr-pools-threads-before-and-after-adr-253.md) has the
tables):

| Figure, 2026-12 second half | VEDA | Impulse |
|---|---|---|
| Health crop read, p50 (median over sessions) | 0.68 s | 2.83 s |
| Flare reaction, p50 (median over sessions) | 0.64 s | 3.74 s |

```
VEDA     2026-12-23 01:49:45,089 [DEBUG] ADR096 reaction split: capture->pass 0.000s, detect 0.607s, dispatch 0.011s (total 0.618s)
Impulse  2026-12-23 06:31:44,581 [DEBUG] ADR096 reaction split: capture->pass 0.012s, detect 3.153s, dispatch 1.407s (total 4.572s)
```

- **Both hosts slowed as features were added.** VEDA's health read went from 0.31 s in early
  October to 0.68 s, and Impulse's from 1.02 s in August to 2.83 s.
- **Impulse was overloaded.** At one instant on 2026-12-23, wingman alone had about 4.75 runnable
  threads for each hardware thread. The load per hardware thread had a median of 4.4.

A benchmark on VEDA ran the battle pass's jobs on real frames, 40 ticks a setting (pass p50 / p95):

| Setting | torch default | 1 thread | 2 threads | 4 threads |
|---|---|---|---|---|
| All cores, none busy | 0.314 / 0.449 s | 0.270 / 0.297 s | **0.195 / 0.220 s** | 0.228 / 0.259 s |
| All cores, 6 busy | 0.494 / 0.667 s | 0.336 / 0.397 s | **0.246 / 0.303 s** | — |
| Smaller set of slower cores, 6 busy | 0.477 / 0.665 s | 0.400 / 0.512 s | **0.359 / 0.423 s** | — |

Two threads were fastest in every setting, and the OCR's CPU fell from 2.8 cores to 1.6.

## Consequences

- **Impulse's load fell by 60%, and its detection is a quarter faster.** In its first half hour on
  the sized pool (Performance 015), against the half hour before:
  - The load per hardware thread fell from 4.41 to 1.76 (median).
  - Detect p50 fell from 2.955 to 2.192 s, and the total reaction from 4.572 to 3.610 s.
  - The path view got 10% faster, and the pursuit scanned 15% more often.
- **The OCR pool explains only part of Impulse's gap to VEDA.**
  - Dispatch, nearly half of its reaction, stayed at 1.7 s, against about 0.02 s on VEDA.
  - The terrain query, which runs no torch, stayed about 17 times VEDA's.
  - Those are later decisions; dispatch is
    [ADR 254](254-flares-go-out-when-the-warning-is-read-not-when-the-main-loop-comes-round.md)'s.
    VEDA's own figures come with its next session.
- **ADR 252's comparison starts from the sized pool.** Impulse's sessions before the switch
  measured torch's default, so they stay out of the verdict.
- **The read text is unchanged**, because the models and inputs are the same. The slow real-OCR
  tests check it.
- **No hardware figure enters the repository.** The rule reads the machine at start, and only the
  untracked log and run file record the result.

## Alternatives

- **One thread a reader.** It was second fastest in every setting, so it stays as the value for a
  machine too small for two.
- **A fixed `OMP_NUM_THREADS` in the Makefile.** Rejected: it would be one value for every machine,
  invisible to the card, and would also reach every other torch and OpenMP user.
- **Fewer pool workers.** Rejected: they gave no gain.

## Validation

- **V1.** Impulse's first session on the sized pool logs its `OCR mode:` line, and its card
  carries `ocr_workers` and `torch_threads`.
- **V2.** In that session, the `ADR096 reaction split` detect p50 and the run file's health read
  p50 fall below their values before the change (2.955 s and 2.83 s). Performance 015 records the
  session.
- **V3.** On Impulse, compare one session with `torch_threads: 1` against one with
  `torch_threads: 2`, both set in its `config.local.yaml`, and keep the faster. The benchmark ran
  on VEDA's cores, not Impulse's.
- **V4.** VEDA's next session: detect p50 and health read p50 against 0.625 s and 0.68 s.
- **V5.** `make test` passes, slow real-OCR tests included.

Recorded 2026-12-23 in
[Performance 015](../performance/015-the-ocr-pools-threads-before-and-after-adr-253.md).

- V1: Impulse's 07:43 session logged its `OCR mode:` line, and its card carries `ocr_workers`
  and `torch_threads: 2`.
- V2: in that session detect p50 fell from 2.955 to 2.192 s (−26%) and the health read p50
  from 2.83 to 2.20 s.
- V3: Impulse's 13:23 session ran on `torch_threads: 1`, set in its overlay, against its 12:23
  session on the sizing's two; 8 rounds each.
  - One thread was faster only on the health crop, 2.05 against 2.18 s a pass. Detect p50 was
    1.891 against 1.920 s, within noise.
  - Its score-popup reads timed out 91 times, against none.
  - Kept two threads. The overlay came out at 13:50, and Impulse's 14:21 session logged two
    threads a reader again.
- V4: VEDA's 10:57 session: detect p50 0.625 to 0.294 s, health read p50 0.68 to 0.325 s.
- V5: 6,230 tests pass (the 11:09 run, on a tree with this ADR).

Open, so the ADR stays Draft:
[Anomaly 030](../anomaly/030-impulse-lost-round-scores-once-each-ocr-reader-had-two-threads.md).
From the 07:43 session, Impulse lost the score of 6 of 58 rounds, against none of its 263 before.
On two threads the end-of-round reader's OCR outran ADR 208's 15 s wait.
