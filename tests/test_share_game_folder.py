"""scripts/share-game-folder.py on made-up registries: no real login, and no peer."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("share", REPO / "scripts" / "share-game-folder.py")
share = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(share)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Wine prefixes are Linux's")

HEAD = 'WINE REGISTRY Version 2\n\n[Software\\\\Other] 1\n"a"="b"\n\n'
TAIL = '[Software\\\\Wine] 3\n"Version"="win10"\n'
C, A = "client-settings--default_", "air-combat-settings--default_"
TOKEN, ACCOUNT, DEVICE = C + "auth_token_h1", C + "selectedAccountId_h2", C + "generatedDeviceIdentifier_h3"
OURS = {TOKEN: "hex:46,41,4b,45,\\\n  54,4f,00", ACCOUNT: "hex:31,00", DEVICE: "hex:32,00",
        C + "skipAccountFlow-v1_h4": "dword:00000001", A + "hudPartyColor_h5": "hex:33,00",
        A + "liveBindings-X_h6": "hex:34,\\\n  35,00", "chat-text:x_h7": "hex:36,00"}
FRESH = {DEVICE: "hex:39,00", "unity.player_sessionid_h8": "hex:38,00"}
GUEST = {**FRESH, TOKEN: "hex:47,55,00", ACCOUNT: "hex:00"}


def _reg(home, folder, values, device_file=b"9"):
    prefix = home / share.PREFIXES / folder
    game = prefix / "drive_c/users/pilot/AppData/LocalLow/Starform/Metalstorm"
    game.mkdir(parents=True)
    (prefix / "drive_c/users/steamuser").symlink_to("pilot")       # as umu lays it out
    if device_file:
        (game / "starform-guest-identifier.txt").write_bytes(device_file)
    section = "" if values is None else "[Software\\\\Starform\\\\Metalstorm] 2\n#time=1\n" + "".join(
        f'"{k}"={v}\n' for k, v in values.items()) + "\n"
    (prefix / "user.reg").write_text(HEAD + section + TAIL)
    return prefix / "user.reg", game / "starform-guest-identifier.txt"


@pytest.fixture
def here(tmp_path):
    home = tmp_path / "here"
    for folder in ("Metalstorm", "Metalstorm-acct3"):
        _reg(home, folder, OURS)
    return home


def _on_peer(home, job):
    proc = subprocess.run([sys.executable, "-c", share.program(job)], cwd=REPO, timeout=60,
                          env={**os.environ, "HOME": str(home)}, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def _entries(reg):
    return share.sync.parse_section(reg.read_text())[0]


@pytest.mark.parametrize("theirs", [FRESH, GUEST])
def test_a_login_goes_whole_and_leaves_the_rest_alone(here, tmp_path, theirs):
    reg, device = _reg(tmp_path / "peer", "Metalstorm-acct3", theirs)
    before = reg.read_text()
    code, said = _on_peer(tmp_path / "peer", share.job("login", "acct3", False, here))
    assert code == 0 and "OK: 4 values into Metalstorm-acct3" in said
    now, ours = _entries(reg), share.sync.parse_section(
        (here / share.PREFIXES / "Metalstorm-acct3/user.reg").read_text())[0]
    login = {k for k in OURS if share.sync.base_name(k) in share.LOGIN}
    assert set(now) == login | set(theirs) and all(now[k] == ours[k] for k in login)
    assert device.read_bytes() == b"2"                 # the token names the device id
    assert reg.read_text().startswith(HEAD) and reg.read_text().endswith(TAIL)
    assert [b.read_text() for b in reg.parent.glob("user.reg.bak-*")] == [before]
    assert ("guest login" in said) == (theirs is GUEST)


def test_settings_carry_no_login(here, tmp_path):
    reg, device = _reg(tmp_path / "peer", "Metalstorm", FRESH)
    assert _on_peer(tmp_path / "peer", share.job("settings", None, False, here))[0] == 0
    assert set(_entries(reg)) == {A + "hudPartyColor_h5", A + "liveBindings-X_h6", *FRESH}
    assert device.read_bytes() == b"9"


def test_a_dry_run_sends_no_value_and_writes_nothing(here, tmp_path):
    job = share.job("login", "acct3", True, here)
    assert job["values"] is None and "46,41" not in share.program(job)
    reg, device = _reg(tmp_path / "peer", "Metalstorm-acct3", GUEST)
    before = reg.read_text()
    code, said = _on_peer(tmp_path / "peer", job)
    assert code == 0 and "would take 4 values, 1 of them new" in said
    assert reg.read_text() == before and device.read_bytes() == b"9"


@pytest.mark.parametrize("theirs, device_file, says", [
    ("unbuilt", None, "is not built there yet"),
    (None, b"9", "has never started"),
    (FRESH, None, "has not written its device id file"),
    ({**OURS, ACCOUNT: "hex:37,00"}, b"9", "already logged in to an account"),
])
def test_the_peer_refuses_and_writes_nothing(here, tmp_path, theirs, device_file, says):
    peer = tmp_path / "peer"
    if theirs != "unbuilt":
        reg, _ = _reg(peer, "Metalstorm-acct3", theirs, device_file)
        before = reg.read_text()
    code, said = _on_peer(peer, share.job("login", "acct3", False, here))
    assert code == 1 and says in said
    assert theirs == "unbuilt" or (reg.read_text() == before
                                   and not list(reg.parent.glob("user.reg.bak-*")))


def test_a_failure_on_the_peer_shows_no_value(here, tmp_path):
    reg, _ = _reg(tmp_path / "peer", "Metalstorm-acct3", FRESH)
    job = share.job("login", "acct3", False, here)
    job["values"][DEVICE] = 'x"46,41,4b'               # breaks the merge
    code, said = _on_peer(tmp_path / "peer", job)
    assert code == 1 and "REFUSED" in said and "46,41" not in said


def test_a_folder_with_only_a_guest_here_has_no_login_to_share(tmp_path):
    _reg(tmp_path, "Metalstorm-acct2", GUEST)
    with pytest.raises(ValueError, match="not logged in to an account on this machine"):
        share.job("login", "acct2", False, tmp_path)
    with pytest.raises(ValueError, match="not built on this machine"):
        share.job("login", "acct4", False, tmp_path)
