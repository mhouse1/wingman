# ADR 207 — The Lightning boost holds q for four seconds

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-11-30 | 1.10.0          |

## Decision

Operator, 2026-11-30, on the `v` screenshot of 19:36:30 (the Lightning F.53; the glyph
is a jet climbing on a plume): "the special ability ... should be held down for 4
seconds".

- **D1. A new trigger, `hold_for`.**
  - When it starts: the icon reads READY (ADR 173).
  - What it does: `q` goes down and stays down for the row's `hold_s`.
  - When the controller lets go, on the first of:
    - `hold_s` passing;
    - manual takeover (SAF-001);
    - leaving battle;
    - exit;
    - the flight writers' stop.

  The early releases are ADR 203's hold, reused through
  `Controller.hold_special_weapon`. Its new `cap_reason` names the release in the log
  ("held for 4 s") in place of "cap".
- **D2. The ability gets its own row.** `special_weapon.abilities.vertical_boost` has the
  glyph, `trigger: hold_for` and `hold_s: 4.0`. Any jet that draws the glyph gets the
  hold. A jet profile can use the trigger too, with its own `hold_s`.
- **D3. One hold at a time.** `hold_for` and `hold_to_empty` are both `HOLD_TRIGGERS`.
  While a hold runs, the battle tick presses nothing for either of them.
- **D4. No length, no hold.** The schema cannot reach into an `abilities` row for a
  default, so `hold_s` has no default anywhere. A `hold_for` row without `hold_s` presses
  nothing. `tests/test_vertical_boost.py` checks that every `hold_for` row in the shipped
  config sets one.

## Consequences

- With the boost running, the glyph turns gold and the ring goes. The icon reads 0 of 16
  lit on the 19:38:01 screenshot, so it leaves READY and the hold is not started again.
- If the icon still reads READY after a hold, the hold is repeated within the presser's
  `max_presses` limit (2), as for any other trigger.
- The glyph needs two reads to be named (ADR 186). Until then, the ring reads `other` and
  gets the `unknown_trigger` tap. Only the first lit read of a round is affected.

## Evidence

`wingman.log`, 2026-11-30, `JET NAME: LIGHTNING F.53` at 19:33:09. The glyph was unknown,
so `unknown_trigger: ready` tapped `q` for 0.1 s:

```
19:34:09,805 GLYPH: unknown for 0s, best boost_hold 0.22, ring 2/16 lit
19:34:14,315 Special weapon glyph: other (best match 0.24)
19:34:14,319 ✨ Special weapon unknown: trigger ready, icon READY
19:34:18,787 ✨ Special weapon unknown: trigger ready, icon READY
19:34:23,311 Special weapon icon: not ready (lit 0/16)
19:36:32,104 ✨ Special weapon unknown: trigger ready, icon READY
19:36:36,417 Special weapon icon: not ready (lit 0/16)
```

- Five READY spells, one or two taps each. The icon dropped 1.5 to 6 s after the
  last tap, never on the next read as a taken tap does on other jets (19:30:52: 0.07 s).
- Glyph template: the icon crop cut from the 19:36:30 screenshot the way `_capture_drop`
  cuts one, because the session's 40 crops were spent before the Lightning round.
  - It scores 1.00 on that screenshot.
  - Against every other glyph it scores 0.24 or less (`boost_hold` and
    `other_flares_mig23` 0.24, the rest 0.21 or less).

## Implementation

- `wingman/special_weapon.py`: `hold_for` in `TRIGGERS`; `HOLD_TRIGGERS`.
- `wingman/controller.py`: `cap_reason` on `hold_special_weapon` and `_run_special_hold`.
- `wingman/tick_handlers.py`: the trigger's start condition, and
  `_hold_special_weapon_for` in place of the tap.
- `wingman/config_schema.py` and `wingman/config.yaml`: the trigger, `hold_s` on the
  ability row and on the jet profile, and the `vertical_boost` row.
- `test_screenshots/special_weapon/glyphs/vertical_boost.png` (untracked, like the other
  glyph crops). The screenshots `tests/fixtures/vertical_boost/ready_193630.png` and
  `active_193801.png` need `git add -f`.
- `tests/test_vertical_boost.py`.

## Validation

- [x] `tests/test_vertical_boost.py` checks:
  - READY holds `q` for 4 s instead of tapping it;
  - nothing is held with the icon not READY, while a hold runs, or with no `hold_s`;
  - the controller lets go at the length and logs it;
  - the screenshot names the glyph;
  - the active boost reads no ring.
- [ ] Live, Lightning F.53:
  - `Special weapon glyph: vertical_boost`;
  - `trigger hold_for`;
  - `Special weapon released (held for 4 s, 4.0s held)`;
  - the icon leaving READY after it.
