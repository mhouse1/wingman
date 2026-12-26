# Performance 017 — Team Sessions, Paired Round by Round

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

The baseline for
[ADR 258](../adr/258-each-round-records-its-team-seat-and-party-and-a-report-pairs-the-seats.md)
([Action Item 008](../action-item/008-analysis-performance.md)). Every figure comes from
`make team-report`. Times are local.

## 1. The baseline

Every round two seats flew together up to 22:17 on 2026-12-23, all tagged from their logs:

| Team session | Pairs | Leader | Score (SD) | Member | Score (SD) | Team |
|--------------|-------|--------|------------|--------|------------|------|
| Bravo, 20:10 to 21:42 | 14 | YF-23, VEDA | 772 (354) | SU-33, Impulse | 186 (200) | 958 |
| Alpha, 22:03 | 2 | SU-34, VEDA | 432 (95) | F-5, Impulse | 260 (85) | 692 |
| Alpha, 19:29 | 5 | SU-34, VEDA | 237 (197) | F-5, Impulse | 35 (65) | 272 |

Bravo's interval rests on two sessions a seat, so it is the range of the session means and not a 95%
interval: 663 to 881 for the leader, 92 to 256 for the member.

| Bravo, a round | Leader | Member |
|----------------|--------|--------|
| Kills / deaths / assists | 4.00 / 4.29 / 2.57 | 0.64 / 4.71 / 1.57 |
| Warning read, p50 of each session | 0.29 and 0.30 s | 1.97 and 1.83 s |
| Warning to flares, p50 | 0.31 and 0.31 s | 1.98 and 1.84 s |
| Late ticks | 5% and 5% | 49% and 37% |
| Warnings read | 17.1 | 7.2 |
| Deaths wingman saw | 4.21 | 2.43 |
| Deaths with missiles aboard, by cause: enemy fire, terrain, contested, unclassified | 1.57, 0.50, 1.71, 0.00 | 0.14, 0.36, 0.00, 1.93 |

## 2. What the report answers that the hand count could not

| Question | By hand | The report |
|----------|---------|------------|
| Which rounds are a team's | Paired by eye from start times | Tagged on each round, and paired by rule |
| The member's solo baseline, SU-33 on Impulse | 194 over 55 rounds | 192 over 38 rounds. The other 17 (mean 198) were flown in someone else's party |
| Is the member worse in the team than alone | "Level" | No change shown: 7 points lower, over 2 and 3 sessions |
| Did the sessions fly the same code | Not checked | Yes. The trial shares changed between the first sessions and the second |
| Alpha's rounds together | Not counted | 7 |

No figure in the action item's table changed.

## 3. Findings about the flying

Written down, not acted on: this work changes what wingman records.

- **The member misses half its own deaths (measured).** The game counted 4.71 a round and wingman
  saw 2.43. The leader saw 4.21 of 4.29. Whatever follows from a death (the restart, the cause) did
  not happen for the rest.
- **The member reads fewer than half the leader's warnings a round (measured), 7.2 against 17.1**,
  and takes six times as long to read each. Its unclassified deaths (1.93 a round, against none for
  the leader) fit warnings it never read (inferred): a death is put down to enemy fire only after a
  confirmed warning.
- **Whether this is the machine, the jet or the account is not known.** The seats never shared any
  of the three.

## 4. The gaps, ranked by what they would change

| # | Missing | Would come from | Serves | State |
|---|---------|-----------------|--------|-------|
| 1 | Whether a round was flown in a party | The lobby button | 1, 3 | Closed (D1) |
| 2 | The team and seat | The roster, as the session starts | 1, 3 | Closed (D2) |
| 3 | The same account, jet and host in the other seat, or solo | Flights, not code: the seats' machines swapped | 2, 3 | Open |
| 4 | Deaths by cause for each round | The stats tracker | 2 | Closed (D3), for rounds from now on |
| 5 | Why the kills differ: chase scans, lock time, terrain query time | ADR 252 D1's session figures | 2 | Open, with ADR 252 |
| 6 | Tick, OCR and warning times for each round | The performance tracker, per round | 2 | Open. It matters only in a session that mixes paired and unpaired rounds |
| 7 | A crashed seat's rounds | Its log | 1 | Open. They are listed on the partner's side |
| 8 | Who else is in the party | The PARTY header at READY | 1 | Open |

## 5. Live sessions on the recorded tags

| Session | Rounds paired | Not paired | Hand check | Result |
|---------|---------------|------------|------------|--------|
