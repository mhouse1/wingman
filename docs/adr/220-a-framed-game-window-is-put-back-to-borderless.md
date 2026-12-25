# ADR 220 — A Framed Game Window Is Put Back to Borderless

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Accepted | 2026-12-09 | 1.10.0        |

Extends [ADR 157](157-release-modifiers-left-held-on-the-nested-display.md).
Evidence: [Anomaly 010](../anomaly/010-enter-frames-the-game-window-after-alt-tab.md),
operator screenshot `tests/test-output/screenshot_20261209_060847.png`.

## Decision

**D1. Wingman watches the game window's size and repairs a frame.**
`WindowFrameGuard` (`wingman/window_frame_guard.py`) reads the `Metalstorm`
window on the nested display every 0.5 s on its own thread and X connection.
When it is larger than its parent, the Wine desktop, in both directions on two
reads in a row (framed: 1928x1234 in 1920x1200), it sends XTest Alt+Enter and
logs `ADR 220: game window on :3 grew a frame (…); sent Alt+Enter`. It waits
3 s for the game to redraw before trying again, gives up after 3 attempts with
one warning, and logs when the window is borderless again.

**D2. Enter with Alt held on the injection display is not a takeover.**
`should_deliver_hotkey` drops an Enter whose state carries Mod1 on the nested
display. The repair's Return is sent with Alt down, so the listener does not
read it as the operator's Enter and flip manual mode. The modifier state is
part of the event, so this is race-free (the echo-timing filter was measured
failing, 1.67–9.74 s late). The operator's own Enter that frames the window
carries no Alt in X (`mods=none`), so it still reaches the handler.

**D3. `nested.repair_window_frame` (default true) turns it off.**

## Consequences

- A frame from any cause is undone within about 1 to 1.5 s: an Alt+Tab
  round trip faster than ADR 157's 1.5 s threshold, Super, or anything else
  that leaves Wine believing Alt is down. The Alt release in the repair also
  clears that belief, so the operator's next Enter does not frame it again.
- For that second or so, crops read the shifted picture. One tick's readings
  may be wrong. Before this, the rest of the session's readings were.
- An operator who deliberately wants the game framed (Alt+Enter in the game
  window) gets it put back. Wingman's crops assume borderless, so that is the
  wanted outcome during a session; `nested.repair_window_frame: false` allows it.
- An operator's Alt+Enter in the game window no longer toggles manual mode.

## Why

On 2026-12-09 the operator pressed Enter four times between 06:04:20 and
06:04:29 (`maneuver key 'enter' pressed … mods=none`). The fuel read jumped
93 → 2 → 71 from 06:04:23, and at 06:06:27 the weapon panel had gone unread for
121 s (`WEAPON_NAME has had no usable read for 121 s`). At 06:08:47 the
operator's screenshot showed the title bar. The session logged no
`XKey: released` line, so ADR 157's guard never saw a modifier held for 1.5 s.
ADR 157 names this gap itself: a return within 1.5 s is cleared silently by
Xwayland before the guard looks, and Wine keeps the key.

Preventing the stuck key would need a hook into keyboard focus returning to
the Xwayland window on the host compositor, which wingman does not have. The
frame itself is visible through X, whatever caused it.

## Validation

- [x] `tests/test_window_frame_guard.py`: lookup under the Wine desktop, framed
      vs borderless vs smaller sizes, two-read debounce, settle time, give-up
      after 3, reset on borderless, Alt press-first and release-last (also when
      Return fails), the Alt+Enter not delivered as a takeover while a bare or
      NumLock Enter is.
- [x] Live read on `:3` (2026-12-09, session running): `Metalstorm` 0x1c00001
      found, 1920x1200 in 1920x1200, not framed.
- [x] Live: an Enter that frames the window is followed within 1.5 s by
      `ADR 220: … sent Alt+Enter` and `borderless again`, and the FSM stays in
      the state that Enter chose. Recorded 2026-12-23 from the one frame in
      VEDA's logs of 2026-12-15 to 2026-12-23: Enter at 2026-12-20 23:35:25.323,
      Alt+Enter sent 0.9 s later, borderless 1.4 s after the Enter, and
      `GAME_BATTLE_MANUAL` held until the round ended ([Anomaly 010](../anomaly/010-enter-frames-the-game-window-after-alt-tab.md), "Live check").
