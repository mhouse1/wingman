"""Which code a machine has, and how far that is from the code here (ADR 271 D9).

    python3 code_version.py          the checkout in this folder, as one JSON line

`read` says what one machine has. scripts/session-ctl.py runs it here, and sends this file over ssh
to a peer's own python3, so a peer answers whatever tree it has. It writes nothing there.
`compare` sets a machine's answer against this machine's, in this checkout.

The version number changes only at a release, and commits are not the whole answer either: a peer
flies a snapshot of VEDA's working tree (wingman/fleet.py), with what is not committed. So the files
say whether two machines have the same code, and the snapshot, which this checkout still holds, says
which side has changed since.

Standard library only.
"""

import json
import os
import re
import subprocess
import sys

# What a machine runs. Documents and tests are not.
CODE = ("wingman", "scripts", "Makefile", "pyproject.toml", "uv.lock", ".python-version")
# The launcher's own files in wingman/. No session loads them, so none flies older for a change there.
LAUNCHER = ("wingman/code_version.py", "wingman/launcher_model.py", "wingman/launcher_theme.py")
SNAPSHOT_BY = "fleet@localhost"         # fleet.COMMIT_IDENTITY: a snapshot, and no commit of anyone's
DEPLOY = "refs/fleet/deploy"            # fleet.DEPLOY_REF: the code sent last
LOG = 100                               # commits a machine tells of
SHA, AT, SUBJECT, SENT = range(4)       # one commit of a reading; SENT: it is a snapshot


def _git(repo, *args, given=None):
    return subprocess.run(["git", "-C", str(repo), *args], input=given, capture_output=True,
                          text=True, timeout=20, check=True).stdout


def files(repo):
    """{path: blob} of the code on disk, with what is not committed."""
    listed = _git(repo, "ls-files", "-z", "-co", "--exclude-standard", "--", *CODE).split("\0")
    paths = sorted({p for p in listed if p and os.path.isfile(os.path.join(repo, p))})
    blobs = _git(repo, "hash-object", "--stdin-paths", given="".join(f"{p}\n" for p in paths))
    return dict(zip(paths, blobs.split(), strict=True))


def tree_files(repo, rev):
    """{path: blob} of the code in a commit or a tree, or None when this checkout has it not."""
    try:
        listed = _git(repo, "ls-tree", "-r", "-z", rev, "--", *CODE).split("\0")
    except subprocess.CalledProcessError:
        return None
    return {path: about.split()[2] for about, _, path in (e.partition("\t") for e in listed if e)}


def differ(one, other):
    return sorted(p for p in one.keys() | other.keys() if one.get(p) != other.get(p))


def _refused(repo):
    """Whether the code sent last did not start here, so that every session leaves it out
    (fleet.apply)."""
    try:
        path = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "fleet-rejected-tree")
        with open(path.strip(), encoding="utf-8") as fh:
            return fh.read().strip() == _git(repo, "rev-parse", "-q", "--verify",
                                             f"{DEPLOY}^{{tree}}").strip()
    except (OSError, subprocess.CalledProcessError):
        return False


def _log(repo, rev):
    """The newest commits of `rev`, each as SHA, AT, SUBJECT and SENT."""
    log = _git(repo, "log", "-n", str(LOG), "--format=%H%x00%ct%x00%s%x00%ae", rev).splitlines()
    return [[sha, int(at), subject, by == SNAPSHOT_BY]
            for sha, at, subject, by in (line.split("\0") for line in log)]


def _waiting(repo, code):
    """What the next session start changes in `code`, the code on disk (fleet.apply): the files, each
    with its new blob or None for one that goes, and the commits they come with. None: nothing."""
    sent = tree_files(repo, DEPLOY)
    if sent is None or _refused(repo):
        return None
    tracked = _git(repo, "ls-files", "-z", "--", *CODE).split("\0")     # git removes no other file
    changes = {p: sent.get(p) for p in differ(code, sent) if p in sent or p in tracked}
    return {"commits": _log(repo, DEPLOY), "files": changes} if changes else None


def _session_tree():
    """The tree that the session flying here started with, by its own word, or None."""
    try:
        from wingman import machine_state
    except ImportError:                 # a peer whose tree is older than the launcher
        return None
    return (machine_state.read().get("session") or {}).get("tree_hash")


def read(repo="."):
    """What this machine has. `changed` is what differs from its own last commit, `waiting` what its
    next session start changes, and `unflown` what a session loads and has changed since the one that
    flies started (None: none tells)."""
    code, tree = files(repo), _session_tree()
    started = tree_files(repo, tree) if tree else None
    with open(os.path.join(repo, "wingman", "main.py"), encoding="utf-8") as fh:
        number = re.search(r'^WINGMAN_VERSION = "([^"]+)"', fh.read(), re.M)
    return {"number": number.group(1) if number else "?", "commits": _log(repo, "HEAD"),
            "files": code, "changed": differ(code, tree_files(repo, "HEAD") or {}),
            "waiting": _waiting(repo, code), "refused": _refused(repo),
            "unflown": None if started is None else [
                p for p in differ(code, started) if p.startswith("wingman/") and p not in LAUNCHER]}


def _common(repo, commits):
    """(index, files) of the newest state in `commits` that this checkout was in too: a snapshot
    taken here, or a commit in its history. (None, {}) when there is none, or when the snapshot is
    gone from here (git drops one that nothing names after two weeks): what it held beyond its
    commit would then pass for work of the other machine."""
    history, lost = set(_git(repo, "rev-list", "HEAD").split()), False
    for at, commit in enumerate(commits):
        if commit[SENT] or (commit[SHA] in history and not lost):
            found = tree_files(repo, commit[SHA])
            if found is not None:
                return at, found
        lost = lost or commit[SENT]
    return None, {}


def _lacking(repo, commits, base, lacks):
    """The commits made here since `commits`, whose newest state holds `base`, that changed a file
    in `lacks`. A commit of what a snapshot carried already is not one: the peer has its code."""
    head = tree_files(repo, "HEAD") or {}
    paths = [p for p in lacks if head.get(p) != base.get(p)]
    last = next((c[SHA] for c in commits if not c[SENT]), None)
    if not paths or last is None:
        return []
    return _git(repo, "log", "--format=%s", "HEAD", f"^{last}", "--", *paths).splitlines()


def _split(repo, mine, theirs, behind):
    """`behind` as what was sent and waits there for the next session start, and what was not."""
    coming = theirs["waiting"] or {"files": {}}
    new = coming["files"]
    there = [p for p in behind["files"] if p in new and new[p] == mine.get(p)]
    if not there:
        return {"at": None, "files": []}, behind
    left = [p for p in behind["files"] if p not in there]
    return ({"at": coming["commits"][0][AT], "files": there},
            {"commits": _lacking(repo, coming["commits"], {**theirs["files"], **new}, left),
             "files": left})


def compare(repo, ours, theirs):
    """`theirs` against `ours`, the reading of this checkout `repo`. `behind` is what `theirs`
    lacks and `ahead` what only it has, each as commit subjects and files. `waiting` is what it
    lacks only until its next session start, which is not in `behind`. All are empty, with `differ`
    above 0, when nothing says which side changed."""
    mine, other, commits = ours["files"], theirs["files"], theirs["commits"]
    apart = differ(mine, other)
    at, base = _common(repo, commits)
    behind = ahead = {"commits": [], "files": []}
    if at is not None:
        lacks = [p for p in apart if mine.get(p) != base.get(p)]
        behind = {"commits": _lacking(repo, commits[at:], base, lacks), "files": lacks}
        ahead = {"commits": [c[SUBJECT] for c in commits[:at] if not c[SENT]],
                 "files": [p for p in apart if other.get(p) != base.get(p)]}
    waiting, behind = _split(repo, mine, theirs, behind)
    real = next((c for c in commits if not c[SENT]), commits[0])
    newest = commits[at or 0]
    return {"number": theirs["number"], "commit": real[SHA][:7], "at": real[AT],
            "subject": real[SUBJECT], "sent": newest[AT] if newest[SENT] else None,
            "differ": len(apart), "behind": behind, "waiting": waiting, "ahead": ahead,
            **{k: theirs[k] for k in ("changed", "refused", "unflown")}}


if __name__ == "__main__":
    sys.dont_write_bytecode = True      # not even a cache of what _session_tree imports
    sys.path.insert(0, os.getcwd())     # for _session_tree, when run by its path
    print(json.dumps({"version": read()}))
