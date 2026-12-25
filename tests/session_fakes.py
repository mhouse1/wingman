"""The one set of doubles for a session's end (ADR 260, ADR 261).

Three test files need them: the decision (test_session_end.py), the shutdown's steps
(test_session_shutdown.py) and main()'s own exits (test_main_exits.py).
"""

import threading
import unittest.mock as mock

from wingman.session_cycle import SessionCycle
from wingman.shutdown import SessionParts
from wingman.state import GameState


class FakeController:
    """What the operator asked for and holds. `close_all` is what each wait for the
    second Backspace answers, in turn; an exception in it is raised."""

    def __init__(self, *, operator_stop=False, finish_round=False, holds=None, close_all=()):
        self.operator_stop = operator_stop
        self.finish_round = finish_round
        self.holds = holds
        self.close_all_asked = False
        self.hotkeys_released = 0
        self._close_all = list(close_all)

    def operator_stop_requested(self):
        return self.operator_stop

    def finish_round_requested(self):
        return self.finish_round

    def operator_holds(self):
        return self.holds

    def wait_for_close_all(self, timeout=None):
        answer = self._close_all.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def close_all_requested(self):
        return self.close_all_asked

    def release_hotkeys(self):
        self.hotkeys_released += 1


class FakeCloser:
    """Records what is closed. `running` is what each look for the game finds, in turn;
    the last answer repeats."""

    nested_display = ":3"

    def __init__(self, running=(True,)):
        self._running = list(running)
        self.closed = []
        self.looks = 0

    def game_running(self):
        self.looks += 1
        return self._running.pop(0) if len(self._running) > 1 else self._running[0]

    def close_display(self):
        self.closed.append("display")

    def close_session(self):
        self.closed += ["game", "display"]


def a_cycle(*, enabled=True, pending=False, wait_s=0.0):
    """ADR 202's cycle; `pending`: its own stop after the last round has been asked for."""
    cycle = SessionCycle(enabled=enabled, rounds=1, wait_s=wait_s)
    if pending:
        cycle.note_state(GameState.GAME_BATTLE, False)
        assert cycle.note_state(GameState.GAME_END_B, False)
    return cycle


def facts(**over):
    """What `decide` is told in an unattended session on the nested display."""
    given = {"cfg": {}, "cycle": a_cycle(), "ctrl": FakeController(),
             "exit_requested": threading.Event(), "nested_display": ":3", "run_id": "test"}
    assert not over.keys() - given.keys() - {"limit"}
    return {**given, **over}


def built_parts(**over):
    """Every part a session can have, each a mock of one manager, so that the manager's
    `mock_calls` give the order they were put away in. Returns (parts, manager)."""
    m = mock.MagicMock()
    m.analyzer.shadow_respawn_summary.return_value = None
    m.analyzer.health_dropout_summary.return_value = {}
    names = [f for f in SessionParts.__dataclass_fields__
             if f not in ("pointer_isolated_display", "outputs")]
    given = {name: getattr(m, name) for name in names}
    given.update(outputs=(("an output", m.an_output),), pointer_isolated_display=None)
    return SessionParts(**{**given, **over}), m
