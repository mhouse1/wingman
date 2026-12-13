"""No Wine registry copy is tracked in git (SEC-001).

A full user.reg backup, scripts/metalstorm-user.reg.bak, was committed in
3d4496f with the game's auth_token, account id and device id in it, and the
repository is public. .gitignore alone does not hold the line: `git add -f`
overrides it, and it has no effect on a path already tracked. So the rule is
asserted here, where `make test` and the pre-push hook run it.

`git ls-files` and `git grep` read the index, so a file that is only staged
fails these tests too, before it is ever committed.

Usage: uv run --active pytest tests/test_no_registry_files_tracked.py -q
"""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# The one registry file allowed in git: the filtered keybindings export.
ALLOWED = "scripts/metalstorm-keybindings.reg"

# A registry file by name: anything.reg, anything.reg.bak and the like, and
# Wine's three hive files whatever follows their name.
_REG_NAME = re.compile(r"(\.reg($|\.)|(^|/)(user|system|userdef)\.reg)", re.IGNORECASE)

# The first line of a Wine hive, a regedit export, or an old regedit export.
_REG_HEADER = r"^(WINE REGISTRY Version|Windows Registry Editor Version|REGEDIT4)"


def _load_keybindings():
    name = "metalstorm_keybindings"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, REPO / "scripts" / "metalstorm-keybindings.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


kb = _load_keybindings()
# The keys the settings sync refuses to copy: login, account, device, chat.
IDENTITY_MARKERS = kb.sync._IDENTITY_MARKERS
# A registry entry line for one of them: "<key containing a marker>"=<value>.
_IDENTITY_ENTRY = re.compile(
    r'^"[^"]*(' + "|".join(re.escape(m) for m in IDENTITY_MARKERS) + r')[^"]*"\s*=')


def _git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args],
                          capture_output=True, text=True, timeout=60)


def _in_git_repo():
    return _git("rev-parse", "--git-dir").returncode == 0


needs_git = pytest.mark.skipif(not _in_git_repo(), reason="not a git checkout")


@needs_git
def test_no_registry_file_is_tracked_but_the_keybindings_export():
    tracked = [p for p in _git("ls-files").stdout.splitlines() if _REG_NAME.search(p)]
    extra = [p for p in tracked if p != ALLOWED]
    assert not extra, (
        f"registry files are tracked by git: {extra}. A registry copy can carry "
        "the game's login token (SEC-001). Untrack with `git rm --cached <path>`; "
        "keybindings go through `make export-keybindings` only."
    )


@needs_git
def test_no_other_tracked_file_starts_like_a_registry_file():
    """Catches a registry copy saved under a name the filename check misses."""
    result = _git("grep", "-l", "-I", "-E", _REG_HEADER)
    found = [p for p in result.stdout.splitlines() if p and p != ALLOWED]
    assert not found, (
        f"tracked files carry a registry header: {found} (SEC-001)."
    )


@needs_git
def test_no_tracked_file_holds_an_identity_registry_entry():
    """Docs and tests may name the identity keys; none may hold an entry for one."""
    args = ["grep", "-l", "-I", "-F"]
    for marker in IDENTITY_MARKERS:
        args += ["-e", marker]
    candidates = [p for p in _git(*args).stdout.splitlines() if p]
    hits = []
    for path in candidates:
        text = (REPO / path).read_text(encoding="utf-8", errors="replace")
        hits += [f"{path}:{n}" for n, line in enumerate(text.splitlines(), 1)
                 if _IDENTITY_ENTRY.match(line)]
    assert not hits, (
        f"tracked files hold registry entries for identity keys: {hits}. "
        "These are login, account or device values (SEC-001)."
    )


def test_the_keybindings_export_holds_only_binding_entries():
    path = REPO / ALLOWED
    entries = kb.parse_file(path.read_text(encoding="utf-8"))
    assert entries, f"{ALLOWED} parsed to no entries"
    identity = [k for k in entries if any(m in k for m in IDENTITY_MARKERS)]
    assert not identity, f"{ALLOWED} holds identity entries: {identity} (SEC-001)"
    not_bindings = [k for k in entries if not kb.is_binding(k)]
    assert not not_bindings, (
        f"{ALLOWED} holds entries that are not keybindings: {not_bindings}. "
        "Regenerate it with `make export-keybindings` (SEC-001)."
    )


@needs_git
@pytest.mark.parametrize("path", [
    "user.reg",
    "system.reg",
    "userdef.reg",
    "user.reg.bak",
    "scripts/metalstorm-user.reg.bak",
    "backups/Metalstorm/user.reg",
])
def test_registry_copies_are_ignored(path):
    """--no-index so a path's being tracked cannot hide a missing rule."""
    assert _git("check-ignore", "-q", "--no-index", path).returncode == 0, (
        f"{path} is not covered by .gitignore (SEC-001)."
    )


@needs_git
def test_the_keybindings_export_is_not_ignored():
    assert _git("check-ignore", "-q", "--no-index", ALLOWED).returncode != 0, (
        f"{ALLOWED} is ignored, so `make export-keybindings` output cannot be committed."
    )


def test_sec001_is_stated_and_names_this_test():
    sdoc = (REPO / "docs/requirements/003-security.sdoc").read_text(encoding="utf-8")
    assert "UID: SEC-001" in sdoc
    assert "tests/test_no_registry_files_tracked.py" in sdoc
