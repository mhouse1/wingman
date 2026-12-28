# ADR 277 — One hold lets go three missiles, or two at half health

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-28 | 1.10.0          |

## Decision

With `q` held (ADR 276) the YF-23 emptied its six-missile rack at one target in 6 to 8 s.
Operator, 2026-12-28: "limit it to 3 missiles per hold if enemy health is 100% and 2
missiles if health is 50%".

- **D1. The limit.** One hold lets go `shots` (3) missiles, or `shots_half` (2) at a target
  with half its health or less. Between half and full it is 3. Both are keys of the
  ability's row, and a row without them has no limit.
- **D2. The health is the bar under the nameplate,** as last read before the hold's first
  shot, up to 5 s old. The first hit does not lower the limit of a hold under way. Health
  that could not be read counts as full.
- **D3. No missile goes over.** The count is read every 1.5 s and missiles leave 1.0 to
  1.2 s apart, so stopping when the count shows three gone is too late. Each 0.7 s of
  taps that the count cannot show yet is taken as a missile gone. The last missile
  therefore waits for a count.
- **D4. Only `f` waits.** `q` stays down for the seconds ADR 276 gives the last shot. After
  the release, and in any flying without a hold, wingman fires as before.

`wingman/target_health.py` reads the bar, on the range reader's thread.
`ShotHold.may_fire` keeps the limit, and `Controller.fire_active_weapon` asks it through
`shot_gate`. A hold that has ended for any reason limits nothing.

## Consequences

- A full rack of six is two holds at full-health targets, about 8 s of cooldown apart.
- The third missile leaves a median 3.2 s after the first in simulation, against 2.4 s
  with no limit.
- During the cooldown wingman still taps `f` with the target locked, so more than three
  missiles can go at one target over several holds and the time between them.
- A count misread high (22 for 2) hides a shot fired in the same 1.5 s, and one more
  missile could go. It was seen once in 17 minutes.

## Evidence

- **The bar.** It is solid `(64, 64, 64)` with the health in `(88, 105, 255)` BGR. On 1,868
  nameplates the tracker picked from pursuit pictures and the operator's demonstrations,
  the reader gave a value for 1,440 (77%). A random 28 of those were all right by eye. The
  rest had something over the bar, or a point between two labels, and read nothing.
  Median cost 0.55 ms.
- **The gap between launches.** The panel in the black-box pictures of the hold of
  03:09:02 read 4/6 at 06.26, 3/6 at 07.09, 2/6 at 07.96, 1/6 at 08.65 and 0/6 at 10.05.
- **The age of a count.** A read took 0.47 s at the median and 0.86 s at the 99th
  percentile over that session. The count of 03:07:21 could not be read at all.

## Validation

- [x] `tests/test_shot_limit.py`: exactly 3 or 2 missiles over 720 combinations of health,
  tap rate, launch gap and read delay, and with counts that cannot be read; the bar on
  the game's own nameplates.
- [ ] Live, YF-23: `3 missiles gone at a target with 100% health, no more this hold`, the
  same with 2 at half health or less, and no hold with more.
- [ ] Score a round against the unlimited holds of 2026-12-28 and the rounds before ADR
  276, over four sessions or more.
