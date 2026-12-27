# ADR 270 — A Stop in Matchmaking Leaves the Queue Before It Closes the Game

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

Operator, 2026-12-25: "i clicked finish round, while r4 was already waiting, if i didnt fly r4 again just now
it would have flew an round unattended while r4 was off, we need to update the 'Finish round' feature to
unclick waiting so it is in lobby for a clean exit".

Extends [ADR 094](094-finish-round-then-exit-hotkey.md), whose stop took GAME_WAITING and GAME_STARTING for
states with nothing to protect.

## Decision

A stop that is asked for while the account is queued takes it out of the queue, and only then closes the
game. It holds for every stop that waits for a round: Finish round in the launcher, `make finish`, `z`, and
ADR 202's own stop at the end of a cycle.

| The lobby's button | What the stop does |
|---|---|
| CANCEL (searching for a match) | Clicks it, and waits |
| WAITING, CLICK TO UNREADY (a party short of a ready seat) | Clicks it, and waits |
| PLAY or READY | Closes the game once the button has stayed for 3 s |
| None: the match has been found | Flies that round, then closes the game in the lobby after it |

- **3 s**, because PLAY stays on screen for up to 2.3 s after wingman has clicked it.
- **One click in 5 s at most.** The same button joins the queue again.
- **Nothing is clicked while the operator holds the lobby** (SAF-001.5). The stop waits for them.
- **300 s at most.** Then the game is closed as before, with a warning that the account may still be put in a
  match. GAME_STARTING gives up after 150 s, so a match that was found has begun by then.
- **In the lobby the stop takes one tick more**, for one look at the button.
- While a stop is pending, GAME_WAITING does not click a PLAY it finds on screen: that would queue again.

`wingman/leave_queue.py` holds the rule. The main loop asks it last, through `LobbyErrands.delays_stop`.

## Consequences

- An account is no longer signed out with a match on its way. In the logs kept on VEDA, 62 of 122 such stops
  came in GAME_WAITING or GAME_STARTING.
- A stop in matchmaking takes about 6 s instead of 1.5 s, or a whole round when the match was found first.
  `z` cannot take the stop back until that round has begun. Carry on in the launcher can.
- Stop now, Backspace and the guards are unchanged. Stop now is for closing the game whatever it is doing.
- Each seat of a team leaves for itself, so a team's finish may take a second click on the party's button.

## Evidence

R4 on VEDA, 2026-12-25. The game was closed 1 s after the request and 11.5 s after PLAY, still queued:

```
21:02:14,633 Clicking PLAY at (1709, 1100)
21:02:17,146 Game state: GAME_WAITING → GAME_STARTING
21:02:25,079 SESSION CONTROL: finish requested from the launcher (Design 024)
21:02:26,138 FINISH ROUND: stopping in GAME_STARTING — no round in progress (ADR 094)
21:02:26,821 Game shutdown: Metalstorm.exe closed
```

## Validation

1. **Tests (met).** `tests/test_leave_queue.py`: each row of the table, a PLAY clicked just before the stop, a
   click that does nothing, the operator's lobby, a stop taken back, and the four buttons read off real
   screens with the real OCR models.
2. **Live, open.** Finish round while R4 searches logs `the lobby reads CANCEL`, then `Clicking CANCEL`, then
   `out of the queue, PLAY on screen`, and the account is in no round when it next signs in.
   Seen in part on 2026-12-26: `z` in GAME_STARTING at 01:52:38 waited, PLAY came at 01:52:42, and the game
   closed from the lobby at 01:52:46. No look read CANCEL, so the click itself is still to be seen.
3. **Live, open.** Finish round after the match has been found logs `the match has been found`, and the round
   is flown to its end.
4. **Live, open.** A team's finish in matchmaking, every seat.
