# ADR 237 — Every Takeover Records the Operator's Keys

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Accepted | 2026-12-13 | 1.10.0          |

The first build of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 7.
Operator, 2026-12-13: "the goal is to bring wingman performance to better than human level". Rounds the
operator flies score 1,033 a round, and wingman alone scores 445
([Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md)).

## Decision

- **D1. Through each takeover, the operator's inputs are written to a file.** While the FSM is in
  `GAME_BATTLE_MANUAL`, `wingman/takeover_record.py` reads the nested display's key table and pointer
  buttons every `demonstration.poll_s` (0.02 s). It writes each change to
  `<demonstration.dir>/<session>/input.csv` with the columns `time,event,key,wingman`:
  - `event` is `takeover`, `kdown`, `kup`, `bdown`, `bup` or `handback`;
  - `key` is wingman's name for the key (`enter`, `space`, `;`, `k`, `button1`);
  - `wingman` is 1 when wingman itself held the key as it went down (`keys_wingman_holds`). During a
    takeover wingman still presses `space` for its flare bursts.

  Keys already down when a takeover starts are written at its start. The session folder is named
  `YYYYMMDD_HHMMSS`, with `_acctN` added for an account target.
- **D2. Only takeovers, and only the nested display.** Nothing is written while wingman flies, and a
  session with no takeover makes no folder. `main` starts the recorder with the other nested-lane
  guards and stops it in cleanup.
- **D3. A connection of its own, not the takeover listener.** The recorder polls `query_keymap` as ADR
  157's `StuckModifierGuard` does, but on its own X connection. The SAF-001 listener (XRecord, presses
  only) is not changed. A tap shorter than one poll can be missed, and a takeover is noticed up to
  0.1 s after it begins.
- **D4. The recordings are kept.** `demonstration.dir` (`test_screenshots/demonstrations`, untracked) is
  outside the capture budget, which prunes only the folders it is named for. A row is about 30 bytes.
  The 2026-11-04 recording had 51,764 rows for about 14 minutes, so a takeover round of about 4 minutes
  is about 0.5 MB.

## Why

- **Kills are 60% of the gap, and wingman cannot see why** (Performance 014). Both fire about 3.3
  missiles a minute, but the operator kills twice as often. Wingman logs the target through a takeover
  (`TRACKPICK`, `PADLOCK`, `HUDDIGITS`) but not the operator's keys, only a count of presses a minute
  (`XKey[:3]`). Against the log, the recording shows where the operator fires, uses the gun, brakes
  and dives.
- **Research 020 recommended this on 2026-11-04 and it was never built.** Since then the operator has
  flown 597 rounds with a takeover whose inputs are lost (measured from the stats files, 2026-11-04 12:00 to 2026-12-13).
- **Keys, not frames.** Frames at 5 a second would be about 1,100 pictures a round. The log already
  carries what wingman sees, a line or more every 0.25 s. Frames can be added later if an analysis
  needs the picture.

## Consequences

- The operator's typing during a takeover is recorded, chat included, to a local untracked folder.
- `controller.keys_wingman_holds()` is new: a read of the actuator's held keys.
- `main()` is 2,214 lines of its 2,223 (ADR 229).
- The first analysis sets the operator's missile launches (the fire key's presses) against the target
  lines at the same time, and against wingman's launches. That analysis is a later document.

## Validation

1. **A takeover round makes a recording.** Over the next session with a takeover, each takeover in the
   log (`entering GAME_BATTLE_MANUAL`) has a `takeover` row within 0.2 s of it and a `handback` row. The
   `kdown` and `kup` rows pair up.
2. **Wingman's flares are marked.** Every `kdown,space` row with `wingman` 1 falls within a
   `deploy_flares` press in the log.
3. **The listener is unchanged.** Over the same session the `XKey[:3]` lines report no deaf listener,
   and takeovers enter as before.

**Read 2026-12-13 07:52, first takeover** (the operator's `make r2` session from 06:34:17, acct2,
`test_screenshots/demonstrations/20261213_063419_acct2/input.csv`, 07:44:15 to 07:45:55):

- Validation 1 met. The `takeover` row came 0.049 s after the log's `Entering state GAME_BATTLE_MANUAL`
  and the `handback` row 0.003 s after `Exiting state`. All 233 `kdown` rows had their `kup`.
- Validation 2 met. Wingman pressed `space` for a 0.05 s flare burst 15 times in the takeover. All 15
  were recorded and marked `wingman` 1, recorded down for 41 to 62 ms, and no marked row fell outside
  a `deploy_flares` press. The one unmarked `space` press (07:44:36.372) was the operator's.
- Validation 3: no deaf-listener line, and the takeover entered on the operator's `enter` as before.
  Read again at the session's end.

**Read 2026-12-13 08:05, the whole session** (06:34:17 to the operator's `z` at 08:03:55, 14 rounds,
two takeovers, 914 rows): all three checks are met, so the ADR is Accepted.

- Validation 1: the `takeover` rows came 0.049 and 0.027 s after the log's entries, the `handback`
  rows 0.003 and 0.014 s after its exits. All 455 `kdown` rows had their `kup`.
- Validation 2: wingman's 18 flare presses in the takeovers were all recorded and marked; the
  operator's 4 `space` presses were not.
- Validation 3: no deaf-listener line in the session, and both takeovers entered on the operator's
  `enter`.
