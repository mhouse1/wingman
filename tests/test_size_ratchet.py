"""The size ratchet (Future 020 item 2, ADR 229).

wingman's largest functions and classes may shrink and may not grow, and no
other function or class may reach their size. `tests/size_ratchet.json` is the
baseline; `make size-ratchet` lowers it after code shrinks.
"""

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _ratchet():
    spec = importlib.util.spec_from_file_location("size_ratchet", REPO / "scripts" / "size-ratchet.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HOW = ("Split it, or move code to a module of its own (ADR 229). A deliberate "
        "exception is a hand edit to tests/size_ratchet.json, with its reason in review.")


def test_no_listed_function_or_class_grows():
    r = _ratchet()
    base = r.load()
    funcs, classes = r.measure()
    grew = [f"{name}: {now[name]} lines, ceiling {size}"
            for table, now in (("functions", funcs), ("classes", classes))
            for name, size in base[table].items()
            if name in now and now[name] > size]
    assert grew == [], "grew past the ratchet:\n  " + "\n  ".join(grew) + "\n" + _HOW


def test_no_unlisted_function_or_class_reaches_the_threshold():
    r = _ratchet()
    base = r.load()
    funcs, classes = r.measure()
    new = [f"{name}: {size} lines, threshold {base[limit]}"
           for table, now, limit in (("functions", funcs, "function_lines"),
                                     ("classes", classes, "class_lines"))
           for name, size in now.items()
           if size >= base[limit] and name not in base[table]]
    assert new == [], "new entries at the ratchet's size:\n  " + "\n  ".join(new) + "\n" + _HOW


def test_every_listed_entry_still_exists():
    """A renamed or removed entry: rename it in the JSON, or delete it."""
    r = _ratchet()
    base = r.load()
    funcs, classes = r.measure()
    gone = [name for table, now in (("functions", funcs), ("classes", classes))
            for name in base[table] if name not in now]
    assert gone == []


def test_lowering_only_lowers(tmp_path):
    r = _ratchet()
    base = {"function_lines": 100, "class_lines": 500,
            "functions": {"a.py:f": 300, "a.py:g": 150, "a.py:h": 200},
            "classes": {"a.py:C": 900}}
    funcs = {"a.py:f": 280, "a.py:g": 90, "a.py:h": 260}
    classes = {"a.py:C": 950}
    new, changes = r.lowered(base, funcs, classes)
    assert new["functions"] == {"a.py:f": 280, "a.py:h": 200}     # h grew: unchanged
    assert new["classes"] == {"a.py:C": 900}
    assert "a.py:g: 150 -> 90, under 100: dropped" in changes


def test_names_are_qualified_and_nested(tmp_path):
    r = _ratchet()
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
    funcs, classes = r.measure(tmp_path)
    assert funcs == {"m.py:C.f": 4, "m.py:C.f._run": 2, "m.py:C.p": 2, "m.py:C.p#2": 2}
    assert classes == {"m.py:C": 11}
