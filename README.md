# MetalStorm Wingman

Wingman flies a fighter jet in MetalStorm (PC) on its own. It reads the screen,
decides what to do, and presses the keys, for hours at a time, on an ordinary
CPU.

Current version: v1.10.0 — runs on **Windows** and **Linux** (GNOME Wayland, Ubuntu 24.04 or later), on **CPU only**, from a low-end laptop to a desktop workstation.

![Wingman mid-fight: one enemy destroyed, already chasing the next](docs/images/game-battle-hud-pursuit.png)

*Wingman mid-fight. It has just destroyed one enemy (`DESTROYED`) and is
already chasing the next, a JF-17 2 km away, under the magenta marker.*

- **Unattended for hours.** Lobby, matchmaking, battle, respawn and match end,
  with no input.
- **Survives missiles.** 90% ten-second survival after a missile warning with
  evasion on, against 68% without (122 engagements, [ADR 070](docs/adr/070-missile-evade-tactic.md)).
- **Reacts fast.** 0.49 s on average from missile warning to flares, measured
  on the release performance baseline.
- **Any jet, in progress.** ACS (Autonomy Core System,
  [Design 011](docs/hldd/011-acs-mode-hldd.md)) is one combat mode for any
  fighter, meant to replace the per-jet mission scripts.
- **Stays out of your way.** On Linux the game runs on its own display, so you
  can keep using your computer while it plays.

---

## Vision

One pilot. One or more AI wingmen. A coordinated squad.

Wingman is designed to scale from single-instance automation to multi-instance coordination where each agent can hold a role (aggressive, loiter, target-painting, support) and adapt as match state changes.

**Mobius Squadron.** In game, Wingman flies as `[ISAF] 🄼🄾🄱🄸🅄🅂1` in Mobius
Squadron, named after Ace Combat's Mobius 1, the ace some fans believe was an
AI. Human pilots are welcome to join: see
[Job Aid 013](docs/job-aids/013-join-mobius-squadron.md).

---

## Why This Project Exists

Beyond the game itself, Wingman is an R&D reference architecture for AI-driven automation. MetalStorm is the testbed where patterns get built and proven — OCR-driven state machines, replay-based testing, calibration tooling, performance regression tracking — and those patterns are meant to be reproduced into other projects, not imported as a shared library. Other repos (e.g. `mos-docker/tests/automated`, [dojo](https://github.com/mhouse1/dojo), [ROE](https://github.com/mhouse1/ROE)) already reuse patterns and reusable subsystems that started in Wingman, the test harness among them.

---

## What It Does Today

Wingman flies MetalStorm unattended for hours at a time. A session is: launch,
then walk away. A state machine drives lobby → matchmaking → battle → match end
→ lobby continuously, the behavior tree makes the in-battle decisions, and
per-session statistics are written on exit.

One full match cycle:

1. Lobby, popups and matchmaking are handled end to end, into battle.
2. In battle, the mission for the jet flies the aircraft. The behavior tree
   handles navigation, climb and disengage, and ACS
   ([Design 011](docs/hldd/011-acs-mode-hldd.md)) chases the enemies it can
   see (see [Roadmap](#roadmap)).
3. Incoming missile: flare bursts plus an evasive manoeuvre ([ADR 070](docs/adr/070-missile-evade-tactic.md)).
4. Missiles empty: ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) pursuit
   on the secondary weapon. With every rack empty it flies to the resupply
   point to rearm
   ([ADR 152](docs/adr/152-pursuit-resupply-priority.md), in live trial). The
   eject-and-dive for a rearmed respawn remains when pursuit is off or its
   time cap expires. A J-20 comes down to the ACS altitude before this pursuit,
   and after the rearm climbs back and resumes search and destroy
   ([ADR 171](docs/adr/171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md), in live trial).
5. Respawn detection (dual-sensor, [ADR 064](docs/adr/064-dual-sensor-respawn-detection.md)) and immediate restart the moment
   health returns.
6. Match-end click-through and return to lobby, then the loop repeats.

Manual takeover is always available: press **Enter** at the game window, from
the Good Luck countdown on (see Runtime Hotkeys). It holds until the round ends
or you press **`Home`** ([ADR 212](docs/adr/212-the-mission-start-key-moves-from-u-to-home.md)), and the next round starts under wingman.
Outside a battle **Enter** hands you the game until you press it again
([SAF-001.5](docs/requirements/001-safety.md)): wingman clicks and presses nothing, and you can use the menus
and the party chat.

### Current Capabilities

| Capability | Status |
|------------|--------|
| Fully unattended match loop: hours-long sessions with zero input, closing and restarting the game every 30 rounds ([ADR 202](docs/adr/202-restart-the-game-every-30-rounds.md)) | ✅ |
| Behavior-tree tactic selection (Engage, MissileEvade, Climb, Disengage, Eject), with shadow-first rollout of new tactics (ADR [024](docs/adr/024-phase3-behavior-tree-architecture.md)/[070](docs/adr/070-missile-evade-tactic.md)/[073](docs/adr/073-climb-tactic-shadow-first.md)) | ✅ |
| ACS any-jet combat: target tracking, icon-directed search, two-axis pursuit, boresight firing (Design [011](docs/hldd/011-acs-mode-hldd.md)/[015](docs/hldd/015-target-tracking-pursuit-mode-hldd.md)) | ⚙️ in progress |
| Weapons by name: the selected weapon is read from its panel and fired as its class needs, a tap or a hold on the lead ([ADR 180](docs/adr/180-the-rocket-pod-holds-f-on-its-lead-diamond-instead-of-tapping.md)); the chase steers the crosshair onto the gun's lead ring and fires while it shows ([Design 021](docs/hldd/021-gun-aim-on-the-lead-ring-hldd.md), [ADR 182](docs/adr/182-the-gun-holds-while-the-lead-ring-shows.md)) | ✅ |
| Special abilities on any jet: each is a config row keyed by its HUD glyph, and an unknown one is pressed whenever it is lit (ADR [186](docs/adr/186-an-ability-aimed-on-its-lead-diamond-the-nuke.md)/[190](docs/adr/190-an-unknown-special-weapon-is-pressed-whenever-it-is-lit.md)) | ✅ |
| Incoming-missile detection (template matching with OCR fallback) and flare response ([ADR 046](docs/adr/046-incoming-template-matching-replacement.md)) | ✅ |
| Dual-sensor respawn detection and immediate restart when health returns (ADR [064](docs/adr/064-dual-sensor-respawn-detection.md)/[059](docs/adr/059-health-gated-immediate-mission-restart.md)) | ✅ |
| Missiles-empty eject with a telemetry-verified dive (ADR [056](docs/adr/056-game-battle-eject-fsm-state.md)/[069](docs/adr/069-eject-impulse-rotation-and-ballistic-descent.md)) | ✅ |
| Resupply priority in pursuit: steers to the resupply point as missiles run out, and rearms instead of ejecting ([ADR 152](docs/adr/152-pursuit-resupply-priority.md)) | ⚙️ live trial |
| Priority target in pursuit: steers to the crown objective's marker, and by its pin on the indicator ring when it is off screen ([Design 015](docs/hldd/015-target-tracking-pursuit-mode-hldd.md)) | ⚙️ live trial |
| Air superiority in pursuit: flies through the control points the enemy holds, the one in view first, then by the red pins on the indicator ring ([Design 015](docs/hldd/015-target-tracking-pursuit-mode-hldd.md)) | ⚙️ live trial |
| Ground-crash recovery: nose-up on the afterburner when altitude and descent rate predict an impact, with the airbrake in a steep dive or at 900 KPH and over, including inside an ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) pursuit (ADR [086](docs/adr/086-climb-exit-attitude-and-time-to-ground-recovery.md)/[137](docs/adr/137-emergency-climb-airbrake-and-crash-instrument.md)/[148](docs/adr/148-a-dive-recovery-flies-through-a-pursuit.md)/[159](docs/adr/159-the-emergency-climbs-nose-up-carries-the-afterburner.md)) | ✅ |
| Speed limit in dives during a pursuit: under 3,000 m, a dive steeper than 10 degrees gets the airbrake whenever the speed reads over 850 KPH, as objective approaches already do ([Design 001](docs/hldd/001-terrain-avoidance-hldd.md)) | ⚙️ live trial |
| Terrain warnings from the forward view: the picture expanding round the flight path, outlines that grow, and a clear-path planner that checks the line to the target. Each one only logs; two agreeing within a second start the emergency climb ([Design 001](docs/hldd/001-terrain-avoidance-hldd.md)) | ⚙️ live trial |
| Terrain service and free-airspace record: each arena's collision geometry, the position fix from the minimap, and the air flown through and survived, shown in 3D by `make airspace` (Design [020](docs/hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md)/[017](docs/hldd/017-terrain-map-from-flight-footage-hldd.md)) | ⚙️ in progress |
| Trials that learn: per-round trials draw their arm by Thompson sampling, and their shares move with the measured outcome (Design [022](docs/hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md), ADR [211](docs/adr/211-the-start-climb-trial-moves-its-own-share.md)/[221](docs/adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md)/[223](docs/adr/223-the-map-warning-trial-moves-its-share-on-score.md)) | ⚙️ live trial |
| Metric HUD telemetry (altitude, speed, flight-path angle) feeding eject, evade and climb (ADR [038](docs/adr/038-game-battle-altitude-speed-signals-for-phase3-and-eject-dive.md)/[067](docs/adr/067-metric-hud-units-pitch-normalization-recalibration.md)) | ✅ |
| Manual takeover at any moment, and no key ever left held on exit ([SAF-001](docs/requirements/001-safety.md), [SAF-007](docs/requirements/001-safety.md)) | ✅ |
| Per-mission and per-session statistics, including per-engagement survival (ADR [055](docs/adr/055-mission-level-statistics-tracker.md)/[070](docs/adr/070-missile-evade-tactic.md)) | ✅ |
| Layered validation: replay harness, runtime gates, real-OCR lanes, StrictDoc requirements (ADR [037](docs/adr/037-timed-screenshot-replay-integration-testing.md)/[044](docs/adr/044-runtime-screenshot-driven-automation-lane.md)/[045](docs/adr/045-dual-lane-runtime-validation-replay-and-live-screen.md)/[066](docs/adr/066-strictdoc-requirements-adoption.md)) | ✅ |
| Linux: one-command launch, nested display, XTest input without root (ADR [053](docs/adr/053-linux-one-command-launch.md)/[099](docs/adr/099-nested-display-lane-for-unattended-operation.md)) | ✅ |

Every component, with its design and open questions:
[`docs/architecture.md`](docs/architecture.md).

### How it sees the game

Wingman perceives the game only through the screen: OCR on named crop regions,
template matching, colour masks, and the motion between consecutive pictures.

| Pursuit | Lobby |
|---|---|
| ![Pursuit: the tracker's lock and the band it scans](docs/images/game-battle-crop-overlay-2.png) | ![Lobby: named crop regions read by OCR](docs/images/game-battle-crop-overlay-3.png) |
| The tracker's lock (magenta `PURSUING` marker) and the band it scans, between the cyan lines. | Each labelled box is a named crop region that OCR reads to find buttons and popups, such as `PLAY`, `UNREADY` and `INVITED`. |

![The live HUD in a pursuit: terrain outlines, free air, the heading and the line to the target](docs/images/game-battle-live-hud.png)

*The live HUD during a pursuit. With target tracking on, wingman redraws it once
a second (`hud:` in `wingman/config.yaml`, written to
`tests/test-output/live_hud.png`) and shows it in a `feh` window beside the
game. Top left: the game state; health, missiles and flares as read; the
tracker's lock; and the clear-path planner's verdict, here `DIRECT -> TARGET`
(shadow: logged, not flown). Inside the analysed box, free air is tinted green
and terrain is outlined, coloured by how soon it would be reached (white: not
closing). The cyan `heading` marker is where the aircraft is going, and the
magenta band runs from it to the target being pursued.*

### How it knows the terrain

The terrain service ([Design 020](docs/hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md))
loads each arena's collision geometry from the game's own map files, fixes the
aircraft's position from the minimap, and logs the ground under it and the time
to impact on every battle tick. Every flight adds to a free-airspace record of
each arena: air an aircraft flew through and survived
([Design 017](docs/hldd/017-terrain-map-from-flight-footage-hldd.md)).
`make airspace` shows the jet flying through that scene in a browser, live from
`wingman.log` or replayed from an archived log; `make airspace-build` rebuilds
the records and scenes from the session logs.

![The game on its nested display beside the airspace view: Stormbreak's collision geometry, golden paths and the jet's trail](docs/images/terrain-mapping1.png)

![The same view with the ground layer and crash samples on](docs/images/terrain-mapping2.png)

*Stormbreak, the game on the left and the airspace view on the right. Grey:
the collision geometry; red circle: the arena edge; red, orange and yellow
lines: golden paths into the resupply rings, coloured by the chance of a clean
re-arm on their heading; cyan circles: ring sites. The green arrow is the jet,
the cyan line its trail since it spawned, and the readout gives its altitude,
the ground under it and its height over the record's flown floor. In the second
picture the ground layer is on and the red diamonds are where aircraft
crashed.*

---

## Quick Start

```bash
uv sync --all-groups
make r      # launches MetalStorm (Linux) and runs Wingman; logs to wingman.log
```

On GNOME, `make install-launchers` adds one **Wingman** icon to the applications menu, the
desktop and the dash. Its window starts any team here and any pilot here or on a fleet peer,
shows what flies on each machine, and says why something cannot start
([ADR 268](docs/adr/268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md)). A right click on the icon starts a team directly.
**Finish round** ends a pilot's or a team's session after the round it is flying, on every machine it
flies on. The log, a terminal, the checks, the reports and the settings open from the same window,
and each setting's button shows its present value
([ADR 271](docs/adr/271-the-launcher-finishes-sessions-follows-logs-and-shows-each-setting-as-it-stands.md)).
`make launcher` opens the same window. Each machine shows how far its code is from the
code here, in commits or files behind or ahead, and pointing at it lists them. In a terminal,
`make sessions` prints what each machine flies and which code it has, and `make finish` finishes the
session here (`TEAM=alpha` for a team, `HOST=<name>` for one machine).
Closing the window changes nothing for a session.
Remove the icon with `make uninstall-launchers`.

The game runs on its own nested display, so you can keep using the computer.
Press Enter in the game window to fly it yourself; `ctrl+alt+z` finishes the
round and exits. Every key is under [Runtime Hotkeys](#runtime-hotkeys).

- A machine from a fresh install to its first round, the fleet and a team:
  [Job Aid 015](docs/job-aids/015-provision-a-wingman-machine.md)
- The game on Linux: [Job Aid 010](docs/job-aids/010-run-metalstorm-on-linux.md)
- In-game keybindings: [Job Aid 011](docs/job-aids/011-wingman-keybindings.md)
- Nested display design: [ADR 099](docs/adr/099-nested-display-lane-for-unattended-operation.md), and
  for a machine with nobody logged in,
  [ADR 272](docs/adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md)

---

## Runtime Hotkeys

Wingman is normally fully unattended — hotkeys exist for supervision, testing, and manual takeover.

With the nested display lane enabled (the default), these require **`ctrl+alt`** when pressed
on your own display, and work bare when the nested game window has focus. See [ADR 099](docs/adr/099-nested-display-lane-for-unattended-operation.md) D4a.

| Key | Action |
|-----|--------|
| `enter` | **Manual takeover** in a battle — wingman releases every control instantly; only flare deployment continues. Outside a battle, **lobby manual** until `enter` again — see below |
| `home` | Start the mission for the jet on record (`mission.default_mission` when it has no profile) — and, while in manual, hand control back to wingman. Was `u` until [ADR 212](docs/adr/212-the-mission-start-key-moves-from-u-to-home.md) |
| `o` | Start ACS_MISSION, taking the aircraft from a running mission |
| `n` | Activate unattended mode (also auto-enabled from config) |
| `end` | Cancel active mission |
| `i` / `j` / `k` / `l` | Manual takeover **from your own display** (needs `ctrl+alt` on the nested lane) — see below |
| arrow keys | Manual takeover, at the game window or your own display |
| `x` | Toggle weapon loop (battle only) |
| `p` | Manual padlock cooldown trigger |
| `v` | Save debug screenshot with crop overlays |
| `b` | Inject simulated respawn OCR result (testing) |
| `backspace` | Stop wingman, leaving MetalStorm up for manual flight; press again to close everything |
| `z` | Finish the round, then exit and close MetalStorm |

**Lobby manual.** Press `enter` outside a battle and the game is yours until you
press it again ([SAF-001.5](docs/requirements/001-safety.md)). Wingman clicks and presses nothing, but still reads the
screen, and a battle you start is yours to fly. You can type in the party chat: at the game window no
key but `enter` and the arrow keys is a hotkey, so `z` and `backspace` there need
`ctrl+alt`. An `enter` that sends a message keeps lobby manual on; `enter` on its
own ends it. Press `enter` before you type, because until then each letter is still a hotkey.

**Missions.** The jet picks the mission ([ADR 171](docs/adr/171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md)): the name on the lobby label is matched against
`jet_profile.profiles`, and any other jet flies `mission.default_mission` in
`wingman/config.yaml`. Battle entry and `Home` ([ADR 212](docs/adr/212-the-mission-start-key-moves-from-u-to-home.md)) launch it, and a respawn restarts it ([ADR 145](docs/adr/145-mission-jas39-cloak-and-u-launches-the-configured-mission.md)). There are
two. `acs` (ACS_MISSION, the default, [Design 011](docs/hldd/011-acs-mode-hldd.md))
climbs, fires along the bore sight and hands over to pursuit; it was the Su-30 script, renamed once it flew other jets.
`j20`, flown by the J-20, is the original padlock mission: when the primaries run out it descends, levels
out and attacks as `acs` does, then resupplies, climbs back and resumes search and destroy. The loiter, survey, JAS39 and F-111
missions were removed ([ADR 160](docs/adr/160-acs-mission-and-j20-are-the-only-missions.md)). Each mission is specified in
[`docs/missions/`](docs/missions/). In every mission, flares are fired by the
incoming-missile detector, so they go out only when a missile is actually
inbound.

`i/j/k/l` are wingman's own roll and pitch commands, so at the **game window** they
are indistinguishable from its presses and are ignored there. `enter` and the
arrow keys are never injected by wingman, which is why they work bare. A respawn
ends the takeover and the last mission resumes automatically.

Hotkeys work on Linux without root or `input` group membership — key injection uses XTest and hotkey listening uses the X11 RECORD extension (see [ADR 053](docs/adr/053-linux-one-command-launch.md)).

Note: automated replay/capture test lanes disable hotkeys to avoid accidental interruption during CI-style runs.

---

## Validation

Layered lanes from fast unit checks to runtime-realistic gates:

```bash
make test-fast          # the suite less its real-EasyOCR (`slow`) tests: the edit-and-run loop
make test               # core pytest suite and HTML report — portable, runs on any clone
make tp                 # fast preview bundle: test + ADR044/ADR045 gates + runtime metrics
make tp-full            # full preview bundle: tp + ADR037 PATH1/PATH2 real-OCR lane
make rr-path1-gate      # ADR044 deterministic runtime replay gate (full wingman.main loop + assertions)
make rr-live-path1-gate # ADR045 live-screen gate (desktop presenter + real monitor capture)
make ocr                # ADR037 real-OCR integration tests (PATH1/PATH2)
```

Run `make tp` before proposing a release; `make tp-full` for the complete pre-release sweep.

**`make tp` and `make tp-full` are veda-only** ([ADR 100](docs/adr/100-repository-growth-and-generated-artifacts.md) D7): the screenshot
corpora those gates need are no longer tracked in git — they live on veda's
disk alone, to keep the repository from growing unbounded. Both targets
refuse to run with a clear error on any other host. `make test` stays fully
portable: every corpus-dependent test skips gracefully instead of failing
when the corpus is absent, so a fresh clone still gets a real, if narrower,
green run.

---

## Calibration and Crop Workflow

```bash
make calibrate
make calibrate-crop CROP=respawn
make add-crops
make screenshot                  # snipping tool: drag a region anywhere on screen; Enter captures, Backspace exits
make show                        # open the newest `v` screenshot in VS Code; N=3 opens the last three
```

Calibration references come from the same gate-corpus screenshots the test
lanes use ([ADR 072](docs/adr/072-calibration-screenshot-consolidation.md)) — after a game UI update, one unattended `make p1` run
refreshes both the test fixtures and the calibration references.

---

## Runtime Performance

Measured across the release baseline — **725 sessions, 604,263 OCR samples**:

| crop | mean | p95 |
|------|------|-----|
| incoming | 0.460 s | 0.373 s |
| respawn | 0.423 s | 0.228 s |
| health | 0.432 s | 0.380 s |
| ammo_flares | 0.375 s | 0.207 s |
| ammo_missiles | 0.384 s | 0.195 s |
| telemetry | 0.666 s | 0.374 s |
| **incoming to flare** | **0.486 s** | — |

Sampling is on a fixed **1.5 s tick**, with 13 thread-local EasyOCR readers
across 33 calibrated crops.

Every session writes per-crop OCR timings and incoming→flare reaction latency to `docs/performance/current/`, which `make wrelease` promotes into `docs/performance/release/` as the comparison baseline. That baseline is not in git: it lives on veda, the only host that generates performance reports ([ADR 100](docs/adr/100-repository-growth-and-generated-artifacts.md) D8). `PerformanceTracker` fails the run if the current session regresses against that baseline beyond the thresholds in `config.yaml`.

---

## Score and Resource Dashboard

Every round's score, the squadron's standing and each session's memory use are
charted in Grafana ([Design 018](docs/hldd/018-score-per-round-in-grafana-hldd.md)).
The ingest (`scripts/round-scores.py`) reads the session stats files and logs
wingman already writes into Postgres; both run in Docker beside Grafana, and the
dashboard itself is provisioned from `grafana/dashboards/score-per-round.json`.

```bash
make grafana         # start the stack, ingest, serve http://127.0.0.1:3001
make grafana-ingest  # load new rounds and samples into a running stack
make grafana-down    # stop the stack (the rows stay in its volume)
```

The stack runs on veda only, and only with `score_dashboard.enabled` set in
`wingman/config.local.yaml` and the passwords in `grafana/.env`
(copy `grafana/.env.example`).

Granularity, aggregate, metric, moving-average and tag selectors drive every
panel, and the dashed orange markers are play-affecting changes from
`grafana/changes.yaml`.

![Score dashboard: totals, score per round with moving averages, score range by jet, squadron rank and trophies](docs/images/dashboard_1.png)

*Two days of play. Score per round, coloured by account, with wingman's moving
average in blue and manual takeover in orange; the score range of each jet; and
the squadron's leaderboard rank and trophies read from the lobby
([ADR 166](docs/adr/166-read-the-squadron-leaderboard-from-the-lobby.md)).*

More views: [thirty days, with wingman by jet](docs/images/dashboard_2.png)
([ADR 167](docs/adr/167-read-each-rounds-jet-from-the-lobby.md)) · [the resource
trail](docs/images/dashboard_3.png): memory, threads, open files and OCR time
per session ([Performance 008](docs/performance/008-long-session-memory-leak-and-ocr-degradation.md)).

### Fleet peers

Other machines' sessions reach the same dashboard through the fleet link
([Design 023](docs/hldd/023-fleet-link-veda-and-impulse-hldd.md)). Each peer copies its finished
files to an outbox, and veda pulls them over SSH with a key that can read only that outbox. The
**Host** box picks whose rows the panels show, veda by default, and the Fleet panels compare the
hosts. veda also pushes the tree it flies to each peer, which switches to it at its own next
session start. The terrain service then runs wherever its map data is
([ADR 249](docs/adr/249-the-terrain-service-runs-wherever-its-map-data-is.md)). Each host writes
its own session figures into its run file, and veda compares the hosts from those
([ADR 252](docs/adr/252-each-host-reports-its-own-session-figures-and-veda-compares-them.md)).

```bash
make fleet-check     # veda: each peer resolves, answers, keys, clock, release and tree
make fleet-pull      # veda: pull each peer's finished files, then ingest
make fleet-status    # veda: each peer's last pull, latest session and parity
make fleet-deploy    # veda: push the working tree and its data now (HOST=<peer> for one)
make fleet-backfill  # a peer, once: copy its history to the outbox
```

The fleet is off unless `fleet.enabled` is set in each machine's `wingman/config.local.yaml`.
[Job Aid 015](docs/job-aids/015-provision-a-wingman-machine.md) lists the steps to add a machine.

Machines can also fly as one party
([ADR 256](docs/adr/256-each-teams-leader-invites-its-member-from-each-solo-lobby.md)). A team is
a leader account and a member account, for example `make r` on veda with `make r3` on a peer. It may
have more members, each on a peer of its own: then no seat readies until every one is in the party
([ADR 267](docs/adr/267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md)).
From each solo lobby the leader invites the member from the game's INVITE PLAYERS page. The
member holds PLAY until the invite arrives and accepts it. No other invite is taken: the
leader rejects every one, and the member accepts only the one whose dialog names its leader.
Neither clicks PLAY alone: a party's
lobby shows READY, and PLAY is held for as long as it shows. Both turn their own ALLOW PARTY
INVITES FROM to ALL PLAYERS on that page, the member on a visit of its own from its first
lobby. The roster, the accounts' in-game
names and `teams.enabled` go in each machine's `wingman/config.local.yaml`. None ship.

After a team session, `make team-report` on veda pairs the seats' rounds and compares the
seats, the sessions and each seat's flying outside a party
([ADR 258](docs/adr/258-each-round-records-its-team-seat-and-party-and-a-report-pairs-the-seats.md)).
The score dashboard ranks the teams against each other
([ADR 259](docs/adr/259-the-dashboard-ranks-the-teams-by-the-score-of-the-rounds-they-flew-together.md)),
and shows whether deaths, crashes, stalls or flights out of the arena have become more common
([ADR 265](docs/adr/265-the-dashboard-shows-what-got-worse.md)).
`make alpha`, `make bravo`, `make charlie`, and the three-seat `make delta` and `make epsilon` each start
a team from one machine. Each member starts on its fleet peer and the leader runs in the foreground here. None starts
while a session is running on any of them. An account can sit in more than one team: these commands tell each
session its team in `WINGMAN_TEAM`. A plain `make r` to `make r4` flies solo and invites nobody,
whatever the roster says. `make r4` runs on veda and impulse only.

---

## Hardware Target — CPU Only, Deliberately

Wingman runs entirely on the **CPU**. OCR's GPU switch, `respawn_detection.use_gpu`,
is set to `false` (despite its name, it applies to every OCR reader), and every
calibration, performance baseline and regression threshold in the project was
measured that way.

That is a design decision, not an oversight. The target range is **a low-end
laptop through to a desktop workstation**, with no GPU requirement, because:

- MetalStorm itself does not need a GPU, so neither should Wingman. Requiring
  one would shut out machines that already run the game.
- One hardware profile means one set of baselines. The release performance
  baseline, the [ADR 092](docs/adr/092-leak-detection-gates.md) leak-gate thresholds and the [ADR 090](docs/adr/090-memory-guard-bounded-session.md) memory-guard
  limits were all measured on CPU-only runs; a GPU profile would need its own
  set of each.
- OCR on a GPU is not guaranteed to read exactly as it does on the CPU, and
  both the [ADR 044](docs/adr/044-runtime-screenshot-driven-automation-lane.md) replay gate and the [ADR 037](docs/adr/037-timed-screenshot-replay-integration-testing.md) real-OCR lane assert on what OCR
  reads.

A faster profile is designed in
[Design 008](docs/hldd/008-gpu-accelerated-realtime-wingman-hldd.md). Its
central claim is that the 1.5 s tick, not OCR, limits reaction time, so its
first step needs no GPU: a fast lane that checks for incoming missiles on every
frame with CPU template matching. A GPU would come after that, for terrain
scanning, batched OCR and headroom, and only if measurements justify it.
Nothing in it is scheduled, and the CPU path would remain the default.

---

## Roadmap

Wingman evolves through deliberate phases, each raising the AI level of the system. The full plan lives in [`docs/PROJECT_AI_ROADMAP.md`](docs/PROJECT_AI_ROADMAP.md).

| Phase | Focus | AI Level | Status |
|-------|-------|----------|--------|
| 1–2 | Unattended automation: OCR perception, formal FSM, mission loops, replay-based validation, performance tracking | Scripted automation | ✅ Complete |
| **3** | **Behavior tree for adaptive tactics: the aircraft chooses what to do from live battlefield state instead of following a fixed script — and the start of multi-instance squad coordination** | **Task planning** | **🎯 In progress (active)** |
| 4 | Reinforcement learning — strategy improves from gameplay outcomes | Learning | Future |
| 5 | Deep RL + vision — policies from raw frames | Research | Future |

Learning has a first foothold ahead of Phase 4: the per-round trials already
move their own shares with the measured outcome
([Design 022](docs/hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md)).

**Multi-agent squad coordination is not a distant end-phase — it begins during Phase 3 and continues beyond it.** The behavior tree is what makes coordination practical: each Wingman instance can hold a role (aggressive, loiter, target-painting, support) as a tactic configuration of the same tree, so the first squad work is multiple instances flying complementary roles. Later phases deepen coordination (shared target priority, learned policies) rather than introduce it.

### Where Phase 3 stands

The behavior tree ([ADR 024](docs/adr/024-phase3-behavior-tree-architecture.md), built on `py_trees`) runs **active** in every session. Each tick it freezes an analyzer snapshot (health, ammo, minimap rings, altitude, respawn state) and a priority selector picks the tactic:

- **Engage** — minimap ring-engage geometry: steer toward contacts, orbit when merged ([ADR 024](docs/adr/024-phase3-behavior-tree-architecture.md) 3.1a, [ADR 028](docs/adr/028-enemy-quadrant-detection-and-nose-orientation.md))
- **MissileEvade** — evasive manoeuvre on incoming-missile detection ([ADR 070](docs/adr/070-missile-evade-tactic.md)); live sessions measure 90% vs 68% ten-second survival with the evade on (n=122 engagements)
- **Climb** — closed-loop climb-to-operating-altitude, including the mission-start climb prologue ([ADR 073](docs/adr/073-climb-tactic-shadow-first.md)), and ground-crash recovery: when altitude over descent rate predicts an impact, it pulls up on the afterburner, braking only while the dive is steep, and that recovery also flies through an ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) pursuit once the pursuit has neither its target nor the resupply marker in view, handing the chase back when the flight path is level or one of them comes into view ([ADR 086](docs/adr/086-climb-exit-attitude-and-time-to-ground-recovery.md), [ADR 148](docs/adr/148-a-dive-recovery-flies-through-a-pursuit.md), [ADR 159](docs/adr/159-the-emergency-climbs-nose-up-carries-the-afterburner.md), [Action Item 002](docs/action-item/002-emergency-climb-abandons-resupply.md)). Terrain ahead is watched from the forward view, and two warnings that agree start the recovery. [Design 001](docs/hldd/001-terrain-avoidance-hldd.md) now puts speed, dive angle and height first, starting with a speed limit in dives (live trial)
- **Eject** — the missiles-empty response: ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) pursuit on the secondary weapon, a flight to the resupply point once every rack is empty ([ADR 152](docs/adr/152-pursuit-resupply-priority.md)), and the eject-and-dive that trades an empty airframe for a rearmed respawn (ADR [056](docs/adr/056-game-battle-eject-fsm-state.md)/[069](docs/adr/069-eject-impulse-rotation-and-ballistic-descent.md))
- **Disengage / Idle / RespawnWait** — supporting tactics and selection-only states

New tactics enter through a **shadow-first pipeline** ([ADR 073](docs/adr/073-climb-tactic-shadow-first.md)): a candidate tactic first runs selection-only, logging what it *would* do against live data; only after shadow evidence holds up does it get actuation. Per-engagement survival stats (ADR [055](docs/adr/055-mission-level-statistics-tracker.md)/[070](docs/adr/070-missile-evade-tactic.md)) close the loop with A/B evidence from unattended soaks.

### ACS: one combat mode for any fighter

Wingman's first combat logic was built for the J-20, which fires its missiles
through the padlock. Most other jets don't use the padlock. They need
boresight: the pilot points the nose at the target. **ACS** (Autonomy Core System,
[Design 011](docs/hldd/011-acs-mode-hldd.md)) is the airframe-independent
combat layer. It works the kill chain from what is on screen: find, fix,
track, target, engage, assess.

Built and flying today:

- **Target tracking**: locks an enemy nameplate on screen and measures how far
  the nose is off it ([Design 005](docs/hldd/005-target-tracking-hldd.md)).
- **Icon-directed search**: when nothing is locked, steers towards the arrows
  the game draws for off-screen enemies.
- **Pursuit**: chases and fires using both roll and pitch until the weapons are
  empty ([Design 015](docs/hldd/015-target-tracking-pursuit-mode-hldd.md)).
- **Boresight firing**: fires the selected weapon while the nose is steered
  onto the target, without using the padlock.
- **Objectives** (live trial): steers to the resupply point as missiles run
  out ([ADR 152](docs/adr/152-pursuit-resupply-priority.md)), to the crown's
  marker in priority-target matches, and through the control points the enemy
  holds in air superiority
  ([Design 015](docs/hldd/015-target-tracking-pursuit-mode-hldd.md)).

- **Jet detection** (live): the jet read off the lobby
  picks the mission, so a J-20 flies `j20` and any other jet `acs`
  ([ADR 171](docs/adr/171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md)).

Not built yet: weapon-lock confirmation, and choosing the engagement tactic
inside the behavior tree from the jet profile
([Design 011](docs/hldd/011-acs-mode-hldd.md)). Today ACS_MISSION
(`acs`) and the missiles-empty response start the ACS
([Design 011](docs/hldd/011-acs-mode-hldd.md)) pieces
([ADR 160](docs/adr/160-acs-mission-and-j20-are-the-only-missions.md)).

---

## Documentation Index

Roadmap: [`docs/PROJECT_AI_ROADMAP.md`](docs/PROJECT_AI_ROADMAP.md) · Architecture: [`docs/architecture.md`](docs/architecture.md) · Contribution guide: [`CONTRIBUTING.md`](CONTRIBUTING.md)

### Core ADRs — the architecture of Wingman's logic

| Document | Description |
|---|---|
| [`docs/adr/024-phase3-behavior-tree-architecture.md`](docs/adr/024-phase3-behavior-tree-architecture.md) | **The Phase 3 behavior tree**: tactic selector, snapshot model, actuation cutover |
| [`docs/adr/025-formalise-game-state-machine.md`](docs/adr/025-formalise-game-state-machine.md) | The formal FSM that drives the match loop |
| [`docs/adr/060-tick-loop-handlers-and-typed-event-registry.md`](docs/adr/060-tick-loop-handlers-and-typed-event-registry.md) | Tick-loop handler objects and the orchestration event registry |
| [`docs/adr/021-ocr-pipeline-design-rationale.md`](docs/adr/021-ocr-pipeline-design-rationale.md) | Why the OCR perception pipeline is built the way it is |
| [`docs/adr/023-percentage-coordinate-crop-regions.md`](docs/adr/023-percentage-coordinate-crop-regions.md) | Percentage-coordinate crop regions — the perception addressing scheme |
| [`docs/adr/028-enemy-quadrant-detection-and-nose-orientation.md`](docs/adr/028-enemy-quadrant-detection-and-nose-orientation.md) | Minimap enemy bearing — the spatial input behind Engage geometry |

### Tactics and flight logic

| Document | Description |
|---|---|
| [`docs/adr/171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md`](docs/adr/171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md) | The jet read off the lobby picks the mission; mission_j20's rearm cycle |
| [`docs/adr/070-missile-evade-tactic.md`](docs/adr/070-missile-evade-tactic.md) | MISSILE_EVADE_MODE tactic (d1–d13, live V5 survival evidence) |
| [`docs/adr/073-climb-tactic-shadow-first.md`](docs/adr/073-climb-tactic-shadow-first.md) | Climb tactic and the shadow-first validation pipeline for new tactics |
| [`docs/adr/086-climb-exit-attitude-and-time-to-ground-recovery.md`](docs/adr/086-climb-exit-attitude-and-time-to-ground-recovery.md) | Dive recovery on predicted time to ground |
| [`docs/adr/148-a-dive-recovery-flies-through-a-pursuit.md`](docs/adr/148-a-dive-recovery-flies-through-a-pursuit.md) | Ground-crash recovery inside an ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) pursuit: airbrake, pull-up, hand-back, with live evidence |
| [`docs/adr/159-the-emergency-climbs-nose-up-carries-the-afterburner.md`](docs/adr/159-the-emergency-climbs-nose-up-carries-the-afterburner.md) | The emergency climb pulls up on the afterburner; the airbrake is for a steep dive only |
| [`docs/adr/152-pursuit-resupply-priority.md`](docs/adr/152-pursuit-resupply-priority.md) | Resupply priority in pursuit: rearm at the resupply point instead of ejecting |
| [`docs/adr/056-game-battle-eject-fsm-state.md`](docs/adr/056-game-battle-eject-fsm-state.md) | Eject as a first-class FSM state |
| [`docs/adr/069-eject-impulse-rotation-and-ballistic-descent.md`](docs/adr/069-eject-impulse-rotation-and-ballistic-descent.md) | Eject descent: impulse rotation + ballistic phase |
| [`docs/adr/059-health-gated-immediate-mission-restart.md`](docs/adr/059-health-gated-immediate-mission-restart.md) | One restart path: mission restarts when health returns |

### Design documents (HLDD)

| Document | Description |
|---|---|
| [`docs/hldd/011-acs-mode-hldd.md`](docs/hldd/011-acs-mode-hldd.md) | **ACS**: the airframe-independent combat layer: what exists, what is still to build |
| [`docs/hldd/015-target-tracking-pursuit-mode-hldd.md`](docs/hldd/015-target-tracking-pursuit-mode-hldd.md) | ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) pursuit and icon-directed search, with rollout evidence and open questions |
| [`docs/hldd/005-target-tracking-hldd.md`](docs/hldd/005-target-tracking-hldd.md) | ACS ([Design 011](docs/hldd/011-acs-mode-hldd.md)) target tracker: finding and locking enemy nameplates on screen |
| [`docs/hldd/001-terrain-avoidance-hldd.md`](docs/hldd/001-terrain-avoidance-hldd.md) | Terrain avoidance: the direction (speed, dive angle and height first; the forward view second), the forward-view detectors, and the measurements behind both |
| [`docs/hldd/017-terrain-map-from-flight-footage-hldd.md`](docs/hldd/017-terrain-map-from-flight-footage-hldd.md) | Free airspace record and golden resupply paths: where aircraft have flown safely on each arena, the flight planner's query on it, a recorded path to each resupply ring, and the 3D airspace view (`make airspace`). Builds on [Design 020](docs/hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md)'s position fix |
| [`docs/hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md`](docs/hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md) | Terrain service: each arena's collision geometry from the game's map files, the position fix from the minimap, and the ground and time to impact on every battle tick |
| [`docs/hldd/021-gun-aim-on-the-lead-ring-hldd.md`](docs/hldd/021-gun-aim-on-the-lead-ring-hldd.md) | Gun aim on the lead ring: finding the ring, firing while the crosshair is on it, steering onto it |
| [`docs/hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md`](docs/hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) | Reinforcement learning over wingman's choices: Thompson sampling for the per-round trials |
| [`docs/hldd/018-score-per-round-in-grafana-hldd.md`](docs/hldd/018-score-per-round-in-grafana-hldd.md) | The Grafana dashboard: score per round, squadron rank and trophies, wingman by jet, and the resource trail |
| [`docs/hldd/023-fleet-link-veda-and-impulse-hldd.md`](docs/hldd/023-fleet-link-veda-and-impulse-hldd.md) | Fleet link: Impulse's sessions on VEDA's dashboard and the VEDA-or-Impulse comparison first, then a live link for squadron coordination ([Design 004](docs/hldd/004-strike-package-bravo-hldd.md), [Design 002](docs/hldd/002-alpha-strike-hldd.md)) |
| [`docs/hldd/024-wingman-launcher-hldd.md`](docs/hldd/024-wingman-launcher-hldd.md) | Wingman launcher (built: [ADR 268](docs/adr/268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md), [ADR 271](docs/adr/271-the-launcher-finishes-sessions-follows-logs-and-shows-each-setting-as-it-stands.md)): one small window in place of an icon for each account and team, to start sessions, see what each machine flies and finish a team from one place |
| [`docs/hldd/009-nested-display-isolation-hldd.md`](docs/hldd/009-nested-display-isolation-hldd.md) | Nested display lane: the four `DISPLAY` consumers and the takeover-key listener |
| [`docs/hldd/008-gpu-accelerated-realtime-wingman-hldd.md`](docs/hldd/008-gpu-accelerated-realtime-wingman-hldd.md) | **A GPU-accelerated real-time profile** — batched GPU OCR, per-frame missile detection, and what must not regress. Design only; the CPU path stays the default |

### Perception and detection

| Document | Description |
|---|---|
| [`docs/adr/046-incoming-template-matching-replacement.md`](docs/adr/046-incoming-template-matching-replacement.md) | Incoming-missile detection via template matching with OCR fallback |
| [`docs/adr/064-dual-sensor-respawn-detection.md`](docs/adr/064-dual-sensor-respawn-detection.md) | Dual-sensor respawn detection (supersedes the rejected [ADR 062](docs/adr/062-health-signal-respawn-detection-retiring-respawn-ocr.md)) |
| [`docs/adr/063-health-ocr-value-confirmation-filter.md`](docs/adr/063-health-ocr-value-confirmation-filter.md) | Health OCR value-confirmation filter for degraded-read regimes |
| [`docs/adr/067-metric-hud-units-pitch-normalization-recalibration.md`](docs/adr/067-metric-hud-units-pitch-normalization-recalibration.md) | Metric HUD telemetry units and pitch normalization |

### Validation and requirements

| Document | Description |
|---|---|
| [`docs/adr/037-timed-screenshot-replay-integration-testing.md`](docs/adr/037-timed-screenshot-replay-integration-testing.md) | Replay integration harness with assertion engine |
| [`docs/adr/044-runtime-screenshot-driven-automation-lane.md`](docs/adr/044-runtime-screenshot-driven-automation-lane.md) | Deterministic runtime replay gate (PATH1) |
| [`docs/adr/045-dual-lane-runtime-validation-replay-and-live-screen.md`](docs/adr/045-dual-lane-runtime-validation-replay-and-live-screen.md) | Dual-lane runtime validation: replay + live screen |
| [`docs/adr/071-single-gate-corpus-screenshot-set.md`](docs/adr/071-single-gate-corpus-screenshot-set.md) | One screenshot corpus for all test lanes |
| [`docs/adr/066-strictdoc-requirements-adoption.md`](docs/adr/066-strictdoc-requirements-adoption.md) | StrictDoc requirements with source traceability |

### Platform and setup

| Document | Description |
|---|---|
| [`docs/job-aids/001-setup-and-usage.md`](docs/job-aids/001-setup-and-usage.md) | Setup and usage |
| [`docs/job-aids/006-calibrate-crop-regions.md`](docs/job-aids/006-calibrate-crop-regions.md) | Calibration |
| [`docs/job-aids/008-performance-regression-workflow.md`](docs/job-aids/008-performance-regression-workflow.md) | Performance workflow |
| [`docs/job-aids/010-run-metalstorm-on-linux.md`](docs/job-aids/010-run-metalstorm-on-linux.md) | Linux setup: Heroic, umu-run, PipeWire grant |
| [`docs/job-aids/011-wingman-keybindings.md`](docs/job-aids/011-wingman-keybindings.md) | In-game keybinding configuration (Linux) |
| [`docs/job-aids/013-join-mobius-squadron.md`](docs/job-aids/013-join-mobius-squadron.md) | Mobius Squadron: where the name comes from, how to join, and pasting a call sign into the game (`make clip`) |
| [`docs/job-aids/014-add-an-account-and-keep-bindings-in-sync.md`](docs/job-aids/014-add-an-account-and-keep-bindings-in-sync.md) | Add another game account (`make r2`), and keep bindings and settings the same across accounts |
| [`docs/job-aids/015-provision-a-wingman-machine.md`](docs/job-aids/015-provision-a-wingman-machine.md) | Provision a machine: from a fresh Ubuntu install to its first round, the fleet and a seat in a team |
| [`docs/job-aids/016-copy-an-accounts-login-to-another-machine.md`](docs/job-aids/016-copy-an-accounts-login-to-another-machine.md) | Copy an account's login to another machine (`make share-login`), so nobody types it there |
| [`docs/adr/049-linux-migration-game-and-automation-layer.md`](docs/adr/049-linux-migration-game-and-automation-layer.md) | Linux migration decisions and implementation summary |
| [`docs/adr/050-wayland-screen-capture.md`](docs/adr/050-wayland-screen-capture.md) | PipeWire screen capture on GNOME Wayland |
| [`docs/adr/053-linux-one-command-launch.md`](docs/adr/053-linux-one-command-launch.md) | Full Linux input stack: window detection, XTest, XRecord |
