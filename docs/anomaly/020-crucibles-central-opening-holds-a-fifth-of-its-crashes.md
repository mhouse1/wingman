# Anomaly 020 — Crucible's Central Opening Holds a Fifth of Its Crashes

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

## Summary

Crucible has an opening in its middle, about 1.1 km across. Its rim rises to 1,400 to 1,900 m and
overhangs the opening from about 780 m up. In December, 21% of Crucible's crashes had their last fix
inside the opening, where the aircraft spends 5% of its time on the map. Most came at the rim's
height. At wingman's speeds the turn radius is wider than the opening, so an aircraft that enters it
below the rim's top cannot turn around inside it (inferred).

Separately, the map's ocean plane failed to export. So the height file has no floor in the opening:
it reads -1,480.7 m (its fill value) where the ocean plane lies at -583 m.

Measured unless marked. Nothing is changed yet; see "What it suggests".

## How it was found

On 2026-12-09, two crashes in the operator's sessions came where the terrain service read
`ground=-1481`:

- 16:33:20: the aircraft stopped near 196 m;
- 19:07:38: about 1,590 m.

An aircraft cannot hit the ground 1,500 m above it, so the cells were checked.

## The opening

Read from `crucible-height-16m.npz` and `crucible-day-colliders.json` (the Design 020 extraction of
2026-11-07):

- **The opening.** 3,200 contiguous cells (0.82 km²) have no collider surface: their `top` is the
  file's fill value, -1,480.7 m. They span x -896 to 160 and z -576 to 560, with the centroid at
  (-314, 2).
- **The rim.** Within about 190 m outside the opening, the rock tops are a median 1,388 m (p10 -689,
  p90 1,871). 2,383 of those 3,167 cells (75%) are overhangs, with the underside at a median 778 m.
- **The ocean plane.** Of the 319 colliders, only `ocean_plane_inbounds` failed to export
  (`FileNotFoundError` on Unity's default resources). Its `world_y` is -583.
- **The turn radius.** It is speed over turn rate. At the way-out model's 12 deg/s, it is 796 m at
  600 KPH, 995 m at 750 and 1,194 m at 900. The opening's radius is about 550 m.

## The crashes

`crucible_pit.py` in the session's scratchpad, over the 99 logs from 2026-12-01 to 19:08 on
2026-12-09. A death is the respawn edge less 6 s, and a crash is a `DEATH CARD: no kill card`. A
death counts for the opening when its last fix in the 6 s before lies in an opening cell.

| | Crucible as a whole | Last fix in the opening |
|---|---|---|
| Fixes | 36,117 | 1,921 (5.3%) |
| Crashes | 277 | 57 (21%) |
| Killed | 499 | 32 (6%) |
| Crashes, as a share of deaths there | 36% | 64% |

- **Crash heights:** the 57 crashes came at a median HUD altitude of about 1,650 m (50 of 57 from
  910 to 2,281 m), which is the rim's height. Seven came at 61 to 446 m.
- **Warnings:** in many, `ttc_m` warned 1 to 3 s before the death. In others, every reading in the
  last 3 s was `clear` (for example 2026-12-02 16:41:59 at 2,160 m, and 19:20:55 at 1,391 m). A fix
  off by a cell or two near the rim would read the opening's air (assumed).
- **19:07:38, frames:** the black-box frame at 19:07:36.3, about 1.5 s before the impact, shows
  rock ahead and on both sides at 1,549 m and 754 KPH
  (`test_screenshots/path_blackbox/20261209_190744_death_20_190736.313.jpg`). The escape's fallback
  had found every way out blocked within 2.7 to 3.0 s.

## What it suggests (not done)

- **Restore the ocean plane in the extraction.** It would put the floor at -583 m. A HUD altitude
  under 0 m is logged as |y| (the dropped minus), so this matters only once the sign is read. The
  missing floor is not tied to any crash yet.
- **Treat the opening as an enclosure.** A way-out check could see it as space too narrow to turn
  in, below the rim's top. That is a Design 020 decision about terrain strategy, not a per-map
  guard. The operator rejected guard clutter for terrain deaths (2026-10-02).
