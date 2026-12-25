"""CR-018-15: the controller reads and commands perception only through its port.

It used 21 analyzer members at 61 call sites, three of them private. The port
(wingman/perception.py) is now the list; this file fails when the controller
uses an analyzer member not on it, or any private one. ADR 251 D3 widened it: it
also follows the analyzer wherever code outside `class Controller` reaches it
through a Controller (`ctrl._analyzer.x`, `self._ctrl._analyzer.x`, or a local
name assigned from one), in every module under wingman/.
"""

import ast
import copy
import importlib.util
import pathlib

import pytest
import yaml

from constants import CONFIG_PATH
from tests.perception_fake import PerceptionFake
from wingman.analyzer import GameStateAnalyzer
from wingman.perception import PERCEPTION_MEMBERS, Perception
from wingman.state import GameState

_REPO = pathlib.Path(__file__).resolve().parent.parent
_USERS = {"wingman/controller.py": ("self", "_analyzer")}


def _ratchet():
    spec = importlib.util.spec_from_file_location("size_ratchet", _REPO / "scripts" / "size-ratchet.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _members_used(root=None):
    """(path, line, member): the controller's own `self._analyzer.x`, and the analyzer
    reached through a Controller anywhere outside the class (ADR 251 D3)."""
    used = []
    if root is None:
        for path, (owner, attr) in _USERS.items():
            tree = ast.parse((_REPO / path).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Attribute)
                        and isinstance(node.value, ast.Attribute) and node.value.attr == attr
                        and isinstance(node.value.value, ast.Name) and node.value.value.id == owner):
                    used.append((path, node.lineno, node.attr))
    for rel, line, member in _ratchet().analyzer_uses(root or _REPO / "wingman"):
        used.append((f"wingman/{rel}", line, member))
    return used


def test_the_controller_uses_only_the_port():
    off_port = [f"{p}:{ln} {name}" for p, ln, name in _members_used()
                if name not in PERCEPTION_MEMBERS]
    assert off_port == [], (
        "an analyzer member used outside the Perception port: add it to "
        f"wingman/perception.py on purpose, or read it another way: {off_port}")


def test_the_analyzer_is_followed_through_any_controller_reference(tmp_path):
    (tmp_path / "m.py").write_text(
        "def f(ctrl):\n"
        "    an = ctrl._analyzer\n"
        "    return an.not_on_the_port(), ctrl._analyzer.game_state\n"
        "class H:\n"
        "    def tick(self):\n"
        "        return self._ctrl._analyzer._private\n", encoding="utf-8")
    used = sorted(name for _, _, name in _members_used(tmp_path))
    assert used == ["_private", "game_state", "not_on_the_port"]
    assert [n for n in used if n not in PERCEPTION_MEMBERS] == ["_private", "not_on_the_port"]


def test_nothing_private_is_reached_into():
    private = [f"{p}:{ln} {name}" for p, ln, name in _members_used() if name.startswith("_")]
    assert private == []


def test_every_port_member_is_used():
    """A member nothing reads is a stale promise the analyzer has to keep."""
    used = {name for _, _, name in _members_used()}
    assert used >= PERCEPTION_MEMBERS, PERCEPTION_MEMBERS - used


def test_the_real_analyzer_provides_the_whole_port():
    missing = [m for m in PERCEPTION_MEMBERS if not hasattr(GameStateAnalyzer, m)]
    assert missing == []


def test_the_shared_fake_provides_the_whole_port():
    """Built from the port, so it cannot quietly lag the real type."""
    fake = PerceptionFake()
    assert isinstance(fake, Perception)
    missing = [m for m in PERCEPTION_MEMBERS if not hasattr(fake, m)]
    assert missing == []


def test_the_fake_fsm_is_the_real_table():
    fake = PerceptionFake()
    assert fake.trigger_event("unknown_to_lobby_detected") is True
    assert fake.game_state == GameState.GAME_LOBBY
    assert fake.trigger_event("eject_complete") is False, "refused, as the real FSM refuses it"
    assert fake.game_state == GameState.GAME_LOBBY
    assert fake.trigger_calls == ["unknown_to_lobby_detected", "eject_complete"]


@pytest.fixture
def analyzer():
    with pathlib.Path(CONFIG_PATH).open("r", encoding="utf-8") as fh:
        a = GameStateAnalyzer(copy.deepcopy(yaml.safe_load(fh)))
    try:
        yield a
    finally:
        a.cleanup()


def test_an_offered_frame_with_clear_retry_lifts_the_click_hold(analyzer):
    """The operator's 'n' asks for a click now (2026-12-06 08:25)."""
    analyzer._last_lobby_play_click_ts = 1e12
    analyzer.offer_lobby_frame(object())
    assert analyzer._last_lobby_play_click_ts == 1e12
    analyzer.offer_lobby_frame(object(), clear_retry=True)
    assert analyzer._last_lobby_play_click_ts == 0.0


def test_note_battle_event_stamps_the_battle_clock(analyzer):
    analyzer._last_battle_event_ts = 0.0
    analyzer.note_battle_event()
    assert analyzer._last_battle_event_ts > 0.0
