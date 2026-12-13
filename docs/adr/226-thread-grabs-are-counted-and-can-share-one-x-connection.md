# ADR 226 — Thread Grabs Are Counted, and Can Share One X Connection

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

[Future 020](../FUTURE/020-architecture-assessment-third-pass.md) item 5. `Capture.grab_from_thread()`
serves every thread but the main loop: the pursuit's steering, the lead ring, the terrain views.
On the nested display it opened and closed a fresh `mss` context, and so an X connection, on every
call, about six a second from the pursuit alone. `mss` 10.1.0 keeps its display per constructing
thread and serialises every grab behind one module-level lock, so the connection buys no
parallelism.

A frame also says nothing about itself. Code Review 019 (2026-10-15) counted 327 repeated pictures
in 1,141 pursuit views. Two causes would explain a repeat:

- the game presented no new frame;
- two grabs fell inside one game frame.

Nothing told them apart, and every reader that wants a new picture runs its own probe
(`PictureClock`).

## Decision

- **D1. A census of thread grabs, always on.** `Capture.grab_census` (`GrabCensus`) notes every
  `grab_from_thread()`. A grab that matches the one before it on `PictureClock`'s strided probe
  is a repeat. A repeat more than 50 ms after the grab before it counts as stale: the game
  presented nothing in that time. Every 10 minutes it logs one line:
  `CAPTURE: <s> s: <n> thread grabs, <f> failed, <r> (<pct>%) repeat the grab before, <k> of them
  more than 50 ms after it`.
- **D2. Frame identity.** `Capture.last_grab()` returns the calling thread's last
  `GrabInfo(seq, grabbed_at, repeat, gap_s)`, so a reader can tell whether its picture is new
  without a probe of its own. No reader uses it yet.
- **D3. One connection for thread grabs, behind a switch.** With `nested.shared_grab: true`, one
  `shared-grabber` daemon thread holds one `mss` context and makes every thread grab on request.
  - **Timeout.** A grab the thread has not answered within 1 s falls back to the old per-call
    connection, which `connections_opened` counts, and logs one WARNING.
  - **Errors.** After a failed grab the thread reconnects.
  - **Stopping.** It stops on its own `threading.Event`, from `Capture.cleanup()`, and releases
    every waiter.

  The switch ships off. The nested lane is the one the operator's sessions fly, and the change
  has not yet flown.

## Consequences

- One more INFO line every 10 minutes. The per-grab cost is a strided probe of the picture,
  tens of microseconds.
- With the switch on, thread grabs queue behind one thread. That is the order `mss`'s lock
  already imposed.
- The repeated-picture question can be answered from the logs. A steering thread can then skip
  stale pictures by `last_grab().repeat` instead of its own probe.

## Validation

1. A session with the switch off logs `CAPTURE:` lines with plausible counts: thread grabs near
   the pursuit's rate, and failures near zero.
2. A session with `nested.shared_grab: true` logs no fallback WARNING, has failures no higher than
   1, and a pursuit steering interval (`TRACKPICK`) median no slower than 1.
3. `tests/test_shared_grab.py` passes in `make test`.

Turning the switch on by default is a config change recorded against Validation 2. Using
`last_grab()` in a reader is that reader's own change.
