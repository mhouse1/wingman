# ADR 275 — A Team Is Whole When Its Own Seats Are in the Party

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

[ADR 267](267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md) D2 counts a team
of three by the PARTY header, PARTY (3/5). The header counts guests too. On 2026-12-26 two guests were in team
delta's party, and the leader took it for whole and stopped inviting its third seat
([Anomaly 034](../anomaly/034-the-third-machines-desktop-stopped-drawing-and-guests-hid-the-missing-seat.md)).
This replaces the header's count in ADR 267 D2 and D3. The rest of ADR 267 stands.

## Decision

- **D1. The seats are counted by name.** In a team of three or more, each seat reads the names in the PARTY panel and
  counts itself and the other seats it finds. READY is held, and the leader goes on inviting, until all are there.
- **D2. A guest is left alone.** It takes no seat, and wingman does not remove it.
- **D3. Every seat needs every name.** They are in `teams.names` of its own `config.local.yaml`. A seat that lacks one
  counts heads, as before, and logs a warning at its start.
- **D4. A team of two is unchanged.** It has no count: READY alone tells it that somebody joined.

## Consequences

- **A name that never reads would hold the team on the ground,** where the header's count would not have. In 160
  saved lobby pictures from the three machines, 108 showed the panel, and each name of ours that was drawn in it read
  right. The 52 others were covered by a dialog or showed another screen.
  [ADR 262](262-a-teams-seat-that-waits-alone-for-15-minutes-raises-an-alarm.md)'s alarm still sounds after 15 minutes.
- With guests in the party and a seat missing, the team waits. It used to fly short.
- One read of the panel gives the header and the names, 1.5 to 1.8 s on VEDA.

## Validation

1. `tests/test_teams_of_three.py`: guests there from the start, one who joins during the wait, and a full party. Its
   slow test reads a real party of four, whole for delta and one seat short for epsilon.
2. **Live, open.** Delta with a guest in its party goes on inviting the seat that is missing.
