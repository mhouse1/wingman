# ADR 246 — A far target on a short-range weapon switches to the long-range rack

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-20 | 1.10.0          |

## Decision

Operator, 2026-12-20: "wingman should track if its using short or long range weapons and
auto switch to long range weapon if target is more than 2km away". ADR 180 read the
selected weapon by name so that "range rules can tell them apart later"; this is that rule.

- **D1. Each weapon class has a range.** `weapon.classes.<class>.range` is `short` or
  `long`: radar is long, heat-seeking and rockets are short. The name reader carries it on
  `SelectedWeapon.reach`, and the existing line says it: `Weapon selected: 'R-77 Adder' ->
  radar (tap, long range)`. The classes gain the names the logs held unclassed (AIM-54
  Phoenix, Meteor, AIM-7 Sparrow, Super 530D and R.530, Skyflash, PL-15, PL-11, SD-10,
  R-27R Alamo, R-24R Apex, AIM-4 Falcon; IRIS-T, R-73 and R-74 Archer, R.550 Magic,
  AIM-132 ASRAAM, R-60 Aphid, Red Top, PL-9).
- **D2. An exact word wins over a similar one.** `classify` looks for a word found in the
  name in every class before any fuzzy match. Before, misreads of "AIM-132 ASRAAM" ("AlM-132
  ASRAAM", 29 spellings in the logs) were radar: "ASRAAM" is 0.83 like radar's "AMRAAM".
  That would have made the Tornado's short-range rack long range.
- **D3. Each jet's racks are remembered** (`wingman/weapon_range.py`). The HUD names only
  the selected rack, so the other rack is known only from an earlier read of it. The pursuit
  tracks which rack is selected (`rack_id`). A weapon read taken at least `settle_s` (3 s)
  after a switch is recorded as that rack's weapon on the jet on record, for the session.
  Each change is logged: `WEAPONRANGE: using the long-range R-77 Adder (primary rack, SU-30
  STRIKE FLANKER)`.
- **D4. The switch.** At each pursuit engage cycle, SWITCH_WEAPON is pressed once when all
  of these hold:
  - the selected weapon, read after `settle_s`, is short range, and its count is above 0;
  - the tracked nameplate reads `min_km` (2.0 km) or more on `confirm_reads` (2) readings
    in a row, the gun gate's own reading (`target_range.py`). No fresh reading starts the
    count again;
  - the other rack was last read holding a long-range weapon on this jet, and is not known
    empty.

  The line is `Controller: pursue_and_engage — target at 3.4 km on the short-range R-73
  Archer; the primary rack holds the long-range R-77 Adder, switching to the primary`. It
  shares the empty rule's press and bookkeeping (`rack_id`, `_eject_weapon_switched`,
  `switched_at`), so the two rules agree on which rack is selected.
- **D5. A rack is known empty** until a confirmed rearm (`RESUPPLY: confirmed`) clears all
  racks, in three cases:
  - the empty rule switched away from it;
  - the pursuit started on the secondary, because whatever selected the secondary did so
    when the primary ran out;
  - a range switch onto it read 0 for `empty_reads` (3) cycles before any count. That case
    also switches straight back.

  A range switch whose rack then reads as a short-range weapon stops range switching for
  the rest of that pursuit.
- **D6. One direction only.** Nothing switches back to the short-range weapon when the
  target closes, because the operator asked only for the switch to long range.
  `weapon.long_range_switch.enabled: false` turns the switch off; the range in the
  `Weapon selected` line stays.

No A/B trial: the operator asked for this rule.

## Consequences

- The main case is the rearm. Wingman keeps the spawn weapon until it is empty (ADR 144),
  and on most jets that is the long-range primary. Then it flies on the short-range
  secondary, and a rearm refills both racks without the HUD showing the primary. Of 426
  confirmed rearms in the logs of 2026-12-10 to 12-20, 178 came with the secondary selected.
  From now on, the first far target after such a rearm puts the primary back.
- With a long-range rack selected, the short-range rack is used only once the long-range
  one runs out (the empty rule), whatever the range.
- A jet's other rack is unknown until it has been selected once with its name read. So the
  first life on a new jet cannot switch until its primary has run out. That is logged once
  per pursuit: `WEAPONRANGE: … no switch, the secondary rack is not read yet on this jet`.
- A jet name read differently on another round is a new jet, and its racks are learnt again.
- The range comes from the gun gate's reader, so `pursuit_mode.gun_on_centre: false` or
  `gun_max_range_km: 0` leaves no range, and no switch.
- `tests/size_ratchet.json` is unchanged: the controller's edits are net zero lines in
  `__init__`, `pursue_and_engage`, `_run` and `Controller`.

## Evidence

Weapons read per jet and rack in the session logs to 2026-12-20 (rack from the switch lines
before each `Weapon selected:` line, most frequent name first):

| Jet | Primary | Secondary |
|---|---|---|
| SU-30 Strike Flanker | R-77 Adder (long) | R-73 Archer (short) |
| SU-57 Felon, SU-47 Berkut | R-77 / R-77M Adder (long) | R-74 Archer (short) |
| F/A-18F Super Hornet, F-22 | AIM-120 AMRAAM (long) | AIM-9M / AIM-9X (short) |
| Typhoon, KF-21, Gripen | Meteor (long) | IRIS-T (short) |
| Mirage 2000, Mirage F1 | Super 530D, R.530 (long) | R.550 Magic (short) |
| F-15, JA37 | AIM-7 Sparrow (long) | AIM-9M (short) |
| Tornado ADV | Skyflash (long) | AIM-132 ASRAAM (short) |
| J-10 | PL-11 (long) | PL-8 (short) |
| A-4, F-100 | AIM-9M (short) | Zuni / Hydra rocket pod (short) |

Range readings are frequent enough for two in a row (`GUNRANGE:` lines, gap between
readings of a picture):

| Session log | Readings | 2 km or more | Gap p50 | Gap p90 |
|---|---|---|---|---|
| 2026-12-20 15:15 | 2,096 | 1,811 | 0.22 s | 0.62 s |
| 2026-12-20 14:34 | 4,731 | 4,199 | 0.21 s | 0.58 s |
| 2026-12-20 12:58 | 8,242 | 7,430 | 0.22 s | 0.62 s |
| 2026-12-19 21:49 | 8,624 | 7,502 | 0.21 s | 0.65 s |

## Validation

- [ ] Live: `Weapon selected: … (tap, long range)` and `(tap, short range)` lines, and
      `WEAPONRANGE: using the …` lines naming the right rack for each jet flown.
- [ ] Live: after a `RESUPPLY: confirmed` on the secondary, `target at … km on the
      short-range …, switching to the primary`, then the primary's count falling.
- [ ] Live: no `read 0 after the range switch` and no `no more range switches` warning in
      a session; each one is a wrong rack memory to look at.
- [ ] Live: no second SWITCH_WEAPON press within `settle_s` of a range switch.
- [ ] `tests/test_weapon_range.py`, `tests/test_weapon_name.py` and
      `tests/test_size_ratchet.py` green in `make test`.
