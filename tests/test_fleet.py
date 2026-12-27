"""Design 023 Phases 1a and 1b: the outbox, the pull, the snapshot and the apply.

No network: the pull and push are checked as the commands they build, and the deploy runs over
throwaway git repositories on local paths.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from wingman import fleet

REPO = Path(__file__).resolve().parent.parent


def _cfg(**over) -> fleet.FleetConfig:
    base = dict(enabled=True, name="impulse", outbox=Path("/nonexistent/outbox"), outbox_days=14.0,
                pull_hosts=(), pull_key=Path("/nonexistent/key"), bwlimit_kbps=2000,
                interval_min=15.0)
    base.update(over)
    return fleet.FleetConfig(**base)


PEER = fleet.PullHost(name="impulse", address="peer-alias", checkout="src/wingman")


# -- configuration ----------------------------------------------------------------------------

def test_the_role_follows_the_switch_and_the_pull_hosts():
    assert _cfg(enabled=False).role == "off"
    assert _cfg().role == "peer"
    assert _cfg(pull_hosts=(PEER,)).role == "collector"


def test_only_a_peer_skips_the_learning_steps():
    """trial-shares and airspace-build run everywhere but on a fleet peer (Design 023, 1b)."""
    assert _cfg(enabled=False).learns
    assert _cfg(pull_hosts=(PEER,)).learns
    assert not _cfg().learns


@pytest.mark.parametrize("address", ["-oProxyCommand=touch x", "a b", "host;rm", "", "h:22",
                                     "$(id)"])
def test_an_address_that_ssh_would_read_as_an_option_or_split_is_refused(address):
    with pytest.raises(fleet.FleetConfigError):
        fleet._check_address("impulse", address)


@pytest.mark.parametrize("checkout", ["/abs/path", "~/x", "../up", "a b", "-x"])
def test_a_peer_checkout_must_be_relative_to_its_home(checkout):
    with pytest.raises(fleet.FleetConfigError):
        fleet._check_checkout("impulse", checkout)


@pytest.mark.parametrize("name", ["Impulse", "a/b", "", "x" * 33, "-x", "a b", "incoming"])
def test_a_host_name_is_a_safe_folder_and_key_value(name):
    with pytest.raises(fleet.FleetConfigError):
        fleet.check_host_name(name)


def test_the_peer_checkout_defaults_to_this_one_relative_to_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    repo = tmp_path / "dev" / "wingman"
    repo.mkdir(parents=True)
    host = fleet.PullHost(name="impulse", address="peer-alias", checkout=None)
    assert host.checkout_on_peer(repo) == "dev/wingman"
    assert PEER.checkout_on_peer(repo) == "src/wingman"


# -- the pull ---------------------------------------------------------------------------------

def test_the_pull_uses_the_fleet_key_alone_without_prompts_or_delete():
    cmd = fleet.pull_command(PEER, Path("/repo/fleet/impulse"), Path("/keys/wingman_fleet"), 2000)
    assert cmd[0] == "rsync"
    assert "--bwlimit=2000" in cmd
    assert not any(a.startswith("--delete") or a.startswith("--remove") for a in cmd)
    ssh = cmd[cmd.index("-e") + 1]
    for part in ("-i /keys/wingman_fleet", "IdentitiesOnly=yes", "BatchMode=yes",
                 "ConnectTimeout=5"):
        assert part in ssh
    assert cmd[-2] == "peer-alias:./"          # rrsync roots ./ at the outbox
    assert cmd[-1] == "/repo/fleet/impulse/"


def test_a_pulled_file_is_never_seen_half_copied():
    cmd = fleet.pull_command(PEER, Path("/d"), Path("/k"), 1)
    assert "--delay-updates" in cmd and f"--partial-dir={fleet.RSYNC_PARTIAL_DIR}" in cmd
    assert "--partial" not in cmd


def test_the_pull_counts_files_not_folders():
    assert fleet.pulled_files("performance/\nperformance/run_1.json\nlogs/\nlogs/w.log\n") == [
        "performance/run_1.json", "logs/w.log"]


class _Proc:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_a_pull_records_its_result_and_the_last_good_pull(tmp_path):
    cfg = _cfg(pull_hosts=(PEER,))
    good = fleet.pull(PEER, tmp_path, cfg, runner=lambda *a, **k: _Proc(0, "performance/r.json\n"),
                      now=lambda: 100.0)
    assert good.ok and good.files == ("performance/r.json",)
    bad = fleet.pull(PEER, tmp_path, cfg,
                     runner=lambda *a, **k: _Proc(255, "", "ssh: connect timed out"),
                     now=lambda: 200.0)
    assert not bad.ok and "255" in bad.message
    lost = fleet.pull(PEER, tmp_path, cfg, runner=lambda *a, **k: _Proc(
        255, "", "ssh: Could not resolve hostname peer-alias: Name or service not known\n"
                 "rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]\n"
                 "rsync error: unexplained error (code 255) at io.c(232) [Receiver=3.4.1]\n"),
        now=lambda: 200.0)
    assert lost.message == ("rsync exit 255: ssh: Could not resolve hostname peer-alias: "
                            "Name or service not known")
    st = fleet.read_pull_status(tmp_path, "impulse")
    assert st["at"] == 200.0 and st["ok"] is False and st["last_ok"] == 100.0
    assert (tmp_path / "fleet" / "impulse").is_dir()


def test_the_authorized_keys_line_roots_read_only_rsync_at_the_outbox():
    line = fleet.authorized_keys_line("ssh-ed25519 AAAAC3Nza operator@machine\n",
                                      ".local/share/wingman/outbox")
    assert line == ('restrict,command="rrsync -ro .local/share/wingman/outbox" '
                    "ssh-ed25519 AAAAC3Nza wingman-fleet-pull")
    assert "operator@machine" not in line      # the key's own comment names a machine


def test_the_outbox_is_named_relative_to_home_so_the_line_names_no_home_path(tmp_path,
                                                                              monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cfg = _cfg(outbox=tmp_path / ".local" / "share" / "wingman" / "outbox")
    assert fleet.outbox_on_peer(cfg) == ".local/share/wingman/outbox"


# -- the outbox -------------------------------------------------------------------------------

def _checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "checkout"
    cur = repo / "docs" / "performance" / "current"
    cur.mkdir(parents=True)
    (repo / "logs").mkdir()
    for name in ("run_20261221_224912_acct4.json", "run_20261221_224912_acct4_stats.json",
                 "run_20261220_101010.json", "runtime-performance-preview.csv"):
        (cur / name).write_text("{}")
    (repo / "logs" / "wingman_20261221_230000.log").write_text("old session\n")
    (repo / "logs" / "notes.txt").write_text("not a log\n")
    (repo / "wingman.log").write_text("the session that just ended\n")
    (repo / "wingman").mkdir()
    (repo / "wingman" / "config.local.yaml").write_text("secret: 1\n")
    return repo


def test_the_session_end_step_copies_the_session_files_and_its_log_under_its_rotated_name(
        tmp_path):
    repo, outbox = _checkout(tmp_path), tmp_path / "outbox"
    old = time.time() - 3600
    done = fleet.fill_outbox(repo, outbox, now=old, current_log=True)
    rotated = fleet.rotated_log_name(repo / "wingman.log")
    assert sorted(done) == sorted([
        "performance/run_20261221_224912_acct4.json",
        "performance/run_20261221_224912_acct4_stats.json",
        "performance/run_20261220_101010.json",
        "logs/wingman_20261221_230000.log",
        f"logs/{rotated}"])
    files = sorted(p.relative_to(outbox).as_posix() for p in outbox.rglob("*") if p.is_file())
    assert files == sorted(done)               # nothing else: no config, no preview, no notes
    assert (outbox / "logs" / rotated).read_text() == "the session that just ended\n"
    # The copy keeps the source's modification time.
    src = repo / "docs/performance/current/run_20261221_224912_acct4.json"
    assert (outbox / "performance" / src.name).stat().st_mtime == pytest.approx(
        src.stat().st_mtime, abs=1e-3)


def test_the_rotated_name_matches_mains_rotation(tmp_path):
    """The outbox's name for a finished log is the one `_rotate_previous_log` gives it."""
    main_src = (REPO / "wingman" / "main.py").read_text()
    assert 'strftime("%Y%m%d_%H%M%S")' in main_src
    assert 'f"{log_path.stem}_{stamp}{log_path.suffix}"' in main_src
    log = tmp_path / "wingman.log"
    log.write_text("x")
    os.utime(log, (0, time.mktime((2026, 12, 21, 22, 49, 12, 0, 0, -1))))
    assert fleet.rotated_log_name(log) == "wingman_20261221_224912.log"
    assert fleet.ROTATED_LOG.match(fleet.rotated_log_name(log))


def test_a_file_is_copied_once_and_the_ledger_sits_outside_the_outbox(tmp_path):
    repo, outbox = _checkout(tmp_path), tmp_path / "outbox"
    fleet.fill_outbox(repo, outbox, now=time.time() - 3600)
    assert fleet.fill_outbox(repo, outbox) == []
    assert fleet.ledger_path(outbox).parent == outbox.parent
    assert not any(p.name.endswith(fleet.LEDGER_SUFFIX) for p in outbox.rglob("*"))


def test_switching_the_fleet_on_does_not_copy_history_until_the_backfill(tmp_path):
    repo, outbox = _checkout(tmp_path), tmp_path / "outbox"
    assert fleet.fill_outbox(repo, outbox, now=time.time() + 60) == []   # all written before
    done = fleet.fill_outbox(repo, outbox, backfill=True)
    assert sorted(done) == ["logs/wingman_20261221_230000.log",
                            "performance/run_20261220_101010.json",
                            "performance/run_20261221_224912_acct4.json",
                            "performance/run_20261221_224912_acct4_stats.json"]


def test_the_backfill_never_copies_the_live_log(tmp_path):
    repo, outbox = _checkout(tmp_path), tmp_path / "outbox"
    done = fleet.fill_outbox(repo, outbox, backfill=True)
    assert f"logs/{fleet.rotated_log_name(repo / 'wingman.log')}" not in done


def test_a_backfilled_file_stays_its_full_days_whatever_its_age(tmp_path):
    repo, outbox = _checkout(tmp_path), tmp_path / "outbox"
    src = repo / "docs/performance/current/run_20261220_101010.json"
    os.utime(src, (0, time.time() - 120 * 86400))        # written in August
    fleet.fill_outbox(repo, outbox, backfill=True)
    assert fleet.prune_outbox(outbox, 14, now=time.time() + 13 * 86400) == []
    gone = fleet.prune_outbox(outbox, 14, now=time.time() + 15 * 86400)
    assert "performance/run_20261220_101010.json" in gone
    assert not any(p.is_file() for p in outbox.rglob("*"))


def test_a_pruned_file_is_not_copied_again(tmp_path):
    repo, outbox = _checkout(tmp_path), tmp_path / "outbox"
    fleet.fill_outbox(repo, outbox, backfill=True)
    fleet.prune_outbox(outbox, 14, now=time.time() + 15 * 86400)
    assert fleet.fill_outbox(repo, outbox, backfill=True) == []


# -- the snapshot and the apply (Phase 1b) ----------------------------------------------------

GIT_ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ID}).stdout.strip()


@pytest.fixture
def veda(tmp_path) -> Path:
    repo = tmp_path / "veda"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".venv/\nwingman/config.local.yaml\ntest_screenshots/\n"
                                     "fleet/\n")
    (repo / "wingman").mkdir()
    (repo / "wingman" / "main.py").write_text("VERSION = 1\n")
    (repo / "keep.txt").write_text("kept\n")
    (repo / "gone.txt").write_text("deleted on veda\n")
    (repo / "uv.lock").write_text("lock 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _dirty(repo: Path) -> None:
    (repo / "wingman" / "main.py").write_text("VERSION = 2\n")      # tracked, changed
    (repo / "wingman" / "new_module.py").write_text("NEW = 1\n")    # untracked, not ignored
    (repo / "gone.txt").unlink()                                    # tracked, deleted
    (repo / ".venv").mkdir()
    (repo / ".venv" / "big").write_text("x")                        # ignored
    (repo / "wingman" / "config.local.yaml").write_text("secret: 1\n")
    (repo / "test_screenshots").mkdir()
    (repo / "test_screenshots" / "shot.png").write_text("png")


def test_the_snapshot_holds_the_working_tree_and_no_ignored_file(veda):
    _dirty(veda)
    tree = fleet.snapshot_tree(veda)
    names = set(_git(veda, "ls-tree", "-r", "--name-only", tree).splitlines())
    assert names == {".gitignore", "keep.txt", "uv.lock", "wingman/main.py",
                     "wingman/new_module.py"}
    assert _git(veda, "show", f"{tree}:wingman/main.py") == "VERSION = 2"


def test_the_snapshot_sees_a_second_edit_in_the_same_second(veda):
    """2026-12-27: a file saved again within the second of the index's last write, at the same size,
    went to the peers as it was before. git reads such a file again only while the index is no newer
    than the file, and the copy of the index was."""
    main, index = veda / "wingman" / "main.py", veda / ".git" / "index"
    second = int(time.time()) - 60                          # past, so the clock here plays no part
    _git(veda, "config", "core.trustctime", "false")        # only the times set below count
    os.utime(main, (second, second))
    _git(veda, "add", "-A")
    main.write_text("VERSION = 2\n")
    for path in (main, index):
        os.utime(path, (second, second))
    assert _git(veda, "show", f"{fleet.snapshot_tree(veda)}:wingman/main.py") == "VERSION = 2"


def test_the_snapshot_leaves_the_index_and_branch_alone_and_repeats(veda):
    _dirty(veda)
    head, index_before = _git(veda, "rev-parse", "HEAD"), _git(veda, "ls-files", "-s")
    status_before = _git(veda, "status", "--porcelain")
    commit, tree = fleet.snapshot(veda)
    assert fleet.snapshot_tree(veda) == tree
    assert fleet.snapshot(veda) == (commit, tree)           # same tree on same HEAD: same commit
    assert _git(veda, "rev-parse", "HEAD") == head
    assert _git(veda, "ls-files", "-s") == index_before
    assert _git(veda, "status", "--porcelain") == status_before
    assert _git(veda, "rev-parse", f"{commit}^1") == head
    assert _git(veda, "log", "-1", "--format=%ae", commit) == "fleet@localhost"


@pytest.fixture
def peer(tmp_path, veda) -> Path:
    repo = tmp_path / "peer"
    _git(tmp_path, "clone", "-q", str(veda), str(repo))
    (repo / "wingman" / "config.local.yaml").write_text("peer: 1\n")
    return repo


def _push(veda: Path, peer: Path) -> str:
    commit, tree = fleet.snapshot(veda)
    _git(veda, "push", "-q", "--force", str(peer), f"{commit}:{fleet.DEPLOY_REF}")
    return tree


class _Runner:
    """Stands in for the slow commands apply runs: the import check and uv sync."""

    def __init__(self, imports=True):
        self.imports, self.calls = imports, []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if cmd[:2] == ["uv", "sync"]:
            return _Proc(0)
        if cmd[1:3] == ["-c", fleet.START_CHECK]:
            return _Proc(0 if self.imports else 1, "", "ImportError: boom")
        raise AssertionError(f"unexpected command {cmd}")


def test_the_start_check_runs_the_live_config_load(tmp_path):
    """The apply step's check calls main's real load_config the way a live start does, and with
    the real interpreter a config error fails it with the error's last line."""
    import inspect

    from wingman import main
    params = inspect.signature(main.load_config).parameters
    assert "local_overlay" in params and "wingman.main" in fleet.START_CHECK
    pkg = tmp_path / "wingman"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "main.py").write_text(
        "def load_config(path, *, local_overlay=False):\n"
        "    raise ValueError('fleet: unknown key')\n")
    ok, why = fleet.import_check(tmp_path, sys.executable)
    assert not ok and why == "ValueError: fleet: unknown key"
    (pkg / "main.py").write_text("def load_config(path, *, local_overlay=False):\n    return {}\n")
    assert fleet.import_check(tmp_path, sys.executable) == (True, "")


def test_applying_a_pushed_tree_adds_new_files_and_removes_deleted_ones(veda, peer):
    _dirty(veda)
    tree = _push(veda, peer)
    runner = _Runner()
    result = fleet.apply(peer, python="python", runner=runner, log=lambda m: None)
    assert result.outcome == "applied" and result.tree == tree
    assert (peer / "wingman" / "new_module.py").read_text() == "NEW = 1\n"
    assert not (peer / "gone.txt").exists()
    assert (peer / "wingman" / "main.py").read_text() == "VERSION = 2\n"
    assert (peer / "wingman" / "config.local.yaml").read_text() == "peer: 1\n"   # ignored: kept
    assert fleet.snapshot_tree(peer) == tree
    assert not any(c[:2] == ["uv", "sync"] for c in runner.calls)    # uv.lock did not change


def test_the_apply_changes_nothing_when_the_tree_is_already_there(veda, peer):
    _push(veda, peer)
    runner = _Runner()
    assert fleet.apply(peer, python="python", runner=runner).outcome == "current"
    assert runner.calls == []


def test_nothing_pushed_means_nothing_applied(peer):
    assert fleet.apply(peer, python="python", runner=_Runner()).outcome == "none"


def test_a_changed_lock_file_runs_uv_sync(veda, peer):
    (veda / "uv.lock").write_text("lock 2\n")
    _push(veda, peer)
    runner = _Runner()
    assert fleet.apply(peer, python="python", runner=runner).outcome == "applied"
    assert ["uv", "sync", "--all-groups"] in runner.calls


def test_a_tree_that_does_not_import_is_rolled_back_and_not_retried(veda, peer):
    (peer / "local_note.txt").write_text("the peer's own edit\n")
    (peer / "keep.txt").write_text("changed on the peer\n")
    _dirty(veda)
    tree = _push(veda, peer)
    logs = []
    result = fleet.apply(peer, python="python", runner=_Runner(imports=False), log=logs.append)
    assert result.outcome == "rolled-back"
    assert "keep.txt" in result.overwritten and "local_note.txt" in result.overwritten
    assert any("overwriting" in m for m in logs) and any("going back" in m for m in logs)
    # Back to the tree it had, its own edits included.
    assert (peer / "keep.txt").read_text() == "changed on the peer\n"
    assert (peer / "gone.txt").exists() and not (peer / "wingman" / "new_module.py").exists()
    again = _Runner()
    assert fleet.apply(peer, python="python", runner=again).outcome == "rejected-before"
    assert again.calls == []
    assert result.tree != tree


def test_the_pushed_data_goes_to_incoming_and_skips_a_transfer_under_way(tmp_path):
    repo = tmp_path / "veda"
    (repo / "test_screenshots" / "terrain").mkdir(parents=True)
    push = fleet.data_push_commands(PEER, repo, 2000)
    assert len(push) == 1                      # no trials folder here
    assert push[0][-1] == f"peer-alias:src/wingman/{fleet.INCOMING}/test_screenshots/terrain/"
    assert "--delay-updates" in push[0]
    assert not any(a.startswith("--delete") for a in push[0])
    peer = tmp_path / "peer"
    (peer / fleet.INCOMING / "test_screenshots" / "trials").mkdir(parents=True)
    (apply_cmd,) = fleet.data_apply_commands(peer)
    assert f"--exclude={fleet.RSYNC_PARTIAL_DIR}/" in apply_cmd
    assert f"--exclude={fleet.RSYNC_HOLDING_DIR}/" in apply_cmd
    assert apply_cmd[-1] == f"{peer / 'test_screenshots' / 'trials'}/"


def test_pushed_data_lands_at_the_same_path_on_the_peer_with_the_real_rsync(tmp_path):
    """The push, then the apply, with the real rsync and a local folder in place of the ssh hop:
    a file leaves VEDA's test_screenshots/terrain/ and reaches the peer's, not a folder nested
    one level deeper."""
    repo = tmp_path / "veda"
    (repo / "test_screenshots" / "terrain" / "map").mkdir(parents=True)
    (repo / "test_screenshots" / "terrain" / "map" / "height.npz").write_text("h")
    (repo / "test_screenshots" / "trials").mkdir()
    (repo / "test_screenshots" / "trials" / "shares.json").write_text("{}")
    special = repo / "test_screenshots" / "special_weapon"
    (special / "glyphs").mkdir(parents=True)
    (special / "glyphs" / "refuel.png").write_text("g")
    (special / "live").mkdir()
    (special / "live" / "capture.png").write_text("this host's own")
    (repo / "test_screenshots" / "INCOMING.png").write_text("i")
    (repo / "test_screenshots" / "INVITED.png").write_text("not data a session reads")
    peer = tmp_path / "peer"
    host = fleet.PullHost(name="impulse", address="peer-alias", checkout=str(peer))
    for cmd in fleet.data_push_commands(host, repo, 2000):
        e = cmd.index("-e")
        local = cmd[:e] + cmd[e + 2:-1] + [cmd[-1].split(":", 1)[1]]
        assert subprocess.run(local, capture_output=True).returncode == 0
    copied, ok = fleet.apply_data(peer)
    assert ok and copied == 4
    shots = peer / "test_screenshots"
    assert (shots / "special_weapon" / "glyphs" / "refuel.png").read_text() == "g"
    assert (shots / "INCOMING.png").read_text() == "i"
    assert not (shots / "special_weapon" / "live").exists()
    assert not (shots / "INVITED.png").exists()
    assert fleet.apply_data(peer) == (0, True)          # nothing changed, nothing copied
    assert (peer / "test_screenshots" / "terrain" / "map" / "height.npz").read_text() == "h"
    assert (peer / "test_screenshots" / "trials" / "shares.json").read_text() == "{}"
    assert not (peer / "test_screenshots" / "terrain" / "terrain").exists()


def _files_named_in(value):
    """Every test_screenshots/ file in a config, however deep. A folder has no suffix."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return {name for item in value for name in _files_named_in(item)}
    named = isinstance(value, str) and value.startswith("test_screenshots/") and Path(value).suffix
    return {value} if named else set()


def test_every_file_the_config_names_is_sent_to_the_peers():
    """2026-12-26: both peers had flown without the special weapon's symbols, so they never used
    one that is known by its symbol, and without the INCOMING picture."""
    named = _files_named_in(yaml.safe_load((REPO / "wingman" / "config.yaml").read_text()))
    assert "test_screenshots/INCOMING.png" in named
    assert "test_screenshots/special_weapon/glyphs/refuel.png" in named
    sent = [n for n in named if any(n == d or (d.endswith("/") and n.startswith(d))
                                    for d in fleet.DEPLOY_DATA)]
    assert sorted(named - set(sent)) == []


def test_the_data_copy_into_place_works_with_the_real_rsync(tmp_path):
    peer = tmp_path / "peer"
    inc = peer / fleet.INCOMING / "test_screenshots" / "terrain"
    (inc / "map").mkdir(parents=True)
    (inc / "map" / "height.npz").write_text("h")
    (inc / fleet.RSYNC_PARTIAL_DIR).mkdir()
    (inc / fleet.RSYNC_PARTIAL_DIR / "half.npz").write_text("half")
    copied, ok = fleet.apply_data(peer)
    assert ok and copied == 1
    assert (peer / "test_screenshots" / "terrain" / "map" / "height.npz").read_text() == "h"
    assert not (peer / "test_screenshots" / "terrain" / fleet.RSYNC_PARTIAL_DIR).exists()


# -- the command line, with the fleet off ------------------------------------------------------

def _script():
    spec = importlib.util.spec_from_file_location("fleet_cli", REPO / "scripts" / "fleet.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_peer_applies_a_pushed_tree_whose_keys_its_overlay_already_uses(tmp_path):
    """2026-12-23: Impulse's overlay carried `teams` before the tree that declares it was
    applied. The tree on disk refused the overlay, so session-start never applied that tree.
    The steps that apply a tree hold only the fleet section to the tree on disk; the pushed
    tree's START_CHECK loads the rest with its own schema."""
    cli = _script()
    config = tmp_path / "config.yaml"
    config.write_text((REPO / "wingman" / "config.yaml").read_text(encoding="utf-8"),
                      encoding="utf-8")
    local = tmp_path / "config.local.yaml"
    local.write_text("fleet: {enabled: true, name: impulse}\nkey_of_a_newer_tree: {on: true}\n",
                     encoding="utf-8")
    with pytest.raises(cli.ConfigError):
        cli.load(config)                                # a live start still refuses it
    assert cli.load(config, fleet_only=True).role == "peer"
    local.write_text("fleet: {enabled: 3, name: impulse}\nkey_of_a_newer_tree: {on: true}\n",
                     encoding="utf-8")
    with pytest.raises(cli.ConfigError, match="key_of_a_newer_tree"):
        cli.load(config, fleet_only=True)               # a broken fleet section is refused


@pytest.mark.parametrize("command, fleet_only", [
    ("session-start", True), ("apply", True), ("session-end", False), ("status", False)])
def test_only_the_steps_that_apply_a_tree_check_the_fleet_section_alone(monkeypatch, command,
                                                                         fleet_only):
    cli = _script()
    seen = []

    def load(*_a, **kw):
        seen.append(kw.get("fleet_only", False))
        raise cli.ConfigError("stop here")
    monkeypatch.setattr(cli, "load", load)
    cli.main([command] + (["--status", "0"] if command == "session-end" else []))
    assert seen == [fleet_only]


def test_with_the_fleet_off_the_make_r_steps_start_no_process(monkeypatch):
    """Design 023 Validation: with fleet.enabled off, no ssh, rsync or git push starts."""
    cli = _script()

    def forbidden(*a, **k):
        raise AssertionError(f"started {a}")
    monkeypatch.setattr(cli.subprocess, "run", forbidden)
    monkeypatch.setattr(cli.subprocess, "Popen", forbidden)
    monkeypatch.setattr(fleet.subprocess, "run", forbidden)
    off = _cfg(enabled=False)
    assert cli.cmd_session_start(off) == 0
    assert cli.cmd_session_end(off, 0) == 0
    assert cli.cmd_session_end(off, 75) == 0
    assert cli.cmd_learns(off) == 0


def test_the_collector_pulls_only_when_the_loop_ends(monkeypatch):
    cli = _script()
    pulls = []
    monkeypatch.setattr(cli, "cmd_pull", lambda cfg, **k: pulls.append(k) or 0)
    collector = _cfg(pull_hosts=(PEER,))
    cli.cmd_session_end(collector, 75)
    assert pulls == []
    cli.cmd_session_end(collector, 0)
    assert pulls == [{"ingest": False, "timeout_s": cli.QUICK_PULL_S}]


def test_a_failed_data_push_names_its_folder_and_the_cause(monkeypatch, tmp_path, capsys):
    """2026-12-23: the first deploy said only "data failed". It now names the folder and the
    first line rsync printed, the one that says why."""
    cli = _script()
    monkeypatch.setattr(cli, "FLEET_DIR", tmp_path)
    monkeypatch.setattr(cli, "DEPLOY_LOCK", tmp_path / ".deploy.lock")
    monkeypatch.setattr(cli.fleet, "snapshot", lambda repo: ("c" * 40, "t" * 40))
    monkeypatch.setattr(cli.fleet, "data_push_commands", lambda h, repo, bw: [
        ["rsync", "/veda/test_screenshots/terrain/", "peer-alias:x/terrain/"],
        ["rsync", "/veda/test_screenshots/trials/", "peer-alias:x/trials/"]])

    def run(cmd, **kwargs):
        if cmd[0] == "rsync" and "trials" in cmd[1]:
            return _Proc(255, "", "ssh: Could not resolve hostname peer-alias: Name or service "
                                  "not known\nrsync error: unexplained error (code 255)\n")
        return _Proc(0)
    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli.cmd_deploy(_cfg(pull_hosts=(PEER,))) == 1
    out = capsys.readouterr().out
    assert ("data failed: trials (rsync exit 255: ssh: Could not resolve hostname peer-alias: "
            "Name or service not known)") in out
    assert "terrain (" not in out


def test_the_timer_unit_runs_the_make_target_from_this_checkout(tmp_path):
    service, timer = _script().timer_units(tmp_path, 15.0, "/opt/uv/bin")
    assert f"WorkingDirectory={tmp_path}" in service
    assert "ExecStart=/usr/bin/make --no-print-directory fleet-pull" in service
    assert "OnUnitActiveSec=15min" in timer


# -- the machine card -------------------------------------------------------------------------

def test_the_log_line_names_the_host_and_the_cards_hash_only():
    from wingman import machine_card as mc
    card = {"hostname": "impulse", "fleet_name": None, "cpu_model": "Some CPU", "mem_gb": 16.0,
            "tree": "abc", "cpu_temp_c": 50.0}
    card["card_hash"] = mc.card_hash(card)
    line = mc.log_line(card)
    assert line == f"FLEET: host=impulse card={card['card_hash']}"
    assert "Some CPU" not in line and "16" not in line.split("card=")[0]


def test_the_cards_hash_ignores_the_in_session_readings():
    from wingman import machine_card as mc
    a = {"hostname": "h", "tree": "t", "cpu_temp_c": 40.0, "cpu_mhz": 2000}
    b = dict(a, cpu_temp_c=90.0, cpu_mhz=800)
    assert mc.card_hash(a) == mc.card_hash(b)
    assert mc.card_hash(a) != mc.card_hash(dict(a, tree="u"))


def test_the_config_hash_leaves_out_the_per_machine_keys():
    from wingman import machine_card as mc
    base = {"loop_interval_sec": 1.5, "crops": {"a": 1}}
    machine = dict(base, fleet={"enabled": True}, nested={"size": "1x1"}, hud={"x": 1},
                   score_dashboard={"enabled": True}, squadron_ranking={}, accept_invite={},
                   ocr_pool={"torch_threads": 3})
    assert mc.config_hash(base) == mc.config_hash(machine)
    assert mc.config_hash(base) != mc.config_hash(dict(base, loop_interval_sec=1.0))


def test_the_card_records_the_ocr_pool_sized_for_this_machine(monkeypatch, tmp_path):
    """ADR 253: the pool's sizing is left out of the config hash, so the card says
    what it came to."""
    from wingman import machine_card as mc
    from wingman import ocr_pool
    monkeypatch.setattr(ocr_pool, "usable_cpus", lambda: 24)
    for name in ("gpu", "proton", "git_head", "tree_hash", "trial_shares_hash"):
        monkeypatch.setattr(mc, name, lambda *a, **k: None)
    card = mc.collect({"ocr_pool": {"workers": 6}}, tmp_path)
    assert (card["ocr_workers"], card["torch_threads"]) == (6, 2)
    assert card["threads"] == os.cpu_count()


def _supply(root: Path, name: str, **files) -> None:
    d = root / "class" / "power_supply" / name
    d.mkdir(parents=True)
    for k, v in files.items():
        (d / k).write_text(v + "\n")


def test_a_mouse_battery_is_not_the_machines(tmp_path):
    from wingman import machine_card as mc
    _supply(tmp_path, "hid-mouse-battery", type="Battery", scope="Device")
    assert mc.power_source(tmp_path) == "ac"


def test_a_laptop_off_the_wall_is_on_battery(tmp_path):
    from wingman import machine_card as mc
    _supply(tmp_path, "BAT0", type="Battery")
    _supply(tmp_path, "AC", type="Mains", online="0")
    assert mc.power_source(tmp_path) == "battery"
    (tmp_path / "class" / "power_supply" / "AC" / "online").write_text("1\n")
    assert mc.power_source(tmp_path) == "ac"


def test_the_package_temperature_comes_from_coretemp(tmp_path):
    from wingman import machine_card as mc
    hw = tmp_path / "class" / "hwmon" / "hwmon3"
    hw.mkdir(parents=True)
    (hw / "name").write_text("coretemp\n")
    (hw / "temp2_label").write_text("Core 0\n")
    (hw / "temp2_input").write_text("99000\n")
    (hw / "temp1_label").write_text("Package id 0\n")
    (hw / "temp1_input").write_text("61500\n")
    assert mc.cpu_temp_c(tmp_path) == 61.5


def test_no_fleet_file_holds_an_address_or_a_home_path():
    """The repository is public (Design 023): the fleet code and its tests name no machine."""
    for rel in ("wingman/fleet.py", "wingman/machine_card.py", "scripts/fleet.py",
                "tests/test_fleet.py"):
        text = (REPO / rel).read_text()
        for token in ("/" + "home/", ".local" + ":", "192" + ".168.", "10" + ".0."):
            assert token not in text, (rel, token)
