# Anomaly 019 — A Round Started Across the Map Rotation Reads the Old Map

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

## Summary

The game turns its map rotation over on the half hour, at :00 and :30. A round that starts across
the turnover flies the new map, but the lobby's MATCH line, read once before the round
(`analyzer.match_map`), still names the old one. The terrain service matches the minimap against
the named map's texture, finds no fix all round (`weak-match`), and so gives no map warning, no
ADR 174 climb, no ADR 214 escape and no fixes for the airspace record. Such a round is **blind**.
[ADR 219](../adr/219-the-terrain-service-reads-the-map-the-minimap-shows.md) names the map from
the minimap after a run of weak matches.

Measured unless marked.

## The round of 2026-12-09 03:59:56

The operator's `make r1` loop, session from 03:27:40. The MATCH lines:

| Round | MATCH line | Mode | Lobby's map |
|---|---|---|---|
| 5 | 03:53:40 | Air Superiority | Stone Forest |
| 6 | 03:59:56 | Air Superiority | Stone Forest |
| 7 | 04:06:07 | Team Deathmatch | Crimson Canyon |

Round 6 was matched 4 s before the 04:00 turnover. Its `TERRAIN:` lines read Stone Forest: 132
`weak-match`, 17 `no-compass` and 2 fixes. The black-box frames of its three deaths show the
minimap of Crimson Canyon, the next round's map. The real `TerrainService` scoring at identify's
scale (1/3), each frame against every map, with the gates identify applies (score 0.40, gap 0.15,
0.10 over the next map):

| Black-box sequence | Round | Frames | Past the gates | The map named |
|---|---|---|---|---|
| 03:57:39 | 5 | 23 | 15 | Stone Forest, every one |
| 04:01:52 | 6 | 26 | 4 | Crimson Canyon, every one |
| 04:03:52 | 6 | 24 | 12 | Crimson Canyon, every one |
| 04:04:42 | 6 | 23 | 5 | Crimson Canyon, every one |

No frame named a map other than the one its minimap showed. The frames are the seconds before a
death, about 0.45 s apart. In 04:03:52 and 04:04:42 the first frames named no map for up to 8 s,
so at the tick's spacing (about 1.5 s) two agreeing tries came as late as the seventh and the
eighth, past the six a battle identify allowed.

## How often, December

The 97 archived logs of 2026-12-01 to 2026-12-09 03:27 (`logs/wingman_202612*.log`). A round runs
from its MATCH line to the next. A round is blind when it has 30 or more `TERRAIN:` readings and
70% or more of them are `weak-match`.

| Rounds | Count | Blind | Share |
|---|---|---|---|
| Matched within the minute before or after :00 or :30 | 103 | 34 | 33% |
| Matched at any other time | 1,314 | 14 | 1.1% |
| All | 1,417 | 48 | 3.4% |

- Each of the 46 blind rounds with a round after it named a different map from that round. Of the
  other rounds, 261 of 1,329 (20%) did.
- The 14 blind rounds away from the turnover are not explained here (unknown).

## What a blind round costs

| Rounds | Count | Crash deaths a round | Death cards a round |
|---|---|---|---|
| Blind | 48 | 1.33 | 3.73 |
| The rest | 1,369 | 1.01 | 3.28 |

64 crash deaths in the blind rounds against 48.5 at the rate of the rest: z about 2.2 under a
Poisson model, which ignores the spread between rounds, so the gap is suggestive, not settled. The
mechanism (no warning, no climb, no escape all round) is shown by the log; that it causes the extra
crashes is inferred. Across all rounds the blind rounds' excess is about 0.01 crash deaths a round,
a small share of the whole.

## Naming the map from the minimap

- The lobby's name is read once, at MATCH, and nothing reads it again.
- The minimap is read on every battle tick. Since 2026-11-27 (Design 020) `identify()` names a map
  the lobby never named: the best whole-texture match must pass the gates above on two tries in a
  row.
- A run of weak matches marks a blind round early. With a run of 8 in a row as the trigger, all
  48 blind rounds reach it, after a median of 8 readings, and 51 of the 1,369 other rounds (3.7%)
  do:

| Weak matches in a row | Other rounds reaching it | Blind rounds reaching it | Blind readings until then, median |
|---|---|---|---|
| 4 | 160 (11.7%) | 48 of 48 | 4 |
| 6 | 91 (6.6%) | 48 of 48 | 6 |
| 8 | 51 (3.7%) | 48 of 48 | 8 |
| 10 | 37 (2.7%) | 48 of 48 | 10 |
| 12 | 27 (2.0%) | 48 of 48 | 12 |

## The first try's cost

On VEDA, 2026-12-09, with the six maps identify searches (lighting variants share a texture):

| | Main loop | Peak memory |
|---|---|---|
| First try, maps loaded on the main loop | 2,745 ms | +473 MB |
| Loads alone: textures, height maps | 2,943 ms, 312 ms | |
| Loads on a thread at session start (ADR 219) | longest delay 2.9 ms while it ran, 2,750 ms in all | +603 MB |
| First try after them | 198 ms | |
| Each later try | 25 to 26 ms | |

A 2.7 s stall in the middle of a battle would have cost the ticks that answer missiles, so ADR 219
loads the maps at the start of the session.

## A blind round seen live, 2026-12-09 18:01

It was the last session before ADR 219's rename was turned on (the operator's 07:50 `make r2` loop, its
14:54 session, round 29; measured from `wingman.log`):

- **The lobby's name was read before the turnover.** `MATCH: mode=AIR SUPERIORITY map=STONE FOREST`
  at 17:59:38. Rounds 25 to 28 had been on Stone Forest.
- **The round started after it.** Its trial line came at 18:01:29.
- **Every fix read weak.** All 122 readings with a compass were `fix=none(weak-match)`, plus 28
  `fix=none(no-compass)`. No fix was made all round.
- **What the round flew.** It was a known-air `escape` round (ADR 214) and made no terrain act: with
  no fix there is no warning. It had 6 deaths, 2 of them crashes, and scored 310.
- **With the rename on** (from the loop's next session), the eighth weak match in a row would have
  asked the minimap for the map (inferred: about 12 s of ticks at 1.5 s each, if no other reading
  broke the run).
