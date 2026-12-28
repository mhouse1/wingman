# ADR 276 — The YF-23 holds q until its missile has flown

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-28 | 1.10.0          |

## Decision

Operator, 2026-12-28, on the `v` screenshot of 02:54:25 (the YF-23 Black Widow; the glyph
is two missiles bending over on their trails): "hold 'q' down because we've engaged a
target, wingman detects missile ammo decreased by 1 and since target is 1km away 'q' is
held down for 1 second, but if target is 3km away 'q' should be held down for 3 seconds
and release".

- **D1. A new trigger, `hold_until_shot`.** `q` goes down when the icon reads READY
  (ADR 173), a pursuit has a target's nameplate in view, and the missile count is above 0.
  The target can be at any range, read or not.
- **D2. The countdown starts at the shot.** A shot is the missile count falling by one or
  two between reads. `q` then stays down for `s_per_km` (1.0) seconds for each km to the
  target, whether or not the target is still in view.
  - The range is the last one read off the nameplate, up to `shot_target_memory_s` (5 s)
    before. With none, the shot counts as `shot_unread_km` (3 km).
  - A second shot during the countdown runs its own. `q` goes up after the later one.
- **D3. With no shot, `q` goes up** 5 s after the target was last in view, or after
  `hold_max_s` (30 s). Takeover, leaving battle and exit release it as for every hold
  (ADR 203).
- **D4. The row is named for the glyph,** `special_weapon.abilities.curving_missiles`, so
  any jet that draws it gets the rule (ADR 186).
- **D5. No give-up count.** The cooldown can run out during a hold, so the icon can read
  READY each time the presser looks. `max_presses` (2) would then end the ability for the
  round. Each hold counts as a new attempt instead.

`wingman/shot_hold.py` decides when to let go, with no I/O. `special_hold_plan` feeds it.

## Consequences

- The YF-23 no longer taps `q` on READY. Each tap started a cooldown of about 8 s, so the
  ability was seldom ready when a missile went.
- The countdown starts when the count is read, up to about 1.5 s after the launch, so `q`
  is down that much longer than the missile's time to the target. That is the operator's
  rule as given.
- **The rack empties in one engagement.** With `q` down the missiles go one after another
  on the same target: six in 6 to 8 s in the first live lives, from 11 to 13 km out in
  two of them. The session before fired 1.5 a minute. The fire rule is unchanged; the game
  takes its taps sooner while the ability is active. ADR 277 limits it.
- A hold that ends with no shot probably costs a cooldown too. If those are common live,
  the 5 s memory is the setting to look at.

## Evidence

`logs/wingman_20261228_030521.log`, the YF-23 rounds from 02:46:

- `unknown_trigger` tapped `q` about every 9 s. The icon read 6 or 7 seconds of cooldown
  1.5 s after each tap.
- The newest range was at most 4.4 s old at each of the first 16 shots. The target was
  often out of view by then, hence the 5 s memory.
- Replayed through `ShotHold` with an 8 s cooldown after each release: 26 shots, 20 of
  them during a hold. Five of the other six came during the cooldown. Of 21 holds, 13
  ended on a countdown (1.1 to 8.7 s) and 8 on a lost target.
- The count was misread once, 2 to 22 and back (02:58:21), so a fall of more than two is
  no shot.

First live holds, `wingman.log`, session of 03:05:53:

```
03:07:14,789 ✨ Special weapon curving_missiles: trigger hold_until_shot at an unread range, icon READY
03:07:16,623 Special weapon: missile fired (5 left) at 13.5 km, q up in 13.5 s
03:07:22,675 Special weapon: missile fired (0 left) at 9.6 km, q up in 9.6 s
03:07:32,288 ✨ Special weapon released (9.6 s after a shot at 9.6 km, 17.5s held)
```

The glyph is gold through the hold, with no ring and no cooldown count, and the HUD wrote
"Missiles retargeted" at 03:07:26.

The glyph scores 1.00 on the screenshot and 0.17 or less against every other glyph crop.
Of 11,252 saved icon crops, five from 2026-12-24 and 25 score 0.51 to 1.00, and the rest
0.30 or less.

## Validation

- [x] `tests/test_curving_missiles.py`: the countdown, the counts that are no shot, the
  lost target, the start conditions, the controller's press and release, and the glyph.
- [x] Live, YF-23, 2026-12-28 03:07: the glyph named, `q` down on a target, a countdown for
  each shot, and the release at its end (above).
- [ ] Live: whether a release with no shot starts the cooldown.
- [ ] Score a round on the YF-23 against the rounds before, over four sessions or more.
