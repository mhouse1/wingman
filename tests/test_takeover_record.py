"""ADR 237 (Design 022 Phase 7): the operator's keys through every takeover."""

import ast
import csv
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from wingman import takeover_record
from wingman.config_schema import schema_default
from wingman.takeover_record import TakeoverRecorder, start_takeover_recorder

REPO = Path(__file__).resolve().parent.parent
NAMES = {36: "enter", 45: "k", 65: "space", 47: ";"}


class _Rig:
    """A display whose inputs and takeover state the test sets."""

    def __init__(self, tmp_path, held=()):
        self.manual = False
        self.down = set()
        self.held = set(held)
        self.now = 1000.0
        self.reads = 0
        self.recorder = TakeoverRecorder(
            tmp_path, lambda: self.manual, self._read, lambda c: NAMES.get(c, c),
            lambda: self.held, session="s1", clock=lambda: self.now)

    def _read(self):
        self.reads += 1
        return set(self.down)

    def step(self, dt=0.02):
        self.now += dt
        return self.recorder.sample()

    def rows(self, tmp_path):
        with open(tmp_path / "s1" / "input.csv", newline="", encoding="utf-8") as f:
            return [tuple(r) for r in csv.reader(f)]


def test_a_takeover_writes_each_key_down_and_up_between_its_marks(tmp_path):
    rig = _Rig(tmp_path)
    rig.down = {36}
    rig.step()                      # wingman flies: nothing read, nothing written
    assert rig.reads == 0
    assert not (tmp_path / "s1").exists()
    rig.manual = True
    assert rig.step()               # the takeover key is still down at the start
    rig.down = {45}
    rig.step()
    rig.down = set()
    rig.step()
    rig.manual = False
    assert not rig.step()
    rig.down = {45}
    rig.step()                      # back with wingman: not written
    rig.recorder.stop()
    assert rig.rows(tmp_path) == [
        ("time", "event", "key", "wingman"),
        ("1000.040", "takeover", "", ""),
        ("1000.040", "kdown", "enter", "0"),
        ("1000.060", "kdown", "k", "0"),
        ("1000.060", "kup", "enter", "0"),
        ("1000.080", "kup", "k", "0"),
        ("1000.100", "handback", "", ""),
    ]
    assert rig.recorder.takeovers == 1


def test_a_key_wingman_held_as_it_went_down_is_marked_on_both_edges(tmp_path):
    rig = _Rig(tmp_path, held={"space"})
    rig.manual = True
    rig.step()
    rig.down = {65, 47}
    rig.step()
    rig.held = set()                # the flare burst ends before the release is seen
    rig.down = set()
    rig.step()
    rig.recorder.stop()
    marks = {(r[1], r[2]): r[3] for r in rig.rows(tmp_path)[1:] if r[2]}
    assert marks == {("kdown", "space"): "1", ("kup", "space"): "1",
                     ("kdown", ";"): "0", ("kup", ";"): "0"}


def test_pointer_buttons_are_their_own_events(tmp_path):
    rig = _Rig(tmp_path)
    rig.manual = True
    rig.step()
    rig.down = {"button1"}
    rig.step()
    rig.down = set()
    rig.step()
    rig.recorder.stop()
    assert [r[1:3] for r in rig.rows(tmp_path)[2:4]] == [("bdown", "button1"),
                                                         ("bup", "button1")]


def test_stop_during_a_takeover_closes_it(tmp_path):
    rig = _Rig(tmp_path)
    rig.manual = True
    rig.step()
    rig.recorder.stop()
    assert rig.rows(tmp_path)[-1][1] == "handback"


def test_a_takeover_state_that_cannot_be_read_counts_as_none(tmp_path):
    def manual():
        raise NameError("analyzer")
    rec = TakeoverRecorder(tmp_path, manual, lambda: {36}, str, session="s1")
    assert rec.sample() is False
    assert rec.rows == 0


def test_the_thread_records_and_stops_promptly(tmp_path):
    rig = _Rig(tmp_path)
    rec = TakeoverRecorder(tmp_path, lambda: True, lambda: {45}, lambda c: NAMES[c],
                           session="s1", poll_s=0.005, idle_s=0.005)
    rec.start()
    deadline = time.monotonic() + 2.0
    while rec.rows < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    started = time.monotonic()
    rec.stop()
    assert time.monotonic() - started < 1.0
    assert [r[1:3] for r in rig.rows(tmp_path)[1:]] == [
        ("takeover", ""), ("kdown", "k"), ("handback", "")]


def test_the_session_folder_carries_the_account(monkeypatch):
    monkeypatch.setenv("WINGMAN_ACCOUNT", "acct2")
    assert takeover_record._session_name(0.0).endswith("_acct2")
    monkeypatch.delenv("WINGMAN_ACCOUNT")
    assert "_acct" not in takeover_record._session_name(0.0)


def test_keys_get_wingmans_own_names():
    from Xlib import XK
    name = takeover_record._wingman_key_name
    assert name(XK.string_to_keysym("Return"), 36) == "enter"
    assert name(XK.string_to_keysym("semicolon"), 47) == ";"
    assert name(XK.string_to_keysym("k"), 45) == "k"
    assert name(XK.string_to_keysym("space"), 65) == "space"
    assert name(0x10FFFF, 250) == "keycode250"


def test_the_x_binding_reads_keys_and_buttons(monkeypatch):
    from Xlib import X

    class _Display:
        def query_keymap(self):
            keymap = [0] * 32
            for kc in (36, 45):
                keymap[kc >> 3] |= 1 << (kc & 7)
            return keymap

        def screen(self):
            mask = X.Button1Mask | X.Button3Mask
            return SimpleNamespace(root=SimpleNamespace(
                query_pointer=lambda: SimpleNamespace(mask=mask)))

    inputs = takeover_record._XInputs(":99")
    monkeypatch.setattr(inputs, "_display", lambda: _Display())
    assert inputs.down() == {36, 45, "button1", "button3"}


def test_a_failed_read_drops_the_connection(monkeypatch):
    closed = []

    class _Display:
        def query_keymap(self):
            raise ConnectionError("display :3 gone")

        def close(self):
            closed.append(True)

    inputs = takeover_record._XInputs(":99")
    inputs._d = _Display()
    with pytest.raises(ConnectionError):
        inputs.down()
    assert closed == [True] and inputs._d is None


def test_off_by_default_and_on_in_the_shipped_config():
    assert schema_default("demonstration.enabled") is False
    assert start_takeover_recorder({}, ":99", lambda: False) is None
    cfg = yaml.safe_load((REPO / "wingman" / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["demonstration"]["enabled"] is True
    assert cfg["demonstration"]["dir"] == "test_screenshots/demonstrations"


def test_start_builds_the_recorder_from_its_config(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(TakeoverRecorder, "start", lambda self: started.append(self))
    rec = start_takeover_recorder(
        {"demonstration": {"enabled": True, "dir": str(tmp_path), "poll_s": 0.05}},
        ":99", lambda: False, wingman_holds=lambda: ())
    assert started == [rec]
    assert rec._out_root == tmp_path and rec._poll_s == 0.05


def test_main_starts_it_on_the_nested_display_and_stops_it_in_cleanup():
    src = (REPO / "wingman" / "main.py").read_text(encoding="utf-8")
    calls = [n for n in ast.walk(ast.parse(src))
             if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "start_takeover_recorder"]
    assert len(calls) == 1
    assert ast.unparse(calls[0].args[1]) == "nested_display"
    assert "GAME_BATTLE_MANUAL" in ast.unparse(calls[0].args[2])
    assert src.count("takeover_recorder.stop()") == 1


def test_the_capture_budget_never_prunes_the_recordings():
    # Every prune names its folder; none names the demonstrations folder.
    for path in (REPO / "wingman").glob("*.py"):
        assert "demonstrations" not in path.read_text(encoding="utf-8") \
            or path.name in ("takeover_record.py", "config_schema.py"), path.name
