"""The Controller port (ADR 251 D3).

Outside the body of `class Controller`, no code reads or writes a private member
of a Controller. The accesses there were on 2026-12-22 are held in
`tests/controller_port.json`, per module and member: a count may fall and may
not rise, a new member fails, and a fall is banked with `make size-ratchet` in
the same change (D5). Code that moves out of the class is given its inputs.
"""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _ratchet():
    spec = importlib.util.spec_from_file_location("size_ratchet", REPO / "scripts" / "size-ratchet.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


R = _ratchet()


@pytest.fixture(scope="module")
def port():
    return R.load(R.PORT_BASELINE), R.port_accesses()


def _over(base, accesses):
    counts, where = {}, {}
    for mod, line, member in accesses:
        counts[(mod, member)] = counts.get((mod, member), 0) + 1
        where.setdefault((mod, member), []).append(line)
    return [f"{mod}:{member} used {n} times (allowed {base['accesses'].get(mod, {}).get(member, 0)}),"
            f" lines {where[(mod, member)]}"
            for (mod, member), n in sorted(counts.items())
            if n > base["accesses"].get(mod, {}).get(member, 0)]


def _under(base, accesses):
    counts = {}
    for mod, _line, member in accesses:
        counts[(mod, member)] = counts.get((mod, member), 0) + 1
    return [f"{mod}:{member}: {counts.get((mod, member), 0)}, baseline {n}"
            for mod, members in base["accesses"].items() for member, n in members.items()
            if counts.get((mod, member), 0) < n]


def test_no_new_private_access(port):
    base, accesses = port
    over = _over(base, accesses)
    assert over == [], ("a private Controller member used outside the class:\n  "
                        + "\n  ".join(over) + "\n" + R.HOW)


def test_every_fall_is_banked(port):
    base, accesses = port
    under = _under(base, accesses)
    assert under == [], ("fewer private accesses than the baseline, not banked:\n  "
                         + "\n  ".join(under)
                         + "\nRun `make size-ratchet` and keep the lowered tests/controller_port.json.")


def test_every_raise_has_a_reason(port):
    base, _ = port
    main = R.main_copy(R.PORT_BASELINE)
    if main is None:
        pytest.skip("no origin/main copy of tests/controller_port.json to compare with")
    raises = R.unexplained_raises(base, main)
    assert raises == [], ("raised or added since origin/main with no line in `raised`:\n  "
                          + "\n  ".join(raises) + "\n" + R.HOW)


# --- the rule, on fixtures ------------------------------------------------------------

def _found(tmp_path, name, source):
    (tmp_path / name).write_text(source, encoding="utf-8")
    return [(mod, member) for mod, _line, member in R.port_accesses(tmp_path)]


def test_a_read_through_ctrl_is_seen(tmp_path):
    assert _found(tmp_path, "m.py", "def f(ctrl):\n    return ctrl._target_range\n") == [
        ("m.py", "_target_range")]


def test_a_read_through_an_alias_or_an_attribute_is_seen(tmp_path):
    src = ("class H:\n"
           "    def __init__(self, controller):\n"
           "        self._ctrl = controller\n"
           "    def tick(self):\n"
           "        c = self._ctrl\n"
           "        c._pursuing = True\n"
           "        return self._ctrl._gun_cluster\n")
    assert sorted(_found(tmp_path, "m.py", src)) == [("m.py", "_gun_cluster"), ("m.py", "_pursuing")]


def test_getattr_and_an_annotated_parameter_are_seen(tmp_path):
    src = ('def f(c: "Controller", ctrl):\n'
           '    return c._a, getattr(ctrl, "_b", None), getattr(ctrl, "public")\n')
    assert sorted(_found(tmp_path, "m.py", src)) == [("m.py", "_a"), ("m.py", "_b")]


def test_public_members_and_dunders_are_not_accesses(tmp_path):
    assert _found(tmp_path, "m.py", "def f(ctrl):\n    return ctrl.is_pursuing(), ctrl.__class__\n") == []


def test_the_controller_body_may_use_its_own_state_and_helpers_may_not(tmp_path):
    src = ("def _emote_tick(ctrl):\n"
           "    return ctrl._target_tracker\n"
           "class Controller:\n"
           "    def tick(self, ctrl):\n"
           "        return self._x, ctrl._y\n")
    assert _found(tmp_path, "controller.py", src) == [("controller.py", "_target_tracker")]


def test_a_new_access_fails_and_a_removed_one_must_be_banked():
    base = {"accesses": {"m.py": {"_a": 1}}}
    assert _over(base, [("m.py", 3, "_a"), ("m.py", 9, "_b")]) == [
        "m.py:_b used 1 times (allowed 0), lines [9]"]
    assert _under(base, []) == ["m.py:_a: 0, baseline 1"]


def test_lowering_the_port_drops_what_is_gone():
    base = {"accesses": {"m.py": {"_a": 3, "_b": 1}}, "raised": {"m.py:_a": "why"}}
    new, changes = R.lowered_port(base, {"m.py": {"_a": 2}})
    assert new["accesses"] == {"m.py": {"_a": 2}}
    assert new["raised"] == {}
    assert changes == ["port m.py:_a: 3 -> 2", "port m.py:_b: 1 -> 0: dropped"]


def test_a_new_port_member_needs_a_reason():
    main = {"unit": "accesses", "accesses": {"m.py": {"_a": 1}}, "raised": {}}
    base = {"unit": "accesses", "accesses": {"m.py": {"_a": 1, "_b": 1}}, "raised": {}}
    assert R.unexplained_raises(base, main) == ["m.py:_b: 1, added"]
    base["raised"] = {"m.py:_b": "R1 forwarding, until the hotkeys move"}
    assert R.unexplained_raises(base, main) == []
