# ADR 243 — The F-5 arrows fire only in a pursuit under three km

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-15 | 1.10.0          |

## Decision

Operator, 2026-12-15, on the `v` screenshots of 04:18:31 and 04:19:26 (the F-5 Tiger;
the glyph is two red arrows over a white one): "the special weapon should only activate
when pursuing a target that is less than 3km away".

- **D1. A new trigger, `pursuit_in_range`.** `q` is tapped (not held) when all of these
  are true at the battle tick:
  - the icon reads READY (ADR 173);
  - a pursuit is running (`Controller.is_pursuing`);
  - its tracked target's nameplate reads under the row's `max_range_km`.
  - No reading means out of range, as for the gun's 2 km gate (operator, 2026-11-13).
- **D2. The range is the gun's own reading.** `Controller.pursuit_target_km` asks
  `target_range.py` for the newest reading of the nameplate the pursuit tracks. It must
  be at most `pursuit_mode.gun_range_max_age_s` (1.5 s) old. This is the reading the
  gun's range gate uses (`GUNRANGE:` in the log), so the gun and the ability cannot
  disagree about the target's range.
- **D3. The ability gets its own row.** `special_weapon.abilities.twin_arrows` holds the
  glyph, `trigger: pursuit_in_range` and `max_range_km: 3.0`. As with ADR 234 and 239,
  the row is named for the glyph, not the jet. The glyph template is the 04:18:31
  screenshot's icon crop.
- **D4. The press line names the range:** `Special weapon twin_arrows: trigger
  pursuit_in_range at 1.2 km, icon READY`.

## Consequences

- The F-5 stops spending the ability with no target. Under `unknown_trigger: ready` it
  was tapped 17 times between 04:07 and 04:19. Three of those taps came outside a
  pursuit, and thirteen came in a pursuit with no fresh range reading or one of 3 km or
  more (table below).
- The ability will be used much less. Only one of the 17 taps (04:09:35, 1.2 km) meets
  the new rule. Range readings during the F-5's pursuits were sparse: 10 of the 14
  pursuit taps had no reading within 5 s. If the ring stays lit through whole rounds,
  the range reader's coverage is the next thing to look at, not the 3 km limit.
- The tick checks once every 1.5 s against a reading at most 1.5 s old, so a short pass
  inside 3 km can be missed.
- The glyph needs two reads to be named (ADR 186). Before that, a lit ring reads `other`
  and gets the `unknown_trigger` tap. Only the first lit reads of a round are affected.

## Evidence

`wingman.log`, 2026-12-15, `JET NAME: F-5 TIGER` from 04:04:25. Each
`Special weapon unknown: trigger ready` tap, whether a pursuit was tracking, and the
newest `GUNRANGE:` reading within 5 s:

| Tap | In a pursuit | Range |
|---|---|---|
| 04:07:32 | no | none |
| 04:07:59 | yes | none |
| 04:08:39 | yes | none |
| 04:09:08 | yes | none |
| 04:09:35 | yes | 1.2 km (0.2 s old) |
| 04:10:03 | yes | none |
| 04:10:46 | yes | none |
| 04:11:14 | yes | 0.2 km (3.4 s old) |
| 04:11:36 | no | none |
| 04:12:04 | yes | 4.1 km (0.6 s old) |
| 04:15:52 | no | none |
| 04:16:32 | yes | none |
| 04:16:44 | yes | 5.5 km (0.1 s old) |
| 04:17:33 | yes | none |
| 04:17:59 | yes | none |
| 04:18:31 | yes | none |
| 04:18:52 | yes | none |

The glyph scores 1.00 on both screenshots and on `other_arrows_f5.png`. It scores 0.21
or less against every other glyph crop (`boost_hold` 0.21, `skull_shot` 0.18, the rest
0.12 or less). The ring reads 16/16 at 04:18:31 and 14/16 at 04:19:26.

## Validation

1. On an F-5 round, every `Special weapon twin_arrows` press line names a range under
   3.0 km.
2. No `Special weapon unknown` tap on the F-5 after the glyph's second read.
