# Anomaly 034 — The Third Machine's Desktop Stopped Drawing, and Guests Hid the Missing Seat

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

## Summary

Team delta flew from 17:42 to 18:31 on 2026-12-26 without its third seat, acct3 on the third machine. That
machine's game ran at one frame a second. Its lobby showed FINDING SERVERS in place of PLAY, so wingman never saw a
lobby. Four sessions there ended at the 600 s startup limit.

| # | Where | Defect | Fix |
|---|-------|--------|-----|
| 1 | third machine | The headless desktop ([ADR 272](../adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md)) answered on its socket and no longer drew. The start checked only that it answers | [ADR 274](../adr/274-a-headless-desktop-must-draw-before-a-session-uses-it.md) |
| 2 | leader | Two guests were in the party. The seats were counted by heads, so three heads passed for the team, and the leader stopped inviting acct3 | [ADR 275](../adr/275-a-team-is-whole-when-its-own-seats-are-in-the-party.md) |

Defect 1 alone kept the seat out. Defect 2 would have kept it out after defect 1 was gone.

## Evidence

**The game could not choose a server.** It measures its distance to each region and throws a measurement away when
its own loop stalls. The line came back for every region, second after second, in its `Player.log`:

```
[Log|Info|18:22:32] Discarding ping for us-east-1 because the client run loop stalled while measuring latency
```

**The picture changed once a second.** On `:3`, 21 pictures in 20 s, 1.00 s apart. The matches that morning on the
same machine had averaged 22 to 57 frames a second.

**The desktop did not draw.** A window of 64 pixels asked each desktop to say when it drew a frame:

| Desktop, on the same machine | Frames |
|---|---|
| The one the game was on, up since 09:03 | 2 in 8 s |
| A fresh one, beside it | 478 in 8 s |
| A fresh one with a 1920x1200 window already on it | 298 in 5 s |

**The guests.** The leader logged no try to invite anyone between 18:00:14 and its last lobby at 18:31. At 18:34 the
party held acct1, acct2 and the account `main`, which has no seat in delta, and its chat showed that Dan had left.

## What is not known

Why it stopped drawing. The machine slept from 10:17 to 17:14. Somebody had also logged in to its own desktop at
09:58:59, eleven seconds after the last good session ended. Nothing drew on the headless desktop between the two,
so the logs do not separate them. ADR 274 does not depend on the cause.

acct3 accepted one invite, at 17:52:07, and the dialog was still up 1.5 s later. The session closed 52 s after
that, so whether the click would have taken at one frame a second is open.
