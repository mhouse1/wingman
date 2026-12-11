"""ADR 210: an empty-rack search comes down to a ring's height (Anomaly 017)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import yaml

from tests.test_golden_follow import _ctrl_for_tick, _fixes, _tick_handler
from tests.test_golden_path import T0, _east_path, _golden
from tests.test_pursuit_mode import (_AnalyzerStub, _FrameCapture, _make_ctrl, _TrackerStub,
                                     _wait_for_pursuit_to_settle)
from wingman import controller as controller_module
from wingman.config_schema import schema_default
from wingman.golden_follow import CONTROL, GoldenFollower, RingDescent, descent_ring
from wingman.golden_path import GoldenArena, GoldenPaths
from wingman.telemetry import TelemetrySignal, TelemetrySnapshot
from wingman.tick_handlers import BehaviorTreeHandler

_CFG = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "wingman" / "config.yaml").read_text())


def _law(**kw) -> RingDescent:
    args = dict(margin_m=300.0, start_above_m=200.0, ttg_s=45.0, max_down_deg=20.0,
                min_gap_s=2.5, min_pull_kph=450.0, max_s=90.0, max_ring_m=6000.0)
    args.update(kw)
    return RingDescent(**args)


# --- the law ---------------------------------------------------------------------------------

def test_the_zoom_after_a_recovery_climb_gets_a_down_pulse():
    """2026-12-06 09:39 (the operator's 'v' screenshot): Crimson Canyon, every rack empty, the
    emergency climb handed back and the aircraft zoomed to 2,650 m and circled at about 2,450 m
    for 59 s over ring heights near 410 m. Nothing pushed the nose down past -8 deg."""
    law = _law()
    assert law.update(0.0, 2481.0, +100.0, +46.0, 1, 600.0, 410.0) == "down"
    assert law.active and law.target_m == pytest.approx(710.0)
    assert "down to 710 m" in law.started


def test_it_does_not_start_near_the_ring_height():
    law = _law()
    assert law.update(0.0, 900.0, -5.0, -2.0, 1, 600.0, 410.0) is None      # 190 m over 710
    assert not law.active
    assert law.update(0.0, 911.0, -5.0, -2.0, 2, 600.0, 410.0) == "down"    # 201 m over


def test_the_descent_is_paced_by_time_to_ground_so_the_hard_recovery_does_not_fire():
    """The tree's hard recovery fires under 30 s to ground. A fixed -20 deg at 600 KPH (57 m/s)
    trips it under about 1,700 m; the law's fastest descent is the altitude over 45 s."""
    law = _law()
    assert law.update(0.0, 2500.0, -30.0, -10.0, 1, 600.0, 410.0) == "hold"   # 30 of 55.6: enough
    law = _law()
    assert law.update(0.0, 2500.0, -20.0, -8.0, 1, 600.0, 410.0) == "down"    # 20 under 55.6/2
    assert law.update(3.0, 1500.0, -40.0, -15.0, 2, 600.0, 410.0) == "up"     # fastest 33 m/s
    assert law.update(6.0, 1200.0, -20.0, -8.0, 3, 600.0, 410.0) == "hold"    # 20 within 13 to 27
    recover_below = _CFG["behavior_tree"]["climb"]["recover_below_time_s"]
    assert _CFG["terrain_service"]["golden_paths"]["follow"].get(
        "ring_descent_ttg_s", schema_default(
            "terrain_service.golden_paths.follow.ring_descent_ttg_s")) > recover_below


def test_no_pull_at_a_stalling_speed():
    law = _law()
    law.update(0.0, 2500.0, -30.0, -10.0, 1, 600.0, 410.0)
    assert law.update(3.0, 1500.0, -60.0, -40.0, 2, 300.0, 410.0) == "hold"


def test_one_pulse_per_sample_and_not_sooner_than_the_gap():
    law = _law()
    assert law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, 410.0) == "down"
    assert law.update(1.0, 2500.0, +20.0, +10.0, 2, 600.0, 410.0) == "hold"   # inside the gap
    assert law.update(3.0, 2500.0, +20.0, +10.0, 2, 600.0, 410.0) == "hold"   # the same sample
    assert law.update(3.1, 2480.0, +10.0, +5.0, 3, 600.0, 410.0) == "down"


def test_a_restart_does_not_reopen_the_pulse_gap():
    """2026-12-06 14:50:44: the control arm's descent started and stopped 0.2 s apart as the run
    left its blind search. Each restart must not allow a fresh pulse inside the gap."""
    law = _law()
    assert law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, 410.0) == "down"
    law.stop("a marker or a target in view, or the racks re-armed")
    assert law.update(0.5, 2500.0, +20.0, +10.0, 2, 600.0, 410.0) == "hold"
    assert law.active, "restarted, but inside the gap"
    assert law.update(2.6, 2480.0, +10.0, +5.0, 3, 600.0, 410.0) == "down"


def test_a_closing_map_withholds_the_down_pulse():
    law = _law()
    assert law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, 410.0, closing=True) == "hold"
    assert law.active, "still descending; only the push is withheld"


def test_it_ends_at_the_target_and_after_the_time_limit():
    law = _law()
    law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, 410.0)
    assert law.update(3.0, 700.0, -10.0, -5.0, 2, 600.0, 410.0) is None
    assert not law.active and "the target 710 m" in law.ended
    law = _law(max_s=10.0)
    law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, 410.0)
    assert law.update(10.0, 2400.0, -10.0, -5.0, 2, 600.0, 410.0) is None
    assert law.ended.startswith("time limit")


def test_a_higher_ring_on_the_way_down_does_not_end_the_descent():
    """2026-12-07 03:37, Crucible: the descent started for ring 0 (642 m, down to 942 m), then the
    ring fed switched to ring 1 (about 1,700 m) and the descent ended "at 1949 m, the target
    2000 m". All 10 descents that ended "at the target" from 2026-12-06 13:51 to 12-07 07:05 were
    such a switch (Anomaly 017). The target only falls."""
    law = _law()
    law.update(0.0, 2071.0, -3.0, -1.0, 1, 600.0, 642.0)
    assert law.active and law.target_m == pytest.approx(942.0)
    law.update(3.0, 1949.0, -5.0, -2.0, 2, 600.0, 1700.0)
    assert law.active and law.target_m == pytest.approx(942.0)
    law.update(6.0, 1900.0, -5.0, -2.0, 3, 600.0, 400.0)       # a lower ring still lowers it
    assert law.active and law.target_m == pytest.approx(700.0)
    assert law.update(9.0, 690.0, -5.0, -2.0, 4, 600.0, 1700.0) is None
    assert law.ended == "at 690 m, the target 700 m"



# --- CR-020-05: the ground under the descent ---------------------------------------------------

def test_the_descent_stops_over_the_ground_whatever_the_ring():
    """A ring 4 km off at 642 m set a target under a 1,700 m plateau: the HUD altitude is the
    map's height, not the height over the ground."""
    law = _law()
    assert law.update(0.0, 2100.0, -5.0, -2.0, 1, 600.0, 410.0, ground=1700.0) is None
    assert not law.active, "2,100 m is within start_above_m of the ground plus the margin"
    assert law.update(0.0, 2500.0, -5.0, -2.0, 2, 600.0, 410.0, ground=1700.0) == "down"
    assert "down to 2000 m (the ground 1700 m)" in law.started
    assert law.target_m == pytest.approx(710.0), "the ring's own target is kept"
    assert law.update(3.0, 1990.0, -5.0, -2.0, 3, 600.0, 410.0, ground=1700.0) is None
    assert not law.active and "the target 2000 m (the ground 1700 m)" in law.ended


def test_the_descent_is_paced_by_the_height_over_the_ground():
    """800 m over a 1,700 m plateau is 800 m of room, not 2,500: at 45 s to ground the fastest
    descent is 17.8 m/s, not 55.6."""
    assert _law().update(0.0, 2500.0, -20.0, -8.0, 1, 600.0, 410.0) == "down"
    assert _law().update(0.0, 2500.0, -20.0, -8.0, 1, 600.0, 410.0, ground=1700.0) == "up"
    assert _law().fastest_mps(800.0) == pytest.approx(800.0 / 45.0)


def test_ground_that_rises_under_the_descent_ends_it():
    law = _law()
    assert law.update(0.0, 2500.0, -5.0, -2.0, 1, 600.0, 410.0, ground=300.0) == "down"
    assert law.update(3.0, 2400.0, -5.0, -2.0, 2, 600.0, 410.0, ground=2200.0) is None
    assert not law.active and "(the ground 2200 m)" in law.ended


class _GroundAhead:
    def __init__(self, ahead):
        self.ahead = ahead

    def ground_ahead(self, _now):
        if isinstance(self.ahead, Exception):
            raise self.ahead
        return self.ahead


@pytest.mark.parametrize("under, ahead, handed", [
    (None, None, None),
    (300.0, None, 300.0),
    (300.0, 1700.0, 1700.0),         # the higher of under the fix and along the track
    (900.0, 400.0, 900.0),
    (300.0, RuntimeError("no map"), 300.0),
])
def test_the_tick_hands_the_highest_ground_to_the_controller(tmp_path, monkeypatch,
                                                             under, ahead, handed):
    from wingman.terrain_service import Fix, TerrainReading
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    handler = _tick_handler(tmp_path, ctrl)
    handler._terrain = _GroundAhead(ahead)
    ctrl._resupply_run_active = True
    for k, z in enumerate((-3100.0, -2800.0, -2500.0)):
        handler._observe_golden("TEST MAP", TerrainReading(
            fix=Fix(T0 + 1.5 * k, 700.0, z, 0.9, 0.4), ground=under), 1500.0, 0.0)
    assert ctrl._ring_height[5] == handed


def test_without_a_ring_height_nothing_flies():
    law = _law()
    assert law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, None) is None
    law.update(0.0, 2500.0, +20.0, +10.0, 1, 600.0, 410.0)
    assert law.update(1.0, 2500.0, +20.0, +10.0, 2, 600.0, None) is None
    assert law.ended == "no ring height"


# --- the shipped config ----------------------------------------------------------------------

def test_the_ring_return_and_the_ring_descent_are_off():
    """ADR 210: over 325 rounds from 2026-12-04 19:11 the ring return's arm re-armed 41 times in
    167 rounds against 64 in 158 (p 0.032); ADR 206 Validation 3 turns it off. ADR 210
    Validation 4 (2026-12-07): a crash 9 s after a descent pulse on Crucible turns the descent
    off."""
    follow = _CFG["terrain_service"]["golden_paths"]["follow"]
    assert follow["share"] == 0.5
    assert follow["ring_return"] is False and follow["follow_paths"] is False
    assert follow["ring_descent"] is False
    assert schema_default("terrain_service.golden_paths.follow.ring_descent") is False
    f = GoldenFollower(follow)
    assert not f.ring_return and not f.follow_paths


# --- the tick hands the ring's height to the controller ---------------------------------------

def test_the_tick_hands_a_rings_height_to_the_controller(tmp_path, monkeypatch):
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    handler = _tick_handler(tmp_path, ctrl)
    ctrl._resupply_run_active = True
    _fixes(handler, 0.0)
    ring, alt, ring_m, closing, _ts, ground = ctrl._ring_height
    assert ring == 0 and alt == pytest.approx(1500.0) and 0 < ring_m < 4000 and closing is False
    assert ground is None, "no terrain service, and the reading has no ground"


def test_the_descent_aims_for_the_lowest_ring_within_reach():
    """Ring 0 is near and high, ring 1 farther and low, ring 2 the lowest but out of reach, and
    ring 3 has no height until a golden path gives it one."""
    sites = [[2200.0, 0.0, 1700.0], [-4000.0, 0.0, 642.0], [0.0, 8000.0, 100.0], [0.0, -3000.0]]
    arena = GoldenArena.from_json({"paths": [], "sites": sites})
    assert descent_ring(arena, 0.0, 0.0, 6000.0) == (1, 642.0, pytest.approx(4000.0))
    arena = GoldenArena.from_json({"paths": [_east_path(7, 3, 0.5, alt=500.0)], "sites": sites})
    assert descent_ring(arena, 0.0, 0.0, 6000.0) == (3, pytest.approx(500.0), pytest.approx(3000.0))
    assert descent_ring(arena, 0.0, 0.0, 1000.0) is None
    assert descent_ring(None, 0.0, 0.0, 6000.0) is None


def test_the_tick_hands_the_lowest_ring_in_reach_not_the_ring_ahead(tmp_path, monkeypatch):
    """Flying north at x=700: ring 0 (1,700 m) lies 43 deg right, so it is the ring ahead that
    GOLDENPATH names; ring 1 (642 m) lies behind the left wing, 4.5 km off. The descent gets ring 1
    on every fix, whichever way the aircraft points."""
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    handler = BehaviorTreeHandler(None, ctrl, {})
    handler.set_golden_paths(GoldenPaths(_golden(
        tmp_path, [], sites=((3000.0, 0.0, 1700.0), (-3000.0, 0.0, 642.0)))))
    ctrl._resupply_run_active = True
    _fixes(handler, 0.0)
    ring, alt, ring_m, _closing, _ts, _ground = ctrl._ring_height
    assert ring == 1 and alt == pytest.approx(642.0) and ring_m == pytest.approx(4465.4, abs=1.0)


def test_no_ring_in_reach_hands_over_no_height(tmp_path, monkeypatch):
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=1.0)
    handler = BehaviorTreeHandler(None, ctrl, {})
    handler.set_golden_paths(GoldenPaths(_golden(
        tmp_path, [], sites=((9000.0, 0.0, 400.0), (-9000.0, 0.0, 642.0)))))
    ctrl._resupply_run_active = True
    _fixes(handler, 0.0)
    ring, alt, ring_m, _closing, _ts, _ground = ctrl._ring_height
    assert ring is None and alt is None and ring_m == float("inf")


def test_with_the_trial_off_no_height_is_handed_over(tmp_path, monkeypatch):
    ctrl, _ = _ctrl_for_tick(monkeypatch, share=0.0)
    handler = _tick_handler(tmp_path, ctrl)
    ctrl._resupply_run_active = True
    _fixes(handler, 0.0)
    assert ctrl._ring_height is None


# --- the pursuit loop -------------------------------------------------------------------------

class _HighAndClimbing(_AnalyzerStub):
    """Every rack empty, 2,500 m and climbing at 600 KPH; a new altitude sample on every read."""

    def __init__(self):
        super().__init__(ammo=0)

    def get_telemetry(self):
        now = time.time()
        return TelemetrySnapshot(
            speed=TelemetrySignal(value=600, ts=now, stable_value=600.0, rate=0.0),
            altitude=TelemetrySignal(value=2500, ts=now, stable_value=2500.0, rate=+40.0),
            taken_at_s=now, stale_after_s=6.0)


def _blind_search(monkeypatch, caplog, *, arm=None, ring_alt=410.0, ground=None):
    caplog.set_level("DEBUG", logger="wingman.controller")
    monkeypatch.setattr(controller_module, "find_resupply_marker", lambda _frame, **_kw: None)
    monkeypatch.setattr(controller_module.cv2, "imwrite", lambda path, frame: True)
    ctrl = _make_ctrl(monkeypatch, analyzer=_HighAndClimbing(), capture=_FrameCapture(),
                      pursuit_enabled=True, pursuit_max_duration_s=5.0,
                      sustained_hold_enabled=True, empty_confirm_reads=1,
                      resupply_priority_actuate=True)
    ctrl.set_target_tracker(_TrackerStub(visible=False))
    ctrl.configure_golden_follow({"share": 1.0, "ring_descent": True})
    ctrl._round_note = None
    ctrl.golden_follow_new_round()
    if arm is not None:
        ctrl._golden_follow_trial.arm = arm
    stop = threading.Event()

    def feed():                                  # a fix every 0.3 s, as the tick would
        while not stop.wait(0.3):
            ctrl.set_ring_height(3, ring_alt, 2500.0, ground=ground)
    ctrl.set_ring_height(3, ring_alt, 2500.0, ground=ground)
    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    ctrl.pursue_and_engage(weapon_already_switched=True)
    try:
        time.sleep(1.5)
    finally:
        stop.set()
        ctrl._eject_stop.set()
        _wait_for_pursuit_to_settle(ctrl)
        feeder.join(timeout=2.0)
    return caplog.text


def test_the_follow_arm_pushes_the_nose_down_toward_the_ring(monkeypatch, caplog):
    text = _blind_search(monkeypatch, caplog)
    assert "RINGDESCENT[follow]: start ring=3 at 2500 m, the ring 410 m, down to 710 m" in text
    assert "RINGDESCENT[follow]: down pulse" in text
    assert "nose_down - pressing" in text[text.index("RINGDESCENT[follow]: down pulse"):]


def test_the_control_arm_logs_the_descent_and_presses_nothing(monkeypatch, caplog):
    text = _blind_search(monkeypatch, caplog, arm=CONTROL)
    assert "RINGDESCENT[control]: start ring=3" in text
    assert "nose_down - pressing" not in text


def test_a_ring_near_the_aircrafts_height_starts_nothing(monkeypatch, caplog):
    text = _blind_search(monkeypatch, caplog, ring_alt=2100.0)
    assert "RINGDESCENT" not in text


def test_a_descent_over_high_ground_is_not_started(monkeypatch, caplog):
    """CR-020-05: 2,500 m over 2,300 m ground is 200 m of room, under the margin and the start."""
    text = _blind_search(monkeypatch, caplog, ground=2300.0)
    assert "RINGDESCENT" not in text
