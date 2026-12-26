# Performance 016 — The Flare Dispatch Delay, and What the Main Loop Waits For

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

The evidence for
[ADR 254](../adr/254-flares-go-out-when-the-warning-is-read-not-when-the-main-loop-comes-round.md).
ADR 096 splits each flare reaction into `capture->pass`, `detect` and `dispatch`. After
[ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md), `dispatch`
was still nearly half of Impulse's reaction. This document finds what it measures, why it is long
on Impulse, and what an OpenCV thread cap would and would not change.

All times are local. "Impulse after ADR 253" is its session from 07:43 on 2026-12-23. "VEDA" is
its session of 01:45 to 05:36 the same day, unless a row says otherwise.

## 1. What `dispatch` measures

`dispatch` runs from the moment the background pass caches a detection to the moment the main
loop's `deploy_flares_on_new_incoming()` picks it up. The burst itself already ran on its own
thread. The main loop looked for a new detection in three places only:

- at the top of each tick;
- inside the wait for the tick's telemetry, which gives up after `telemetry.bt_wait_s` (0.75 s);
- in the end-of-tick wait, which exists only when the tick finished inside the 1.5 s loop interval.

A detection that landed after the telemetry wait, in a tick with no time left at its end, waited
for the next tick.

## 2. The figures before

| Figure | VEDA | Impulse after ADR 253 |
|---|---|---|
| Dispatch p50 | 0.03 s (run files, 5 sessions: 0.028 to 0.050 s) | 1.26 s (44 bursts) |
| Dispatch p95 | 0.79 to 1.04 s (run files, 5 sessions) | p90 2.19 s |
| Dispatch over 0.25 s | 13% (33 of 251) | 98% (43 of 44) |
| Total reaction p50 | 0.66 s | 3.40 s |
| Total without dispatch, p50 | — | 2.15 s |

Impulse's earlier run files (2026-12-20 to 2026-12-23 06:21) agree: dispatch p50 0.58 to 1.56 s
and mean 1.0 to 1.5 s a session.

VEDA's tail is the same mechanism. This detection missed the telemetry wait by 2 ms and waited for
the next tick:

```
VEDA     2026-12-23 01:59:33,984 [DEBUG] ADR096 reaction split: capture->pass 0.002s, detect 0.752s, dispatch 0.734s (total 1.487s)
```

A VEDA session that ran under heavy load from other work (05:38 on 2026-12-23, load average up to
80) shows the dependence on load: its battle ticks were p50 1.56 s with 52% over 1.55 s, and its
dispatch p50 rose to 0.51 s.

## 3. Battle tick lengths

Measured as the gaps between the per-tick `BT[...]: selected=` lines in battle states:

| Window | p50 | p90 | Ticks over 1.55 s |
|---|---|---|---|
| VEDA | 1.53 s | 1.84 s | 46% |
| Impulse before ADR 253 (06:21 to 07:04) | 3.36 s | — | — |
| Impulse after ADR 253 (07:43 to 08:14) | 3.07 s | 4.11 s | 91% |

Impulse never reached the end-of-tick wait. Its telemetry wait gave up at 0.75 s on 393 ticks,
because the pass took about 2.2 s, so a detection landed during the rest of the tick and waited
for the next one.

One tick on Impulse, from its log (colour codes removed):

```
2026-12-23 08:08:02,296 [DEBUG] Tick: the tree decides without this tick's telemetry (0.75s in)
2026-12-23 08:08:03,065 [INFO] 🚀 INCOMING MISSILE DETECTED (source=ocr_fallback template=None score=-1.000 text=INCOMING)
2026-12-23 08:08:03,102 [DEBUG] TERRAIN: map=ICEBOUND fix=-121,-2448 score=0.93/0.42 ground=-1305 ... act=- ms=783
2026-12-23 08:08:03,125 [INFO] 🔥 INCOMING — afterburner held until 4s clear
2026-12-23 08:08:04,636 [DEBUG] BT[active]: selected=Climb missiles=6 rings=0/0/6 ...
2026-12-23 08:08:04,746 [INFO] 🚀 INCOMING MISSILE DETECTED - Deploying flares
2026-12-23 08:08:04,747 [DEBUG] ADR096 reaction split: capture->pass 0.001s, detect 1.485s, dispatch 1.681s (total 3.167s)
```

- The detection landed 0.77 s after the telemetry wait gave up, while the terrain step ran.
- The tree read the incoming flag right after that step, so the afterburner answered within 60 ms.
- The flares waited for the top of the next tick: 1.68 s.

## 4. Why Impulse's ticks are long

Impulse's main thread is not slow at one task. It waits for a core. An 11.6 s sample of the
scheduler statistics of each wingman thread, in a battle at 08:55:

- **Main thread:** 33% on a CPU, 36% runnable but waiting for a core, 31% sleeping or waiting
  otherwise. The telemetry wait alone is about a quarter of a 3 s tick.
- **All of wingman's threads together** spent nearly twice as long waiting for a core as running.

Every reader is slower on Impulse, and the terrain query, which runs on the main thread, is the
slowest of all (p50 of each reader's own `cost=` or `ms=` field):

| Reader | VEDA | Impulse after ADR 253 | Ratio |
|---|---|---|---|
| LOOM (a pair) | 563 ms | 1,406 ms | 2.5x |
| PATHVIEW | 72 ms | 552 ms | 7.7x |
| SHAPE | 33 ms | 244 ms | 7.4x |
| LEADRING | 33 ms | 192 ms | 5.8x |
| GUNRANGE | 131 ms | 430 ms | 3.3x |
| TERRAIN (main thread) | 21 ms | 394 ms | 18.8x |
| Lobby recheck batch (PLAY, READY in battle, ADR 195) | 370 ms | 2,380 ms | 6.4x |

OpenCV keeps its own pool of worker threads, sized one fewer than the machine's hardware threads
and created at the first OpenCV call. In the battle sample each of its threads switched about
16,000 times a second and spent most of its time waiting for a core, and together they used
about 1.2 cores. Nothing in wingman sizes that pool.

## 5. The OpenCV pool, measured on VEDA

Each benchmark ran the default pool against a cap of one thread (`OPENCV_FOR_THREADS_NUM=1`), with
nothing else busy, with 6 busy processes, and with every hardware thread busy.

**Detection.** The battle pass's jobs on real frames, 13 workers with 2 torch threads each, 40
ticks a run (pass p50 / p95):

| Load | OpenCV default | Capped |
|---|---|---|
| Nothing busy | 0.199 / 0.244 s | 0.201 / 0.242 s |
| 6 busy, three runs each | 0.246 / 0.297, 0.263 / 0.337, 0.258 / 0.327 s | 0.270 / 0.733, 0.256 / 0.299, 0.261 / 0.312 s |
| Every hardware thread busy | 1.146 / 1.964 s | 0.899 / 1.518 s |

**Terrain, on the main loop.** The real path (compass, minimap crop, `map_for`, `observe`) on 60
saved battle frames, one caller, the two settings alternated in blocks (per frame p50 / p90):

| Load | OpenCV default | Capped |
|---|---|---|
| Nothing busy | 28.6 / 33.2 ms | 28.2 / 32.8 ms |
| 6 busy | 31.4 / 36.6 ms | 31.3 / 36.4 ms |
| Every hardware thread busy, two runs | 47.3 / 72.4 ms, 59.2 / 143.2 ms | 68.8 / 83.1 ms, 76.9 / 210.6 ms |

- With cores to spare the cap changes nothing for either.
- With every core busy it is a trade: detection 22% faster, the terrain step 30 to 45% slower. A
  caller with the pool behind it wins more of a saturated CPU from other processes.
- A third probe (four threads issuing small OpenCV operations) agrees: with nothing busy, the
  default pool's threads used several cores' worth of CPU for no gain in throughput (10.4 against
  10.5 thousand operations a second); with every core busy, the cap did 29% more.

The main loop is what keeps the flares waiting, so a cap that slows its terrain step is not the
fix. ADR 254 leaves OpenCV's pool at its default.

## 6. The trigger's cost

A thread polling a lock-protected cache every 25 ms, as ADR 254's trigger does: 396 wakes in 10 s
and 20.5 ms of CPU, which is 0.2% of one core.

## 7. Other findings

- **Impulse has no incoming template.** Its log reads
  `Incoming template source unreadable: …/test_screenshots/INCOMING.png`, because the file is
  untracked. It changes nothing today: every detection in both windows came from the OCR fallback
  (VEDA 108, Impulse 143), and VEDA's template scored about 0.23 against its 0.82 threshold.
- **The lobby recheck reads by OCR all through a battle.** It reads PLAY and READY every cycle
  (ADR 195), 2.38 s a batch on Impulse, beside the battle pass.

## 8. After: Impulse's first round on ADR 254

Impulse switched to ADR 254 at 10:24 on 2026-12-23 (`fleet: apply: applied`, then the trigger's
start line). Its first round, 10:24 to 10:32:

| Figure | Before (Impulse after ADR 253) | First round on ADR 254 |
|---|---|---|
| Dispatch p50 | 1.26 s | 0.013 s |
| Dispatch max | — | 0.025 s |
| Bursts / `Flare burst complete` | — | 8 / 8 |
| LOCK WARNING alerts held / post-respawn suppressions | — | 9 / 2 |

```
2026-12-23 10:28:41,526 [INFO] 🚀 INCOMING MISSILE DETECTED (source=ocr_fallback template=None score=-1.000 text=INCOMING)
2026-12-23 10:28:41,546 [INFO] 🚀 INCOMING MISSILE DETECTED - Deploying flares
2026-12-23 10:28:41,547 [DEBUG] ADR096 reaction split: capture->pass 0.006s, detect 1.700s, dispatch 0.021s (total 1.726s)
2026-12-23 10:28:42,729 [INFO] 🚀 Flare burst complete
```

- Each detection got its decision line 6 to 28 ms after it was logged.
- The roll starts at the main loop's next pickup, 0.5 to 1.9 s after a detection, as D2 intends.
  A burst during a held roll joins that roll and logs no new `FLARE ROLL` line.
- One reaction in the round had `capture->pass 10.852s`. It is not dispatch: section 10 finds it
  timed the chain of passes, not the frame.

## 9. Tally by session

One script counts each window's log. Each `INCOMING MISSILE DETECTED (source=…)` line is a
detection, answered by a burst, a `flares held` line or a post-respawn grace suppression. Ticks are
measured as in section 3. The game's files are those of 2026-12-14 in every window.

| Host and window | Code | Rounds | Detections: bursts + held + grace | Dispatch p50 / p95 / max | Detect p50 | Total p50 | Battle tick p50 |
|---|---|---|---|---|---|---|---|
| VEDA, 01:45 to 05:36 | before ADR 254 | 29 | 466: 251 + 204 + 11 | 0.028 / 0.819 / 1.055 s | 0.625 s | 0.661 s | 1.53 s |
| Impulse, 07:43 to 08:49 | ADR 253 | 9 | 143: 44 + 84 + 10, and 5 unanswered | 1.255 / 2.240 / 2.836 s | 1.995 s | 3.401 s | 3.07 s |
| Impulse, 10:24 to 11:30, ended by `z` to switch | ADR 254, tree 5a5c4b6b053a | 9 | 129: 48 + 56 + 25 | 0.013 / 0.028 / 0.073 s | 1.916 s | 2.103 s | 3.20 s |
| VEDA, `make r3` session 1, 10:57 to 11:55 | ADR 254 | 8 | 131: 65 + 61 + 5 | 0.014 / 0.025 / 0.026 s | 0.294 s | 0.312 s | 1.50 s |
| Impulse, `make r2` 11:30 to 12:23 | ADR 254 and the capture-time fix, tree 736610e0c863 | 8 | 128: 37 + 84 + 7 | 0.018 / 0.038 / 0.207 s | 2.179 s | 2.218 s | 3.06 s |
| VEDA, `make r3` session 2, 11:56 to 12:20, ended by `z` to switch to the Anomaly 029 fix | ADR 254 and the capture-time fix | 3 | 60: 37 + 20 + 3 | 0.012 / 0.026 / 0.028 s | 0.291 s | 0.305 s | 1.50 s |
| Impulse, `make r2` 12:23 to 13:23 | the same and Anomaly 029's fix, tree 7e290fac72cf | 8 | 98: 40 + 54 + 4 | 0.014 / 0.029 / 0.041 s | 1.936 s | 1.954 s | 3.14 s |
| VEDA, `make r3` session 3, 12:23 to 13:21 | the same, tree 7e290fac72cf | 8 | 159: 96 + 58 + 5 | 0.010 / 0.023 / 0.025 s | 0.286 s | 0.297 s | 1.50 s |

- **V1 is met.** Impulse's dispatch p50 is 0.013 s over 48 bursts, none over 0.1 s, and its log
  has the trigger's start line.
- **V2 is met on Impulse.** Every detection has its answer, and the 48 bursts have 48
  `Flare burst complete` lines.
- **V3 is met.** Impulse held 56 LOCK WARNING alerts and suppressed 25 in the post-respawn
  grace. Each of its 104 edges (bursts and held alerts) reached the roll: 70 started a
  `FLARE ROLL`, 5 logged `flare roll not started`, and 29 joined a roll already running. A join
  logs nothing, so it is counted from the roll's own lines: the edge falls between a roll's start
  and its end (`flare roll released`, or `CHASEROLL: the warning's wait over` after an ADR 250
  cap). Each start or refusal line answers the newest edge before it. No edge was left over, here
  or in VEDA's session 1 (126: 38 started, 10 refused, 78 joined), and none before the trigger
  (Impulse 128, VEDA 455).
- **Unanswered detections.** Before ADR 254, Impulse left 5 of its 143 detections unanswered: in
  each case another detection replaced it in the cache 1.5 to 2.8 s later, before the main loop
  came round, and only the second got flares. Impulse on ADR 254 left none of 129; VEDA's main
  loop left none of 466 before it.
- **V4 is met.** VEDA's session 1 shared the machine with two `make test` runs, 10:50:21 to
  11:07:27 and 11:09:53 to 11:28:08, so its row leaves those windows out (29 bursts and 724 battle
  ticks outside them; the counts cover the whole session). Dispatch p95 is 0.025 s, against
  0.79 to 1.04 s in the five sessions before, and the battle tick p50 is 1.50 s against 1.53 s.
  The run file, over the whole session, agrees: dispatch p95 0.0245 s over 65 bursts. Detect p50
  is 0.294 s, not the 0.63 s V4 expected: this was VEDA's first session on
  [ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md), and the
  trigger reads only a detection that is done, so the change is ADR 253's, recorded in
  [Performance 015](015-the-ocr-pools-threads-before-and-after-adr-253.md).

## 10. `capture->pass` on Impulse timed the chain, not the frame

Impulse logged `capture->pass` over 2 s in 5 of 44 reactions before ADR 254 (8.5 to 58.8 s) and in
6 of 48 on it (3.8 to 11.9 s). VEDA logged none in 251 (max 0.008 s). Impulse's earlier run files
put a session's `capture_to_pass` p50 at 17 to 47 s.

The frames were not that old. The analyzer stamped a frame's capture time only when the frame
started a new background pass. A frame that arrived while a pass ran waited as the pending frame,
and the thread took it next with no stamp of its own, so every pass in a chain was timed from the
chain's first frame. Chains are routine on Impulse and rare on VEDA, counted from the
`Background OCR scheduled` and `Background OCR processing latest pending frame` lines:

| Window | Passes that started a thread | Passes on a pending frame |
|---|---|---|
| VEDA, 01:45 to 05:36 | 5,166 | 10 (0.2%) |
| Impulse, 07:43 to 08:49 | 521 | 366 (41%) |
| Impulse, 10:24 to 11:30 | 566 | 249 (31%) |

The stamp feeds only the `ADR096 reaction split` line and the run file's `capture_to_pass`
segment, so no decision depended on it. The fix parks the pending frame with its own capture time
(`_background_ocr_pending_frame` in `wingman/analyzer.py`) and adds no line or branch.
`test_a_parked_frame_is_timed_from_its_own_capture` in `tests/test_reaction_segments.py` fails
without it: the chained pass kept the first frame's stamp. It is live on Impulse from its `make r2`
relaunch and on VEDA from session 2 of the `make r3` loop.

## 11. The capture-time fix, live

- **Confirmed on Impulse.** Its first session with the fix (`make r2`, 11:30 to 12:23, 8 rounds)
  logged no `capture->pass` over 1.712 s in 37 reactions, under one pass. The run file's
  `capture_to_pass` p95 fell from 10.85 s (the 10:24 session) to 1.61 s.
- The p50 was already under 1 s in the 10:24 session (0.003 s; 0.006 s after the fix), so the
  p50 never showed the bug. Watch the p95.
- Impulse's second session with the fix (12:23 to 13:23) agrees: `capture->pass` at most
  0.634 s, run-file p95 0.547 s.
- **Dispatch over 0.1 s:** 1 of 85 bursts in Impulse's two ADR 254 sessions (0.207 s at
  11:43:49), and none in VEDA's 102. One case does not justify timing the trigger's poll.
- VEDA's session 2 overlapped a `make test` run from 11:59 to 12:18. Its detect p50 is 0.293 s
  outside that window and 0.291 s over the whole session, so the row gives the whole session.
