"""Session cycle (ADR 202): stop after N rounds, close the game, wait, exit 75 for make r."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from wingman import session_cycle
from wingman.session_cycle import SessionCycle
from wingman.state import GameState as S


def _round(cycle, *, stop_requested=False, via_unknown=False, end=S.GAME_END_B):
    """One round: lobby flow, battle, the end. Returns every note_state result."""
    seq = [S.GAME_WAITING, S.GAME_STARTING, S.GAME_BATTLE]
    if via_unknown:
        seq += [S.GAME_UNKNOWN, S.GAME_BATTLE]   # ADR 195: HUD gone mid-round
    seq += [end, S.GAME_LOBBY] if end == S.GAME_END_B else [end]
    return [cycle.note_state(st, stop_requested) for st in seq]


def test_stop_comes_at_the_end_of_the_second_round_and_only_then():
    c = SessionCycle(enabled=True, rounds=2, wait_s=120)
    assert not any(_round(c))
    assert c.finished == 1 and not c.pending
    results = _round(c)
    # True exactly once, on GAME_END_B; the lobby after it is the same round.
    assert results.count(True) == 1 and results[3] is True
    assert c.finished == 2 and c.pending
    assert not any(_round(c))          # already pending: no second request


def test_unknown_mid_round_does_not_end_the_round():
    c = SessionCycle(enabled=True, rounds=2, wait_s=0)
    _round(c, via_unknown=True)
    assert c.finished == 1


def test_a_round_whose_end_screen_was_missed_ends_at_the_lobby():
    c = SessionCycle(enabled=True, rounds=1, wait_s=0)
    assert _round(c, end=S.GAME_LOBBY)[-1] is True


def test_lobby_without_a_battle_is_not_a_round():
    c = SessionCycle(enabled=True, rounds=1, wait_s=0)
    for st in (S.GAME_UNKNOWN, S.GAME_LOBBY, S.GAME_WAITING, S.GAME_STARTING,
               S.GAME_LOBBY, S.GAME_END_B):
        assert c.note_state(st, False) is False
    assert c.finished == 0


def test_the_operators_own_stop_is_not_taken_for_the_cycles():
    c = SessionCycle(enabled=True, rounds=1, wait_s=0)
    assert not any(_round(c, stop_requested=True))
    assert not c.should_restart(finish_round_exit=True)


def test_operator_cancel_turns_the_cycle_off_for_the_session():
    c = SessionCycle(enabled=True, rounds=1, wait_s=0)
    _round(c)
    assert c.note_stop_flag(True) is False         # still pending
    assert c.note_stop_flag(False) is True         # 'z' cleared it
    assert c.note_stop_flag(False) is False        # said once
    assert not c.enabled and not c.should_restart(True)
    assert not any(_round(c))


def test_restart_needs_the_finish_round_exit():
    c = SessionCycle(enabled=True, rounds=1, wait_s=0)
    _round(c)
    assert c.should_restart(True) and not c.should_restart(False)


def test_disabled_never_stops():
    c = SessionCycle(enabled=False, rounds=1, wait_s=0)
    assert not any(_round(c) + _round(c))


def test_replay_and_capture_runs_never_cycle():
    section = {"enabled": True, "rounds": 1, "wait_s": 0}
    assert SessionCycle.from_config(section, live=True).enabled
    assert not SessionCycle.from_config(section, live=False).enabled


def test_schema_default_is_off():
    assert not SessionCycle.from_config({}, live=True).enabled


def test_shipped_config_cycles_after_thirty_rounds_and_two_minutes():
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text())["session_cycle"]
    c = SessionCycle.from_config(cfg, live=True)
    assert (c.enabled, c.rounds, c.wait_s) == (True, 30, 120.0)


# --- the exit code -----------------------------------------------------------
# The wait before a relaunch is in test_session_end.py, and test_main_exits.py takes
# main()'s own way out with this code.

def test_the_exit_code_is_the_one_make_loops_on():
    assert session_cycle.EXIT_CODE == 75


# --- the make loop ----------------------------------------------------------

@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_make_r_loops_on_75_and_dry_run_starts_nothing():
    """make -n prints the loop without running it, and it relaunches on 75 only.

    A recipe line naming $(MAKE) runs even under -n; this one started wingman on
    2026-11-23 before CYCLE_MAKE replaced it.
    """
    out = subprocess.run(["make", "-n", "r", "NESTED=0"], capture_output=True,
                         text=True, timeout=60).stdout
    assert "while [ $status -eq 75 ]" in out
    assert "round-scores: " not in out           # the ingest did not run
    recipe = Path("Makefile").read_text().split("\nr:\n", 1)[1]
    recipe = recipe.split("\n\n", 1)[0]
    assert "$(MAKE)" not in recipe and "$(CYCLE_MAKE)" in recipe
    # Wingman ran the ingest before the wait on exit 75; make runs it on any other exit.
    assert ("if [ $$status -ne 75 ]; then $(PYTHON_RUN) scripts/round-scores.py "
            "after-session; fi;") in recipe


STAND_INS = {
    # Each logs what it was called with. Wingman asks for one relaunch, then ends.
    "python": """#!/bin/sh
echo "python $*" >> "$LOG"
case "$*" in *wingman.main*)
  [ -e "$LOG.flown" ] && exit 0
  touch "$LOG.flown"; exit 75;; esac
""",
    "make": """#!/bin/sh
echo "make $*" >> "$LOG"
case "$*" in *launch-game*) exit "$LAUNCH_STATUS";; esac
""",
}


def _run_recipe_r(tmp_path, launch_status):
    """(exit status, what ran) of `make r`'s own recipe with every command a stand-in. The recipe
    comes from `make -n`, so no process here looks like a session to the launcher or a team."""
    for name, body in STAND_INS.items():
        path = tmp_path / name
        path.write_text(body)
        path.chmod(0o755)
    recipe = subprocess.run(
        ["make", "-n", "--no-print-directory", "r", f"PYTHON_RUN={tmp_path}/python",
         f"CYCLE_MAKE={tmp_path}/make", "GAME_LAUNCH_DEPS=launch-game", "WINE_PREFIX=/prefix"],
        capture_output=True, text=True, timeout=60, check=True).stdout
    assert "uv run" not in recipe and "umu" not in recipe      # nothing real is left in it
    log = tmp_path / "ran"
    proc = subprocess.run(["sh", "-c", recipe], cwd=tmp_path, capture_output=True, text=True,
                          timeout=60, env={"PATH": "/usr/bin:/bin", "LOG": str(log),
                                           "LAUNCH_STATUS": str(launch_status)})
    steps = {"session-start": "code", "launch-game": "game", "wingman.main": "wingman",
             "session-end": "end", "after-session": "scores"}
    return proc.returncode, [next(name for word, name in steps.items() if word in line)
                             for line in log.read_text().splitlines()]


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_a_start_takes_the_pushed_code_before_it_opens_the_game(tmp_path):
    """ADR 273, at the first start and at the relaunch."""
    status, ran = _run_recipe_r(tmp_path, 0)
    assert status == 0
    assert ran == ["code", "game", "wingman", "end", "code", "game", "wingman", "end", "scores"]


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_a_game_that_does_not_open_ends_the_start_with_the_new_code_in_place(tmp_path):
    """2026-12-26: a pushed fix never reached the machine, whose game did not open without it."""
    status, ran = _run_recipe_r(tmp_path, 2)
    assert status == 2 and ran == ["code", "game"]


def test_the_cycles_stop_waits_while_the_operator_holds_the_lobby():
    """SAF-001.5: it closes the game. The operator's own `z` is not the cycle's and does not
    wait: it is what they asked for."""
    cycle = SessionCycle(enabled=True, rounds=1, wait_s=120)
    assert not cycle.waits_for(True), "nothing is pending"
    cycle.note_state(S.GAME_BATTLE, False)
    assert cycle.note_state(S.GAME_END_B, False)
    assert cycle.waits_for(True)
    assert not cycle.waits_for(False)
    own = SessionCycle(enabled=True, rounds=1, wait_s=120)
    own.note_state(S.GAME_BATTLE, True)
    own.note_state(S.GAME_END_B, True)
    assert not own.waits_for(True)
