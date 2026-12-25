# ADR 254 — Flares Go Out When the Warning Is Read, Not When the Main Loop Comes Round

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Accepted | 2026-12-23 | 1.10.0          |

## Decision

The flare burst leaves the main loop's tick. It goes out as soon as the background pass caches a
new incoming detection, on every host, by the same code.

- **D1. A trigger thread drops the burst.** `FlareTrigger` (`wingman/flare_trigger.py`) polls the
  cached detection every `incoming_detection.flare_trigger_poll_s` (0.025 s). On a new detection
  it drops the three flares, with every gate the main loop had:
  - one burst a detection;
  - the post-respawn grace;
  - no flares for LOCK WARNING ([ADR 201](201-lock-warning-rolls-but-drops-no-flares.md)) or while
    a KF-21's special is lit
    ([ADR 198](198-the-kf-21-drops-flares-only-while-its-special-is-greyed-out.md)).
- **D2. The main loop still answers the edge.** Its pickup (the top of the tick, the telemetry
  wait, the end-of-tick wait) takes the edge the trigger recorded. It then starts the flare roll
  (FR-011), the special weapon
  ([ADR 173](173-the-special-weapon-fires-on-the-jets-trigger-when-its-icon-is-lit.md) D4) and the drone, as before. If the trigger has not taken
  the edge yet, the pickup drops the flares itself. Either way, one detection gives one burst and
  one roll.
- **D3. One code path on every host.** There is no per-machine setting.
  `flare_trigger_poll_s: 0` turns the thread off and leaves the flares to the main loop's pickup.
- **D4. OpenCV keeps its own thread pool.** Capping it was measured and rejected (Alternatives).

**Why.** [ADR 096](096-validate-the-tick-latency-premise.md)'s `dispatch` is the time from the cached detection to the main loop's pickup. The
loop looked only at the top of a tick, inside the 0.75 s telemetry wait, and in the end-of-tick
wait. Impulse's battle ticks ran 3.07 s at the median, so there was never an end-of-tick wait, and
a detection that landed after the telemetry wait waited for the next tick
([Performance 016](../performance/016-the-flare-dispatch-delay-and-what-the-main-loop-waits-for.md)
has the tables):

| Figure | VEDA | Impulse after ADR 253 |
|---|---|---|
| Dispatch p50 | 0.03 s | 1.26 s |
| Dispatch p95 | 0.79 to 1.04 s (run files) | 2.19 s (p90) |
| Total reaction p50 | 0.66 s | 3.40 s |

```
Impulse  2026-12-23 08:08:03,065 [INFO] 🚀 INCOMING MISSILE DETECTED (source=ocr_fallback template=None score=-1.000 text=INCOMING)
Impulse  2026-12-23 08:08:04,747 [DEBUG] ADR096 reaction split: capture->pass 0.001s, detect 1.485s, dispatch 1.681s (total 3.167s)
VEDA     2026-12-23 01:59:33,984 [DEBUG] ADR096 reaction split: capture->pass 0.002s, detect 0.752s, dispatch 0.734s (total 1.487s)
```

- Impulse's main thread spent 33% of a battle on a CPU and 36% runnable but waiting for a core, so
  its ticks are long however its work is arranged.
- VEDA's tail is the same mechanism. The VEDA line above missed the telemetry wait by 2 ms; 13% of
  its bursts waited more than 0.25 s.

## Consequences

- **Dispatch should fall to tens of milliseconds on both hosts:** the poll interval plus the time
  to wake. On Impulse that takes about 1.3 s off the median reaction (3.40 s, of which 2.15 s is
  not dispatch). On VEDA the median stays near 0.03 s and the tail of 0.8 to 1.0 s goes.
- **The roll, the special weapon and the drone still wait for the main loop.** They steer, and
  they share the controller's state with the tree, so they stay on its thread. On Impulse they can
  start up to a tick after the flares, as all of the answer did before.
- **ADR 096's `dispatch` now ends where the flares go out,** at the trigger. The series still means
  "detection cached to flares".
- **The cost is 0.2% of one core** for the 25 ms poll (Performance 016).
- **The log lines are unchanged.** They now come from the `wingman.flare_trigger` logger, which the
  log format does not show, plus a start line: `Flare trigger: … polled every 25 ms (ADR 254)`.
- **The ratchet:** `main.py` grows by two lines, the trigger's start and stop, recorded in
  `raised`. The flare handler shrinks by 50 lines.

## Alternatives

- **More pickup points in the main loop.** Rejected: a detection would still wait for the step in
  progress, and Impulse's terrain step alone takes 0.4 to 0.8 s.
- **Wake on the analyzer's `incoming_event`.** Rejected: the main loop clears that event, so a
  second waiter would miss edges or spin. Polling costs 0.2% of a core.
- **Cap OpenCV's thread pool** (`cv2.setNumThreads(1)`). Measured on VEDA (Performance 016): no
  change with cores to spare. With every core busy, the detection pass was 22% faster but the
  terrain step on the main loop was 30 to 45% slower. That makes the loop that kept the flares
  waiting slower, so it was rejected.
- **The roll on the trigger thread too.** Deferred: it steers through the controller's leased keys
  beside the tree, which needs its own decision.

## Validation

- **V1.** Impulse's first session on this ADR logs the trigger's start line, and its
  `ADR096 reaction split` dispatch p50 is under 0.1 s over at least 30 bursts.
- **V2.** One burst a detection: each `Deploying flares` line belongs to its own detection, and the
  `Flare burst complete` lines match them.
- **V3.** The gates still hold in that session's log. LOCK WARNING alerts log `flares held`, the
  post-respawn grace suppresses alerts as before, and each edge reaches the flare roll (FR-011).
  It starts one (`FLARE ROLL`), joins the roll already held (no line), or logs why not
  (`flare roll not started`).
- **V4.** VEDA's next session: dispatch p95 under 0.1 s. Detect p50 stays about 0.63 s and the
  battle tick p50 about 1.53 s.
- **V5.** `make test` passes.

All five are recorded in
[Performance 016](../performance/016-the-flare-dispatch-delay-and-what-the-main-loop-waits-for.md),
section 9. V1: dispatch p50 0.013 s over 48 bursts. V2, and V3: every edge reaches the roll (a
start, a refusal, or a join inside a running roll's start and end lines). V4: VEDA's dispatch
p95 0.025 s and battle tick p50 1.50 s; its detect p50 fell to 0.294 s, which is ADR 253's, not
this ADR's. V5: 6,230 tests pass.
