"""How far a machine's code is from the code here (wingman/code_version.py, ADR 271 D9), between two
real checkouts, with the fleet link's own snapshot and apply steps."""

import ast
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from wingman import code_version as cv
from wingman import fleet

REPO = Path(__file__).resolve().parent.parent
GIT_ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ID}).stdout.strip()


def _write(repo, **texts):
    for name, text in texts.items():
        (repo / "wingman" / f"{name}.py").write_text(f"{text}\n")


def _commit(repo, subject):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)


@pytest.fixture(autouse=True)
def no_session(monkeypatch):
    """The session that flies on the machine that runs the tests is not theirs."""
    monkeypatch.setattr(cv, "_session_tree", lambda: None)


@pytest.fixture
def veda(tmp_path):
    repo = tmp_path / "veda"
    (repo / "wingman").mkdir(parents=True)
    (repo / "docs").mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("config.local.yaml\n")
    (repo / "docs" / "001.md").write_text("words\n")
    _write(repo, main='WINGMAN_VERSION = "1.10.0"', aim="aim 1", gun="gun 1")
    _commit(repo, "first")
    return repo


@pytest.fixture
def peer(tmp_path, veda):
    repo = tmp_path / "peer"
    _git(tmp_path, "clone", "-q", str(veda), str(repo))
    return repo


def _push(veda, peer):
    commit, _ = fleet.snapshot(veda)
    _git(veda, "push", "-q", "--force", str(peer), f"{commit}:{fleet.DEPLOY_REF}")


def _send(veda, peer, starts=True):
    """A push and the peer's next session start, as `make r` does both."""
    _push(veda, peer)
    return _start(peer, starts)


def _start(peer, starts=True):
    done = types.SimpleNamespace(returncode=0 if starts else 1, stdout="", stderr="ImportError")
    return fleet.apply(peer, python="python", runner=lambda *a, **k: done, log=lambda _m: None)


def _stands(veda, peer):
    """(commits behind, files behind, commits ahead, files ahead) of the peer."""
    told = cv.compare(veda, cv.read(veda), cv.read(peer))
    short = [[Path(p).stem for p in told[side]["files"]] for side in ("behind", "ahead")]
    assert (told["differ"] == 0) == (cv.files(veda) == cv.files(peer))
    return told["behind"]["commits"], short[0], told["ahead"]["commits"], short[1]


SAME = ([], [], [], [])


def test_a_peer_with_the_code_that_was_sent_has_the_same_code(veda, peer):
    _write(veda, aim="aim 2, not committed", new="a new file")
    _send(veda, peer)
    told = cv.compare(veda, cv.read(veda), cv.read(peer))
    assert _stands(veda, peer) == SAME and told["differ"] == 0
    assert told["sent"] and (told["number"], told["subject"]) == ("1.10.0", "first")


def test_work_here_since_then_puts_it_behind_by_files(veda, peer):
    _write(veda, aim="aim 2")
    _send(veda, peer)
    _write(veda, gun="gun 2")
    (veda / "wingman" / "aim.py").unlink()
    (veda / "docs" / "001.md").write_text("documents do not count\n")
    assert _stands(veda, peer) == ([], ["aim", "gun"], [], [])


def test_a_commit_of_code_the_peer_has_already_puts_it_behind_by_nothing(veda, peer):
    """The usual order: try a change on every machine, then commit it."""
    _write(veda, aim="aim 2")
    _send(veda, peer)
    _commit(veda, "better aim")
    assert _stands(veda, peer) == SAME
    _write(veda, aim="aim 3")                                  # and work goes on in the same file
    assert _stands(veda, peer) == ([], ["aim"], [], [])        # one edit, and not "1 commit"


def test_commits_here_since_then_are_counted_when_they_change_code(veda, peer):
    _send(veda, peer)
    _write(veda, aim="aim 2")
    _commit(veda, "better aim")
    (veda / "docs" / "001.md").write_text("more words\n")
    _commit(veda, "only words")
    _write(veda, gun="gun 2")
    _commit(veda, "better gun")
    assert _stands(veda, peer) == (["better gun", "better aim"], ["aim", "gun"], [], [])


def test_an_edit_on_the_peer_puts_it_ahead_and_may_go_with_behind(veda, peer):
    _send(veda, peer)
    _write(peer, gun="tuned on the peer")
    assert _stands(veda, peer) == ([], [], [], ["gun"])
    _write(veda, aim="aim 2")
    assert _stands(veda, peer) == ([], ["aim"], [], ["gun"])
    _write(veda, gun="gun 2")
    assert _stands(veda, peer) == ([], ["aim", "gun"], [], ["gun"])


def test_a_commit_made_on_the_peer_puts_it_ahead_by_a_commit(veda, peer):
    """This checkout has never seen the commit: only the peer can tell of it."""
    _write(peer, gun="gun 2")
    _commit(peer, "made on the peer")
    assert _stands(veda, peer) == ([], [], ["made on the peer"], ["gun"])
    _write(veda, aim="aim 2")
    _commit(veda, "made here")
    assert _stands(veda, peer) == (["made here"], ["aim"], ["made on the peer"], ["gun"])


def test_a_squashed_branch_is_no_difference(veda, peer):
    """After a squash merge no commit of the branch is in the history here (squash merges only,
    2026-09-26). Counted by commits alone, the peer would be ahead by the whole branch."""
    main = _git(veda, "rev-parse", "--abbrev-ref", "HEAD")
    _git(veda, "checkout", "-q", "-b", "branch")
    for n in (2, 3):
        _write(veda, aim=f"aim {n}")
        _commit(veda, f"step {n}")
    _send(veda, peer)
    _git(veda, "checkout", "-q", main)
    _git(veda, "merge", "-q", "--squash", "branch")
    _commit(veda, "the branch, squashed")
    assert _stands(veda, peer) == SAME
    _write(veda, gun="gun 2")
    assert _stands(veda, peer) == ([], ["gun"], [], [])


def test_nothing_is_claimed_once_the_snapshot_is_gone_from_here(veda, peer):
    _write(veda, aim="aim 2")
    _send(veda, peer)
    _git(veda, "update-ref", "-d", fleet.SNAPSHOT_REF)
    _git(veda, "prune", "--expire=now")
    _write(veda, gun="gun 2")
    told = cv.compare(veda, cv.read(veda), cv.read(peer))
    assert told["differ"] == 1 and told["behind"] == told["ahead"] == {"commits": [], "files": []}


def test_a_peer_that_refused_the_code_sent_last_says_so(veda, peer):
    _send(veda, peer)
    _write(veda, aim="aim that does not import")
    assert not cv.read(peer)["refused"]
    assert _send(veda, peer, starts=False).outcome == "rolled-back"
    told = cv.compare(veda, cv.read(veda), cv.read(peer))
    assert told["refused"] and _stands(veda, peer) == ([], ["aim"], [], [])
    _write(veda, aim="aim that does")
    assert _send(veda, peer).outcome == "applied" and not cv.read(peer)["refused"]


def _waits(veda, peer):
    """(files that wait for the peer's next start, commits behind, files behind)."""
    told = cv.compare(veda, cv.read(veda), cv.read(peer))
    assert (told["waiting"]["at"] is None) == (not told["waiting"]["files"])
    return ([Path(p).stem for p in told["waiting"]["files"]], told["behind"]["commits"],
            [Path(p).stem for p in told["behind"]["files"]])


def test_code_that_was_sent_waits_and_is_not_behind(veda, peer):
    """2026-12-27: both peers showed "4 files behind" with those four files already there, in place
    at their next session start."""
    _send(veda, peer)
    assert _waits(veda, peer) == ([], [], [])
    _write(veda, aim="aim 2", new="a new file")
    (veda / "wingman" / "gun.py").unlink()
    assert _waits(veda, peer) == ([], [], ["aim", "gun", "new"])
    _push(veda, peer)
    assert _waits(veda, peer) == (["aim", "gun", "new"], [], [])
    _commit(veda, "what was sent, committed")
    assert _waits(veda, peer) == (["aim", "gun", "new"], [], [])
    assert _start(peer).outcome == "applied"
    assert _waits(veda, peer) == ([], [], []) and cv.files(peer) == cv.files(veda)


def test_what_changed_here_after_it_was_sent_is_behind(veda, peer):
    _send(veda, peer)
    _write(veda, aim="aim 2", gun="gun 2")
    _push(veda, peer)
    _write(veda, gun="gun 3")
    assert _waits(veda, peer) == (["aim"], [], ["gun"])
    _commit(veda, "better gun")
    assert _waits(veda, peer) == (["aim"], ["better gun"], ["gun"])
    _write(veda, aim="aim 3")
    assert _waits(veda, peer) == ([], ["better gun"], ["aim", "gun"])


def test_the_next_start_is_told_as_it_goes(veda, peer):
    """`waiting` says what fleet.apply does to the disk: an edit there goes, and a new file that was
    never sent stays."""
    _send(veda, peer)
    _write(veda, aim="aim 2")
    (veda / "wingman" / "gun.py").unlink()
    _push(veda, peer)
    _write(peer, main="tuned on the peer", own="only on the peer")
    told = cv.read(peer)
    told = cv.read(peer) if (peer / "wingman" / "main.py").exists() else None
    after = {**told["files"], **told["waiting"]["files"]}
    assert set(told["waiting"]["files"]) == {f"wingman/{n}.py" for n in ("aim", "gun", "main")}
    assert cv.compare(veda, cv.read(veda), told)["ahead"]["files"] == [
        "wingman/main.py", "wingman/own.py"]
    _start(peer)
    assert cv.files(peer) == {p: blob for p, blob in after.items() if blob}


def test_code_that_the_peer_refused_does_not_wait(veda, peer):
    _send(veda, peer)
    _write(veda, aim="aim that does not import")
    _push(veda, peer)
    assert _waits(veda, peer) == (["aim"], [], [])
    assert _start(peer, starts=False).outcome == "rolled-back"
    assert _waits(veda, peer) == ([], [], ["aim"])


def test_this_machines_own_line_is_its_commit_and_what_is_not_committed(veda):
    _write(veda, aim="aim 2")
    (veda / "wingman" / "config.local.yaml").write_text("ignored: 1\n")
    told = cv.compare(veda, cv.read(veda), cv.read(veda))
    assert told["changed"] == ["wingman/aim.py"] and told["sent"] is None and told["differ"] == 0
    assert told["commit"] == _git(veda, "rev-parse", "HEAD")[:7]


def test_a_session_started_before_a_change_flies_older_code(veda, monkeypatch):
    tree = fleet.snapshot_tree(veda)               # what the machine card records at its start
    monkeypatch.setattr(cv, "_session_tree", lambda: tree)
    assert cv.read(veda)["unflown"] == []
    _write(veda, gun="gun 2", launcher_theme="the launcher's own: no session loads it")
    (veda / "scripts").mkdir()
    (veda / "scripts" / "launcher.py").write_text("nor this\n")
    assert cv.read(veda)["unflown"] == ["wingman/gun.py"]
    monkeypatch.setattr(cv, "_session_tree", lambda: "0" * 40)
    assert cv.read(veda)["unflown"] is None        # an unknown tree is no evidence


def test_asking_writes_nothing(veda):
    _write(veda, aim="aim 2", new="new")
    before = {p: p.stat().st_mtime_ns for p in veda.rglob("*") if p.is_file()}
    cv.compare(veda, cv.read(veda), cv.read(veda))
    assert {p: p.stat().st_mtime_ns for p in veda.rglob("*") if p.is_file()} == before


def test_a_peers_own_python_runs_it_whatever_tree_the_peer_has(peer):
    """session-ctl.py sends the file's text over ssh. This peer has no machine_state.py."""
    source = Path(cv.__file__).read_text()
    ran = subprocess.run([sys.executable, "-"], input=source, cwd=peer, capture_output=True,
                         text=True, timeout=30)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout)["version"] == cv.read(peer)


def test_a_snapshot_is_told_by_the_fleet_links_own_identity():
    assert fleet.COMMIT_IDENTITY["GIT_AUTHOR_EMAIL"] == cv.SNAPSHOT_BY
    assert fleet.DEPLOY_REF == cv.DEPLOY


def test_no_session_loads_the_launchers_own_files():
    """`unflown` leaves them out, so nothing else in wingman/ may import them."""
    own = {Path(p).stem for p in cv.LAUNCHER}
    assert all((REPO / p).is_file() for p in cv.LAUNCHER)
    for path in (REPO / "wingman").rglob("*.py"):
        if path.stem in own:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = {n.name.split(".")[-1] for n in node.names}
                names.add((getattr(node, "module", None) or "").split(".")[-1])
                assert not names & own, f"{path.name} imports {names & own}"
