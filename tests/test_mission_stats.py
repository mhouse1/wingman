"""Unit tests for MissionStatsTracker."""

import json

import pytest

from wingman.mission_stats import MissionStatsTracker
from wingman.round_performance import RoundPerformance


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _tracker(tmp_path):
    return MissionStatsTracker(version="test", output_dir=str(tmp_path))


def _enter_battle(t, ts=0.0):
    t.on_fsm_transition("battle_start", "GAME_LOBBY", "GAME_BATTLE", ts)


def _leave_battle(t, next_state="GAME_END_B", ts=10.0):
    t.on_fsm_transition("end_b", "GAME_BATTLE", next_state, ts)


# ---------------------------------------------------------------------------
# Startup guard
# ---------------------------------------------------------------------------

class TestStartupGuard:
    def test_ignores_battle_before_startup_done(self, tmp_path):
        t = _tracker(tmp_path)
        # GAME_UNKNOWN → GAME_BATTLE: startup not done yet, must not count
        t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_BATTLE", 0.0)
        result = t.finalize()
        assert result["missions_started"] == 0

    def test_counts_after_startup_done(self, tmp_path):
        t = _tracker(tmp_path)
        # First transition out of GAME_UNKNOWN clears startup hold
        t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_LOBBY", 0.0)
        _enter_battle(t, ts=1.0)
        _leave_battle(t, ts=5.0)
        result = t.finalize()
        assert result["missions_started"] == 1


# ---------------------------------------------------------------------------
# Mission boundary detection
# ---------------------------------------------------------------------------

class TestMissionBoundary:
    def test_single_complete_mission(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=100.0)
        _leave_battle(t, ts=200.0)
        result = t.finalize()
        assert result["missions_started"] == 1
        assert result["missions"][0]["duration_s"] == pytest.approx(100.0, abs=0.1)

    def test_multiple_missions(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        for i in range(3):
            _enter_battle(t, ts=float(i * 200))
            _leave_battle(t, ts=float(i * 200 + 100))
        result = t.finalize()
        assert result["missions_started"] == 3
        assert len(result["missions"]) == 3

    def test_mission_indices_sequential(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        for i in range(3):
            _enter_battle(t, ts=float(i * 100))
            _leave_battle(t, ts=float(i * 100 + 50))
        result = t.finalize()
        assert [m["index"] for m in result["missions"]] == [0, 1, 2]

    def test_avg_duration(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        _leave_battle(t, ts=100.0)
        _enter_battle(t, ts=200.0)
        _leave_battle(t, ts=400.0)
        result = t.finalize()
        assert result["avg_mission_duration_s"] == pytest.approx(150.0, abs=0.1)


# ---------------------------------------------------------------------------
# Outcome classification
# ---------------------------------------------------------------------------

class TestOutcomeClassification:
    def test_click_to_outcome(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("click_to_detected", 5.0)
        _leave_battle(t, next_state="GAME_END_B", ts=10.0)
        result = t.finalize()
        assert result["missions"][0]["outcome"] == "click_to"
        assert result["missions_click_to"] == 1

    def test_click_to_outcome_ordering_race(self, tmp_path):
        """FSM transition fires from background OCR thread before on_event sets _pending_outcome."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        # Simulate race: transition arrives with trigger_name="click_to_detected" but
        # _pending_outcome is still None because on_event hasn't run yet.
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", ts=10.0)
        # on_event fires after (too late — mission already ended)
        t.on_event("click_to_detected", 10.0)
        result = t.finalize()
        assert result["missions"][0]["outcome"] == "click_to"
        assert result["missions_click_to"] == 1

    def test_missiles_empty_outcome(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("missiles_empty", 5.0)
        _leave_battle(t, next_state="GAME_BATTLE", ts=10.0)  # leaves via non-battle transition next cycle
        # Simulate the state machine going to GAME_LOBBY after eject
        t.on_fsm_transition("eject", "GAME_BATTLE", "GAME_LOBBY", 12.0)
        result = t.finalize()
        assert result["missions"][0]["outcome"] == "missiles_empty"
        assert result["missions_missiles_empty"] == 1

    def test_lobby_exit_outcome(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_fsm_transition("waiting_timeout", "GAME_BATTLE", "GAME_LOBBY", 50.0)
        result = t.finalize()
        assert result["missions"][0]["outcome"] == "lobby_exit"
        assert result["missions_lobby_exit"] == 1

    def test_unknown_outcome_on_finalize(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        # No end transition — session ends mid-mission
        result = t.finalize()
        assert result["missions"][0]["outcome"] == "unknown"
        assert result["missions_unknown_outcome"] == 1


# ---------------------------------------------------------------------------
# Event counting
# ---------------------------------------------------------------------------

class TestEventCounting:
    def test_respawn_counted_per_mission_and_session(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("respawn_detected", 1.0)
        t.on_event("respawn_detected", 2.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_respawns"] == 2
        assert result["missions"][0]["respawn_count"] == 2

    def test_flare_burst_counted(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("flare_burst_deployed", 1.0)
        t.on_event("flare_burst_deployed", 2.0)
        t.on_event("flare_burst_deployed", 3.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_flare_bursts"] == 3
        assert result["missions"][0]["flare_burst_count"] == 3

    def test_flare_reload_counted(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("flare_reload", 1.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_flare_reloads"] == 1
        assert result["missions"][0]["flare_reload_count"] == 1

    def test_no_missiles_abort_flag(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("missiles_empty", 5.0)
        _leave_battle(t, next_state="GAME_LOBBY", ts=10.0)
        result = t.finalize()
        assert result["missions"][0]["no_missiles_abort"] is True

    def test_crash_with_missiles_counted(self, tmp_path):
        """ADR 137: crashed into terrain while still armed, not a deliberate
        eject — tracked in the session summary toward zero."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("crash_with_missiles", 5.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_crashes_with_missiles"] == 1

    def test_crash_with_missiles_printed_even_at_zero(self, tmp_path, caplog):
        """Always shown, not conditional — zero is the number this
        instrument exists to confirm, so it must stay visible at zero."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "Died armed        : 0" in caplog.text

    def test_died_armed_classification_counted(self, tmp_path):
        """ADR 143: each classified sub-cause has its own counter, separate
        from the umbrella crash_with_missiles count."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("died_armed_enemy_fire", 1.0)
        t.on_event("died_armed_terrain", 2.0)
        t.on_event("died_armed_unclassified", 3.0)
        t.on_event("died_armed_contested", 4.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_died_armed_enemy_fire"] == 1
        assert result["total_died_armed_terrain"] == 1
        assert result["total_died_armed_unclassified"] == 1
        assert result["total_died_armed_contested"] == 1

    def test_died_armed_breakdown_printed_even_at_zero(self, tmp_path, caplog):
        """ADR 143: all three sub-causes are always shown, matching the
        umbrella count's own always-shown precedent."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "enemy fire      : 0" in caplog.text
        assert "terrain crash   : 0" in caplog.text
        assert "contested       : 0" in caplog.text
        assert "unclassified    : 0" in caplog.text

    def test_return_to_battle_with_missiles_counted(self, tmp_path):
        """Operator directive: confirmed map-boundary crossings with primary
        missiles still aboard — same 'still armed' shape as
        crash_with_missiles, tracked in the session summary."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("return_to_battle_with_missiles", 5.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_rtb_with_missiles"] == 1

    def test_return_to_battle_with_missiles_printed_even_at_zero(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "RTB w/ missiles   : 0" in caplog.text

    def test_manual_takeover_counted(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_fsm_transition("manual", "GAME_BATTLE", "GAME_BATTLE_MANUAL", 2.0)
        _leave_battle(t, ts=10.0)
        result = t.finalize()
        assert result["total_manual_takeovers"] == 1
        assert result["missions"][0]["manual_takeover_count"] == 1

    def test_eject_excursion_is_one_mission_not_three(self, tmp_path):
        """GAME_BATTLE_EJECT is a mid-mission excursion, not a mission boundary.

        Omitting it from _BATTLE_STATES made every missiles-empty eject end a
        mission and the return from it start a new one: the 2026-07-30
        session reported 7 missions for 3 real rounds, with a bogus 1m30s
        average.
        """
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_fsm_transition("eject_started", "GAME_BATTLE", "GAME_BATTLE_EJECT", 20.0)
        t.on_fsm_transition("eject_complete", "GAME_BATTLE_EJECT", "GAME_BATTLE", 40.0)
        _leave_battle(t, ts=300.0)
        result = t.finalize()
        assert result["missions_started"] == 1
        assert len(result["missions"]) == 1
        # Duration spans the whole round, not a fragment either side of the eject.
        assert result["missions"][0]["duration_s"] == pytest.approx(300.0)

    def test_takeover_from_eject_state_is_counted(self, tmp_path):
        """Takeover entered from GAME_BATTLE_EJECT must still count.

        3 of the 4 takeovers in the 2026-07-30 session arrived as
        EJECT -> MANUAL and were dropped, because the counter checked
        _in_mission before the mission-start handling ran.
        """
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_fsm_transition("eject_started", "GAME_BATTLE", "GAME_BATTLE_EJECT", 20.0)
        t.on_fsm_transition("manual_takeover", "GAME_BATTLE_EJECT", "GAME_BATTLE_MANUAL", 25.0)
        _leave_battle(t, next_state="GAME_END_B", ts=60.0)
        result = t.finalize()
        assert result["total_manual_takeovers"] == 1
        assert result["missions"][0]["manual_takeover_count"] == 1

    def test_takeover_that_opens_a_mission_is_counted(self, tmp_path):
        """A takeover can be the transition that starts the mission."""
        t = _tracker(tmp_path)
        t._startup_done = True
        t.on_fsm_transition("manual_takeover", "GAME_LOBBY", "GAME_BATTLE_MANUAL", 0.0)
        t.on_fsm_transition("end_b", "GAME_BATTLE_MANUAL", "GAME_END_B", 30.0)
        result = t.finalize()
        assert result["missions_started"] == 1
        assert result["total_manual_takeovers"] == 1

    def test_repeated_manual_state_does_not_double_count(self, tmp_path):
        """Only the ENTRY into manual counts, not every transition landing there."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_fsm_transition("manual_takeover", "GAME_BATTLE", "GAME_BATTLE_MANUAL", 2.0)
        t.on_fsm_transition("noop", "GAME_BATTLE_MANUAL", "GAME_BATTLE_MANUAL", 3.0)
        _leave_battle(t, next_state="GAME_END_B", ts=10.0)
        result = t.finalize()
        assert result["total_manual_takeovers"] == 1

    def test_click_to_finish_after_an_eject_is_not_booked_as_missiles_empty(self, tmp_path):
        """The terminal trigger wins over a stale mid-mission pending outcome.

        Since GAME_BATTLE_EJECT became an in-mission state, "missiles_empty" is
        a mid-mission signal that survives to the end of the round. Checking it
        before trigger_name made the 2026-07-30 session report
        "Missiles empty 10 (100%), Click-to finish 0" despite 10 logged
        CLICK TO CONTINUE finishes.
        """
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        # Missiles run out mid-round: eject, die, respawn, keep playing.
        t.on_event("missiles_empty", 60.0)
        t.on_fsm_transition("eject_started", "GAME_BATTLE", "GAME_BATTLE_EJECT", 61.0)
        t.on_fsm_transition("eject_complete", "GAME_BATTLE_EJECT", "GAME_BATTLE", 80.0)
        # Round actually ends on the click-to-continue screen.
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", 300.0)
        result = t.finalize()
        assert result["missions_click_to"] == 1
        assert result["missions_missiles_empty"] == 0
        # The mid-round fact is still recorded on the mission itself.
        assert result["missions"][0]["no_missiles_abort"] is True

    def test_missiles_empty_still_used_when_nothing_supersedes_it(self, tmp_path):
        """_pending_outcome remains the fallback for non-click_to endings."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("missiles_empty", 60.0)
        t.on_fsm_transition("some_other_trigger", "GAME_BATTLE", "GAME_UNKNOWN", 120.0)
        result = t.finalize()
        assert result["missions_missiles_empty"] == 1

    def test_events_outside_mission_only_go_to_totals(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        # Events before any mission starts
        t.on_event("respawn_detected", 0.0)
        t.on_event("flare_burst_deployed", 0.0)
        t.on_event("flare_reload", 0.0)
        result = t.finalize()
        assert result["total_respawns"] == 1
        assert result["total_flare_bursts"] == 1
        assert result["total_flare_reloads"] == 1
        assert result["missions_started"] == 0

    def test_events_accumulate_across_missions(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        for _ in range(3):
            _enter_battle(t, ts=0.0)
            t.on_event("respawn_detected", 1.0)
            _leave_battle(t, ts=5.0)
        result = t.finalize()
        assert result["total_respawns"] == 3


# ---------------------------------------------------------------------------
# Session aggregates
# ---------------------------------------------------------------------------

class TestSessionAggregates:
    def test_outcome_counts_sum_to_missions_started(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("click_to_detected", 5.0)
        _leave_battle(t, next_state="GAME_END_B", ts=10.0)
        _enter_battle(t, ts=20.0)
        t.on_event("missiles_empty", 25.0)
        _leave_battle(t, next_state="GAME_LOBBY", ts=30.0)
        result = t.finalize()
        total = (
            result["missions_click_to"]
            + result["missions_missiles_empty"]
            + result["missions_lobby_exit"]
            + result["missions_unknown_outcome"]
        )
        assert total == result["missions_started"]

    def test_zero_missions(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        result = t.finalize()
        assert result["missions_started"] == 0
        assert result["avg_mission_duration_s"] is None
        assert result["missions"] == []


# ---------------------------------------------------------------------------
# JSON serialisation
# ---------------------------------------------------------------------------

class TestJsonSerialisation:
    def test_json_written_to_output_dir(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        _leave_battle(t, ts=10.0)
        t.finalize(run_id="test_run_001")
        out_dir = tmp_path / "current"
        assert out_dir.exists()
        stats_files = list(out_dir.glob("run_*_stats.json"))
        assert len(stats_files) == 1
        assert stats_files[0].name == "run_test_run_001_stats.json"

    def test_json_content_valid(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("click_to_detected", 5.0)
        _leave_battle(t, next_state="GAME_END_B", ts=50.0)
        t.finalize(run_id="test_run_002")
        stats_file = tmp_path / "current" / "run_test_run_002_stats.json"
        data = json.loads(stats_file.read_text())
        assert data["missions_started"] == 1
        assert data["missions_click_to"] == 1
        assert data["wingman_version"] == "test"
        assert data["run_id"] == "test_run_002"
        assert len(data["missions"]) == 1
        assert data["missions"][0]["outcome"] == "click_to"

    def test_run_id_defaults_to_session_timestamp(self, tmp_path):
        t = _tracker(tmp_path)
        result = t.finalize()
        assert result["run_id"] != ""
        # Should look like YYYYMMDD_HHMMSS
        assert len(result["run_id"]) == 15
        assert result["run_id"][8] == "_"

    def test_finalize_idempotent_mission_count(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        # Session ends mid-mission
        r1 = t.finalize()
        assert r1["missions_started"] == 1
        assert r1["missions"][0]["outcome"] == "unknown"


# ---------------------------------------------------------------------------
# ADR 070 V5 — per-engagement survival
# ---------------------------------------------------------------------------

class TestMissileEngagements:
    """Per-ENGAGEMENT survival, the measure a per-mission death rate cannot
    give: missions mix engagements the evade touched with ones it never saw
    (2026-08-12: 8 evades across 12 missions), so per-mission deaths are
    dominated by deaths the evade had no part in."""

    def test_volley_alerts_group_into_one_engagement(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        # Alerts ~1.5s apart are ONE volley (measured cadence 1.3-1.7s).
        for ts in (100.0, 101.5, 103.0, 104.5):
            t.on_event("flare_burst_deployed", ts)
        eng = t.finalize()["missile_engagements"]
        assert eng["engagements"] == 1
        assert eng["detail"][0]["alerts"] == 4

    def test_separate_volleys_are_separate_engagements(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("flare_burst_deployed", 160.0)   # a minute later
        assert t.finalize()["missile_engagements"]["engagements"] == 2

    def test_evade_attributed_to_its_alert(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("missile_evade", 101.3)          # BT tick lag
        eng = t.finalize()["missile_engagements"]
        assert eng["evaded_total"] == 1
        assert eng["not_evaded_total"] == 0

    def test_death_in_window_counts_against_its_engagement(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("missile_evade", 101.3)
        t.on_event("respawn_detected", 104.0)
        eng = t.finalize()["missile_engagements"]
        assert eng["evaded_died"] == 1
        assert eng["evaded_survival"] == 0.0

    def test_death_outside_window_is_not_attributed(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("respawn_detected", 140.0)       # 40s later, unrelated
        eng = t.finalize()["missile_engagements"]
        assert eng["not_evaded_died"] == 0
        assert eng["not_evaded_survival"] == 1.0

    def test_survival_split_by_evade(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        # Evaded, survived.
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("missile_evade", 101.3)
        # Evaded, died.
        t.on_event("flare_burst_deployed", 200.0)
        t.on_event("missile_evade", 201.3)
        t.on_event("respawn_detected", 205.0)
        # Not evaded, died.
        t.on_event("flare_burst_deployed", 300.0)
        t.on_event("respawn_detected", 304.0)
        eng = t.finalize()["missile_engagements"]
        assert (eng["evaded_total"], eng["evaded_died"]) == (2, 1)
        assert (eng["not_evaded_total"], eng["not_evaded_died"]) == (1, 1)
        assert eng["evaded_survival"] == 0.5
        assert eng["not_evaded_survival"] == 0.0

    def test_no_engagements_reports_none_not_zero(self, tmp_path):
        """No data must not read as 0% survival."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        eng = t.finalize()["missile_engagements"]
        assert eng["engagements"] == 0
        assert eng["evaded_survival"] is None
        assert eng["not_evaded_survival"] is None

    def test_print_summary_with_engagements(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("missile_evade", 101.3)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "Missile engagements" in caplog.text
        assert "pursuit trial" not in caplog.text      # no trial engagement, no line

    def test_the_pursuit_trial_is_counted_by_arm(self, tmp_path):
        """ADR 163: by the arm drawn, whether or not the evade could start."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        # Evade arm, evaded, survived.
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("evade_trial_evade", 100.0)
        t.on_event("missile_evade", 100.0)
        # Evade arm, the evade could not start (a dive recovery), died.
        t.on_event("flare_burst_deployed", 200.0)
        t.on_event("evade_trial_evade", 200.0)
        t.on_event("respawn_detected", 204.0)
        # Control arm, died.
        t.on_event("flare_burst_deployed", 300.0)
        t.on_event("evade_trial_control", 300.0)
        t.on_event("respawn_detected", 303.0)
        # Outside the trial: no arm.
        t.on_event("flare_burst_deployed", 400.0)
        eng = t.finalize()["missile_engagements"]
        assert (eng["trial_evade_total"], eng["trial_evade_died"]) == (2, 1)
        assert (eng["trial_control_total"], eng["trial_control_died"]) == (1, 1)
        assert eng["trial_evade_survival"] == 0.5
        assert eng["trial_control_survival"] == 0.0
        assert [e["trial_arm"] for e in eng["detail"]] == ["evade", "evade", "control", None]

    def test_an_arm_attaches_only_to_its_own_engagement(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("evade_trial_control", 140.0)    # no engagement this recent
        eng = t.finalize()["missile_engagements"]
        assert eng["trial_control_total"] == 0
        assert eng["detail"][0]["trial_arm"] is None

    def test_the_summary_prints_the_trial_line(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("evade_trial_evade", 100.0)
        t.on_event("flare_burst_deployed", 200.0)
        t.on_event("evade_trial_control", 200.0)
        t.on_event("respawn_detected", 203.0)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert ("  pursuit trial   : evade arm 100%  (1/1), control arm   0%  (0/1)  (ADR 163)"
                in caplog.text)


# ---------------------------------------------------------------------------
# Operator, 2026-10-09: "i only want it to print total counts during wingman
# session summary" — the objectives the pursuit flew through.
# ---------------------------------------------------------------------------

class TestObjectivesFlownThrough:
    def test_the_summary_prints_the_sessions_totals(self, tmp_path, caplog):
        """The 2026-10-09 session's own totals."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary(objectives={
                "air_superiority": 29, "resupply": 23, "priority_target": 15})
        assert "Objectives flown  : 67  (flown through in pursuit; Design 015)" in caplog.text
        assert "\n  air superiority : 29\n" in caplog.text
        assert "\n  resupply        : 23\n" in caplog.text
        assert "\n  priority target : 15\n" in caplog.text

    def test_the_totals_are_printed_at_zero(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary(objectives={"air_superiority": 0, "resupply": 0, "priority_target": 0})
        assert "Objectives flown  : 0  " in caplog.text
        assert "  air superiority : 0" in caplog.text

    def test_a_kind_missing_from_the_totals_reads_zero(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary(objectives={"resupply": 2})
        assert "Objectives flown  : 2  " in caplog.text
        assert "  priority target : 0" in caplog.text

    def test_no_totals_no_block(self, tmp_path, caplog):
        """A replay lane, or a tally that could not be read at shutdown."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "Objectives flown" not in caplog.text

    def test_the_block_sits_in_the_summary_before_the_stats_path(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary(objectives={"air_superiority": 1, "resupply": 0, "priority_target": 0})
        summary = next(r.getMessage() for r in caplog.records
                       if "Wingman Session Summary" in r.getMessage())
        assert summary.index("Objectives flown") < summary.index("Stats saved to")

    def test_the_totals_are_not_written_to_the_stats_file(self, tmp_path):
        """Printed only: the operator asked for the summary, not the file."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        result = t.finalize()
        t.print_summary(objectives={"air_superiority": 3, "resupply": 1, "priority_target": 0})
        assert not any("objective" in key for key in result)


# ---------------------------------------------------------------------------
# ADR 076 — spawn-crash instrument
# ---------------------------------------------------------------------------

class TestSpawnCrashes:
    """Deaths in [min, window] after a post-respawn restart — the
    before/after measure for the ADR 076 spawn-attitude guard. Stamped off
    the existing restart_last_mission event so no new event names enter the
    replay/capture streams. ADR 082 adds the physical floor: the aircraft
    respawns airborne, so a sub-floor death is respawn re-detection churn,
    counted separately rather than dropped."""

    def test_death_soon_after_restart_counts(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 106.0)
        sc = t.finalize()["spawn_crashes"]
        assert sc["count"] == 1
        assert sc["died_after_s"] == [6.0]

    def test_death_outside_window_does_not_count(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 140.0)
        assert t.finalize()["spawn_crashes"]["count"] == 0

    def test_one_candidate_per_life(self, tmp_path):
        """The restart stamp is consumed by the first death — a later death
        without a new restart must not count against the old stamp."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 140.0)   # consumed, out of window
        t.on_event("respawn_detected", 141.0)   # no stamp — never counts
        assert t.finalize()["spawn_crashes"]["count"] == 0

    # -- ADR 082: the physical floor ---------------------------------------

    def test_sub_floor_death_is_redetect_not_crash(self, tmp_path):
        """0.2 s after restart: the aircraft cannot have reached terrain —
        this is the 2026-08-19 artifact class (22 events, median 0.2 s)."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 100.2)
        sc = t.finalize()["spawn_crashes"]
        assert sc["count"] == 0, "sub-floor death counted as a spawn crash"
        assert sc["immediate_redetects"] == 1
        assert sc["redetect_after_s"] == [0.2]

    def test_just_under_floor_is_redetect(self, tmp_path):
        """2.5 s — the slowest observed artifact — stays below the floor."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 102.5)
        sc = t.finalize()["spawn_crashes"]
        assert sc["count"] == 0
        assert sc["immediate_redetects"] == 1

    def test_at_floor_counts_as_crash(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 103.0)
        sc = t.finalize()["spawn_crashes"]
        assert sc["count"] == 1
        assert sc["immediate_redetects"] == 0

    def test_redetect_consumes_the_stamp(self, tmp_path):
        """A sub-floor redetect consumes the restart stamp like any other
        candidate — a later death must not also book against it."""
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 100.1)   # redetect, consumes stamp
        t.on_event("respawn_detected", 105.0)   # no stamp — counts as neither
        sc = t.finalize()["spawn_crashes"]
        assert sc["count"] == 0
        assert sc["immediate_redetects"] == 1

    def test_summary_reports_both_counts(self, tmp_path, caplog):
        import logging
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("restart_last_mission", 100.0)
        t.on_event("respawn_detected", 100.2)
        t.finalize()
        with caplog.at_level(logging.INFO):
            t.print_summary()
        assert "Spawn crashes" in caplog.text
        assert "redetect churn" in caplog.text

    def test_death_with_no_restart_is_not_a_spawn_crash(self, tmp_path):
        t = _tracker(tmp_path)
        _enter_battle(t)
        t.on_event("respawn_detected", 100.0)
        assert t.finalize()["spawn_crashes"]["count"] == 0


# ---------------------------------------------------------------------------
# Round performance: the end-of-round PERFORMANCE panel (operator, 2026-10-26)
# ---------------------------------------------------------------------------

class TestRoundPerformance:
    @staticmethod
    def _round_ended_by_click_to(t, start):
        _enter_battle(t, ts=start)
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", start + 300.0)

    def test_the_rounds_are_totalled(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round_ended_by_click_to(t, 0.0)
        t.record_round_performance(RoundPerformance(163, 1, 2, 0))
        self._round_ended_by_click_to(t, 400.0)
        t.record_round_performance(None)
        self._round_ended_by_click_to(t, 800.0)
        t.record_round_performance(RoundPerformance(420, 3, 1, 2))
        result = t.finalize()
        assert result["round_performance"] == {
            "rounds_read": 2, "rounds_unread": 1, "rounds_taken_over": 0,
            "score": 583, "kills": 4, "deaths": 3, "assists": 2}
        assert [m["performance"] for m in result["missions"]] == [
            {"score": 163, "kills": 1, "deaths": 2, "assists": 0},
            None,
            {"score": 420, "kills": 3, "deaths": 1, "assists": 2}]

    def test_a_reading_no_round_waits_for_is_not_counted(self, tmp_path):
        """AI-005-3. Started on the end screen, no mission to book it on."""
        t = _tracker(tmp_path)
        t.record_round_performance(RoundPerformance(90, 0, 1, 1))
        t.record_round_performance(None)
        perf = t.finalize()["round_performance"]
        assert (perf["rounds_read"], perf["rounds_unread"], perf["score"]) == (0, 0, 0)

    def test_a_round_is_booked_once(self, tmp_path):
        """AI-005-3. A second reading for one round, or one after a lobby exit,
        is not counted and not written over the round's own."""
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round_ended_by_click_to(t, 0.0)
        t.record_round_performance(RoundPerformance(163, 1, 2, 0))
        t.record_round_performance(RoundPerformance(50, 0, 0, 0))
        _enter_battle(t, ts=400.0)
        _leave_battle(t, next_state="GAME_LOBBY", ts=500.0)
        t.record_round_performance(RoundPerformance(70, 0, 1, 0))
        result = t.finalize()
        assert result["missions"][0]["performance"]["score"] == 163
        assert result["missions"][1]["performance"] is None
        assert (result["round_performance"]["rounds_read"],
                result["round_performance"]["score"]) == (1, 163)

    def test_a_second_click_through_books_no_unread_round(self, tmp_path):
        """2026-10-28: one round, two click-throughs, two unread lines; the
        summary counted 28 rounds for 24."""
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round_ended_by_click_to(t, 0.0)
        t.record_round_performance(None)
        t.record_round_performance(None)
        perf = t.finalize()["round_performance"]
        assert (perf["rounds_read"], perf["rounds_unread"]) == (0, 1)

    def test_a_round_awaits_its_reading_until_it_is_tried(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        assert not t.round_awaits_reading()               # no round yet
        _enter_battle(t, ts=0.0)
        assert not t.round_awaits_reading()               # still flying
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", 300.0)
        assert t.round_awaits_reading()
        t.record_round_performance(None)
        assert not t.round_awaits_reading()               # tried once
        _enter_battle(t, ts=400.0)
        _leave_battle(t, next_state="GAME_LOBBY", ts=500.0)
        assert not t.round_awaits_reading()               # a lobby exit has no end screen

    def test_the_summary_prints_the_totals_and_per_round(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        t._startup_done = True
        for start, reading in ((0.0, RoundPerformance(163, 1, 2, 0)),
                               (400.0, RoundPerformance(420, 3, 1, 2)), (800.0, None)):
            self._round_ended_by_click_to(t, start)
            t.record_round_performance(reading)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert ("Round performance : 2 of 3 rounds read  "
                "(the end-of-round PERFORMANCE panel)") in caplog.text
        assert "  score           : 583  (291.5 per round read)" in caplog.text
        assert ("  K / D / A       : 4 / 3 / 2  (2.0 / 1.5 / 1.0 per round read)"
                in caplog.text)

    def test_a_round_taken_over_is_left_out_of_the_totals(self, tmp_path, caplog):
        """Operator, 2026-10-29: not wingman's flying. The reading stays on the
        round's record; every round figure leaves it out."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_fsm_transition("manual_takeover", "GAME_BATTLE", "GAME_BATTLE_MANUAL", 100.0)
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE_MANUAL", "GAME_END_B", 300.0)
        t.record_round_performance(RoundPerformance(900, 6, 1, 2))
        self._round_ended_by_click_to(t, 400.0)
        t.record_round_performance(RoundPerformance(200, 1, 3, 0))
        result = t.finalize()
        assert result["round_performance"] == {
            "rounds_read": 1, "rounds_unread": 0, "rounds_taken_over": 1,
            "score": 200, "kills": 1, "deaths": 3, "assists": 0}
        assert result["missions"][0]["performance"]["score"] == 900
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "Round performance : 1 of 1 rounds read" in caplog.text
        assert "  taken over      : 1  (a manual takeover; left out of these figures)" in caplog.text

    def test_with_no_round_read_only_the_count_is_printed(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round_ended_by_click_to(t, 0.0)
        t.record_round_performance(None)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "Round performance : 0 of 1 rounds read" in caplog.text
        assert "K / D / A" not in caplog.text


# ---------------------------------------------------------------------------
# ADR 165: the evade trial draws its arm per round, so each round carries one
# ---------------------------------------------------------------------------

class TestEvadeTrialRounds:
    @staticmethod
    def _round(t, start, arm, reading):
        """A round that ends on the end screen, with one trial engagement of `arm`
        (None: no trial engagement), then its PERFORMANCE reading."""
        _enter_battle(t, ts=start)
        t.on_event("flare_burst_deployed", start + 100.0)
        if arm is not None:
            t.on_event(f"evade_trial_{arm}", start + 100.0)
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", start + 300.0)
        t.record_round_performance(reading)

    def test_a_round_taken_over_is_no_trial_round(self, tmp_path):
        """Operator, 2026-10-29: a takeover round is not wingman's flying."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("evade_trial_control", 100.0)
        t.on_fsm_transition("manual_takeover", "GAME_BATTLE", "GAME_BATTLE_MANUAL", 150.0)
        t.on_fsm_transition("click_to_detected", "GAME_BATTLE_MANUAL", "GAME_END_B", 300.0)
        t.record_round_performance(RoundPerformance(900, 6, 1, 2))
        self._round(t, 400.0, "control", RoundPerformance(200, 1, 3, 0))
        control = t._trial_rounds()["control"]
        assert (control["rounds"], control["rounds_read"], control["score"]) == (1, 1, 200)

    def test_a_round_keeps_the_arm_of_its_first_trial_engagement(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("flare_burst_deployed", 100.0)          # outside the trial
        t.on_event("flare_burst_deployed", 200.0)
        t.on_event("evade_trial_control", 200.0)
        t.on_event("flare_burst_deployed", 300.0)
        t.on_event("evade_trial_control", 300.0)
        _leave_battle(t, ts=400.0)
        _enter_battle(t, ts=500.0)                          # no trial engagement
        _leave_battle(t, ts=600.0)
        assert [m["trial_arm"] for m in t.finalize()["missions"]] == ["control", None]

    def test_an_arm_outside_a_mission_marks_no_round(self, tmp_path):
        t = _tracker(tmp_path)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("evade_trial_evade", 100.0)
        result = t.finalize()
        assert result["missions"] == []
        assert result["evade_trial_rounds"]["evade"]["rounds"] == 0

    def test_the_rounds_are_summed_by_arm(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round(t, 0.0, "evade", RoundPerformance(400, 2, 3, 2))
        self._round(t, 1000.0, "control", RoundPerformance(300, 1, 2, 1))
        self._round(t, 2000.0, "evade", None)
        self._round(t, 3000.0, "evade", RoundPerformance(200, 1, 1, 0))
        self._round(t, 4000.0, None, RoundPerformance(999, 9, 9, 9))
        result = t.finalize()
        assert result["evade_trial_rounds"] == {
            "evade": {"rounds": 3, "rounds_read": 2,
                      "score": 600, "kills": 3, "deaths": 4, "assists": 2},
            "control": {"rounds": 1, "rounds_read": 1,
                        "score": 300, "kills": 1, "deaths": 2, "assists": 1}}
        # The panel's own totals still count every round.
        assert result["round_performance"]["score"] == 1899

    def test_a_round_that_did_not_reach_the_end_screen_is_in_neither(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=0.0)
        t.on_event("flare_burst_deployed", 100.0)
        t.on_event("evade_trial_evade", 100.0)
        _leave_battle(t, next_state="GAME_LOBBY", ts=200.0)
        assert t.finalize()["evade_trial_rounds"]["evade"]["rounds"] == 0

    def test_the_summary_prints_each_arms_rounds(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round(t, 0.0, "evade", RoundPerformance(400, 2, 3, 2))
        self._round(t, 1000.0, "evade", None)
        self._round(t, 2000.0, "evade", RoundPerformance(200, 1, 1, 0))
        self._round(t, 3000.0, "control", None)
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert ("\n  evade arm       : 2 of 3 rounds read: score 300.0, "
                "K / D / A 1.5 / 2.0 / 1.0 per round read  (ADR 165)\n") in caplog.text
        assert "\n  control arm     : 0 of 1 rounds read  (ADR 165)\n" in caplog.text

    def test_no_arm_lines_without_a_trial_round(self, tmp_path, caplog):
        t = _tracker(tmp_path)
        t._startup_done = True
        self._round(t, 0.0, None, RoundPerformance(400, 2, 3, 2))
        t.finalize()
        with caplog.at_level("INFO"):
            t.print_summary()
        assert "Round performance : 1 of 1 rounds read" in caplog.text
        assert "evade arm" not in caplog.text


# ---------------------------------------------------------------------------
# ADR 167: the jet of each round
# ---------------------------------------------------------------------------

def _finish(t, name="x", path=None):
    return t.finalize(run_id=name)["missions"]


def test_a_round_carries_the_jet_read_in_its_lobby(tmp_path):
    t = _tracker(tmp_path)
    t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_LOBBY", 0.0)
    t.record_jet("J-10 FIREBIRD")
    _enter_battle(t, ts=1.0)
    _leave_battle(t, ts=2.0)
    assert _finish(t)[0]["tags"] == {"jet": "J-10 FIREBIRD"}


def test_a_mission_restarted_without_a_click_keeps_its_jet(tmp_path):
    """2026-10-31: the operator's double `n` forced GAME_LOBBY in a battle.
    The round went on as a second mission, the one that gets its score, and no PLAY
    click came between them to read the jet again."""
    t = _tracker(tmp_path)
    t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_LOBBY", 0.0)
    t.record_jet("KF-21 BORAMAE")
    _enter_battle(t, ts=1.0)
    t.on_fsm_transition("n", "GAME_BATTLE", "GAME_LOBBY", 2.0)
    t.on_fsm_transition("x", "GAME_LOBBY", "GAME_STARTING", 3.0)
    t.on_fsm_transition("x", "GAME_STARTING", "GAME_BATTLE", 4.0)
    _leave_battle(t, ts=5.0)
    assert [m["tags"] for m in _finish(t)] == [{"jet": "KF-21 BORAMAE"}] * 2


def test_a_jet_changed_in_the_wait_flies_the_round_that_follows(tmp_path):
    """ADR 168: the click's reading is replaced before the mission takes its tag."""
    t = _tracker(tmp_path)
    t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_LOBBY", 0.0)
    t.record_jet("J-10 FIREBIRD")
    t.on_fsm_transition("x", "GAME_LOBBY", "GAME_WAITING", 1.0)
    t.record_jet("KF-21 BORAMAE")
    assert t.jet == "KF-21 BORAMAE"
    _enter_battle(t, ts=2.0)
    _leave_battle(t, ts=3.0)
    assert _finish(t)[0]["tags"] == {"jet": "KF-21 BORAMAE"}


def test_the_next_click_replaces_the_jet(tmp_path):
    t = _tracker(tmp_path)
    t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_LOBBY", 0.0)
    t.record_jet("J-10 FIREBIRD")
    _enter_battle(t, ts=1.0)
    _leave_battle(t, ts=2.0)
    t.on_fsm_transition("x", "GAME_END_B", "GAME_LOBBY", 3.0)
    t.record_jet(None)
    t.record_jet("KF-21 BORAMAE")
    _enter_battle(t, ts=4.0)
    _leave_battle(t, ts=5.0)
    assert [m["tags"] for m in _finish(t)] == [{"jet": "J-10 FIREBIRD"},
                                               {"jet": "KF-21 BORAMAE"}]


def test_a_failed_read_drops_the_last_jet(tmp_path):
    t = _tracker(tmp_path)
    t.on_fsm_transition("x", "GAME_UNKNOWN", "GAME_LOBBY", 0.0)
    t.record_jet("J-10 FIREBIRD")
    t.record_jet(None)
    _enter_battle(t, ts=1.0)
    _leave_battle(t, ts=2.0)
    assert _finish(t)[0]["tags"] == {}


# ---------------------------------------------------------------------------
# ADR 171 mission trial: the round's mission, as a tag
# ---------------------------------------------------------------------------

class TestMissionTrialTag:
    def test_an_arm_drawn_in_the_round_tags_it(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        t.record_jet("J-20 MIGHTY DRAGON")
        _enter_battle(t, ts=100.0)
        t.on_event("mission_arm_acs", 100.4)
        _leave_battle(t, ts=400.0)
        tags = t.finalize()["missions"][0]["tags"]
        assert tags == {"jet": "J-20 MIGHTY DRAGON", "mission": "acs"}

    def test_an_arm_drawn_just_before_the_round_opens_tags_it(self, tmp_path):
        t = _tracker(tmp_path)
        t._startup_done = True
        t.on_event("mission_arm_j20", 99.0)
        _enter_battle(t, ts=100.0)
        _leave_battle(t, ts=400.0)
        assert t.finalize()["missions"][0]["tags"].get("mission") == "j20"

    def test_the_terrain_trial_arm_tags_the_round_beside_the_mission(self, tmp_path):
        """ADR 172: both trials draw at the same round start, before or after it opens."""
        t = _tracker(tmp_path)
        t._startup_done = True
        t.on_event("agree_arm_holdoff", 99.5)
        _enter_battle(t, ts=100.0)
        t.on_event("mission_arm_acs", 100.4)
        _leave_battle(t, ts=400.0)
        _enter_battle(t, ts=500.0)
        t.on_event("agree_arm_override", 500.2)
        _leave_battle(t, ts=800.0)
        first, second = t.finalize()["missions"]
        assert first["tags"] == {"agree_resupply": "holdoff", "mission": "acs"}
        assert second["tags"] == {"agree_resupply": "override"}

    def test_the_map_trial_arm_tags_the_round(self, tmp_path):
        """ADR 174: the map warning's arm tags each round, beside the others."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=100.0)
        t.on_event("map_arm_map", 100.1)
        t.on_event("agree_arm_override", 100.2)
        _leave_battle(t, ts=400.0)
        _enter_battle(t, ts=500.0)
        t.on_event("map_arm_control", 500.1)
        _leave_battle(t, ts=800.0)
        first, second = t.finalize()["missions"]
        assert first["tags"] == {"map_warning": "map", "agree_resupply": "override"}
        assert second["tags"] == {"map_warning": "control"}

    def test_the_known_air_trial_arm_tags_the_round(self, tmp_path):
        """ADR 214: the known-air escape's arm tags each round, beside the others."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=100.0)
        t.on_event("map_arm_map", 100.1)
        t.on_event("escape_arm_escape", 100.2)
        _leave_battle(t, ts=400.0)
        _enter_battle(t, ts=500.0)
        t.on_event("escape_arm_control", 500.1)
        _leave_battle(t, ts=800.0)
        first, second = t.finalize()["missions"]
        assert first["tags"] == {"map_warning": "map", "known_air": "escape"}
        assert second["tags"] == {"known_air": "control"}

    def test_the_gun_aim_trial_arm_tags_the_round(self, tmp_path):
        """Design 021 Phase 3: the gun aim arm tags each round, beside the others."""
        t = _tracker(tmp_path)
        t._startup_done = True
        t.on_event("gun_arm_ring", 99.6)
        _enter_battle(t, ts=100.0)
        t.on_event("map_arm_map", 100.1)
        _leave_battle(t, ts=400.0)
        _enter_battle(t, ts=500.0)
        t.on_event("gun_arm_marker", 500.1)
        _leave_battle(t, ts=800.0)
        first, second = t.finalize()["missions"]
        assert first["tags"] == {"gun_aim": "ring", "map_warning": "map"}
        assert second["tags"] == {"gun_aim": "marker"}

    def test_the_closing_brake_arm_tags_the_round(self, tmp_path):
        """ADR 179: the closing brake's arm tags each round, beside the others."""
        t = _tracker(tmp_path)
        t._startup_done = True
        _enter_battle(t, ts=100.0)
        t.on_event("brake_arm_brake", 100.1)
        t.on_event("gun_arm_ring", 100.2)
        _leave_battle(t, ts=400.0)
        _enter_battle(t, ts=500.0)
        t.on_event("brake_arm_control", 500.1)
        _leave_battle(t, ts=800.0)
        first, second = t.finalize()["missions"]
        assert first["tags"] == {"close_brake": "brake", "gun_aim": "ring"}
        assert second["tags"] == {"close_brake": "control"}

    def test_no_card_deaths_are_counted_by_round(self, tmp_path):
        """ADR 172: the kill card's verdict per round, the trial's crash count."""
        t = _tracker(tmp_path)
        t._startup_done = True
        t.on_event("death_card_no_card", 50.0)        # before any round: not counted
        _enter_battle(t, ts=100.0)
        t.on_event("death_card_no_card", 150.0)
        t.on_event("death_card_enemy", 200.0)
        t.on_event("death_card_no_card", 250.0)
        _leave_battle(t, ts=400.0)
        assert t.finalize()["missions"][0]["no_card_deaths"] == 2

    def test_a_stale_arm_does_not_tag_a_later_round(self, tmp_path):
        """A draw with no round after it (a launch that never reached battle) must not
        put its arm on the next round, which may be another jet's."""
        t = _tracker(tmp_path)
        t._startup_done = True
        t.on_event("mission_arm_acs", 50.0)
        _enter_battle(t, ts=100.0)
        _leave_battle(t, ts=400.0)
        assert "mission" not in t.finalize()["missions"][0]["tags"]
