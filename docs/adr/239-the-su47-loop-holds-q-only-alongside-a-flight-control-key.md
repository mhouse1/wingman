# ADR 239 — The SU-47 loop holds q only alongside a flight control key

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-13 | 1.10.0          |

## Decision

Operator, 2026-12-13, on the `v` screenshots of 14:36:14 to 14:38:07 (the SU-47
Berkut; the glyph is a looping arrow): "the 'q' special weapon when its this new icon
should be only activated by holding the 'q' button when holding down any flight
control key".

- **D1. A new trigger, `hold_while_steering`.**
  - When it starts: the icon READY (ADR 173), and wingman holding a flight control key
    (`i`, `k`, `j` or `l`) at the battle tick.
  - What it does: `q` goes down alongside the flight key and stays down.
  - When it ends, on the first of these:
    - the last flight key going up (D2);
    - `hold_max_s` (30 s);
    - ADR 203's early releases (manual takeover, leaving battle, exit, the flight
      writers' stop).
- **D2. The Actuator keeps `q` inside the flight keys.** `Actuator.press_alongside`
  presses `q` only if a flight key is down. The release that lifts the last flight key
  lifts `q` first. Both happen under the Actuator's own lock (ADR 224), so the
  steering cannot let go between the check and the press. The order on the wire is
  always flight key down, `q` down, `q` up, flight key up. The hold's thread polls
  every 0.05 s, so it could lag the flight key by up to 50 ms. Instead, it sees that
  `q` has gone and ends with `flight keys up`.
- **D3. The ability gets its own row.** `special_weapon.abilities.loop_turn` holds the
  glyph and `trigger: hold_while_steering`. As with ADR 234, the row is named for the
  glyph, not the jet. `other_loop_su47.png` (2026-11-15) shows a different SU-47 glyph,
  a left arrow. It has no row and still gets `unknown_trigger`.
- **D4. "Any flight control key" means the four steering keys** (`FLIGHT_CONTROL_KEYS`
  in `keybindings.py`), whichever writer holds them. That includes the pursuit's
  tracking, the climb, the terrain turns and the evades. The barrel roll `;` is not
  one of them.

## Consequences

- No more `q` alone on this glyph. Under `unknown_trigger: ready` the SU-47 tapped `q`
  155 times between 14:13 and 14:49. Each 0.1 s tap emptied the ring, which came back
  about 4.5 s later.
- `q` now lasts exactly as long as wingman's flight key. Most of those keys are held
  briefly: the pursuit's tracking holds today ran 0.23 to 0.30 s at the median and
  1.7 to 1.9 s at p90 (Evidence). The tick checks once every 1.5 s, so it lands inside
  long holds more often than short ones. The operator held `q` for 1.6 to 7.5 s.
- It is not known what the loop does in a short tracking correction, for example
  whether it overshoots the target. If live rounds show it wasted or harmful there,
  the next step is to limit which writers' keys start it. That would be a superseding
  ADR, not an edit to this one.
- The glyph needs two reads to be named (ADR 186). Before that, a lit ring reads
  `other` and gets the `unknown_trigger` tap. Only the first lit reads of a round are
  affected.
- The running `make r1` loop (ADR 202) picks this code up at its next session cycle.

## Evidence

`wingman.log`, 2026-12-13, `JET NAME: SU-47 BERKUT` from 14:12:12:

```
14:34:29,710 Special weapon icon: READY (lit 16/16)
14:34:29,712 GLYPH: unknown for 0s, best nuke 0.24, ring 16/16 lit
14:34:29,712 Special weapon glyph: other (best match 0.24)
14:34:29,712 ✨ Special weapon unknown: trigger ready, icon READY
14:34:31,199 Special weapon icon: not ready (lit 0/16)
14:34:35,709 Special weapon icon: READY (lit 16/16)
14:34:35,712 ✨ Special weapon unknown: trigger ready, icon READY
```

The operator took over at 14:36:40. The takeover record (ADR 237,
`test_screenshots/demonstrations/20261213_141100/input.csv`) holds their six uses.
"Icon dark" is the time from the ring going out to READY again in the log:

| `q` down | Held | Flight key already down | Released `q` | Icon dark |
|---|---|---|---|---|
| 14:36:54.6 | 7.5 s | `l`, for 2.8 s | `l` still down | 23.9 s |
| 14:37:18.6 | 5.1 s | `j`, for 1.8 s | `j` still down | 16.5 s |
| 14:38:02.7 | 2.0 s | `l`, for 2.4 s | 20 ms before `l` | 7.5 s |
| 14:38:42.0 | 4.4 s | `k`, for 0.2 s | 120 ms before `k` | 12.0 s |
| 14:39:21.5 | 3.7 s | `i`, for 0.9 s | `i` still down | 13.5 s |
| 14:39:37.0 | 1.6 s | `l`, for 1.9 s | 20 ms before `l` | |

- Every `q` went down with a flight key already down and came up at or before it.
  The icon stayed dark longer the longer `q` was held.
- Glyph template: the icon crop cut from the 14:36:14 screenshot the way
  `_capture_drop` cuts one.
  - It scores 1.00 on 14:36:14. It scores 0.97 on 14:37:49, where the red target
    circle crosses the ring (9 of 16 sectors lit).
  - It does not match the 14:38:07 cooldown ("2" in the disc).
  - Against every other glyph it scores 0.24 or less (`nuke` and `other_nuclear_f106`
    0.24, `skull_shot` 0.20).
  - 7,146 icon crops are saved in `test_screenshots/special_weapon/live/`. 242 score
    0.53 or more, and each of those is this glyph lit; the lowest are over a white
    wing. Every crop that does not show it lit scores 0.44 or less (a cooldown count
    over the glyph).
- Pursuit tracking holds in the same log (`HOLD[roll]` and `HOLD[pitch]`, press to
  release):

  | Axis | Holds | p10 | Median | p90 | Max |
  |---|---|---|---|---|---|
  | roll | 328 | 0.16 s | 0.30 s | 1.66 s | 15.8 s |
  | pitch | 405 | 0.10 s | 0.23 s | 1.94 s | 14.2 s |

## Implementation

- `wingman/actuator.py`: `press_alongside`, and companions lifted before their last
  partner in `release`, `reevaluate` and `release_all` (D2).
- `wingman/keybindings.py`: `FLIGHT_CONTROL_KEYS` (D4).
- `wingman/special_weapon.py`: `hold_while_steering` in `TRIGGERS` and
  `HOLD_TRIGGERS`, its plan in `special_hold_plan`, and `hold_alongside`.
- `wingman/controller.py`:
  - `flight_keys_held` (module and Controller);
  - `_press_special`, the hold's press, with or without partners;
  - `hold_special_weapon(..., alongside=)`.

  `Controller` stays at its size ratchet (ADR 229).
- `wingman/tick_handlers.py`: the start condition, and `alongside` passed to the hold.
- `wingman/config_schema.py` and `wingman/config.yaml`: the trigger and the
  `loop_turn` row.
- `test_screenshots/special_weapon/glyphs/loop_turn.png` (untracked, like the other
  glyph crops).
- The three screenshots in `tests/fixtures/loop_turn/`, which need `git add -f`.
- `tests/test_loop_turn.py`.

## Validation

- [x] `tests/test_loop_turn.py` checks:
  - the row, and the trigger in code and schema;
  - READY with no flight key held presses nothing;
  - READY with any one of `i`, `k`, `j` or `l` held starts one hold alongside all
    four, with no tap;
  - no hold with the icon not READY or a hold already running;
  - an unreadable controller holds nothing;
  - in the Actuator, `q` never goes down with no flight key down;
  - `q` goes up before the last flight key, and stays down while another flight key
    or another owner of the same key is still down;
  - its owner's own release and `release_all` end the pairing;
  - a failed `q` release still lets the flight key go;
  - a vetoed or focus-refused press presses nothing;
  - the controller's hold ends `flight keys up` when the roll key is released, with
    the keys in the D2 order, and presses nothing with no flight key down;
  - both READY screenshots name the glyph, no other glyph reads as it, and the
    cooldown icon names nothing and lights no ring.
- [x] `tests/test_actuator.py`, `test_sparkle_swirl.py`, `test_vertical_boost.py`,
  `test_boost_hold.py`, `test_special_weapon.py` and `test_size_ratchet.py` pass
  unchanged.
- [ ] Live, SU-47:
  - `Special weapon glyph: loop_turn`;
  - no `trigger ready` tap on the jet;
  - `Special weapon loop_turn: trigger hold_while_steering, icon READY`, then
    `Special weapon released (flight keys up, …)`;
  - the ring goes dark after a hold.
