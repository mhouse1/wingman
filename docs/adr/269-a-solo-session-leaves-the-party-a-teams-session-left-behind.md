# ADR 269 — A Solo Session Leaves the Party a Team's Session Left Behind

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Accepted | 2026-12-25 | 1.10.0          |

Operator, 2026-12-25: "a previous team session left r3 in a team, so clicking the PLAY / READY button
prevents r3 from running, we need to fix it by detecting this and clicking the red x to leave team so it can
run solo".

Extends [ADR 256](256-each-teams-leader-invites-its-member-from-each-solo-lobby.md), whose consequence "a party
can outlive both games … D13 does not leave it" this ends for a solo session.

## Decision

- **D1. A session started for no team looks at its first lobby.** PLAY there means there is no party, and the
  look is over. READY, or WAITING once readied, means there is one, and neither is clicked or taken for
  matchmaking until the PARTY panel has been read.
- **D2. It leaves only a party that lists another of our accounts**, by `teams.names`. A friend's party is kept.
  Three reads must find none of ours before it counts as a friend's, because one misread name would leave the
  session stuck. Ten unread panels let READY go.
- **D3. It leaves by the red X** in the bar right under INVITE TO PARTY, looked for only in the 7% of the
  screen below those words, then by LEAVE if the game asks. The lobby scan then finds PLAY and flies.
- **D4. Three failed tries end it.** The 15-minute rule (`stall_recovery.squad_no_battle_s`) then applies as
  before. A trip stops at once when the operator takes the lobby, and does not start again: what party the
  account has then is the operator's.

It is a lobby errand (`wingman/old_party.py`), so the guards, the 45 s ESC and a pending stop treat it as they
do an invite.

## Evidence

`make r3` on VEDA, 2026-12-25. Team alpha's leader had closed its game, and its party still held acct3:

```
19:09:33 Lobby quick-scan: READY detected (text='READY') — clicking
19:09:55 READY still visible after 6 reads in GAME_STARTING — the match never started
19:09:59 READY crop reads UNREADY (text='WAITINGCLICKTOUNREADY') — already ready
```

This went round every 21 to 25 s until the session was ended at 19:12.

## Consequences

- A party that is ours is left about one panel read and one click after the lobby shows.
- An account that is not in `teams.names` is not known as ours, and a party with it is kept.
- A team's seat still in another team's party is not covered: acct3 started for charlie while in alpha's old
  party keeps ADR 256's behaviour.
- The leader's account, started solo, leaves its old party the same way.

## Validation

1. **Tests (met).** `tests/test_old_party.py`: the trip, the errand and which sessions have it. With the real
   OCR models it reads MOBIUS0 and the entry off the lobby above, and the red X is found at y 300 of 1200.
2. **Live (met on VEDA, 2026-12-25).** A solo `r3` started in the old party left it on the first try, 4.4 s
   after seeing it, and its round started:

   ```
   19:31:23,689 OLD PARTY: this session flies solo, and its account is still in a party with … — leaving it
   19:31:25,797 Clicking STALL_MULTI_PLAYER at (1731, 300)
   19:31:26,541 Clicking LEAVE at (1131, 600)
   19:31:28,042 OLD PARTY: left the party — it was with …, by LEAVE
   19:31:28,929 Lobby quick-scan: PLAY detected — clicking
   19:32:33,014 Game state: GAME_STARTING → GAME_BATTLE
   ```
