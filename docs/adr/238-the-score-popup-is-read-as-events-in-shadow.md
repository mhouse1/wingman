# ADR 238 — The Score Popup Is Read as Events, in Shadow

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-13 | 1.10.0          |

The second build of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 7.
Kills are 351 of the 588 points a round between the operator's rounds and wingman's, and 192 more lie
outside kills, deaths and assists
([Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md)). Wingman
learns its kills only from the end-of-round scoreboard, so no kill can be set against the launch or the
choice before it.

## Decision

- **D1. The score popup is read as a stream of events.** `wingman/score_popup.py` takes the popup's crop
  (`POPUP_BOX`, right of the reticle, tall enough for a kill's stack of lines) from a picture at most every
  `score_popup.min_interval_s` (1 s) while in battle and not respawning, as a capture frame observer
  (ADR 230's pattern). It reads the crop on the analyzer's OCR pool (`run_ocr`, Code Review 019 cycle 19's
  pattern), never on the main loop.
- **D2. The popup's total is a running sum, so each step is an event.** On 2026-11-04 the total climbed
  +325, +350, +375 about a second apart under the latest label (`CAPTURED Point C`, `DEFENDED Point A`,
  `HOLDING Point B`; Research 020 also saw `DESTROYED`). The total is the tallest item where the popup puts
  it: its top within 0.06 of the frame below the box's top, its left edge within 0.10 of the box's left,
  at least 0.022 high, with digits and no letters. The box also takes in enemy labels (`F-14`, `7.4km`), the
  HUD's `68% FUEL` and the end-of-round scoreboard, and none of them pass. Its lines are the items stacked
  under it, each starting within 0.025 of the one above and its left edge from 0.02 left to 0.12 right of
  the total's. A total needs an OCR confidence over 0.3 and a line over 0.08, since a line's position
  already vouches for it (a kill line with a red name over mist read at 0.10). A step counts once
  `confirm_reads` (2) reads agree on the new total. A popup unread for `gap_s` (2.5 s) ends the streak. A
  step over `max_step` (1,000) is taken as a misread plus (`+375` read as `4375`). Each step logs
  `SCOREPOP: +<step> <KIND> (total +<total>) '<lines>'`, the stack's lines top to bottom joined by ` | `,
  and the session ends with a `SCOREPOPS:` count by kind.
- **D2a. A kill's stack is a kill, whichever line is read.** A kill's popup stacks bonus lines over
  `DESTROYED` (`KILL STREAK x2`, `First Blood`, `Revenge`, `Savior`; 2026-12-13 08:04; `Double Kill`,
  `Triple Kill`, `Priority Kill`, 08:42 to 08:46). The kind is `DESTROYED` when any line matches
  `DESTROYED`, one of those bonuses, or has a word that reads `KILL`. Otherwise it is the first line
  whose first word matches `CAPTURED`, `HOLDING`, `DEFENDED` or `ASSIST`. Both matches are loose, because
  OCR reads `DLFENdEd`, `holdino`, `KILL SIREAK` and `FFirst Blood`.
- **D3. Shadow.** Nothing steers on it, and nothing reads the lines but offline tools. `score_popup.enabled`
  is on in `config.yaml` and off by default in the schema. Live runs only: a replay has no frame observer.
- **D4. Each step's crop is kept.** With `score_popup.audit_dir` set (`test_screenshots/score_popup` in
  `config.yaml`, under the capture budget), each step saves the crop it was read from as
  `<time>_<kind>_<total>.png`, the time by the wall clock. The box's depth and the bonus names are guesses
  from one session, and the crops check them against real popups.

## Why

- **A reward per event instead of per round.** Score per round has an SD of about 200, so each
  per-round trial needs hundreds of rounds. A kill carries its own time. Set against the launch before
  it, it says which launches kill, and set against a round's tags, which arm's kills came where.
- **Kills and objectives apart.** The 192 points no fit of kills, deaths and assists explains are
  inferred to be objectives. `CAPTURED`, `HOLDING` and `DEFENDED` steps measure them.
- **The operator's rounds too.** Through a takeover the reader keeps reading, so the operator's kills
  get times as well, against the keys ADR 237 records.

## Consequences

- One more EasyOCR read a second shares the OCR pool with the main loop's seven reads a tick (about
  0.5 s each, measured 2026-12-13 07:55). The first live session (08:04) ran the first version, one read
  every 0.5 s, before this ADR's gate.
- `_start_shadow_readers` returns three readers. `main()` is 2,216 lines of its 2,223 (ADR 229).
- The step logic misses a step when two events land between reads with the same label, and gives a
  combined step when they differ. The kill count is what Validation 1 checks.

## Validation

1. **Kills match the scoreboard.** Over one session of 20 or more rounds, the `DESTROYED` steps in each
   round, against the round's kills in the stats file: total within 10%, and within one in 80% of rounds.
2. **The main loop's reads are not slowed.** The median `Parallel OCR Timings` total in battle is within
   10% of the session before, measured with no test run.
3. **Every popup kind is seen.** `CAPTURED`, `HOLDING`, `DEFENDED` and `DESTROYED` each appear at least
   once with their kind, and fewer than 10% of steps have no kind.

## First live session (2026-12-13 08:04:29 to 08:25:52, the operator's `make r1`, 3 rounds)

It ran the first version: a read every 0.5 s, steps of any size, the label line just under the total.
It was ended by `z` at 08:25:02 to switch to the gated version. 985 reads made 14 steps, and only one had
a kind (`+100 DESTROYED`). The other 13 (+2,544) read the line under the total as a bonus or a fragment:
`Savior`, `KILL STREAK x2` (three times), `Revenge`, `FFirst Blood`, `R E`, `RE`, `VG`, `+`, and three
empty. A kill's popup stacks its bonus lines over `DESTROYED`, so the first label line is often not the
event. Against the scoreboard: round 1 had 3 kills and 4 steps, 3 of them kill labels (`Savior`,
`DESTROYED`, `KILL STREAK x2`). Round 2 had 5 kills and 7 steps, 2 of them kill labels. Validation 3 fails
as built. The second version (D2a, D4) reads every line of the stack and counts a kill bonus as a kill.

The operator relaunched `make r1` at 08:26:28, one second before the switch's relaunch, so their session
(wingman pid 211609, from 08:26:38) runs the gated version (one read a second). The switch's own
`make r1` was refused by the single-instance guard (SAF-014), as it should be. But it rotated
`wingman.log` first, so that session logs to `logs/wingman_20261213_082640.log`.

### Second live session (08:26:38 to 08:49:26, the operator's `make r1`, the first version read once a second)

Three rounds, all flown by wingman in the F-111 Aardvark, Team Deathmatch on Crucible (measured,
`logs/wingman_20261213_082640.log`):

| Round | Scoreboard K/D/A | Score | Steps | `DESTROYED` | `ASSIST` | No kind |
|-------|------------------|-------|-------|-------------|----------|---------|
| 1 (to 08:32:07) | 1/3/2 | 465 | 5 | 0 | 2 | 3 (`+16 ''`, `+315 'Net Master'`, `+335 'S €0 RE'`) |
| 2 (to 08:40:01) | 7/7/0 | 1,115 | 8 | 2 | 0 | 6 (`Spooked`, `Suviu`, `Net Master`, `So RE`, two empty) |
| 3 (to 08:48:13) | 12/1/3 | 2,010 | 15 | 1 | 3 | 11 (`FFirst Blood`, `Double Kill`, `Iouble KKill`, `Iouble Kill`, `Triple Kill`, `Priority Kill`, `Net Master`, `Wild Goose`, `LSAF]`, `SC0 RE`, `KD A`) |

The session ended `SCOREPOPS: 28 event(s) in 807 reads: other 20 (+4920), ASSIST 5 (+490), DESTROYED 3
(+740)`, against 20 kills and 5 assists on the scoreboard. All 5 assists were read as `ASSIST`.

Three of the 20 kills read as `DESTROYED`. The first version reads only the line under the total, so
the rest came out as a bonus line or nothing. Round 3's `Double Kill`, `Triple Kill` and `Priority Kill`
were not in the second version's bonus list either, which led to the `KILL` word rule (D2a). Read with it,
the first version's labels name 7 of round 3's 12 kills. The rest are inferred to be steps that merged
two kills between reads (`+330 Iouble KKill`, `+540 DESTROYED`), or kills never read. `Net Master`
(+315, +375, +540), `Spooked` and `Wild Goose` are names this ADR did not have.
What they stand for is not known, and the second version's crops (D4) show them. A `SCORE`-like line
(`S €0 RE`, `So RE`, `SC0 RE`) came 5 to 7 s before each of the three round ends. It is inferred to be the
round-end display, not an event. The small totals with no
line (+16, +14, +9) are inferred to be HUD digits that the first version's box reached. The second
version's height floor drops them.

The full test run for the second version's gate started at 08:41:17 at low priority. The main loop's OCR
timings from then until it ends are not used for Validation 2.

The 08:26 session's log was lost at 08:58:48 (measured): the next start rotated the refused start's
2.3 KB `wingman.log`, which had the same last-write second (08:26:40), onto
`logs/wingman_20261213_082640.log` and replaced it. The numbers above were read from it before then, and
the session's two `run_20261213_082640*.json` files remain. Since then a rotation never replaces an
archive: a name already taken gets `_2`, `_3` (`_rotate_previous_log` in `wingman/main.py`,
`tests/test_log_rotation.py`).

### Third live session (08:58:48 to 09:05:24, `make r`, acct1, the second version)

At login the game showed `Connected on a different device.` and a `RECONNECT` button: the account was
signed in elsewhere. Wingman has no handler for that screen and clicked nothing. At 09:01:46 the game was
in a match in progress (79 to 42), and wingman flew it. Wingman's log shows no click; whether the game
reconnected by itself or was clicked from `:3` is not known. The round's scoreboard gave the account
2,430 points and 9/2/2, from 3.5 minutes flown here, so the account was inferred to have been in this
match on the other device. The stop requested by `z` at 09:03:25 ended the session at the lobby; the first
`z`, at about 09:01:10, was lost to a deaf `:3` key listener, restarted at 09:02:51.

The second version's six steps in 164 reads, against their saved crops (measured):

| Step | Logged | The crop shows |
|------|--------|----------------|
| 09:02:43 | `+14 ?` `'Gansteri@X \| '7 Akm \| 68% FUEL'` | No popup: an enemy's `F-14` label read as the total |
| 09:03:37 | `+50 ASSIST` `'ASSIST Stuka \| 67 4 FWEL'` | `+50`, `ASSIST Stuka` |
| 09:03:46 | `+150 ?` `'309 FWEL'` | `+150`, `DESTROYED Slipstream` (read at confidence 0.10) |
| 09:04:26 | `+250 DESTROYED` `'DESTROYED Dave13037'` | `+250`, `DESTROYED Dave13037` |
| 09:05:02 | `+430 ?` `'T0 P \| M'` | The end-of-round scoreboard's `2,430 SCORE` |
| 09:05:06 | `+2 ?` `'Kd'` | The scoreboard's `9/2/2` |

A kill's line starts after an aircraft icon. The scoreboard is up while the state is still `GAME_BATTLE`,
which also explains the first version's `S €0 RE` and `KD A` steps at each round end. The third version
(the anchored total and lines in D2) reads all six crops right: `+50 ASSIST`, `+150 DESTROYED`,
`+250 DESTROYED`, and no total for the other three. Those crops are now real-OCR tests
(`tests/fixtures/score_popup_*.png`).
