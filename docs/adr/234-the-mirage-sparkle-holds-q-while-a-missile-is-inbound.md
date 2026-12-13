# ADR 234 — The Mirage sparkle holds q while a missile is inbound

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-11 | 1.10.0          |

## Decision

Operator, 2026-12-11, on the `v` screenshots of 18:18:26 to 18:19:20 (the Mirage 2000;
the glyph is a crescent with three sparkles): "the special weapon for this icon should
only activate when incoming missile is detected and it should be held down until
incoming missile is no longer detected".

- **D1. A new trigger, `hold_while_incoming`.**
  - When it starts: an INCOMING alert, with the icon READY (ADR 173).
    - LOCK WARNING alone starts nothing. ADR 201 already treats it as a lock, not a
      missile in the air.
    - The alert lasts until the warning has gone (D2), so an icon that comes READY
      halfway through a missile's flight is still held.
  - What it does: `q` goes down and stays down.
  - When the controller lets go, on the first of:
    - the warning gone (D2);
    - `hold_max_s` (30 s);
    - manual takeover (SAF-001);
    - leaving battle;
    - exit;
    - the flight writers' stop.

  These early releases are ADR 203's hold, reused through
  `Controller.hold_special_weapon`.
- **D2. "No longer detected" means two passes in a row.** The incoming detector runs
  one pass a tick, about every 1.5 s, and writes when it last saw the warning. The
  warning has gone once `special_weapon.incoming_clear_passes` (2) passes in a row have
  started after that sighting. Passes are counted, not seconds, because one pass now
  and then misses the warning in the middle of an alert (Evidence). Two in a row is
  the rule the fuel reading and the READY ring already use. Any warning the detector
  sees keeps the hold down, LOCK WARNING included: the flare roll counts the same
  sightings (ADR 184).
- **D3. The ability gets its own row.** `special_weapon.abilities.sparkle_swirl` has the
  glyph and `trigger: hold_while_incoming`. Any jet that draws the glyph gets the hold.
  The row is named for the glyph, not the jet: `other_mirage_2000.png` shows that a
  Mirage 2000 can carry another ability.
- **D4. One plan for every hold.** `special_weapon.special_hold_plan` says what each
  hold trigger holds until: fuel empty (ADR 203), its length (ADR 207), or the warning
  gone (D2). The three per-trigger helpers leave `AmmoEventsHandler`, which ends 13
  lines under its size ratchet (ADR 229) instead of 67 over.

## Consequences

- No more `q` on READY alone. Under `unknown_trigger: ready` the Mirage tapped `q` 20
  times in 3.5 min, each a 0.1 s tap that spent the ability for about 6 s.
- With the glyph named, the low-flares reload no longer presses `q` on this jet
  (ADR 173 D5). The 18:15:52 reload press came before the glyph had a row.
- The glyph needs two reads to be named (ADR 186). Before that, a lit ring reads
  `other` and gets the `unknown_trigger` tap. Only the first lit reads of a round are
  affected.
- A hold the icon does not answer (still READY after it) is repeated within the
  presser's `max_presses` (2), as for any trigger.
- It is not known what the ability does while held, or whether it empties before the
  missile has gone. If it empties, the hold presses on until the warning goes or
  `hold_max_s` passes.

## Evidence

`wingman.log`, 2026-12-11, `JET NAME: MIRAGE 2000` at 18:15:00:

```
18:15:52,583 🔥 Reloading flares via SPECIAL_ABILITY key
18:15:52,623 GLYPH: unknown for 0s, best skull_shot 0.25, ring 16/16 lit
18:15:52,625 Special weapon glyph: other (best match 0.25)
18:15:52,630 ✨ Special weapon unknown: trigger ready, icon READY
18:18:12,264 ✨ Special weapon unknown: trigger ready, icon READY
18:18:13,835 Special weapon icon: not ready (lit 0/16)
18:18:19,755 ✨ Special weapon unknown: trigger ready, icon READY
```

- The four `v` screenshots:
  - 18:18:26 and 18:19:20 are READY: white glyph, full ring.
  - 18:18:28 is the cooldown, with "4" in the disc.
  - 18:19:06 is the ability running, just after the 18:19:06.171 tap: the glyph turns
    gold and the ring drains. A gold glyph names nothing, so it cannot replace the
    named one.
- Glyph template: the icon crop cut from the 18:18:26 screenshot the way
  `_capture_drop` cuts one. The session's 40 crops were spent before the Mirage round
  (the last at 18:06:26).
  - It scores 1.00 and 0.99 on the two READY screenshots.
  - On the running and cooldown screenshots it scores 0.00 and 0.23.
  - Against every other glyph it scores 0.26 or less (`skull_shot` 0.26,
    `other_flares_mig23` 0.25, the rest 0.24 or less).
- Gaps between sightings of the warning, five logs of 2026-12-11 (`wingman.log` and
  `logs/wingman_20261211_*.log`):

  | Passes that missed the warning between two sightings | Gaps |
  |---|---|
  | none | 877 |
  | one (about 3 s) | 37 |
  | two to six | 62 |

  A 2 s clock, the flare roll's, would let go at each of the 37 single misses. Two
  passes hold through them.

## Implementation

- `wingman/special_weapon.py`:
  - `hold_while_incoming` in `TRIGGERS` and `HOLD_TRIGGERS`;
  - `IncomingClearWatch` (D2) and `MissileAlert` (D1);
  - `special_hold_plan` (D4).
- `wingman/tick_handlers.py`:
  - the trigger's start condition;
  - `_start_special_hold` in place of `_hold_special_weapon` and
    `_hold_special_weapon_for`.
- `wingman/config_schema.py` and `wingman/config.yaml`: the trigger,
  `incoming_clear_passes`, and the `sparkle_swirl` row.
- `test_screenshots/special_weapon/glyphs/sparkle_swirl.png` (untracked, like the
  other glyph crops).
- The four screenshots in `tests/fixtures/sparkle_swirl/`, which need `git add -f`.
- `tests/test_sparkle_swirl.py`.

## Validation

- [x] `tests/test_sparkle_swirl.py` checks:
  - READY with no missile presses nothing;
  - an INCOMING alert holds `q`, held through one missed pass, let go after two;
  - LOCK WARNING alone holds nothing;
  - an icon that comes READY during the alert is held, and one that comes READY
    after the warning has gone is not;
  - the alert ends with the hold;
  - the flare handler's alert starts the hold;
  - low flares press no `q` on this jet;
  - the controller lets go when the warning has gone, and logs why;
  - both READY screenshots name the glyph, and no other glyph reads as it;
  - the running and cooldown icons name no glyph.
- [x] `tests/test_vertical_boost.py` and `tests/test_boost_hold.py` pass unchanged on
  the shared hold plan.
- [ ] Live, Mirage 2000:
  - `Special weapon glyph: sparkle_swirl`;
  - no `trigger ready` tap without an alert;
  - `INCOMING MISSILE DETECTED - Deploying flares`, then
    `Special weapon sparkle_swirl: trigger hold_while_incoming`;
  - `Special weapon released (no incoming for 2 passes, …)`.
