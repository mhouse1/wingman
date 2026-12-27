"""ADR037 — PATH1 and PATH2 OCR regression tests.

These tests run the full replay pipeline with the real GameStateAnalyzer (no
monkeypatching of OCR).  Screenshots in test_screenshots/integration_test/ must
be real game captures; all-black placeholder images cause the test to be skipped
automatically.

Run with:
    uv run --active pytest tests/test_replay_integration_path1_path2.py -v -s
or via the Makefile:
    make ocr

Marked @pytest.mark.slow so they are excluded from the default `make test` run.
"""

import json
import sys
import types
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

import wingman.main as wingman_main

# ---------------------------------------------------------------------------
# Skip guard: easyocr must be importable
# ---------------------------------------------------------------------------
try:
    import easyocr as _easyocr_check  # noqa: F401
    _EASYOCR_AVAILABLE = True
except ImportError:
    _EASYOCR_AVAILABLE = False

pytestmark = pytest.mark.slow

_REPO = Path(__file__).resolve().parent.parent
_REAL_CONFIG_PATH = _REPO / "wingman" / "config.yaml"
_SCREENSHOT_DIR = _REPO / "test_screenshots" / "integration_test"

# The weapon panel where these pictures show it. A game update on 2026-11-18 redrew
# the panel and the shipped crops moved with it (FR-012), but the pictures are from
# September 2026: there the shipped crops hold no count, and missiles_empty never fired.
# The panel the game draws now is read by tests/test_weapon_panel_ocr.py.
# Delete this once the battle pictures are retaken (job aid 009).
_PANEL_CROPS_IN_THESE_PICTURES = {
    "AMMO_FLARES": [[0.7965, 0.9044], [0.8028, 0.9156]],
    "AMMO_MISSILE": [[0.9639, 0.93], [0.9736, 0.9489]],
    "WEAPON_NAME": [[0.8125, 0.8983], [0.9974, 0.9217]],
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_dummy_screenshot(path: Path) -> bool:
    """Return True when a screenshot is an all-black placeholder (all zeros)."""
    img = cv2.imread(str(path))
    if img is None:
        return True
    return not np.any(img)


def _check_screenshots_ready(names: list[str]) -> None:
    """Skip the test if any required screenshot is missing or still a placeholder."""
    if not _EASYOCR_AVAILABLE:
        pytest.skip("easyocr not installed — OCR integration tests require easyocr")
    for name in names:
        p = _SCREENSHOT_DIR / name
        if not p.exists():
            pytest.skip(f"Screenshot not found: {p}")
        if _is_dummy_screenshot(p):
            pytest.skip(
                f"Screenshot is an all-black placeholder: {name} — "
                "replace with a real game capture before running OCR tests"
            )


def _build_test_config(tmp_path: Path) -> Path:
    """Load the real config and apply test-friendly overrides."""
    cfg = yaml.safe_load(_REAL_CONFIG_PATH.read_text(encoding="utf-8"))

    cfg["loop_interval_sec"] = 0.5

    mission = cfg.setdefault("mission", {})
    mission["waiting_fallback_enabled"] = False

    debug = cfg.setdefault("debug", {})
    debug["show_window"] = False
    debug["show_grid_highlighted"] = False
    debug["draw_markers"] = False
    debug["debug_output_dir"] = str(tmp_path / "debug")

    # No HUD: with tracking enabled it opens a feh window on the operator's
    # display, which this in-process test has no use for. A run that raised
    # inside main() used to leave that window open after the suite.
    cfg.setdefault("hud", {})["enabled"] = False

    for name, coords in _PANEL_CROPS_IN_THESE_PICTURES.items():
        cfg["crops"][name]["coords"] = coords

    out = tmp_path / "test_config.yaml"
    out.write_text(
        yaml.dump(cfg, default_flow_style=None, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return out


def _build_path1_ocr_yaml(tmp_path: Path) -> Path:
    """Write PATH1_OCR with generous settle windows for real OCR timing."""
    payload = {
        "PATH1_OCR": [
            {
                "screenshot_name": "P1_000_LOBBY_PLAY.png",
                "injection_time_s": 0.0,
                "expected_state": "GAME_LOBBY",
                "max_settle_time_s": 5.0,
                "inject_trigger": "manual_reset",
            },
            {
                "screenshot_name": "P1_010_WAITING_CANCEL_VISIBLE.png",
                "injection_time_s": 10.0,
                "expected_state": "GAME_WAITING",
                "expected_trigger": "cancel_detected",
                "max_settle_time_s": 8.0,
            },
            {
                "screenshot_name": "P1_020_GOOD_LUCK_VISIBLE.png",
                "injection_time_s": 20.0,
                "expected_state": "GAME_STARTING",
                "expected_trigger": "good_luck_detected",
                "max_settle_time_s": 8.0,
                "inject_trigger": "good_luck_detected",
            },
            {
                "screenshot_name": "P1_030_BATTLE_HUD_MISSILES_4.png",
                "injection_time_s": 30.0,
                "expected_state": "GAME_BATTLE",
                "expected_trigger": "battle_started",
                "max_settle_time_s": 5.0,
            },
            {
                "screenshot_name": "P1_040_BATTLE_HUD_MISSILES_0_HEALTH_ALIVE.png",
                "injection_time_s": 40.0,
                "expected_state": "GAME_BATTLE",
                "expected_trigger": "missiles_empty",
                "max_settle_time_s": 8.0,
            },
            {
                "screenshot_name": "P1_050_RESPAWN_VISIBLE_NO_HEALTH.png",
                "injection_time_s": 60.0,
                "expected_state": "GAME_BATTLE",
                "expected_trigger": "respawn_detected",
                "max_settle_time_s": 12.0,
            },
            {
                "screenshot_name": "P1_060_BATTLE_HUD_HEALTH_ALIVE_MISSILES_4.png",
                "injection_time_s": 75.0,
                "expected_state": "GAME_BATTLE",
                "expected_trigger": "restart_last_mission",
                "max_settle_time_s": 12.0,
            },
            {
                "screenshot_name": "P1_070_CLICK_TO_CONTINUE.png",
                "injection_time_s": 88.0,
                "expected_state": "GAME_END_B",
                "expected_trigger": "click_to_detected",
                "max_settle_time_s": 5.0,
                "inject_trigger": "click_to_detected",
            },
            {
                "screenshot_name": "P1_080_LOBBY_AFTER_MISSION.png",
                "injection_time_s": 89.0,
                "expected_state": "GAME_LOBBY",
                "expected_trigger": "continue_clicked",
                "max_settle_time_s": 5.0,
                "inject_trigger": "continue_clicked",
            },
        ]
    }
    out = tmp_path / "path1_ocr.yaml"
    out.write_text(
        yaml.dump(payload, default_flow_style=None, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return out


def _build_path2_ocr_yaml(tmp_path: Path) -> Path:
    """Write PATH2_OCR with generous settle windows for real OCR timing."""
    content = """\
# PATH2_OCR: real-OCR timing clone of PATH2.
# inject_trigger: manual_force_battle on step 0 seeds the FSM into GAME_BATTLE.
# inject_trigger: manual_takeover on the second P1_030 step fires the manual-mode transition.
PATH2_OCR:
  # Seed GAME_BATTLE immediately via inject_trigger; no assertion on this step.
  # P1_030 reused (P2_000 deleted 2026-08-13 — byte-identical copy).
  - screenshot_name: P1_030_BATTLE_HUD_MISSILES_4.png
    injection_time_s: 0.0
    inject_trigger: manual_force_battle
  # BATTLE (missiles=0) at t=8 s.  Ammo OCR detects 0 within 10 s.
  # P1_040 reused (P2_010 deleted 2026-08-13 — same battle HUD, missiles=0).
  - screenshot_name: P1_040_BATTLE_HUD_MISSILES_0_HEALTH_ALIVE.png
    injection_time_s: 8.0
    expected_state: GAME_BATTLE
    expected_trigger: missiles_empty
    max_settle_time_s: 10.0
  # Manual takeover: inject_trigger fires manual_takeover immediately.
  # missiles_empty at the previous step fires eject_started (ADR 056), so the
  # FSM sits in GAME_BATTLE_EJECT here — the old GAME_BATTLE expectation could
  # never be met and masked the real flow behind an out-of-order harness failure.
  - screenshot_name: P1_030_BATTLE_HUD_MISSILES_4.png
    injection_time_s: 20.0
    expected_state: GAME_BATTLE_EJECT
    expected_trigger: manual_mode
    max_settle_time_s: 5.0
    inject_trigger: manual_takeover
  # GAME_BATTLE_MANUAL confirmed immediately after inject.
  - screenshot_name: P1_030_BATTLE_HUD_MISSILES_4.png
    injection_time_s: 23.0
    expected_state: GAME_BATTLE_MANUAL
    expected_trigger: manual_mode_entered
    max_settle_time_s: 5.0
  # RESPAWN at t=35 s.  Respawn OCR runs in background; allow 12 s.
  - screenshot_name: P1_050_RESPAWN_VISIBLE_NO_HEALTH.png
    injection_time_s: 35.0
    expected_state: GAME_BATTLE_MANUAL
    expected_trigger: respawn_detected
    max_settle_time_s: 12.0
  # ALIVE at t=52 s.  Death ended manual takeover at the respawn step (respawn_reset),
  # so health returning restarts the mission immediately via the alive event.
  # P1_060 reused (P2_050 deleted 2026-08-13 — byte-identical copy).
  - screenshot_name: P1_060_BATTLE_HUD_HEALTH_ALIVE_MISSILES_4.png
    injection_time_s: 52.0
    expected_state: GAME_BATTLE
    expected_trigger: restart_last_mission
    max_settle_time_s: 12.0
  # End-of-mission screen at t=65 s.  inject_trigger forces FSM into GAME_END_B.
  # (previous step's deadline is t=64 s; 1 s buffer before this step activates.)
  - screenshot_name: P1_070_CLICK_TO_CONTINUE.png
    injection_time_s: 65.0
    expected_state: GAME_END_B
    expected_trigger: click_to_detected
    max_settle_time_s: 5.0
    inject_trigger: click_to_detected
  # Back to LOBBY at t=66 s.  inject_trigger fires continue_clicked.
  - screenshot_name: P1_080_LOBBY_AFTER_MISSION.png
    injection_time_s: 66.0
    expected_state: GAME_LOBBY
    expected_trigger: continue_clicked
    max_settle_time_s: 5.0
    inject_trigger: continue_clicked
"""
    out = tmp_path / "path2_ocr.yaml"
    out.write_text(content, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Fake infrastructure (no real OS input; real GameStateAnalyzer is kept)
# ---------------------------------------------------------------------------

class FakePerformanceTracker:
    """Stub tracker that records which OCR crops were actually scanned.

    The ``ocr_crops`` dict (crop_name → scan count) lets tests assert that OCR
    ran for every expected crop, which catches silent failures like a missing
    method that causes all OCR calls to be swallowed by the exception handler.
    """

    def __init__(self, *_args, **_kwargs):
        self.ocr_crops: dict[str, int] = {}  # crop_name → scan count
        self.reaction_count: int = 0
        self.run_id = "replay_path1_path2"   # names the stats file in tests/test-output
        self.alarms: list[dict] = []         # ADR 262: main hands it to the lobby errands

    def record_ocr_crop(self, crop_name: str, _seconds: float) -> None:
        self.ocr_crops[crop_name] = self.ocr_crops.get(crop_name, 0) + 1

    def record_reaction(self, _seconds: float) -> None:
        self.reaction_count += 1

    def record_reaction_segments(self, capture_to_pass: float, detect: float,
                                 dispatch: float) -> None:
        pass

    def record_tick(self, seconds: float, interval_s: float) -> None:
        pass

    def set_host_context(self, **fields) -> None:
        pass

    def snapshot_since(self, offsets: "dict | None") -> tuple:
        return {}, offsets or {}

    def on_enter_game_lobby(self) -> None:
        pass

    def on_session_end(self) -> None:
        pass


class FakeController:
    """Minimal controller stub: records intents, simulates mission-running state."""

    def __init__(self, *_args, **_kwargs):
        self._intents: list[dict] = []
        self._mission_running = True  # mission is "running" at battle start
        self._auto_respawn = True

    # --- Mission state ---
    def register_hotkeys(self):
        # main registers hotkeys after construction (CR-018-13); the
        # replay lane never has any.
        pass

    def is_mission_running(self) -> bool:
        return self._mission_running

    def is_mission_teardown_in_progress(self) -> bool:
        return False  # stub teardown is instantaneous

    def is_auto_respawn_restart_enabled(self) -> bool:
        return self._auto_respawn

    def set_auto_respawn_restart(self, enabled: bool) -> None:
        self._auto_respawn = enabled

    def set_target_tracker(self, tracker) -> None:
        """ADR 136: main.py calls this unconditionally after constructing
        Controller. The stub doesn't drive the eject heatdive loop, so it
        just needs to exist and not raise."""
        self._target_tracker = tracker

    def set_hud_renderer(self, hud_renderer) -> None:
        """HLDD 005: main.py wires the renderer in right after the tracker;
        the stub never renders."""
        self._hud_renderer = hud_renderer

    def close_all_requested(self) -> bool:
        return False  # no operator, so never a second Backspace (ADR 099)

    def lobby_manual_active(self) -> bool:
        return False  # no operator holds the lobby (SAF-001.5)

    def note_round_state(self, new_state) -> None:
        pass  # no operator holds the round (SAF-001.4)

    def manual_held_for_round(self) -> bool:
        return False  # as above

    # --- Missiles-empty strategy (HLDD 015) ---
    # Shipped config enables pursuit mode, but this stub models the eject
    # strategy: fire_eject() asks here which one to start, and both run inside
    # the same GAME_BATTLE_EJECT state, so the FSM path under test is the same.
    def pursuit_mode_enabled(self) -> bool:
        return False

    def is_pursuing(self) -> bool:
        return False

    def eject_flight_active(self) -> bool:
        return False  # nothing is ever really flying

    def pursue_and_engage(self, on_complete=None, weapon_already_switched=False,
                          defer_switch_until_empty=False) -> None:
        # Unreachable while pursuit_mode_enabled() is False; mirrors
        # eject_and_dive so a future caller still drives the FSM the same way.
        self.eject_and_dive(on_complete=on_complete)

    # --- A round's start (tick_handlers._ROUND_START_DRAWS) ---
    # Each trial draws its arm for the round here; the stub flies none of them.
    def _no_draw(self) -> None:
        pass

    agreement_trial_new_round = closing_brake_new_round = flare_roll_new_round = _no_draw
    golden_follow_new_round = gun_aim_new_round = lead_aim_new_round = _no_draw
    point_run_new_round = pullout_rock_new_round = pursuit_hold_new_round = _no_draw
    start_climb_new_round = turn_brake_new_round = _no_draw

    # --- The jet on record: none, as after a lobby whose jet was not read ---
    _jet_profiles: dict = {}

    def _jet_on_record(self) -> "str | None":
        return None

    def special_weapon_profile(self) -> "dict | None":
        return None

    def auxiliary_feature_profile(self) -> "dict | None":
        return None

    # --- Per-tick telemetry hooks (tick_handlers.py) ---
    # The real controller turns these into held keys; the stub has none.
    def padlock_state(self):
        return None  # ADR 140: unknown, so no padlock-off branch fires

    def note_padlock_center_dot(self, frame, is_respawning=False, now=None) -> None:
        pass

    def note_afterburner_cruise(self, game_state, mission_running) -> None:
        pass

    def note_incoming(self, detected, now=None) -> None:
        pass

    stall_guard = types.SimpleNamespace(spells=None)   # ADR 264: main hands it to the run file

    def note_stall_prevention(self, game_state) -> None:
        pass

    def stop_boundary_turn(self) -> None:
        pass

    def orient_pitch_to_target(self, error_norm_y, **_kwargs) -> None:
        pass

    def eject_and_dive(self, on_complete=None) -> None:
        self._mission_running = False
        self._intents.append({"action_type": "eject_and_dive"})
        # The real controller invokes on_complete when the eject SEQUENCE ends
        # (respawn stop / cancel), not synchronously. Ignoring it left the FSM
        # in GAME_BATTLE_EJECT forever — the true cause of PATH1_OCR's
        # "timeout waiting for state=game_battle" at P1_050.
        self._eject_on_complete = on_complete

    def _fire_eject_complete(self) -> None:
        cb, self._eject_on_complete = getattr(self, "_eject_on_complete", None), None
        if cb is not None:
            cb()

    def restart_last_mission(self) -> bool:
        self._mission_running = True
        self._intents.append({"action_type": "restart_last_mission"})
        return True

    # --- ADR 076 spawn-attitude guard ---
    def start_spawn_guard(self) -> None:
        self._intents.append({"action_type": "start_spawn_guard"})

    def notify_spawn_alive(self) -> None:
        self._intents.append({"action_type": "notify_spawn_alive"})

    # --- Behavior-tree tactic predicates (ADR 024 3.1b / ADR 070) ---
    # The active-mode tree wires actuators at construction and calls the
    # is_running predicates every tick (the MissileEvade leaf's sticky
    # condition calls is_missile_evading even with no incoming detection).
    # The stub never actuates, so these report "not running" and record any
    # start calls as intents.
    def is_ejecting(self) -> bool:
        return False

    def is_disengage_running(self) -> bool:
        return False

    def is_secondary_weapon_active(self) -> bool:
        return False  # ADR 136 heatdive never actuates in the stub

    def is_missile_evading(self) -> bool:
        return False

    def disengage_roll_right(self, duration: float = 10.0) -> None:
        self._intents.append({"action_type": "disengage_roll_right"})

    def missile_evade_mode(self) -> None:
        self._intents.append({"action_type": "missile_evade_mode"})

    def is_climbing(self) -> bool:
        return False

    def climb_mode(self, target_alt=None, max_s=None, fuel_floor_pct=0.0,
                   exit_lead_s=0.0, emergency=False) -> None:
        self._intents.append({"action_type": "climb_mode"})

    def set_climb_emergency(self, value: bool) -> None:
        pass

    def is_boundary_turning(self) -> bool:
        return False

    def boundary_turn_mode(self, lateral=None) -> None:
        self._intents.append({"action_type": "boundary_turn_mode"})

    # Engage-geometry actuation (3.1a) — called when the Engage leaf selects
    # with contacts on the injected battle frames' minimaps.
    def orient_nose_to_target(self, error_norm, **_cfg) -> str | None:
        self._intents.append({"action_type": "orient_nose_to_target"})
        return None

    def roll_left(self, hold_seconds: float = 0.3, block: bool = True) -> None:
        self._intents.append({"action_type": "roll_left"})

    def roll_right(self, hold_seconds: float = 0.3, block: bool = True) -> None:
        self._intents.append({"action_type": "roll_right"})

    def stop_eject_sequence(self, reason: str = "respawn_detected") -> None:
        self._intents.append({"action_type": "stop_eject_sequence"})
        self._fire_eject_complete()

    # --- Clicks / crops ---
    def click_crop(self, _crop, block=False, count=1, region_name=None,
                   detach_pointer=False) -> None:
        self._intents.append(
            {"action_type": "click_crop", "region_name": region_name, "count": count}
        )

    def start_game_starting_loop(self) -> None:
        pass

    # --- interface main() wires up ------------------------------------------
    # Kept complete deliberately: main() reads these at startup, so a fake that
    # tracks them only by accident fails at wiring time, before the replay runs,
    # with an AttributeError that says nothing about the path under test.
    def release_for_manual_takeover(self) -> None:
        """SAF-001 hand-over; subscribed to MANUAL_TAKEOVER by main()."""
        self.cancel_mission()

    def finish_round_requested(self) -> bool:
        return False

    def operator_stop_requested(self) -> bool:
        return False

    def wait_for_close_all(self, timeout=None) -> bool:
        return False

    def release_hotkeys(self) -> None:
        pass

    def press_escape(self, hold_seconds: float = 0.05, block: bool = False) -> None:
        pass

    def set_on_good_luck_frame(self, _cb) -> None:
        pass

    def set_on_manual_takeover_frame(self, _cb) -> None:
        pass

    def log_round_objectives(self) -> None:
        pass

    def objective_session_counts(self) -> None:
        return None

    def cancel_mission(self) -> None:
        self._intents.append({"action_type": "cancel_mission"})
        self._fire_eject_complete()

    def deploy_flares(self, hold_seconds=0.05, block=True, ignore_cancel=True) -> None:
        self._intents.append({"action_type": "deploy_flares"})

    def reload_flares(self) -> None:
        self._intents.append({"action_type": "reload_flares"})

    def padlock_target_switch(self, presses: int = 2, delay_between: float = 0.35) -> None:
        self._intents.append({"action_type": "padlock_target_switch"})

    def is_padlock_blocked(self) -> bool:
        return False

    def popup_click_allowed(self, _popup) -> bool:
        return False

    def record_popup_click(self, _popup) -> None:
        pass

    def operator_holds(self) -> None:
        return None

    def release_every_key(self, context: str) -> None:
        pass

    def cleanup(self, keep_hotkeys: bool = False) -> None:
        pass

    def get_action_intents(self) -> list[dict]:
        return list(self._intents)


# ---------------------------------------------------------------------------
# Test runner helper
# ---------------------------------------------------------------------------

def _run_replay(
    *,
    tmp_path: Path,
    monkeypatch,
    config_path: Path,
    replay_yaml: Path,
    path_name: str,
    exit_after: float = 15.0,
) -> tuple[dict, object | None, object | None, FakePerformanceTracker | None]:
    """Run wingman_main.main() with the given config and return the assertions payload.

    Returns:
        (payload, engine, analyzer, tracker)
        - payload: parsed assertions JSON
        - engine: ReplayAssertionEngine instance (or None)
        - analyzer: GameStateAnalyzer instance (or None)
        - tracker: FakePerformanceTracker instance with ocr_crops counts (or None)
    """
    report = tmp_path / "report.json"
    intents = tmp_path / "intents.json"
    assertions_out = tmp_path / "assertions.json"

    # Capture live instances of key objects so tests can assert on post-run state.
    saved: dict = {}
    _orig_engine = wingman_main.ReplayAssertionEngine
    _orig_analyzer = wingman_main.GameStateAnalyzer

    class _TrackerEngine(wingman_main.ReplayAssertionEngine):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            saved["engine"] = self

    class _TrackerAnalyzer(wingman_main.GameStateAnalyzer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            saved["analyzer"] = self

    class _TrackerPerf(FakePerformanceTracker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            saved["tracker"] = self

    monkeypatch.setattr(wingman_main, "ReplayAssertionEngine", _TrackerEngine)
    monkeypatch.setattr(wingman_main, "GameStateAnalyzer", _TrackerAnalyzer)
    monkeypatch.setattr(wingman_main, "Controller", FakeController)
    monkeypatch.setattr(wingman_main, "PerformanceTracker", _TrackerPerf)
    # SAF-014's lock under its own name per run, as _claim_single_instance's
    # docstring asks of tests. On the production name this test failed whenever
    # a real session was flying, and a run that raised inside main() kept the
    # lock (pytest holds the traceback, so main()'s frame and its socket stay
    # alive) and turned the next replay into "Another wingman instance is
    # already running".
    _orig_claim = wingman_main._claim_single_instance
    monkeypatch.setattr(
        wingman_main, "_claim_single_instance",
        lambda: _orig_claim(f"wingman-replay-test-{path_name}-{tmp_path.name}"))
    # main()'s finally arms ADR 121's 90 s shutdown watchdog and nothing cancels
    # it, because a real process exits first. In-process it outlives main() and
    # calls os._exit(2) inside whatever test is running 90 s later: on
    # 2026-10-25 `make ocr` died in test_telemetry_corpus with no summary.
    monkeypatch.setattr(wingman_main.shutdown, "arm_shutdown_watchdog", lambda *a, **k: None)

    old_argv = sys.argv
    sys.argv = [
        "wingman",
        "--config", str(config_path),
        "--replay-config", str(replay_yaml),
        "--replay-path", path_name,
        "--replay-screenshot-dir", str(_SCREENSHOT_DIR),
        "--replay-exit-after", str(exit_after),
        "--replay-report", str(report),
        "--replay-intents-output", str(intents),
        "--replay-assertions-output", str(assertions_out),
        "--log-level", "WARNING",
    ]
    try:
        wingman_main.main()
    finally:
        sys.argv = old_argv
        monkeypatch.setattr(wingman_main, "ReplayAssertionEngine", _orig_engine)
        monkeypatch.setattr(wingman_main, "GameStateAnalyzer", _orig_analyzer)

    assert assertions_out.exists(), "replay_assertions.json was not written"
    payload = json.loads(assertions_out.read_text(encoding="utf-8"))
    return payload, saved.get("engine"), saved.get("analyzer"), saved.get("tracker")


# ---------------------------------------------------------------------------
# Assertion helpers
# ---------------------------------------------------------------------------

# All five crops that background OCR scans while in GAME_BATTLE.
_BATTLE_OCR_CROPS = frozenset({"respawn", "incoming", "health", "ammo_flares", "ammo_missiles"})


def _checkpoint_table(assertions: dict) -> str:
    """Return a human-readable table of checkpoint status for failure messages."""
    rows = []
    for cp in assertions.get("checkpoints", []):
        status = cp.get("status", "?")
        name = cp.get("screenshot_name", "?")
        exp_state = cp.get("expected_state") or "-"
        exp_trig = cp.get("expected_trigger") or "-"
        state_ok = "ok" if cp.get("state_met_at_s") is not None else "MISS"
        trig_ok = "ok" if cp.get("trigger_met_at_s") is not None else "MISS"
        extra = f"  [{cp.get('failure_reason', '')}]" if cp.get("failure_reason") else ""
        rows.append(
            f"  {status:7}  {name:<45}"
            f"  state({state_ok})={exp_state:<25}"
            f"  trig({trig_ok})={exp_trig}{extra}"
        )
    return "\n".join(rows) if rows else "  (no checkpoints)"


def _assert_path_passed(assertions: dict, path_name: str) -> None:
    """Assert the replay path completed with no failures.

    Prints a full per-checkpoint table on failure so it is immediately clear
    which OCR detection or state transition caused the regression.
    """
    table = _checkpoint_table(assertions)
    assert not assertions.get("has_failures", True), (
        f"{path_name} assertion failures:\n"
        + "\n".join(assertions.get("failures", []))
        + "\n\nCheckpoint table:\n" + table
    )
    assert assertions.get("is_complete", False), (
        f"{path_name} did not complete all checkpoints.\n\nCheckpoint table:\n" + table
    )


def _assert_ocr_ran(tracker: FakePerformanceTracker, crops: frozenset, path_name: str) -> None:
    """Assert that every expected OCR crop was scanned at least once.

    This guards against silent OCR failures (e.g. a missing tracker method that
    causes the exception handler to swallow every OCR call).
    """
    assert tracker is not None, f"{path_name}: FakePerformanceTracker was not captured"
    not_scanned = [c for c in sorted(crops) if tracker.ocr_crops.get(c, 0) == 0]
    assert not not_scanned, (
        f"{path_name}: OCR crops never scanned: {not_scanned}. "
        f"Scanned counts: {dict(tracker.ocr_crops)}"
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_path1_ocr_regression(tmp_path, monkeypatch):
    """PATH1 full OCR regression: LOBBY → WAITING → STARTING → BATTLE → RESPAWN → ALIVE."""
    path1_screenshots = [
        "P1_000_LOBBY_PLAY.png",
        "P1_010_WAITING_CANCEL_VISIBLE.png",
        "P1_020_GOOD_LUCK_VISIBLE.png",
        "P1_030_BATTLE_HUD_MISSILES_4.png",
        "P1_040_BATTLE_HUD_MISSILES_0_HEALTH_ALIVE.png",
        "P1_050_RESPAWN_VISIBLE_NO_HEALTH.png",
        "P1_060_BATTLE_HUD_HEALTH_ALIVE_MISSILES_4.png",
        "P1_070_CLICK_TO_CONTINUE.png",
        "P1_080_LOBBY_AFTER_MISSION.png",
    ]
    _check_screenshots_ready(path1_screenshots)

    config_path = _build_test_config(tmp_path)
    replay_yaml = _build_path1_ocr_yaml(tmp_path)

    payload, _engine, analyzer, tracker = _run_replay(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        config_path=config_path,
        replay_yaml=replay_yaml,
        path_name="PATH1_OCR",
        exit_after=5.0,
    )

    _assert_path_passed(payload["assertions"], "PATH1_OCR")

    # Guard: all five GAME_BATTLE OCR crops must have been scanned at least once.
    # Catches silent OCR failures (swallowed exceptions, missing tracker methods, etc.).
    _assert_ocr_ran(tracker, _BATTLE_OCR_CROPS, "PATH1_OCR")

    # Final FSM state: PATH1 ends with P1_080 which injects continue_clicked → GAME_LOBBY.
    # OCR may then detect PLAY in the lobby screenshot and transition to GAME_WAITING
    # within the exit_after window — both are valid "back in lobby" states.
    assert analyzer is not None
    assert analyzer.game_state.name in ("GAME_LOBBY", "GAME_WAITING"), (
        f"PATH1_OCR: expected final state GAME_LOBBY or GAME_WAITING, got {analyzer.game_state.name}"
    )


def test_path2_ocr_regression(tmp_path, monkeypatch):
    """PATH2 full OCR regression: BATTLE (seeded) → missiles_empty → manual_takeover → RESPAWN → ALIVE."""
    path2_screenshots = [
        "P1_030_BATTLE_HUD_MISSILES_4.png",               # reused; P2_000 deleted
        "P1_040_BATTLE_HUD_MISSILES_0_HEALTH_ALIVE.png",  # reused; P2_010 deleted
        "P1_030_BATTLE_HUD_MISSILES_4.png",
        "P1_030_BATTLE_HUD_MISSILES_4.png",
        "P1_050_RESPAWN_VISIBLE_NO_HEALTH.png",
        "P1_060_BATTLE_HUD_HEALTH_ALIVE_MISSILES_4.png",  # reused; P2_050 deleted
        "P1_070_CLICK_TO_CONTINUE.png",
        "P1_080_LOBBY_AFTER_MISSION.png",
    ]
    _check_screenshots_ready(path2_screenshots)

    config_path = _build_test_config(tmp_path)
    replay_yaml = _build_path2_ocr_yaml(tmp_path)

    payload, _engine, analyzer, tracker = _run_replay(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        config_path=config_path,
        replay_yaml=replay_yaml,
        path_name="PATH2_OCR",
        exit_after=5.0,
    )

    _assert_path_passed(payload["assertions"], "PATH2_OCR")

    # Guard: all five GAME_BATTLE OCR crops must have been scanned at least once.
    _assert_ocr_ran(tracker, _BATTLE_OCR_CROPS, "PATH2_OCR")

    # Final FSM state: PATH2 ends with P1_080 which injects continue_clicked → GAME_LOBBY.
    # OCR may then detect PLAY in the lobby screenshot and transition to GAME_WAITING
    # within the exit_after window — both are valid "back in lobby" states.
    assert analyzer is not None
    assert analyzer.game_state.name in ("GAME_LOBBY", "GAME_WAITING"), (
        f"PATH2_OCR: expected final state GAME_LOBBY or GAME_WAITING, got {analyzer.game_state.name}"
    )
