# ADR 212 — The Mission Start Key Moves From `u` to Home

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-08 | 1.10.0          |

The operator suspects that, while flying by hand, they hit `u` by accident and lose the aircraft to
wingman (operator, 2026-12-08). In `GAME_BATTLE_MANUAL`, `u` (`MISSION_J20_KEY`) is the handback key
(SAF-001.4): it ends the Enter hold, forces `GAME_BATTLE` and starts the mission. `u` sits between
the `i` and `j` flight keys, so the finger that flies the aircraft is one row from it.

## Decision

- **D1. The start key is Home.** `MISSION_J20_KEY` is `'home'`. It keeps every job `u` had: it starts
  the configured mission (ADR 145), it hands the aircraft back from `GAME_BATTLE_MANUAL` (SAF-001.4),
  and it forces `GAME_BATTLE` out of a wedged state. Home pairs with End (`CANCEL_MISSION_KEY`), is
  no game control, and is far from `i`/`j`/`k`/`l`, the arrows and the left-hand weapon keys. It types
  nothing into the party chat, which ADR 200 had to guard `u` against.
- **D2. Not `z`.** The operator first asked for `z`. `z` is `FINISH_ROUND_THEN_EXIT` (ADR 094), and in
  matchmaking it exits wingman and closes the game at once. The operator chose Home over moving the
  exit key (2026-12-08).
- **D3. The game's `u` keeps its own name.** `u` is the game's Good Luck emote. The legacy
  `starting_signal: good_luck` loop (off by default since ADR 189) still taps it, now as
  `GOOD_LUCK_EMOTE_KEY`. `INJECTABLE_KEYS` lists the emote key in place of `MISSION_J20_KEY`, so SAF-007
  still releases it at exit and Home is never filtered as wingman's own keystroke on the nested display.
- **D4. The echo carve-outs stay.** `main.py` still declares the start key handback and echo-safe on the
  injection display (SAF-001, 2026-09-01). With Home they are no-ops, because wingman never presses
  Home. They are kept so a later rebind to an injected key does not silently drop the operator's press.
- **D5. `AUTO_MISSION_KEY` (`n`) is unchanged.** It is also a handback key in manual and sits below `j`.
  It is out of this decision's scope; see Consequences.

## Consequences

- The operator presses Home, not `u`, to start a mission or take the aircraft back. README, the setup
  job aid (001), the missions guide and SAF-001's text say so.
- A slip of the flying hand onto `u` now sends the game's Good Luck emote and nothing else.
- `n` can still hand the aircraft back by accident. If the log below recurs with `n`, move it too.
- `tests/test_keybindings.py::test_the_start_key_is_not_a_typing_key` fails if the start key is ever a
  character key again.

## Evidence

The one handback in the 2026-12-08 logs (`logs/wingman_20261208_052856.log`), consistent with a slip:

```
02:18:59,504 Controller: maneuver key 'enter' pressed - entering GAME_BATTLE_MANUAL (manual takeover) [source=':3' (nested, game focused) mods=none]
02:19:28,263 Controller: auto-mission key — returning control to wingman (leaving GAME_BATTLE_MANUAL)
02:19:40,595 Controller: maneuver key 'enter' pressed - entering GAME_BATTLE_MANUAL (manual takeover) [source=':3' (nested, game focused) mods=none]
```

The operator took the aircraft 29 s into a takeover's flight and pressed Enter again 12 s after the
handback, the pattern of an unwanted return of control. The handback line does not name the key, so
`u` and `n` cannot be told apart from this log.

## Validation

1. `make test` passes with the rebound key.
2. Live: in a session with a manual takeover, Home hands the aircraft back
   (`auto-mission key — returning control to wingman`), and `u` in manual changes nothing.
3. Live: no unrequested `returning control to wingman` line in manual flight over the next sessions.

## References

- [ADR 094](094-finish-round-then-exit-hotkey.md): `z`, finish the round then exit
- [ADR 145](145-mission-jas39-cloak-and-u-launches-the-configured-mission.md): the start key launches the configured mission
- [ADR 189](189-the-match-start-is-read-off-the-hud-not-the-good-luck-emote.md): the HUD start signal, no `u` press
- [ADR 200](200-no-hud-no-start-key-and-no-pursuit.md): a start key without a HUD does not fly
- SAF-001: [docs/requirements/001-safety.md](../requirements/001-safety.md)
