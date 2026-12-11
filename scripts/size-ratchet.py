#!/usr/bin/env python3
"""The size ratchet on wingman's largest functions and classes (Future 020 item 2, ADR 229).

    size-ratchet.py            print each baselined entry beside its size now
    size-ratchet.py --lower    lower the baseline to today's sizes (`make size-ratchet`)
    size-ratchet.py --init     write the baseline from scratch (once, ADR 229)

`tests/size_ratchet.json` lists every function of `function_lines` lines or
more, and every class of `class_lines` or more, in `wingman/*.py`, with its
size when it was last lowered. `tests/test_size_ratchet.py` fails when a listed
entry grows past its size, or an unlisted one reaches the threshold. `--lower`
only lowers a size, and drops an entry that has fallen under the threshold. It
never raises a size or adds an entry: either of those is a hand edit to the
JSON, made in review with its reason.

A function's size is its `def` line to its last line, decorators left out.
Names are `module.py:Class.method`, with nested functions under their parent.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BASELINE = REPO / "tests" / "size_ratchet.json"
FUNCTION_LINES = 120
CLASS_LINES = 500


def measure(root: Path = REPO / "wingman") -> "tuple[dict[str, int], dict[str, int]]":
    """({qualified function name: lines}, {qualified class name: lines})."""
    funcs: "dict[str, int]" = {}
    classes: "dict[str, int]" = {}

    def put(table, name, size):
        key, n = name, 1
        while key in table:              # a property's setter beside its getter
            n += 1
            key = f"{name}#{n}"
        table[key] = size

    def walk(module, node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = prefix + child.name
                put(funcs, f"{module}:{q}", child.end_lineno - child.lineno + 1)
                walk(module, child, q + ".")
            elif isinstance(child, ast.ClassDef):
                q = prefix + child.name
                put(classes, f"{module}:{q}", child.end_lineno - child.lineno + 1)
                walk(module, child, q + ".")
            else:
                walk(module, child, prefix)

    for path in sorted(root.glob("*.py")):
        walk(path.name, ast.parse(path.read_text(encoding="utf-8"), filename=str(path)), "")
    return funcs, classes


def load(path: Path = BASELINE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write(baseline: dict, path: Path = BASELINE) -> None:
    out = dict(baseline)
    out["functions"] = dict(sorted(baseline["functions"].items(), key=lambda kv: (-kv[1], kv[0])))
    out["classes"] = dict(sorted(baseline["classes"].items(), key=lambda kv: (-kv[1], kv[0])))
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def initial(funcs, classes) -> dict:
    return {
        "about": "ADR 229: see scripts/size-ratchet.py. Lower with `make size-ratchet`; "
                 "raise or add only by hand, in review.",
        "function_lines": FUNCTION_LINES,
        "class_lines": CLASS_LINES,
        "functions": {k: v for k, v in funcs.items() if v >= FUNCTION_LINES},
        "classes": {k: v for k, v in classes.items() if v >= CLASS_LINES},
    }


def lowered(baseline: dict, funcs, classes) -> "tuple[dict, list[str]]":
    """The baseline with each entry lowered to its size now; the changes made."""
    out = dict(baseline)
    changes = []
    for table, now, floor in (("functions", funcs, baseline["function_lines"]),
                              ("classes", classes, baseline["class_lines"])):
        kept = {}
        for name, size in baseline[table].items():
            cur = now.get(name)
            if cur is None:
                kept[name] = size        # gone or renamed: the test names it; fix by hand
            elif cur < floor:
                changes.append(f"{name}: {size} -> {cur}, under {floor}: dropped")
            elif cur < size:
                kept[name] = cur
                changes.append(f"{name}: {size} -> {cur}")
            else:
                kept[name] = size
        out[table] = kept
    return out, changes


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--lower", action="store_true")
    g.add_argument("--init", action="store_true")
    args = p.parse_args(argv)
    funcs, classes = measure()
    if args.init:
        write(initial(funcs, classes))
        print(f"wrote {BASELINE.relative_to(REPO)}")
        return 0
    baseline = load()
    if args.lower:
        new, changes = lowered(baseline, funcs, classes)
        write(new)
        print("\n".join(changes) if changes else "nothing to lower")
        return 0
    for table, now in (("functions", funcs), ("classes", classes)):
        for name, size in baseline[table].items():
            cur = now.get(name)
            print(f"{'?' if cur is None else cur:>6} / {size:<6} {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
