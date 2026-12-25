# Action Item 006 — The Game Window Grows a Frame on Enter

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Closed | 2026-12-23 | 1.10.0          |

## Request

Operator, 2026-12-09: "there are cases where i press enter and the window frame appears while
entering 'manual' mode, fix it". The screenshot is `tests/test-output/screenshot_20261209_060847.png`
(untracked, on VEDA only).

## Status

**Closed 2026-12-23.** The fix is in the code, on by default, and was seen working live on
2026-12-20. The frame can still appear for about a second before wingman removes it.

## Where it is tracked

| Document | What it covers | Status in the document | Resolved? |
|---|---|---|---|
| [Anomaly 010](../anomaly/010-enter-frames-the-game-window-after-alt-tab.md) | The cause. After an Alt+Tab away, Wine still believes Alt is held, so the game reads the next Enter as Alt+Enter, its toggle between borderless and framed. Also the 2026-12-09 recurrence and the live evidence | Resolved | Yes, by the two ADRs below |
| [ADR 157](../adr/157-release-modifiers-left-held-on-the-nested-display.md) | Prevention. Releases a modifier key held for more than 1.5 s on the nested display | Accepted | Yes, except an Alt+Tab away and back within 1.5 s, which ADR 220 covers |
| [ADR 220](../adr/220-a-framed-game-window-is-put-back-to-borderless.md) | Repair, and the answer to this action item. Sends Alt+Enter when the game window grows a frame, whatever the cause | Accepted | Yes |
| [Design 009](../hldd/009-nested-display-isolation-hldd.md) | The nested display's failure table has a row for this fault | Draft | Not a fix. The row names both ADRs and the anomaly |

A separate fault with a similar look: [Anomaly 015](../anomaly/015-a-resized-nested-window-blinds-capture.md)
and [ADR 162](../adr/162-the-nested-display-keeps-its-size.md) cover the nested display's own window
being resized on the desktop, which stops capture. They are not part of this item.

Both fixes are on by default: `nested.release_stuck_modifiers` and `nested.repair_window_frame` in
`wingman/config.yaml`.

## Live evidence

From the VEDA logs that load both guards, 2026-12-15 to 2026-12-23 (141 sessions, 160 hours). The
log lines are in [Anomaly 010](../anomaly/010-enter-frames-the-game-window-after-alt-tab.md), "Live
check".

- **ADR 220, the repair:** the window grew a frame once, on 2026-12-20 at 23:35. It was borderless
  1.4 s after the Enter, and manual mode held until the round ended.
- **ADR 157, the prevention:** 174 releases of a held modifier. In 55 cases an Enter followed in the
  same session, and the first one never framed the window.

## If it comes back

Look in the session log for `ADR 220:`. `still framed` means the repair gave up after three tries.
A frame on screen with no `ADR 220: … grew a frame` line means the guard did not see it.
