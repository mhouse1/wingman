"""Code Review 006 DESIGN-3: GAME_STARTING has a timeout the controller cannot take with it.

The controller's starting loop fires `starting_timeout` at
`mission.starting_max_wait_s`. A loop that never started, or died, left the FSM in
GAME_STARTING for good; the main loop now backs it up, `STARTING_BACKSTOP_MARGIN_S`
after the loop's own limit.
"""

import copy
import pathlib
import time

import pytest
import yaml

from constants import CONFIG_PATH
from wingman.analyzer import GameStateAnalyzer
from wingman.starting_backstop import STARTING_BACKSTOP_MARGIN_S, StartingBackstop
from wingman.state import GameEvent, GameState


def _config() -> dict:
    with pathlib.Path(CONFIG_PATH).open("r", encoding="utf-8") as fh:
        return copy.deepcopy(yaml.safe_load(fh))


@pytest.fixture
def analyzer():
    a = GameStateAnalyzer(_config())
    try:
        yield a
    finally:
        a.cleanup()


class _Analyzer:
    """Just the FSM: a state, the transition subscription, and the trigger."""

    game_state = GameState.GAME_UNKNOWN

    def __init__(self):
        self.triggers = []

    def subscribe(self, event, callback, *, name):
        assert event is GameEvent.FSM_TRANSITION
        self.callback = callback

    def enter(self, state: GameState, ts: float) -> None:
        prev, self.game_state = self.game_state, state
        self.callback("test", prev.name, state.name, ts)

    def trigger_event(self, name: str) -> bool:
        self.triggers.append(name)
        return True


def _into_starting(analyzer) -> float:
    assert analyzer.trigger_event("unknown_to_lobby_detected")
    before = time.time()
    assert analyzer.trigger_event("cancel_detected")
    assert analyzer.game_state == GameState.GAME_STARTING
    return before


def test_a_starting_state_no_loop_ends_is_moved_to_stalled(analyzer):
    """Nothing runs the starting loop here, as when it never started or died."""
    backstop = StartingBackstop(analyzer, 150.0)
    entered = _into_starting(analyzer)
    assert not backstop.tick(now=entered + 150.0)     # the loop's own limit: its turn
    assert analyzer.game_state == GameState.GAME_STARTING
    assert backstop.tick(now=entered + 150.0 + STARTING_BACKSTOP_MARGIN_S + 1.0)
    assert analyzer.game_state == GameState.GAME_STARTING_STALLED
    assert not backstop.tick(now=entered + 1000.0)    # once per entry


def test_a_state_the_loop_ended_is_left_alone(analyzer):
    backstop = StartingBackstop(analyzer, 150.0)
    entered = _into_starting(analyzer)
    assert analyzer.trigger_event("good_luck_detected")
    assert not backstop.tick(now=entered + 1000.0)
    assert analyzer.game_state == GameState.GAME_BATTLE


def test_each_entry_into_starting_has_its_own_clock():
    fake = _Analyzer()
    backstop = StartingBackstop(fake, 150.0, margin_s=30.0)
    fake.enter(GameState.GAME_STARTING, 1000.0)
    fake.enter(GameState.GAME_STARTING_STALLED, 1100.0)
    fake.enter(GameState.GAME_STARTING, 1200.0)       # starting_recovery
    assert not backstop.tick(now=1000.0 + 181.0)      # the first entry's limit is gone
    assert not backstop.tick(now=1200.0 + 179.0)
    assert backstop.tick(now=1200.0 + 180.0)
    assert fake.triggers == ["starting_timeout"]


def test_nothing_fires_before_the_fsm_reports_a_starting_entry():
    fake = _Analyzer()
    backstop = StartingBackstop(fake, 150.0)
    fake.game_state = GameState.GAME_STARTING          # no transition event seen
    assert not backstop.tick(now=1e12)
    assert fake.triggers == []


@pytest.mark.parametrize("signal, limit", [("hud", 240.0), ("good_luck", 253.0)])
def test_the_limit_is_the_loops_own(signal, limit):
    """`starting_max_wait_s`, plus the Good-Luck wait when that loop runs: the wait
    can start just inside the limit (config: 240 s and 13 s)."""
    cfg = _config()
    cfg["mission"]["starting_signal"] = signal
    assert cfg["mission"]["starting_max_wait_s"] == 240.0
    assert cfg["mission"]["good_luck_wait_s"] == 13.0
    fake = _Analyzer()
    backstop = StartingBackstop.from_config(fake, cfg)
    fake.enter(GameState.GAME_STARTING, 1000.0)
    assert not backstop.tick(now=1000.0 + limit + STARTING_BACKSTOP_MARGIN_S - 0.5)
    assert backstop.tick(now=1000.0 + limit + STARTING_BACKSTOP_MARGIN_S)


def test_the_main_loop_ticks_the_backstop():
    src = pathlib.Path("wingman/main.py").read_text(encoding="utf-8")
    assert "starting_backstop = StartingBackstop.from_config(analyzer, cfg)" in src
    assert "starting_backstop.tick()" in src
