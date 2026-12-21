# Anomaly 027 — The Resupply Pin Moved Out, and the Empty-Rack Search Went Blind

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-20 | 1.10.0          |

## Summary

Since about 2026-12-02 the game draws an off-screen objective's pin (the resupply point's crossed
missiles, the crown, a control point's letter) on a larger ring: 0.21 of the frame height from the
centre instead of 0.170. The pin's pointer is also paler now. `resupply.ring_pins` looked only
between 0.158 and 0.18, so from then on it read almost no pin. With every rack empty and the
resupply marker out of view, the search had no direction, and it circled with the pin on screen.

This is the cause behind [Anomaly 017](017-an-empty-rack-search-circles-above-a-ring-it-cannot-see.md),
filed on 2026-12-03, one day after the change. ADR 206 D8 (the ring return) and ADR 210/218 (the
ring descent) treated the symptom.

## The round that showed it (measured, `wingman.log`, 2026-12-20)

Crimson Canyon, F-14, acct4, `make r` session from 23:10, round 2.

| Time | Event |
|---|---|
| 23:20:26 | `RESUPPLY: missiles exhausted ... searching for resupply`; both racks 0/4 |
| 23:20:28 to 23:21:22 | `search=True marker=- pin=-` on every tick. Turn rate -21 to -30 deg/s, a full left circle about every 12 s, radius about 300 m, centre about 200 m from ring 0 (site height 1,606 m) |
| 23:20:58 | The operator's 'v' screenshot (`tests/test-output/screenshot_20261220_232058.png`): the resupply pin is on screen at (768, 767), pointing lower left. `ring_pins` returns nothing on that frame |
| each lap | The circle crossed a mesa top (map ground 1,857 to 1,883 m). The look-down taps sank it about 65 m a lap: clearance 263, 214, 131, then 57 m (23:21:13) |
| about 23:21:24 | Crash on the next lap (`RespawnLatency` no_digits_for 3.4 s at 23:21:27; `DIED ARMED`, cause unclassified). The map-warning trial was on its control arm (`act=-`) |

## How widespread (measured)

- **The ring moved.** The pin's centroid in the operator's screenshots: 0.170 of the frame height
  on 2026-12-01 03:48 (the last frame the detector read), and 0.207 to 0.212 in 20 screenshots
  from 2026-12-02 05:36 to 12-20 23:20. The 2026-10-02 fixtures measure 0.170.
- **The detector went blind.** From 2026-12-13 to 12-20 (every log kept), 19 of about 17,000
  empty-rack search ticks with no marker named a pin.
- **Blind searches.** From 2026-12-18 to 12-20, in 568 rounds, 25 searches ran 20 s or more with
  every rack empty and no marker: 10 ended with the marker seen, 7 in a death, 7 at the round's
  end, 1 otherwise (scratchpad `blind_search3.py`).
- **The geometry was not the cause.** At first sightings of the marker the nearest ring sat a
  median 12 deg below the horizon, against 9 deg during blind searches, with the same share of
  steep angles (scratchpad `marker_envelope.py`, 172 sightings, 3,463 blind samples). So the
  Anomaly 017 explanation, a ring too far below to see, does not explain blind searches in general.

## Fix

`wingman/resupply.py`, `ring_pins`:

- The band is 0.198 to 0.222 of the frame height (was 0.158 to 0.18). This serves all three
  pin finders: the resupply pin, the crown (`priority_target`) and the control points
  (`air_superiority`).
- Yellow runs two masks: the 2026-10-02 yellow (S 150, V 190 floors), then a faded one (S 110,
  V 160, hue from 17). A pin both find is kept once. Over Crimson Canyon's rock the outline
  measured S 130 to 160 and V 176 to 203; over exhaust glow the faded mask joins the pin to the
  glow, which the strict mask does not.
- The resupply pin's area floor is 45 px (was 60): with the pale pointer out of the mask the
  outline alone is 50 to 56 px. The crown's finder already used 45.

**Measured on frames since 2026-12-02:**

| Corpus | Old detector | New detector |
|---|---|---|
| 91 operator screenshots | 0 pins | 21 pins, all real: 18 resupply, 3 crowns |
| 755 full frames from `unknown_anomalies/` and `demonstrations/` | 5 pins | 528 pins; the first 80 checked by eye, all real |
| The same frames, red control-point pins | 7 | 69; 20 checked by eye, all real |

Glyph shares: resupply pins 0.41 to 0.70, crowns 0.03 to 0.24. Of the 528, 17 fall between 0.2
and 0.4. Most are crowns, and the rest are pins under a nameplate's text. That split predates
this change.

**Tests:** `test_the_december_resupply_pin_gives_the_direction` (three December pins: red rock,
exhaust, faded pointer), which fails on the old detector; `test_a_pin_on_the_old_ring_is_not_a_direction`;
the October fixtures moved to the new ring by `tests/pin_ring.py`; a December crown in
`tests/test_priority_target.py`. The new fixtures are in the ignored `tests/fixtures/` folder,
like the October pin fixtures.

## What the next session should show

- `pin=<angle>` on empty-rack search ticks instead of `pin=-`. That is the immediate check.
- Fewer blind searches of 20 s or more (25 in 568 rounds before), and more of them ending with the
  marker seen. That needs about 200 rounds to read (inferred from the rate).
- A change in the crown and control-point objective modes too, since their pins were also unread
  (inferred; not measured here).

## Open

- Anomaly 017's ring return and ring descent stay off. Whether either still has a use once the
  pin steers is a question for the data above.
- The look-down tap sank today's circle into a mesa the circle crossed every lap. The operator's
  rule puts that with terrain avoidance, not a per-feature limit.

## Sessions

| Session | Code | Rounds | Pin read on blind-search ticks | Blind searches of 20 s or more | Notes |
|---|---|---|---|---|---|
| 2026-12-20 23:10, `make r4` (acct4) | before the fix | 15 | 0 of 185 | 1 (died) | The circle into the mesa at 23:21:24. The operator flew round 14 by hand (manual to 23:52). Ended early by `z` at 00:35:24 to switch to this fix; log `logs/wingman_20261221_004130.log` |
**First pin-steered search (measured, 2026-12-21 00:45, Stone Forest, round 1 of the session
below).** The racks emptied at 00:45:08. The pin was read on the very next tick at 26 deg (right,
a little low) and held 26 to 36 deg for 4 s. The icon law (`ICONPTS: rung=icon`) held NOSE_DOWN
from 00:45:08.6 to 00:45:12.6, and the nose went from -8 to -60 deg at 958 KPH, 2,113 m to
1,526 m, with the map's ground 1,639 m at 00:45:11. The emergency climb started at 00:45:12.5
with 1.2 s to contact (`ttc_m`). Crash about 00:45:14, `cause=terrain`, no kill card. So the
pin now steers, and this time it steered into rock. This is the icon law that flew from October
to 2026-12-01, when the pin was read. It is not new behaviour, but one case is no rate: deaths
within 10 s of pin steering are counted per search below (scratchpad `search_watch.py`), against
the blind searches' 7 deaths in 25.

**Second pin-steered search (measured, 01:04:55, Stone Forest).** The racks emptied at
1,138 m and 1,650 KPH in a -19 deg dive, with a terrain warning at 2.2 s. The dive recovery took
the airframe at 01:04:57 and handed back at 01:05:00 in a +90 deg climb at 673 KPH. The pin was
behind (170 deg), and the icon law held NOSE_DOWN from 01:05:02.8, pulling over the top. Crash
about 01:05:06, `cause=terrain`.

**Third empty-rack search (measured, 01:56:29, air superiority).** The resupply marker was on
screen from 01:56:40 to 01:56:43 at about 1,100 m, and the run did not re-arm. At 01:57:00.5 a red
control-point pin was read at -100 deg. Half a second later the control point's marker was in
view, and the air-superiority law dived at it: -25 to -34 deg from 3,086 m to 1,440 m, reaching
1,449 KPH. At 01:57:15 the crash recovery started (`a pull-out would bottom out at 92 m`), and the
aircraft crashed about 01:57:22 (`cause=terrain`). The dive was the marker-in-view law, which
predates this fix. The pin only pointed the way for half a second (inferred).

**Fourth empty-rack search (measured, 02:02:58, Crimson Canyon).** The pin was read on 13 ticks
and the marker was seen on 19. No icon push: the lowest nose was -10 deg. Shot down at 02:03:15
by an AIM-54 (kill card `[CROW] tyrant_53`). Not a crash.

**Fifth empty-rack search (measured, 02:08:16, Crimson Canyon).** The pin was read on 4 ticks,
with no icon push. The emergency climb took the airframe at 02:08:19.6. The aircraft died at
02:08:27 to an AIM-9M (kill card `[TTV] Col_Axle`, `cause=contested`). Not a crash.

**Sixth (measured, 02:50:19).** The racks emptied inside a hard emergency climb, already at -41
deg, with the dive recovery holding pitch and roll. There were no pin reads and no icon push.
Crash at 02:50:25 (no kill card). The search never steered, so this death does not count against
the pin.

**Seventh (measured, 02:52:59, Crucible).** The pin was read on 33 ticks, below the nose at 67
to 80 deg. The icon law held NOSE_DOWN from 02:53:17.9 to 02:53:20 at 1,821 to 1,934 m, over
rim rock of 1,231 to 1,893 m. The map counted down to contact (`ttc_m` 0.8, 0.4, then 0.1 s) while
the push held, with the map warning on its control arm (`act=-`). The push floor (1,500 m on the
HUD) was under the rock. Crash about 02:53:22, no kill card.

**Running tally (measured, 7 searches since the fix):** 5 terrain deaths (00:45, 01:05, 01:57,
02:50, 02:53) and 2 shot down (02:03, 02:08). Of the terrain deaths, 3 came after an icon push
toward the resupply pin (00:45, 01:05, 02:53), 1 after the control-point marker dive, and 1 with
nothing steering. In two of the three pushes (00:45, 02:53) the push held while the map predicted
contact within 2 s, over rock above `push_floor_m`. Re-arms: 0.

**Eighth (measured, 02:59:22, Crucible).** The pin was read on 5 ticks and the marker seen on 51,
with a short icon push (nose -14 deg at its lowest). Shot down at 03:00:05 by guns (kill card
`[PR] ZeroPing`, Mk.12), with the marker in view and no re-arm. Tally: 8 searches, 5 terrain
deaths (3 after a pin push), 3 shot down, 0 re-arms.

**Tally after three searches (measured):** 3 of 3 empty-rack searches since the fix ended in a
terrain death. The blind searches from 12-18 to 12-20 died in 7 of 25, mostly to enemy fire. If
the rate were still 7 in 25, three deaths in three would come about 2% of the time. Three
searches are still a small sample, and the three crashes have three different mechanisms.

**What limits the icon law's push (measured from the config):** only `icon_steering.push_floor_m`
(1,500 m on the HUD, 3 s ahead). The path-angle limit has been off since 2026-09-26 by the
operator's order (`icon_min_path_deg: null`). The first crash's ground was 1,639 m, above the
floor. This is the fixed-floor-under-rock gap of Anomaly 021 and ADR 222, in the icon law. Two
cases are not a rate. Count deaths within 10 s of a pin-steered push before deciding anything.

| 2026-12-21 00:42, `make r4` (acct4; /iterate) | the fix (band 0.198 to 0.222, two yellows, area 45). Gate: lint clean; 5,945 passed, 7 failed. 3 were the old-ring pursuit tests, since moved and passing (366 in the four pin files). 1 fails on HEAD (`test_round_scores`, acct4 named mobius4). 3 are `test_weapon_panel_ocr`, in the `weapon_name.py` work that was already uncommitted | 24 | 94 of 253 | 1 (02:52:59, 27 s, died) | First session with the fix. 8 empty-rack searches: 5 terrain deaths (3 after a pin push), 3 shot down, 0 re-armed during a search; one marker pass at 02:59:44 (rearm climb-out), then shot down. Ended by a `z` in GAME_STARTING at 03:08:32, not sent by /iterate (the operator's, inferred) |
