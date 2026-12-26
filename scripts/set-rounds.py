"""Set how many rounds a session flies before the game restarts (ADR 202).

`make rounds 30` writes session_cycle.rounds to the untracked `config.local.yaml`
beside the config, which a live run merges over it (CR-018-16), and never to the
tracked config, whose shipped value a test pins. `make rounds` alone prints the
value in force. A session reads the config at startup, so a running one keeps its
own count and the `make r` loop picks the new one up at its next relaunch.

Only the one line changes: the operator's comments in the overlay are kept, which
`write_overlay` does not do.
"""

import argparse
import os
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wingman.config_local import local_path, merge, read_overlay  # noqa: E402

SECTION = "session_cycle"
KEY = "rounds"


def current_cycle(config_path: Path) -> dict:
    """The session_cycle section a live run on this machine would use."""
    shipped = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    section = shipped.get(SECTION) if isinstance(shipped, dict) else None
    if not isinstance(section, dict) or type(section.get(KEY)) is not int:
        raise ValueError(f"config must define {SECTION}.{KEY} as a whole number")
    merged = merge(shipped, read_overlay(config_path))[SECTION]
    if not isinstance(merged, dict):
        raise ValueError(f"{local_path(config_path)}: {SECTION} must be a mapping")
    return merged


def with_rounds(text: str, rounds: int) -> str:
    """`text`, an overlay's YAML, with session_cycle.rounds set and all else as it was."""
    lines = text.splitlines()
    header = next((i for i, line in enumerate(lines)
                   if re.match(rf"{SECTION}:\s*(#.*)?$", line)), None)
    if header is None:
        gap = [""] if lines and lines[-1].strip() else []
        lines += [*gap, f"{SECTION}:", f"  {KEY}: {rounds}"]
        return "\n".join(lines) + "\n"
    indent = "  "
    for i in range(header + 1, len(lines)):
        if not lines[i].strip() or lines[i].lstrip().startswith("#"):
            continue
        child = re.match(r"(\s+)", lines[i])
        if child is None:
            break                               # the next top-level key
        indent = child.group(1)
        found = re.match(rf"(\s+{KEY}:\s*)[^\s#]+(.*)$", lines[i])
        if found:
            lines[i] = f"{found.group(1)}{rounds}{found.group(2)}"
            return "\n".join(lines) + "\n"
    lines.insert(header + 1, f"{indent}{KEY}: {rounds}")
    return "\n".join(lines) + "\n"


def set_rounds(config_path: Path, rounds: int) -> None:
    path = local_path(config_path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    new_text = with_rounds(text, rounds)
    # The edit is by line, so check it against the parsed file before writing. A
    # layout it does not know (`session_cycle: {rounds: 8}`) is refused: there it
    # would add a second section, which YAML reads without complaint.
    try:
        keys = [key.value for key, _ in yaml.compose(new_text).value]
        ok = keys.count(SECTION) == 1 and yaml.safe_load(new_text) == merge(
            read_overlay(config_path), {SECTION: {KEY: rounds}})
    except yaml.YAMLError:
        ok = False
    if not ok:
        raise ValueError(f"cannot edit {path} safely; set {SECTION}.{KEY} there by hand")
    path.write_text(new_text, encoding="utf-8")


def rounds_arg(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
        raise argparse.ArgumentTypeError(f"'{value}' is not a whole number of 1 or more")
    return int(value)


def main() -> None:
    parser = argparse.ArgumentParser(prog="make rounds", description=__doc__)
    parser.add_argument("rounds", type=rounds_arg, nargs="?")
    parser.add_argument("--config", type=Path, default=Path("wingman/config.yaml"))
    args = parser.parse_args()

    try:
        before = current_cycle(args.config)
        if args.rounds is not None:
            set_rounds(args.config, args.rounds)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))

    if args.rounds is None:
        print(f"Session cycle: {before[KEY]} rounds, then a restart")
    else:
        print(f"Session cycle: {args.rounds} rounds, then a restart (was {before[KEY]}). "
              "From the next session; one already running keeps its count.")
    if not before.get("enabled"):
        print(f"{SECTION}.enabled is off, so no session restarts until it is on.")


if __name__ == "__main__":
    main()
