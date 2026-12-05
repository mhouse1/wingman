"""Design 017 phase 5b, offline: the pass over the GOLDENPATH shadow lines (scripts/airspace-shadow.py)."""

import importlib.util
import os
import sys
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("airspace_shadow", Path("scripts/airspace-shadow.py"))
sh = importlib.util.module_from_spec(_SPEC)
sys.modules["airspace_shadow"] = sh
_SPEC.loader.exec_module(sh)
ar = sh.ar


def _line(sec, text, level="INFO"):
    return f"2026-11-28 01:{int(sec) // 60:02d}:{int(sec) % 60:02d},000 [{level}] {text}\n"


def _gp(sec, ring, best=7, side="E", on_side="no", off_m=900, mapname="STONE FOREST", ring_m=300):
    if best is None:
        tail = "best=none"
    else:
        tail = f"best=#{best} side={side} score=0.62 on_side={on_side} off_m={off_m} dalt=- paths=12"
    return _line(sec, f"GOLDENPATH: map={mapname} ring={ring} ring_m={ring_m} ring_off=10 heading=NE {tail}", "DEBUG")


def test_a_line_parses_with_or_without_a_best_path():
    full = sh.parse_line(_line(0, "GOLDENPATH: map=CRIMSON CANYON SUNRISE ring=2 ring_m=1842 ring_off=- "
                                  "heading=- best=#28 side=W score=0.26 pinned on_side=- off_m=1863 dalt=+40 paths=4"))
    assert full["map"] == "CRIMSON CANYON SUNRISE" and full["ring"] == 2 and full["ring_off"] is None
    assert full["heading"] is None and full["best"] == 28 and full["on_side"] is None and full["off_m"] == 1863
    none = sh.parse_line(_gp(0, 1, best=None, mapname="STORMBREAK"))
    assert none["best"] is None and none["off_m"] is None and none["heading"] == "NE"


def test_run_outcome_is_the_records_rule():
    deaths = [(50.0, False), (95.0, True)]
    assert ar.run_outcome(10.0, 15.0, [15.0], deaths) == (0, 15.0, True)        # re-armed, no death in 30 s
    assert ar.run_outcome(30.0, 45.0, [45.0], deaths) == (2, 45.0, True)        # killed 5 s after
    assert ar.run_outcome(80.0, 100.0, [], deaths) == (1, 95.0, False)          # crashed on the way
    assert ar.run_outcome(200.0, 240.0, [], deaths) == (None, 240.0, False)     # the round ended it


def _log(tmp_path):
    """Run 1 re-arms cleanly at 100 s, naming its ring 2 from 80 s; run 2 is killed; run 3 ends at a MATCH."""
    lines = [_line(60, "RESUPPLY: missiles exhausted; heading for a resupply marker"),
             _gp(70, 1, off_m=3000),                                          # 30 s out: another ring
             _gp(80, 2, off_m=2000),                                          # 20 s out
             _gp(90, 2, on_side="yes", off_m=600),                            # 10 s out
             _gp(97, 2, on_side="no", off_m=150),                             # the arrival, 3 s out
             _gp(99, 3, off_m=4000),                                          # past the ring: the next one
             _line(100, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit"),
             _line(200, "RESUPPLY: missiles exhausted"),
             _gp(205, 0, off_m=800),
             _line(213, "RespawnLatency: OCR edge — since_confirmed=6.21s no_digits_for=3.0s"),
             _line(216, "DEATH CARD: killed by 'someone' with 'AIM-9M Sidewinder' (the card on 1 of 2 reads)"),
             _line(300, "RESUPPLY: missiles exhausted"),
             _gp(301, 0),
             _line(340, "MATCH: mode=TEAM DEATHMATCH map=STONE FOREST")]
    log = tmp_path / "wingman_x.log"
    log.write_text("".join(lines))
    return str(log)


def test_runs_carry_their_outcome_and_only_their_own_lines(tmp_path):
    runs = sh.shadow_runs(_log(tmp_path))
    assert [(r["outcome"], r["rearmed"], len(r["lines"])) for r in runs] == [
        ("clean", True, 5), ("killed", False, 1), ("ended", False, 1)]


def test_the_arrival_is_the_line_before_the_rearm_and_the_look_back_follows_its_ring(tmp_path):
    s = sh.summarise(sh.shadow_runs(_log(tmp_path)), {"STONE FOREST": "stoneforest"})
    a = s["arrive"]
    assert (a["rearmed"], a["arrivals"], a["with_path"], a["on_side"], a["off_side"]) == (1, 1, 1, 0, 1)
    assert a["off_m"] == (150.0, 150.0, 150.0)            # not the 4,000 m line logged past the ring
    assert s["look"][30.0] == {"seen": 1, "same_ring": 0, "on_side": 0, "off_m": None}
    assert s["look"][10.0]["same_ring"] == 1 and s["look"][10.0]["on_side"] == 1
    assert s["look"][10.0]["off_m"] == (600.0, 600.0, 600.0)
    assert s["clean_by_side"] == {True: (0, 0), False: (1, 1)}
    assert s["per_arena"] == {"stoneforest": {"arrivals": 1, "no_path": 0, "on_side": 0, "clean": 1}}
    text = sh.report(s)
    assert "On the best path's heading at arrival: 0 of 1 (0%)" in text


def test_a_line_older_than_a_tick_does_not_stand_for_the_moment(tmp_path):
    lines = [sh.parse_line(_gp(10, 1))]
    t = lines[0]["t"]
    assert sh.line_before(lines, t + sh.NEAR_S) is lines[0]
    assert sh.line_before(lines, t + sh.NEAR_S + 0.5) is None
    assert sh.line_before(lines, t - 1.0) is None


def test_default_logs_skip_logs_from_before_the_shadow(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "logs").mkdir()
    old, new = tmp_path / "logs" / "wingman_old.log", tmp_path / "logs" / "wingman_new.log"
    old.write_text("x")
    new.write_text("x")
    cutoff = ar.dt.datetime.strptime(sh.SHADOW_SINCE, "%Y-%m-%d %H:%M").timestamp()
    os.utime(old, (cutoff - 60, cutoff - 60))
    os.utime(new, (cutoff + 60, cutoff + 60))
    assert sh.default_logs() == ["logs/wingman_new.log"]


def _trial(sec, n, arm):
    return _line(sec, f"GOLDEN FOLLOW TRIAL: round {n} — {arm} arm (ADR 205, share 0.50)")


def _engage(sec, arm):
    return _line(sec, f"GOLDENFOLLOW[{arm}]: state=engage ring=2 path=#7 leg=entry aim=-99,1330 "
                      f"aim_m=3286 rel=+15 err=+0.16 (steering)")


def _roll(sec, has):
    what = "has the roll" if has else "let go of the roll"
    return _line(sec, f"Controller: pursue_and_engage — the golden-path follower {what} (ADR 205)")


def _crash(sec):
    """A death at `sec` that the respawn screen shows no kill card for: a crash."""
    return [_line(sec + 3, "RespawnLatency: OCR edge — since_confirmed=6.21s no_digits_for=3.0s"),
            _line(sec + 6, "DEATH CARD: no kill card on 4 read(s) of the respawn screen: a crash or self-inflicted")]


def _trial_log(tmp_path):
    """Round 1 (follow): the follower engages and holds the roll, the run re-arms cleanly on the best
    heading. Round 2 (control): the follower engages without the roll and the run crashes. Round 3
    (follow): it lets go of the roll 5 s before a crash."""
    lines = [_trial(50, 1, "follow"),
             _line(60, "RESUPPLY: missiles exhausted"),
             _gp(70, 2),
             _engage(75, "follow"), _roll(76, True), _roll(90, False),
             _gp(97, 2, on_side="yes", off_m=150),
             _line(100, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit"),
             _trial(150, 2, "control"),
             _line(200, "RESUPPLY: missiles exhausted"),
             _gp(205, 2), _engage(205, "control"),
             *_crash(210),
             _trial(250, 3, "follow"),
             _line(300, "RESUPPLY: missiles exhausted"),
             _roll(302, True), _roll(305, False),
             *_crash(310),
             _line(340, "MATCH: mode=TEAM DEATHMATCH map=STONE FOREST")]
    log = tmp_path / "wingman_trial.log"
    log.write_text("".join(lines), encoding="utf-8")
    return str(log)


def test_runs_carry_their_trial_arm_and_the_followers_activity(tmp_path):
    runs = sh.shadow_runs(_trial_log(tmp_path))
    assert [(r["arm"], r["outcome"], r["engaged"], r["roll_gap_s"]) for r in runs] == [
        ("follow", "clean", True, 10.0), ("control", "crash", True, None), ("follow", "crash", False, 5.0)]


def test_by_arm_counts_validation_1_and_2(tmp_path):
    log = _trial_log(tmp_path)
    s = sh.summarise_by_arm(sh.shadow_runs(log), sh.rounds_by_arm([log]))
    assert s["follow"] == {"rounds": 2, "runs": 2, "rearmed": 1, "clean": 1, "crash": 1,
                           "arrivals_with_path": 1, "far_rearms": 0, "on_best": 1, "engaged": 1,
                           "engaged_crash": 0, "had_roll": 2, "crash_near_roll": 1}
    assert s["control"] == {"rounds": 1, "runs": 1, "rearmed": 0, "clean": 0, "crash": 1,
                            "arrivals_with_path": 0, "far_rearms": 0, "on_best": 0, "engaged": 1,
                            "engaged_crash": 1, "had_roll": 0, "crash_near_roll": 0}
    assert s["unassigned_runs"] == 0
    text = sh.report_by_arm(s)
    assert "| follow | 2 | 2 | 1 | 1 | 1 | 1 of 1 (100%) | 1 of 2 (50%) | 1 | 0 of 1 (0%) | 2 | 1 |" in text


def test_a_rearm_far_from_its_named_ring_is_not_an_arrival(tmp_path):
    """2026-11-28 22:42: re-armed 4.7 km from the ring the shadow named, on Icebound Snow."""
    lines = [_trial(50, 1, "follow"),
             _line(60, "RESUPPLY: missiles exhausted"),
             _gp(97, 0, on_side="yes", off_m=4577, mapname="ICEBOUND SNOW", ring_m=4737),
             _line(100, "RESUPPLY: confirmed ammo=4; urgency reset, resuming target pursuit"),
             _line(340, "MATCH: mode=TEAM DEATHMATCH map=ICEBOUND SNOW")]
    log = tmp_path / "wingman_far.log"
    log.write_text("".join(lines), encoding="utf-8")
    runs = sh.shadow_runs(str(log))
    s = sh.summarise(runs)
    assert (s["arrive"]["rearmed"], s["arrive"]["arrivals"], s["arrive"]["far"]) == (1, 0, 1)
    by = sh.summarise_by_arm(runs, sh.rounds_by_arm([str(log)]))
    assert (by["follow"]["rearmed"], by["follow"]["arrivals_with_path"], by["follow"]["far_rearms"]) == (1, 0, 1)
    assert "not counted as arrivals: follow 1." in sh.report_by_arm(by)


def _step(sec, arm, state, leg="entry", rel=20, reason="steering"):
    if state == "release":
        return _line(sec, f"GOLDENFOLLOW[{arm}]: state=release ring=2 path=#7 ({reason})")
    err = "-" if reason == "on-course" else "+0.20"
    return _line(sec, f"GOLDENFOLLOW[{arm}]: state={state} ring=2 path=#7 leg={leg} aim=-99,1330 "
                      f"aim_m=1500 rel={rel:+d} err={err} ({reason})", "DEBUG" if state == "follow" else "INFO")


def test_follow_episodes_measure_how_far_each_stretch_went_toward_the_path(tmp_path):
    """A follow stretch that holds the roll, captures the path and hands back; a control stretch the
    ring change ends; a follow stretch that never gets the roll and is open at the log's end."""
    lines = [_gp(10, 2, off_m=1800), _step(10, "follow", "engage", rel=40), _roll(11, True),
             _step(12, "follow", "follow", rel=-15),
             _gp(20, 2, on_side="yes", off_m=200), _step(20, "follow", "follow", leg="path", rel=5, reason="on-course"),
             _roll(21, False),
             _step(22, "follow", "release", reason="702 m from the ring: the marker seek has it"),
             _gp(50, 2, off_m=1000), _step(50, "control", "engage", rel=-30),
             _gp(55, 2, off_m=1100), _step(55, "control", "follow", rel=-60),
             _step(57, "control", "release", reason="the ring headed for is now 3"),
             _gp(80, 2, off_m=900), _step(80, "follow", "engage", rel=10),
             _gp(83, 2, off_m=850), _step(83, "follow", "follow", rel=12)]
    log = tmp_path / "wingman_eps.log"
    log.write_text("".join(lines), encoding="utf-8")
    eps = sh.follow_episodes(str(log))
    assert [(e["arm"], e["end"], e["path_leg"], e["had_roll"], e["rel0"], e["rel1"], e["off0"], e["off1"])
            for e in eps] == [("follow", "handback", True, True, 40, 5, 1800.0, 200.0),
                              ("control", "ring_changed", False, False, 30, 60, 1000.0, 1100.0),
                              ("follow", "open", False, False, 10, 12, 900.0, 850.0)]
    s = sh.summarise_episodes(eps)
    assert s["follow, had the roll"]["closed"] == 1600.0 and s["follow, had the roll"]["on_side1"] == 1
    assert s["control"]["closed"] == -100.0 and s["control"]["ends"] == {"ring_changed": 1}
    assert s["follow, never had it"]["ends"] == {"open": 1}
    assert "| follow, had the roll | 1 | 12 | 1 of 1 (100%) | 40, 5 | 1800, 200 (of 1) | 1600 |" in sh.report_episodes(s)


def test_roll_held_measures_from_the_last_hold():
    roll = [(10.0, True), (20.0, False), (40.0, True)]
    assert sh.roll_held(roll, 0.0, 25.0) == 5.0      # let go 5 s before the stop
    assert sh.roll_held(roll, 30.0, 35.0) is None    # never held in this run
    assert sh.roll_held(roll, 30.0, 45.0) == 0.0     # still holding at the stop
    assert sh.roll_held(roll, 15.0, 18.0) == 0.0     # a hold carried in from before the run
    assert sh.arm_at([(5.0, "follow"), (50.0, "control")], 30.0) == "follow"
    assert sh.arm_at([(5.0, "follow")], 1.0) is None


def test_rearms_per_round_are_judged_within_each_session(tmp_path):
    """The arm is drawn per round, so rounds are the unit, and the labels are permuted only within
    a session: a session that re-arms often must not flatter the arm that flew more of it."""
    def rounds(arm, n, rearms, engaged=None):
        return [[arm, rearms, rearms if engaged is None else engaged] for _ in range(n)]
    # Within each session follow matches control: no difference, whatever the pooled rates say.
    same = {"a": rounds("follow", 4, 1) + rounds("control", 20, 1),
            "b": rounds("follow", 20, 0) + rounds("control", 4, 0)}
    w = sh.rearm_within_sessions(same, n_perm=500)["all"]
    assert (w["follow"], w["follow_rounds"], w["control"], w["control_rounds"]) == (4, 24, 20, 24)
    assert w["p"] == 1.0
    # Follow rounds never re-arm, control rounds always do: separated beyond chance.
    # A one-arm session adds nothing. The engaged column is judged on its own.
    apart = {"a": rounds("follow", 10, 0) + rounds("control", 10, 1, engaged=0),
             "c": rounds("follow", 6, 3)}
    w = sh.rearm_within_sessions(apart, n_perm=2000)
    assert w["all"]["follow_rounds"] == 10 and w["all"]["per_round_diff"] == -1.0 and w["all"]["p"] < 0.01
    assert w["engaged"]["per_round_diff"] == 0.0 and w["engaged"]["p"] == 1.0
    text = sh.report_by_arm(sh.summarise_by_arm([]) | {"within_sessions": w})
    assert "Re-arms per round, all runs: follow 0 in 10 rounds, control 10 in 10 (-1.000 a round; p 0.000" in text
    # rounds_of counts a round with no run, and puts each re-arm in the round it started in.
    log = tmp_path / "w.log"
    log.write_text(_line(0, "GOLDEN FOLLOW TRIAL: round 1 — follow arm")
                   + _line(100, "GOLDEN FOLLOW TRIAL: round 2 — control arm"))
    runs = [{"log": "w.log", "t0": ar._epoch(_line(150, "x")), "rearmed": True, "engaged": False}]
    assert sh.rounds_of([str(log)], runs) == {"w.log": [["follow", 0, 0], ["control", 1, 0]]}


def test_the_shipped_config_maps_every_logged_map_name_to_an_arena():
    arena_of, _, _ = ar.arenas_from_config("wingman/config.yaml")
    for name in ("STONE FOREST", "CRUCIBLE", "STORMBREAK", "ICEBOUND SNOW", "CRIMSON CANYON SUNRISE"):
        assert name in arena_of, name


def test_a_release_logged_after_the_round_changed_still_closes_the_stretch(tmp_path):
    """The follower's line carries the arm of the round it is logged in. On 2026-12-01 a follow
    stretch engaged at 18:45:45 (round 9) and its release, "the resupply run is over", came at
    18:47:34, 3 s into round 10, labelled [control]. Matched by label, the stretch stayed open
    until the next engage 25 minutes later and read as a 1,604 s roll."""
    lines = [_gp(10, 2, off_m=1100), _step(10, "follow", "engage", rel=-25), _roll(11, True),
             _roll(14, False),
             _step(119, "control", "release", reason="the resupply run is over"),
             _gp(1600, 2, off_m=900), _step(1600, "control", "engage", rel=-17),
             _step(1608, "control", "release", reason="the ring headed for is now 3")]
    log = tmp_path / "wingman_late_release.log"
    log.write_text("".join(lines), encoding="utf-8")
    eps = sh.follow_episodes(str(log))
    assert [(e["arm"], e["end"], e["t1"] - e["t0"]) for e in eps] == [
        ("follow", "run_over", 109.0), ("control", "ring_changed", 8.0)]


def test_a_round_that_ends_before_the_release_ends_the_stretch_at_its_last_step(tmp_path):
    """At 02:38 on 2026-12-02 the follower steered for 23 s and the round ended; its release
    ("the resupply run is over") came only when the next run started, minutes later, and the
    stretch read 242 s. The next round's draw between two lines ends it at the last step."""
    lines = [_trial(0, 1, "follow"), _gp(10, 2, off_m=1100), _step(10, "follow", "engage", rel=26),
             _roll(11, True), _step(33, "follow", "follow", rel=12, reason="on-course"),
             _trial(200, 2, "control"),
             _step(252, "control", "release", reason="the resupply run is over")]
    log = tmp_path / "wingman_round_end.log"
    log.write_text("".join(lines), encoding="utf-8")
    eps = sh.follow_episodes(str(log))
    assert [(e["arm"], e["end"], e["t1"] - e["t0"], e["had_roll"]) for e in eps] == [
        ("follow", "run_over", 23.0, True)]
