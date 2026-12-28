"""The replay test's stand-ins answer everything wingman asks of the real ones.

tests/test_replay_integration_path1_path2.py runs the real main() with a FakeController
and a FakePerformanceTracker, and `make test` leaves it out because it takes minutes of
real OCR. So a new `ctrl.something()` broke `make ocr` and nothing said so: by 2026-12-25
the stand-ins lacked 24 members. This file reads the source instead of running it, so
`make test` says so at once.

It cannot see a stand-in that answers wrongly; only `make ocr` can.
"""

import ast
import pathlib

import pytest

from tests.test_replay_integration_path1_path2 import FakeController, FakePerformanceTracker
from wingman.tick_handlers import _ROUND_START_DRAWS

_WINGMAN = pathlib.Path(__file__).resolve().parent.parent / "wingman"

# The names each real object goes by outside its own class. `tracker` is also the target
# tracker's name, so only members the real class has are counted.
_CONTROLLER = ("controller.py", "Controller", {"ctrl", "_ctrl", "controller", "_controller"})
_TRACKER = ("performance.py", "PerformanceTracker", {"tracker", "_tracker", "perf", "_perf"})

# Not scanned: the real controller itself, and the hotkeys only it registers.
_SKIPPED = {"controller.py", "hotkeys.py"}

# A call whose member is a variable, and the members it stands for.
_BY_VARIABLE = {"getattr(self._ctrl, draw)": _ROUND_START_DRAWS}

# Members FakeController does without, by why a replay never asks for them.
_NEVER_IN_A_REPLAY = {
    "a pursuit: the stand-in flies none": {
        "_analyzer", "_gun_cluster", "_gun_range_max_age_s", "_pursuing", "_target_range"},
    "a climb: the stand-in's is_climbing() is False": {
        "_climb_emergency_requested"},
    "a missile warning: no picture shows one": {
        "flare_roll", "flares_wait_for_special_grey"},
    "a jet's own weapon or feature: no jet is on record and no picture shows a known glyph": {
        "activate_auxiliary_feature", "activate_special_weapon", "flight_keys_held",
        "hold_special_weapon", "shot_gate", "special_hold_active"},
    "the terrain service and its golden paths: live only": {
        "clear_golden_follow", "golden_follow_arm", "note_hold_target_withheld",
        "pursuit_holds_target", "resupply_run_active", "ring_descent_reach_m",
        "set_golden_follow", "set_ring_height"},
    "the session cycle: live only": {
        "request_finish_round"},
}
_EXCUSED = set().union(*_NEVER_IN_A_REPLAY.values())


def _name(node) -> "str | None":
    """`ctrl` for both `ctrl` and `self.ctrl`."""
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)


def _is_live_only(test) -> bool:
    """`not replay_mode`, alone or with more conditions behind `and`."""
    parts = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else [test]
    return any(isinstance(p, ast.UnaryOp) and isinstance(p.op, ast.Not)
               and _name(p.operand) == "replay_mode" for p in parts)


def _reads(node, names):
    """(line, member) of every read off an object called one of `names` that fails when the
    member is missing. A getattr with a default does not, nor does an assignment, and the
    body of an `if not replay_mode` never runs in a replay."""
    if isinstance(node, ast.Attribute) and _name(node.value) in names:
        if not isinstance(node.ctx, ast.Store):
            yield node.lineno, node.attr
    elif (isinstance(node, ast.Call) and _name(node.func) == "getattr"
            and len(node.args) == 2 and _name(node.args[0]) in names):
        member = node.args[1]
        yield node.lineno, (member.value if isinstance(member, ast.Constant) else ast.unparse(node))
    skipped = node.body if isinstance(node, ast.If) and _is_live_only(node.test) else ()
    for child in ast.iter_child_nodes(node):
        if child not in skipped:
            yield from _reads(child, names)


def _members(filename: str, cls: str) -> "set[str]":
    """What the real class has: its methods and class names, and what it sets on `self`."""
    tree = ast.parse((_WINGMAN / filename).read_text(encoding="utf-8"))
    body = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    found = {n.name for n in body.body if isinstance(n, ast.FunctionDef)}
    found |= {n.id for s in body.body for n in ast.walk(s)
              if isinstance(s, (ast.Assign, ast.AnnAssign))
              and isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    return found | {n.attr for n in ast.walk(body) if isinstance(n, ast.Attribute)
                    and isinstance(n.ctx, ast.Store) and _name(n.value) == "self"}


def _lacking(real, stand_in, root=_WINGMAN) -> "dict[str, list[str]]":
    """The members wingman reads that `stand_in` has no answer for, and where."""
    filename, cls, names = real
    known = _members(filename, cls)
    lacking: "dict[str, list[str]]" = {}
    for path in sorted(root.rglob("*.py")):
        if path.name in _SKIPPED:
            continue
        for line, read in _reads(ast.parse(path.read_text(encoding="utf-8")), names):
            if read not in known and not read.startswith("getattr("):
                continue
            for member in _BY_VARIABLE.get(read, (read,)):
                if not hasattr(stand_in, member):
                    lacking.setdefault(member, []).append(f"{path.name}:{line}")
    return lacking


@pytest.mark.parametrize("real, stand_in, excused", [
    (_CONTROLLER, FakeController, _EXCUSED),
    (_TRACKER, FakePerformanceTracker, set()),
], ids=["controller", "performance tracker"])
def test_the_stand_in_answers_what_wingman_asks(real, stand_in, excused):
    missing = {m: at for m, at in _lacking(real, stand_in()).items() if m not in excused}
    assert missing == {}, (
        f"wingman reads these off its {real[1]}, and {stand_in.__name__} in "
        "tests/test_replay_integration_path1_path2.py lacks them, so `make ocr` will fail or "
        "swallow an error. Add each one there; or, if a replay can never get to it, to "
        f"_NEVER_IN_A_REPLAY in this file with the reason: {missing}")


def test_the_excused_members_are_still_needed_here():
    """An entry the stand-in now has, or nothing reads any more, would hide a later gap."""
    stale = _EXCUSED - set(_lacking(_CONTROLLER, FakeController()))
    assert stale == set(), f"take these out of _NEVER_IN_A_REPLAY: {sorted(stale)}"


def test_the_scan_sees_every_way_a_member_is_read(tmp_path):
    (tmp_path / "m.py").write_text(
        "def main(ctrl, replay_mode, capture_mode):\n"
        "    ctrl.cleanup()\n"                                        # a call
        "    wire(ctrl.is_climbing)\n"                                # handed on
        "    getattr(ctrl, 'is_ejecting')()\n"                        # by name
        "    ctrl.not_a_controller_member()\n"
        "    if not replay_mode and not capture_mode:\n"
        "        ctrl.set_jet_source(None)\n"                         # live only
        "    else:\n"
        "        ctrl.roll_left()\n"
        "    if replay_mode or not replay_mode:\n"
        "        ctrl.roll_right()\n"
        "class Handler:\n"
        "    def tick(self):\n"
        "        getattr(self._ctrl, 'reload_flares', None)\n"        # tolerated
        "        self._ctrl._hud_renderer = None\n"                   # assigned
        "        for draw in DRAWS:\n"
        "            getattr(self._ctrl, draw)()\n"
        "        getattr(self._ctrl, other)()\n", encoding="utf-8")
    assert set(_lacking(_CONTROLLER, object(), tmp_path)) == {
        "cleanup", "is_climbing", "is_ejecting", "roll_left", "roll_right",
        *_ROUND_START_DRAWS, "getattr(self._ctrl, other)"}
