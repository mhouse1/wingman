"""Design 022 Phase 4: the one per-round trial draw (wingman/round_trial.py)."""

from __future__ import annotations

import ast
import random
from pathlib import Path

import pytest

from wingman.agreement_trial import AgreementTrial
from wingman.closing_brake import ClosingBrake
from wingman.flare_roll import ChaseRollTrial
from wingman.golden_follow import GoldenFollowTrial
from wingman.lead_aim import LeadAimTrial
from wingman.lead_ring import RingAimTrial
from wingman.pursuit_hold import PursuitHoldTrial
from wingman.round_trial import RoundTrial, check_share, draw
from wingman.start_climb import StartClimbTrial
from wingman.turn_brake import TurnBrake

WINGMAN = Path(__file__).resolve().parent.parent / "wingman"


def test_draw_takes_first_below_share():
    class Fixed:
        def __init__(self, v):
            self.v = v

        def random(self):
            return self.v

    assert draw(Fixed(0.49), 0.5, "a", "b") == "a"
    assert draw(Fixed(0.5), 0.5, "a", "b") == "b"
    assert draw(Fixed(0.0), 0.0, "a", "b") == "b"


def test_check_share_names_the_key():
    assert check_share(1, "x.share") == 1.0
    with pytest.raises(ValueError, match="x.share 1.5 is outside 0 to 1"):
        check_share(1.5, "x.share")
    with pytest.raises(ValueError, match="outside 0 to 1"):
        check_share(-0.1, "x.share")


def test_off_trial_draws_nothing():
    trial = RoundTrial(0.0, "a", "b", label="s")
    assert not trial.enabled
    assert trial.new_round() is None and trial.arm is None and trial.rounds == 0
    assert trial.probability is None


def test_draws_count_and_carry_their_probability():
    trial = RoundTrial(0.3, "a", "b", label="s", rng=random.Random(7))
    arms = [trial.new_round() for _ in range(2000)]
    assert trial.rounds == 2000
    assert 0.25 < arms.count("a") / 2000 < 0.35
    trial.arm = "a"
    assert trial.probability == pytest.approx(0.3)
    trial.arm = "b"
    assert trial.probability == pytest.approx(0.7)


def _subclasses(rng):
    return [
        (AgreementTrial(0.5, rng=rng), ("holdoff", "override")),
        (StartClimbTrial(0.5, rng=rng), ("skip", "climb")),
        (PursuitHoldTrial(0.5, rng=rng), ("hold", "evade")),
        (RingAimTrial(0.5, rng=rng), ("ring", "marker")),
        (LeadAimTrial(0.5, rng=rng), ("lead", "marker")),
        (ChaseRollTrial(0.5, rng=rng), ("short", "full")),
        (GoldenFollowTrial(0.5, rng=rng), ("follow", "control")),
        (ClosingBrake(0.5, 3.0, 100.0, 50.0, 2.0, 5.0, rng=rng), ("brake", "control")),
        (TurnBrake(0.5, 0.3, 0.1, 2.0, 1.0, 3.0, rng=rng), ("brake", "control")),
    ]


def test_each_trial_draws_its_own_arms_as_before():
    """Same seed, same sequence as the copied draw it replaced."""
    for trial, (first, second) in _subclasses(random.Random(3)):
        ref = random.Random(3)
        trial._rng = random.Random(3)
        for _ in range(50):
            expected = first if ref.random() < 0.5 else second
            assert trial.new_round() == expected
        assert trial.rounds == 50


def test_no_module_copies_the_draw():
    """Every per-round draw goes through round_trial; a new copy fails here."""
    offenders = []
    for path in WINGMAN.glob("*.py"):
        if path.name == "round_trial.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Compare) and isinstance(node.left, ast.Call)
                    and isinstance(node.left.func, ast.Attribute)
                    and node.left.func.attr == "random"
                    and isinstance(node.ops[0], ast.Lt)
                    and "rng" in ast.unparse(node.left.func.value)):
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []


# -- ADR 211: the adaptive share ------------------------------------------------

import importlib.util  # noqa: E402
import inspect  # noqa: E402
import json  # noqa: E402

from wingman import main as main_module  # noqa: E402
from wingman.config_schema import schema_default  # noqa: E402
from wingman.round_trial import (TRIALS_DIR, mean_difference_within, next_share,  # noqa: E402
                                 p_first_better, p_first_higher, rate_ratio_within, read_share)

REPO = WINGMAN.parent


def _trial_shares():
    spec = importlib.util.spec_from_file_location("trial_shares", REPO / "scripts" / "trial-shares.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_p_first_better_follows_the_rates_and_the_direction():
    # first: 1 crash in 10 rounds per session; second: 5 in 10.
    sessions = [(10, 1, 10, 5)] * 8
    assert p_first_better(sessions, lower_is_better=True, draws=500) == 1.0
    assert p_first_better(sessions, lower_is_better=False, draws=500) == 0.0
    assert p_first_better([], lower_is_better=True) == 0.5
    # A session's rounds stay together: one session cannot vouch for an arm it never flew.
    assert p_first_better([(5, 0, 0, 0)], lower_is_better=True, draws=200) == 0.5


def test_p_first_better_is_unsure_when_sessions_disagree():
    sessions = [(10, 1, 10, 5), (10, 5, 10, 1)] * 6
    p = p_first_better(sessions, lower_is_better=True, draws=2000, seed=3)
    assert 0.35 < p < 0.65
    assert p == p_first_better(sessions, lower_is_better=True, draws=2000, seed=3)


def test_p_first_better_resamples_as_it_did_before_the_score_outcome():
    """ADR 221 moved the resampling into one helper for both outcomes; the values
    were taken from the code before the move."""
    assert p_first_better([(10, 1, 10, 5), (10, 5, 10, 1)] * 6, lower_is_better=True,
                          draws=2000, seed=3) == 0.496
    assert p_first_better([(12, 3, 9, 4), (7, 2, 11, 1), (15, 6, 15, 5), (4, 0, 6, 2),
                           (20, 9, 3, 1)], lower_is_better=True, draws=1000, seed=7) == 0.528


# ADR 221: score per round, compared within sessions. Session A scores 500 a round in both
# arms and drew mostly `first`; session B scores 200 in both and drew mostly `second`.
_SCORE_SIMPSON = [([500.0] * 20, [500.0] * 4), ([200.0] * 10, [200.0] * 30)]


def test_the_mean_difference_is_taken_within_sessions():
    assert mean_difference_within(_SCORE_SIMPSON) == 0.0
    pooled = (20 * 500 + 10 * 200) / 30 - (4 * 500 + 30 * 200) / 34
    assert pooled > 160, "pooled, `first` looks 165 a round better"
    assert p_first_higher(_SCORE_SIMPSON * 3, draws=500) == 0.5


def test_the_mean_difference_weighs_a_session_by_its_rounds_in_both_arms():
    # One round of each arm, +100, weighs 1/2; ten of each, -10, weighs 5.
    assert mean_difference_within([([100], [0]), ([0] * 10, [10] * 10)]) == pytest.approx(0.0)
    # A session that drew one arm says nothing.
    assert mean_difference_within([([700, 800], [])]) is None
    assert mean_difference_within([]) is None


def test_p_first_higher_follows_the_scores():
    higher = [([600, 500, 700], [400, 500, 300])] * 5
    assert p_first_higher(higher, draws=300) == 1.0
    assert p_first_higher([(b, a) for a, b in higher], draws=300) == 0.0
    assert p_first_higher([]) == 0.5
    assert p_first_higher([([500], [])], draws=100) == 0.5
    mixed = [([600], [400]), ([400], [600])] * 6
    p = p_first_higher(mixed, draws=2000, seed=3)
    assert 0.35 < p < 0.65 and p == p_first_higher(mixed, draws=2000, seed=3)



# ADR 216 (CR-020-04): one session's arms are compared with each other, never with another
# session's. Session A crashes every other round in both arms and drew mostly `first`;
# session B crashes one round in ten in both arms and drew mostly `second`.
_SIMPSON = [(20, 10, 4, 2), (10, 1, 30, 3)]


def test_the_rate_ratio_is_taken_within_sessions():
    assert rate_ratio_within(_SIMPSON) == pytest.approx(1.0)
    pooled = (11 / 30) / (5 / 34)
    assert pooled > 2.4, "pooled, `first` looks two and a half times worse"
    assert rate_ratio_within([(10, 1, 10, 5)] * 3) == pytest.approx(0.2)


def test_the_rate_ratio_needs_a_session_with_both_arms_and_an_event():
    assert rate_ratio_within([]) is None
    assert rate_ratio_within([(10, 3, 0, 0), (0, 0, 10, 1)]) is None    # one arm each
    assert rate_ratio_within([(10, 0, 10, 0)]) is None                  # no event in either
    assert rate_ratio_within([(10, 2, 10, 0)]) == float("inf")
    assert rate_ratio_within([(10, 0, 10, 2)]) == 0.0


def test_p_first_better_is_even_when_the_arms_differ_only_between_sessions():
    """The pooled estimator moved 0.904 to 0.736 on three sessions with no difference between
    the arms (CR-020-04)."""
    assert p_first_better(_SIMPSON * 3, lower_is_better=True, draws=500) == 0.5


def test_next_share_steps_toward_the_chance_inside_the_floor():
    assert next_share(0.94, 0.5, floor=0.05, max_step=0.10) == 0.6
    assert next_share(0.94, 0.9, floor=0.05, max_step=0.10) == 0.94
    assert next_share(1.0, 0.9, floor=0.05, max_step=0.10) == 0.95
    assert next_share(0.0, 0.5, floor=0.05, max_step=0.10) == 0.4
    assert next_share(0.0, 0.1, floor=0.05, max_step=0.10) == 0.05


def test_read_share_falls_back_and_says_why(tmp_path):
    path = tmp_path / "start_climb.json"
    assert read_share(path, 0.5) == (0.5, False, "no start_climb.json")
    path.write_text("{not json")
    share, from_file, note = read_share(path, 0.5)
    assert (share, from_file) == (0.5, False) and "unreadable" in note
    path.write_text(json.dumps({"share": 1.5}))
    assert read_share(path, 0.5)[:2] == (0.5, False)
    path.write_text(json.dumps({"share": 0.6, "written": "2026-12-08 03:00:00", "p_first_better": 0.942}))
    share, from_file, note = read_share(path, 0.5)
    assert (share, from_file) == (0.6, True) and "0.942" in note


def test_the_script_counts_crashes_in_finished_tagged_rounds():
    ts = _trial_shares()
    stats = {"missions": [
        {"tags": {"start_climb": "skip"}, "outcome": "click_to", "no_card_deaths": 2},
        {"tags": {"start_climb": "skip"}, "outcome": "lobby_exit", "no_card_deaths": 4},
        {"tags": {"start_climb": "climb"}, "outcome": "click_to", "no_card_deaths": 1},
        {"tags": {"start_climb": "climb"}, "outcome": "click_to"},
        {"tags": {"jet": "F-14"}, "outcome": "click_to", "no_card_deaths": 9},
    ]}
    assert ts.session_rows(stats) == (1, 2, 2, 1)


def test_the_share_steps_by_the_new_rounds_not_by_the_session():
    """2026-12-08 05:53: a session the operator stopped after 4 rounds moved the
    share a whole step, 0.60 to 0.70, as far as a 30-round session would have."""
    ts = _trial_shares()

    def decide(sessions, previous):
        return ts.decide(sessions, previous, fixed_share=0.5, floor=0.05, max_step=0.10,
                         step_rounds=30, draws=200)
    sessions = [(f"run_{i:02d}_stats.json", (10, 1, 10, 5)) for i in range(6)]
    first = decide(sessions, None)
    assert first["share"] == 0.6 and first["new_rounds"] is None   # no file yet: one step
    assert first["compared"] == "within sessions (ADR 216)"
    assert first["rate_ratio_within"] == 0.2
    assert first["last_session"] == "run_05_stats.json"
    again = decide(sessions, first)
    assert again["share"] == 0.6 and again["new_rounds"] == 0      # no new session: no step
    sessions.append(("run_06_stats.json", (2, 0, 2, 1)))            # stopped after 4 rounds
    short = decide(sessions, again)
    assert short["new_rounds"] == 4 and short["share"] == 0.6133    # 4/30 of a step
    sessions.append(("run_07_stats.json", (15, 1, 15, 8)))           # a full session
    full = decide(sessions, short)
    assert full["new_rounds"] == 30 and full["share"] == 0.7133
    sessions += [("run_08_stats.json", (15, 1, 15, 8)), ("run_09_stats.json", (15, 1, 15, 8))]
    missed = decide(sessions, full)                                  # a boundary missed: still one step
    assert missed["new_rounds"] == 60 and missed["share"] == 0.8133
    pruned = decide(sessions[5:] + [("run_10_stats.json", (15, 1, 15, 8))], missed)
    assert pruned["new_rounds"] == 30 and pruned["share"] == 0.9133  # old files gone: still counts


def test_the_share_files_are_read_only_inside_mains_live_block():
    """Tests and replays must never draw at a share learned on this machine. Since
    ADR 235 main reads every file through `_learned_share`, once per adaptive trial."""
    src = inspect.getsource(main_module.main)
    start, end = _block(src, "if not replay_mode and not capture_mode:\n        behavior_tree.set_terrain_loom(")
    calls = [node for node in ast.walk(ast.parse(inspect.cleandoc("\n" + src)))
             if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_learned_share"]
    tags = sorted(call.args[1].value for call in calls)
    assert tags == sorted(t.tag for t in _trial_shares().TRIALS)   # ADR 211, 221, 223, 231, 236
    uses = [i for i in range(len(src)) if src.startswith("_learned_share(", i)]
    assert len(uses) == len(_trial_shares().TRIALS) and all(start < use < end for use in uses)
    module_src = inspect.getsource(main_module)
    assert module_src.count("read_share(") == 1                        # inside _learned_share
    assert "read_share(" in inspect.getsource(main_module._learned_share)
    assert TRIALS_DIR == REPO / "test_screenshots" / "trials"


def test_learned_share_reads_the_file_only_for_a_thompson_trial(tmp_path, monkeypatch, caplog):
    """ADR 235: the one helper keeps the four lines and off rules it replaced."""
    import wingman.round_trial as rt
    monkeypatch.setattr(rt, "TRIALS_DIR", tmp_path)
    (tmp_path / "map_warning.json").write_text(json.dumps(
        {"share": 0.05, "written": "2026-12-12 17:59:00", "p_first_better": 0.016}))
    learned = main_module._learned_share
    with caplog.at_level("INFO", logger="wingman"):
        assert learned({"trial_allocation": "thompson"}, "map_warning", 0.5) == 0.05
    assert caplog.messages[-1] == ("MAP TRIAL: share 0.05 from map_warning.json, written "
                                   "2026-12-12 17:59:00, P(first better) 0.016 (ADR 223)")
    assert learned({"trial_allocation": "fixed"}, "map_warning", 0.5) == 0.5
    assert learned({}, "map_warning", 0.5) == 0.5                 # the schema default: fixed
    assert learned({"trial_allocation": "thompson"}, "map_warning", 0.0) == 0.0   # off stays off
    caplog.clear()
    with caplog.at_level("INFO", logger="wingman"):          # no file: the fallback, a warning
        assert learned({"rock_allocation": "thompson"}, "pullout_floor", 0.5) == 0.5
    assert caplog.records[-1].levelname == "WARNING"
    assert caplog.messages[-1] == "PULL-OUT TRIAL: share 0.50 from no pullout_floor.json (ADR 231)"
    with pytest.raises(AttributeError):                           # a fixed-share row has no settings
        learned({}, "gun_aim", 0.5)


# -- ADR 235: one registry of per-round trials -----------------------------------

import re  # noqa: E402

from wingman import mission_stats  # noqa: E402
from wingman.known_air import KnownAirTrial  # noqa: E402
from wingman.overhang_way_out import OverhangWayOut  # noqa: E402
from wingman.point_run import PointRunTrial  # noqa: E402
from wingman.round_trial import TRIAL_SPECS, round_arm_events, trial_spec  # noqa: E402


def _sent_arm_prefixes() -> "dict[str, list[str]]":
    """Each `<prefix>_arm_` string the wingman package sends, and where."""
    sent = {}
    for path in sorted(WINGMAN.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and re.fullmatch(r"[a-z0-9]+_arm_", node.value)):
                sent.setdefault(node.value[:-len("_arm_")], []).append(f"{path.name}:{node.lineno}")
    return sent


def test_every_arm_event_the_code_sends_tags_a_round():
    """The turn brake drew its arm every round from 2026-11-21 and sent `turn_arm_<arm>`,
    which the stats tracker's hand-kept table did not list: 0 of 373 rounds carried it.
    Every arm event in the package must have its row, and every row its sender."""
    sent = _sent_arm_prefixes()
    events = {spec.event for spec in TRIAL_SPECS}
    assert sorted(set(sent) - events) == [], {p: sent[p] for p in set(sent) - events}
    assert sorted(events - set(sent)) == []
    assert round_arm_events() == mission_stats._ROUND_ARMS


def test_the_registry_has_one_row_per_tag_and_per_event():
    assert len({s.tag for s in TRIAL_SPECS}) == len({s.event for s in TRIAL_SPECS}) == len(TRIAL_SPECS)
    assert all(s.first != s.second for s in TRIAL_SPECS)
    assert trial_spec("turn_brake").event_name("brake") == "turn_arm_brake"
    assert trial_spec("pullout_floor").share_file == TRIALS_DIR / "pullout_floor.json"
    with pytest.raises(KeyError, match="no per-round trial tagged 'nope'"):
        trial_spec("nope")


def test_each_trial_class_draws_the_arms_its_row_names(monkeypatch):
    from test_mission_acs import _make_ctrl

    rng = random.Random(0)
    by_tag = {
        "agree_resupply": AgreementTrial(0.5, rng=rng),
        "start_climb": StartClimbTrial(0.5, rng=rng),
        "hold_target": PursuitHoldTrial(0.5, rng=rng),
        "gun_aim": RingAimTrial(0.5, rng=rng),
        "lead_aim": LeadAimTrial(0.5, rng=rng),
        "chase_roll": ChaseRollTrial(0.5, rng=rng),
        "golden_follow": GoldenFollowTrial(0.5, rng=rng),
        "close_brake": ClosingBrake(0.5, 3.0, 100.0, 50.0, 2.0, 5.0, rng=rng),
        "turn_brake": TurnBrake(0.5, 0.3, 0.1, 2.0, 1.0, 3.0, rng=rng),
        "known_air": KnownAirTrial(0.5, rng=rng),
        "overhang": OverhangWayOut(0.5, rng=rng),
        "point_run": PointRunTrial(0.5, rng=rng),
        "pullout_floor": _make_ctrl(monkeypatch).pullout_rock_trial,
    }
    for tag, trial in by_tag.items():
        assert (trial.first, trial.second) == trial_spec(tag).arms, tag


def test_a_turn_brake_round_is_tagged_with_its_arm(tmp_path):
    from tests import test_mission_stats as ms

    t = ms._tracker(tmp_path)
    t._startup_done = True
    ms._enter_battle(t, ts=100.0)
    t.on_event("turn_arm_brake", 100.1)
    ms._leave_battle(t, ts=400.0)
    ms._enter_battle(t, ts=500.0)
    t.on_event("turn_arm_control", 500.1)
    ms._leave_battle(t, ts=800.0)
    first, second = t.finalize()["missions"]
    assert first["tags"] == {"turn_brake": "brake"}
    assert second["tags"] == {"turn_brake": "control"}


def test_the_script_reads_scores_in_finished_tagged_rounds():
    ts = _trial_shares()
    stats = {"missions": [
        {"tags": {"agree_resupply": "holdoff"}, "outcome": "click_to", "performance": {"score": 640}},
        {"tags": {"agree_resupply": "holdoff"}, "outcome": "lobby_exit", "performance": {"score": 90}},
        {"tags": {"agree_resupply": "holdoff"}, "outcome": "click_to", "performance": {}},
        {"tags": {"agree_resupply": "override"}, "outcome": "click_to", "performance": {"score": 0}},
        {"tags": {"agree_resupply": "override"}, "outcome": "click_to", "performance": {"score": 410}},
        {"tags": {"start_climb": "skip"}, "outcome": "click_to", "performance": {"score": 999}},
    ]}
    assert ts.session_rows(stats, ts.AGREE_RESUPPLY) == ([640], [0, 410])
    assert ts.session_rows(stats) == (1, 0, 0, 0)      # the start climb still counts crashes


def test_a_score_trial_heads_for_the_arm_that_scores_more():
    """ADR 221: ADR 172's holdoff arm crashes more a round and scores more; its share
    follows the score."""
    ts = _trial_shares()
    sessions = [(f"run_{i:02d}_stats.json", ([600, 520, 700], [450, 480])) for i in range(6)]
    first = ts.decide(sessions, None, fixed_share=0.5, floor=0.05, max_step=0.10, step_rounds=30,
                      draws=200, trial=ts.AGREE_RESUPPLY)
    assert first["share"] == 0.6 and first["p_first_better"] == 1.0
    assert first["outcome"].startswith("score per round") and first["adr"] == 221
    assert first["mean_difference_within"] == 141.7
    assert first["rounds"] == {"holdoff": 18, "override": 12}
    assert first["mean_score"] == {"holdoff": 606.7, "override": 465.0}
    sessions.append(("run_06_stats.json", ([300], [700, 650])))     # 3 new rounds
    again = ts.decide(sessions, first, fixed_share=0.5, floor=0.05, max_step=0.10, step_rounds=30,
                      draws=200, trial=ts.AGREE_RESUPPLY)
    assert again["new_rounds"] == 3 and again["share"] == 0.61      # 3/30 of a step
    assert 0.85 < again["p_first_better"] < 1.0
    line = ts.summary_line(again, ts.AGREE_RESUPPLY)
    assert f"P(holdoff scores more) {again['p_first_better']:.3f} over 7 sessions" in line
    assert "holdoff less override +97.9 a round within sessions" in line


def test_every_adaptive_trial_has_its_settings_in_the_schema():
    ts = _trial_shares()
    assert [t.tag for t in ts.TRIALS] == ["start_climb", "agree_resupply", "map_warning",
                                          "pullout_floor", "turn_brake"]
    for trial in ts.TRIALS:
        defaults = {what: schema_default(trial.schema_key(what)) for what in ts.SETTINGS}
        # ADR 174's map warning was drawn at 0.5 before ADR 223 moved it; its share
        # keeps that default as the fallback.
        assert defaults["allocation"] == "fixed"
        assert defaults["share"] == (0.5 if trial is ts.MAP_WARNING else 0.0)
        assert ts.trial_config({}, trial) == defaults


def test_the_map_warning_trial_heads_for_the_arm_that_scores_more():
    """ADR 223: ADR 174's `map` arm crashes less and scores less; its share follows the
    score, read from finished rounds tagged `map_warning`, and the shipped config reads
    the file."""
    ts = _trial_shares()
    assert ts.MAP_WARNING.schema_key("allocation") == "terrain_service.trial_allocation"
    stats = {"missions": [
        {"tags": {"map_warning": "map"}, "outcome": "click_to", "performance": {"score": 300}},
        {"tags": {"map_warning": "control"}, "outcome": "click_to", "performance": {"score": 700}},
        {"tags": {"map_warning": "map"}, "outcome": "lobby_exit", "performance": {"score": 999}},
        {"tags": {"agree_resupply": "holdoff"}, "outcome": "click_to", "performance": {"score": 5}},
    ]}
    assert ts.session_rows(stats, ts.MAP_WARNING) == ([300], [700])
    sessions = [(f"run_{i:02d}_stats.json", ([400, 450], [600, 520, 560])) for i in range(6)]
    first = ts.decide(sessions, None, fixed_share=0.5, floor=0.05, max_step=0.10, step_rounds=30,
                      draws=200, trial=ts.MAP_WARNING)
    assert first["share"] == 0.4 and first["p_first_better"] == 0.0 and first["adr"] == 223
    assert "P(map scores more) 0.000" in ts.summary_line(first, ts.MAP_WARNING)
    shipped = ts.trial_config(ts.live_config(), ts.MAP_WARNING)
    assert shipped["allocation"] == "thompson" and shipped["share"] == 0.5


def test_the_pullout_rock_trial_heads_for_the_arm_that_scores_more():
    """ADR 231: ADR 222's `rock` arm breaks the chase hold more often, scores less and
    crashes more; its share follows the score, read from finished rounds tagged
    `pullout_floor`, and the shipped config reads the file."""
    ts = _trial_shares()
    assert ts.PULLOUT_FLOOR.schema_key("allocation") == "behavior_tree.climb.pullout.rock_allocation"
    stats = {"missions": [
        {"tags": {"pullout_floor": "rock"}, "outcome": "click_to", "performance": {"score": 300}},
        {"tags": {"pullout_floor": "fixed"}, "outcome": "click_to", "performance": {"score": 700}},
        {"tags": {"pullout_floor": "rock"}, "outcome": "lobby_exit", "performance": {"score": 999}},
        {"tags": {"map_warning": "map"}, "outcome": "click_to", "performance": {"score": 5}},
    ]}
    assert ts.session_rows(stats, ts.PULLOUT_FLOOR) == ([300], [700])
    sessions = [(f"run_{i:02d}_stats.json", ([400, 450], [600, 520, 560])) for i in range(6)]
    first = ts.decide(sessions, None, fixed_share=0.5, floor=0.05, max_step=0.10, step_rounds=30,
                      draws=200, trial=ts.PULLOUT_FLOOR)
    assert first["share"] == 0.4 and first["p_first_better"] == 0.0 and first["adr"] == 231
    assert "P(rock scores more) 0.000" in ts.summary_line(first, ts.PULLOUT_FLOOR)
    shipped = ts.trial_config(ts.live_config(), ts.PULLOUT_FLOOR)
    assert shipped["allocation"] == "thompson" and shipped["share"] == 0.5


def test_the_script_writes_a_score_trial_only_when_its_allocation_is_thompson(
        tmp_path, monkeypatch, capsys):
    ts = _trial_shares()
    stats_dir, trials = tmp_path / "current", tmp_path / "trials"
    stats_dir.mkdir()
    rounds = [{"tags": {"agree_resupply": arm}, "outcome": "click_to", "performance": {"score": score}}
              for arm, score in (("holdoff", 700), ("override", 300)) * 3]
    for i in range(4):
        (stats_dir / f"run_2026120{i}_stats.json").write_text(json.dumps({"missions": rounds}))
    monkeypatch.setattr(ts, "TRIALS_DIR", trials)

    def cfg(allocation):
        return {"behavior_tree": {"climb": {"warning_agreement": {
            "resupply_holdoff_share": 0.5, "resupply_holdoff_allocation": allocation}}}}
    ts.run_trial(ts.AGREE_RESUPPLY, cfg("fixed"), dry_run=False, dirs=[stats_dir])
    assert not (trials / "agree_resupply.json").exists()
    assert "allocation fixed" in capsys.readouterr().out
    ts.run_trial(ts.AGREE_RESUPPLY, cfg("thompson"), dry_run=False, dirs=[stats_dir])
    written = json.loads((trials / "agree_resupply.json").read_text())
    assert written["share"] == 0.6 and written["sessions"] == 4
    assert written["last_session"] == "run_20261203_stats.json"
    assert "resupply holdoff share 0.500 -> 0.600" in capsys.readouterr().out


def test_one_trials_failure_leaves_the_others(monkeypatch, capsys):
    ts = _trial_shares()
    ran = []

    def run_trial(trial, cfg, dry_run):
        ran.append(trial.tag)
        if trial is ts.START_CLIMB:
            raise RuntimeError("no stats")
    monkeypatch.setattr(ts, "run_trial", run_trial)
    monkeypatch.setattr(ts, "live_config", lambda: {})
    assert ts.main([]) == 0
    assert ran == ["start_climb", "agree_resupply", "map_warning", "pullout_floor", "turn_brake"]
    assert "start climb failed (no stats)" in capsys.readouterr().out


def test_set_start_climb_share_replaces_the_trial(monkeypatch, caplog):
    from test_mission_acs import _make_ctrl

    ctrl = _make_ctrl(monkeypatch, acs={"start_skip_share": 0.5})
    ctrl.set_start_climb_share(0.8)
    assert ctrl._start_climb_trial.share == 0.8 and ctrl._start_climb_trial.rounds == 0
    ctrl._start_climb_trial._rng = random.Random(0)
    with caplog.at_level("INFO"):
        ctrl.start_climb_new_round()
    assert any("(ADR 204, share 0.80)" in r.getMessage() for r in caplog.records)


def _block(src: str, header: str) -> "tuple[int, int]":
    """Where the block that `header` opens starts and ends in `src`: up to the
    first non-blank line indented no deeper than the header."""
    start = src.index(header)
    indent = start - (src.rfind("\n", 0, start) + 1)
    pos = src.index("\n", start) + 1
    while pos < len(src):
        end = src.find("\n", pos)
        end = len(src) if end < 0 else end
        line = src[pos:end]
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        pos = end + 1
    return start, pos


# -- ADR 236: the turn brake's share follows score, with its untagged rounds backfilled --


def _trial_backfill():
    spec = importlib.util.spec_from_file_location("trial_backfill", REPO / "scripts" / "trial-backfill.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_backfill_joins_each_draw_line_to_its_untagged_round(tmp_path):
    tb = _trial_backfill()
    log = tmp_path / "wingman_x.log"
    log.write_text(
        "2026-12-04 10:00:01,200 [INFO] TURNBRAKE TRIAL: round 1 — brake arm (share 0.50)\n"
        "2026-12-04 10:06:00,700 [INFO] TURNBRAKE TRIAL: round 2 — control arm (share 0.50)\n"
        "2026-12-04 10:12:00,500 [INFO] TURNBRAKE TRIAL: round 3 — brake arm (share 0.50)\n"
        "2026-12-04 10:20:00,000 [INFO] TURNBRAKE TRIAL: round 4 — sideways arm (share 0.50)\n"
        "2026-12-04 10:30:00,000 [INFO] TURNBRAKE: airbrake on — not a draw line\n")
    draws = tb.read_draws([log, tmp_path / "gone.log"], *tb.DRAW_LINES["turn_brake"], ("brake", "control"))
    assert [arm for _ts, arm in draws] == ["brake", "control", "brake"]   # the unknown arm is skipped
    t0 = draws[0][0] - 0.7
    stats = {"missions": [
        {"index": 0, "start_ts": t0},                                       # draw 0.7 s after: brake
        {"index": 1, "start_ts": t0 + 359.0, "tags": {"turn_brake": "brake"}},   # tagged: its tag stands
        {"index": 2, "start_ts": t0 + 1000.0},                              # no draw within 15 s
        {"index": 3, "start_ts": t0 + 718.0},                               # round 3's draw
        {"index": 4, "start_ts": t0 + 719.0},                               # ...claimed twice: both out
    ]}
    rounds, ambiguous = tb.join(draws, [("run_a_stats.json", stats)], "turn_brake")
    assert rounds == {"run_a_stats.json": {"0": "brake"}} and ambiguous == 2
    kept = tb.merge({"rounds": {"run_old_stats.json": {"3": "control"}}}, rounds)
    assert kept == {"run_old_stats.json": {"3": "control"}, "run_a_stats.json": {"0": "brake"}}


def test_trial_shares_takes_a_backfilled_arm_only_for_an_untagged_round(tmp_path, monkeypatch):
    ts = _trial_shares()
    turn = next(t for t in ts.TRIALS if t.tag == "turn_brake")
    assert (turn.adr, turn.outcome, turn.first, turn.second) == (236, "score", "brake", "control")
    assert turn.schema_key("allocation") == "pursuit_mode.turn_brake.allocation"
    stats = {"missions": [
        {"index": 0, "outcome": "click_to", "performance": {"score": 300}},
        {"index": 1, "outcome": "click_to", "performance": {"score": 700}},
        {"index": 2, "outcome": "click_to", "performance": {"score": 500},
         "tags": {"turn_brake": "control"}},
        {"index": 3, "outcome": "lobby_exit", "performance": {"score": 999}},
    ]}
    backfilled = {"0": "brake", "1": "control", "2": "brake", "3": "brake"}
    assert ts.session_rows(stats, turn, backfilled) == ([300], [700, 500])   # the tag beats the file
    assert ts.session_rows(stats, turn) == ([], [500])
    monkeypatch.setattr(ts, "BACKFILL_DIR", tmp_path)
    assert ts.load_backfill(turn) == ({}, None)
    (tmp_path / "turn_brake.json").write_text(json.dumps(
        {"rounds": {"run_a_stats.json": backfilled}, "rounds_listed": 4, "written": "w"}))
    assert ts.load_backfill(turn) == ({"run_a_stats.json": backfilled},
                                      {"file": "turn_brake.json", "rounds_listed": 4, "written": "w"})
    stats_dir = tmp_path / "current"
    stats_dir.mkdir()
    (stats_dir / "run_a_stats.json").write_text(json.dumps(stats))
    assert ts.read_sessions([stats_dir], turn, {"run_a_stats.json": backfilled}) == [
        ("run_a_stats.json", ([300], [700, 500]))]


def test_the_shipped_config_lets_the_turn_brake_share_follow_score():
    ts = _trial_shares()
    turn = next(t for t in ts.TRIALS if t.tag == "turn_brake")
    shipped = ts.trial_config(ts.live_config(), turn)
    assert shipped == {"share": 0.5, "allocation": "thompson", "floor": 0.05, "max_step": 0.10,
                       "step_rounds": 30}


def test_set_turn_brake_share_moves_an_on_trial_and_leaves_an_off_one_off(monkeypatch):
    from test_turn_brake import _turn_ctrl

    ctrl, _ = _turn_ctrl(monkeypatch)
    ctrl._turn_brake.share = 0.5
    ctrl.set_turn_brake_share(0.4)
    assert ctrl._turn_brake.share == 0.4 and ctrl._turn_brake.enabled
    ctrl._turn_brake.share = 0.0          # off: no target range at startup
    ctrl.set_turn_brake_share(0.4)
    assert ctrl._turn_brake.share == 0.0 and ctrl._turn_brake.new_round() is None
    ctrl._target_range.stop()
