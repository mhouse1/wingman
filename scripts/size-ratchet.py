#!/usr/bin/env python3
"""The size ratchet and the Controller port (Future 020 item 2, ADR 229, ADR 251).

    size-ratchet.py            print each baselined entry beside its value now
    size-ratchet.py --lower    lower both baselines to today's values (`make size-ratchet`)
    size-ratchet.py --init     write both baselines from scratch (once, ADR 251)

`tests/size_ratchet.json` holds four tables, each a lower-only ceiling per entry:

- `functions`: every function of 80 code lines or more;
- `classes`: every class of 320 code lines or more;
- `complexity`: every function of complexity 25 or more;
- `files`: every file of 2,000 code lines or more.

A unit's size counts only the lines that carry code (ADR 251 D1), from its
`def` or `class` line to its last line, decorators left out: blank lines,
comment-only lines and docstrings do not count. Complexity (D2) is one, plus one
for each `if`/`elif`, loop, `except` clause, conditional expression, `match`
case, comprehension `for` and `if`, and extra operand of `and`/`or`; a nested
function or class is measured on its own, not in its parent. Names are
`path/under/wingman.py:Class.method`, with nested functions under their parent,
and subpackages are walked (D4).

`tests/controller_port.json` counts, per module and member, the reads and writes
of a Controller's private members outside the body of `class Controller` (D3).

`--lower` only lowers a value, and drops an entry that has fallen under its
threshold or to zero; it drops an entry's `raised` line when it lowers that
entry. It never raises a value or adds an entry: either of those is a hand edit,
with a line in the baseline's `raised` table naming the entry and the reason
(D5). The tests compare each baseline with its copy on `origin/main` to find
raises.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import subprocess
import sys
import tokenize
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "wingman"
BASELINE = REPO / "tests" / "size_ratchet.json"
PORT_BASELINE = REPO / "tests" / "controller_port.json"
UNIT = "code lines"
THRESHOLDS = {"functions": 80, "classes": 320, "complexity": 25, "files": 2000}
TABLES = tuple(THRESHOLDS)

# ADR 251 D6: the advice every failure ends with.
HOW = ("Make room by moving a whole behaviour out: give it a class that owns its state, "
       "and pass it its inputs (ADR 251). Deleting comments makes no room. Code that takes "
       "the Controller and reads its private members fails tests/test_controller_port.py. "
       "A deliberate raise is a hand edit to the baseline, with a line in its `raised` table.")

_NOT_CODE = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
             tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER}
_SCOPES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


# --- measuring ------------------------------------------------------------------------

def code_lines(source: str, tree: ast.AST) -> "set[int]":
    """The line numbers that carry code: no blank, comment-only or docstring line."""
    lines: "set[int]" = set()
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type not in _NOT_CODE:
            lines.update(range(tok.start[0], tok.end[0] + 1))
    for node in ast.walk(tree):
        if isinstance(node, _SCOPES) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                lines.difference_update(range(first.lineno, first.end_lineno + 1))
    return lines


def complexity(fn: ast.AST) -> int:
    """ADR 251 D2: one plus each branch in fn's own body; nested defs and classes excluded."""
    total = 1
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (*_FUNCS, ast.ClassDef)):
            continue
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
                             ast.IfExp, ast.match_case)):
            total += 1
        elif isinstance(node, ast.comprehension):
            total += 1 + len(node.ifs)
        elif isinstance(node, ast.BoolOp):
            total += len(node.values) - 1
        stack.extend(ast.iter_child_nodes(node))
    return total


def _modules(root: Path):
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path.relative_to(root).as_posix(), path


def measure(root: Path = PACKAGE) -> "dict[str, dict[str, int]]":
    """{table: {qualified name: value}} for every unit, listed or not."""
    out: "dict[str, dict[str, int]]" = {t: {} for t in TABLES}

    def put(table, name, value):
        key, n = name, 1
        while key in out[table]:          # a property's setter beside its getter
            n += 1
            key = f"{name}#{n}"
        out[table][key] = value
        return key

    for rel, path in _modules(root):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        code = code_lines(source, tree)
        out["files"][rel] = len(code)

        def size(node, code=code):
            return sum(1 for ln in range(node.lineno, node.end_lineno + 1) if ln in code)

        def walk(node, prefix, rel=rel, size=size):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, _FUNCS):
                    q = prefix + child.name
                    key = put("functions", f"{rel}:{q}", size(child))
                    out["complexity"][key] = complexity(child)
                    walk(child, q + ".")
                elif isinstance(child, ast.ClassDef):
                    q = prefix + child.name
                    put("classes", f"{rel}:{q}", size(child))
                    walk(child, q + ".")
                else:
                    walk(child, prefix)

        walk(tree, "")
    return out


def controller_bases(path: Path = PACKAGE / "controller.py") -> "list[str]":
    """ADR 251 D4: the base classes and keywords of `class Controller` (none allowed)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Controller":
            return [ast.unparse(b) for b in node.bases] + [ast.unparse(k) for k in node.keywords]
    raise LookupError(f"no class Controller in {path}")


# --- the Controller port (ADR 251 D3) -------------------------------------------------

CONTROLLER_NAMES = frozenset({"ctrl", "controller", "_ctrl", "_controller"})


def _private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _annotated_controller(ann) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        return ann.value.split(".")[-1] == "Controller"
    return ((isinstance(ann, ast.Name) and ann.id == "Controller")
            or (isinstance(ann, ast.Attribute) and ann.attr == "Controller"))


class _Scope:
    """The names that hold a Controller, and those that hold its analyzer, in one function."""

    def __init__(self, fn):
        self.names = set(CONTROLLER_NAMES)
        self.analyzers: "set[str]" = set()
        nodes = list(ast.walk(fn)) if fn is not None else []
        for node in nodes:
            if isinstance(node, _FUNCS):
                args = node.args
                for a in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                    if _annotated_controller(a.annotation):
                        self.names.add(a.arg)
        for node in nodes:                # simple aliases: c = ctrl / an = ctrl._analyzer
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)):
                target, value = node.targets[0].id, node.value
                if self.is_controller(value):
                    self.names.add(target)
                elif (isinstance(value, ast.Attribute) and value.attr == "_analyzer"
                      and self.is_controller(value.value)):
                    self.analyzers.add(target)

    def is_controller(self, node) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.names
        return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "self" and node.attr in CONTROLLER_NAMES)

    def is_analyzer(self, node) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.analyzers
        return (isinstance(node, ast.Attribute) and node.attr == "_analyzer"
                and self.is_controller(node.value))


def _outside_controller(tree, rel):
    """(node, scope) for every node outside `class Controller`'s body, scoped per outer function."""
    skip: "set[int]" = set()
    if rel == "controller.py":
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Controller":
                skip = {id(n) for n in ast.walk(node)}
    module_scope = _Scope(None)

    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if id(child) in skip:
                continue
            inner = _Scope(child) if scope is module_scope and isinstance(child, _FUNCS) else scope
            yield child, inner
            yield from visit(child, inner)

    yield from visit(tree, module_scope)


def port_accesses(root: Path = PACKAGE) -> "list[tuple[str, int, str]]":
    """(module, line, member) for each private Controller member used outside the class."""
    found = []
    for rel, path in _modules(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node, scope in _outside_controller(tree, rel):
            if isinstance(node, ast.Attribute) and _private(node.attr) and scope.is_controller(node.value):
                found.append((rel, node.lineno, node.attr))
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                  and node.func.id in ("getattr", "setattr", "hasattr", "delattr")
                  and len(node.args) >= 2 and scope.is_controller(node.args[0])
                  and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)
                  and _private(node.args[1].value)):
                found.append((rel, node.lineno, node.args[1].value))
    return found


def port_counts(root: Path = PACKAGE) -> "dict[str, dict[str, int]]":
    counts: "dict[str, dict[str, int]]" = {}
    for rel, _line, member in port_accesses(root):
        counts.setdefault(rel, {})
        counts[rel][member] = counts[rel].get(member, 0) + 1
    return counts


def analyzer_uses(root: Path = PACKAGE) -> "list[tuple[str, int, str]]":
    """(module, line, member) for the analyzer reached through a Controller, outside the class."""
    found = []
    for rel, path in _modules(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node, scope in _outside_controller(tree, rel):
            if isinstance(node, ast.Attribute) and scope.is_analyzer(node.value):
                found.append((rel, node.lineno, node.attr))
    return found


# --- the checks -----------------------------------------------------------------------

def grew(base: dict, now: dict) -> "list[str]":
    return [f"{table} {name}: {now[table][name]}, ceiling {ceiling}"
            for table in TABLES for name, ceiling in base[table].items()
            if name in now[table] and now[table][name] > ceiling]


def new_entries(base: dict, now: dict) -> "list[str]":
    th = base["thresholds"]
    return [f"{table} {name}: {value}, threshold {th[table]}"
            for table in TABLES for name, value in now[table].items()
            if value >= th[table] and name not in base[table]]


def gone(base: dict, now: dict) -> "list[str]":
    return [f"{table} {name}" for table in TABLES for name in base[table] if name not in now[table]]


def room(base: dict, now: dict) -> "list[str]":
    """ADR 251 D5: entries under their ceiling, whose room has not been banked."""
    return [f"{table} {name}: {now[table][name]}, ceiling {ceiling}"
            for table in TABLES for name, ceiling in base[table].items()
            if name in now[table] and now[table][name] < ceiling]


def _flat(baseline: dict) -> "dict[str, int]":
    """Every entry of a baseline as {key: value}; keys match the `raised` table's."""
    if "accesses" in baseline:
        return {f"{mod}:{member}": n for mod, members in baseline["accesses"].items()
                for member, n in members.items()}
    return {f"{table}/{name}": v for table in TABLES for name, v in baseline[table].items()}


def unexplained_raises(base: dict, main: "dict | None") -> "list[str]":
    """Entries raised or added since `main` with no line in `raised` (ADR 251 D5).

    A main baseline from before ADR 251 (no code-line unit) has nothing to compare.
    """
    if main is None or main.get("unit") != base.get("unit"):
        return []
    was, reasons = _flat(main), base.get("raised", {})
    out = []
    for key, value in _flat(base).items():
        if key in reasons:
            continue
        if key not in was:
            out.append(f"{key}: {value}, added")
        elif value > was[key]:
            out.append(f"{key}: {was[key]} -> {value}")
    return out


def main_copy(path: Path) -> "dict | None":
    """The baseline as committed on origin/main, or None where git cannot say."""
    rel = path.relative_to(REPO).as_posix()
    try:
        done = subprocess.run(["git", "-C", str(REPO), "show", f"origin/main:{rel}"],
                              capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    try:
        return json.loads(done.stdout)
    except ValueError:
        return None


# --- the baselines --------------------------------------------------------------------

def load(path: Path = BASELINE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write(baseline: dict, path: Path = BASELINE) -> None:
    out = dict(baseline)
    for table in TABLES:
        if table in out:
            out[table] = dict(sorted(out[table].items(), key=lambda kv: (-kv[1], kv[0])))
    if "accesses" in out:
        out["accesses"] = {mod: dict(sorted(members.items()))
                           for mod, members in sorted(out["accesses"].items())}
    out["raised"] = dict(sorted(out.get("raised", {}).items()))
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def initial(now: dict) -> dict:
    out = {
        "about": "ADR 229 and ADR 251: see scripts/size-ratchet.py. Lower with "
                 "`make size-ratchet`; raise or add only by hand, with a line in `raised`.",
        "unit": UNIT,
        "thresholds": dict(THRESHOLDS),
    }
    for table in TABLES:
        out[table] = {k: v for k, v in now[table].items() if v >= THRESHOLDS[table]}
    out["raised"] = {}
    return out


def initial_port(counts: dict) -> dict:
    return {
        "about": "ADR 251 D3: private Controller members used outside `class Controller`, "
                 "per module and member. Lower with `make size-ratchet`; a new use is a hand "
                 "edit with a line in `raised`.",
        "unit": "accesses",
        "accesses": counts,
        "raised": {},
    }


def lowered(base: dict, now: dict) -> "tuple[dict, list[str]]":
    """The baseline with each entry lowered to its value now; the changes made."""
    out = dict(base)
    raised = dict(base.get("raised", {}))
    changes = []
    for table in TABLES:
        floor = base["thresholds"][table]
        kept = {}
        for name, ceiling in base[table].items():
            cur = now[table].get(name)
            if cur is None:
                kept[name] = ceiling     # gone or renamed: the test names it; fix by hand
            elif cur < floor:
                changes.append(f"{table} {name}: {ceiling} -> {cur}, under {floor}: dropped")
                raised.pop(f"{table}/{name}", None)
            elif cur < ceiling:
                kept[name] = cur
                changes.append(f"{table} {name}: {ceiling} -> {cur}")
                raised.pop(f"{table}/{name}", None)
            else:
                kept[name] = ceiling
        out[table] = kept
    out["raised"] = raised
    return out, changes


def lowered_port(base: dict, counts: dict) -> "tuple[dict, list[str]]":
    out = dict(base)
    raised = dict(base.get("raised", {}))
    accesses, changes = {}, []
    for mod, members in base["accesses"].items():
        for member, ceiling in members.items():
            cur = counts.get(mod, {}).get(member, 0)
            if cur < ceiling:
                changes.append(f"port {mod}:{member}: {ceiling} -> {cur}"
                               + (": dropped" if cur == 0 else ""))
                raised.pop(f"{mod}:{member}", None)
            if min(cur, ceiling):
                accesses.setdefault(mod, {})[member] = min(cur, ceiling)
    out["accesses"], out["raised"] = accesses, raised
    return out, changes


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--lower", action="store_true")
    g.add_argument("--init", action="store_true")
    args = p.parse_args(argv)
    now, counts = measure(), port_counts()
    if args.init:
        write(initial(now))
        write(initial_port(counts), PORT_BASELINE)
        print(f"wrote {BASELINE.relative_to(REPO)} and {PORT_BASELINE.relative_to(REPO)}")
        return 0
    base, port = load(), load(PORT_BASELINE)
    if args.lower:
        new, changes = lowered(base, now)
        new_port, port_changes = lowered_port(port, counts)
        write(new)
        write(new_port, PORT_BASELINE)
        changes += port_changes
        print("\n".join(changes) if changes else "nothing to lower")
        return 0
    for table in TABLES:
        for name, ceiling in base[table].items():
            cur = now[table].get(name)
            print(f"{'?' if cur is None else cur:>6} / {ceiling:<6} {table:<10} {name}")
    for mod, members in port["accesses"].items():
        for member, ceiling in members.items():
            print(f"{counts.get(mod, {}).get(member, 0):>6} / {ceiling:<6} {'port':<10} {mod}:{member}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
