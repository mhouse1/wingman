# Makefile for wingman project
# Usage:
#   make test        -> run all tests (the gate before a push or a release)
#   make test-fast   -> run the tests that load no EasyOCR model (the edit loop)
#   make test1       -> run region 33 continue-text OCR test
#   make test2       -> run region 9 INCO-text OCR test
#   make docker-test -> run make test in the Docker image (own Xvfb display, no host X needed)
#   make docker-shell -> interactive shell in that image
#   make tp              -> run fast preview (tests + ADR044/ADR045 runtime gates + charts)
#   make tp-full         -> run full preview (tp + ADR037 PATH1/PATH2 OCR lane)
#   make runtime-perf-csv-release -> generate runtime release aggregate CSV
#   make runtime-perf-csv-preview -> generate runtime preview aggregate CSV
#   make runtime-perf-release -> generate runtime release chart artifacts
#   make runtime-perf-preview -> generate runtime preview chart artifacts
#   make report      -> run tests and generate HTML report
#   make session-report -> one-page report on wingman.log (or LOG=logs/<file>); alias: make sr
#   make clean       -> remove test output and screenshots
#   make wrelease    -> promote the runtime baseline and commit with current version
#   make status      -> git status
#   make diff        -> git diff
#   make commit      -> commit all changes with a default message
#   make p           -> stage, commit (message "."), and push
#   make p "msg"     -> stage, commit with "msg", and push
#   make nb <name>   -> start a new branch from the remote main (run after a PR is merged)
#   make calibrate   -> calibrate all crop regions interactively (offline, no game needed)
#   make calibrate-crop CROP=<name> -> calibrate a single named crop (e.g. CROP=respawn)
#   make add-crops -> calibrate every image in test_screenshots/to_be_added as a new crop named after filename
#   make screenshot -> snipping tool: drag a region anywhere on screen; Enter captures it (any window), Backspace exits
#   make g           -> launch MetalStorm only, without starting Wingman (Linux only)
#   make update      -> update the installed MetalStorm files through Heroic (Linux only)
#   make r           -> run wingman with DEBUG log to wingman.log (Linux: auto-launches game;
#                       Windows: game must be running)
#   ADR 099: the nested display lane is switched in wingman/config.yaml
#            (nested.enabled). Every run target honours it; override one run
#            with "make r NESTED=0" / "NESTED=1".
#   make nested-status / nested-stop -> inspect or tear down the nested display
#   make launch-game -> launch MetalStorm via umu-run in background (kills stale instance first)
#   make wait-game   -> poll until Metalstorm.exe process is alive, wait for lobby
#   make setup-capture -> one-time GNOME window picker: select MetalStorm, saves restore token
#   make y           -> run ADR37 replay integration smoke test (placeholder screenshots)
#   make ti          -> run integration tests (PATH1 + PATH2 real-OCR, alias for make ocr)
#   make newpaths    -> capture screenshots for PATH1 or PATH2 using live Wingman play
#   make team-report -> ADR 258: how the latest team session went, both seats (VEDA only)
#   make leak-check  -> ADR 092 leak gate over logs/ (0 pass, 1 fail, 2 insufficient)
#   make invite      -> toggle whether Wingman accepts or rejects party invites
#   make hud         -> toggle the live HUD picture (live_hud.png and its feh window)
#   make rounds 30   -> restart the game every 30 rounds on this machine (ADR 202); no number: show it
#   make p1          -> capture screenshots for PATH1 using live Wingman play
#   make p2          -> capture screenshots for PATH2 using live Wingman play

.PHONY: team-report team-backfill fleet-check fleet-pull fleet-deploy fleet-backfill fleet-status install-fleet-timer
.PHONY: hooks upgrade-linux test-fast fsm hud-digits hud-digits-eval fast-pullout-lead size-ratchet session-report sr airspace-build trial-shares airspace grafana-check grafana grafana-ingest grafana-down leak-check leak-check-gate test test1 test2 docker-build docker-test docker-shell require-veda tp tp-full runtime-perf-csv-release runtime-perf-csv-preview runtime-perf-release runtime-perf-preview clean wrelease s d c t f n p squash q nb g updater r invite hud rounds clip launch-game wait-game setup-capture capture-frame find-game move-game-window undecorate-game-window debug-crops y newpaths p1 p2 p3 rr-path1 rr-validate-path1 rr-path1-gate rr-live-path1 rr-live-validate-path1 rr-live-path1-gate calibrate recalibrate calibrate-crop add-crops screenshot show ti preflight tree v frame launcher sessions finish install-launchers uninstall-launchers

PYTHON ?= python
HAS_UV := $(shell if command -v uv >/dev/null 2>&1; then echo 1; else echo 0; fi)
PYTEST_RUN := $(if $(filter 1,$(HAS_UV)),uv run --active pytest,$(PYTHON) -m pytest)
PYTHON_RUN := $(if $(filter 1,$(HAS_UV)),uv run --active python,$(PYTHON))
# Performance 008: cap glibc malloc arenas for every wingman run.
# The OCR pool runs 13 worker threads; glibc gives each its own arena, and
# freed blocks are returned to the arena rather than the OS. Measured
# 2026-08-21 over identical workloads (same n_ocr, same ocr_med):
#   default arenas   681 ->  4598 ->  7112 -> 10144 MB at 0/300/600/900 s
#   MALLOC_ARENA_MAX=2  684 ->  2453 ->  2637 ->  2545 MB  (plateau, memory returned)
# 2.5 GB is wingman's real footprint (13 thread-local EasyOCR readers);
# everything above it was arena fragmentation, not live data. Must be set
# before the process starts — glibc reads it at first malloc.
WINGMAN_ENV := MALLOC_ARENA_MAX=2
# Run the live loop below the desktop's priority. 13 OCR workers plus the
# game saturated a 20-core box (load 20.5 on 2026-08-28), which starved the
# GNOME compositor and produced "not responding" dialogs for VS Code. The
# tick has slack (1.5s tick, detect p50 0.25s per ADR 096), so wingman can
# afford to yield. Override with "make r WINGMAN_NICE=" to run unniced.
WINGMAN_NICE ?= nice -n 10
CAPTURE_PATH ?= PATH1

# ADR 099: the nested display lane. The game runs on its own rootful Xwayland,
# where it is the only client and so always focused, and whose root window is a
# real framebuffer XGetImage can read.
#
# The switch lives in wingman/config.yaml (nested.enabled), NOT here, so that
# the Makefile and wingman cannot disagree about the lane. `r`, `r1`, `r2` and
# `r3` therefore need no nested variant - they read the same config.
#
# Override for a single run without editing config:
#     make r NESTED=0       # force the on-screen lane
#     make r NESTED=1       # force the nested lane
NESTED      ?=
NESTED_FLAG  = $(if $(NESTED),--nested $(NESTED),)
# Recursively (lazily) expanded: only recipes that actually reference it pay the
# config read, so `make test` and friends are not slowed by it.
NESTED_ENV   = $(shell $(PYTHON_RUN) scripts/nested-display.py env $(NESTED_FLAG) 2>/dev/null)
WINGMAN_NESTED_ENV = $(if $(NESTED),WINGMAN_NESTED=$(NESTED),)
# Research 017: the prefix the game runs in, where it saves its own frame rate
# for each match (wingman/game_stats.py logs it as GAME STATS). Lazily expanded,
# so r1, r2 and r3's WINE_PREFIX reaches r's recipe.
WINGMAN_PREFIX_ENV = WINGMAN_WINE_PREFIX="$(WINE_PREFIX)"
# Real-game capture (make p1/p2/p3) must outlast a full mission cycle
# (~6 min lobby->battle->missiles empty->respawn->match end), not the ~24 s
# replay pacing the out-of-order deadline is derived from. The ADR 045
# presenter lane hardcodes its own 30 s and is unaffected.
CAPTURE_TIMEOUT_S ?= 600.0
# Own artifact path, NOT wingman.log: this target rm -f's its log before
# launching, and pointing it at the production filename silently deleted real
# session logs every time the gate ran (the 2026-07-30 sessions were lost this
# way before log rotation existed; rotation cannot defend against a pre-launch rm).
RR_PATH1_LOG ?= tests/test-output/runtime_replay.path1.log
RR_PATH1_ASSERTIONS ?= tests/test-output/replay_assertions.path1.json
RR_PATH1_INTENTS ?= tests/test-output/replay_action_intents.path1.json
RR_PATH1_REPORT ?= tests/test-output/replay_required_screenshots.path1.json
RR_PATH1_SUMMARY ?= tests/test-output/runtime_replay_validation.path1.json
RR_PATH1_CONFIG ?= tests/replay_paths/adr044_runtime_path1.yaml
RR_PATH1_NAME ?= PATH1_RUNTIME
RR_LIVE_PATH1_LOG ?= wingman_live.log
RR_LIVE_PATH1_CAPTURE_CONFIG ?= tests/replay_paths/adr045_live_path1.yaml
RR_LIVE_PATH1_NAME ?= PATH1_LIVE
RR_LIVE_PATH1_CAPTURE_DIR ?= tests/test-output/live_capture_path1
RR_LIVE_PATH1_CAPTURE_SUMMARY ?= tests/test-output/capture_summary.path1.live.json
RR_LIVE_PATH1_VALIDATION_SUMMARY ?= tests/test-output/runtime_live_validation.path1.json
RR_LIVE_PATH1_PRESENTER_LOG ?= tests/test-output/live_presenter.path1.log
RR_LIVE_PATH1_PRESENTER_GRACE_S ?= 8.0

# Coding standard gate (Research 006). Rules and rationale live in
# pyproject.toml [tool.ruff.lint]; this target is what make tp gates on.
#
# `ruff format` is deliberately NOT part of this gate yet. Research 006 step 3
# calls for applying it once as a dedicated, behaviour-free commit; until that
# lands, `make lint` would fail on formatting alone and hide real findings.
# Sequence: run `make format` on its own, review and commit that diff, then move
# `format-check` into `lint` below.
lint:
	uv run ruff check .
	@echo "PASS: ruff lint clean"

# HLDD 016 Part 3 (CR-018-11): opt in to the versioned pre-push hook, which runs
# `make lint` and `make test` before every push. `git push --no-verify` skips it;
# `git config --unset core.hooksPath` removes it.
hooks:
	git config core.hooksPath .githooks
	@echo "pre-push hook installed: make lint and make test run before every push (skip one with git push --no-verify)"

# Linux only: bring the venv up to date after a pull or an Ubuntu release upgrade
# (PyGObject build headers, stale venv, old gi bridge). Calls sudo for apt.
upgrade-linux:
	bash scripts/upgrade-linux.sh

# One-time (then routine) formatter pass — review the diff before committing.
format:
	uv run ruff format .

format-check:
	uv run ruff format --check .

# Validate host environment before first run (ADR 047)
preflight:
	@UMU_RUN="$(UMU_RUN)" PROTON_ROOT="$(PROTON_ROOT)" GAME_EXE="$(GAME_EXE)" $(PYTHON_RUN) tests/preflight.py

# Requirements gate (research 002 / ADR 066): validates the .sdoc documents and
# the @relation() source markers in wingman/. Exits 1 on any dangling relation
# in either direction. Fast (~4s), runs inside make tp.
reqs-gate:
	uv run strictdoc export . --formats=markdown --output-dir tests/test-output/strictdoc
	@echo "PASS: requirements + source traceability validated"

# Regenerate the committed markdown export beside the .sdoc sources.
reqs: reqs-gate
	cp tests/test-output/strictdoc/markdown/docs/requirements/*.md docs/requirements/
	@echo "docs/requirements markdown export refreshed"

# Generate HTML report for automated levels test
# ADR 100 follow-up: collect tests/ as a directory instead of naming every file.
# The hand-maintained list had drifted — 8 of 57 test files were unlisted, three
# of them red, including a guard added the same week it was written. Exclusions
# are the lanes that need a game, a real display, or real OCR and so have their
# own targets; a new test file is now picked up by default and has to be opted
# OUT deliberately rather than opted in and forgotten.
TEST_EXCLUDED_FILES := \
	tests/test_replay_integration_path1_path2.py \
	tests/test_stall_crops_ocr.py \
	tests/test_telemetry_corpus.py

# Runs on a private Xvfb like the gate lanes (scripts/gate-display.sh, ADR 153):
# the session-end key release in tests/conftest.py injects through XTest, which
# raises a portal dialog on the GNOME 50 session display.
# WINGMAN_GATE_DISPLAY=real runs the suite on the session display instead.
#
# --durations lists the slowest tests at the end of every run (CR-021-06; it
# replaces the Level 5 timing test, which could not fail).
test:
	. scripts/gate-display.sh; \
	$(PYTEST_RUN) tests/ $(addprefix --ignore=,$(TEST_EXCLUDED_FILES)) --durations=15 --html=tests/test-output/report.html --self-contained-html

# CR-021-01: the edit-and-run loop, for the minutes between edits. It deselects
# the `slow` tests (real EasyOCR), and tests/conftest.py gives every other test
# an EasyOCR with no model, so none loads one by accident. make test still runs
# everything and stays the gate before a push or a release.
test-fast:
	. scripts/gate-display.sh; \
	$(PYTEST_RUN) tests/ $(addprefix --ignore=,$(TEST_EXCLUDED_FILES)) -m "not slow" -q --durations=10

# Run region 33 OCR check for "lick to C" on continue screenshots
test1:
	$(PYTEST_RUN) tests/test_automated_levels.py -k level4_region33_contains_lick_to_c -q

# Run region 9 OCR check for "INCO" on INCOMING screenshots
test2:
	$(PYTEST_RUN) tests/test_automated_levels.py -k level4_region9_contains_inco -q

# Containerised test lane (Dockerfile). Without an X server, two tests in
# test_automated_levels.py fail on mss's "$DISPLAY not set", and without
# python3-tk collection aborts on tests/calibrate.py's tkinter import. The image
# supplies both, with Xvfb giving every run its own display, so the suite runs
# unchanged anywhere Docker runs. It also keeps test key injection off the
# operator's desktop (see _release_all_injectable_keys in tests/conftest.py).
#
#   make docker-test                          # make test, in the container
#   make docker-test DOCKER_CMD="make lint"   # any other target
#   make docker-shell                         # interactive shell, same setup
#
# The checkout is bind-mounted at /work, so the image rebuilds only when
# pyproject.toml, uv.lock or .python-version change, and results land in
# tests/test-output/ as usual. The untracked corpus (ADR 100 D7) comes along
# wherever it exists, so on veda the corpus-gated tests run instead of skipping.
# --user keeps files written into the mount owned by you rather than root;
# HOME=/tmp gives that uid a writable home, since the image has no user for it.
DOCKER       ?= docker
DOCKER_IMAGE ?= wingman-test
DOCKER_CMD   ?= make test
# e.g. --build-arg BASE_IMAGE=... when Docker Hub rate-limits you (see Dockerfile)
DOCKER_BUILD_ARGS ?=
# CA bundle for TLS-intercepting networks, handed to the build as a secret (see
# Dockerfile). Defaults to whatever the host already trusts via SSL_CERT_FILE,
# which is how Claude Code cloud sessions and most corporate setups expose it;
# empty on an ordinary machine, where the build needs none.
DOCKER_EXTRA_CA ?= $(wildcard $(SSL_CERT_FILE))
DOCKER_CA_FLAG   = --secret id=extra_ca,src=$(DOCKER_EXTRA_CA)
DOCKER_RUN    = $(DOCKER) run --rm -v "$(CURDIR)":/work -w /work \
                --user "$$(id -u):$$(id -g)" -e HOME=/tmp

docker-build:
	$(DOCKER) build $(if $(DOCKER_EXTRA_CA),$(DOCKER_CA_FLAG)) $(DOCKER_BUILD_ARGS) -t $(DOCKER_IMAGE) .

docker-test: docker-build
	$(DOCKER_RUN) $(DOCKER_IMAGE) $(DOCKER_CMD)

docker-shell: docker-build
	$(DOCKER_RUN) -it $(DOCKER_IMAGE) bash

# Performance reports are generated on veda only (ADR 100 D8): the history they
# read - docs/performance/release/ - is untracked and exists nowhere else, so
# these targets carry require-veda.

# Generate runtime aggregate CSV from release run_*.json
runtime-perf-csv-release: require-veda
	$(PYTHON_RUN) tests/runtime_performance_tracking.py --mode release --csv

# Generate runtime aggregate CSV from release + current run_*.json
runtime-perf-csv-preview: require-veda
	$(PYTHON_RUN) tests/runtime_performance_tracking.py --mode preview --csv

# Generate runtime release artifacts (release CSV + release chart)
runtime-perf-release: require-veda
	$(PYTHON_RUN) tests/runtime_performance_tracking.py --mode release --all

# Generate runtime preview artifacts (preview CSV + preview chart)
runtime-perf-preview: require-veda
	$(PYTHON_RUN) tests/runtime_performance_tracking.py --mode preview --all

# Preview performance trends including current uncommitted data
# Includes ADR044 PATH1 runtime replay gate and ADR045 live-screen gate.
# ADR 092: leak gate over the archived RESOURCE lines. Three outcomes, and
# INSUFFICIENT is never a pass — short sessions underread an accumulating defect
# roughly tenfold, so a green light from a 20-minute run retires the question
# while the defect is live.
#
#   exit 0 PASS   exit 1 FAIL   exit 2 INSUFFICIENT DATA
#
# tp warns on INSUFFICIENT and keeps going: it runs constantly and must stay
# usable without a recent soak. wrelease treats it as a failure, because
# shipping a build whose memory behaviour was never measured on a long session
# is exactly how the last leak shipped.
leak-check:
	@$(PYTHON_RUN) scripts/leak-check.py $(LEAK_ARGS)

leak-check-gate:
	@$(PYTHON_RUN) scripts/leak-check.py $(LEAK_ARGS); rc=$$?; \
	if [ $$rc -eq 1 ]; then \
		echo ""; echo "❌ LEAK GATE FAILED — see ADR 092 / Performance 008"; exit 1; \
	elif [ $$rc -eq 2 ]; then \
		echo ""; echo "⚠️  LEAK GATE: insufficient data — NOT a pass."; \
		echo "   Run a session of at least 1h before trusting a clean result."; \
	fi

# Research 013: renders the actual build_tree() output (config as loaded, no
# actuators, no live game) so "does the diagram in architecture.md match the
# code" is answerable by running something instead of re-reading both.
tree:
	@$(PYTHON_RUN) scripts/render-behavior-tree.py $(BT_ARGS)

# CR-018-14: the game FSM as Mermaid, generated from wingman/state.py, and the
# generated block in docs/architecture.md refreshed to match.
fsm:
	@$(PYTHON_RUN) scripts/render-fsm.py --write-doc

# ADR 225: the HUD digit templates (wingman/hud_digit_glyphs.py), rebuilt from the
# labelled telemetry corpus and the oldest HUD_DIGIT_FRAMES archived full frames
# under test_screenshots/corpus, labelled by the production EasyOCR. Then
# hud-digits-eval reads the newest HUD_DIGIT_EVAL frames both ways. Both need the
# untracked test_screenshots/ and run niced: EasyOCR is CPU-bound.
HUD_DIGIT_FRAMES ?= 250
HUD_DIGIT_EVAL ?= 150
hud-digits:
	nice -n 19 $(PYTHON_RUN) scripts/hud-digit-templates.py build --dir corpus --ocr-frames $(HUD_DIGIT_FRAMES)

hud-digits-eval:
	nice -n 19 $(PYTHON_RUN) scripts/hud-digit-templates.py evaluate --dir corpus --frames $(HUD_DIGIT_EVAL)

# ADR 230: the fast pull-out check's alarms against the live trigger's, before the
# crashes (scripts/fast-pullout-lead.py). Every log written with the check on
# (logs/*.log and wingman.log), or one: make fast-pullout-lead LOG=logs/<session>.log
fast-pullout-lead:
	$(PYTHON_RUN) scripts/fast-pullout-lead.py $(if $(LOG),$(LOG),)

# ADR 229/251: lower tests/size_ratchet.json and tests/controller_port.json to today's
# values after code shrinks. It never raises a ceiling or adds an entry. The tests fail
# on growth, and on a shrink not banked by this target in the same change (ADR 251 D5).
size-ratchet:
	@$(PYTHON_RUN) scripts/size-ratchet.py --lower

# The gate set both preview targets must run. Shared so the two cannot drift:
# tp-full is documented as "tp + the ADR037 real-OCR lane" (CLAUDE.md), and it
# had silently fallen behind — reqs-gate was missing, and leak-check-gate was
# added to tp alone, leaving the "full" gate weaker than the fast one. A single
# variable makes that class of mistake impossible rather than comment-enforced.
TP_GATES := lint test reqs-gate rr-path1-gate rr-live-path1-gate leak-check-gate

# ADR 100 D7: test_screenshots is no longer tracked in git — the corpus lives
# on veda only, and rr-path1-gate/rr-live-path1-gate/ocr read from it.
# ADR 100 D8: the performance release baseline is veda-only too, so every
# report target and wrelease carry this guard as well. Listed
# as the FIRST prerequisite so it fails before any of $(TP_GATES) runs;
# putting this check in tp's own recipe body would not help, since make runs
# prerequisites before a target's recipe regardless of where a check sits in
# that recipe.
require-veda:
	@if [ "$$(hostname)" != "veda" ]; then \
		echo "ERROR: this target needs data that lives only on veda - the"; \
		echo "test_screenshots corpus (ADR 100 D7) or the performance history"; \
		echo "and release baseline (ADR 100 D8). Refusing to run on host"; \
		echo "'$$(hostname)'. Use 'make test' for the portable, corpus-free gate."; \
		exit 1; \
	fi

tp: require-veda $(TP_GATES)
	@$(MAKE) runtime-perf-preview
	@echo ""
	@echo "✅ Performance preview complete (lint + test + ADR044/ADR045 runtime gates + runtime metrics)!"
	@echo "📊 Runtime preview: docs/performance/runtime-performance-trends.preview.html"
	@echo "📈 Runtime CSV: docs/performance/current/runtime-performance-preview.csv"
	@echo ""
	@echo "⚠️  Chart includes UNCOMMITTED data - run 'make wrelease' to commit and finalize"
	@echo "🖥️  Live-screen ADR045 lane included in this preview run"
	@echo ""

# Full preview including ADR037 PATH1/PATH2 real-OCR integration tests.
tp-full: require-veda $(TP_GATES) ocr
	@$(MAKE) runtime-perf-preview
	@echo ""
	@echo "✅ Full performance preview complete (test + ADR037 + ADR044/ADR045 runtime gates + runtime metrics)!"
	@echo "📊 Runtime preview: docs/performance/runtime-performance-trends.preview.html"
	@echo "📈 Runtime CSV: docs/performance/current/runtime-performance-preview.csv"
	@echo ""
	@echo "⚠️  Chart includes UNCOMMITTED data - run 'make wrelease' to commit and finalize"
	@echo "🧪 ADR037 PATH1/PATH2 OCR lane included in this full preview run"
	@echo "🖥️  Live-screen ADR045 lane included in this full preview run"
	@echo ""

# Clean test artifacts
# One-page report on a session log: engagements (PURSUIT/DIVE SUMMARY), acquisitions
# outside the old acquisition box, HUD-zone locks, weapon switches, deaths. Reads the log
# only. `make sr LOG=logs/wingman_<stamp>.log` for an archived session.
session-report:
	@$(PYTHON_RUN) scripts/session-report.py $(or $(LOG),wingman.log)

sr: session-report

# Design 017: the free-airspace record and its 3D scenes. `make airspace-build` rebuilds every
# arena's record from logs/*.log, its golden-path candidates (accept one with
# scripts/airspace-golden.py --accept ARENA:ID), then its .glb scene (test_screenshots/terrain/).
# `make airspace` serves the jet flying through the scene at http://127.0.0.1:8765/,
# following wingman.log; `LOG=logs/wingman_<stamp>.log` replays a session (SPEED=8, START=HH:MM).
# Both only read logs and terrain data, so they are safe beside a running session.
# ADR 211 and ADR 221: the adaptive trials' next shares (the start climb on crashes, ADR 172's
# resupply holdoff on score), from every session's stats file (scripts/trial-shares.py; writes
# nothing for a trial whose allocation is fixed).
# airspace-build runs it first because the ADR 202 loop runs airspace-build,
# detached, after every session, so a loop already running picks it up. A
# failure is printed and ignored, and the airspace rebuild still runs.
#
# Design 023: on a fleet peer both skip. A peer flies VEDA's shares and records, which
# `make fleet-deploy` carries; each host learning from its own half of the rounds would
# drift apart after one session. `fleet.py learns` fails only on a configured peer.
trial-shares:
	@if $(PYTHON_RUN) scripts/fleet.py learns; then \
	  $(PYTHON_RUN) scripts/trial-shares.py || echo "trial-shares: failed, ignored (ADR 211, ADR 221)"; \
	else echo "trial-shares: skipped on a fleet peer, which flies VEDA's shares (Design 023)"; fi

airspace-build: trial-shares
	@if ! $(PYTHON_RUN) scripts/fleet.py learns; then \
	  echo "airspace-build: skipped on a fleet peer, which flies VEDA's records (Design 023)"; \
	else \
	  $(PYTHON_RUN) scripts/airspace-record.py --with-live && \
	  $(PYTHON_RUN) scripts/airspace-golden.py --show 0 && \
	  for r in test_screenshots/terrain/content-*/*/*-airspace.npz; do \
	    $(PYTHON_RUN) test_screenshots/terrain/tools/export_scene.py $$r --html | grep -E "^wrote .*glb"; \
	  done; \
	fi

# Design 023: the fleet link between VEDA and its peers (scripts/fleet.py). Each target
# reads `fleet:` from wingman/config.yaml and config.local.yaml, and says so when it is off.
# `make r` runs the rest: VEDA pushes its tree at each session start and pulls when the loop
# ends; a peer applies VEDA's last push at each start and fills its outbox at each end.
fleet-check:
	@$(PYTHON_RUN) scripts/fleet.py check

fleet-pull: require-veda
	@$(PYTHON_RUN) scripts/fleet.py pull

fleet-deploy: require-veda
	@$(PYTHON_RUN) scripts/fleet.py deploy $(if $(HOST),--host $(HOST),)

fleet-backfill:
	@$(PYTHON_RUN) scripts/fleet.py backfill

fleet-status:
	@$(PYTHON_RUN) scripts/fleet.py status

install-fleet-timer: require-veda
	@$(PYTHON_RUN) scripts/fleet.py install-timer

# ADR 258: how a team's session went, from both seats' run files (scripts/team-report.py).
# It pulls the peers' finished sessions first (PULL=0 skips it), then reports on the latest
# team session, printed and written to docs/performance/current/team-report.md.
#   make team-report                        the latest, any team
#   make team-report TEAM=alpha             that team's latest
#   make team-report RUN=20261223_205610    the team session that wingman session is in
# team-backfill tags the rounds flown before ADR 258 off their logs; running it again is safe.
team-report: require-veda
	@if [ "$(PULL)" != "0" ]; then $(PYTHON_RUN) scripts/fleet.py pull \
	  || echo "team-report: the pull failed; reporting on what is already here"; fi
	@$(PYTHON_RUN) scripts/team-report.py report $(RUN) $(if $(TEAM),--team $(TEAM),)

team-backfill: require-veda
	@$(PYTHON_RUN) scripts/team-report.py backfill

airspace:
	@$(PYTHON_RUN) scripts/airspace-view.py $(if $(LOG),--replay $(LOG) --speed $(or $(SPEED),8) $(if $(START),--start $(START)))

# Design 018: the score dashboard, Grafana and Postgres in Docker, fed from the
# session stats files (scripts/round-scores.py). Both gates must pass before an
# image is pulled, a container started or a row written: the host is veda, and
# score_dashboard.enabled is on in wingman/config.local.yaml. grafana-down needs
# neither, so a stack can always be stopped; its volume (the rows) stays.
GRAFANA_COMPOSE := docker compose -f grafana/compose.yaml

grafana-check:
	@$(PYTHON_RUN) scripts/round-scores.py check
	@test -f grafana/.env || { echo "ERROR: grafana/.env is missing:" \
		"cp grafana/.env.example grafana/.env and set its three passwords"; exit 1; }

grafana: require-veda grafana-check
	$(GRAFANA_COMPOSE) up -d --wait
	@$(PYTHON_RUN) scripts/round-scores.py ingest
	@echo "Score dashboard: http://127.0.0.1:3001"

grafana-ingest: require-veda grafana-check
	@$(PYTHON_RUN) scripts/round-scores.py ingest

grafana-down:
	$(GRAFANA_COMPOSE) down

clean:
	rm -rf tests/test-output
	rm -f tests/test-output/*.png
	rm -rf test_screenshots

# Promote the runtime baseline, commit the version, then regenerate the runtime chart
# Assumes you've already updated the version in wingman/main.py and ran make tp.
# The runtime baseline in docs/performance/release/ is local to veda (ADR 100 D8):
# wrelease promotes current/ into it but never stages it.
# once you ran wrelease you can then run make p to push the commit with the new version to GitHub
wrelease: require-veda
	@echo "ADR 092 leak gate (release: insufficient data blocks too)…"
	@$(PYTHON_RUN) scripts/leak-check.py $(LEAK_ARGS); rc=$$?; \
	if [ $$rc -ne 0 ]; then \
		echo ""; \
		if [ $$rc -eq 2 ]; then \
			echo "❌ Refusing to release: memory behaviour has never been measured"; \
			echo "   on a qualifying session. Run one of at least 1h (ADR 092)."; \
		else \
			echo "❌ Refusing to release: the leak gate failed (ADR 092)."; \
		fi; \
		exit 1; \
	fi
	@count=$$(ls docs/performance/current/run_*.json 2>/dev/null | wc -l); \
	if [ "$$count" -lt 5 ]; then \
		echo "WARNING: only $$count session(s) in docs/performance/current/ — recommended minimum is 5."; \
		printf "Release anyway with thin baseline? [y/N] "; \
		read answer; \
		if [ "$$answer" != "y" ] && [ "$$answer" != "Y" ]; then \
			echo "Aborted. Run more sessions, then retry."; \
			exit 1; \
		fi; \
	fi
	git add wingman/main.py
	mkdir -p docs/performance/release
	cp docs/performance/current/run_*.json docs/performance/release/ 2>/dev/null; true
	rm -f docs/performance/current/run_*.json
	version=$$(sed -n 's/^WINGMAN_VERSION = "\([^"]*\)"/\1/p' wingman/main.py); \
	details=$$(sed -n 's/^WINGMAN_VERSION_DETAILS = "\([^"]*\)"/\1/p' wingman/main.py); \
	test -n "$$version" || (echo "Could not parse WINGMAN_VERSION from wingman/main.py" && exit 1); \
	test -n "$$details" || (echo "Could not parse WINGMAN_VERSION_DETAILS from wingman/main.py" && exit 1); \
	git diff --cached --quiet && echo "No staged changes to commit" || git commit -m "v$${version}: $${details}"
	@$(MAKE) runtime-perf-release
	@echo ""
	@echo "✅ Version committed and charts updated!"
	@echo ""

# Git helpers
s:
	git status

d:
	git diff

c:
	git add .
	git commit -am "clean up"

t:
	git add .
	git commit -am "temporary commit"

f:
	git add .
	git commit --fixup HEAD

n:
	git add .
	git commit -am "new feature"

# Capture extra words after 'p' as the commit message (e.g. make p "my message").
# .DEFAULT absorbs the extra goal at execution time, avoiding eval which parses
# the string as makefile syntax and breaks on words like "include" or "define".
ifeq ($(firstword $(MAKECMDGOALS)),p)
  _P_MSG := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  ifneq ($(_P_MSG),)
.DEFAULT:
	@:
  endif
endif

p:
	git add .
	git commit -am "$(if $(_P_MSG),$(_P_MSG),wip)"
	git push

squash:
	git rebase -i --autosquash origin/main

q:
	git pull

# Start a new branch from the remote main (e.g. make nb terrain-map). The repo
# squash-merges, so a branch cut from an already-merged branch conflicts with
# main in every file both touched (PR #82). --no-track leaves the new branch
# without an upstream, so the first push creates origin/<name> instead of
# pointing at main. The name is captured the same way as the message for 'p'.
ifeq ($(firstword $(MAKECMDGOALS)),nb)
  _NB_NAME := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  ifneq ($(_NB_NAME),)
.DEFAULT:
	@:
  endif
endif

# The name is also a make goal, so a name that matches a target (test1, clean)
# would run that target next. The grep refuses those before git does anything.
nb:
	@test -n "$(_NB_NAME)" || { echo "usage: make nb <branch-name>"; exit 1; }
	@! grep -qE '^([^#[:space:]:=][^#:=]* )?$(_NB_NAME)( [^:=]*)?:([^=]|$$)' $(firstword $(MAKEFILE_LIST)) || \
		{ echo "make nb: '$(_NB_NAME)' is also a make target and would run next. Pick another name."; exit 1; }
	git fetch origin
	git switch -c "$(_NB_NAME)" --no-track origin/main



# On Linux (Wayland): auto-launch MetalStorm and set up PipeWire capture before running.
# On Windows: just run Wingman (game is started separately).
UNAME_S := $(shell uname -s 2>/dev/null || echo Windows)

ifeq ($(UNAME_S),Linux)
GAME_LAUNCH_DEPS := nested-setup launch-game wait-game nested-focus
# The tag of the prefix `make r` flies. It goes ahead of WINGMAN_ENV in r's recipe,
# so the WINGMAN_ACCOUNT that r2 to r4 add wins; r1 clears it.
WINGMAN_ACCOUNT_ENV := WINGMAN_ACCOUNT=acct1
else
GAME_LAUNCH_DEPS :=
endif

# Design 012: "make r v" (also r1, r2, r3, which chain through r below)
# opts into recording a session video + BT JSONL trace. `v` is a real,
# no-op target purely so GNU Make accepts it as a second goal on the
# command line — without a rule for it, "make r v" fails with "No rule to
# make target 'v'". Plain "make r" is unaffected either way.
v:
	@:

RECORD_FLAG = $(if $(filter v,$(MAKECMDGOALS)),--record-session,)

# Launch MetalStorm without starting Wingman (Linux: launch-game + wait-game; Windows: no-op).
g: $(GAME_LAUNCH_DEPS)

# Update MetalStorm through Heroic's bundled Legendary client. This is the same
# updater Heroic runs after clicking Play, without requiring GUI automation.
HEROIC_FLATPAK ?= com.heroicgameslauncher.hgl
HEROIC_LEGENDARY ?= /app/bin/heroic/resources/app.asar.unpacked/build/bin/x64/linux/legendary
HEROIC_LEGENDARY_CONFIG ?= $(HOME)/.var/app/com.heroicgameslauncher.hgl/config/heroic/legendaryConfig/legendary
METALSTORM_APP_ID ?= 8b6a0e1413744785a43c9f9f9547b4d6
ifeq ($(UNAME_S),Linux)
update:
	@if ! command -v flatpak >/dev/null 2>&1; then \
	  echo "ERROR: flatpak is required to update MetalStorm through Heroic."; \
	  exit 1; \
	 fi
	@_p=Metalstorm; \
	 if pgrep -f "$${_p}.exe" >/dev/null 2>&1; then \
	   echo "ERROR: MetalStorm is running; close it before updating."; \
	   exit 1; \
	 fi
	@echo "Updating MetalStorm through Heroic..."
	@flatpak run --env=LEGENDARY_CONFIG_PATH="$(HEROIC_LEGENDARY_CONFIG)" \
	  --command="$(HEROIC_LEGENDARY)" "$(HEROIC_FLATPAK)" \
	  update "$(METALSTORM_APP_ID)" --update-only --skip-dlcs --yes
else
update:
	@echo "ERROR: make update is supported on Linux only."; exit 1
endif

# Design 018 Phase 2: once wingman exits, its session's rounds go into the score
# dashboard (scripts/round-scores.py after-session). Silent unless the host is
# veda, score_dashboard.enabled is on and the stack is up; a failed ingest is
# printed and ignored, and the recipe keeps wingman's exit status. r1 to r3 run
# this recipe too. On exit 75 wingman has already run it, before the ADR 202
# wait, so a stop or crash during the wait cannot lose the session's rounds.
#
# Design 017: after every session the free-airspace records and their 3D scenes are
# rebuilt (`make airspace-build`), detached at low priority so the relaunch does not wait;
# the output goes to test_screenshots/terrain/airspace-after-session.txt.
#
# ADR 202, ADR 260: wingman exits 75 once it has closed the game and waited, after
# session_cycle's rounds or after a guard, a startup stall or a crash ended the
# session (at most three of those in two hours). The loop then runs the game launch
# steps again, for the same prefix, and starts wingman again. Any other exit ends
# the loop: 'z' of the operator's own, Ctrl-C, SIGTERM, a failure that left the game
# open.
# CYCLE_MAKE, not $(MAKE): a recipe line naming $(MAKE) runs even under make -n,
# and this recipe is one line, so `make -n r3` started wingman (2026-11-23).
CYCLE_MAKE := $(MAKE)

# ADR 273: session-start comes before the game launch, so a peer opens the game with the
# code VEDA last pushed, and a pushed fix reaches a machine whose game does not open. The
# first launch goes through a sub-make too, which reads the Makefile that came with it.
r:
	status=75; first=1; \
	while [ $$status -eq 75 ]; do \
	  if [ $$first -eq 0 ]; then \
	    echo "Session cycle (ADR 202): relaunching MetalStorm and wingman"; \
	  fi; \
	  first=0; \
	  $(PYTHON_RUN) scripts/fleet.py session-start || true; \
	  $(if $(GAME_LAUNCH_DEPS),$(CYCLE_MAKE) --no-print-directory $(GAME_LAUNCH_DEPS) WINE_PREFIX="$(WINE_PREFIX)",true) \
	    || { status=$$?; echo "The game launch failed ($$status); wingman was not started"; break; }; \
	  $(WINGMAN_ACCOUNT_ENV) $(WINGMAN_ENV) $(WINGMAN_NESTED_ENV) $(WINGMAN_PREFIX_ENV) $(WINGMAN_NICE) $(PYTHON_RUN) -m wingman.main --log-file wingman.log $(RECORD_FLAG); \
	  status=$$?; \
	  $(PYTHON_RUN) scripts/fleet.py session-end --status $$status || true; \
	  if [ $$status -ne 75 ]; then $(PYTHON_RUN) scripts/round-scores.py after-session; fi; \
	  if [ -d test_screenshots/terrain ]; then ( nice -n 15 $(CYCLE_MAKE) --no-print-directory airspace-build \
	    > test_screenshots/terrain/airspace-after-session.txt 2>&1 & ); fi; \
	done; \
	exit $$status

invite:
	$(PYTHON_RUN) scripts/toggle-invite.py $(if $(CONFIG),--config "$(CONFIG)",)

# hud.write_live_png in config.local.yaml; the next wingman launch reads it.
hud:
	$(PYTHON_RUN) scripts/toggle-hud.py $(if $(CONFIG),--config "$(CONFIG)",)

# ADR 202: how many rounds a session flies before the game restarts, written to
# config.local.yaml for this machine (`make rounds 30`). The next session reads it,
# the `make r` loop's relaunch included. The number is captured as 'p' captures its
# message; a word that is not a number fails here, before make reaches it as a goal.
ifeq ($(firstword $(MAKECMDGOALS)),rounds)
  _ROUNDS := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
  ifneq ($(_ROUNDS),)
.DEFAULT:
	@:
  endif
endif

rounds:
	@$(PYTHON_RUN) scripts/set-rounds.py $(_ROUNDS) $(if $(CONFIG),--config "$(CONFIG)",)

# The game's display has its own clipboard (ADR 099), so desktop Ctrl-C never
# reaches it. This puts TEXT there for Ctrl-V in the game (Job Aid 013).
#   make clip TEXT='🄼🄾🄱🄸🅄🅂3'          # 15 min; SECONDS=60 for less
clip:
	@test -n "$(TEXT)" || { echo "usage: make clip TEXT='...'"; exit 2; }
	@$(NESTED_ENV) $(PYTHON_RUN) scripts/nested-clipboard.py "$(TEXT)" \
	  $(if $(SECONDS),--seconds $(SECONDS),)

# ---------------------------------------------------------------------------
# Per-account run targets (Research 005)
#
# One Wine prefix per account, one shared GAME_EXE. The game's session lives in
# the prefix registry (Software\\Starform\\Metalstorm holds auth_token,
# selectedAccountId and generatedDeviceIdentifier), so a prefix IS an account.
# launch-game kills any running instance first, so switching accounts is just
# running the other target.
#
# WINGMAN_ACCOUNT tags run_*.json / run_*_stats.json so accounts at different
# progression never silently share a performance baseline.
#
# ONE-TIME BOOTSTRAP per account, before its first `make rN`: Job Aid 014.
#   1. make g WINE_PREFIX=$(HOME)/Games/Heroic/Prefixes/Metalstorm-acctN
#      Proton builds the prefix fresh. Quit from inside the game, no login.
#   2. make gN — virtual desktop and settings copy, then log in and quit.
#   3. make rN.
# Never cp -a another prefix: a real copy carries that account's login and
# device id (checked 2026-10-11; Research 005's cp -a recipe is wrong). To fly one
# account on a second machine, `make share-login` below moves its login alone.
#
# The target's number is the call sign's number (operator, 2026-10-31), but for Dan. The login
# and the tag belong to the prefix, so a tag keeps naming one pilot in the history:
#   r, g    MOBIUS0  Metalstorm-acct1  tag acct1
#   r1, g1  MOBIUS1  Metalstorm        no tag
#   r2, g2  MOBIUS2  Metalstorm-acct2  tag acct2
#   r3, g3  MOBIUS3  Metalstorm-acct3  tag acct3
#   r4, g4  Dan      Metalstorm-acct4  tag acct4
MAIN_PREFIX  ?= $(HOME)/Games/Heroic/Prefixes/Metalstorm
ACCT1_PREFIX ?= $(HOME)/Games/Heroic/Prefixes/Metalstorm-acct1
ACCT2_PREFIX ?= $(HOME)/Games/Heroic/Prefixes/Metalstorm-acct2
ACCT3_PREFIX ?= $(HOME)/Games/Heroic/Prefixes/Metalstorm-acct3
ACCT4_PREFIX ?= $(HOME)/Games/Heroic/Prefixes/Metalstorm-acct4

# Proton's prefix update (wineboot) on first launch of a COPIED prefix resets
# Wine-owned registry keys while leaving app keys intact, so a cp -a prefix
# loses its virtual desktop and launches true-fullscreen — which breaks the
# capture region, game_window_offset, and every calibrated crop. Idempotent, so
# it is a dependency of every per-account launch rather than a manual step.
VIRTUAL_DESKTOP_SIZE ?= 1920x1200

# Copy settings + keybindings from the main prefix into a per-account prefix,
# WITHOUT copying identity (ADR 052 Open Question 3). launch-game does this
# before every launch of an account prefix (sync-account-settings), so g, g1, g2
# and g3 fly the same bindings and settings: change one under `make g1` (the main
# prefix) and each account picks it up at its next launch. A change made inside an account is
# replaced at that account's next launch.
#   make sync-settings-1 DRY=--dry-run   # list what would be copied to acct1
#   make sync-settings-1                 # copy now, without launching
SETTINGS_SRC_PREFIX ?= $(HOME)/Games/Heroic/Prefixes/Metalstorm

# A prerequisite of launch-game, after stop-game: wineserver writes user.reg from
# memory when it saves, so a copy made while the old game is up is lost. Does
# nothing for the main prefix, and never fails a launch (--launch-step).
sync-account-settings:
	@$(PYTHON_RUN) scripts/sync-metalstorm-settings.py \
	  "$(SETTINGS_SRC_PREFIX)" "$(WINE_PREFIX)" --launch-step

sync-settings-1:
	@$(PYTHON_RUN) scripts/sync-metalstorm-settings.py \
	  "$(SETTINGS_SRC_PREFIX)" "$(ACCT1_PREFIX)" $(DRY)

sync-settings-2:
	@$(PYTHON_RUN) scripts/sync-metalstorm-settings.py \
	  "$(SETTINGS_SRC_PREFIX)" "$(ACCT2_PREFIX)" $(DRY)

sync-settings-3:
	@$(PYTHON_RUN) scripts/sync-metalstorm-settings.py \
	  "$(SETTINGS_SRC_PREFIX)" "$(ACCT3_PREFIX)" $(DRY)

sync-settings-4:
	@$(PYTHON_RUN) scripts/sync-metalstorm-settings.py \
	  "$(SETTINGS_SRC_PREFIX)" "$(ACCT4_PREFIX)" $(DRY)

# A new machine's game folders from this one, over the fleet's ssh login (Job Aid 014, 015).
# The game must have started once in the peer's folder and be closed there.
#   make share-settings HOST=<name>               # main prefix: settings and bindings, no login
#   make share-login ACCOUNT=acct3 HOST=<name>    # that account's login; never replaces another's
#   ... DRY=--dry-run                             # list only, and send no value
share-settings:
	@$(PYTHON_RUN) scripts/share-game-folder.py settings --host "$(HOST)" $(DRY)

share-login:
	@$(PYTHON_RUN) scripts/share-game-folder.py login --account "$(ACCOUNT)" --host "$(HOST)" $(DRY)

# Keybindings under version control (scripts/metalstorm-keybindings.reg), so a
# second PC flies VEDA's bindings. Controls only — no volumes, resolution or
# identity. Close the game first: it writes its bindings to disk when it quits.
#   make export-keybindings               # on VEDA: game -> repo, then commit the .reg
#   make deploy-keybindings DRY=--dry-run # on the other PC: list what would change
#   make deploy-keybindings               # repo -> game (Linux: main prefix; Windows: reg import)
# Account prefixes pick the bindings up from the main prefix at their next launch.
KEYBINDINGS_PREFIX ?= $(SETTINGS_SRC_PREFIX)

export-keybindings:
	@$(PYTHON_RUN) scripts/metalstorm-keybindings.py export "$(KEYBINDINGS_PREFIX)"

deploy-keybindings:
	@$(PYTHON_RUN) scripts/metalstorm-keybindings.py deploy "$(KEYBINDINGS_PREFIX)" $(DRY)

# Does an X11 focus guard work on this Wayland session? Run this, then alt-tab
# between the game and another window for the duration. See scripts/focus-probe.py.
focus-probe:
	$(PYTHON_RUN) scripts/focus-probe.py --seconds $(or $(SECONDS),120) --out focus-probe.log

# Same probe, armed alongside a live run: it waits for the game to appear, then
# samples while r1 holds the foreground. One terminal, not two.
r1-probe:
	@nohup $(PYTHON_RUN) scripts/focus-probe.py --wait-for-game 300 \
	  --seconds $(or $(SECONDS),120) --out focus-probe.log > focus-probe.out 2>&1 &
	@echo "focus probe armed — sampling starts when the game window appears."
	@echo "ALT-TAB between the game and another window while it runs."
	@echo "Results: focus-probe.log"
	@$(MAKE) r1

# Can wingman deliver keys to the game while another window has focus? ADR 098
# only suppresses injection on alt-tab; this asks whether XSendEvent can address
# the game window directly so the behaviour tree keeps flying instead. Start the
# game first, then alt-tab away when the probe tells you to and WATCH THE GAME.
# Did the boundary turn actually gain range? ADR 106's crossings-per-mission is
# too coarse to answer it — an 11h soak yields ~15 crossings against ~170 turn
# outcomes. Judge a soak with this, not with the ADR 106 row.
#   make turn-outcome LOG=logs/<session>.log
turn-outcome:
	$(PYTHON_RUN) scripts/turn-outcome.py $(or $(LOG),wingman.log)

# HLDD 005's SELECT[shadow]/PITCH[shadow] evidence, summed across every
# session (both shadow logs are rate-limited, so a raw grep -c under-reports
# past the 10th occurrence — this reads each line's own "(N so far)" instead).
#   make shadow-report                   # logs/*.log + wingman.log
#   make shadow-report LOG=logs/<session>.log
shadow-report:
	$(PYTHON_RUN) scripts/shadow-report.py $(if $(LOG),$(LOG),)

# Design 012: make frame VIDEO=logs/session_<run_id>.mp4 AT=1842.3 [OUT=/tmp/frame.png]
frame:
	$(PYTHON_RUN) scripts/extract-frame.py --video "$(VIDEO)" --at "$(AT)" --out "$(or $(OUT),/tmp/frame.png)"

sendevent-probe:
	$(PYTHON_RUN) scripts/sendevent-probe.py --wait-for-game $(or $(WAIT),60) \
	  --key $(or $(KEY),p) --dwell $(or $(DWELL),4) --out sendevent-probe.log

ensure-virtual-desktop:
	@$(PYTHON_RUN) scripts/ensure-virtual-desktop.py \
	  "$(WINE_PREFIX)" "$(VIRTUAL_DESKTOP_SIZE)"

g1: WINE_PREFIX := $(MAIN_PREFIX)
g1: ensure-virtual-desktop g
g2: WINE_PREFIX := $(ACCT2_PREFIX)
g2: ensure-virtual-desktop g
g3: WINE_PREFIX := $(ACCT3_PREFIX)
g3: ensure-virtual-desktop g
g4: WINE_PREFIX := $(ACCT4_PREFIX)
g4: ensure-virtual-desktop g

r1: WINE_PREFIX := $(MAIN_PREFIX)
r1: WINGMAN_ACCOUNT_ENV :=
r1: ensure-virtual-desktop r
r2: WINE_PREFIX := $(ACCT2_PREFIX)
r2: WINGMAN_ENV += WINGMAN_ACCOUNT=acct2
r2: ensure-virtual-desktop r
r3: WINE_PREFIX := $(ACCT3_PREFIX)
r3: WINGMAN_ENV += WINGMAN_ACCOUNT=acct3
r3: ensure-virtual-desktop r
r4: WINE_PREFIX := $(ACCT4_PREFIX)
r4: WINGMAN_ENV += WINGMAN_ACCOUNT=acct4
r4: r4-host ensure-virtual-desktop r

# R4 is available on VEDA and Impulse only (operator, 2026-12-26): ONLY_ON in
# wingman/machine_state.py, which the launcher and the teams read. First, so a refusal
# stops no running game.
r4-host:
	@case "$$(hostname)" in veda|impulse) ;; *) \
		echo "ERROR: R4 flies on veda and impulse only, and this is '$$(hostname)'"; exit 1 ;; \
	esac

# ADR 256: a team's seats from one command: `make alpha` (r and r3), `make
# bravo` (r1 and r2), `make charlie` (r4 and r3), `make delta` (r, r2 and r3) or `make
# epsilon` (r1, r4 and r3), the last two one seat a machine (ADR 267), the leader's
# target first, as teams.roster in
# wingman/config.local.yaml seats them. scripts/team.py checks every machine and
# refuses while a session runs on any; deploys this tree to each member's
# fleet peer (DEPLOY=0 skips it); starts the member there in the systemd
# user unit wingman-<target>; and prints the leader's target, which then flies
# here in the foreground as its own target would, ADR 202 loop included.
# WINGMAN_TEAM tells each seat its team, since acct3 is the member of several; by hand,
# `make r3 WINGMAN_TEAM=charlie` does the same. A plain `make rN` names no team, so it
# flies solo and invites nobody (D13).
# HOST= names the peer of a team of two whose roster names none; `make alpha
# v` records the leader's session. CYCLE_MAKE, not $(MAKE): under `make -n
# alpha` neither team.py nor the leader runs (see r above).
alpha bravo charlie delta epsilon:
	@leader=$$($(PYTHON_RUN) scripts/team.py start $@ $(if $(HOST),--host $(HOST),) $(if $(filter 0,$(DEPLOY)),--no-deploy,)) || exit $$?; \
	exec $(CYCLE_MAKE) --no-print-directory $$leader WINGMAN_TEAM=$@ $(filter v,$(MAKECMDGOALS))

# Design 024, ADR 268: the window that starts every team and pilot, and what each machine
# flies as text. install-launchers puts the window's one icon in the applications menu, on the
# Desktop and in the dash, and removes the nine it replaces (ADR 244).
launcher:
	@scripts/wingman-launcher.sh

sessions:
	@$(PYTHON_RUN) scripts/session-ctl.py status

finish:
	@$(PYTHON_RUN) scripts/session-ctl.py finish $(if $(TEAM),--team "$(TEAM)",) $(if $(HOST),--host "$(HOST)",)

install-launchers:
	@scripts/install-launchers.sh install --desktop --pin

uninstall-launchers:
	@scripts/install-launchers.sh uninstall

# --- ADR 099 nested display lane --------------------------------------------
# nested-setup and nested-focus are unconditional prerequisites of every run
# target and are NO-OPS when nested.enabled is false, so the on-screen lane is
# unaffected.
#
# They deliberately run WITHOUT $(NESTED_ENV): Xwayland is itself a Wayland
# client and needs the operator's WAYLAND_DISPLAY to attach its root window to.
# Stripping it is correct for the game (it stops Wine choosing winewayland.drv
# and bypassing the nested display) and fatal here.
nested-setup:
	@$(PYTHON_RUN) scripts/nested-display.py setup $(NESTED_FLAG)

nested-focus:
	@$(PYTHON_RUN) scripts/nested-display.py focus $(NESTED_FLAG)

nested-status:
	@$(PYTHON_RUN) scripts/nested-display.py status

nested-stop:
	@$(PYTHON_RUN) scripts/nested-display.py stop

.PHONY: g1 g2 g3 g4 r1 r2 r3 r4 r4-host alpha bravo charlie delta epsilon ensure-virtual-desktop sync-settings-1 sync-settings-2 sync-settings-3 sync-settings-4 sync-account-settings share-settings share-login export-keybindings deploy-keybindingsstop-game nested-setup nested-focus nested-status nested-stop

# Launch MetalStorm via umu-run + GE-Proton (no Heroic UI click needed).
# Always kills any stale instance and relaunches fresh so the window comes to front.
# NOTE: pattern split via shell variable — literal "Metalstorm.exe" never appears in the
# recipe shell's cmdline, so pkill cannot match and kill the recipe shell itself.
#
# PROTON_ROOT: the first build in PROTON_CANDIDATES that Heroic installed (it has
# a toolmanifest.vdf), else the first candidate, so the error names the default.
# Heroic installs GE-Proton-latest on Veda and Proton-CachyOS-latest on Impulse.
# A GNOME launcher does not read ~/.bashrc, so a PROTON_ROOT exported there
# reaches `make r` from a terminal but not from the launcher (ADR 244 D5).
# An explicit PROTON_ROOT, from the environment or the command line, still wins.
HEROIC_PROTON_DIR ?= $(HOME)/.var/app/com.heroicgameslauncher.hgl/config/heroic/tools/proton
PROTON_CANDIDATES ?= GE-Proton-latest Proton-CachyOS-latest
PROTON_ROOT    ?= $(or $(firstword $(foreach p,$(PROTON_CANDIDATES),$(patsubst %/toolmanifest.vdf,%,$(wildcard $(HEROIC_PROTON_DIR)/$(p)/toolmanifest.vdf)))),$(HEROIC_PROTON_DIR)/$(firstword $(PROTON_CANDIDATES)))
WINE_PREFIX    ?= $(ACCT1_PREFIX)
GAME_EXE      ?= $(HOME)/Games/Heroic/Metalstorm/Metalstorm.exe
UMU_RUN        ?= $(HOME)/.local/bin/umu-run
# Extra Unity player args, e.g. GAME_ARGS=-force-d3d11 to work around a
# graphics-backend crash on some GPUs. Empty by default — no effect unless set.
GAME_ARGS      ?=
# umu-launcher checks Valve's runtime server on every launch and downloads the
# whole Steam runtime (195 MB) inside the launch when the server names a version
# the installed one does not list. wait-game allows the window 20 s, so the
# launch fails. 2026-10-05 10:33: the server's VERSION.txt named an older build
# than its own archive, so every launch downloaded, and that download failed its
# digest. 0 launches on the installed runtime and never asks; a first install is
# not affected. `make r UMU_RUNTIME_UPDATE=1` lets umu update again.
UMU_RUNTIME_UPDATE ?= 0
stop-game:
	@_p=Metalstorm; \
	 if pgrep -f "$${_p}.exe" > /dev/null 2>&1; then \
	   echo "MetalStorm running — stopping before fresh launch…"; \
	   pkill -f "$${_p}.exe" 2>/dev/null || true; \
	   sleep 5; \
	 fi

# Refuses an invalid PROTON_ROOT before umu-run starts: umu-run would exit at
# once, and the nested display would stay black until wait-game gave up (ADR 244 D5).
# The PID file lets wait-game notice umu-run exiting before the game starts.
launch-game: stop-game sync-account-settings
	@rm -f /tmp/wingman-game-prerunning /tmp/wingman-game-launch.pid
	@if [ ! -f "$(PROTON_ROOT)/toolmanifest.vdf" ]; then \
	   echo "ERROR: PROTON_ROOT is not a Proton build (no toolmanifest.vdf): $(PROTON_ROOT)"; \
	   echo "       Installed under $(HEROIC_PROTON_DIR):"; \
	   ls -1 "$(HEROIC_PROTON_DIR)" 2>/dev/null | sed 's/^/         /' || true; \
	   echo "       Set PROTON_ROOT, or add the build to PROTON_CANDIDATES (ADR 244 D5)."; \
	   echo "Closing the nested display it would have been hosted on (ADR 105)…"; \
	   $(PYTHON_RUN) scripts/nested-display.py stop || true; \
	   exit 1; \
	 fi
	@$(NESTED_ENV) GAMEID=umu-0 PROTONPATH="$(PROTON_ROOT)" WINEPREFIX="$(WINE_PREFIX)" \
	  UMU_RUNTIME_UPDATE="$(UMU_RUNTIME_UPDATE)" \
	  "$(UMU_RUN)" "$(GAME_EXE)" $(GAME_ARGS) > /tmp/wingman-game-launch.log 2>&1 & \
	echo $$! > /tmp/wingman-game-launch.pid; \
	echo "MetalStorm launching via umu-run with $(notdir $(PROTON_ROOT)) (log: /tmp/wingman-game-launch.log)"

# Poll until MetalStorm.exe is alive, then wait for the lobby.
# 60 s covers slow loading; Wingman also retries detection continuously.
#
# Matches the process NAME (pgrep -x, no -f), as game_shutdown.find_game_pids
# does. umu-run and its Proton wrappers carry Metalstorm.exe in their command
# lines, so `pgrep -f` found umu-run itself and reported the game started even
# when umu-run was about to crash (ADR 244 D5). Exit 3 from the poll means
# umu-run exited first; the launch log's tail is printed because a GNOME
# launcher has no terminal, and this output goes to the user journal.
GAME_WAIT_TIMEOUT_S ?= 120
GAME_LOBBY_WAIT_S   ?= 20
wait-game:
	@echo "Waiting for Metalstorm.exe process (timeout $(GAME_WAIT_TIMEOUT_S) s)…"
	@timeout $(GAME_WAIT_TIMEOUT_S) bash -c \
	  'launcher=$$(cat /tmp/wingman-game-launch.pid 2>/dev/null); \
	   until pgrep -x Metalstorm.exe > /dev/null 2>&1; do \
	     if [ -n "$$launcher" ] && ! kill -0 "$$launcher" 2>/dev/null; then exit 3; fi; \
	     sleep 2; \
	   done' \
	  || { rc=$$?; \
	       if [ $$rc -eq 3 ]; then echo "ERROR: umu-run exited before Metalstorm.exe started"; \
	       else echo "ERROR: Metalstorm.exe not found after $(GAME_WAIT_TIMEOUT_S) s"; fi; \
	       echo "       launch log: /tmp/wingman-game-launch.log"; \
	       tail -n 5 /tmp/wingman-game-launch.log 2>/dev/null | sed 's/^/         /' || true; \
	       echo "Closing the nested display it would have been hosted on (ADR 105)…"; \
	       $(PYTHON_RUN) scripts/nested-display.py stop || true; \
	       exit 1; }
	@echo "Metalstorm.exe detected — waiting $(GAME_LOBBY_WAIT_S) s for game window to appear…"
	@$(MAKE) undecorate-game-window NESTED_ENV="$(NESTED_ENV)" GAME_WINDOW_WAIT_S="$(GAME_LOBBY_WAIT_S)" \
	  || { echo "ERROR: game window never appeared after $(GAME_LOBBY_WAIT_S) s — the launch did not complete"; \
	       echo "       launch log: /tmp/wingman-game-launch.log"; \
	       $(PYTHON_RUN) -c 'from wingman.game_shutdown import close_game; close_game()'; \
	       echo "Closing the nested display it would have been hosted on (ADR 105)…"; \
	       $(PYTHON_RUN) scripts/nested-display.py stop || true; \
	       exit 1; }

# Capture one native-resolution frame via PipeWire and save to /tmp/wingman_native.png.
# Run with the game on screen to verify the window capture region.
capture-frame:
	$(PYTHON_RUN) wingman/capture_frame_debug.py

# Capture one frame and save each configured crop as /tmp/wingman_crop_<NAME>.png.
# Also saves /tmp/wingman_full_annotated.png with all crop rectangles drawn.
# Run with MetalStorm at the lobby to verify crop alignment.
debug-crops:
	$(PYTHON_RUN) wingman/debug_crops.py

# Reposition the Wine virtual desktop window via X11 ConfigureWindow (no interactive
# drag). Do NOT move this window by dragging its title bar — that has caused full
# desktop freezes on GNOME Wayland requiring a hard power-cycle. See ADR 054.
# Usage: make move-game-window X=100 Y=100
move-game-window:
	$(PYTHON_RUN) -m wingman.move_game_window --x $(X) --y $(Y)

# Strip the Wine virtual desktop window's title bar so there is no drag handle to
# grab — eliminates the interactive-drag freeze vector at the source. Run
# automatically by wait-game on every `make r`. See ADR 054.
#
# Deliberately propagates a real failure here (no `|| true`): "window not
# found" doesn't just mean the cosmetic undecorate step was skipped, it means
# the launch itself never produced a window — wait-game's own caller relies
# on this exit code to know the difference and clean up the nested display it
# started, the same way it already does for "Metalstorm.exe never started"
# (2026-09-18: swallowing this here left an orphaned, wedged :3 that then
# blocked every subsequent launch attempt, `make` and manual alike, until
# manually SIGKILLed).
undecorate-game-window:
	@$(NESTED_ENV) $(PYTHON_RUN) -m wingman.move_game_window --undecorate --wait $(or $(GAME_WINDOW_WAIT_S),0)

# Capture a frame with MetalStorm on screen and overlay a coordinate grid.
# Open /tmp/wingman_grid.png to find the game window's top-left (x,y) offset,
# then set game_window_offset in wingman/config.yaml.
find-game:
	$(PYTHON_RUN) wingman/find_game_window.py

# One-time GNOME Wayland capture setup (PipeWire portal restore token).
# One-time setup: GNOME window picker appears; select MetalStorm and click Share.
# Saves a restore token so future runs skip the dialog.
# Delete ~/.config/wingman/pw_restore_token.json to re-show the picker.
setup-capture:
	@echo "=== Wingman capture setup ==="
	@echo "A GNOME window picker will appear — select MetalStorm and click Share."
	@echo "Token saved to ~/.config/wingman/pw_restore_token.json for future runs."
	@echo ""
	$(PYTHON_RUN) wingman/portal.py

# ADR037 real-OCR integration tests (PATH1 + PATH2).
# Requires real game screenshots in test_screenshots/integration_test/.
# All-black placeholder screenshots cause tests to skip automatically.
ocr:
	$(PYTEST_RUN) tests/test_replay_integration_path1_path2.py tests/test_telemetry_corpus.py tests/test_stall_crops_ocr.py -m slow -v

# Alias for ocr: run integration tests (shorter to type).
ti:
	$(PYTEST_RUN) tests/test_replay_integration_path1_path2.py tests/test_telemetry_corpus.py tests/test_stall_crops_ocr.py -m slow -v

# ADR044 phase 1 runtime lane: run real main loop with replayed PATH1 screenshots.
rr-path1:
	mkdir -p tests/test-output
	rm -f $(RR_PATH1_LOG) $(RR_PATH1_ASSERTIONS) $(RR_PATH1_INTENTS) $(RR_PATH1_REPORT) $(RR_PATH1_SUMMARY)
	. scripts/gate-display.sh; \
	$(WINGMAN_ENV) $(PYTHON_RUN) -m wingman.main \
		--config wingman/config.yaml \
		--replay-config $(RR_PATH1_CONFIG) \
		--replay-path $(RR_PATH1_NAME) \
		--replay-screenshot-dir test_screenshots/integration_test \
		--replay-exit-after 3.0 \
		--replay-report $(RR_PATH1_REPORT) \
		--replay-intents-output $(RR_PATH1_INTENTS) \
		--replay-assertions-output $(RR_PATH1_ASSERTIONS) \
		--log-file $(RR_PATH1_LOG)

# ADR044 phase 1 validator: machine-check replay artifacts and runtime log signatures.
rr-validate-path1:
	$(PYTHON_RUN) tests/runtime_replay_validate.py \
		--log-file $(RR_PATH1_LOG) \
		--assertions-file $(RR_PATH1_ASSERTIONS) \
		--intents-file $(RR_PATH1_INTENTS) \
		--summary-out $(RR_PATH1_SUMMARY)

# ADR044 phase 1 gate: execute runtime lane and fail fast on validator mismatch.
rr-path1-gate: rr-path1 rr-validate-path1

# ADR045 live lane: present timed screenshots on a display while Wingman captures it.
# Both gate lanes run on a private Xvfb (scripts/gate-display.sh, ADR 153): on
# GNOME 50 every XTest client on the session display raises a portal dialog.
# WINGMAN_GATE_DISPLAY=real runs a lane on the session display instead.
rr-live-path1:
	mkdir -p tests/test-output $(RR_LIVE_PATH1_CAPTURE_DIR)
	rm -f $(RR_LIVE_PATH1_LOG) $(RR_LIVE_PATH1_CAPTURE_SUMMARY) $(RR_LIVE_PATH1_VALIDATION_SUMMARY) $(RR_LIVE_PATH1_PRESENTER_LOG)
	. scripts/gate-display.sh; \
	$(PYTHON_RUN) tests/live_screen_presenter.py \
		--config wingman/config.yaml \
		--path-config $(RR_LIVE_PATH1_CAPTURE_CONFIG) \
		--path $(RR_LIVE_PATH1_NAME) \
		--screenshot-dir test_screenshots/integration_test \
		--grace-s $(RR_LIVE_PATH1_PRESENTER_GRACE_S) \
		> $(RR_LIVE_PATH1_PRESENTER_LOG) 2>&1 & \
	PRES_PID=$$!; \
	sleep 2; \
	if ! kill -0 $$PRES_PID 2>/dev/null; then \
		echo "Live presenter failed to start; see $(RR_LIVE_PATH1_PRESENTER_LOG)"; \
		wait $$PRES_PID || true; \
		exit 1; \
	fi; \
	$(WINGMAN_ENV) $(PYTHON_RUN) -m wingman.main \
		--config wingman/config.yaml \
		--capture-path-config $(RR_LIVE_PATH1_CAPTURE_CONFIG) \
		--capture-path $(RR_LIVE_PATH1_NAME) \
		--capture-screenshot-dir $(RR_LIVE_PATH1_CAPTURE_DIR) \
		--capture-overwrite \
		--capture-pin-region \
		--capture-timeout-s 30.0 \
		--capture-summary $(RR_LIVE_PATH1_CAPTURE_SUMMARY) \
		--log-file $(RR_LIVE_PATH1_LOG); \
	STATUS=$$?; \
	wait $$PRES_PID || true; \
	exit $$STATUS

# ADR045 live lane validator.
rr-live-validate-path1:
	$(PYTHON_RUN) tests/runtime_live_validate.py \
		--log-file $(RR_LIVE_PATH1_LOG) \
		--capture-summary $(RR_LIVE_PATH1_CAPTURE_SUMMARY) \
		--summary-out $(RR_LIVE_PATH1_VALIDATION_SUMMARY)

# ADR045 live lane gate — skips gracefully when python3-tk is not installed.
rr-live-path1-gate:
	@$(PYTHON_RUN) -c "import tkinter" 2>/dev/null \
	|| { echo "SKIP: rr-live-path1-gate — python3-tk not installed (sudo apt install python3-tk)"; exit 0; }; \
	$(MAKE) rr-live-path1 && $(MAKE) rr-live-validate-path1

# Live capture screenshots for ADR037 replay paths.
# On Linux this auto-launches MetalStorm first, same as `make r` (see GAME_LAUNCH_DEPS above).
# Example:
#   make newpaths CAPTURE_PATH=PATH1
#   make newpaths CAPTURE_PATH=PATH2
#   make newpaths CAPTURE_PATH=PATH3
# The capture lane drives the REAL display: wingman.main disables the nested lane
# for --capture-path-config (ADR 099, main.py) and grabs the monitor through
# PipeWire. Launching the game into :3 while wingman looks at :0 is why this
# failed with "game window not found in 3840x1600 frame" for a whole run
# (2026-09-02). NESTED=0 makes all four launch deps agree with it: nested-setup
# and nested-focus become no-ops and NESTED_ENV comes back empty, so the game
# opens on the display wingman is actually watching.
newpaths: NESTED := 0
newpaths: $(GAME_LAUNCH_DEPS)
	$(WINGMAN_ENV) $(PYTHON_RUN) -m wingman.main \
		--config wingman/config.yaml \
		--capture-path-config tests/replay_paths/adr037_paths.yaml \
		--capture-path $(CAPTURE_PATH) \
		--capture-screenshot-dir test_screenshots/integration_test \
		--capture-overwrite \
		--capture-allow-inject \
		--capture-timeout-s $(CAPTURE_TIMEOUT_S) \
		--capture-summary tests/test-output/capture_summary_$(CAPTURE_PATH).json \
		--log-level INFO

# Shortcut: refresh PATH1 screenshots.
p1:
	$(MAKE) newpaths CAPTURE_PATH=PATH1

# Shortcut: refresh PATH2 screenshots.
p2:
	$(MAKE) newpaths CAPTURE_PATH=PATH2

# Shortcut: refresh PATH3 screenshots (full-coverage path, all integration_test screenshots).
p3:
	$(MAKE) newpaths CAPTURE_PATH=PATH3

# Two commands are available for calibrating crop regions:
#
#   make calibrate
#     Walks through every screenshot in tests/calibration_map.yaml and lets you
#     click two corners per crop. Config is written immediately after each crop
#     so a Q quit saves whatever you completed.
#
#   make calibrate-crop CROP=respawn
#     Recalibrates a single named crop — useful when one region shifts but the
#     rest are still good. Replace respawn with any name from the crops: section
#     (incoming, click_to, good_luck, PLAY, event_refresh, event_refresh_dismiss).
#
#   make add-crops
#     Scans test_screenshots/to_be_added for images, then calibrates one crop per
#     image. The crop name is exactly the filename stem (without extension).
#
#   Controls in the window:
#     Click top-left corner, then bottom-right corner — saves the crop
#     S — skip (keeps the existing value; disabled if the crop has never been set)
#     Q — quit and save progress so far
calibrate:
	uv run --active python tests/calibrate.py

# Standard recalibration flow: run `make p1` first to refresh the gate-corpus
# screenshots, then `make recalibrate` to walk through every crop.
recalibrate: calibrate

calibrate-crop:
	uv run --active python tests/calibrate.py --crop $(CROP)

add-crops:
	uv run --active python tests/calibrate.py --add-new-crops

# Snipping-tool style screenshot of any region of the desktop (every monitor).
#   Drag a rectangle on the dimmed screen; it stays outlined while you keep using
#   the computer. Enter (global, from any window) saves it to
#   tests/test-output/screenshot_*.png, as often as you like; Backspace exits.
screenshot:
	uv run --active python tests/screenshot.py

# ADR 257: open the newest `v` (or `make screenshot`) picture in VS Code. `make show N=3`
#   opens the last three, newest first: VS Code shows the first one it is given.
#   The time is in the name, so name order is age order.
N ?= 1
show:
	@files=$$(ls tests/test-output/ 2>/dev/null | grep '^screenshot_.*\.png$$' | LC_ALL=C sort -r | head -n $(N) | sed 's|^|tests/test-output/|'); \
	if [ -z "$$files" ]; then echo "No screenshots in tests/test-output/ yet: press v in a run."; exit 1; fi; \
	echo "$$files"; \
	code $$files
