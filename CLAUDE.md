# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Git — Never Commit or Push Without Manual Review

**Do not run `git commit`, `git push`, `git tag`, `make p`, or `make wrelease` unless the user explicitly asks for that action in the current request.**

Finishing a task means leaving the work in the working tree and reporting what changed. It does not mean committing it. The user reviews every change before it enters history.

- Stage nothing and commit nothing on your own initiative, however small or "obviously correct" the change is.
- Completing a test run, a green gate, or a fix is **not** authorization to commit.
- Earlier permission does not carry forward. "Commit this" authorizes that one commit, not the next one.
- When work is ready, say so and list the changed files. Wait to be asked.
- If a commit seems warranted, propose it and stop — including the message you would use.

This rule outranks any workflow convenience below, including the release workflow in `## Commands`.

## Project Overview

MetalStorm Wingman — AI automation for MetalStorm (PC). Runs unattended mission loops via screen capture, OCR, and keyboard/mouse injection. The version is defined in `wingman/main.py` as `WINGMAN_VERSION`.

## Commands

Use `uv` for dependency management (`uv sync --all-groups`). Always prefer `make <target>` over ad-hoc Python/pytest commands.

**Run the app:**
```bash
make r          # DEBUG log to wingman.log
make r NESTED=0 # force the on-screen lane for one run
make alpha      # ADR 256 team alpha: member on the fleet peer, leader here (also make bravo, make charlie)
make delta      # ADR 267 team delta: three seats, make r here and make r2 and make r3 on a peer each
make epsilon    # ADR 267 team epsilon: make r1 here, make r4 on impulse, make r3 on the third machine
make foxtrot    # ADR 267 team foxtrot: make r here, make r4 on impulse, make r2 on the third machine
```

`make alpha` to `make foxtrot` refuse, starting nothing, while a session
runs on any of the team's machines. They deploy this tree to each peer first (`DEPLOY=0` skips it),
and stopping the leader does not stop a member: z it in its own game. A new machine is set up by
`docs/job-aids/015-provision-a-wingman-machine.md`.

By default the game runs on a nested X display (`nested.enabled` in
`wingman/config.yaml`, ADR 099) so the operator can use the machine while a
session runs. There are no nested-specific run targets — every run target reads
the config. `DISPLAY` has four consumers and they do not all want the same
value; see `docs/hldd/009-nested-display-isolation-hldd.md` before changing
anything in the capture or injection path.

**The launcher** (Design 024, ADR 268): `make launcher` opens the window that starts every team and
pilot; `make sessions` prints what each machine flies, and `make finish` (`TEAM=alpha`, `HOST=impulse`)
finishes a session after its round (ADR 271). Every pilot flies on every machine; `ONLY_ON` in
`wingman/machine_state.py` can keep one to named machines.

**Team report** (ADR 258, VEDA only; run it after a team session, once both seats have ended):
```bash
make team-report                     # the latest team session of any team; pulls the peers first
make team-report TEAM=alpha          # that team's latest
make team-report RUN=20261223_205610 # the team session that wingman session is in, either seat's
```

A session's rounds appear once wingman has exited and its files are pulled; until then the
partner's rounds are listed as unpaired. `PULL=0` skips the pull.

**Tests:**
```bash
make test                             # full pytest suite + HTML report (the gate)
make test-fast                        # the suite less its `slow` (real-EasyOCR) tests: the edit loop
make docker-test                      # same suite in the Dockerfile image, on its own Xvfb display
make test1                            # single OCR check (region 33 / continue)
make test2                            # single OCR check (region 9 / incoming)
uv run --active pytest tests/test_analyzer.py -k foo  # run one test by name
```

No X display (headless box, CI, a Claude Code cloud session)? Run `make docker-test`
rather than editing tests to avoid the display. The image carries Xvfb and
python3-tk inside the container, so the suite runs unchanged without installing
an X server on the host (see "Python Environment" below). In a Claude Code cloud
session:

- The Docker daemon is installed but not started. If `docker info` fails, run
  `nohup dockerd > /tmp/dockerd.log 2>&1 &` first.
- A cold build needs about 21 GB of free disk, mostly the CUDA torch that `uv.lock`
  pins. Skip the host `uv sync`, or delete `.venv`, if space is tight.
- If Docker Hub answers `429 Too Many Requests`, add
  `DOCKER_BUILD_ARGS="--build-arg BASE_IMAGE=mirror.gcr.io/library/ubuntu:24.04"`.

**Pre-push hook (opt-in):** `make hooks` points git at `.githooks/pre-push`, which runs `make lint` and `make test` before every push (HLDD 016 Part 3). `git push --no-verify` skips it once.

**Validation gates (run before releasing):**
```bash
make tp             # fast: test + ADR044/ADR045 runtime gates + performance preview
make tp-full        # full: tp + ADR037 PATH1/PATH2 real-OCR lane
make rr-path1-gate  # ADR044 deterministic runtime replay gate
make rr-live-path1-gate  # ADR045 live-screen capture gate
make ocr            # real-OCR integration tests (PATH1 + PATH2)
```

**Release workflow** (user-invoked only — see the git rule at the top of this file):
```bash
make wrelease   # veda only: commit version, promote run JSONs locally, regenerate charts
make p "msg"    # stage, commit, push
```

**Calibration:**
```bash
make calibrate                   # recalibrate all crop regions interactively
make calibrate-crop CROP=respawn # recalibrate one named region
make add-crops                   # calibrate new images from test_screenshots/to_be_added/
make screenshot                  # snipping tool: drag a region anywhere on screen; Enter captures, Backspace exits
make show                        # open the newest `v` screenshot in VS Code; N=3 opens the last three
```

## Architecture

The main loop runs in `wingman/main.py` (`main()`). Each 1.5-second tick captures the game screen, feeds it through the analyzer, and dispatches controller actions.

**Core modules:**

- `wingman/capture.py` — `Capture`: wraps `mss` to grab a BGR frame from a configured monitor region. Must be called from the thread that constructed it (mss uses thread-local storage).
- `wingman/crop_region.py` — `CropCoords` (NamedTuple) and helpers. All crop coordinates are fractions of the capture frame (0.0–1.0); x before y. Has no internal imports — safe to use anywhere.
- `wingman/state.py` — the FSM vocabulary: `GameState`, `GameEvent`, `BATTLE_STATES`, the transition table and the nose-direction constants. Standard library only, so modules that need just these names do not load EasyOCR (CR-018-15). `analyzer.py` re-exports them; import from `state.py` in new code.
- `wingman/perception.py` — `Perception`: the port listing every analyzer member the controller and hotkeys may read or command (CR-018-15). Using anything else fails `tests/test_perception_port.py`; tests use the shared `tests/perception_fake.py`.
- `wingman/transition_queue.py` — `TransitionQueue`: every FSM transition, in order, for the main loop's state-change pass (CR-018-14). `make fsm` regenerates the FSM diagram in `docs/architecture.md` from the table.
- `wingman/config_local.py` — the untracked `config.local.yaml` overlay (CR-018-16).
- `wingman/analyzer.py` — `GameStateAnalyzer`: runs the `transitions`-based FSM over the table in `state.py`, the EasyOCR thread pool, incoming template matching, respawn detection, and health/ammo OCR. Thread-local EasyOCR readers avoid races; `_ocr_init_lock` serializes first-time model download. Exposes `trigger_event()` for FSM transitions.
- `wingman/ocr_pool.py` — ADR 253: the OCR pool's workers and each reader's torch threads, sized to the machine at start (two threads a reader where the battle pass fits beside `ocr_pool.reserve_cpus`, else one). torch keeps the count per thread, so every reader is built by `new_reader`, which sets it first; building one any other way fails `tests/test_ocr_pool.py`.
- `wingman/flare_trigger.py` — ADR 254: `FlareTrigger` drops the flare burst from a thread of its own as soon as a detection is cached (polled every `incoming_detection.flare_trigger_poll_s`), with the grace and holds the main loop had. The main loop's pickup (`AmmoEventsHandler.deploy_flares_on_new_incoming`) answers the same edge with the roll, the special weapon and the drone: one detection, one burst, one roll.
- `wingman/controller.py` — keyboard/mouse injection, click-to-crop helpers. Also houses `REGION_*` string constants used as log labels.
- `wingman/hotkeys.py` — `register_hotkeys()`: the operator's global hotkeys. `main` registers them once through `Controller.register_hotkeys()`; constructing a `Controller` registers nothing (CR-018-13).
- `wingman/lobby_manual.py` — `LobbyManual` (SAF-001.5): Enter outside a battle hands the operator the game until Enter again. While it holds nothing clicks or presses, and `input_linux.should_deliver_hotkey` takes every key at the game's window but Enter, the arrow keys and ctrl+alt chords for typing. Anything new that clicks, or that ends a session, asks `lobby_manual_active()` first.
- `wingman/headless_desktop.py` — ADR 272: the headless GNOME Shell with a virtual monitor that the nested display opens on when `nested.headless_desktop` is set (a fleet machine with nobody logged in), and the refusal of a desktop with no monitor. `scripts/nested-display.py` starts it in the user unit `wingman-desktop`.
- `wingman/frame_probe.py` — ADR 274: whether a Wayland desktop draws, asked with a small window over its own socket. A headless desktop can answer and no longer draw, and the game then runs at one frame a second; `headless_desktop.ensure_running` asks at each start and replaces it. Standard library only, and uv's Python has no `os.memfd_create`.
- `wingman/pointer_isolation.py` — detaches and reattaches the nested display's host-pointer devices through libXi (ADR 156). `_linux_click` uses it for the duration of a click when the server reports the pointer over no window, so clicks land wherever the operator's mouse is and their mouse keeps working in the game window. Detach only: disabling those devices crashes Xwayland.
- `wingman/input_layer.py` — `InputLayer`: the key bookkeeping every behaviour needs, above the Actuator: the programmatic-key counts and release grace (`own_press`), the bounded tap, `climb_key`, simulate-mode intents and `THROTTLE_YIELDS` (Code Review 023 R1). It is given its inputs as callables and never reads `Controller`; `Controller` forwards its old names (`_climb_key`, `_execute_key_press`, `_may_hold_key`, …) to it. Write new behaviour against it, not against `ctrl`.
- `wingman/stall_guard.py` — `StallGuard` (ADR 141 D4, ADR 264): two separate HUD readings under 300 KPH release the airbrake and hold the afterburner, whatever flies. `SlowSpells` keeps each round's count of slow spells and the seconds in them, `slow_spells` in the run file.
- `wingman/hold_model.py` — `HoldModel`: how long a steering key must stay down, given the quarter second the picture takes to answer a key, with no I/O; `PictureClock` says when the picture in hand was first grabbed. The controller's target holds (`_sustained_roll_hold`, `_sustained_pitch_hold`) time themselves from it when `tracking.hold_model.enabled` is on.
- `wingman/actuator.py` — `Actuator`: the only code that calls the keyboard backend's `press`/`release`/`press_and_release` (CR-018-09). Every press names its owner; `tests/test_actuator.py` fails if any other module calls `keyboard_module.press` or `.release`.
- `wingman/performance.py` — `PerformanceTracker`: records per-crop OCR timings and incoming→flare latency into bucketed histograms; writes `run_*.json` to `docs/performance/current/`.
- `wingman/replay.py` — `ScreenshotReplayCapture` (injects pre-recorded screenshots in place of live frames), `ReplayAssertionEngine` (records FSM state + timing for validator), `LivePathCaptureEngine` (captures real monitor frames during ADR045 live-screen test lane). Driven by YAML path configs under `tests/replay_paths/`.
- `wingman/compass.py` — `CompassReader`: the compass heading from the orange N on the minimap's rim (Design 017). Logged as `hdg=` on the tick line.
- `wingman/launcher_model.py` — ADR 268: what the launcher window shows. `scripts/launcher.py` draws it (GTK, no decisions) in the colours of `wingman/launcher_theme.py`, where a pilot and a tool never share one, and `scripts/session-ctl.py` does the work: states, checks and starts, each start in a systemd unit of its own. `wingman/machine_state.py` reads a machine's session from `/proc` and is sent to a peer over ssh, so it imports the standard library only. Neither the window nor `session-ctl.py watch` may load OpenCV; `scripts/team.py` does, so import it only inside the commands that need it.
- `wingman/code_version.py` — ADR 271 D9: which code a machine has, and how many commits or files behind or ahead of this checkout. The files decide, because a peer flies a snapshot of VEDA's uncommitted tree. Sent to a peer over ssh, so it imports the standard library only; no session may load it (`LAUNCHER`).
- `wingman/session_control.py` — ADR 271: the private socket on which a session answers `status`, `finish`, `carry-on` and `stop-now` from the launcher (SAF-016). `finish` and the `z` key share one method. It presses no key.
- `wingman/fleet.py` — Design 023's fleet link: the outbox a peer fills after each session, VEDA's pull and push commands, and the snapshot and apply of a pushed working tree, which a peer does before it opens the game (ADR 273). A git-ignored file that a session reads reaches a peer only if `DEPLOY_DATA` covers it. `scripts/fleet.py` is its command line and the `make r` steps. Off unless `fleet.enabled` is set in `config.local.yaml`; host names and addresses never go in tracked files (the repository is public).
- `wingman/lobby_errands.py` — `LobbyErrands`: the lobby's errands (ADR 166's squadron leaderboard, an ADR 256 team's invite) seen by main and the analyzer as one; one runs at a time, each may hold PLAY, and `build` wires both. Main reads only `errands`.
- `wingman/teams.py` — ADR 256: teams of wingmen in one party, each seat a `WINGMAN_ACCOUNT` (`main` for `make r1`). Team alpha is `make r` and `make r3`, team bravo `make r1` and `make r2`, team charlie `make r4` and `make r3`, team delta `make r`, `make r2` and `make r3`, team epsilon `make r1`, `make r4` and `make r3`, team foxtrot `make r`, `make r4` and `make r2`, and `make alpha` / `make bravo` / `make charlie` / `make delta` / `make epsilon` / `make foxtrot` start every seat through `scripts/team.py` (D10), naming the team in `WINGMAN_TEAM` because acct3 sits in several (D12); a plain `make rN` names none, so it flies solo and invites nobody (D13); the roster, the accounts' in-game names and `teams.enabled` are the operator's, in `config.local.yaml`. The leader invites its member from each solo lobby (INVITE TO PARTY, the member's INVITE, back by the page's arrow, never ESC); the member holds PLAY for the invite and accepts it whatever `accept_invite` says. Neither takes anyone else's invite (D11, `InvitePolicy`): the leader rejects every one, and the member accepts only the one whose dialog names its leader, read by the squares of the name. Neither seat clicks PLAY alone: a party's lobby shows READY, so either holds PLAY whenever it shows, letting go only after five failed tries or visits in a row. Each account turns its own ALLOW PARTY INVITES FROM to ALL PLAYERS by the setting's arrows: the leader on every try, the member on a visit from its first solo lobby of each session. The accounts' boxed names are found by the shape of their squares, not by OCR; acct4 is Dan, a plain name, which must match whole less its squadron tag. In a team of three or more (ADR 267, `members` in the roster) READY shows before the party is whole, so every seat holds READY as well until the PARTY panel lists them all by name (a guest takes no seat, ADR 275), and the leader invites whoever is missing from the party's lobby.
- `wingman/old_party.py` — ADR 269: a session started for no team leaves the party its account is still in from a team's session, by the red X, when the PARTY panel lists another of our accounts. It looks at the first lobby only; a friend's party is kept.
- `wingman/team_rounds.py` — ADR 258: each round's `team`, `seat` and `party` tags (the party is the lobby button the round started from, READY or PLAY), `seats` in a team larger than two, and `pair_rounds`, which matches each member's rounds to the leader's by their start. The live recorder, the Postgres ingest and `scripts/team-report.py` all use it; `make team-backfill` tags older rounds off their logs.
- `wingman/leave_queue.py` — ADR 270: `QueueExit`, a pending stop's way out of matchmaking. It clicks CANCEL (or UNREADY in a party) and lets the game close once PLAY or READY has stayed for 3 s; with no lobby button on screen the match has been found, and its round is flown first. The main loop asks it last, through `errands.delays_stop(state)`, because asking clicks.
- `wingman/session_end.py` — ADR 260: why a session ends (`EndReason`), what that closes and whether `make r` relaunches (`decide`, `carry_out`), and the limit on relaunches after a failure (`RecoveryLimit`). A new way out of the main loop gets a row in its table; nothing else closes the game at the end of a session.
- `wingman/shutdown.py` — ADR 261: the shutdown as named steps, each guarded (`SessionShutdown`, `run_steps`), with the key release first, and the watchdogs that force an exit. Whatever `main()` starts for a session gets a field in `SessionParts` and a step.
- `wingman/team_wait.py` — ADR 262: `TeamWaitAlarm`, the ERROR, cue and run-file entry of a team's seat that has waited alone for `teams.alone_alarm_s`. It never flies the seat alone.
- `wingman/point_run.py` — ADR 263: `PointRun`, a per-round trial (`pursuit_mode.air_superiority.point_run.share`): in half the Air Superiority rounds, low through a control point the team does not hold, and round again until the score bar shows it captured. A capture needs a pass within about 200 m of the point's own height, which is not the ground's (Performance 019). The pursuit loop calls `scan`, `steer`, `aim_y` and `take_pull`; the module presses no key.
- `wingman/arena.py` — ADR 266: where the aircraft is in the arena (`ArenaGuide.look`, from ADR 240's state on every picture and each map's `arena_radius_m`), the turn back from the edge (`EdgeTurn`, one for the chase and one for the tree's `BoundaryTurn`) and the bank toward the centre (`CentreSteer`). It presses no key. A new map needs its `arena_radius_m`, or nothing guards its edge but the arc on the minimap.
- `wingman/blind_search.py` — `BlindSearch`: what the chase flies with nothing in view, toward the centre (ADR 266) and up (the search climb).
- `wingman/objective_log.py` — `MarkedObjectiveLog`: the two log lines of the marker the pursuit flies at.
- `wingman/session_compare.py` — ADR 252 D5 and ADR 258 D8: means and differences with an interval that resamples whole sessions, never rounds, and a verdict only from four sessions or more. Any comparison of rounds uses it, `make fleet-compare` included once it is built.
- `wingman/machine_card.py` — Design 023's machine card (hardware, power, tree hash, config hash, data) in the run file's `host` block. The log carries only its hash (`FLEET: host=… card=…`).
- `wingman/full_map.py` — `FullMapReader`: the aircraft's position in the arena, in arena radii, read from the game's full map (the `m` key). Dormant: only the survey mission opened the map, and ADR 160 removed it. `m` pressed on another game screen is not safe (Design 017, fifteenth flight).

**FSM states** (defined in `state.py`):

`GAME_UNKNOWN → GAME_LOBBY → GAME_WAITING → GAME_STARTING → GAME_BATTLE → GAME_END_B → GAME_LOBBY`

Manual takeover (`i/j/k/l` keys) moves to `GAME_BATTLE_MANUAL`. `GAME_STARTING_STALLED` fires when matchmaking times out without a "Good Luck" detection.

**Configuration:** `wingman/config.yaml` defines the capture region, monitor index, all named crop coordinates (`crops:`), OCR/detection parameters, and performance regression thresholds. Crop coordinates use fractional screen positions and are edited by the calibration tooling.

Per-machine settings (for example `make invite`) go in the untracked `wingman/config.local.yaml`, which a live run merges over `config.yaml` and validates with the same schema (CR-018-16). Tests and replay runs read only the shipped file, so never put operator state in `config.yaml`.

A new config key declares its default once, in `wingman/config_schema.py` (`Leaf(..., default=...)`), and code reads it with `schema_default("section.key")` instead of writing its own literal in `cfg.get(key, default)` (CR-018-16). `tests/test_config_defaults.py` checks every declared default against its own leaf.

**Test harness layers:**
1. `make test` — pytest unit/integration tests, no game needed. A test that reads text with the
   real EasyOCR models is marked `slow`: `make test-fast` deselects those, and `tests/conftest.py`
   gives every other test an EasyOCR with no model, so one that needs real OCR fails until marked
   (Code Review 021).
2. `make rr-path1-gate` — runs the real `wingman.main` loop with replayed PATH1 screenshots, then validates FSM transitions against assertions.
3. `make rr-live-path1-gate` — `live_screen_presenter.py` shows timed screenshots while the real capture path grabs them; validates round-trip timing. Layers 2 and 3 run on a private Xvfb (`scripts/gate-display.sh`, ADR 153), because GNOME 50 raises a portal dialog for every XTest client on the session display.
4. `make ocr` — real-OCR tests on archived game screenshots in `test_screenshots/integration_test/` (slow, skipped if screenshots are all-black placeholders).

**Performance workflow:** Each session writes `docs/performance/current/run_*.json`. `make wrelease` copies them to `docs/performance/release/`, commits the version bump, and regenerates HTML charts. `release/` is untracked and lives on VEDA only (ADR 100 D8); VEDA is the only host that generates performance reports, and the report targets and `wrelease` refuse to run elsewhere (`require-veda`). The performance regression check in `PerformanceTracker` compares the current session against the release baseline using the thresholds in `config.yaml`.

---

## Sequential Numbering — All `docs/` Subdirectories

Every file created under any subdirectory of `docs/` must have a zero-padded three-digit prefix:

```
001-my-document.md
002-another-document.md
```

Before creating a new file in any `docs/` subdirectory, list the existing files in that folder to find the highest number and increment by 1. Never guess or reuse a number — gaps and collisions break the sequence across sessions.

Prefer the **Glob tool** over a shell `ls` for this listing. Glob results do not depend on the shell's working directory or on quoting, so the count cannot come back silently wrong. This is the one documented exception to `## Command Execution` below.

This applies to: `docs/adr/`, `docs/job-aids/`, `docs/performance/`, `docs/code-review/`, `docs/hldd/`, `docs/requirements/`, `docs/research/`, `docs/workflow/`, and any future subdirectory under `docs/`.

## ADR — Sequential Numbering

The general sequential numbering rule above applies. Additionally: before creating a new ADR, list the files in `docs/adr/` to find the highest existing number and increment by 1.

## ADR — Performance Changes

Performance ADRs must include actual log excerpts with timing data, not just estimates. ADR 019 is the reference example — before/after timings should come directly from production logs.

## ADR — Shape

A new ADR keeps the decision short enough to read on entry (CR-018-18: the ADR corpus
outgrew the source it describes, and each session pays for its size).

- The decision and its consequences come first, on the first page.
- Live-trial evidence (log excerpts, per-session tables) goes in a `docs/anomaly/` or
  `docs/performance/` document that the ADR links, not in ever-growing ADR sections.
  The performance-ADR rule below still applies: the ADR quotes the key timings.
- Once a decision is live, change it with a superseding ADR rather than appended
  revisions.
- Move an ADR to `Accepted` when its Validation section's checks are recorded;
  `docs/workflow/005-adr-closure-pass-2026-09.md` lists the backlog.

## ADR — Superseding Decisions

Do not modify an ADR that has status `Accepted`. If a decision is superseded, write a new ADR and reference the old one. This keeps the decision history intact.

## Command Execution

Always use the project Makefile and bash shell for commands in this repository.

- Prefer `make <target>` for tests, builds, and project tasks.
- Use bash as the execution shell for terminal commands.
- Do not bypass the Makefile with ad-hoc `python`, `pytest`, or shell commands when a Makefile target already covers the task.

## Python Environment — uv, Plus Two System Bindings

uv owns the virtualenv and every PyPI package, on every machine (VEDA, Windows,
cloud sessions).

- Run project code and tests through uv: `make <target>` first; when no target
  fits, invoke it the way the Makefile does — `uv run --active pytest …` or
  `uv run --active python …`. Never run project code with `python`, `python3`,
  `pip` or `.venv/bin/python` directly.
- Change dependencies only with `uv add` / `uv remove`, so `pyproject.toml` and
  `uv.lock` change together, then `uv sync --all-groups`. Never `pip install`.
- `gi` (PyGObject, the PipeWire capture backend) is a locked Linux-only
  dependency that `uv sync` compiles from source, because PyPI ships no Linux
  wheel. The build needs apt headers (`libgirepository-2.0-dev`,
  `libcairo2-dev`), and the runtime needs `gir1.2-gstreamer-1.0`.
  `scripts/upgrade-linux.sh` (`make upgrade-linux`) installs them, syncs and
  verifies. Run it after an Ubuntu release upgrade. The old
  `system_gi_bridge.pth` only worked while the system Python matched the venv's
  minor version, and Ubuntu 26.04 (Python 3.14) broke it (ADR 154). Do not
  reintroduce it.
- Prefer a venv on a uv-managed Python (`.python-version`): it ships tkinter and
  survives OS Python upgrades. A venv on the system Python needs apt's
  `python3-tk` for tkinter, which `make test` needs. Do not apt-install any other
  Python module.
- System tools uv cannot provide (an X server such as Xvfb) are not Python
  dependencies. Use them if already present; ask before installing one.

## Diagrams

Always use Mermaid for diagrams in documentation. Never use ASCII text diagrams (no box-drawing characters, no `┌─┐` borders, no `→` arrow art). Wrap all diagrams in a fenced code block with the `mermaid` language tag.

Use a compatibility-first Mermaid profile for shared docs:

- Default to syntax that renders across common Mermaid versions/renderers.
- Keep node labels plain-language; do not put symbolic expressions (for example `>`, `<`, `<=`, `>=`, or punctuation-heavy logic) inside node declarations.
- Put equations/conditions in nearby bullets or surrounding prose, not in decision-node text.
- **Forbidden in node labels and edge labels:** `~`, `/`, `+`, `@`, `#`, `;` — these cause silent parse failures across common renderers. Use plain English instead: "and" for `+`, "approx" for `~`, "via" for `/`, "at" for `@`.
- **Edge labels** (`-->|text|` syntax) must contain only plain alphanumeric text, spaces, hyphens, and periods. No other punctuation.
- To include a special character in a node label, wrap the label in double quotes: `A["label text"]` — this requires Mermaid v10+; prefer omitting special characters for maximum compatibility.

Advanced Mermaid features are allowed when both conditions are met:

1. The target renderer/pipeline version is known to support the feature.
2. A simplified fallback diagram (or equivalent textual explanation) is provided for portability.

After creating or editing Mermaid blocks, verify they render in the target environment (not only in one local preview).

## Lock Release in Finally Blocks

Never use `try: lock.release() except RuntimeError: pass` in finally blocks. Always guard with:

```python
if self._some_lock.locked():
    self._some_lock.release()
```

The swallowed-exception pattern silently leaves the lock held if `release()` fails, permanently blocking future `acquire(blocking=False)` callers.

## Stoppable Daemon Threads

Any long-running daemon thread must be stoppable via a `threading.Event`. Use `event.wait(timeout=interval)` as the loop tick — not `while True: time.sleep(interval)`. The stop event must be set in `cleanup()` before the executor is shut down:

```python
# __init__
self._my_stop = threading.Event()

# thread body
while not self._my_stop.wait(timeout=5.0):
    ...

# cleanup()
self._my_stop.set()
```

## Lock Acquire Timeout on Main-Loop Paths

Any lock that can be held by a background thread must use `acquire(timeout=N)` when called from the main loop. Bare `with lock:` is only safe when both sides run in background threads. Return or skip the cycle gracefully on timeout:

```python
if not self._some_lock.acquire(timeout=5.0):
    logger.warning("lock timeout - skipping frame")
    return cached_result
try:
    ...
finally:
    self._some_lock.release()
```

## Document Heading Format

All new documents (job aids, performance docs, code reviews, ADRs, and any other docs under `docs/`) must begin with a title and a compact status/metadata table immediately after:

```
# <Document Type NNN> — <Title>

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-04-07 | 1.6.0           |
```

- Read `WINGMAN_VERSION` from `wingman/main.py` — never guess it.
- Use today's actual date.
- Use `Draft` for new documents; update to `Active` or `Accepted` once reviewed.
- **ADRs** must start as `Draft` when first created.
- Update an ADR to `Accepted` only after implementation is complete.

## README — Link Every Doc Reference

`README.md` is the project's front door and a hub to the deeper docs;
`docs/workflow/004-readme-goals-and-principles.md` sets its goals and structure.
Every reference in it to a document must be a clickable relative link, not
plain text or a backticked path.

- Link every citation, not only the first: readers land mid-page.
  `ADR 073` becomes `[ADR 073](docs/adr/073-climb-tactic-shadow-first.md)`.
- In a combined citation, link each number:
  `ADR [056](docs/adr/056-….md)/[069](docs/adr/069-….md)`.
- A decision reference such as `ADR 099 D4a` links to the ADR file, with no
  heading anchor. Anchors break when a heading is reworded.
- Requirement IDs (`SAF-001`, `FR-005`) link to the generated `.md` export in
  `docs/requirements/`, which renders on GitHub, not to the `.sdoc`.
- Documentation Index entries are links whose text is the path.
- Code and config paths (`wingman/config.yaml`, `wingman/tracker.py`) stay as
  code formatting; they are not docs.

After editing `README.md`, check that every link resolves to a file that exists.

## Architecture Documents (HLDD)

Architecture documents live in `docs/hldd/`. Each file covers the high-level design for a subsystem or feature.

Files follow the standard sequential numbering rule with an `-hldd` suffix: `001-terrain-avoidance-hldd.md`, `002-alpha-strike-hldd.md`, etc. The title line uses `# Design NNN — <Title>`, not `# HLDD NNN`.

Architecture documents must include the standard heading format with version and date — read `WINGMAN_VERSION` from `wingman/main.py`, never guess it. Use `Draft` status for new documents; update to `Active` once reviewed.

## Code Review Todos

Review files live in `docs/code-review/` and are numbered sequentially (`001-2026-03.md`, `002-…`, etc.). Each file covers one review cycle.

Closed review files are historical records. Do not edit a closed review to change findings, severity, or the narrative assessment after the cycle is complete.

Allowed before closure:
- Add a final resolution summary for items reviewed in that cycle.

After closure:
- Record later status changes in a new review-cycle file, not by rewriting the old file.
- Reference the original item ID and mark the current disposition explicitly: `Resolved`, `Deferred`, `Superseded`, or `Closed as stale`.
- Treat the latest review file as the authoritative source for current disposition.

## Requirements Documents

Requirements live in `docs/requirements/` and are managed with StrictDoc, pinned to `strictdoc==0.27.1` (see ADR 066). Files follow the standard sequential numbering rule: `001-safety.sdoc`, `002-functional.sdoc`, etc.

**The `.sdoc` file is the source of truth. The `.md` beside it is a generated export — never hand-edit it.** Regenerate with `make reqs` after any `.sdoc` change; `make reqs-gate` validates both directions and runs inside `make tp`.

- Requirements state the property only. Reference the governing ADR for rationale and evidence.
- Tuning values live in `wingman/config.yaml`, never in a requirement statement.
- Identity lives in the `UID`/`PREFIX` fields, not the filename — renumbering a file does not renumber its requirements.
- Source traceability uses `relation(UID, scope=function)` markers in docstrings. Deleting a marked function or its requirement fails the gate with exit 1.
- The generated `.md` exports are the documented exception to `## Document Heading Format` — StrictDoc controls their layout, so they carry no status table.

Use `Draft` status for new requirements; update to `Active` once reviewed and baselined. If a requirement is obsoleted, update the status and note the reason — do not delete it.
