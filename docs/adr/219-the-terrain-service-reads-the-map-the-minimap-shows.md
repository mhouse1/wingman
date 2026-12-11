# ADR 219 — The Terrain Service Reads the Map the Minimap Shows

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

## Decision

- **D1. After a run of weak matches, the minimap names the map.** When `reidentify_after_weak`
  (8) weak matches come in a row on the lobby's map, the terrain service asks `identify()`
  (Design 020, 2026-11-27) which map the minimap shows. If it names another map, the rest of the
  battle is read on that one, and one line says so:
  `TERRAIN: the minimap shows X, not the lobby's Y, after N weak matches in a row: the rest of the
  battle is read on X (ADR 219)`. The next battle starts from the lobby's name again.
- **D2. A map sharing the lobby map's texture is not a rename.** `identify()` tells maps apart by
  their minimap texture only. A lighting variant shares its map's texture and files, and Icebound
  Snow shares Icebound's texture with a height map of its own. In both cases the lobby's name is
  kept: it is the more specific.
- **D3. Only the terrain service reads the new name.** The renamed map serves the fixes, the
  warnings, the way-out candidates, ADR 214's escape (known air) and the golden-path follower:
  the battle tick hands them the name the service returns. `analyzer.match_map`, the MATCH line
  and everything keyed on it (score by map, the jet's mission choice) keep the lobby's name.
- **D4. The rename gets more tries than an unnamed map.** `identify()` stops after
  `IDENT_MAX_TRIES` (6) tries a battle. The rename allows `REIDENT_MAX_TRIES` (40), because the
  first seconds of a life can name no map: in two of round 6's black-box sequences, at the tick's
  spacing, two agreeing tries came as late as the seventh and the eighth.
- **D5. The maps load at the start of the session, off the main loop.** With the rename on,
  `start_preload()` loads every map `identify()` searches on a background thread when the session
  starts, and `identify()` spends no try until they are in. Loaded by the first try on the main
  loop, they stalled it for 2.7 s.
- **D6. Not a trial, and 0 turns it off.** A blind round reads nothing true, so there is no arm
  to keep blind. The change applies in every round and in both arms of ADR 214 and ADR 174.

## Consequences

- A round matched across the turnover gets map warnings, ADR 174's climb and ADR 214's escape
  from about its 8th reading on, about 12 s in at the tick's spacing, instead of never. Its
  `TERRAIN:` lines, and so the airspace record built from them, carry the map it flew.
- In about 1 ordinary round in 27 (3.7%), a run of 8 weak matches also starts `identify()`. It
  names the lobby's own map, which changes nothing, or no map. Naming a third map would read the
  rest of that battle on the wrong one. It was not seen in replay, and Validation 2 watches for
  it.
- A blind round flying Icebound Snow is renamed to Icebound and read on Icebound's height map,
  without the snow (D2).
- Cost, measured on VEDA: the preload takes 2.75 s on its thread at the start of a session, and
  delayed the main thread by at most 2.9 ms while it ran. After it, a try costs 198 ms the first
  time and about 25 ms after that, and a battle allows at most 40 tries. The loaded maps stay in
  memory for the session: peak RSS rose 603 MB. With the rename off, nothing loads early and
  nothing changes.
- The lobby's name stays wrong in the round's MATCH line, so analyses that group rounds by map
  still need the rename line to place a blind round.

## Evidence

Measured; details and method in
[Anomaly 019](../anomaly/019-a-round-started-across-the-map-rotation-reads-the-old-map.md).

- In December, 48 of 1,417 rounds were blind (70% or more of 30 or more readings `weak-match`):
  34 of the 103 rounds matched within a minute of :00 or :30, and 14 of the other 1,314.
- Each of the 46 blind rounds with a round after it named a different map from that round. Of the
  other rounds, 20% did.
- Blind rounds had 1.33 crash deaths a round against 1.01 (48 and 1,369 rounds; z about 2.2 under
  a Poisson model).
- 2026-12-09, round 6: matched as Stone Forest at 03:59:56, 4 s before the turnover. 132 of its
  151 readings were `weak-match`. Its three deaths' black-box frames show Crimson Canyon's
  minimap. At identify's gates, 21 of their 73 frames named Crimson Canyon and none named another
  map. In round 5, on Stone Forest as named, 15 of 23 frames named Stone Forest.
- All 48 blind rounds reach 8 weak matches in a row, after a median of 8 readings. 51 of 1,369
  other rounds do.

## Code

- `terrain_service.py`: `map_for()`, the weak-match run counted in `observe()`, `_same_texture()`,
  `REIDENT_MAX_TRIES` and `identify(max_tries=)`; `start_preload()`, `_load()`, `_ident_names()`
  and `_adopt_preload()`; `reset_identity()` clears the rename. `tick_handlers.py`:
  `_observe_terrain` takes the map from `map_for()`. `main.py` calls `start_preload()` after
  building the service.
- `config_schema.py`: `terrain_service.reidentify_after_weak` (default 0, off); `config.yaml`
  sets 8.
- `tests/test_terrain_service.py`: the rename after a run of weak matches; no rename for a
  variant or a map sharing the texture; none with the rename off; the battle tick reading the
  renamed map; tries past `IDENT_MAX_TRIES`; the preload and `identify()` waiting for it.

## Validation

1. **Blind rounds are renamed.** Rename lines appear in rounds matched within a minute of :00 or
   :30. The share of blind rounds (70% or more `weak-match` over the whole round) falls from 3.4%
   toward the 1.1% seen away from the turnover. Read over a week of sessions.
2. **No false rename.** After each rename line, the round's readings fix at about the rate of
   ordinary rounds. Where the next round is matched after the turnover, its MATCH map is the one
   the rename named. One false rename sets `reidentify_after_weak` to 0 until it is understood.
3. **Crashes in renamed rounds.** Crash deaths a round in renamed rounds, against 1.33 for blind
   rounds in December. The count grows by about one round a session, so it is read over weeks.
4. **No cost on the main loop.** Each session start logs `TERRAIN: 6 of 6 maps loaded for
   identify in N s, off the main loop (ADR 219)`. The `ms=` of `TERRAIN:` lines stays within its
   spread before the change.

   **The preload line, seen on 2026-12-09.** The first session with `reidentify_after_weak: 8`
   (started 18:13:35) logged it in the same millisecond as the sixth map's load line, 18:13:38.408:

   ```
   2026-12-09 18:13:38 [INFO] TERRAIN: 6 of 6 maps loaded for identify in 2.3 s, off the main loop (ADR 219)
   ```

   **The `ms=` comparison, read on 2026-12-10.** These are the `TERRAIN:` fix lines (`terrain_ms.py`
   in the session's scratchpad):

   | Sessions | `reidentify_after_weak` | Fix lines | Median | p90 | p99 |
   |---|---|---|---|---|---|
   | 07:50 to 11:29 and 11:29 to 14:54 (acct2) | 0 | 6,808 | 18 ms | 45 ms | 185 ms |
   | 18:27 to 21:47 (acct3) | 8 | 4,292 | 17 ms | 29 ms | 165 ms |
   | From 21:47, first 27 rounds (acct3) | 8 | 3,466 | 16 ms | 24 ms | 156 ms |

   The earlier pair includes full `make test` windows, which lift the p90 (Anomaly 018). In
   15-minute windows, the 18:27 session reads p90 19 to 48 ms, except for 20:45 to 21:30, which reads
   78 to 97 ms. That stretch covers two maps, Icebound and then Stormbreak, and the same maps read 23
   to 34 ms in the windows on either side. No pytest run and no repository edit fall in it, so its
   cause is other load on the host, not found. The preload costs the main loop nothing measurable:
   met.

   **The first rename, 2026-12-09 20:31:42 (Validations 1 and 2).** Round 20 of the 18:27 session was
   matched at 20:29:39 as Stone Forest, 21 s before the :30 turnover:

   ```
   2026-12-09 20:31:42 [INFO] TERRAIN: the minimap shows ICEBOUND, not the lobby's STONE FOREST, after 9 weak matches in a row: the rest of the battle is read on ICEBOUND (ADR 219)
   ```

   It came 14 s into the battle. After it, 111 of the round's 135 readings fixed (82%), against 86%
   in the session's other rounds. The next round was matched after the turnover, and its MATCH line
   names the map the rename named (`MATCH: mode=PRIORITY TARGET map=ICEBOUND`, 20:35:49). So the
   rename was true. The count reads 9, not 8, because `map_for` asks `identify()` on each tick once
   8 weak matches have come in a row. The first ask named no other map, and the next one named
   Icebound. The round had no crash. Validations 1 and 3 are read over weeks.

   **The next three renames were true too (Validation 2).**

   | Rename | Lobby's name | Named | Identify score, next map | Readings fixed after it | Next round's MATCH |
   |---|---|---|---|---|---|
   | 2026-12-10 00:01:02 | COUNTDOWN (matched 23:59:48) | ICEBOUND | 0.88, 0.55 | 108 of 139 (78%), 1 weak match | ICEBOUND SNOW (00:05:21) |
   | 2026-12-10 01:00:56 | CRUCIBLE (matched 00:59:45) | STONE FOREST | 0.89, 0.47 | 86 of 96 (90%), no weak match | STONE FOREST (01:04:02) |
   | 2026-12-10 02:31:21 | COUNTDOWN (matched 02:28:22) | CRIMSON CANYON | 0.81, 0.37 | 135 of 168 (80%), 14 weak matches | CRIMSON CANYON (02:36:41) |

   The first one named ICEBOUND where the rotation, by the next round's MATCH, had turned to Icebound
   Snow. The two share one minimap texture, so identify cannot tell them apart, and `_same_texture`
   names the first. Their height maps differ by more than 10 m in 0.02% of `top` cells and by more than
   30 m in 0.31% of overhang ceilings (measured, `arctic-3-height-16m.npz` against
   `arctic-3-snow-height-16m.npz`). So the round read on Icebound's map flew on the right ground.
