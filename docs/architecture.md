# Wingman — Architecture

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Active | 2026-12-09 | 1.10.0          |

This document explains how wingman is built: what runs and in what order, what
it reads from the screen, how it decides what to fly, and who may press which
key. It describes the code in this tree, including the parts that are still in
shadow or in a trial, and says which is which.

- For why a piece is the way it is, follow the ADR or design link beside it.
  [docs/adr/](adr/) holds every decision, and
  [Decisions that shape the architecture](#decisions-that-shape-the-architecture)
  lists the ones to read first.
- For where the project is heading, see the phase table in the
  [README](../README.md) and the [roadmap](PROJECT_AI_ROADMAP.md). The target
  architecture is Future 003, in `docs/FUTURE/`.
- Defects found and not yet fixed are listed in the code reviews in
  `docs/code-review/`; the latest is Code Review 020. The `CR-0NN-NN` item IDs
  cited below refer to those reviews.

`docs/FUTURE/` and `docs/code-review/` are kept out of git, so Future 003, the
code reviews and their `CR-` IDs can be opened only in a local checkout.

The first two sections give the whole picture. The rest are reference
sections: each stands alone, so go straight to the one you need.

## Contents

1. [The system in one page](#the-system-in-one-page)
2. [Terms](#terms)
3. [One tick of the main loop](#one-tick-of-the-main-loop)
4. [Sensing](#sensing)
5. [The game state machine](#the-game-state-machine)
6. [Deciding what to fly](#deciding-what-to-fly)
7. [Acting on the game](#acting-on-the-game)
8. [A round, from lobby to lobby](#a-round-from-lobby-to-lobby)
9. [Threads](#threads)
10. [Display Topology](#display-topology)
11. [Configuration](#configuration)
12. [Records and measurement](#records-and-measurement)
13. [Testing without the game](#testing-without-the-game)
14. [Module map](#module-map)
15. [Open work](#open-work)
16. [Decisions that shape the architecture](#decisions-that-shape-the-architecture)

---

## The system in one page

Wingman plays MetalStorm unattended. It reads the game's picture, decides what
the aircraft should do, and presses keys. It has three layers, in the order the
data flows:

```mermaid
flowchart LR
  subgraph sense [Sense]
    cap[Capture]
    ana[Game state analyzer]
    vis[Vision readers]
  end
  subgraph decide [Decide]
    fsm[Game state machine]
    loop[Main loop and tick handlers]
    tree[Behavior tree]
    mis[Missions and the pursuit]
  end
  subgraph act [Act]
    ctrl[Controller]
    actu[Actuator]
  end
  cap --> ana
  cap --> vis
  ana --> fsm
  ana --> loop
  fsm --> loop
  loop --> tree
  tree --> ctrl
  loop --> ctrl
  vis --> mis
  mis --> ctrl
  ops[Operator hotkeys and takeover] --> ctrl
  ctrl --> actu
  actu --> game[MetalStorm on the nested display]
  game --> cap
```

- **Sense.** `Capture` grabs the game's picture. `GameStateAnalyzer` reads text
  and icons from it on background threads (EasyOCR and template matching) and
  keeps the newest result of each read in a cache. Vision readers, such as the
  target tracker, find what the pursuit steers by.
- **Decide.** The game state machine says which screen the game is on. The main
  loop ticks every 1.5 s: it acts on state changes, runs the reflexes, and ticks
  the behavior tree, which picks one tactic. Missions and the pursuit are
  threads with their own, faster loops.
- **Act.** The `Controller` turns decisions into key presses and clicks. Every
  press goes through one `Actuator`, which records who holds each key.

**Two clocks.** The main loop's 1.5 s tick (`loop_interval_sec`) sets the pace
of decisions about the game: state changes, the choice of tactic, the end of a
round. Flying needs to be faster, so the loops that steer run on their own
threads. The pursuit steers every 0.1 s and fires every 0.3 s. Held manoeuvres
time themselves. A flare burst fires the moment an incoming warning is read:
a trigger thread watches the cached detection, and the main loop's next pickup
starts the roll ([ADR 254]).

**Rules the design keeps.**

| Rule | Why | Where |
|---|---|---|
| The main loop never waits on OCR. | A blocked loop would stop the hotkeys, the flares and the takeover with it. | Background readers write caches, and `analyze_frame` returns at once. [ADR 004], [ADR 022] |
| Tree leaves read one frozen snapshot per tick. | Every leaf sees the same world, and a test can build one. | `AnalyzerSnapshot`, [ADR 024] |
| One module presses keys, and every press names its owner. | Two writers of one key used to release each other's holds. | `actuator.py`, CR-018-09, [ADR 151] |
| The operator can take over at any moment, and no key outlives wingman. | The operator's hands win. X keeps a held key down after the process dies. | [SAF-001], [SAF-007] |
| Only one wingman runs. | Two instances would fight each other and the operator. | A lock claimed at startup, [SAF-014] |
| The game runs on its own X display. | Keys and captures cannot reach the operator's desktop. | [ADR 099], [Display Topology](#display-topology) |
| A new behavior runs in shadow first, then as a per-round trial. | Round outcomes are noisy, and only randomized arms show an effect. | `round_trial.py`, [Design 022] |

---

## Terms

| Term | Meaning |
|---|---|
| Tick | One pass of the main loop, every 1.5 s. |
| Crop | A named rectangle of the screen that one reader looks at, in fractions of the frame (`crops:` in `config.yaml`, [ADR 023]). |
| Snapshot | `AnalyzerSnapshot`: a frozen copy of what perception knows, taken once a tick. Tree leaves read nothing else. |
| Game state | Which screen the game is on: lobby, matchmaking, battle or the end screens. The states of the FSM. |
| Tactic, leaf | One choice in the behavior tree, such as Climb or MissileEvade. |
| Reflex | A rule outside the tree that runs every tick or on an event, such as the flares or the cruise afterburner. |
| Mission | The script that flies a life: `mission_acs` or `mission_j20`. |
| ACS | Autonomy Core System: fighting by pointing the nose at what is on screen, so it works on any jet ([Design 011]). |
| Pursuit | ACS's chase loop, `Controller.pursue_and_engage` ([Design 015]). Most of a round is flown in it. |
| Padlock, boresight | Two ways to aim. Padlock is the game's camera lock, which the J-20 can fire through. Boresight is firing where the nose points. |
| Rack | One weapon's ammunition. With every rack empty, the pursuit flies to resupply. |
| Resupply, rearm | Flying through the yellow resupply ring to refill the racks. |
| Owner, lease | The name a writer gives the Actuator with each press. A leased key stays down while any owner still holds it. |
| Takeover | The operator flying by hand. Wingman drops only flares until the aircraft is handed back. |
| Shadow | Computed and logged, with no effect on flight. |
| Trial, arm, share | A per-round experiment. Each round draws an arm, and the share is the chance that a round gets the new behavior. |
| HUD | The game's instruments: health, speed, altitude and ammunition. |
| Nested display | The private X display (`:3`) the game runs on. |

---

## One tick of the main loop

`main()` in `wingman/main.py` sets everything up, claims the single-instance
lock ([SAF-014]) and then loops. Per-concern logic lives in handler objects in
`tick_handlers.py` ([ADR 060]), which the loop calls in a fixed order. Each
tick:

1. **Bookkeeping.** Leave if an exit was requested. Sample memory and threads
   (the `RESOURCE` log lines), poll the game's own statistics, and note
   liveness progress.
2. **End the session if it should end.** Each of these leaves the loop through
   the normal exit path: a pending `z` with no round in progress ([ADR 094]);
   the game process gone ([ADR 105]); an update dialog or reload prompt
   ([ADR 093]); the liveness guard ([ADR 093]) or the memory guard ([ADR 090])
   at a safe point; and, in recorded sessions only, GAME_BATTLE_EJECT stuck
   with nothing flying the aircraft ([Anomaly 003]).
3. **Capture** one frame. A failed grab skips the tick.
4. **Read perception.** `analyzer.analyze_frame(frame)` returns the newest
   cached results without waiting.
5. **Act on each state change, in order.** The `TransitionQueue` hands over
   every FSM transition since the last tick (CR-018-14). For each one the
   loop logs it and counts it toward the session cycle ([ADR 202]). It also:
   - stops a running eject at the end of a round;
   - closes the round's count of objectives flown through;
   - cancels the mission on lobby entry, and when the battle HUD is lost
     ([ADR 195]);
   - starts or stops the lobby's ESC loop;
   - calls every handler's `on_state_change`.
6. **Startup stall.** If no battle has been reached within
   `startup_stall_exit_after_s` (600 s), log an ERROR and exit wingman. The
   machine is left running.
7. **Missile count.** The ammunition handler debounces the missile reading
   toward a confirmed empty rack.
8. **Lobby errands.** Read the squadron leaderboard when it is due
   ([ADR 166]), and read the jet's name again during the wait for a match
   ([ADR 168]).
9. **Stall guards.**
   - In GAME_WAITING: check for CANCEL every 3 s, click PLAY again when it is
     missing, and give up after 180 s.
   - In GAME_END_B: force the lobby after 30 s.
   - In GAME_STARTING_STALLED: reclassify the screen through GAME_UNKNOWN.
10. **Reflexes.** Drop flares on a new incoming warning, restart the mission
    when health returns after a death, and handle the ammunition events.
11. **Behavior tree.** Wait briefly for this tick's altitude and speed
    (Code Review 019 cycle 38), freeze a snapshot, select a tactic and
    actuate it (see [Behavior Tree](#behavior-tree)).
12. **Evidence and recovery.**
    - Archive a screen stuck in GAME_UNKNOWN ([ADR 074]).
    - Click the white close cross of an unknown popup ([ADR 146]).
    - Archive health drop-outs ([ADR 080]).
    - Render the HUD snapshot.
13. **Respawn.** While the respawn screen shows, wait 1 s and start the next
    tick. Overlay OCR detects the screen, and health evidence covers its
    misses ([ADR 064]).
14. **End of round.** A new CLICK TO CONTINUE cancels the mission and starts
    the click-through thread (see
    [A round, from lobby to lobby](#a-round-from-lobby-to-lobby)).
15. **Sleep** for the rest of the 1.5 s. The sleep wakes at once on a fresh
    incoming warning or a health-alive event, so flares and restarts do not
    wait for the next tick.

---

## Sensing

### Capture

`Capture` (`capture.py`) returns the game's picture as a BGR `numpy` array, or
`None` when a grab fails. The backend depends on the lane:

| Lane | Backend | Chosen when |
|---|---|---|
| Nested display (shipped) | `mss` reading the nested display's root window (`_MssBackend`, display `:3`) | `nested.enabled: true` |
| On-screen, GNOME Wayland | A PipeWire screencast through the desktop portal (`portal.py`, [ADR 050]). The game window is found with `xwininfo`. | `make r NESTED=0` on Wayland |
| Windows, or an X11 session | `mss` on the configured monitor | the other cases |

Call `get_frame()` only from the thread that built the `Capture`, because
`mss` keeps thread-local state. Other threads use `grab_from_thread()`.

Every thread grab is counted ([ADR 226]). `Capture.last_grab()` tells the
calling thread its last grab's sequence number and time, and whether its picture
repeats the grab before it. A `CAPTURE:` line every 10 minutes splits the
repeats into stale pictures and grabs inside one game frame. With
`nested.shared_grab: true` (off by default), thread grabs go through one
`shared-grabber` thread on one X connection, instead of a fresh connection
per call.

`Capture.add_frame_observer` registers a callable that sees every picture the
`Capture` grabs, the main loop's and the threads' ([ADR 230]). It runs on the
grabbing thread, so it must return at once.

### Perception: `GameStateAnalyzer`

`analyzer.py` owns the game state machine and most of the screen reading. Its
readers run on their own threads and write caches, and the main loop reads the
caches.

| Reader | When it runs | What it reads |
|---|---|---|
| Background OCR, on a 13-worker pool, two torch threads a reader where the machine has room ([ADR 253]) | GAME_BATTLE, GAME_BATTLE_EJECT, GAME_BATTLE_MANUAL and GAME_END_B | the respawn screen, the incoming warning, health, flares, missiles, fuel; altitude and speed (telemetry) |
| Click-to | once the screen has been classified | CLICK TO CONTINUE: the end of a round |
| Lobby quick-scan, every 1 s | lobby buttons in GAME_LOBBY and GAME_WAITING. Popups also in GAME_UNKNOWN and GAME_STARTING_STALLED ([ADR 074]). PLAY again in GAME_STARTING ([ADR 102]). In battle it reads PLAY without clicking, to notice a battle that has become the lobby ([ADR 195]). | PLAY, READY, CANCEL, invitations, error and event popups, stall screens |
| HUD probe | GAME_STARTING, every 0.4 s, called by the game-starting loop | health, speed and altitude: the match has begun ([ADR 189]) |
| Per-frame checks | in `analyze_frame`, in battle | the special weapon's icon ([ADR 173]), the gun's heat bar |
| Startup classifier | GAME_UNKNOWN | lobby, battle and end-screen markers ([ADR 042]) |

**How a read works.** The named crop is cut from the frame and preprocessed
into several variants (grey, binary, upscaled, inverted). EasyOCR reads them,
and the text is matched to the expected words by Levenshtein distance
([ADR 008], [ADR 021]). The incoming warning is an icon, so it is found by
template matching instead, which is faster and surer ([ADR 046]). Outside the
analyzer, the close cross, the gun's lead ring, the rocket's lead diamond and
the terrain service's map fix use template matching too.

**Filters before a value is used.**

- Health counts only once repeated reads agree ([ADR 063]), and a spike far
  above the recent ceiling is rejected ([ADR 030]).
- Altitude and speed pass a plausibility filter: a ceiling on the rate of
  change, and a check for a dropped digit ([ADR 097], [ADR 150]). A fall in
  speed over 300 kph a second waits for a second reading ([ADR 264]). The HUD
  is metric ([ADR 067]).
- The incoming warning is debounced (500 ms).

**Rules.**

- Each pool thread owns its own EasyOCR reader. `_ocr_init_lock` serialises the
  first load of the model. OCR runs on the CPU (`respawn_detection.use_gpu:
  false`, which every reader follows; [ADR 020]).
- On main-loop paths the analyzer's locks are taken with a timeout, and a
  timeout skips the frame ([ADR 022]).
- `_STATE_CROPS` only chooses which crops the debug overlay draws. It does not
  limit what is read.
- The controller and the hotkeys may use only the analyzer members listed in
  `perception.py`, the Perception port (CR-018-15).
  `tests/test_perception_port.py` fails on anything else.

### Readers outside the analyzer

| What it reads | Module | Feeds | Status |
|---|---|---|---|
| Enemy nameplates: the target and the steering error | `tracker.py` ([Design 005]) | the pursuit | live |
| Off-screen enemy arrows | `icon_steering.py` ([Design 015]) | the pursuit's search | live |
| The resupply marker and its pin | `resupply.py` | the pursuit ([ADR 152]) | live |
| The crown's marker and pin | `priority_target.py` | the pursuit | live |
| Enemy-held control points A, B and C | `air_superiority.py` | the pursuit | live |
| Neutral control points, each point's letter, and who holds it on the score bar | `air_superiority.py` | the point run ([ADR 263]) | on in its trial's `run` rounds |
| The gun's lead ring | `lead_ring.py` ([Design 021]) | the pursuit's aim and gun ([ADR 182]) | live |
| The lead diamond of a hold-to-fire weapon | `rocket_lead.py` | the pursuit ([ADR 180]) | live |
| The lead diamond of an aimed ability | `aimed_ability.py` | the pursuit ([ADR 186]) | live |
| The target's range, off its nameplate | `target_range.py` | the gun's range gate ([ADR 177]) | live |
| The selected weapon's name | `weapon_name.py` | the weapon's class ([ADR 180]) | live |
| The special weapon's glyph | `special_weapon.py` | ability presses ([ADR 173], [ADR 190]) | live |
| Minimap rings, friendlies and the arena edge | `engage_nav.py`, the analyzer | Engage, Regroup, BoundaryTurn | live |
| Altitude, speed and flight-path angle | `telemetry.py` | everything that flies | live |
| Altitude and speed by glyph templates, about 1 ms a read | `hud_digits.py` ([ADR 225]) | the `HUDDIGITS:` agreement lines | shadow |
| The map position and the terrain ahead | `terrain_service.py` ([Design 020]) | the climb, TerrainTurn, the escape | trial |
| The lowest point of a pull-out | `pullout.py` | the climb emergency | live |
| The same, on every new picture, read by glyph | `fast_pullout.py` ([ADR 230]) | the `FASTPULLOUT:` lines | shadow |
| Terrain read from the picture | `terrain_loom.py`, `terrain_shapes.py`, `clear_path.py` | the warning agreement | shadow on their own |
| The compass heading | `compass.py` | the `hdg=` log field | logged |
| Where the target is going | `target_projection.py` | nothing | shadow |
| The gun's hits | `gun_damage.py` | nothing | shadow |
| Depth from one picture | `depth_view.py` | nothing | off |
| Position from the full map | `full_map.py` | nothing | dormant: pressing `m` in flight is unsafe |
| The jet's name in the lobby | `jet_name.py` | the choice of mission ([ADR 171]) | live |
| Score, kills, deaths and assists; the kill card; the game's figures | `round_performance.py`, `kill_card.py`, `game_stats.py` | the records | live |

---

## The game state machine

| State | Meaning |
|---|---|
| GAME_UNKNOWN | Startup, or lost. Wingman reads the screen until it recognises the lobby, a battle or the end screens ([ADR 042]). |
| GAME_LOBBY | The lobby. The quick-scan finds PLAY or READY, and the controller clicks it. |
| GAME_WAITING | PLAY has been clicked. Waiting for matchmaking to show CANCEL. |
| GAME_STARTING | Matchmaking, then the match loading. Ends when the HUD shows ([ADR 189]). |
| GAME_STARTING_STALLED | The start timed out after 150 s. The screen is reclassified through GAME_UNKNOWN. |
| GAME_BATTLE | In a match, flying a mission. |
| GAME_BATTLE_EJECT | The pursuit, or the eject dive, owns the aircraft. Both enter it through `eject_started`. The name comes from its first use ([ADR 056]); today it nearly always means an ACS pursuit is flying. |
| GAME_BATTLE_MANUAL | The operator is flying ([SAF-001]). |
| GAME_END_B | The end-of-round screens. |

The diagram is generated from the transition table in `wingman/state.py` by
`make fsm`. `tests/test_fsm_table.py` fails if it drifts.

<!-- BEGIN GENERATED: make fsm -->
```mermaid
stateDiagram-v2
    [*] --> GAME_UNKNOWN : startup
    GAME_UNKNOWN --> GAME_END_B : unknown to end detected
    GAME_UNKNOWN --> GAME_LOBBY : unknown to lobby detected or manual reset
    GAME_UNKNOWN --> GAME_BATTLE : unknown to battle detected or manual force battle
    GAME_LOBBY --> GAME_WAITING : play clicked
    GAME_LOBBY --> GAME_STARTING : cancel detected
    GAME_WAITING --> GAME_STARTING : cancel detected
    GAME_WAITING --> GAME_LOBBY : waiting timeout or manual reset
    GAME_STARTING --> GAME_BATTLE : good luck detected or manual force battle
    GAME_STARTING --> GAME_STARTING_STALLED : starting timeout
    GAME_STARTING --> GAME_LOBBY : starting play visible or manual reset
    GAME_STARTING_STALLED --> GAME_UNKNOWN : starting stalled reclassify
    GAME_STARTING_STALLED --> GAME_STARTING : starting recovery
    GAME_STARTING_STALLED --> GAME_LOBBY : starting give up or manual reset
    GAME_BATTLE --> GAME_UNKNOWN : battle hud lost
    GAME_BATTLE_MANUAL --> GAME_UNKNOWN : battle hud lost
    GAME_BATTLE_EJECT --> GAME_UNKNOWN : battle hud lost
    GAME_BATTLE --> GAME_END_B : click to detected
    GAME_BATTLE_MANUAL --> GAME_END_B : click to detected
    GAME_BATTLE_EJECT --> GAME_END_B : click to detected
    GAME_BATTLE --> GAME_BATTLE_MANUAL : manual takeover
    GAME_BATTLE_EJECT --> GAME_BATTLE_MANUAL : manual takeover
    GAME_BATTLE_MANUAL --> GAME_BATTLE : respawn reset or manual release or manual force battle
    GAME_BATTLE --> GAME_BATTLE_EJECT : eject started
    GAME_BATTLE_EJECT --> GAME_BATTLE : eject complete or manual force battle
    GAME_END_B --> GAME_BATTLE : manual force battle or respawn detected
    GAME_LOBBY --> GAME_BATTLE : manual force battle
    GAME_WAITING --> GAME_BATTLE : manual force battle
    GAME_STARTING_STALLED --> GAME_BATTLE : manual force battle
    GAME_BATTLE --> GAME_LOBBY : manual reset
    GAME_END_B --> GAME_LOBBY : manual reset or continue clicked
    GAME_BATTLE_MANUAL --> GAME_LOBBY : manual reset or continue clicked
    GAME_BATTLE_EJECT --> GAME_LOBBY : manual reset
```
<!-- END GENERATED: make fsm -->

**How a transition happens.**

- The machine is built with the `transitions` library from `FSM_TRANSITIONS`
  ([ADR 025]). Every trigger goes through `GameStateAnalyzer._trigger()`,
  under `_state_lock`.
- A trigger that is not valid from the current state is logged as a warning
  and ignored. The machine is built with `ignore_invalid_triggers=False`, and
  `_trigger` catches the `MachineError`.
- The `on_enter_*` hooks are analyzer methods. They do not call the
  controller. They emit a `GameEvent`, which is delivered after the lock is
  released (CR-019-03) to the subscribers that `main.py` registers.
- Each transition is also put on the `TransitionQueue`, which the main loop
  drains in order every tick (step 5 of the tick).

| GameEvent | Emitted when | Subscribers |
|---|---|---|
| CANCEL_MISSION | entering GAME_LOBBY or GAME_BATTLE_MANUAL | `Controller.cancel_mission` |
| START_GAME_STARTING_LOOP | entering GAME_STARTING | the game-starting loop |
| LOBBY_PLAY_CLICK | the quick-scan reads PLAY or READY | the controller, which clicks it; the jet-name read |
| MANUAL_TAKEOVER | entering GAME_BATTLE_MANUAL | `Controller.release_for_manual_takeover` |
| LOBBY_POPUP_CLICK, LOBBY_POPUP_ABSENT | a popup is seen, or seen to be gone | the popup handler; the unknown-state archive |
| STALL_RECOVERY_ACTION, LOBBY_STALL | a stall screen to act on | the stall handler ([ADR 084]); the unknown-state archive |
| FSM_TRANSITION | every transition | the mission statistics; the replay and capture test lanes |
| RESPAWN_DETECTED | a respawn is detected | the live-capture test lane |

---

## Deciding what to fly

Three authorities decide flight: the mission threads (the pursuit among them),
the behavior tree, and the reflexes that run beside the tree. The Actuator
settles which of them holds a key, and
[Flight-input precedence](#flight-input-precedence-cr-018-12) lists every case.

### Missions

The jet picks the mission ([ADR 171]). At launch `mission_for_jet` matches the
jet's name, read in the lobby ([ADR 167]), against `jet_profile.profiles`. A jet
with no profile flies `mission.default_mission`, which is `acs`. The J-20's
profile names `j20`, but its mission trial sends every J-20 round to acs
(`j20_mission.acs_share: 1.0`). As shipped, every round flies `mission_acs`.

A mission is launched when the match starts (by the game-starting loop, once
the HUD shows), by the Home hotkey, and after a respawn
(`restart_last_mission`). The `o` hotkey starts `mission_acs` at once.

**`mission_acs`** ([ADR 144], [ADR 147], [ADR 160]; the spec is
[docs/missions/acs.md](missions/acs.md)). Once per life:

1. Watch for a target for 2 s before climbing ([ADR 191]).
2. Climb to 3,000 m (`acs_mission.climb_alt_m`), unless the round's start-climb
   trial arm finds the level path clear ([ADR 204]).
3. Set the nose to -10° (`nose_angle_deg`).
4. Hand over to the pursuit, which fires `eject_started`. A target seen during
   the climb hands over early (`yield_to_target`).

The boresight fire loop taps the weapon until the hand-off. acs never presses
the padlock key.

**`mission_j20`** ([ADR 171]; [docs/missions/j20.md](missions/j20.md)). Search
and destroy through the padlock: the padlock loop and the weapon loop run until
the primary rack is empty. Then the pursuit descends to 4,000 m, attacks as
ACS, rearms and climbs back to `resume_alt_m`, and the search resumes.

### Behavior Tree

A py-trees priority selector ([ADR 024]), ticked once per main-loop tick by
`BehaviorTreeHandler`. The first leaf whose condition holds is selected. Leaves
read only the frozen `AnalyzerSnapshot`. The order is the `_PRIORITY_ORDER`
tuple in `behavior_tree.py` ([ADR 139]):

```mermaid
flowchart LR
  n1[Idle] --> n2[RespawnWait]
  n2 --> n3[Eject]
  n3 --> n4[MissileEvade]
  n4 --> n5[TerrainTurn]
  n5 --> n6[BoundaryTurn]
  n6 --> n7[Evade]
  n7 --> n8[Disengage]
  n8 --> n9[Climb]
  n9 --> n10[Engage]
  n10 --> n11[Regroup]
  n11 --> n12[AttackSupport]
```

| Leaf | Selected when | Flies |
|---|---|---|
| Idle | the state is not GAME_BATTLE. In GAME_BATTLE_EJECT the pursuit owns the aircraft, and only Climb's emergency gets past Idle. | nothing |
| RespawnWait | the respawn screen shows | nothing |
| Eject | the missile rack is confirmed empty | `AmmoEventsHandler.fire_eject()`: the pursuit, or `eject_and_dive` with the pursuit off |
| MissileEvade | an incoming warning | `missile_evade_mode` ([ADR 070]): the afterburner, `l` and the barrel roll, until the warning has been clear for `clear_seconds`, at most about 6 s |
| TerrainTurn | the terrain service chose a left or right turn (the map arm, [ADR 174]) | a banked turn through `boundary_turn_mode`, held at least 2 s. Built only in live runs. |
| BoundaryTurn | the aircraft is near the arena's edge ([ADR 107]) | a banked turn away from the edge |
| Evade | a health threshold, which is not set, so it is never selected | nothing |
| Disengage | no enemy on the minimap for 30 s | `disengage_roll_right` |
| Climb | below the altitude floor, in the low-altitude emergency band, a predicted ground impact, or in the sustain band while armed | `climb_mode` ([ADR 073]) |
| Engage | an enemy ring on the minimap | ring-engage rolls (`engage_nav.py`, [ADR 028]) |
| Regroup | friendlies in view and no enemy | rolls toward the friendlies |
| AttackSupport | always: the fallback | a roll toward the arena's centre ([ADR 266]) |

**Climb's numbers.** The hard floor is 4,000 m (`behavior_tree.climb.alt_floor_m`).
acs flies its own 3,000 m floor and no sustain band ([ADR 147]). The sustain
band, while missiles remain, starts below 4,000 m and ends above 5,000 m. The
low-altitude emergency band starts below 500 m and ends above 1,000 m. Four
other sources also start the emergency climb:

- the time to ground ([ADR 086]);
- the lowest point a pull-out would reach (`pullout.py`);
- two terrain warnings that agree (`warning_agreement.py`);
- in the map arm, the terrain service's warning ([ADR 174]).

**Notes.**

- **Selection is not ownership.** Tactics run on their own threads and end on
  their own clocks. `ConditionTactic.terminate` does nothing, so churn in the
  selection cannot cut a manoeuvre short. Tactics that share a key are kept
  apart by entry guards and by the Actuator's leases, not by the tree.
- **`make tree` leaves out TerrainTurn.** It prints the selection-only build,
  which has no actuators. TerrainTurn is built only where it can fly, so that
  it never takes the selection from the leaf below and then flies nothing.
- **The climb emergency is worked out before selection**, every tick,
  whichever leaf wins, and pushed into a running climb hold ([ADR 148],
  [Anomaly 007]).
- **The navigator still rolls during a climb.** Climb owns pitch. While Climb
  is selected, Engage's navigator corrects the heading with roll only
  ([ADR 028], revision 5).
- **The navigator flies only in GAME_BATTLE with a mission running.** Engage,
  Regroup, AttackSupport and the roll during a climb check this before they
  press anything ([SAF-001]).
- **Engage holds its course in the J-20's padlock view** until the padlock
  camera is confirmed off ([ADR 171]).

### Reflexes outside the tree

These run every tick, or on an event, whichever leaf is selected:

| Reflex | Trigger | Keys | Source |
|---|---|---|---|
| Flares | an incoming warning: a burst of 3 presses. A lock warning rolls but drops no flares. The KF-21 drops flares only while its special is greyed out. | space | [ADR 046], [ADR 198], [ADR 201] |
| Flare roll | every alert | holds `;` until 2 s after the last flare or warning, with a 15 s cap | [FR-011], [ADR 164], [ADR 184], [ADR 185] |
| Afterburner evade | an incoming warning | `e`, until the warning has been clear for 4 s | [ADR 128] |
| Cruise afterburner | fuel back up to 90% | `e`, held until fuel is down to 40% | [ADR 134] |
| Stall prevention | two separate speed readings under 300 kph | `e`; lets go of the emergency airbrake | [ADR 141], [ADR 264] |
| Spawn guard | from a death to the mission's hand-off | nose up | [ADR 076] |
| Special weapon, auxiliary feature | the ability's glyph is lit | `q`, `w` | [ADR 173], [ADR 186], [ADR 190] |
| Respawn restart | health returns after a death | restarts the last mission | [ADR 059], [ADR 064] |

### The pursuit (ACS)

`Controller.pursue_and_engage` ([Design 015]) is where most of a round is
flown. It runs on its own thread in GAME_BATTLE_EJECT. It steers every
`steer_interval_s` (0.1 s; about 0.165 s measured). Every `engage_interval_s`
(0.3 s) it also reads the ammunition, fires and renders the HUD.

Each steering cycle picks one thing to fly at, in this order:

1. **Stand aside** for the dive recovery, the missile evade, a known-air escape
   ([ADR 214]) or the climb-out after a rearm. The flare roll is not on this
   list: the chase steers through it ([ADR 193]). Seven seconds from the
   arena's edge the chase also drops what it flies at and banks back toward
   the centre ([ADR 266]).
2. **The J-20's descent** to 4,000 m after its primary rack empties
   ([ADR 171]).
3. **Resupply**, when every rack is empty ([ADR 152]). Fly at the marker, else
   at its pin on the indicator ring, else search. Firing stops and targets are
   ignored, but a crown in view is still flown at.
4. **An objective.** The crown in view beats a target ([ADR 194]). A control
   point, or the resupply marker once 2 missiles are spent, beats a target only
   when it is nearer the screen's centre. The objective already being flown
   keeps the steering.
5. **A target**, aimed by the first of these that shows: an ability's lead
   diamond ([ADR 186]), a rocket's lead diamond ([ADR 180]), the gun's lead
   ring ([Design 021]), the target's own marker.
6. **Search**, with no target. Wait out the resume delay after a lost lock,
   then steer by the off-screen arrows (the icon law), then hold the wings
   level for a while after the last arrow. With nothing left to steer by, fly
   toward the centre of the map, climbing ([ADR 266]); within 3 km of it, climb
   and then fly a blind search roll.

**The target hold** ([ADR 181], share 1.0). With a target in view, the chase
keeps it: no missile evade, crash recovery or terrain turn. Three things break
the hold. One is the arena's edge ([ADR 266]). One is a pull-out that would bottom out under 300 m
(`bypass_holdoff_below_m`, [ADR 192]). The other is the known-air escape
([ADR 214]).

**Crash recovery** ([ADR 148], `pursuit_mode.crash_recovery`). The tree's
climb emergency flies through the pursuit. While it pulls up, the pursuit
writes neither pitch nor roll, and it gets the airframe back at the first
fresh flight path that is level or climbing. `recovery_max_s` caps it.

A recovery waits until the target, the resupply marker or an objective has been
out of view for 1 s (`crash_recovery_clear_view_s`). It starts at once, whatever
is in view, for a pull-out that would bottom out under 300 m ([ADR 192]) or a
known-air escape ([ADR 214]). On a resupply approach, two agreeing warnings
also break off the approach, except in the hold-off arm of [ADR 172].

**Weapons.**

- Gun, `a` (`pursuit_gun`): held while the tracked target's lead ring shows
  ([ADR 182]) or the target is centred, inside the gun's range gate
  ([ADR 177]).
- Active weapon, `f`: tapped on a fixed cadence. A weapon whose class fires
  `hold_on_lead`, such as the rocket pod, is held on its lead diamond instead
  (`pursuit_rockets`, [ADR 180]).
- Switch weapon, `g`: pressed when the selected rack reads empty. It is a
  toggle, so a rack that shows no count once selected presses nothing.
- Abilities, `q`: chosen by glyph, on any jet ([ADR 186], [ADR 190]).

**How it ends.** A respawn, a takeover or a shutdown stops it at once
(`_eject_stop`). So do 15 s without a HUD (`no_hud_stop_s`, [ADR 200]). There
is no time cap (`pursuit_max_duration_s: 0`). It falls through to
`eject_and_dive` only if a cap is set, or if resupply actuation is off and
every rack is empty.

`objective_tally.py` counts the objectives flown through. The session summary
prints the totals, and each round logs a `ROUND OBJECTIVES` line.

### Terrain avoidance

Several sources warn of terrain, at different stages of maturity. A warning
starts the climb emergency or, in the map arm, a TerrainTurn.

| Source | Module | Status | What it does |
|---|---|---|---|
| Time to ground | `telemetry.py`, `behavior_tree.py` | live | altitude over descent rate starts the emergency climb ([ADR 086]) |
| Pull-out | `pullout.py` | live | the lowest point a pull-out started now would reach ([Design 001], part 2) |
| Fast pull-out | `fast_pullout.py` | shadow | the same check on each new picture, read by glyph, with a 0.75 s reaction allowance ([ADR 230]) |
| Warning agreement | `warning_agreement.py` | live | the loom, shape and clear-path warnings agreeing within 1 s, held 3 s |
| Map warning | `terrain_service.py` ([Design 020]) | trial, share 0.5 | a minimap fix on the map's own heights; the projected path's time to impact starts the climb or a TerrainTurn ([ADR 174]) |
| Known-good air | `known_air.py` | trial, share 0.5 | on a warning, fly the way out that stays in air flown safely before ([ADR 214]) |
| Overhangs | `terrain_service.py` | live | the air under an overhang counts as air ([ADR 215]) |
| Steer guard | `terrain_service.py` | shadow | asks the map before the chase dives or turns ([ADR 176]) |
| Golden paths | `golden_path.py`, `golden_follow.py`, `map_steer.py` | shadow; following off | safe resupply routes ([Design 017]; [ADR 205], [ADR 206], [ADR 210]) |
| Loom, shapes, clear path | `terrain_loom.py`, `terrain_shapes.py`, `clear_path.py` | shadow on their own | terrain read from the picture ([Design 001], phase 2) |
| Depth view | `depth_view.py`, `depth_worker.py` | off | a monocular depth model in a process of its own |
| Airspace record | `airspace.py` | built offline after each session | where aircraft have flown and lived ([Design 017]) |

Inside a pursuit, a climb for terrain flies as the pursuit's crash recovery,
with the waits and exceptions described under
[The pursuit (ACS)](#the-pursuit-acs).

### Per-round trials

`round_trial.py` ([Design 022]) draws each trial's arm once per round, and the
round's log line carries the tags. An unproven behavior runs in shadow first,
then as a trial. A trial's share moves to 1 (adopted) or 0 (dropped) once the
round outcomes show a difference. Round outcomes are noisy, so only arms drawn
within the same sessions are compared. Once a share is set to 0 or 1 as the
verdict, the next review cycle removes the trial's draw and the losing arm's
code, in an ADR that supersedes the trial's ([ADR 227]). The in-pursuit missile
evade, closed at 0, went that way.

| Trial | Config key | Shipped share | The treatment arm |
|---|---|---|---|
| The J-20 flies acs | `j20_mission.acs_share` | 1.0 | J-20 rounds fly `mission_acs` |
| Skip the start climb | `acs_mission.start_skip_share` | 0.5 as the fallback; `make trial-shares` sets the next share from every session's results ([ADR 211]) | skip the climb when the level path is clear ([ADR 204]) |
| Map warning | `terrain_service.trial_share` | 0.5, the schema default | the map warning climbs or turns ([ADR 174]) |
| Known-good air | `terrain_service.known_air.share` | 0.5 | the escape ([ADR 214]) |
| Resupply hold-off | `behavior_tree.climb.warning_agreement.resupply_holdoff_share` | 0.5 as the fallback; `make trial-shares` sets the next share from every session's score per round ([ADR 221]) | agreeing warnings do not break off a resupply run ([ADR 172]) |
| Turn brake | `pursuit_mode.turn_brake.share` | 0.5 | the airbrake in a hard turn at gun range, and the burner (`turn_burner`) when the turn is slow |
| Golden follow | `terrain_service.golden_paths.follow.share` | 0.5 | nothing at present: `follow_paths`, `ring_return` and `ring_descent` are all off ([ADR 206], [ADR 210]) |
| Lead-ring steering | `pursuit_mode.gun_lead.steer_share` | 1.0 | steer the crosshair onto the lead ring ([ADR 178], [ADR 182]) |
| Target hold | `pursuit_mode.hold_target.share` | 1.0 | [ADR 181] |
| Closing brake | `pursuit_mode.closing_brake.share` | 1.0 | brake when closing fast on a near target ([ADR 179]) |
| Point run | `pursuit_mode.air_superiority.point_run.share` | 0.5 (since 2026-12-25) | fly low through a control point the team does not hold, and come round again until it is captured ([ADR 263]) |

---

## Acting on the game

### The Controller

`Controller` (`controller.py`) turns decisions into input. It holds the
missions and their loops, the pursuit, every held manoeuvre (the climb, the
evades, the turns, the eject dive), clicks on named crops, the game-starting
loop and takeover handling. It reads perception only through the Perception
port. Its settings come from `controller_config.py`, the one place where a
config block becomes a controller setting.

`input_linux.py` is the Linux back end. It injects keys and clicks with XTest,
and listens to the operator's keys with XRecord ([ADR 053]). On Windows the
`keyboard` library does both ([ADR 002]). `pointer_isolation.py` keeps the
operator's real mouse from moving the nested display's pointer during a click
([ADR 156]).

### The Actuator

`actuator.py` is the only code that calls the keyboard back end's `press` and
`release` (CR-018-09). `tests/test_actuator.py` fails if any other module
does.

- Every press names its owner, so the log can say
  `Actuator: <owner> released <key> while <owner> held it`.
- Six keys are leased: the afterburner `e`, nose up `i`, nose down `k`, the
  bank-and-turn keys `j` and `l`, and the barrel roll `;`. A release lifts a
  leased key only when no other owner still holds it.
- Only the afterburner's leases have yields. `InputLayer.THROTTLE_YIELDS`
  lists, for each owner, the conditions under which it may not hold the key
  ([ADR 151]).
- Every press first passes the press veto ([ADR 224]): in a takeover no key
  but flares goes down, whichever owner asks, and each refusal is logged at
  WARNING as `Actuator: refused <owner> pressing <key>`. A release is never
  vetoed.
- A focus-gated press then passes `_may_inject`, the focus guard
  ([ADR 098]). On the nested display the game always has focus.
- The lease bookkeeping and the backend call are one step under the
  Actuator's lock, so one owner's release cannot lift a key another owner
  pressed in between ([ADR 224]).

### Flight-input precedence (CR-018-12)

Three authorities decide flight input: the behavior tree, the reflexes that run
outside it, and the mission threads' own control loops. This section is the one
place their precedence is written down, per contested key or axis. Each writer
is named by the owner it passes to the Actuator, so the log's
`Actuator: <owner> released <key> while <owner> held it` lines map straight onto
it.

**Rule:** a new writer of flight input outside the tree gets a row here in the
same change. `tests/test_flight_precedence.py` fails when the code presses a key
under an owner this section does not name.

**Everywhere, first.** During a manual takeover ([SAF-001]) the Actuator's
press veto refuses every key but flares, whoever presses ([ADR 224]), and
`release_for_manual_takeover()` stops every writer through the registry
(CR-018-10). `_execute_key_press` and several writers also refuse for
themselves; the veto is the check a new writer cannot forget.

**Tree selection order:** Idle, RespawnWait, Eject, MissileEvade, TerrainTurn,
BoundaryTurn, Evade, Disengage, Climb, Engage, Regroup, AttackSupport. An
earlier leaf wins the selection. The entry guards below also stop a tactic that
is started directly rather than selected.

**Throttle, `AFTERBURNER_KEY` (`e`).** A release lifts the key only when no
remaining holder may hold it. "Yields to" is `InputLayer.THROTTLE_YIELDS`,
which the leases and `_may_hold_key` both read. Cruise and stall prevention
press again every tick, which only renews their lease.

| Owner | Kind | Yields to | Holds over | How it wins | Source |
|---|---|---|---|---|---|
| `stall_prevention` | per-tick reflex | manual takeover, which the reflex checks itself | everything, the emergency airbrake included | presses every tick | [ADR 141] |
| `cruise` | per-tick reflex | manual takeover; the emergency climb's airbrake; the approach brake; a climb's burner cut above the jet's speed cap ([ADR 171]). Each is a pause, not an end: it presses again on the first tick after. | climb, missile evade, eject | presses every tick | [ADR 134] D9, [ADR 159], Code Review 019 cycle 9 |
| `evade` (the afterburner evade) | per-tick reflex | manual takeover, the emergency climb's airbrake | climb | presses every 1 s | [ADR 128] D7 and D8, [ADR 159] |
| `climb` | tactic hold | stops on its stop event. An emergency in a steep dive swaps the burner for the airbrake. Above the jet's speed cap it cuts the burner ([ADR 171]). | nothing | presses at start, emergency or not. A hard emergency first ends a flying missile evade and waits for its release. | [ADR 073], [ADR 159], [ADR 163] D5 |
| `missile_evade` | tactic hold, started by the tree. One still flying when a pursuit begins flies on, the pursuit yielding to it; none starts inside a pursuit ([ADR 227]). Does not start while a hard-emergency climb flies. | eject ([ADR 070] d11), a hard-emergency climb ([ADR 163] D5) | nothing | presses at start | [ADR 070], [ADR 163] |
| `eject_and_dive` | eject sequence | nothing | nothing; its descent control cuts the burner | presses at the start of each phase | [ADR 056], [ADR 134] D9 |
| `rearm_climb` | pursuit hold for `pursuit_mode.resupply_priority.rearm_climb_s` after a rearm | manual takeover, the emergency climb's airbrake. In a steep or fast dive it takes the airbrake instead ([ADR 175]). | nothing; it adds its lease to whoever else holds | presses at the first count that shows the rearm, and again every steering tick | operator 2026-10-13, [ADR 175] |
| `turn_burner` | pursuit hold in a turn-brake round, while the aim point (the lead ring or the marker) is `on_err` or more off the crosshair, with the target under `max_km` and a fresh speed under `burner_below_kph` | manual takeover, the emergency climb's airbrake, the approach brake (any airbrake the pursuit holds) | nothing; it adds its lease to whoever else holds | presses every steering tick, and gives the lease back on the first tick the turn no longer wants it | operator 2026-11-21, [Design 021] |

**Airbrake, `AIRBRAKE_KEY` (`d`).** Not leased: each owner presses and releases
its own hold.

| Owner | Kind | Yields to | Holds over | Source |
|---|---|---|---|---|
| `stall_prevention` | per-tick reflex | manual takeover | the emergency airbrake: it releases it | [ADR 141] |
| `climb_emergency` | climb hold, emergency only. Held only while the flight path is steeper than `climb.emergency_airbrake_below_deg` (-40), or, in any dive, from `climb.emergency_airbrake_above_kph` (900) until the speed is down to `emergency_airbrake_release_kph` (750). Otherwise the nose-up carries the afterburner. A missing angle keeps the current state, and a hold that starts with none does not brake. | stall prevention | cruise and the afterburner evade, which yield to it | [ADR 137], [ADR 159] |
| `rearm_climb` | the climb-out after a rearm, by the emergency climb's steep-or-fast rule | manual takeover, the emergency climb | the burner, which it lets go first | [ADR 175] |
| `approach_brake` | the pursuit's one airbrake hold. It brakes in four cases. (1) On the approach to a resupply marker, control point or crown (`approach_brake.resupply`, `control_point`, `crown`), when a fresh speed reading is above `approach_brake.cap_kph`: a dose of (reading - `target_kph`) / `decel_kph_s` seconds, at most `max_dose_s`. (2) With nothing steering, in a dive of `dive_path_deg` (-10) or steeper under `dive_below_m` (3,000 m). (3) Closing fast on a near target: the closing brake ([ADR 179]). (4) In a hard turn at gun range, in a turn-brake round. | manual takeover; any climb (the emergency climb takes the key and releases it); an eject; a missile evade or the afterburner evade; the rearm climb-out; the goal losing the steering | cruise, which pauses for it | Code Review 019 cycles 9 and 27, [ADR 179] |

**Pitch, `NOSE_UP_KEY` (`i`) and `NOSE_DOWN_KEY` (`k`).** Leased, with no
yields. Owners give the axis up by releasing.

| Owner | Kind | Yields to | Source |
|---|---|---|---|
| `eject_and_dive` | eject sequence | nothing; every tactic below refuses to start during an eject | [ADR 056], [ADR 070] d11 |
| `missile_evade` | tactic hold (the `pitch_down` variant, which is off) | eject, a hard-emergency climb | [ADR 070] d13, [ADR 163] D5 |
| `boundary` | tactic hold: BoundaryTurn, and TerrainTurn, which flies through the same `boundary_turn_mode` | eject, missile evade, the turn guard ([ADR 132]). A turn the position asks for presses no pitch key and ignores the guard ([ADR 266]). | [ADR 107], [ADR 174], [ADR 266] |
| `climb` | tactic hold | eject. A missile evade, unless the climb is a hard emergency, which ends the evade first. A running pursuit, except that a hard emergency flies through it while the pursuit yields (`pursuit_mode.crash_recovery`), until a fresh flight path is level or climbing, capped by `recovery_max_s`. With a target in view the recovery waits, as [The pursuit (ACS)](#the-pursuit-acs) describes. | [ADR 073], [ADR 148], [ADR 163] D5, [ADR 181], [ADR 192] |
| `spawn_guard` | tactic hold from a death to the mission's hand-off | a running climb hold, which owns the pitch keys | [ADR 076] |
| `tracking_pitch` | the pursuit's pitch hold, which also holds the nose up through the climb-out after a rearm | stopped with the mission on a cancel. Released while the dive recovery, the missile evade or a known-air escape flies. Not for the flare roll: the chase steers through it ([ADR 193]). | [Design 005], [ADR 148], [ADR 163], [ADR 214] |
| mission steps (the `nose_up` and `nose_down` verbs) | mission scripts | refused in manual; a mission cancel | [ADR 144] |

**Bank-and-turn, `ROLL_LEFT_KEY` (`j`) and `ROLL_RIGHT_KEY` (`l`).** Leased,
with no yields ([ADR 163]).

| Owner | Kind | Yields to | Source |
|---|---|---|---|
| `missile_evade` | tactic hold on `l`, started by the tree; the pursuit yields to one still flying | eject, a hard-emergency climb | [ADR 070], [ADR 163], [ADR 227] |
| `boundary` | tactic hold: BoundaryTurn and TerrainTurn | eject, missile evade, the turn guard, except for a turn the position asks for ([ADR 266]) | [ADR 107], [ADR 132], [ADR 174], [ADR 266] |
| `disengage_roll` | tactic hold | takeover and shutdown only (not a mission cancel), the turn guard | [SAF-001], [ADR 135] |
| `tracking_roll` | the pursuit's roll hold, its turn back from the arena's edge included ([ADR 266]) | stopped with the mission on a cancel. Released while the dive recovery, the missile evade or a known-air escape flies. Not for the flare roll ([ADR 193]). | [Design 005], [ADR 148], [ADR 163], [ADR 214] |
| the roll verbs (`roll_left`, `roll_right`) | mission scripts, and the Engage and Regroup navigator's timed rolls | refused in manual; the turn guard; a mission cancel | [ADR 028], [ADR 132] |

**Barrel roll, `BARREL_ROLL_KEY` (`;`).** Leased since [ADR 185], because the
flare roll and the missile evade both hold it. `YAW_LEFT` is ADR 070's name for
the same key.

| Owner | Kind | Yields to | Source |
|---|---|---|---|
| `flare_roll` | from every alert edge until `missile_evade.flare_roll_after_s` (2 s) after the last flare or warning, extended by each one, capped by `flare_roll_max_s` (15 s). Flies in GAME_BATTLE and GAME_BATTLE_EJECT, whether or not the missile evade flies. | manual takeover, an eject, a hard-emergency climb, shutdown | [FR-011], [ADR 164], [ADR 184], [ADR 185] |
| `missile_evade` | tactic hold, together with `e` and `l` | eject, a hard-emergency climb | [ADR 070] |

**Machine gun, `FIRE_MACHINE_GUN` (`a`).** `pursuit_gun` only. The pursuit holds
it while the tracked target is centred (`pursuit_mode.gun_on_centre`) or while a
lead ring of that target shows, wherever it is ([ADR 182]), inside the gun's
range gate ([ADR 177]). It is not flight input, but it is held with the tracking
holds and goes up with them on a cancel, a takeover and loop exit.

**Active weapon, `FIRE_ACTIVE_WEAPON` (`f`).** `pursuit_rockets` holds it while
the selected weapon's class fires `hold_on_lead` (the rocket pod;
`weapon.classes`, [ADR 180]) and the weapon's lead diamond is on the crosshair.
While such a weapon is selected, `fire_active_weapon`, the tap the fire loops
call, presses nothing. Like the gun, it goes up with the tracking holds.

These tables record the code. The throttle's rows are the Actuator's priority
data ([ADR 151]). The pitch, bank-and-turn and barrel-roll keys are leased with
no yields, and their owners give the axis up by releasing. The airbrake is not
leased.

### Manual takeover

The operator can take the aircraft at any moment ([SAF-001]).

- **Enter** at the game window toggles a takeover in a battle state. It holds
  until the round ends or Enter is pressed again ([SAF-001.4]).
- **In any other state, Enter** hands the operator the game (`LobbyManual`):
  wingman clicks and presses nothing until Enter is pressed again, and a battle
  that begins meanwhile is the operator's round ([SAF-001.5]). Keys pressed at the
  game's window are then typing, not hotkeys, except Enter, the arrow keys and
  anything with Ctrl+Alt (`input_linux.should_deliver_hotkey`). An Enter that
  follows typed text sends a chat message and leaves the hold on.
- **The arrow keys**, and the flight keys `i`, `j`, `k` and `l` when wingman did
  not inject them, also take over. From the operator's own display these need
  Ctrl+Alt. Such a takeover ends at the next respawn, unless
  `mission.manual_takeover.persist_through_respawn` is set.
- **Home** or **`n`** hands the aircraft back at once.

What happens on a takeover:

1. The `manual_takeover` trigger moves the FSM to GAME_BATTLE_MANUAL. A sound
   cue marks it (`cue.py`).
2. Entering the state emits MANUAL_TAKEOVER and CANCEL_MISSION.
   `release_for_manual_takeover()` stops every writer through the registry,
   cancels the mission, and releases every injectable key. The FSM change alone
   would not lift keys that are already down, because X holds key state, not
   this process.
3. From then on the Actuator refuses every key but flares ([ADR 224]), so a
   writer that starts during the takeover presses nothing even if it forgets
   its own check. `_execute_key_press`, cruise, stall prevention and the
   afterburner evade also check for themselves (CR-018-07).
4. Perception keeps running: health, ammunition and incoming warnings are
   still read.

**Why Enter.** Wingman injects `i`, `j`, `k` and `l` itself, so on the nested
display its own presses and the operator's look the same. Telling them apart by
echo timing failed when it was measured: echoes arrived 1.67 to 9.74 s after
release against a 1.0 s window, which made four false takeovers in 23 minutes.
Enter and the arrow keys are never injected, so there is nothing to tell apart
([ADR 099] D4b). `_programmatic_key_counts` still discounts wingman's own
presses of the flight keys.

**The listener must be able to hear** ([SAF-001.3]). Each minute, if wingman
injected at least five keys (`_DEAF_MIN_INJECTED`) and the listener heard none
of them, it logs `the listener is deaf; restarting it` and restarts the
recording ([Design 009]). CR-019-16 fixed a restart that could block. Why a
listener goes deaf is still unknown.

### Hotkeys

`hotkeys.py` registers the operator's global hotkeys once, through
`Controller.register_hotkeys()` (CR-018-13). At the game window they are
plain keys. From the operator's own display they need Ctrl+Alt, so that typing
in an editor does not fire them ([ADR 099]).

| Key | Action |
|---|---|
| Home | Start the configured mission. In a takeover, hand the aircraft back. It was `u` until [ADR 212]. |
| `o` | Start `mission_acs` now. |
| End | Cancel the mission and the automatic restart. |
| `n` | Read the screen and click PLAY or READY. Refused in battle unless pressed twice. In a takeover, hand the aircraft back. |
| `z` | Finish the round, then exit and close the game ([ADR 094]). Press again to cancel. |
| Backspace | Stop wingman and leave the game running. A second press closes everything. |
| `x` | Toggle the weapon loop. |
| `v` | Save a screenshot. |
| `b` | Simulate a respawn, for testing. |
| `p` | The operator's own padlock press pauses the padlock loop for 10 s. |

### Shutdown

Every way out (the end of the loop, a guard, a crash, Ctrl-C, SIGTERM, SIGHUP)
names a reason and runs the same `finally` path in `main()`:

1. A shutdown watchdog is armed, so a hung exit still ends and leaves evidence
   ([ADR 121], [SAF-015]). A forced exit tries the key release for one second
   first ([ADR 261]).
2. `session_end.decide` turns the reason into what this end closes and whether
   `make r` relaunches ([ADR 260]).
3. `shutdown.run_steps` puts every part away in named steps ([ADR 261]). A step
   that fails is logged, and the rest still run. In order:
   - The threads that press keys by themselves stop: the flare trigger, the
     lobby's ESC loop, and the guards that send keys to the game's display.
   - `Controller.cleanup()` stops and joins the flight writers, then refuses every
     further press and releases every injectable key through the Actuator. A key
     left down in the X server would auto-repeat into the game forever
     ([SAF-007]). After a first Backspace, the Backspace hook stays, so that a
     second press can still close everything.
   - The readers and the recordings stop, and the summary lines are logged.
   - `analyzer.cleanup()` joins the OCR pool and writes the performance run file.
   - The mission statistics are finalised, the rest stops, and every key is
     released once more.
4. `session_end.carry_out` closes MetalStorm and the nested display when the
   ending says so ([ADR 094], [ADR 105], [FR-010]), once the session's records are
   on disk.

---

## A round, from lobby to lobby

```mermaid
flowchart TD
  lobby[Lobby] -->|PLAY clicked| waiting[Waiting]
  waiting -->|PLAY click missed| waiting
  waiting -->|CANCEL seen| starting[Starting]
  starting -->|HUD seen| battle[Battle]
  battle -->|rack empty or mission hand-off| pursuit[Pursuit]
  pursuit -->|respawn| battle
  battle -->|CLICK TO CONTINUE| endscreens[End screens]
  pursuit -->|CLICK TO CONTINUE| endscreens
  endscreens -->|lobby button seen| lobby
```

1. **Lobby.** The quick-scan reads PLAY or READY and emits LOBBY_PLAY_CLICK. The
   controller clicks it, and the jet's name is read for the choice of mission.
   - Popups are dismissed as they appear.
   - An ESC press every 45 s clears stray menus, unless the operator holds the
     lobby.
   - Invitations are accepted when `accept_invite` is on ([ADR 196]).
   - The squadron leaderboard is read when it is due ([ADR 166]).
2. **Waiting.** CANCEL on screen means matchmaking is running and moves the
   state to GAME_STARTING. Without it, PLAY is clicked again. After 180 s
   wingman goes back to the lobby.
3. **Starting.** The game-starting loop probes the HUD every 0.4 s and presses
   nothing ([ADR 189]). When health, speed and altitude read, it launches the
   jet's mission and fires `good_luck_detected`. PLAY seen again means the
   match never started ([ADR 102]). After 150 s without a HUD, the start
   stalls.
4. **Battle.** The mission flies; most of the round is the pursuit. Each death
   shows the respawn screen, and health returning restarts the mission
   ([ADR 059], [ADR 064]). A battle with no HUD for a minute goes back to
   GAME_UNKNOWN ([ADR 195]).
5. **End screens.** CLICK TO CONTINUE cancels the mission and starts the
   click-through. It clicks what it sees, one page at a time ([ADR 213]),
   reads the score, kills, deaths and assists from the PERFORMANCE panel, and
   stays in GAME_END_B until a lit lobby button shows ([ADR 208], [ADR 209]).
   After 30 s the main loop forces the lobby.

**Recovery guards.**

| Guard | Trips when | Does | Source |
|---|---|---|---|
| Startup stall | no battle within 600 s of the start | ends the session, and it relaunches | the main loop, [ADR 260] |
| Unknown-state archive | GAME_UNKNOWN persists | saves the screen for later analysis | [ADR 074] |
| Close button | an unknown popup holds GAME_UNKNOWN | clicks its white close cross | [ADR 146] |
| Stall recovery | a known stall screen persists, such as a squad that never starts or the parts dialog | its own action, such as leaving the squad or confirming the parts | [ADR 084] |
| Lobby blackout | the lobby goes black | holds ESC back, then presses it past a ceiling | [ADR 087], [ADR 093] |
| Liveness | no state change and no OCR progress | ends the session at a safe point, and it relaunches | [ADR 093], [ADR 260] |
| Memory | memory over 6,000 MB (soft) or 10,000 MB (hard) | ends the session, at a safe point for the soft limit, and it relaunches | [ADR 090], [ADR 260] |
| Team wait | a team's seat alone in its lobby for 15 minutes | logs an ERROR, sounds the cue and notes it in the run file; the seat goes on waiting | [ADR 262] |
| Window size | the nested window shrinks | restores the configured size | [ADR 162] |
| Stuck modifier | Alt or another modifier stays down | releases it after 1.5 s | [ADR 157] |

**How a session ends.**

- `z`: finish the round, exit at the lobby and close the game ([ADR 094]).
- The session cycle: after 30 rounds wingman stops at the lobby, closes the
  game, waits 120 s and exits with code 75. `make r` then relaunches the game
  and wingman ([ADR 202]).
- The liveness guard, the memory guard, the startup stall or a crash: wingman
  closes the game and exits with code 75 as the cycle does, at most three times in
  two hours. While the operator has the game, or once that limit is reached, it
  leaves the game open and stops ([ADR 260]).
- An update dialog ([ADR 093]), or the game exiting on its own ([ADR 105]).
- Backspace, Ctrl-C or SIGTERM.

The log's `SESSION END:` line and the run file's `end` block name the reason.

After each session, `make r` runs `scripts/round-scores.py after-session` (the
score records, [Design 018]). When the session ends in a relaunch (exit 75), wingman
has already run it, before the wait, and `make r` skips it. `make r` then runs
`make airspace-build` detached, which first runs `make trial-shares` ([ADR 211],
[ADR 221]) and then rebuilds the airspace record and the golden paths ([Design 017]).

---

## Threads

| Thread | Started by | Runs while | Stops on |
|---|---|---|---|
| Main loop | `main()` | the session | exit |
| Background OCR, with a 13-worker pool | the analyzer | battle states and GAME_END_B | `cleanup()` |
| Click-to | the analyzer | after classification | `cleanup()` |
| Lobby quick-scan | the analyzer | the session, acting by state | `cleanup()` |
| Game-starting loop | START_GAME_STARTING_LOOP | GAME_STARTING | leaving the state |
| Mission runner | `mission_acs`, `mission_j20` | a mission | `_mission_cancel` |
| Padlock loop and weapon loop | `mission_j20` | search and destroy | the mission's end |
| Boresight fire loop | `mission_acs` | until the hand-off | the mission's end |
| Pursuit | `fire_eject()`, or the acs hand-off | GAME_BATTLE_EJECT | respawn, takeover, shutdown (`_eject_stop`) |
| Eject dive | `fire_eject()` with the pursuit off | the dive | respawn, its own caps |
| Tactic holds: climb, missile evade, boundary and terrain turns, disengage roll, spawn guard | the tree or the pursuit | the manoeuvre | their own clear timers and caps |
| Hold tactics: afterburner evade, flare roll, special hold | the reflexes | the hold | `HoldTactic` stop (CR-018-10) |
| Flare trigger ([ADR 254]) | `main()` | the session; it drops flares only on a new detection | shutdown (`flare_trigger.stop()`) |
| Flare burst | the flare trigger, or the main loop's pickup | 3 presses | done |
| Click-through | CLICK TO CONTINUE | the end screens | the lobby |
| Lobby ESC loop | lobby entry | GAME_LOBBY | leaving the lobby |
| Key listeners (`XKeyListener`) | `input_linux.py` | the session, one per observed display | shutdown |
| Shared grabber ([ADR 226]) | `Capture`, with `nested.shared_grab` | the session | `Capture.cleanup()` |
| Fast pull-out ([ADR 230]) | `main()`, with `behavior_tree.climb.pullout.fast_shadow` | the session; it judges only in battle states | shutdown |
| Guards: stuck modifier, nested size, present copy | `main()` | the session | shutdown |
| Perception helpers: target range, clear path, kill card, depth view, the HUD writer | `main()` | the session | shutdown |
| Recorders and short jobs: the session video, the round's performance read, the jet-name read, the squadron ranking, sound cues | `main()` | as needed | done, or shutdown |

The rules, from [CLAUDE.md](../CLAUDE.md) and [ADR 022]:

- A long-running thread stops on a `threading.Event` and ticks with
  `event.wait(timeout=...)`, never `while True: sleep()`. `cleanup()` sets the
  stop events before it shuts the pool down.
- A lock a background thread can hold is taken on main-loop paths with
  `acquire(timeout=...)`, and the tick skips its work on a timeout.
- A `finally` releases a lock only after checking `locked()`.
- Only the main thread calls `Capture.get_frame()`. Other threads use
  `grab_from_thread()`.

---

## Display Topology

Wingman is positional by nature: it injects at the X server's **focus** and
captures the **screen**. Both follow whatever the operator is looking at, so on
a shared display it would type into their editor the moment they switched
windows.

The nested display lane ([ADR 099], [Design 009]) removes the shared channel
rather than policing it. The game runs on its own rootful Xwayland (`:3`), where
it is the only client and therefore always has focus, and whose root window is a
real framebuffer that `XGetImage` can read.

```mermaid
flowchart TB
  subgraph op [Operator display]
    ed[Editor and terminal]
    kb[Physical keyboard]
  end
  subgraph nest [Nested display]
    wd[Wine desktop at origin]
    fb[Root framebuffer]
  end
  wg[Wingman process]
  wd --> fb
  wg -->|XTest keys and clicks| fb
  fb -->|mss XGetImage| wg
  kb -->|XRecord hotkeys| wg
  wg -.->|cannot reach| ed
```

**`DISPLAY` has four consumers, and they do not all want the same value.** This
is the most important fact about this subsystem. Three of the four were wrong at
some point during implementation, each failing in a different way:

| Consumer | Code | Display | A wrong value looks like |
|---|---|---|---|
| Capture | `capture.py` `_MssBackend` | nested | OCR reads the operator's desktop |
| Key and mouse injection | `input_linux.py` `_inject_display_name` | nested | keystrokes land in the editor |
| Hotkey observation (XRecord) | `input_linux.py` `_observe_display_names` | **the operator's AND the nested** | Backspace and the takeover keys are dead |
| Focus guard | `focus_guard.py` `config_for_display` | nested | every key and click is suppressed |

Capture takes an explicit display (`mss(display=...)`). Injection reads a
module-level override set by `set_injection_display()`. The focus guard is
handed the injection display through `config_for_display()`.

Observation is the awkward one, because it is **not a single display**. `:0` is
a rootless Xwayland, which receives key events only while an X11 client holds
focus, and the nested lane removed the only X client that ever had focus.
Pinning the listener to the operator's display therefore killed every hotkey as
thoroughly as moving it to the nested one. One listener thread runs per display
in `_observe_display_names()`, so keys are caught whether the operator is
looking at an X11 window or at the nested game. Native-Wayland windows, such as
VS Code, are invisible to every X11 listener.

Observing the nested display means wingman also sees its own injected keys.
`_programmatic_key_counts` discounts them per key; `is_injected` alone is
unreliable and was never the guard. Manual takeover is a safety property, not a
convenience.

The nested display is itself a window, and the desktop that hosts it has to draw
it: on a desktop with no monitor the game runs at one frame a second. Wingman
refuses such a desktop. A machine that nobody logs in to sets
`nested.headless_desktop`, and the window opens on a headless GNOME Shell with a
virtual monitor that wingman starts itself ([ADR 272]). There is no operator
display then, so only the nested one is observed.

The lane is switched by `nested.enabled` in `config.yaml`, not by a separate run
target, so the Makefile and wingman cannot disagree about which lane is active.
With the game alone on its own display, the focus guard ([ADR 098]) always
passes there. It remains the protection for the on-screen lane.

**Living beside the operator.**

- Hotkeys pressed on the operator's display need Ctrl+Alt ([ADR 099]).
- Xwayland delivers XTest clicks on `:3` only while the host pointer is over the
  window. `pointer_isolation.py` detaches the host pointer devices for the
  length of a click when the pointer is over no window, so clicks land wherever
  the operator's mouse is. It never disables them, because that crashes Xwayland
  ([ADR 156]).
- `StuckModifierGuard` releases a modifier left down on the nested display, such
  as Alt after Alt+Tab ([ADR 157]).
- `NestedSizeGuard` puts the nested window back to its configured size
  ([ADR 162]).
- `PresentCopyGuard` would keep the game drawing at full rate while its window
  is hidden. It is off (`block_page_flips: false`).
- The replay and live-screen gates run on a private Xvfb, because GNOME 50 asks
  for permission for every XTest client on the session display ([ADR 153]).

---

## Configuration

`wingman/config.yaml` holds every tunable value, in 58 top-level sections.

- **Validated at startup.** `config_schema.py` declares every key with its type,
  range and default. An unknown key, a wrong type or a missing required key
  stops the start. A new key declares its default once
  (`Leaf(..., default=...)`), and code reads it with
  `schema_default("section.key")` (CR-018-16).
- **Per-machine overlay.** A live run merges the untracked
  `wingman/config.local.yaml` over it (`config_local.py`), and the same schema
  validates the result. Tests and replays read only the shipped file, so
  operator state never goes in `config.yaml`.
- **Key bindings** live in `keybindings.py`, not the config. They must match the
  game's own bindings ([ADR 052]).
- **Crops** are calibrated with `make calibrate`, against the gate corpus
  ([ADR 072]).

| Group | Sections |
|---|---|
| Run and display | `nested`, `region`, `monitor`, `game_window_offset`, `loop_interval_sec`, `focus_guard`, `debug`, `sound` |
| Screen reading | `crops`, `enemy_hsv`, `respawn_detection`, `health`, `fuel`, `incoming_detection`, `special_weapon`, `weapon`, `jet_name`, `padlock_indicator`, `padlock_center_indicator`, `tracking_hsv`, `return_to_battle`, `kill_card`, `round_performance` |
| Missions | `jet_profile`, `mission`, `acs_mission`, `j20_mission` |
| Flight | `behavior_tree`, `minimap`, `telemetry`, `tracking`, `pursuit_mode`, `approach_brake` |
| Terrain | `terrain_avoidance`, `terrain_service`, `clear_path`, `depth_view`, `full_map` |
| Session and recovery | `session_cycle`, `finish_round_then_exit`, `accept_invite`, `unattended_mode`, `liveness_guard`, `stall_recovery`, `unknown_anomaly`, `game_unknown_close`, `lobby_blackout`, `eject_stuck_detector`, `memory_guard`, `leak_gate` |
| Records | `hud`, `session_recording`, `capture_budget`, `performance`, `resource_monitor`, `heap_census`, `squadron_ranking`, `score_dashboard` |

**Names that mislead.**

- `j20_mission` also tunes the Engage tactic that every mission uses, not only
  the J-20's.
- `respawn_detection.use_gpu` switches every EasyOCR reader, not only the
  respawn reader.
- The missile evade's settings, the flare roll's included, live under
  `behavior_tree.missile_evade`.
- `unattended_mode` is set but nothing reads it. The lobby always clicks PLAY or
  READY unless the operator holds the lobby or a guard stops it.
- `terrain_service.golden_paths.follow.share` draws an arm whose behaviors are
  all switched off.

---

## Records and measurement

| Record | Written by | Used for |
|---|---|---|
| `wingman.log` | every module | the operator's review, `/check`, the analysis scripts |
| Session summary and per-round lines | `mission_stats.py` ([ADR 055]) | outcomes per round and per session; trial analysis |
| Round score, kills, deaths and assists | `round_performance.py` | score per round, in Grafana ([Design 018]) |
| OCR timing and reaction latency | `performance.py` ([ADR 031], [ADR 034]) | `docs/performance/current/run_*.json`, the regression check, and the release charts, which only VEDA builds ([ADR 100]) |
| Resource samples | `resource_monitor.py`, `heap_census.py` | the `RESOURCE` lines, the memory guard, leak analysis |
| HUD snapshot | `hud.py` | an annotated picture of what wingman sees |
| Session video and tree trace | `session_recording.py` ([Design 012]) | review; opt in with `--record-session` |
| Airspace record and golden paths | `airspace.py` and the `scripts/airspace-*.py` builders | the terrain service and the golden paths ([Design 017]) |
| Evidence screenshots | the anomaly helpers, under `capture_budget` | the screens later fixes are built from |

---

## Testing without the game

| Layer | Command | What it proves |
|---|---|---|
| Unit and integration tests | `make test`, or `make docker-test` with no X display | the logic, with fakes for perception (`tests/perception_fake.py`) and for the keyboard |
| Replay gate | `make rr-path1-gate` | the real main loop, fed recorded screenshots, walks the FSM through a round ([ADR 044]) |
| Live-screen gate | `make rr-live-path1-gate` | the real capture path sees timed screenshots in time ([ADR 045]) |
| Real OCR | `make ocr` | EasyOCR reads the archived game screenshots ([ADR 037]) |
| Release gates | `make tp`, `make tp-full` | `tp`: lint, the tests, the requirements gate ([ADR 066]), both runtime gates, the leak check and a performance preview. `tp-full` adds the real-OCR lane. Both run only on VEDA. |

The gates run on a private Xvfb ([ADR 153]). In the replay lanes
`ScreenshotReplayCapture` stands in for `Capture`, and `ReplayAssertionEngine`
checks the FSM's states and timing (`replay.py`; the paths are in
`tests/replay_paths/`).

Two tests check this document: `tests/test_fsm_table.py` (the generated FSM
block) and `tests/test_flight_precedence.py` (every press owner is named in
[Flight-input precedence](#flight-input-precedence-cr-018-12)).

`tests/test_size_ratchet.py` holds the largest functions, classes and files to
their sizes in code lines, and the most complex functions to their complexity
(`tests/size_ratchet.json`). No other unit may reach 80, 320 or 2,000 code lines,
or complexity 25 ([ADR 229], [ADR 251]). `tests/test_controller_port.py` holds
the reads and writes of the Controller's private members outside its class to
`tests/controller_port.json`, and `tests/test_perception_port.py` follows the
analyzer through a Controller in every module. `make size-ratchet` lowers both
baselines after code shrinks, and the tests fail until it has.
`scripts/pursuit-goal-replay.py` replays a session's `PURSUITGOAL:` lines through
the pursuit's goal function ([ADR 228]).

---

## Module map

Every module in `wingman/`, by layer. A module is live unless its row says
otherwise.

**Entry and orchestration**

| Module | What it is |
|---|---|
| `main.py` | `main()`: startup, the main loop and shutdown; `WINGMAN_VERSION` |
| `tick_handlers.py` | the handlers the loop calls: respawn, ammunition events, the waiting fallback, the behavior tree, boundary perception, the HUD ([ADR 060]) |
| `state.py` | the FSM's vocabulary: `GameState`, `GameEvent`, `BATTLE_STATES` and the transition table. Standard library only. |
| `transition_queue.py` | every FSM transition, in order, for the main loop |
| `fsm_diagram.py` | renders the transition table as Mermaid (`make fsm`) |
| `round_trial.py` | the per-round trial draw ([Design 022]) |
| `session_cycle.py` | ends a session after 30 rounds ([ADR 202]) |
| `session_end.py` | why a session ends, what that closes, and whether it relaunches ([ADR 260]) |
| `shutdown.py` | the shutdown's guarded steps, and the watchdogs that bound it ([ADR 261], [ADR 121]) |
| `team_wait.py` | the alarm of a team's seat that waits alone ([ADR 262]) |
| `liveness_guard.py` | ends a session that has stopped making progress ([ADR 093]) |
| `eject_stuck_detector.py` | diagnostic: ends a recorded session stuck in GAME_BATTLE_EJECT ([Anomaly 003]) |
| `game_shutdown.py` | closes MetalStorm and the nested display ([ADR 094], [ADR 105]) |
| `wine_prefix.py` | whether a Wine prefix has a live wineserver |
| `host_mode.py` | which foundry host mode wingman runs under |
| `suppressed.py` | failures a guarded handler swallows, made visible at INFO (CR-018-17) |

**Configuration**

| Module | What it is |
|---|---|
| `config_schema.py` | the schema and the startup validation |
| `config_local.py` | the `config.local.yaml` overlay (CR-018-16) |
| `controller_config.py` | typed `Controller` settings, built from the config |
| `keybindings.py` | the game's key bindings and the emote list |
| `crop_region.py` | `CropCoords` and its helpers; no internal imports |

**Sense**

| Module | What it is |
|---|---|
| `capture.py` | `Capture`: `mss`, or PipeWire on the on-screen Wayland lane |
| `portal.py` | the desktop portal's screencast session ([ADR 050]) |
| `analyzer.py` | `GameStateAnalyzer`: the FSM, the OCR readers, respawn detection, health and ammunition |
| `perception.py` | the Perception port (CR-018-15) |
| `telemetry.py` | altitude, speed and flight-path angle from the HUD ([ADR 038]) |
| `hud_digits.py` | the HUD's speed and altitude read by glyph templates, and the shadow's tally ([ADR 225]) |
| `hud_digit_glyphs.py` | the digit templates, generated by `make hud-digits`; not edited by hand |
| `tracker.py` | the ACS target tracker ([Design 005]) |
| `icon_steering.py` | the off-screen enemy arrows, for the search ([Design 015]) |
| `engage_nav.py` | minimap ring binning and engage navigation ([ADR 028]) |
| `resupply.py`, `priority_target.py`, `air_superiority.py` | the resupply marker, the crown and the control points |
| `lead_ring.py`, `rocket_lead.py`, `aimed_ability.py`, `target_range.py` | aiming: the gun's lead ring, the hold-to-fire and ability diamonds, the target's range |
| `target_projection.py`, `gun_damage.py` | where the target is going, and the gun's hits (both shadow) |
| `weapon_name.py`, `special_weapon.py`, `gun_heat.py` | the selected weapon, the special weapon's glyph, the gun's heat |
| `jet_name.py` | the jet's name in the lobby ([ADR 167]) |
| `compass.py` | the heading, from the minimap's rim (logged) |
| `full_map.py` | the position, from the full map (dormant) |
| `round_performance.py`, `kill_card.py`, `game_stats.py`, `squadron_ranking.py` | the round's score, what ended each life, the game's own figures, the squadron's place |
| `panel_read_watch.py` | warns when weapon-panel reads produce nothing for a stretch of battle |
| `close_button.py` | finds and clicks the white close cross ([ADR 146]) |

**Terrain**

| Module | What it is |
|---|---|
| `terrain_service.py` | the map fix and the path-against-terrain check ([Design 020]); in trial |
| `known_air.py` | the escape into known-good air ([ADR 214]); in trial |
| `pullout.py` | the lowest point a pull-out would reach |
| `fast_pullout.py` | the same check on every new picture, in shadow ([ADR 230]) |
| `warning_agreement.py` | two agreeing warnings start the climb |
| `agreement_trial.py` | the resupply hold-off trial ([ADR 172]) |
| `terrain_loom.py`, `terrain_shapes.py`, `clear_path.py` | terrain read from the picture (shadow) |
| `depth_view.py`, `depth_worker.py` | monocular depth (off) |
| `airspace.py` | the free-airspace record ([Design 017]), built offline |
| `golden_path.py`, `golden_follow.py`, `map_steer.py` | the golden paths (shadow) and their follower (off) |

**Decide**

| Module | What it is |
|---|---|
| `behavior_tree.py` | the tactic selector and `AnalyzerSnapshot` ([ADR 024]) |
| `hold_tactic.py` | the lifecycle a held-key tactic needs (CR-018-10) |
| `hold_model.py` | how long a steering key must stay down ([Design 005]) |
| `pursuit_hold.py` | the target-hold trial ([ADR 181]) |
| `pursuit_goal.py` | what steers each axis of the pursuit this cycle, one pure choice for both, and its `PURSUITGOAL:` record ([ADR 228]) |
| `start_climb.py` | the start-climb skip trial ([ADR 204]) |
| `closing_brake.py`, `turn_brake.py` | the chase's brakes ([ADR 179]) |
| `point_run.py` | the point run: low through a control point, and round again until it is captured ([ADR 263]) |
| `arena.py` | where the aircraft is in the arena, the turn back from its edge, and the way to its centre ([ADR 266]) |
| `blind_search.py` | what the chase flies with nothing in view: toward the centre, and the search climb ([ADR 266]) |
| `objective_tally.py` | objectives flown through, per round and per session |
| `objective_log.py` | the pursuit's two log lines of the marked objective it flies at |

**Act**

| Module | What it is |
|---|---|
| `controller.py` | `Controller`: missions, the pursuit, manoeuvres, clicks, takeover |
| `actuator.py` | the only code that presses keys (CR-018-09) |
| `input_layer.py` | the key bookkeeping above the Actuator: wingman's own key events, the bounded tap, simulate-mode intents and the throttle yields (Code Review 023 R1) |
| `stall_guard.py` | the stall guard, and each round's count of slow spells for the run file ([ADR 264]) |
| `input_linux.py` | XTest injection and the XRecord listeners |
| `hotkeys.py` | the operator's hotkeys (CR-018-13) |
| `lobby_manual.py` | `LobbyManual`: Enter outside a battle hands the operator the game until Enter again ([SAF-001.5]) |
| `focus_guard.py` | no injection without game focus ([ADR 098]) |
| `pointer_isolation.py` | the host pointer detached during a click ([ADR 156]) |
| `headless_desktop.py` | the desktop that hosts the nested window with nobody logged in ([ADR 272]) |
| `nested_size_guard.py`, `present_copy_guard.py` | the nested window's size; full-rate drawing (off) |
| `cue.py` | the operator's sound cues |

**Records**

| Module | What it is |
|---|---|
| `mission_stats.py` | outcomes per round and per session ([ADR 055]) |
| `performance.py` | OCR timing and reaction latency |
| `resource_monitor.py`, `heap_census.py` | memory samples and the heap census |
| `hud.py` | the annotated HUD snapshot |
| `session_recording.py` | the session video and tree trace ([Design 012]) |
| `capture_budget.py` | the disk budget every capture writer shares |
| `replay.py` | the replay and live-screen test lanes |

**Tools**, run by make targets and not part of a session: `capture_frame_debug.py`,
`debug_crops.py`, `find_game_window.py`, `move_game_window.py`.

---

## Open work

Architectural work visible from this document that is still open. Defects are
tracked in the code reviews (`docs/code-review/`, local only); the latest is
Code Review 020.

- **Terrain.** The map service's warning and the known-air escape are in trial
  ([ADR 174], [ADR 214], [ADR 215]). The steer guard ([ADR 176]) and the golden
  paths are in shadow, and the picture-based detectors act only through the
  agreement. [Design 020] and [Design 017] hold the plan.
- **Resupply.** Following the golden paths cost rearms, so it is off ([ADR 206]).
  The empty-rack ring descent is off too ([ADR 210]). An empty aircraft with no
  marker or pin in view searches until it finds one or dies.
- **The deaf listener.** The watchdog restarts a listener that hears nothing
  ([SAF-001.3], CR-019-16), but why a listener goes deaf is not known.
- **ACS consolidation** ([Design 011]). Weapon-lock confirmation, a
  `BoresightEngage` leaf chosen by the jet profile, and event-driven target
  priority are not built. The jet profile's `has_padlock` is read, but nothing
  branches on it.
- **The Evade leaf.** Its health threshold is unset, so it is never selected.
- **The arena edge inside a pursuit.** No tree tactic but Climb's emergency acts
  in GAME_BATTLE_EJECT, and the pursuit has no time cap, so a long search is not
  guarded against the boundary ([Design 015], open question 3).
- **Steering by lock or icon in normal battle.** Logged in shadow only
  (`tracking.battle_priority_shadow`, the `BATTLEPRI:` lines).
- **Fast HUD reads** ([ADR 225]). The glyph reader runs in shadow beside
  EasyOCR, and the pull-out check runs in shadow on its readings of every new
  picture ([ADR 230]). Making the reader the primary source waits on ADR 225's
  Validation. Letting the fast check start a climb waits on that and on ADR
  230's comparison (`make fast-pullout-lead`).
- **Learning over the trials** ([Design 022]). The per-round draws exist; the
  learner is not built.
- **A GPU profile** ([Design 008]). Designed, not scheduled. The CPU path stays
  the default.
- **Squad coordination** (README, phase 3). Not started.

---

## Decisions that shape the architecture

There are over 200 ADRs in [docs/adr/](adr/). These are the ones to read first
for the structure described here.

| Decision | What it settled |
|---|---|
| [ADR 004] | OCR runs on background threads, and the main loop never waits on it |
| [ADR 020] | OCR on the CPU, with a reader per thread |
| [ADR 022] | the concurrency rules: stoppable threads, lock timeouts, guarded releases |
| [ADR 023] | named crops in fractions of the screen |
| [ADR 024] | the behavior tree and the snapshot |
| [ADR 025] | the formal game state machine |
| [ADR 042] | startup classification from GAME_UNKNOWN |
| [ADR 046] | the incoming warning by template matching |
| [ADR 056] | the eject state, which the pursuit now uses |
| [ADR 060] | tick handlers and the typed event registry |
| [ADR 064] | respawn detection from two sensors |
| [ADR 070] | the missile evade |
| [ADR 073] | the climb tactic |
| [ADR 093] | the lobby-blackout livelock, and the liveness guard that bounds a stalled session |
| [ADR 099] | the nested display |
| [ADR 139] | how the tree is composed and wired |
| [ADR 148] | a dive recovery flies through a pursuit |
| [ADR 151] | one Actuator, and leases |
| [ADR 152] | resupply inside the pursuit |
| [ADR 160] | acs and the J-20 are the only missions |
| [ADR 171] | the jet picks the mission |
| [ADR 181] | the chase keeps its target |
| [ADR 189] | the match start is read off the HUD |
| [ADR 202] | the game restarts every 30 rounds |
| [Design 009] | nested display isolation |
| [Design 011] | ACS |
| [Design 015] | the pursuit |
| [Design 020] | the terrain service |
| [Design 022] | per-round trials, and learning over them |
| Future 003 (`docs/FUTURE/`, local only) | the target architecture |

<!-- Reference links -->

[ADR 002]: adr/002-keyboard-library-for-game-input.md
[ADR 004]: adr/004-background-ocr-threading-for-non-blocking-analysis.md
[ADR 008]: adr/008-levenshtein-distance-for-ocr-text-matching.md
[ADR 020]: adr/020-cpu-only-ocr-optimizations.md
[ADR 021]: adr/021-ocr-pipeline-design-rationale.md
[ADR 022]: adr/022-concurrency-safety-patterns.md
[ADR 023]: adr/023-percentage-coordinate-crop-regions.md
[ADR 024]: adr/024-phase3-behavior-tree-architecture.md
[ADR 025]: adr/025-formalise-game-state-machine.md
[ADR 028]: adr/028-enemy-quadrant-detection-and-nose-orientation.md
[ADR 030]: adr/030-health-ceiling-from-repeated-readings.md
[ADR 031]: adr/031-round-end-histogram-reporting.md
[ADR 034]: adr/034-two-tier-performance-regression-detection.md
[ADR 037]: adr/037-timed-screenshot-replay-integration-testing.md
[ADR 038]: adr/038-game-battle-altitude-speed-signals-for-phase3-and-eject-dive.md
[ADR 042]: adr/042-game-unknown-startup-state-detection-and-resume.md
[ADR 044]: adr/044-runtime-screenshot-driven-automation-lane.md
[ADR 045]: adr/045-dual-lane-runtime-validation-replay-and-live-screen.md
[ADR 046]: adr/046-incoming-template-matching-replacement.md
[ADR 050]: adr/050-wayland-screen-capture.md
[ADR 052]: adr/052-metalstorm-keybinding-persistence.md
[ADR 053]: adr/053-linux-one-command-launch.md
[ADR 055]: adr/055-mission-level-statistics-tracker.md
[ADR 056]: adr/056-game-battle-eject-fsm-state.md
[ADR 059]: adr/059-health-gated-immediate-mission-restart.md
[ADR 060]: adr/060-tick-loop-handlers-and-typed-event-registry.md
[ADR 063]: adr/063-health-ocr-value-confirmation-filter.md
[ADR 064]: adr/064-dual-sensor-respawn-detection.md
[ADR 066]: adr/066-strictdoc-requirements-adoption.md
[ADR 067]: adr/067-metric-hud-units-pitch-normalization-recalibration.md
[ADR 070]: adr/070-missile-evade-tactic.md
[ADR 072]: adr/072-calibration-screenshot-consolidation.md
[ADR 073]: adr/073-climb-tactic-shadow-first.md
[ADR 074]: adr/074-game-unknown-popup-dismissal.md
[ADR 076]: adr/076-respawn-nose-up-spawn-crash-guard.md
[ADR 080]: adr/080-health-ocr-dropout-diagnosis.md
[ADR 084]: adr/084-stall-screen-recovery-actions.md
[ADR 086]: adr/086-climb-exit-attitude-and-time-to-ground-recovery.md
[ADR 087]: adr/087-blackout-evidence-capture.md
[ADR 090]: adr/090-memory-guard-bounded-session.md
[ADR 093]: adr/093-lobby-blackout-livelock.md
[ADR 094]: adr/094-finish-round-then-exit-hotkey.md
[ADR 097]: adr/097-altitude-gate-units-and-anchor-poisoning.md
[ADR 098]: adr/098-focus-guard-for-key-injection.md
[ADR 099]: adr/099-nested-display-lane-for-unattended-operation.md
[ADR 100]: adr/100-repository-growth-and-generated-artifacts.md
[ADR 102]: adr/102-lobby-recheck-from-game-starting.md
[ADR 105]: adr/105-close-the-nested-display-when-the-game-exits.md
[ADR 107]: adr/107-boundary-turn-tactic.md
[ADR 121]: adr/121-a-hung-shutdown-must-leave-evidence.md
[ADR 128]: adr/128-afterburner-during-an-incoming-alert.md
[ADR 132]: adr/132-fly-the-spawn-heading-first.md
[ADR 134]: adr/134-cruise-afterburner-above-fuel-floor.md
[ADR 135]: adr/135-disengage-roll-ignored-manual-takeover.md
[ADR 137]: adr/137-emergency-climb-airbrake-and-crash-instrument.md
[ADR 139]: adr/139-behavior-tree-slot-composition-and-wiring.md
[ADR 141]: adr/141-phase1-altitude-floor-stall-prevention-and-emergency-yields.md
[ADR 144]: adr/144-mission-su30-scripted-sequence.md
[ADR 146]: adr/146-generic-close-button-recovery-for-stuck-game-unknown.md
[ADR 147]: adr/147-mission-su30-flies-its-own-altitude-doctrine.md
[ADR 148]: adr/148-a-dive-recovery-flies-through-a-pursuit.md
[ADR 150]: adr/150-reject-digit-dropped-altitude-reads.md
[ADR 151]: adr/151-one-actuator-and-throttle-leases.md
[ADR 152]: adr/152-pursuit-resupply-priority.md
[ADR 153]: adr/153-gate-lanes-on-a-private-display.md
[ADR 156]: adr/156-detach-the-host-pointer-while-a-click-is-sent.md
[ADR 157]: adr/157-release-modifiers-left-held-on-the-nested-display.md
[ADR 159]: adr/159-the-emergency-climbs-nose-up-carries-the-afterburner.md
[ADR 160]: adr/160-acs-mission-and-j20-are-the-only-missions.md
[ADR 162]: adr/162-the-nested-display-keeps-its-size.md
[ADR 163]: adr/163-the-missile-evade-flies-through-a-pursuit.md
[ADR 164]: adr/164-roll-right-through-the-flares.md
[ADR 165]: adr/165-the-evade-trial-draws-its-arm-per-round.md
[ADR 166]: adr/166-read-the-squadron-leaderboard-from-the-lobby.md
[ADR 167]: adr/167-read-each-rounds-jet-from-the-lobby.md
[ADR 168]: adr/168-read-the-jet-again-through-the-wait-for-a-match.md
[ADR 171]: adr/171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md
[ADR 172]: adr/172-agreeing-terrain-warnings-leave-the-resupply-run-in-half-the-rounds.md
[ADR 173]: adr/173-the-special-weapon-fires-on-the-jets-trigger-when-its-icon-is-lit.md
[ADR 174]: adr/174-the-map-warning-starts-the-emergency-climb-in-half-the-rounds.md
[ADR 175]: adr/175-the-rearm-climb-out-brakes-in-a-steep-or-fast-dive.md
[ADR 176]: adr/176-the-chase-asks-the-map-before-it-dives-or-turns.md
[ADR 177]: adr/177-the-gun-fires-only-under-2-km.md
[ADR 178]: adr/178-the-chase-steers-the-crosshair-onto-the-lead-ring-in-half-the-rounds.md
[ADR 179]: adr/179-the-chase-brakes-when-it-closes-fast-on-a-near-target-in-half-the-rounds.md
[ADR 180]: adr/180-the-rocket-pod-holds-f-on-its-lead-diamond-instead-of-tapping.md
[ADR 181]: adr/181-the-chase-stays-on-its-target-through-missile-and-terrain-warnings.md
[ADR 182]: adr/182-the-gun-holds-while-the-lead-ring-shows.md
[ADR 184]: adr/184-the-roll-holds-until-the-lock-warning-has-been-gone-2-s.md
[ADR 185]: adr/185-the-flare-roll-holds-the-roll-key-not-the-turn-key.md
[ADR 186]: adr/186-an-ability-aimed-on-its-lead-diamond-the-nuke.md
[ADR 189]: adr/189-the-match-start-is-read-off-the-hud-not-the-good-luck-emote.md
[ADR 190]: adr/190-an-unknown-special-weapon-is-pressed-whenever-it-is-lit.md
[ADR 191]: adr/191-a-life-looks-for-a-target-before-it-climbs.md
[ADR 192]: adr/192-a-predicted-impact-pulls-up-through-the-chase-hold.md
[ADR 193]: adr/193-the-chase-steers-through-the-flare-roll.md
[ADR 194]: adr/194-the-crown-in-view-takes-the-steering-from-a-target.md
[ADR 195]: adr/195-a-battle-with-no-hud-finds-its-way-back.md
[ADR 196]: adr/196-an-accepted-invite-gets-its-own-squad-clock-and-one-ready-click.md
[ADR 198]: adr/198-the-kf-21-drops-flares-only-while-its-special-is-greyed-out.md
[ADR 200]: adr/200-no-hud-no-start-key-and-no-pursuit.md
[ADR 201]: adr/201-lock-warning-rolls-but-drops-no-flares.md
[ADR 202]: adr/202-restart-the-game-every-30-rounds.md
[ADR 204]: adr/204-skip-the-start-climb-when-the-level-path-is-clear.md
[ADR 205]: adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md
[ADR 206]: adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md
[ADR 208]: adr/208-get-from-the-end-screens-to-the-lobby-faster.md
[ADR 209]: adr/209-leave-the-end-screens-when-the-lobby-is-seen.md
[ADR 210]: adr/210-an-empty-rack-search-comes-down-to-the-rings-height.md
[ADR 211]: adr/211-the-start-climb-trial-moves-its-own-share.md
[ADR 212]: adr/212-the-mission-start-key-moves-from-u-to-home.md
[ADR 213]: adr/213-the-end-of-round-watcher-clicks-what-it-sees.md
[ADR 214]: adr/214-a-terrain-warning-flies-into-known-good-air.md
[ADR 215]: adr/215-the-terrain-service-sees-the-air-under-an-overhang.md
[ADR 221]: adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md
[ADR 224]: adr/224-the-actuator-refuses-every-press-but-flares-in-a-takeover.md
[ADR 225]: adr/225-the-hud-numbers-are-read-by-glyph-templates-in-shadow.md
[ADR 226]: adr/226-thread-grabs-are-counted-and-can-share-one-x-connection.md
[ADR 227]: adr/227-the-closed-in-pursuit-evade-trial-is-removed-and-closed-trials-are-retired.md
[ADR 228]: adr/228-the-pursuits-goal-is-one-pure-choice-for-both-axes-and-is-recorded.md
[ADR 229]: adr/229-the-largest-functions-and-classes-may-shrink-and-may-not-grow.md
[ADR 251]: adr/251-the-ratchet-counts-code-and-branches-and-only-the-controller-touches-its-private-state.md
[ADR 253]: adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md
[ADR 254]: adr/254-flares-go-out-when-the-warning-is-read-not-when-the-main-loop-comes-round.md
[ADR 260]: adr/260-a-guard-a-stall-or-a-crash-closes-the-game-and-relaunches-within-a-limit.md
[ADR 261]: adr/261-the-shutdown-runs-in-guarded-steps-and-a-forced-exit-tries-the-key-release.md
[ADR 262]: adr/262-a-teams-seat-that-waits-alone-for-15-minutes-raises-an-alarm.md
[ADR 263]: adr/263-in-half-the-rounds-wingman-flies-low-through-a-control-point-until-it-is-captured.md
[ADR 264]: adr/264-a-sudden-fall-in-speed-waits-for-a-second-reading.md
[ADR 266]: adr/266-wingman-turns-back-from-the-arenas-edge-and-flies-to-the-centre-when-nothing-guides-it.md
[ADR 272]: adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md
[ADR 230]: adr/230-the-pull-out-check-runs-on-every-new-picture-in-shadow.md
[Design 001]: hldd/001-terrain-avoidance-hldd.md
[Design 005]: hldd/005-target-tracking-hldd.md
[Design 008]: hldd/008-gpu-accelerated-realtime-wingman-hldd.md
[Design 009]: hldd/009-nested-display-isolation-hldd.md
[Design 011]: hldd/011-acs-mode-hldd.md
[Design 012]: hldd/012-session-recording-and-bt-trace-hldd.md
[Design 015]: hldd/015-target-tracking-pursuit-mode-hldd.md
[Design 017]: hldd/017-terrain-map-from-flight-footage-hldd.md
[Design 018]: hldd/018-score-per-round-in-grafana-hldd.md
[Design 020]: hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md
[Design 021]: hldd/021-gun-aim-on-the-lead-ring-hldd.md
[Design 022]: hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md
[Anomaly 003]: anomaly/003-eject-no-telemetry-false-death-leaves-aircraft-unflown.md
[Anomaly 007]: anomaly/007-boundary-turn-never-yields-to-a-live-climb-emergency.md
[SAF-001]: requirements/001-safety.md
[SAF-001.3]: requirements/001-safety.md
[SAF-001.4]: requirements/001-safety.md
[SAF-001.5]: requirements/001-safety.md
[SAF-007]: requirements/001-safety.md
[SAF-014]: requirements/001-safety.md
[SAF-015]: requirements/001-safety.md
[FR-010]: requirements/002-functional.md
[FR-011]: requirements/002-functional.md
