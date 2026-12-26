# Anomaly 024 — The Game Window's Key Listener Was Deaf From Session Start

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-13 | 1.10.0          |

## Summary

On 2026-12-13 at about 19:00, the operator pressed Enter in the game window on `:3`, and wingman did
not take over ([SAF-001](../requirements/001-safety.md)). The key listener on `:3` had heard
nothing since the session started at 18:57:25. The deaf-listener watchdog
([SAF-001.3](../requirements/001-safety.md)) restarted the listener at 19:00:26, and the next Enter
took over at 19:00:48.

This was not a one-off. Of 106 sessions logged from the evening of 2026-12-05 to 2026-12-13, six
had a `:3` listener that was deaf from the moment it started. No session went deaf in the middle. In
each of the six, the watchdog caught the fault only after the first battle began, between 1 and 4 minutes
after the session started. Until then the lobby, matchmaking and the first seconds of battle had no
takeover from the game window.

The watchdog cannot fire any sooner as written. It judges an interval deaf only when wingman itself
pressed at least 5 keys on `:3` in that interval, and wingman presses keys there only in battle.

Fixed on 2026-12-14 by a probe key (see [Fix](#fix-a-probe-key-when-the-recording-starts)): each new
recording on `:3` must hear one key press of wingman's own within about 5 s, or it is restarted.

## The six sessions

| Session start | First battle | Deaf detected | Listener back | Log |
|---|---|---|---|---|
| 2026-12-10 09:48:51 | 09:51:15 | 09:51:51 | after the restart | `logs/wingman_20261210_131818.log` |
| 2026-12-11 06:10:53 | 06:11:35 | 06:11:54 | after the restart (329 presses heard by 06:13:02) | `logs/wingman_20261211_061455.log` |
| 2026-12-13 00:24:41 | 00:26:07 | 00:26:42 | 00:26:50 | `logs/wingman_20261213_034210.log` |
| 2026-12-13 08:58:50 | 09:01:46 | 09:02:51 | 09:02:59 | `logs/wingman_20261213_090524.log` |
| 2026-12-13 18:57:25 | 18:59:42 | 19:00:26 | 19:00:34 | `logs/wingman_20261213_190702.log` |
| 2026-12-13 23:43:14 | 23:46:02 | 23:46:14 | 23:46:22 | `wingman.log` (the session in progress) |

The scan read every log over 20 kB in `logs/`, which now starts on the evening of 2026-12-05, plus
`wingman.log`. It counted the per-minute `XKey[:3]` tallies and the watchdog's warning. All six deaf
sessions had heard zero presses before the warning. In the 23:43 session the operator's Enter took
over at 23:46:25, 3 s after the restart.

## Evidence from the 18:57 session

The listener started normally:

```
2026-12-13 18:57:26,043 [INFO] XKey: observing hotkeys on display ':3'
```

Its per-minute tallies heard nothing. In the third minute wingman pressed 190 keys of its own, and
the listener heard none of them:

```
18:58:26,107 [DEBUG] XKey[:3]: 0 KeyPress events in the last 60s (0 matched a registered key, 0 delivered; wingman pressed 0)
18:59:26,126 [DEBUG] XKey[:3]: 0 KeyPress events in the last 60s (0 matched a registered key, 0 delivered; wingman pressed 0)
19:00:26,181 [DEBUG] XKey[:3]: 0 KeyPress events in the last 60s (0 matched a registered key, 0 delivered; wingman pressed 190)
19:00:26,181 [WARNING] XKey[:3]: heard no key presses in the last 60s while wingman pressed keys there - the listener is deaf; restarting it (SAF-001 takeover path)
19:00:34,198 [INFO] XKey: display reconnected after 1 attempt(s) — hotkeys active again
19:00:48,827 [INFO] Controller: maneuver key 'enter' pressed - entering GAME_BATTLE_MANUAL (manual takeover) [source=':3' (nested, game focused) mods=none]
19:01:34,298 [DEBUG] XKey[:3]: 280 KeyPress events in the last 60s (156 matched a registered key, 1 delivered; wingman pressed 52)
```

The X server itself had the keys. [ADR 157](../adr/157-release-modifiers-left-held-on-the-nested-display.md)'s
stuck-Alt check reads the server's key table (`query_keymap`), not the record stream. It saw the
operator's Alt held on `:3` at 18:59:30, inside the minute in which the listener counted nothing:

```
18:59:30,099 [INFO] XKey: released Alt_L on :3 — held 1.5s with no release, the operator's keyboard left the game window (ADR 157)
```

So the keyboard reached the game window. The listener's XRecord context delivered nothing until it
was rebuilt.

The 2026-12-10 session shows the same pattern: two minutes of zero presses with zero injected, then
zero presses with 108 injected at 09:51:51, then the warning. The 2026-12-11 session's first tally
was already the deaf one: zero heard, 51 injected.

## Why the watchdog waits for battle

The watchdog is `_KeyTally.report` in `wingman/input_linux.py`, under the relation marker for
SAF-001.3. It sets `deaf` when an interval heard zero presses and wingman injected at least
`_DEAF_MIN_INJECTED` (5) on that display. The interval is `_TALLY_INTERVAL_S` (60 s). The record
context listens to KeyPress events only.

Outside battle, wingman presses almost no keys on `:3`. It drives the lobby and matchmaking mostly
by clicks, and the watchdog does not count clicks. So a listener that is deaf from the start looks
the same as a quiet lobby until the battle's steering keys arrive. Then up to one more 60 s interval
passes before the warning. The exposure in these six sessions:

| Session start | Session start to warning | First battle to warning |
|---|---|---|
| 2026-12-10 09:48:51 | 3 min 0 s | 36 s |
| 2026-12-11 06:10:53 | 1 min 1 s | 19 s |
| 2026-12-13 00:24:41 | 2 min 1 s | 35 s |
| 2026-12-13 08:58:50 | 4 min 1 s | 65 s |
| 2026-12-13 18:57:25 | 3 min 1 s | 44 s |
| 2026-12-13 23:43:14 | 3 min 0 s | 12 s |

## A lobby click count would not have caught it

The first idea was a lobby-time liveness check that counted wingman's own clicks on `:3`. The deaf
sessions refute it:

- The record context does not take button events, so a click would need a new event class.
- The deaf lobbies had almost no clicks to count. The 18:57 session went from the lobby to
  GAME_STARTING at 18:57:58 with no wingman click, and its first click came at 19:05:49 (a
  click-through after the round). The 08:58 session had none from 08:58 to 09:05, and the 00:24
  session had one.

## Not caused by ADR 240

[ADR 240](../adr/240-the-flight-state-is-carried-forward-on-every-picture-in-shadow.md)'s flight-state
monitor first ran at 18:12:42. The 2026-12-10, 2026-12-11, 00:24 and 08:58 sessions came before it.
The 18:12 session ran the monitor for 45 minutes with no deaf interval.

## Cause: not found

There is no error in the log. The listener registers its keys and reports `observing hotkeys` like
any healthy session. The candidates:

- **Machine load at start.** The 18:57 start fell inside a full `make test` run (the ADR 240
  gate). The 08:58 start fell inside the test run that
  [ADR 238](../adr/238-the-score-popup-is-read-as-events-in-shadow.md) records from 08:41. Against
  this, the 18:07 full test run overlapped the 18:12 session start, which heard keys from the start,
  and no test run of this investigation was under way at the 23:43 start. Load for the 2026-12-10
  and 2026-12-11 starts was not checked.
- **The display's state when the context is created.** A session started by the
  [ADR 202](../adr/202-restart-the-game-every-30-rounds.md) loop attaches its listener while the
  game is still starting on `:3`. Most healthy sessions start the same way, so this alone does not
  explain the fault, and the six starts were not compared with healthy ones on this point.

The fault has been seen before:

- SAF-001.3's rationale records 3 of 21 sessions deaf from the start on 2026-09-26. That finding
  is why the watchdog exists.
- [CR-019-16](../code-review/019-2026-10.md) recorded the `:3` listener deaf from 21:42:32 to
  22:01:42 on 2026-10-15, when the restart itself failed. That bug was fixed. The restart worked
  in all six sessions here.

One clue to the cause: in the deaf sessions the watchdog's disable did not end the recording. Each
restart took 8 s, the 5 s wait for the disable plus the 3 s reconnect after the watchdog shut the
connection down (`display reconnected after 1 attempt(s)`). A recording that is running returns
from a disable at once. So the deaf recording may never have started.

The rate since the evening of 2026-12-05 is 6 of 106 sessions, about 6%. It was 3 of 21 on
2026-09-26.

## Fix: a probe key when the recording starts

Built on 2026-12-14 in `wingman/input_linux.py` (`_probe_recording`, `_send_probe_key`,
`_probe_keycode`). The fault always started with a new recording, so each new recording on the
injection display is tested once, before wingman needs it:

1. The recording's watcher waits up to 3 s for the server's StartOfData reply, which XRecord sends
   when a context is enabled.
2. Unless a key was already heard, wingman presses and releases the highest keycode with no keysym
   bound. That is keycode 248 on `:3`, one of 18 unbound keycodes there, and on a private Xvfb. It
   types nothing, even into the game's chat, and maps to no key the game can bind, yet XRecord
   records the press. It is not counted as a wingman press, so the watchdog still counts only
   wingman's own keys.
3. If the recording hears no key within 2 s, it is deaf, and it is restarted the same way as the
   watchdog's restart.
4. After three unheard probes in a row, the probe stops restarting the listener for the session
   and logs an ERROR. The battle watchdog still runs. A probe that can never be heard must not
   restart the listener every few seconds forever.

The operator's display is never probed: keys pressed there land in whatever the operator is using.
Replay and capture runs turn the nested lane off, so a gate run probes nothing. SAF-001.3 is
unchanged. The probe is a press wingman injected and the listener did not hear, and the restart
follows within the same check.

The log line per recording:

```
XKey[:3]: heard its probe key (keycode 248) 0.0s after the recording was set up - the listener hears keys (SAF-001.3, Anomaly 024)
XKey[:3]: did not hear its probe key (keycode 248) within 2s; the recording had started - the listener is deaf; restarting it (SAF-001 takeover path, Anomaly 024, probe miss 1 of 3)
```

The deaf line says whether the recording `had started` or `never reported starting`. That tests
the clue above at the next deaf start.

With the probe, a deaf start is found within about 5 s of the listener starting, and the restart
takes about 8 s more, all in the lobby. Before, the deaf start lasted 1 to 4 minutes, into the
first battle.

Tests in `tests/test_input_linux.py`:

- The probe key is the highest unbound keycode.
- The probe is a press and a release that is not counted as wingman's.
- A send that fails is not judged.
- A recording deaf from its start is restarted with no wingman keys pressed, and the new recording
  is kept.
- A recording that hears its probe is kept.
- A recording that never reports starting is restarted.
- The probe stops after three misses.
- The operator's display is never probed.

On a private Xvfb, a real listener heard its probe key at once.

Not done:

- **A blind restart at the first GAME_STARTING.** It does not detect the fault, and it leaves the
  lobby before the first match deaf.
- **A 10 s battle watchdog.** With every recording probed, battle starts with a listener that
  hears.

Validation: at each session start the `:3` probe line appears. After a probe miss, the next
recording's probe is heard. No battle watchdog warning comes at a session start. The ADR 202 loop
picks up the change at its next relaunch.

## Operator workaround

If Enter in the game window does nothing early in a session, look for the `XKey[:3]` probe line
or `XKey: display reconnected … hotkeys active again` in `wingman.log`, and press Enter again after
it. With the fix, the listener comes back within about 15 s of the session start. Without it, it
came back within about a minute of wingman's first steering keys in battle.
