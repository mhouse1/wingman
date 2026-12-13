# Design 017 — Free Airspace Record and Golden Resupply Paths

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-11-15 | 1.9.4           |

Operator, 2026-11-15: "we should be able to stitch together a full map layout using the minimap or use the
full map display, this in coordination with a mapping of altitude and map location can give us a record of
free airspace which can be used by flight planner to determine if a flight path is safe to fly. we can also
fly a golden path for resupply points and ensure wingman follows a golden path to resupply without
crashing". And: "also include a way to visualize 3d view of the map, propose a format such as stl, step, or
obj file, etc, and tool to view it in for showing free airspace, collision blocks and golden flight paths".

## Summary

Every place an aircraft has flown through and survived is free air. Wingman already knows where it is on the
map on most battle ticks and reads its altitude on every tick. This design keeps those two readings
together, for every flight, as a **free-airspace record** of each arena, and uses it in two ways:

- **The flight planner asks it whether a path is safe.** A path that stays inside airspace already flown is
  proven. A path outside it is "not known", never "clear".
- **Resupply follows a golden path.** For each resupply ring, a flight that reached the ring and left without
  crashing is kept as a golden path. Wingman flies to the ring along it.

It has four parts: a layout of each arena, the aircraft's position on it, the record, and the golden paths.
The first two exist ([Design 020](020-terrain-service-from-the-maps-own-geometry-hldd.md)). The last two are
this design's work. A fifth piece lets a person check all of it by eye: each arena is exported as one 3D
scene file (glTF binary, `.glb`) showing the collision geometry, the free airspace and the golden paths,
to open in Blender ("Seeing it in 3D").

**This document was rewritten on 2026-11-15.** The earlier design built a height map by reconstructing
terrain from flight footage, with a survey mission to fly each arena in passes. That is dropped:

- The survey mission was removed on 2026-10-14
  ([ADR 160](../adr/160-acs-mission-and-j20-are-the-only-missions.md)). This design does not bring it back.
  The record grows from ordinary battles and from the operator's own flying.
- Heights now come from the game's collision meshes (Design 020), so nothing is reconstructed from footage.
- The earlier text, with its fifteen survey flights and the reconstruction spike, is in this file's git
  history (last changed in PR 83). The measurements this design still rests on are in "Measurements
  carried over" below.

## Status

| Part | State |
|---|---|
| Map layout per arena | On hand for all six arenas: the game's own minimap texture (Design 020, 2026-11-07). Stitching from minimap windows was measured on 2026-10-03. The full-map reader is built and dormant |
| Position on each tick | Live in shadow since 2026-11-07 (Design 020): a fix on 92% of minimap crops where the compass reads, logged on the `TERRAIN:` line. Logged in manual flight too (2026-11-26, "Phase 1 results"). Icebound and Stormbreak fix on 1% and 5% of their lines |
| Free-airspace record | Built offline, 2026-11-26: `wingman/airspace.py` and `scripts/airspace-record.py`, from 88 logs (2026-11-18 to 11-26). 25 to 31% of the canyon arenas trusted, 1% or less of the island arenas |
| Planner query | Built and scored offline, 2026-11-26 (`AirspaceQuery`, `scripts/airspace-score.py`): it cannot gate paths yet. "Not known" is coverage, not terrain; the mesh's "ground" is the signal ("Phase 2 results"). From 2026-12-08 it chooses the way out on a terrain warning, in half the rounds ([ADR 214](../adr/214-a-terrain-warning-flies-into-known-good-air.md)): among the mesh-clear way outs, the one that stays longest in free airspace or a golden path's corridor. The golden paths are places to escape to there, not routes |
| Golden paths | Accepted automatically and scored, 2026-11-27 (operator; "Automatic golden paths, scored"): 171 on four arenas, each scored by the chance of a clean re-arm from its side of its ring. Ring sites on the same four. Icebound got its first ring site and 6 candidates on 2026-11-27 (11:24 rebuild), Stormbreak a ring site with no candidates yet |
| Path follower | Not built. Offline, 2026-11-27 ("Phase 5a"): taking the best-scoring side into the ring wingman chose re-armed cleanly more often on held-out days (z 2.83 within each ring); choosing the ring by score did not. In shadow since 2026-11-27 ("Phase 5b"): `GOLDENPATH:` names the ring a resupply run heads for, the best path into it and how far off the aircraft is. Offline, 2026-11-28 ("Phase 5b results"): 2 of 20 arrivals came in on the best path's heading; the ring is known 10 to 20 s out. Steering toward a point on the map built and checked offline, 2026-11-28 (`wingman/map_steer.py`, [ADR 205](../adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md) D1); the follower and its per-round trial (ADR 205 D2 and D3) built the same day (`wingman/golden_follow.py`, `GOLDENFOLLOW:` lines, share 0.5), first flown from the 2026-11-28 relaunch below. **Off from 05:10 to 07:10 on 2026-11-30** ("Phase 5, flown"): once it moved the aircraft it cost re-arms, 11 in 111 follow rounds against 23 in 99 (p 0.034). Replaced by [ADR 206](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md)'s follower, in the trial from 07:10: only a path at most 500 m out of the way, handed back at the path's re-arm point, its altitude followed. To 2026-12-01 it had the roll in 7 of 15 follow stretches, and moved the jet only then (4 of 7 reached the path leg). ADR 206 D4 (2026-12-01) also gives it the roll while a run seeks with nothing on screen, the case in 66 of the 157 ticks it was locked out. **Golden paths off from 2026-12-04** ([ADR 206](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md) Verdict): 49 re-arms in 111 follow rounds against 79 in 107 (p 0.012), the loss in the runs a path engaged. The ring return, steering toward the ring by the map with nothing on screen, went off on 2026-12-06 ([ADR 210](../adr/210-an-empty-rack-search-comes-down-to-the-rings-height.md) D1). What still flies from the record is the ring sites' heights: ADR 210's ring descent, on the follow arm since 2026-12-06 13:51, revised 2026-12-07 to aim for the lowest ring within 6 km (Anomaly 017). **Off from 2026-12-07 09:17** by ADR 210's Validation 4: the first follow-arm descent after the revision was followed by a crash about 9 s after its first pulse. Nothing from the record steers a resupply run now; ADR 214's escape on a terrain warning reads it (Planner query row) |
| 3D scene export | Built, 2026-11-26: `export_scene.py` writes the `.glb`, a top-down picture and a plotly page for each arena. No desktop 3D viewer is installed on VEDA |
| Live view of the jet | Built, 2026-11-26: `make airspace` shows the jet flying through the scene in a browser, live from `wingman.log` or replayed from an archived log ("Seeing it in 3D") |

## Why

- **Resupply runs mostly fail.** Of 419 resupply runs on Crimson Canyon from 2026-11-01 to 2026-11-08, 20%
  re-armed, 29% crashed, 37% were shot down and 14% ran out of round (Design 020, "Phase 6").
- **The operator flies the same ground and rarely crashes.** Below 1,000 m the operator crashed 6.3 times an
  hour against wingman's 47.2 ([Research 020](../research/020-the-operators-flying-as-the-terrain-reference.md)).
  The operator's flights are a record of where low flying is safe, and nothing keeps them.
- **The mesh height map predicts; a flown record proves.** Design 020's height map says where the ground
  should be. It has known gaps: Icebound's sea has no collider, Crucible's islands float over a kill floor,
  and Countdown's water plane is approximate. A game update can change a map before the meshes are rebuilt.
  A record of flights does not depend on the game's files.
- **No model is needed.** A flown sample makes no prediction. The aircraft was there and lived.

## Goals

1. A free-airspace record for each arena, built from every flight and improved by each one.
2. A query the flight planner can ask about any proposed path, with three answers: free, ground, not known.
3. A golden path to each resupply ring on each arena, and a resupply run that follows it.
4. Each step checked offline against recorded flights and crashes before anything flies.
5. A 3D view of each arena that a person can turn and fly through, showing the collision geometry, the free
   airspace and the golden paths together.

## Non-goals

- **No survey mission.** The record is fed by ordinary battles and the operator's flights (ADR 160).
- **No reconstruction from footage.** Dropped with the earlier design.
- **No replacement for Design 020.** Its height map, position fix and trajectory predictor stay. The record
  is a second source beside the height map, and the two check each other.
- **No `m` key in flight.** The full map is not opened during a battle ("The full map" below).
- **No learning to fly.** This is a record and a lookup.

## Design

```mermaid
graph LR
    L[Map layout per arena] --> P[Position fix each tick]
    MM[Minimap window] --> P
    C[Compass heading] --> P
    P --> S[Flown samples]
    A[HUD altitude] --> S
    S --> R[Free airspace record per arena]
    D[Crash sites] --> R
    R --> Q[Planner query]
    H[Mesh height map from Design 020] --> Q
    Q --> FP[Flight planner]
    O[Operator resupply flights] --> G[Golden paths per ring site]
    R --> G
    G --> F[Resupply path follower]
    P --> F
    R --> V[3D scene file per arena]
    H --> V
    G --> V
    V --> VW[Viewer]
```

In words: the position fix and the altitude of the same tick make a flown sample. Samples from every flight
build the record. The planner's query reads the record and the mesh height map together. Resupply flights
that worked become golden paths, and the follower flies them using the same position fix. The record, the
mesh and the golden paths are also written into one 3D scene file per arena, for a person to look at.

### The map layout

The layout is a top-down picture of the arena in the arena frame: the arena's centre at the origin, north
up, metres. There are three ways to get it.

| Source | State | Use |
|---|---|---|
| The game's own minimap texture (4,096 px, 10 km each way from the centre) | On hand for all six arenas (Design 020) | The layout wingman fixes against today |
| Minimap windows stitched together | Measured 2026-10-03: three battles covered 241 to 337 sq km of the canyon, each joined from a single frame | The layout for an arena whose files are not unpacked, or after a game update |
| The full map display (`m`) | Reader built (`wingman/full_map.py`), dormant | An offline check of a fix. Not opened in flight |

Wingman uses the first where it exists. The stitched layout is the fallback, and the route this design
keeps open for a new arena. It needs no game files. Both are stored in the same frame, so the record and the
golden paths do not care which one a fix came from.

### Position

Position comes from Design 020's terrain service, unchanged: the minimap window, turned north-up with the
compass heading, is matched against the layout. This design adds nothing to it and depends on it entirely.

- **Rate.** One fix a battle tick (1.5 s) on the `TERRAIN:` line. The fix itself costs about 7 ms, so it can
  run more often where a follower needs it.
- **Lost.** Without a fix the position is carried for 2 s and then counted lost. A lost position records no
  sample and answers "not known".
- **After a death.** The minimap is off screen in the death camera, 5 to 8 s before the logged death.

### The free-airspace record

**A sample** is one tick's position fix with the altitude read on that tick: "an aircraft was at this place,
at this height, alive".

**The record** is a grid over the arena, 64 m to a cell (two minimap pixels; a starting value). Each cell
holds:

- the **flown floor**: the lowest altitude any accepted sample passed through the cell;
- how many separate passes reached within 50 m of that floor, and when the last one was;
- any **crash sample**: the altitude of a crash in the cell.

**What the record claims.** In a cell, air at or above the flown floor is free. Terrain is a surface, so if
an aircraft flew through at 400 m, the ground there is below 400 m and everything above is open. The one
exception is an overhang or arch. Design 020's height map marks those cells, and in them only the flown
altitude itself counts, not the air above it.

**Which samples count.** A wrong sample is dangerous: a river-level sample placed on a mesa top would call
low air free where there is rock. So a sample is accepted only when all of these hold:

- the tick has a real fix, not a carried position;
- the altitude reading is a clean one (the 2026-11-08 parser rule: digits with a unit, a minus sign kept);
- the altitude is not below the mesh ground under the fix (Design 020's `inside_ground` case, a fix off at a
  cliff or a stale altitude);
- the tick is not in the last 8 s before a death;
- between two fixes one tick apart, the cells on the straight line between them are filled with the higher
  of the two altitudes, never an interpolated lower one.

A cell's floor is trusted once two separate passes agree on it. On an arena with no mesh height map, that
two-pass rule is the only guard.

**Crash samples** come only from deaths the kill card names as a crash (`wingman/kill_card.py`). The death
label alone over-counts terrain ([ADR 143](../adr/143-classify-died-armed-deaths-enemy-fire-vs-terrain.md)).

**Who feeds it.** Every flight, whoever flies: wingman's battles and the operator's manual flying
(`GAME_BATTLE_MANUAL`). Free air is free for any aircraft, so one record serves every jet.

- Only a takeover inside a running wingman counts, with the steering keys.
- Backspace's standby (wingman stopped, MetalStorm left up) logs nothing (measured 2026-11-27: 0
  `TERRAIN:` and 0 `PADLOCK:` lines from 04:31 to 04:58). Flying in it never reaches the record or
  the golden paths.

**Built offline.** A tool reads the session logs and writes the record, by game content build and arena,
beside Design 020's data in the untracked `test_screenshots/terrain/`. It runs after each session, as the
round-score import does. Wingman loads the record at the start of a match and does not write to it in
flight.

**The two sources check each other.** No flown floor may be below the mesh ground of its cell, and every
crash sample should lie on it. A cell that breaks either rule is listed, and shows a fault in the fix, the
altitude or the mesh.

### The planner's query

The planner hands over a path: points with a position and an altitude, a few seconds of flight. That can be
one of Design 020's candidate manoeuvres, a straight leg to a marker, or a golden path. The answer is the
worst case over the path's points:

| Answer | Meaning |
|---|---|
| **Free** | Every point is at or above the flown floor of its cell, with the margins below |
| **Ground** | A point is at or below a crash sample, or inside the mesh ground |
| **Not known** | Anything else. The answer names the first point that is not known |

- **Margins.** A point is tested against the highest floor among the cells within 100 m of it, and must
  clear that floor by 50 m. Both are starting values, set from the offline scoring in phase 2.
- **Not known is never clear.** A cell nobody has flown says nothing. The planner then falls back on Design
  020's time to impact from the mesh, as it does today.
- **With the mesh.** "Free" from the record and "clear" from the mesh agree on most paths. Where the record
  says free and the mesh says impact, the mesh's known gaps are the likely cause, and the case is logged.
  Where the mesh says clear and the record says not known, the path is unproven, and a low-flying tactic
  may refuse it.
- **Cost.** A table lookup per point, inside the terrain service's 20 ms a tick.

The first users are the resupply run (below) and the chase's steer guard
([ADR 176](../adr/176-the-chase-asks-the-map-before-it-dives-or-turns.md)), which already asks the map
before a dive or a turn.

### Golden paths

**A ring site** is a place a resupply ring appears. On Crimson Canyon the re-arm fixes cluster at four
sites (Design 020): two in the river canyon at about 400 m altitude, and two on the plateau at about
1,600 m. The other five arenas' sites are found the same way, by clustering the fixes at `AIRCRAFT
RE-ARMED`.

**A golden path** is one flight through a ring site that re-armed and got out:

- a list of waypoints, one per fix: position, altitude, heading and speed;
- an **entry gate**, its first waypoint, at an altitude that can be reached safely from anywhere;
- the ring, and an **exit leg** from the ring back up to the transit altitude.

**How one is recorded.** The operator flies the ring by hand. Nothing else is needed: wingman already logs
the fix and the telemetry while the operator flies. Offline, each manual flight that re-armed gives a
candidate, cut from 30 s before the re-arm to 15 s after. A candidate becomes golden when:

- no crash or terrain warning followed it within 30 s;
- every waypoint leaves a way out: from that point, a wings-level climb to the transit altitude is free in
  the record or clear of the mesh (Design 020's "a pass that leaves a way out");
- the operator accepts it from the list the tool prints.

Wingman's own clean re-arms are candidates too. A site can hold several golden paths, from different
directions.

**The transit altitude** is one height per arena at which every cell is free: above the highest mesh ground
and the highest flown floor, with the margin.

**How wingman follows one.**

```mermaid
graph TD
    N[Missiles low] --> K[Pick a ring site and a golden path]
    K --> T[Transit to the entry gate at the transit altitude]
    T --> W[Follow the waypoints]
    W --> M[Marker in view takes the final steering]
    M --> X[Fly the exit leg]
    X --> B[Hand back to the mission]
    T --> AB[Abort and climb out]
    W --> AB
    M --> AB
    AB --> B
```

- **Pick.** The nearest site whose golden path has a reachable entry gate. No golden path for this arena
  means today's resupply run, unchanged.
- **Follow.** The follower aims at a point a few seconds ahead on the path. That point is given to the chase
  as its steering target, the way a marker is: the bearing to it against the heading is the horizontal
  error, and the path's altitude against the aircraft's is the vertical error. The chase's existing roll
  and pitch holds do the flying. The airbrake holds the path's speed where the aircraft is faster.
- **The ring.** Once the resupply marker is in view and near the path, today's marker steering takes the
  ring. The path has done its work by lining the aircraft up at the right height and speed.
- **Exit.** After the re-arm the follower flies the path's exit leg, not a fixed climb.
- **Abort.** The follower gives up and climbs out when the position is lost for more than 2 s, the aircraft
  is more than 300 m off the path or 100 m below it, or the terrain service warns. Every golden waypoint
  was accepted with a free climb-out, so there is always one to fly. The values are starting values.

Design 020 found that 88 of 121 resupply crashes on Crimson Canyon came more than 8 s after the marker last
had the steering: after the approach was abandoned, not on it. The exit leg and the abort are aimed at
those.

### What is logged

- `AIRSPACE:` on each battle tick in shadow: the query's answer for the current flight path and the cell's
  flown floor.
- `GOLDENPATH:` while a path is followed: the site, the waypoint, the cross-track and altitude errors, and
  the reason for an abort.

### Seeing it in 3D

The record, the height map and the golden paths are tables and lists. A wrong one is hard to spot in
numbers and obvious in a picture: a flown floor inside a rock wall, a golden path that clips a ridge. So a
tool exports each arena as one 3D scene.

**Format: glTF 2.0 binary (`.glb`).** One file per arena, in metres.

| Format | Fit | Why |
|---|---|---|
| **glTF binary (`.glb`)** | Chosen | One compact file. Named layers that a viewer can switch on and off. Colour and see-through materials. A picture draped on a surface. Opens in Blender, F3D and web viewers |
| OBJ | Second choice | Holds triangles, named groups and colours (in a second `.mtl` file). It is text, so a 2-million-triangle arena is well over 100 MB, and see-through surfaces are handled unevenly |
| STL | Collision geometry only | Triangles and nothing else: no colour, no layers, no see-through. It cannot show free airspace over the ground in one file. Useful only to hand the bare terrain to a CAD tool or a 3D printer |
| STEP | Not suitable | Made for exact CAD solids. A terrain of half a million to two million triangles is not that, and the files and load times would be very large |

The tool can also write OBJ or STL of single layers on request, for a program that does not read glTF.

**What the scene holds.** Each row is a named layer.

| Layer | From | Drawn as |
|---|---|---|
| `collision` | The game's collision triangles, as unpacked (Design 020): 0.25 to 2.1 million per arena | Solid grey. The exact shapes, with arches and overhangs |
| `ground` | The 16 m height map wingman looks heights up in | A surface with the arena's minimap picture draped on it. Shown beside `collision`, it shows where the height map differs from the real shapes |
| `water` and `arena_edge` | The map's water plane and the 10 km ring | A see-through blue plane and a thin ring |
| `flown_floor` | The free-airspace record | A see-through surface at each flown cell's floor, coloured by its height above the ground. Cells seen on one pass only are fainter. Cells never flown have nothing over them |
| `crash_samples` | The record | Red markers at each crash's place and height |
| `ring_sites` | The clustered re-arm fixes | A ring at each site |
| `golden_paths` | One layer per path | A tube 20 m thick with the entry gate, the ring and the exit leg marked. Tubes, because viewers draw plain lines a pixel wide or leave them out |
| `runs` (optional) | One session's log | That session's resupply runs as tubes, coloured by how they ended. For reviewing a run against the golden path |

- **Free airspace is drawn as its lower edge.** The free air is everything above `flown_floor`. Drawn as a
  solid block it would hide the ground and the paths.
- **True scale.** No vertical stretch: an arena is 20 km across with about 2 km of relief, which reads well
  as it is.
- **Axes.** glTF is Y-up. The arena frame's x (east) and height map to glTF's x and y, and north is written
  as glTF's minus z, so the map is not mirrored. Blender shows it with north along its y axis.
- **Size.** Tens of megabytes per arena. The `ground` layer is thinned to 32 m cells for the file.

**Viewer: Blender.** It is free and opens `.glb` directly. Each layer appears by name in its outliner with
an eye icon to hide or show it. The walk and fly navigation follows a golden path at cockpit height, and
the measure tool reads a clearance between a path and a wall.

- **For a quick look: F3D**, a small viewer that opens the same file from the command line
  (`f3d crimson-canyon-airspace.glb`). It shows everything at once, without per-layer switches.
- **Neither is installed on VEDA.** Ubuntu's own packages have both (Blender 5.0, F3D 3.2). Installing one
  is the operator's call.
- **With nothing installed:** the tool can also write a single web page with the same layers, using the
  plotly package wingman already has. It opens in any browser, the legend switches layers, and hovering
  reads a point's position and altitude. It is slower than Blender on the full collision geometry, so it
  carries the `ground` layer in place of `collision`.

**The jet in the scene, live (added 2026-11-26).** `make airspace` serves a page at
`http://127.0.0.1:8765/` that draws the arena's `.glb` with three.js, a browser 3D library. Nothing
is installed.

- It shows the jet as wingman logs it: an arrow along its track, its trail since the last spawn, and
  a line down to the ground.
- A readout gives altitude, the ground under the jet, height over the ground, speed, heading, whether
  the position is fixed, and how far the jet is above or below the record's flown floor.
- It follows `wingman.log` and switches arenas with the match. `LOG=<archived log>` replays a session
  instead, `SPEED=8` times real time by default, from `START=HH:MM` if given.
- It only reads the log, the records and the scenes, so it is safe beside a running session. It is
  also the by-eye check of phase 1, and the place to watch phase 5's follower.
- The server is `scripts/airspace-view.py` (standard library). The page is `scripts/airspace-view/`.
- three.js 0.162 is kept untracked in `test_screenshots/terrain/tools/web/three/`. It is the last
  release that also runs on WebGL 1, the only WebGL a headless software browser could give on VEDA, so
  the page can be checked without a GPU.
- A reading the plausibility filter rejected is kept off the jet. Four of them, at 13,877 to 23,824 m,
  drew the trail into the sky in the first replay.

**Where it lives.** The tool is `export_scene.py`, beside the other terrain tools in the untracked
`test_screenshots/terrain/tools/`. It writes `<arena>-airspace.glb` into the arena's data folder. The
`.glb` is written with numpy alone (the format is a short JSON header and one block of numbers), so it
adds no dependency.

## Phases

Each phase has a check that can fail. Nothing flies before phase 5.

| Phase | What | Check |
|---|---|---|
| 0 | Layout and position | Done by Design 020 for six arenas. Open here: confirm fixes are logged while the operator flies |
| 1 | Build the record offline from the logs on hand, and export the 3D scene | Coverage per arena by altitude band. No flown floor below the mesh ground. Crash samples on the ground. By eye in the scene: no flown floor inside rock |
| 2 | The query, scored offline | On recorded crashes and ordinary flight: how many crash approaches were "not known" or "ground" in their last seconds, against how often ordinary flight is. Sets the cell size and margins |
| 3 | The query in shadow | `AIRSPACE:` live on every arena, within the tick budget |
| 4 | Golden paths recorded | The operator flies each ring site. Every site on an arena has a path that passes the three rules, and is looked over in the 3D scene before it is accepted |
| 5 | The follower in shadow, then flown | Shadow: errors against the golden path on ordinary resupply runs. Flown: a per-round trial, arms drawn per round, on re-arms and crashes per run against the baseline above |
| 6 | The planner uses the query for other paths | The chase's dives and control-point approaches |

Phase 0's open item and phase 1 were done offline on 2026-11-26 ("Phase 1 results" below). Phases 2, 4 and 5 followed (results below); phase 3 was not built, because phase 2 found the record cannot gate a path. Phase 6 waits: both followers flown in phase 5 cost re-arms (2026-12-07).

## Phase 1 results (2026-11-26)

Built from the 88 session logs on hand (2026-11-18 07:55 to 2026-11-26 14:29, wingman 1.9.4 to 1.9.5,
game content build 2026-10-28_08-50). The logs of 2026-11-07 to 11-15 named in "Status" have been
rotated away. All figures are measured on these logs.

```bash
uv run --active python scripts/airspace-record.py                 # all logs/*.log; writes <arena>-airspace.npz
uv run --active python test_screenshots/terrain/tools/export_scene.py \
    test_screenshots/terrain/content-2026-10-28_08-50/crimson-canyon-day/crimson-canyon-airspace.npz --html
```

The build takes 14 s. The record lives in the arena's data folder, beside its height map.

**The logs do not keep, so each log's samples are cached.**

- Wingman deletes its oldest rotated logs at each start (`capture_budget.rotated_logs`, 2,048 MB). That
  keeps about eight days of looped sessions.
- So a record rebuilt from `logs/*.log` alone forgets every older flight. The 2026-11-07 to 11-15 logs
  were already gone. At 18:26 on 2026-11-26 the 11-18 07:55 log was deleted in the middle of a
  rebuild: the build crashed, and Countdown lost 153 samples.
- Each rotated log's extraction is now kept in the untracked
  `test_screenshots/terrain/airspace-samples/` (1.9 MB for 119 logs), keyed by the log's name, size and
  mtime. A deleted log keeps counting, and a log that disappears mid-build is skipped.

**How the rules were applied.**

- A sample's altitude is the higher of the two clean HUD readings logged either side of its fix, each
  within 2 s. A climb read late then never lowers the floor. A reading the plausibility filter rejected
  is not clean.
- A death is the `RespawnLatency` edge minus its `no_digits_for`. The 8 s before it, and the death camera
  up to the edge, are left out.
- `GAME_BATTLE_EJECT` is "missiles empty", not a death. The resupply run is flown in it, so it counts.
  (Leaving it out dropped 88% of one session's fixes on the first build.)
- A pass is one life's visit to a cell. A cell's trusted floor is the second-lowest pass's lowest
  altitude: two lives agree that the ground is below it.
- Two rules not in the design, each counted: a fix that both its neighbours reach only above 700 m/s
  is dropped (none were), and the line between two fixes is not filled when the step is that fast (16
  steps).

**Phase 0: the fix is logged while the operator flies.** In `GAME_BATTLE_MANUAL`, 7,713 of 12,376
`TERRAIN:` lines held a fix (62%), and 6,096 became samples.

**Fixes to samples.** 121,092 fixes. 78.1% were accepted, 12.3% fell in the 8 s before a death, 7.0%
had an unclean reading beside them and 2.5% had no reading within 2 s.

| Arena | Samples (manual) | Flown, sq km | Trusted, sq km | Inside the ground | Ring sites |
|---|---|---|---|---|---|
| Crimson Canyon | 22,620 (2,134) | 118 (38%) | 85 (27%) | 0.66% | 4 |
| Stone Forest | 27,007 (2,449) | 133 (42%) | 98 (31%) | 0.39% | 5 |
| Countdown | 17,806 (914) | 121 (39%) | 77 (25%) | 0.26% | 3 |
| Crucible | 25,578 (571) | 60 (19%) | 45 (14%) | 3.4% | 3 |
| Stormbreak | 1,335 (22) | 10 (3%) | 3 (1%) | 0.15% | 0 |
| Icebound, with snow | 285 (6) | 2 (1%) | 0 | 0 | 0 |

The percentages are of the 314 sq km inside the 10 km ring. "Inside the ground" is the share of samples
more than 30 m under the mesh's top surface and outside any overhang gap. Such samples are dropped: a
fault in the fix, the altitude or the mesh.

**Icebound and Stormbreak barely fix.** 0.8% of Icebound's `TERRAIN:` lines (184 of 22,003) held a fix,
1.0% on its snow variant and 5.2% on Stormbreak (1,741 of 33,590). Nearly all the rest were
`weak-match`. The other four arenas fixed on 77% to 84%.

- So none of their 79 re-arms was placed, and neither arena had a ring site.
- **Cause found the same day (measured): both minimaps are zoomed in**, about 24 m/px at 320 against
  the shared 34, as Crucible's is. On that day's black-box frames, 57% and 67% fixed at 24, against 1%
  at 34 (Design 020, Phase 6, under "Crucible is blind").
- Their entries now carry `mpp_at_320px: 24`. The next session's live fix rate is the check.

**Coverage follows the fighting, as the risks said.** Most trusted cells are high. On Crimson Canyon,
11,111 trusted cells have their floor 1,000 m or more over the highest ground in the cell, and 7,161
between 300 and 1,000 m. Only 1,853 are under 300 m (7.6 sq km).

**Check: no flown floor under the mesh ground. Passes, with a finding about the cell size.**

- No cell's floor lies under all of the ground in its cell. Each sample, and each point filled between
  two fixes, is tested against the 16 m height map before it counts.
- A filled point fell inside the rock for 0.2% to 0.7% of the fill on the canyon arenas, and 3.2% on
  Crucible.
- **A 64 m cell is coarser than the ground.** On Crimson Canyon, 224 trusted cells hold rock higher than
  the trusted floor somewhere inside them. Over all flown cells, the rock rises a median of 353 m above
  the floor (p90 927 m). The other arenas have 72 to 301 such trusted cells.
- So the claim "air above the floor is free" holds where the aircraft flew, not across the whole cell.
  The phase 2 query must test each point against the 16 m mesh too, or use smaller cells (open
  question 1).

**Check: crash samples on the ground. Fails.**

- Crash samples come from deaths with no kill card, placed at the last fix within 4 s, carried to the
  death.
- Few lie near the ground: 14% within 100 m on Crimson Canyon (33 of 241), 18% on Stone Forest, 22% on
  Countdown and 3% on Crucible.
- A fix under 1 s old does not fix it. On Crimson Canyon those 54 crashes sit a median of 367 m above the
  ground under them.
- Inferred: "no kill card" holds deaths that were not terrain crashes (ADR 143 says the label
  over-counts), and a carried last fix can be the wrong side of a wall.
- Until a crash is placed better, the query's **Ground** answer comes from the mesh alone, not from
  crash samples.

**Ring sites.** The last fix 3 to 6 s before `RESUPPLY: confirmed ammo`, clustered within 1,200 m, with
at least two re-arms per site. On Crimson Canyon two sites agree with Design 020's measurement:

| Site | Here | Design 020 |
|---|---|---|
| Plateau | (533, -1096) at 1,600 m, 29 re-arms | (324, -1252) at 1,598 m |
| River | (-3190, 3136) at 392 m, 4 re-arms | (-3082, 3087) at 395 m |

The other sites found:

- **Crimson Canyon:** (-51, -5304) at 1,431 m and (-727, -3624) at 1,792 m. Design 020's (3227, -3154)
  river site had no re-arms in these logs.
- **Countdown:** (2797, -3290) at 1,114 m; (-2885, 3357) at 1,106 m; (19, 566) at 871 m.
- **Crucible:** (2638, 94) at 643 m; (-156, 45) at 1,695 m; (-3756, 53) at 886 m.
- **Stone Forest:** (3024, -3107) at 848 m; (-4126, -132) at 1,653 m; (3000, 4142) at 2,005 m;
  (-472, 107) at 1,885 m; (-1760, 332) at 2,087 m.

This answers open question 4 for those four arenas. Whether the sites move with the game mode is still
open.

**The 3D scene.** One `<arena>-airspace.glb` per arena (34 to 68 MB) with these layers:

- `collision`, `ground` (with the minimap draped on it), `water` and `arena_edge`;
- `flown_floor` (trusted, drawn at the trusted floor) and `flown_floor_one_pass`;
- `crash_samples`, `rearm_points` and `ring_sites`.

An independent glTF reader (trimesh) loads all the layers. Crimson Canyon has 562,242 collision
triangles, the count in Design 020. The by-eye check against rock is still owed: no viewer is installed
(open question 9). Until one is, `<arena>-airspace.html` (plotly, any browser) and
`<arena>-airspace-top.png` show the record. There is no `golden_paths` layer yet (phase 4).

## Phase 2 results (2026-11-26)

**Verdict: the record cannot gate a planner's paths yet.**

- Its "not known" answer separates crashes from enemy kills no better than chance.
- It proves only about a quarter of ordinary paths free.
- The terrain signal is the mesh's: "ground" came before 44% of crash approaches, 9% of killed
  approaches and 4% of ordinary ticks.
- So for now the record's use is the flown corridors, the golden paths. It is not a general gate.
- The settings stay at **64 m cells, no side margin, 50 m up and two passes**.

**How it was scored.** `scripts/airspace-score.py` holds out each of the 9 days of logs on hand
(2026-11-18 to 11-26, 88 logs) in turn. The record for that day is built from all the other days,
so a flight never vouches for its own path.

- Each battle tick with a fix and a clean altitude asks the query (`AirspaceQuery`) about the
  straight 3 s path ahead, on the track and climb of the step before it.
- A *crash approach* is the last 8 s before a death with no kill card. A *killed approach* is the
  same before an enemy's kill: the control.
- *Ordinary* ticks have no death in the next 10 s.
- The sample: 795 crash approaches, 2,203 killed approaches and 82,228 ordinary ticks. All figures
  are measured.

| Cell / side / up, m | Crash approaches not free | Killed approaches not free | Ordinary ticks not free |
|---|---|---|---|
| Mesh "ground" alone | 44% | 9% | 4% |
| 64 / 0 / 50 | 94% | 89% | 76% |
| 64 / 100 / 50 (the design's starting values) | 98% | 95% | 90% |
| 128 / 0 / 50 | 83% | 64% | 52% |
| 64 / 0 / 50, one pass trusted | 88% | 75% | 60% |
| 128 / 0 / 50, one pass trusted | 74% | 50% | 37% |

**"Not known" is coverage, not terrain.** With the mesh's share taken out, "not known" alone came
before about as many killed approaches as crash approaches at every setting. A 3 s path is about
600 m. The flown tracks are stripes, so most paths cross a cell nobody has flown twice.

**The settings.**

- **Side margin 0.** 100 m cost 14 points of ordinary flight at 64 m and separated nothing.
- **Cells of 64 m, not 128 m.** 128 m proves twice as much, but none of the gain separates crashes,
  and it blurs canyon floors that are already coarse at 64 m (phase 1).
- **Two passes kept.** Trusting one pass freed 16 points of ordinary flight and bought no
  separation, so the guard against a misplaced sample stays.

**Coverage grows with data, and has not levelled off.** The share of ordinary paths proved free,
with the last two days held out and the record built from only the days before them:

| Days of record | 64 m cells | 128 m cells |
|---|---|---|
| 1 | 3% | 8% |
| 2 | 6% | 16% |
| 4 | 13% | 33% |
| 7 | 22% | 44% |

**The record is empty where it matters most.** Ordinary ticks not free at 64 / 0 / 50, by what was
being flown:

| Flying | Not free | Ticks |
|---|---|---|
| The chase (`GAME_BATTLE`) | 44% | 6,847 |
| Missiles empty (`GAME_BATTLE_EJECT`) | 77% | 57,878 |
| Resupply runs | 82% | 12,072 |
| The operator's own flying | 95% | 5,431 |

Resupply runs go low, into the canyons, and the record is mostly high air. The operator flies where
wingman does not. That is the risk "Coverage follows the fighting", now measured.

**What this changes.**

- Phase 3, a live `AIRSPACE:` line, would mostly print "not known". It waits until the record is
  denser.
- Phase 6, the planner using the query for other paths, waits on the same.
- Phase 4 goes next. A golden path is flown air by construction, so it needs no coverage around it.
  The record then checks only each waypoint's way out.
- The cache keeps every log, so the record keeps growing. Re-score as it does:
  `uv run --active python scripts/airspace-score.py`.

## Phase 4 results (2026-11-26, candidates only)

**113 candidates, none accepted yet.** `scripts/airspace-golden.py` cuts every re-arm on record from
30 s before the re-arm point to 15 s after: 318 re-arms, pruned logs included. It applies the
design's rules to wingman's own re-arms, as "How one is recorded" allows.

| Arena | Re-arms | Candidates | Rejected: no way out | Gap | Crash within 30 s | No life |
|---|---|---|---|---|---|---|
| Stone Forest | 127 | 54 | 17 | 55 | 6 | 7 |
| Countdown | 66 | 30 | 11 | 18 | 6 | 7 |
| Crimson Canyon | 42 | 15 | 13 | 13 | 6 | 2 |
| Crucible | 83 | 14 | 47 | 37 | 15 | 9 |

A re-arm can be rejected for more than one reason, so a row's counts can add up to more than its
rejected re-arms.

- **Way out.** From every waypoint, Design 020's climb (22 deg/s to 50 deg, `fly_candidate`) must reach
  the transit altitude without meeting the mesh.
- **Transit altitude.** The arena's highest mesh ground inside the 10 km ring, plus 50 m. The design's
  "and above the highest flown floor" is left out: one cell flown only at 5,000 m would set it.
- **Gap.** More than 4.5 s between waypoints, which is two missed ticks.
- **No life.** No accepted sample within 2 s of the re-arm point.
- **Not yet applied:** "no terrain warning within 30 s". The record's cache holds no warnings.
- Crucible fails the way out most: climbs from beside its islands meet the islands.

**Re-arms flown by hand were never recorded (found and fixed offline the same day).**

- Wingman logs `RESUPPLY: confirmed ammo` only from its own pursuit, so 1 of 318 re-arms on record had
  been flown by hand.
- The record builder now also finds them from the tick line's missile count, which is read in manual
  flight too: a stable count rising to a stable higher one, at most 12 (`manual_rearms`). That found
  151.
- A rack switch moves the count as well, so a hand-flown re-arm counts only within 1,200 m of a ring
  site that wingman's own confirmed re-arms mark (78 are), and ring sites come from confirmed re-arms
  only.
- 9 of the 78 became candidates. Most failed the way-out rule.
- **2026-12-01: a ring flown only by hand never became a site.** At 03:46:46 and 03:47:39 on Crimson
  Canyon the operator re-armed twice by hand at a ring near (3,390, -2,800). Wingman had confirmed one
  re-arm there in 118 on the arena, and a site needs two within 1,200 m, so the ring had no site and
  no golden path (measured).
  - **Fix:** the tick line now carries the selected weapon (`wpn=`, ADR 180's panel read).
  - A hand-flown re-arm is `held` when one weapon name reads from 4.5 s before the count's rise to
    3 s after it, on both sides; an OCR slip counts as the same name (`weapon_held`).
  - A held re-arm counts toward ring sites as wingman's own does, and is not marked `unconfirmed`.
  - Letting any hand-flown re-arm back a lone confirmed one was rejected: it would add 19 sites across
    the arenas, several 1,800 to 2,800 m up.
  - Logs before the change carry no name, so this ring needs one more re-arm there, by hand or by
    wingman. With the two re-arms of 03:46 and 03:47 held, Crimson Canyon gains a site at
    (3,390, -2,811) from 3 re-arms.
- **2026-12-01, later: the name rule above was wrong; re-arms by hand are now confirmed live.** The
  operator's session from 06:52 flew its first three rounds by hand with `wpn=` on the tick lines
  (measured):
  - The record already had the flight. The manual flight logged position fixes and altitudes as
    wingman's own does (161 fixes and 168 altitudes in round 1), so only the re-arm confirmation was
    missing.
  - `weapon_held` passed 9 count rises. 5 were not re-arms: a switch to the rocket pod with its count
    falling as it fired (06:57:45, 07:05:08, 07:11:16, 07:11:22), and a respawn's full racks
    (06:56:28, "DIED ARMED"). One name either side of the rise did not tell them apart.
  - **Fix:** `HandRearmWatch` (`wingman/resupply.py`) confirms a re-arm by hand as `MissileUrgency`
    confirms wingman's own. A count read on 3 OCR reads must sit above the count last confirmed on
    the same rack. The rack is the panel name: a different name on two reads is a new rack with no
    count. An unread count, the respawn screen, or leaving GAME_BATTLE_MANUAL starts the watch over,
    and a count over 12 (rocket pods) is no read.
  - The re-arm is dated by its first read above the old count, not its confirmation: by hand it may
    be fired at once (07:10:39, 1 rose to 6 and fell to 5; 3 confirmed 11 s later).
  - It runs live in the BT tick and logs `RESUPPLY: confirmed by hand ammo= was= wpn= rose=`. That
    is not `confirmed ammo`, so wingman's own re-arm counts and trials do not change.
  - `scripts/airspace-record.py` takes those lines as `held` re-arms. A log written before the
    watch (no `RESUPPLY: hand re-arm watch on` line) has its tick lines replayed through the same
    class. The other count rises stay as unconfirmed paths.
  - On the 06:52 log the watch confirmed 4: three within 210 to 610 m of existing Crimson Canyon
    sites, and one at (3,527, -3,442), 490 m from wingman's lone re-arm at the ring above. With that
    log, Crimson Canyon gains a sixth site at (3,448, -3,211).
  - Not covered: a re-arm taken with the rocket pod selected, because its count is no read, as in
    wingman's own rule.

**The way-out rule stays the climb, and it binds because of how wingman flies (measured, all cuts with
8 or more waypoints).**

- Design 020's full way-out set (climb, a turn either way, a turn with a climb, clear for 5 s) added 0
  to 2 candidates per arena.
- Neither rule separated cuts that ended in a crash from clean ones, on 5 to 10 crashes per arena.
- The failing waypoints are not near the mesh: the median is 467 m over the top surface on Crimson
  Canyon and 471 m on Stone Forest.
- Nor is it the noise in the climb rate: flying every waypoint level freed only 1 to 13 more clean cuts
  per arena.
- From those points, no manoeuvre at wingman's measured rates (turns about 10 to 12 deg/s, the climb
  to 50 deg) clears the terrain in time. The aircraft got through by flying harder than wingman can.
  The operator's low passes do that most.
- Such a path is safe for wingman only if it never aborts, so the rule keeps rejecting it. The full set
  stays available as `candidates_for(..., rule="any")`.

**Reviewing and accepting.**

- `make airspace-build` (also run after every session) writes `<arena>-golden-candidates.json` and draws the
  candidates as the scene's `golden_candidates` layer: amber tubes, off by default in the viewer.
- `scripts/airspace-golden.py --accept ARENA:ID` copies one into `<arena>-golden.json`. It is drawn as
  `golden_paths` (gold tubes) with `golden_entry_gates` at the first waypoint.
- In the live view (`make airspace`), clicking an amber tube opens its details: the time, the ring
  site, the waypoints, the lowest point, who flew it, and the command that replays it.
- The panel's "Accept as golden path" button does what `--accept` does. It matches the log and the
  re-arm time as well as the number, because the list renumbers as logs are added. The tube turns
  gold, and the arena's scene is re-exported in the background.
- That button is the only thing the viewer writes.
- The operator accepts. Nothing is accepted by the tool.

## Automatic golden paths, scored (2026-11-27)

**Operator, 2026-11-27:** "can we accept golden paths automatically by using all golden paths and
rejecting those that result in a crash and assign points: paths with more likely deaths are less
golden". This replaces "the operator accepts it from the list the tool prints" (Golden paths).

**Measured first: what decides how a resupply run ends at a ring.** 734 resupply runs in the logs on
hand reached a ring site wingman had confirmed. 197 re-armed cleanly (no death in the next 30 s), 206
crashed and 331 were killed.

- **The ring site matters most.** Crashes ran from 7% at one Stone Forest site to 58% at Crimson
  Canyon's plateau site, wingman's busiest.
- **The side it is approached from matters at some sites.** Sides are eight sectors of 45 deg, taken
  from the track over the 6 s before the run's closest point to the site.
- **A side names the heading, not where the run came from.** It is the sector of the direction of
  travel, so side SW arrives from the north-east. This section and the viewer said "from the SW"
  until 2026-11-27; the scores were right, only the wording was wrong (path 3 on Stone Forest:
  side SW, heading 219 deg).
- A permutation test found the side changed the crash rate beyond chance at 3 of 14 sites (p 0.045,
  0.014 and 0.021; about one would come by luck). It did not at the three busiest (p 0.99, 0.23 and
  0.95).

**So a path's score is layered** (`side_scores` in `scripts/airspace-golden.py`).

- The score is the chance of a clean re-arm from the path's side of its ring site.
- A crash counts whole against a side and an enemy's kill half.
- The arena's runs anchor each site's score, and a site's anchor each of its sides', with 4 runs of
  weight at each step. A side with few runs takes its site's score, and the site record does most of
  the work.
- Every candidate that passes the rules is a golden path, best score first, in `<arena>-golden.json`.
  The rules are a path's own crash within 30 s, the way out, gaps and the life.
- The operator's accept now pins a path, preferred whatever its score and kept across rebuilds.
- The follower is to take the best-scoring path into the ring wingman already chose. Choosing the
  ring by score showed no gain on held-out days ("Phase 5a" below), so it is not part of the follower.

| Arena | Ring sites, clean re-arm chance (runs) | Best path into the best site: heading, score |
|---|---|---|
| Stone Forest | 0.63 (62), 0.59 (83), 0.50 (45), 0.33 (14), 0.15 (27) | SW (in from the NE), 0.80 |
| Countdown | 0.48 (37), 0.25 (24), 0.25 (135) | W (in from the E), 0.69 |
| Crucible | 0.46 (17), 0.44 (52), 0.25 (97) | SW (in from the NE), 0.65 |
| Crimson Canyon | 0.15 (104, the plateau), 0.19 (21), 0.12 (14) | E (in from the W), 0.23 |

- **"Clean" includes surviving the enemy.** The score mixes terrain with combat exposure, as the
  operator's "more likely deaths" asks. The terrain part alone is the crash share at each level.
- **Crimson Canyon's rings are nearly lost causes from every side.** It is the arena where choosing
  the ring, or waiting, may beat any path.
- The runs are cached with their log, as the samples are (2026-11-27, cache version 6), so a pruned
  log's runs keep counting. The 13 logs pruned before this keep their samples but not their runs.
- Stormbreak got its first ring site on 2026-11-27: a clean re-arm chance of 0.04 over 10 runs, near a
  lost cause like Crimson Canyon's.
- **Variants that share a minimap texture share a record** (2026-11-27, `wingman.airspace.arena_keys`).
  That covers the record, its ring sites and its golden paths. The key used to come from the height map,
  so Icebound Snow, which has its own height map, had its own record. It held 2 hand-flown re-arms, no
  ring site and no golden path, while Icebound had 30 re-arms and 6 paths.
  - The two height maps differ by over 5 m in 499 of 2.56 million cells.
  - Snow's two re-arms were 320 and 968 m from Icebound's ring site.
  - Snow keeps its own height map for its live fix and time to impact (Design 020). The record uses
    Icebound's.
  - Extractions cached under the old key pool into the arena when loaded.
  - The rebuild took Icebound from 30 re-arm points to 36 and from 3,301 samples to 3,785.
  - The old `arctic-3-snow-*` files are left on disk and nothing reads them.
- The scene draws every path coloured by score (`golden_paths`), with a gate at the best path into
  each ring. The viewer's panel shows the score and the counts behind it.

## Phase 5a: is choosing by score worth flying? (2026-11-27, offline)

**The side is, the ring is not.** Taking the best-scoring side into the ring wingman already chose is
worth building the follower for. Switching to a better-scoring ring showed no gain.

`scripts/airspace-gain.py` holds out each day of resupply runs in turn and scores it with
`side_scores` built from the other days only, so no run vouches for itself. A side or ring counts as
known only with 5 runs on the other days. Over 737 runs at a ring site on 9 days (measured):

| Held-out score of the run's own side | Runs | Clean re-arm |
|---|---|---|
| 0.00 to 0.25 | 283 | 17% |
| 0.25 to 0.40 | 168 | 18% |
| 0.40 to 0.55 | 104 | 38% |
| 0.55 to 1.00 | 182 | 44% |

- **The scores carry over to days they never saw**, from 0.40 up. Below that they do not separate
  runs.
- **Runs from the best known side of their ring re-armed cleanly 41% of the time** (135 runs),
  against 24% from another side (561).
- **Most of that gap survives taking out the ring.** The test compares within each ring
  (Mantel-Haenszel over 12 rings), so an easy ring cannot flatter its best side. The best-side runs
  had 56 clean re-arms against 43.5 expected from their rings' rates: z 2.83, odds ratio 1.93.
  That is about 9 points more clean re-arms on each run that takes the best side.
- **The ring choice showed nothing.** Runs that went to the best-scoring known ring within reach
  re-armed cleanly 26% of the time (448 runs). Runs that had a better-scoring ring within reach and
  went elsewhere re-armed 28% (289). "Within reach" is the straight-line distance from where the run
  began, no more than 2 km further than its own ring. That rule is crude, but it is the only reach
  measured.
- The expected clean re-arm by score rises from 0.36 to 0.46 for the best side (+0.10), and to 0.54
  for the best ring (+0.18). Only the first of these is borne out by the realised runs. The +0.10
  agrees with the 9 points measured within each ring.

| Arena | Runs | Clean | Own side | Best side at its ring | Best ring in reach |
|---|---|---|---|---|---|
| Stone Forest | 233 | 40% | 0.53 | 0.63 | 0.73 |
| Countdown | 191 | 22% | 0.31 | 0.42 | 0.49 |
| Crucible | 166 | 27% | 0.36 | 0.46 | 0.59 |
| Crimson Canyon | 137 | 12% | 0.15 | 0.26 | 0.27 |
| Seastacks | 10 | 0% | 0.18 | 0.18 | 0.18 |

The side was the run's own approach over its last 6 s, not a choice. Whether the follower can make
wingman arrive from a chosen side is open question 6; Phase 5b's shadow measures it.

## Phase 5b: the golden paths in shadow (built 2026-11-27)

`wingman/golden_path.py` logs one `GOLDENPATH:` line on each tick of a resupply run that has a
terrain fix. Nothing steers by it.

```
GOLDENPATH: map=STONE FOREST ring=0 ring_m=2350 ring_off=12 heading=SW best=#3 side=SW score=0.75 on_side=yes off_m=420 dalt=+130 paths=31
```

- **The run** is the pursuit's own flag: seeking a resupply marker, or the missiles spent
  (`Controller.resupply_run_active`, set each pursuit cycle and cleared when the pursuit ends).
- **The ring** is the nearest ring site within 45 deg of the aircraft's heading, or the nearest one
  when none is ahead. `ring_off` is how far it lies off the heading, so an offline pass can keep only
  the ticks that clearly point at a ring. The heading is the track of fixes over the last 6 s, as a
  path's side is; it is fed on every fix, so a run's first tick has one.
- **The best path** is the first path at that ring in `<arena>-golden.json`: pinned first, then by
  score. `on_side` says whether the aircraft's heading is in that path's sector, `off_m` is its
  horizontal distance from the path and `dalt` its height above the path's nearest point.
- `dalt` is given only within 500 m of the path. The first live lines (Crucible, 18:12) were 1.4 to
  2.1 km off path #66. There the nearest point in plan flipped between the path's re-arm end and its
  transit climb, so `dalt` swung -1529, -347, -1542 and +343 m while the HUD read a smooth climb
  from 1,251 to 2,097 m (measured).
- The golden file now carries its ring sites (`sites`). A file written before that takes each site
  from where its paths re-armed. Wingman reads the file once per arena and checks it for a rebuild
  once a minute, so the after-session rebuild reaches the next session.
- `terrain_service.golden_paths.enabled` turns it off. Live only, as the terrain service is.

### Phase 5b results (2026-11-28, offline)

**There is room for a follower, but only late in the run.** Wingman almost never arrives on the best path's
heading. It knows the ring it will reach about 10 to 20 s out, and at 20 s it is 2 km off the best path.

`scripts/airspace-shadow.py` reads the `GOLDENPATH:` lines of each resupply run. It cuts the runs and
decides how each ended by the record's own rule (`run_outcome` in `airspace-record.py`). The arrival is
the last line 3 s before the confirmed re-arm, the moment the record takes as the re-arm's place. Later
lines already name the next ring ahead. The data is 8 logs from 2026-11-27 17:54 to 11-28 05:32, with 169
resupply runs, 140 of them with lines (all measured):

| How the run ended | Runs |
|---|---|
| Re-armed: clean / crashed within 30 s / killed within 30 s | 14 / 4 / 9 |
| Killed before re-arming | 76 |
| Crashed before re-arming | 40 |
| The round ended | 26 |

- **2 of 20 arrivals came in on the best path's heading** (10%). 25 of the 27 re-arms had an arrival line,
  and 21 of those were at a ring with a golden path. In plan the arrivals were close to that path
  (median 126 m off, quartiles 74 to 284 m), because the paths converge at the ring.
- **Before the arrival:**

| Before the re-arm | Lines | Already named the ring | On the best path's heading | Off the best path (median, quartiles) |
|---|---|---|---|---|
| 10 s | 21 | 16 (76%) | 2 of 16 | 620 m (504 to 845) |
| 20 s | 18 | 12 (67%) | 3 of 12 | 2,020 m (674 to 2,473) |
| 30 s | 6 | 1 | - | - |

- **Runs are short.** A run that re-armed lasted 27 s (median, quartiles 22 to 33 s), so 30 s out is
  usually before the run began. A run that died lasted a median 11.5 s.
- **Most runs never reach a ring.** 116 of 169 died before re-arming. 36 of those died within 1.5 km of the
  ring they were heading for (18 crashes, 18 kills), 37 farther out, and 43 had no line in their last 2 s.
  The 18 approach crashes are where flying a golden path (proven free air) could help besides the side.
- Clean re-arms by arrival heading, 1 of 2 on the best heading against 11 of 18 on another, are far too few
  to judge. Phase 5a's 9 points stay the estimate.
- **The rings without paths are the rings flown to.** 3 of Crucible's 4 arrivals were at ring 0, which has
  no golden path, and all 3 were killed within 30 s. Stormbreak (`seastacks`) has none at either ring.
  Stone Forest gave 18 of the 25 arrivals.

So a follower would have to swing the approach by at least one 45° sector, and close 0.6 to 2 km, inside
the last 10 to 20 s (inferred from the tables; at the speeds flown that is 3 to 6 km of flight, assumed).
Whether the chase can do that is still open question 6. [ADR 205](../adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md)
is the trial that answers it. Its first piece, steering toward a point on the map (`wingman/map_steer.py`),
agreed in sign with the turn actually flown on 298 of 313 commands in the 15 s before a re-arm (95%;
offline, 103 logs).

### Phase 5, flown (2026-11-28 to 11-30): the follower costs re-arms

[ADR 205](../adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md) flew the follower
in a random half of the rounds over 19 logs. Its Verdict has the tables. In short, all measured:

- Until 2026-11-29 06:16 the follower did not move the aircraft, and re-arms did not differ between
  the arms (p 0.62, by rounds within sessions).
- From then on, with the compass checked against the track, it did move the aircraft. Its stretches
  reached the path leg twice as often as control's and ended nearer the path. Re-arms fell: 11 in
  111 follow rounds against 23 in 99 control rounds (p 0.034). Crashes did not separate.
- Most of the loss is on the leg to the entry point, the detour before the path begins.
- Two defects: the aim stops at the path's re-arm end, which can lie 1 km or more short of the
  ring, and then turns the jet back. And the path is followed in plan only, 500 m or more above it,
  so the marker leaves the view.

So the follow arm went off (`share: 0`) at 05:10. Phase 5a's gain from the best side, about 9
points, is not worth a detour that loses more than that. Phase 6 waits as before.

[ADR 206](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md) is the next follower, in the
trial from 07:10. It engages only a path at most 500 m out of the way and lets go once the path's aim
falls behind. It hands back at the path's own re-arm point and follows the path's altitude.
Replayed over the trial's 341 runs at a ring with a path (`scripts/airspace-follow.py`), it engages
68 where ADR 205 engaged 228, at a median detour of 298 m against 1,166 m. It never aims behind on
the path leg.

## Runs

| Started | Run | Code state | Game | What it is for | Result |
|---|---|---|---|---|---|
| 2026-11-26 20:19 | operator `make r` loop | 1.9.5, working tree with the Icebound and Stormbreak scale of 24 | content 2026-10-28_08-50 | Live check of the scale | Icebound 81% of 219 lines fixed, Stormbreak 78% of 89; no `weak-match` (measured). 8 missions; stopped with `z` at 21:10 |
| 2026-11-26 21:15 | `make r1` (/iterate) | the same, plus the loop rebuilding the record after each session, manual re-arms and the candidates' accept | the same | The first loop that rebuilds by itself; the first placed re-arms on Icebound and Stormbreak | 30 rounds, 21:15 to 00:18. **The rebuild worked** (measured): wingman exited at 00:18:26, the detached `make airspace` wrote all seven scenes by 00:18:56, and the relaunch was up at 00:18:33 without waiting. It read the finished session from `wingman.log` before rotation, plus 118 cached logs and 3 kept after pruning. No confirmed re-arm on Icebound or Stormbreak, so they have no candidates yet. At start: `XKey listener thread died` (`BadLength`, opcode 145/5; in 6 of 119 logs since 2026-09-06), reconnected after 3 s. Icebound day's scale confirmed live at 24 (23:32) |
| 2026-11-27 00:18 | the same `make r1` loop, its first relaunch | the same | the same | Carries on | 30 rounds, 00:18 to 03:27. Second rebuild done by 03:28:25, about 30 s after the exit. It read 2 logs fresh (the 00:18 rotation and the finished session), 116 from the cache, and 5 kept after pruning. Icebound and Stormbreak each reached 4 placed re-arms, with no candidates yet. Stormbreak's 01:09 crash came after three `inside_ground` fixes and no warning (Design 020) |
| 2026-11-27 03:28 | the same loop, second relaunch | the same | the same | Carries on | 10 missions. The operator pressed Backspace at 04:31 (standby, flying by hand) and left the game at 04:58; the rebuild ran at 04:58:55 and kept 8 pruned logs. The operator then started their own `make r1` (04:58) and stopped it with `z` in matchmaking at 05:32 |
| 2026-11-27 07:40 | `make r` (/iterate; acct1 prefix; launched at the operator's answer) | plus `identify`: a battle the lobby never named gets its map from the minimap | the same | A round started mid-load is recorded | Gate: 4,938 passed. **First live identification** (measured): matchmaking stalled at 07:42:59, the retry began a battle at 07:44:27 with no `MATCH:` line, and the operator took over at once. Loading all six maps took 07:44:28 to 07:44:30. At 07:44:33 it logged `identified CRUCIBLE from the minimap (score 0.94, next map 0.44)`, the map the lobby had named before the stall, and `TERRAIN:` lines followed, the operator's manual flying recorded |
| 2026-11-27 (not run) | `make r` (/iterate; the acct1 prefix) | the same, plus resupply runs cached for the golden-path scores | the same | First session after the cache change | Not launched: the operator is flying the next rounds by hand |
| 2026-11-27 08:11 | operator `make r2` (acct2; their own, watched read-only) | the same, plus the run's start position cached in the golden-path runs (`airspace-gain.py` is offline only) | the same | /iterate's run this cycle, not launched by it: the operator's session was already up | The operator's 08:05 session stopped with their `z` in matchmaking at 08:10:52, then this one started. 30 rounds, 08:11 to 11:21, 6 of them taken over by hand; 4 confirmed re-arms. Icebound fixed on 71 of 74 `TERRAIN:` lines in its first round (measured). The after-session rebuild, the first to run the changed `runs_from_entries`, finished at 11:24:27 with no error: 2 logs read, 117 from the cache, 13 kept after pruning. **Icebound has its first ring site and 6 golden candidates** (30 re-arms); Stormbreak has 1 ring site and none yet |
| 2026-11-27 17:54 | `make r1` (/iterate; /proceed on Phase 5b) | plus the `GOLDENPATH:` shadow; the golden files rewritten with their ring sites | the same | First live `GOLDENPATH:` lines: the ring a resupply run heads for and how far off the best path it flies | Gate: 4,954 passed (the first run failed one source-layout test in `test_clear_path.py`, fixed by moving the wiring to the end of the live-only block). Up at 17:54:35. 30 rounds to 20:45, 431 `GOLDENPATH:` lines, no golden-path error (measured). Golden files loaded live on Stormbreak (2 rings, no paths), Crucible, Stone Forest, Icebound and Crimson Canyon Sunrise. First lines with a best path at 18:12 on Crucible: ring and off-path distance sound, `dalt` not (limited to 500 m of the path from the 20:48 relaunch, gate 4,955). At 18:39:33 a run crossed Stone Forest ring 1 heading NE, 63 m off best path #12 (heading E), and re-armed. 4 of the session's 7 re-arms passed within 100 m of a known ring. The 18:00 Air Superiority round on Stormbreak never fixed (`weak-match` on every tick with a compass; cause not found; the round before on the same map fixed). The after-session rebuild wrote the ring sites into every golden file by itself at 20:48 |
| 2026-11-27 20:48 | the same `make r1` loop, first relaunch | plus `dalt` only within 500 m of the path | the same | Carries on | Up at 20:48:00. 10 matches, 4 re-arms, 132 `GOLDENPATH:` lines (measured). Ended at 21:39:37 by the operator's `z` in `GAME_STARTING`; the operator started their own `make r` loop |
| 2026-11-27 21:39 | operator `make r` loop (watched read-only) | plus Icebound Snow pooled with Icebound (one arena key per minimap texture) | the same | Carries on | 4 sessions to 04:38, ADR 202 relaunches at 00:54 and 03:56; 72 matches, 9 re-arms, 1,046 `GOLDENPATH:` lines, no golden-path error (measured). **Icebound Snow read the pooled golden file live**: "loaded 6 paths at 1 ring sites for ICEBOUND SNOW" at 00:05:56. One `LIVENESS GUARD` at 22:50:12 in the lobby, recovered by itself at 22:50:23. Ended by the operator's `z` in `GAME_WAITING` at 04:38:23 |
| 2026-11-28 04:38 | operator sessions (acct2, then two more) | the same | the same | Carries on | 04:38 to 04:40 on acct2 with no round; 04:40 to 05:17 (8 matches, 3 re-arms, 87 lines), ended when the operator's next launch closed `:3`; 05:18 to 05:31 on acct1 (3 matches), ended with the operator's Backspace |
| 2026-11-28 05:34 | `make r3` (/iterate; acct3) | the same wingman code, plus the offline `airspace-shadow.py` ("Phase 5b results") | the same | More `GOLDENPATH:` lines on a third account | Up at 05:34:56 (pid 4081704). First match Crucible, Air Superiority, 05:35:18; Crucible's golden file read at 05:55:07 (18 paths, 3 ring sites). Gate for the offline script: lint clean, 4,964 passed, 1 failed (`test_shutdown_watchdog`, a full-suite-only timer count, passes alone 3 of 3; not touched by this change); the rerun passed, 4,965. **acct3 seldom flies a resupply run** (measured, to 07:05): 3 runs in 12 rounds and 46 lines, against 66 runs in 30 rounds on the 00:54 acct1 session. Its jet reads 4 missiles on most ticks and 0 on only 14, where acct1's read 2, and 0 on 1,267, so its lives end before the missiles run out (inferred). Golden files read live on Crucible, Countdown, Stone Forest (103 paths), Icebound Snow (pooled, 6 paths) and Stormbreak (no paths), with no read error. Ended at 08:23:42 by the operator's `z` in `GAME_STARTING` (`injected=False`): 26 rounds, 0 confirmed re-arms, 255 `GOLDENPATH:` lines (measured) |
| 2026-11-28 08:23 | operator `make r1` (watched read-only) | plus `wingman/map_steer.py` and `scripts/airspace-steer.py` (offline; ADR 205 D1, not wired) | the same | The operator's own run | Started 15 s after the r3 stop. 2 rounds, no resupply run, no error; ended at 08:45:22 by the operator's `z` in `GAME_STARTING` (`injected=False`), and `:3` closed |
| 2026-11-28 08:46 | `make r1` (/iterate; acct1) | the same as 08:23, before the follower | the same | Shadow and control data on acct1 while the follower is built | Up at 08:46:37 (pid 323348). Crimson Canyon's golden file read at 08:50:13. Ended at 09:32:05 by the operator's Backspace (standby, flying by hand): 7 rounds, 5 manual takeovers, 3 resupply runs, no re-arm, 39 `GOLDENPATH:` lines, no golden-path error (measured). The operator flew on in standby until MetalStorm exited at 10:22:39, and `:3` closed. Not relaunched |
| 2026-11-30 07:35 | operator `make r2` loop (watched read-only by /iterate; their `make r` of 06:49 and `make r2` of 06:58 stopped before it) | ADR 206's follower at `share: 0.5` | the same | First session of ADR 206 | 15 rounds to 09:21, ended by the operator's `z` in GAME_STARTING. 3 engagements (2 follow, 1 control), detour 163 to 430 m; 2 altitude up pulses; no golden-follow error (measured). Both follow engagements were shot down by enemies; no run reached the path leg. Re-arms 0 in 8 follow rounds and 5 in 7 control rounds, none in engaged runs (ADR 206 table) |
| 2026-11-30 11:21 | operator loops and short sessions to 18:09, then the operator's `make r1` loop from 18:34 (watched read-only by /iterate from 19:19) | ADR 206 as at 07:35; SAF-001.5 from 18:34 | the same | ADR 206 data | Two 30-round sessions (Lightning F.53) and five short ones. Pooled over the 9 ADR 206 logs: re-arms follow 7 in 47 rounds and control 9 in 38 (p 0.55); no golden-follow error. First live path legs: a down pulse on the path leg at 12:16:29, the -15 deg clamp at 14:41:24, and D2's handback at 15:52:21. **Entry-leg defect** (measured): the marker seek dived the jet between up pulses, 1,657 to 1,124 m under a path at 1,800 m (12:02:51 to 12:02:58). Fixed in the working tree at 19:52 (ADR 206 D3 revised); first flown from the 18:34 loop's relaunch after round 30 |
| 2026-11-29 19:33 | operator `make r1` loop (watched read-only by /iterate from 2026-11-30 04:56) | the follower with the compass check (ADR 205), then from its relaunch after the 02:12 session the follow arm off (`share: 0`) | the same | The trial's later sessions, then the first session without the follow arm | Sessions at 19:33, 23:05 and 02:12 (J35 Draken on most rounds). The trial read over these and 8 earlier logs stopped the follow arm ("Phase 5, flown"). Next session's check: no `GOLDEN FOLLOW TRIAL:` line, `GOLDENPATH:` still logged |
| 2026-11-27 05:33 | `make r1` (/iterate) | the same, plus scored automatic golden paths | the same | Relaunch | **A mistake:** the 05:32 `z` passes through `GAME_STARTING_STALLED` on the way out, and was read as a matchmaking timeout, so this relaunch went against the operator's stop. The operator pressed `z` again at 05:49:39 and it ended. Not relaunched |

## The full map

Pressing `m` in battle shows the whole arena, north-up, with the aircraft's icon and view cone at their
true place:

![The full map, shown with the m key](017-terrain-map-from-flight-footage/full-map-with-the-m-key-20261004-031914.jpg)

- It gives an absolute position and heading from one picture. The survey mission read it about 230 times on
  2026-10-04.
- Measured on the picture above (1920 by 1200): the arena circle is centred at (960, 600) with a radius of
  473 px, and the own icon is at (929, 946). That is 0.064 radii west and 0.732 radii south of the centre,
  heading 129 degrees from the view cone. `tests/test_full_map.py` checks the reader against it.
- It covers the forward view and the speed and altitude readouts while open, and is drawn 0.3 to 0.6 s
  after the key.
- **`m` is only safe on the flight HUD.** On 2026-10-04 at 18:50:24 it was pressed with the scoreboard menu
  on screen, and the match was exited two seconds later.
- So this design does not press it in flight. A screenshot of it, taken by hand, is a check on a minimap
  fix and a picture of an arena to stitch against.

## Measurements carried over

From the earlier design's work, 2026-10-03 and 2026-10-04, and still relied on here.

| What | Result |
|---|---|
| Minimap on screen | 68% of recorded frames; the rest are lobby, loading and respawn |
| Minimap scale | Fixed. About 32 m a pixel at full resolution on recordings (34 m live, Design 020), a window about 4 km in radius |
| Minimap frames matched 2 s apart, turned north-up | Median score 0.92 |
| Stitching | Each battle joined the stitched picture from a single frame, with a clear margin |
| Fixes half a second apart against the step between them | Median about 30 m; 98 to 100% within 130 m |
| Canyon, position not lost | 97%, 99%, 81% and 98% of alive frames on four held-out battles |
| Island arena, position not lost | 73% and 64%. Open water has almost nothing to match |
| Compass against the full map's view cone | Median 2 to 4 degrees apart over 200 pairs, padlock off |
| The minimap turns with the camera, not the aircraft | Inferred. Position is unaffected; aircraft heading in padlock is |
| Arena size | About 9.4 km in radius from fixes against HUD speed; the game's texture puts the ring at 10 km |

How far a carried position can be trusted, measured by predicting each fix from an earlier one:

| Carried for | Error, median | Error, 9 in 10 under |
|---|---|---|
| 1 s | 45 m | 123 m |
| 2 s | 94 m | 282 m |
| 4 s | 236 m | 723 m |
| 6 s | 425 m | 1,278 m |

That table is why a position is carried for 2 s and no longer.

![The canyon arena stitched from three battles](017-terrain-map-from-flight-footage/canyon-stitched-from-three-battles.png)

## Open questions

1. **Cell size and margins.** 64 m cells, 100 m sideways and 50 m up are starting values. Phase 2 sets them.
   Phase 1 found rock above a trusted floor inside 72 to 301 cells per arena at 64 m, so the query also
   needs the 16 m mesh. Phase 2 set 64 m cells, no side margin, 50 m up and two passes. No setting
   made "not known" separate crashes from kills; revisit as the record grows.
2. **Altitudes near and below zero.** The HUD altitude is the mesh height, with a sign. Crimson Canyon's
   river is at -232 m. The minus sign has been read since 2026-11-08; how often it is still dropped decides
   whether river-level samples can be trusted.
3. **Is the fix logged while the operator flies?** Answered 2026-11-26: yes. 62% of the `TERRAIN:` lines
   in manual flight held a fix, and 6,096 samples came from them.
4. **Ring sites on the other five arenas**, and whether they move with the game mode. Found on Countdown,
   Crucible and Stone Forest on 2026-11-26. None yet on Icebound or Stormbreak: their 79 re-arms had no
   fix, because their minimap scale was wrong (set to 24 the same day). Whether the sites move with the
   game mode is still open.
5. **One golden path for every jet?** Free air is the same for all. Speed and turn radius are not: a path
   flown in an F-100 may be too tight for a J-20. Paths may need a jet class.
6. **How well can the chase follow a point on the map?** It has only ever steered at things on screen. The
   survey mission's own altitude hold swung by about 350 m. Phase 5's shadow measures this before anything
   flies.
7. **The island arenas.** Position is lost more often over open water, so their records fill more slowly.
   Measured 2026-11-26: Icebound fixed on 1% of its lines and Stormbreak on 5%, against 77% to 84%
   elsewhere. The cause was a minimap scale, not the water: at 24 m/px they fixed 57% and 67% of
   black-box crops. The live rate after the change is still to be measured.
8. **What `m` does on the game's other screens.** Still not known, and not needed while it is not pressed.
9. **Which viewer to install.** Blender is the recommendation, F3D the lighter one. Until one is chosen the
   web page is the only view.

## Risks

- **A misplaced sample calls rock free.** The acceptance rules and the two-pass rule are the guard. Phase 1's
  check against the mesh measures how often it happens.
- **Coverage follows the fighting.** Wingman flies where the targets are, mostly high. Low air will be
  filled mainly by the operator's flights and the golden paths. "Not known" keeps the rest safe.
- **A game update changes a map.** The record is kept by game content build. A changed arena starts a new
  record, and the mesh check shows the change.
- **The record goes stale in place.** A cell's floor carries the date it was last flown, so old claims can
  be dropped.
- **Following needs a position at the right moment.** A fix is lost in the death camera, under the padlock's
  swings and over water. The abort covers a lost position, at the cost of an unfinished run.

## References

- [Design 020](020-terrain-service-from-the-maps-own-geometry-hldd.md): the height map, the position fix,
  the trajectory predictor, the resupply run measurements and the ring sites.
- [Design 001](001-terrain-avoidance-hldd.md): forward-view terrain detection and the crash measurements.
- [Design 010](010-mini-map-detection/010-mini-map-detection-hldd.md): how the minimap behaves.
- [Research 020](../research/020-the-operators-flying-as-the-terrain-reference.md): the operator's flying
  as the reference for low flight.
- [ADR 160](../adr/160-acs-mission-and-j20-are-the-only-missions.md): the survey mission's removal.
- [ADR 172](../adr/172-agreeing-terrain-warnings-leave-the-resupply-run-in-half-the-rounds.md),
  [ADR 174](../adr/174-the-map-warning-starts-the-emergency-climb-in-half-the-rounds.md) and
  [ADR 176](../adr/176-the-chase-asks-the-map-before-it-dives-or-turns.md): the trials on the resupply run
  and the map's warnings.
- [ADR 143](../adr/143-classify-died-armed-deaths-enemy-fire-vs-terrain.md): the death labels.
