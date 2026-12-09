"""Design 022 Phase 4: the one per-round trial draw (wingman/round_trial.py)."""

from __future__ import annotations

import ast
import random
from pathlib import Path

import pytest

from wingman.agreement_trial import AgreementTrial
from wingman.closing_brake import ClosingBrake
from wingman.evade_trial import EvadeTrial
from wingman.golden_follow import GoldenFollowTrial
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


def test_evade_trial_draws_on_its_first_engagement():
    trial = EvadeTrial(1.0, rng=random.Random(1))
    trial.new_round()
    assert trial.rounds == 0 and trial.arm is None
    arm, opened = trial.on_alert(10.0, in_pursuit=True)
    assert opened and arm == "evade" and trial.arm == "evade" and trial.rounds == 1
    trial.on_alert(20.0, in_pursuit=True)
    assert trial.rounds == 1            # one draw a round
    trial.new_round()
    assert trial.arm is None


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
from wingman.round_trial import TRIALS_DIR, next_share, p_first_better, read_share  # noqa: E402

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


def test_the_share_file_is_read_only_inside_mains_live_block():
    """Tests and replays must never draw at a share learned on this machine."""
    src = inspect.getsource(main_module.main)
    start, end = _block(src, "if not replay_mode and not capture_mode:\n        behavior_tree.set_terrain_loom(")
    read = src.index('read_share(TRIALS_DIR / "start_climb.json"')
    assert start < read < end
    assert src.count("read_share(") == 1
    assert TRIALS_DIR == REPO / "test_screenshots" / "trials"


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
