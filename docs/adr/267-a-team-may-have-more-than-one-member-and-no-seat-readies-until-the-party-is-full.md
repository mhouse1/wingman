# ADR 267 — A Team May Have More Than One Member, and No Seat Readies Until the Party Is Full

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

Operator, 2026-12-25: "now we need to add a 3rd system […] and delta team which runs 'make r' , r2, r3 a
3 member team".

Operator, 2026-12-26: "implement team Epsilon made up of r1 on veda, r4 on impulse, r3 on" the third system.

Operator, 2026-12-28: "implement team foxtrot with R on veda, R4 on impulse, R2 on" the third system.

| Team | Leader, on VEDA | Member on Impulse | Member on the third machine |
|------|-----------------|-------------------|-----------------------------|
| delta | `make r` (acct1) | `make r2` (acct2) | `make r3` (acct3) |
| epsilon | `make r1` (main) | `make r4` (acct4, Dan) | `make r3` (acct3) |
| foxtrot | `make r` (acct1) | `make r4` (acct4, Dan) | `make r2` (acct2) |

Extends [ADR 256](256-each-teams-leader-invites-its-member-from-each-solo-lobby.md) (how a party forms),
[ADR 258](258-each-round-records-its-team-seat-and-party-and-a-report-pairs-the-seats.md) (which rounds
were one) and
[ADR 259](259-the-dashboard-ranks-the-teams-by-the-score-of-the-rounds-they-flew-together.md) (the
standings). For a team of two their decisions stand, and nothing it does in the lobby changes.

## Decision

- **D1. The roster names each member and its machine.** `members` maps an account to the fleet peer it
  flies on: `delta: {leader: acct1, members: {acct2: <peer>, acct3: <other peer>}}`. `member: acct3` still
  means one member on the only peer there is. A machine flies one seat.
- **D2. In a team of three or more, every seat holds READY until the PARTY header counts them all.** PLAY
  turns to READY as soon as one member has joined, so READY alone would let two fly without the third.
  Each time the lobby scan finds READY, the seat reads the header, PARTY (2/5), and clicks only at the
  team's size.
- **D3. The leader invites from the party's lobby too.** One trip to INVITE PLAYERS invites every member
  that is not in the party yet, by the names in the PARTY panel. The rows are read once, and each member
  after the first has its row read again just before its click: a friend coming online moves the list. A
  try has succeeded only when the header counts everyone. Otherwise the next is due after
  `retry_after_s`, and a member's invite that went a whole join wait unanswered is sent again
  (ADR 256 D4, [Anomaly 033](../anomaly/033-team-deltas-third-seat-lost-its-invite-and-the-leader-waited-for-it-without-end.md)).
- **D4. A header that will not read does not stall the team.** After 10 unread headers in a row the seat
  lets READY go and logs it. Five failed tries in a row let READY go as they do PLAY (ADR 256 D9).
- **D5. READY held on purpose is a kept lobby.** The liveness guard, the startup watchdog and the 45 s ESC
  leave it alone, the squad clock that leaves a party with no battle starts over, and
  [ADR 262](262-a-teams-seat-that-waits-alone-for-15-minutes-raises-an-alarm.md)'s alarm counts it.
- **D6. `make delta`, `make epsilon` and `make foxtrot` check every machine before they start any.** Each peer must be free and must seat the
  same accounts as the machine that starts the team: a member that knows of two seats would ready too
  early, and one that knows another leader would reject the invite. Every machine, the leader's too, must
  have a Proton build it can run and its account's game folder, where its own `make` looks for them.
  Otherwise the members before it start and then wait for a leader that never comes. If a member does not start, no leader
  does, and the message names the members already flying. They are not stopped.
- **D7. A round counts for the team only with every seat's record.** Each seat of a team larger than two
  tags its rounds `seats`. The report and the ingest join each member's round to the leader's, and a round
  short of a seat is left out and says so. The standings show the added-up score, and rank and judge the
  teams by score a seat: three scores add up to more than two.

## Consequences

- **A seat that leaves after the others are ready is not waited for.** When a member's game closes for its
  session cycle ([ADR 202](202-restart-the-game-every-30-rounds.md)) after the party was full, the match
  starts with those left. The next lobby holds READY and the leader invites it back.
- **One seat that stops holds the whole team on the ground**, as in a team of two. Every seat raises ADR
  262's alarm after 15 minutes.
- Reading the header costs one OCR read of the panel per scan while READY shows, and only in a team of
  three or more: 1.1 to 1.5 s on VEDA with a battle running (2026-12-25).
- A machine's code must know `members` before its roster uses it, or its sessions stop at startup.
  [Job Aid 015](../job-aids/015-provision-a-wingman-machine.md) gives the order.
- **Epsilon's Dan is found by reading his name,** as a boxed name is by its squares. In 299 rows of 40
  captured pages, plain names less their tag read right but for slips on digits, which his has none of. He was
  on none of those pages, and read right on the first live one (Validation 5). In the PARTY panel he read right in all four pictures found, one of them with acct3
  beside him. An unread name costs one try: the next is due after `retry_after_s`.
- Epsilon seats R4 on Impulse, which R4's rule had left to VEDA
  ([ADR 271](271-the-launcher-finishes-sessions-follows-logs-and-shows-each-setting-as-it-stands.md) D6).
- The view behind the team panels keeps one row a round. It gives the members' mean score, their jets
  together and the tags they share.

## Alternatives considered

- **Let READY go after a time with whoever is there.** Rejected: ADR 256 D9 has a seat wait for its team,
  and a team that sometimes flies short cannot be compared with one that never does.
- **Have the leader alone hold READY.** The match cannot start without it, so the members' clicks would do
  no harm. Rejected: a member that has readied shows UNREADY, waits in matchmaking's state, and its guards
  then count a wait that wingman chose.
- **One trip for each member.** Simpler, but each trip ends in its own wait of up to 90 s, and the second
  member would wait through the first one's.

## Validation

1. `tests/test_teams_of_three.py`: the seats, one trip for two members, a list that moves, a party's lobby
   with one missing, and READY held and let go. Its slow tests read our accounts off two real lobbies.
2. `tests/test_team_cli.py`: the checks on every machine before any start, and a second member that fails.
3. `tests/test_team_rounds.py`, `tests/test_team_standings.py`: rounds of three, and the ranking a seat. On
   2026-12-25 the new `team_rounds` view gave the same 156 rows as the old one over VEDA's rounds.
4. Live, in part (2026-12-26): `make delta` on three machines held READY at 2 of 3 from 04:25 while the third seat was
   missing (Anomaly 033). Started again, it had all three at 04:39:55, and the leader clicked READY only then
   (04:39:56). Outstanding: `make team-report TEAM=delta` shows whole rounds.
5. Epsilon live, in part (2026-12-26): one trip invited both, and the page read `'DAN' online`. acct3 took its
   invite at 09:23:30 and held READY at 2 of 3, Dan took his at 09:23:33, and the leader clicked READY at
   09:23:37. All three were in battle between 09:24:47 and 09:24:49. `make team-report TEAM=epsilon`
   then paired all six rounds the three flew together.
