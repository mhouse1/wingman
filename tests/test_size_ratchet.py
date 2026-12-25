"""The size ratchet (Future 020 item 2, ADR 229, ADR 251).

wingman's largest functions, classes and files may shrink and may not grow, its
most complex functions may not branch more, and no other unit may reach their
thresholds. Sizes count code lines only (ADR 251 D1). `tests/size_ratchet.json`
is the baseline; `make size-ratchet` lowers it after code shrinks, and must, in
the same change (D5).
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
def tree():
    return R.load(), R.measure()


def _fail(title, lines):
    return f"{title}:\n  " + "\n  ".join(lines) + "\n" + R.HOW


# --- the tree as it is ----------------------------------------------------------------

def test_no_listed_unit_grows(tree):
    base, now = tree
    grew = R.grew(base, now)
    assert grew == [], _fail("grew past the ratchet", grew)


def test_no_unlisted_unit_reaches_the_threshold(tree):
    base, now = tree
    new = R.new_entries(base, now)
    assert new == [], _fail("new entries at the ratchet's thresholds", new)


def test_every_listed_entry_still_exists(tree):
    """A renamed or removed entry: rename it in the JSON (with a `raised` line), or delete it."""
    base, now = tree
    assert R.gone(base, now) == []


def test_every_shrink_is_banked(tree):
    """ADR 251 D5: room a shrink made is lowered in the same change."""
    base, now = tree
    room = R.room(base, now)
    assert room == [], ("under the ratchet's ceiling, room not banked:\n  " + "\n  ".join(room)
                        + "\nRun `make size-ratchet` and keep the lowered tests/size_ratchet.json.")


def test_every_raise_has_a_reason(tree):
    base, _ = tree
    main = R.main_copy(R.BASELINE)
    if main is None:
        pytest.skip("no origin/main to compare with")
    raises = R.unexplained_raises(base, main)
    assert raises == [], _fail("raised or added since origin/main with no line in `raised`", raises)


def test_the_baseline_counts_code_lines(tree):
    base, _ = tree
    assert base["unit"] == R.UNIT
    assert base["thresholds"] == R.THRESHOLDS


def test_the_controller_has_no_base_class():
    """ADR 251 D4: a mixin split would pass every size check and keep one `self`."""
    assert R.controller_bases() == [], R.HOW


# --- the rules, on fixtures -----------------------------------------------------------

def _base(**tables):
    out = {"unit": R.UNIT, "thresholds": dict(R.THRESHOLDS), "raised": {}}
    for table in R.TABLES:
        out[table] = tables.get(table, {})
    return out


def _now(**tables):
    return {table: tables.get(table, {}) for table in R.TABLES}


def test_names_are_qualified_and_nested(tmp_path):
    (tmp_path / "m.py").write_text(
        "class C:\n"
        "    def f(self):\n"
        "        def _run():\n"
        "            pass\n"
        "        return _run\n"
        "    @property\n"
        "    def p(self):\n"
        "        return 1\n"
        "    @p.setter\n"
        "    def p(self, v):\n"
        "        pass\n", encoding="utf-8")
    now = R.measure(tmp_path)
    assert now["functions"] == {"m.py:C.f": 4, "m.py:C.f._run": 2, "m.py:C.p": 2, "m.py:C.p#2": 2}
    assert now["classes"] == {"m.py:C": 11}     # decorators inside a class are its code
    assert now["files"] == {"m.py": 11}
    assert set(now["complexity"]) == set(now["functions"])


def test_prose_does_not_count(tmp_path):
    plain = "def f(x):\n    y = x + 1\n    return y\n"
    prose = ('def f(x):\n'
             '    """What f is for.\n\n    Several lines of it.\n    """\n'
             '    # why the next line exists\n\n'
             '    y = x + 1  # a trailing comment\n'
             '    # and another\n'
             '    return y\n')
    (tmp_path / "a.py").write_text(plain, encoding="utf-8")
    (tmp_path / "b.py").write_text(prose, encoding="utf-8")
    now = R.measure(tmp_path)
    assert now["functions"]["a.py:f"] == now["functions"]["b.py:f"] == 3
    assert now["complexity"]["a.py:f"] == now["complexity"]["b.py:f"] == 1


def test_a_string_that_is_not_a_docstring_counts(tmp_path):
    (tmp_path / "m.py").write_text('def f():\n    x = 1\n    """not a docstring"""\n    return x\n',
                                   encoding="utf-8")
    assert R.measure(tmp_path)["functions"]["m.py:f"] == 4


def test_complexity_counts_each_branch(tmp_path):
    (tmp_path / "m.py").write_text(
        "def f(xs, a, b, c):\n"
        "    if a and b or c:\n"            # if 1, and/or 2
        "        pass\n"
        "    elif a:\n"                     # 1
        "        pass\n"
        "    for x in xs:\n"                # 1
        "        while x:\n"                # 1
        "            x -= 1\n"
        "    try:\n"
        "        pass\n"
        "    except ValueError:\n"          # 1
        "        pass\n"
        "    y = 1 if a else 2\n"           # 1
        "    z = [x for x in xs if x if y]\n"   # 1 + 2
        "    match a:\n"
        "        case 1:\n"                 # 1
        "            pass\n"
        "        case _:\n"                 # 1
        "            pass\n"
        "    def g():\n"                    # measured on its own
        "        if a:\n"
        "            pass\n"
        "    return z, g\n", encoding="utf-8")
    cc = R.measure(tmp_path)["complexity"]
    assert cc["m.py:f"] == 1 + 3 + 1 + 1 + 1 + 1 + 1 + 3 + 2
    assert cc["m.py:f.g"] == 2


def test_an_added_branch_fails_and_a_comment_does_not():
    base = _base(complexity={"m.py:f": 30}, functions={"m.py:f": 100})
    assert R.grew(base, _now(complexity={"m.py:f": 30}, functions={"m.py:f": 100})) == []
    assert R.grew(base, _now(complexity={"m.py:f": 31}, functions={"m.py:f": 100})) == [
        "complexity m.py:f: 31, ceiling 30"]


def test_a_new_complex_function_fails():
    base = _base()
    assert R.new_entries(base, _now(complexity={"m.py:g": 25, "m.py:h": 24})) == [
        "complexity m.py:g: 25, threshold 25"]


def test_a_module_in_a_subpackage_is_measured(tmp_path):
    (tmp_path / "tactics").mkdir()
    (tmp_path / "tactics" / "climb.py").write_text("class ClimbTactic:\n    x = 1\n", encoding="utf-8")
    now = R.measure(tmp_path)
    assert now["classes"] == {"tactics/climb.py:ClimbTactic": 2}
    assert now["files"] == {"tactics/climb.py": 2}


def test_unbanked_room_fails():
    base = _base(functions={"m.py:f": 100}, files={"m.py": 2500})
    assert R.room(base, _now(functions={"m.py:f": 90}, files={"m.py": 2500})) == [
        "functions m.py:f: 90, ceiling 100"]


def test_lowering_only_lowers():
    base = _base(functions={"a.py:f": 300, "a.py:g": 150, "a.py:h": 200},
                 classes={"a.py:C": 900}, complexity={"a.py:f": 40})
    base["raised"] = {"functions/a.py:f": "why", "functions/a.py:h": "why"}
    now = _now(functions={"a.py:f": 280, "a.py:g": 60, "a.py:h": 260},
               classes={"a.py:C": 950}, complexity={"a.py:f": 20})
    new, changes = R.lowered(base, now)
    assert new["functions"] == {"a.py:f": 280, "a.py:h": 200}     # h grew: unchanged
    assert new["classes"] == {"a.py:C": 900}
    assert new["complexity"] == {}
    assert new["raised"] == {"functions/a.py:h": "why"}            # f was lowered: its line goes
    assert "functions a.py:g: 150 -> 60, under 80: dropped" in changes


def test_a_raise_needs_a_reason():
    main = _base(functions={"a.py:f": 100}, classes={"a.py:C": 400})
    base = _base(functions={"a.py:f": 101, "a.py:g": 90}, classes={"a.py:C": 390})
    assert R.unexplained_raises(base, main) == ["functions/a.py:f: 100 -> 101",
                                                "functions/a.py:g: 90, added"]
    base["raised"] = {"functions/a.py:f": "2026-12-23: why", "functions/a.py:g": "renamed from h"}
    assert R.unexplained_raises(base, main) == []


def test_a_main_baseline_from_before_adr_251_compares_nothing():
    old = {"function_lines": 120, "class_lines": 500, "functions": {}, "classes": {}}
    assert R.unexplained_raises(_base(functions={"a.py:f": 900}), old) == []
    assert R.unexplained_raises(_base(functions={"a.py:f": 900}), None) == []


def test_a_base_class_on_the_controller_is_seen(tmp_path):
    (tmp_path / "controller.py").write_text("class Controller(PursuitMixin, metaclass=M):\n    pass\n",
                                            encoding="utf-8")
    assert R.controller_bases(tmp_path / "controller.py") == ["PursuitMixin", "metaclass=M"]
