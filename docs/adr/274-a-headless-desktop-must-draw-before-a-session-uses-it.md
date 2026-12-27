# ADR 274 — A Headless Desktop Must Draw Before a Session Uses It

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

The headless desktop of [ADR 272](272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md) stays up
between sessions. On 2026-12-26 it still answered on its socket and had stopped drawing. The game ran at one frame a
second, and four sessions failed one after another
([Anomaly 034](../anomaly/034-the-third-machines-desktop-stopped-drawing-and-guests-hid-the-missing-seat.md)).
This adds to ADR 272 D2, which used any desktop that answers.

## Decision

- **D1. Each start asks the desktop to draw.** `wingman/frame_probe.py` opens a window of 64 pixels on it and counts
  the frames the desktop reports. Ten within 3 s is drawing.
- **D2. One that does not draw is replaced.** The start stops the unit `wingman-desktop` and starts a fresh one. An
  idle nested display on such a desktop is closed first. No game is on it by then: a start closes the game before.
- **D3. A fresh one that does not draw stops the start,** and the message says so. The game does not open.
- **D4. No answer to the question is no reason to refuse.** A desktop that lacks the requests the probe uses, or
  that reports an error, counts as drawing.

## Consequences

- A start on a desktop that draws takes 0.16 s longer. Replacing one takes 6 s.
- A desktop that stops drawing during a session is replaced at the next start. That session still runs to its
  startup or stall limit first.
- Only machines with `nested.headless_desktop` on are asked.

## Validation

1. `tests/test_frame_probe.py`, `tests/test_headless_desktop.py`, `tests/test_nested_display.py`.
2. **On the third machine (met, 2026-12-26),** with this code and the project's Python. The shell was frozen with
   SIGSTOP to stand for one that no longer draws:

   ```
   no desktop, start it: 3.01s frames in 1 s: 60
   one that draws, reuse it: 0.16s frames in 1 s: 60
   frozen: draws = False 3.00s
   frozen one, replace it: 5.95s frames in 1 s: 60
   ```

3. **Live, open.** A session on that machine after it has slept.
