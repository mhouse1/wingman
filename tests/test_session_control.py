"""The private launcher control socket and startup finish note (Design 024)."""

import json
import os
import socket
import stat
import threading
from pathlib import Path
from types import SimpleNamespace

from wingman import session_control as sc
from wingman.session_end import EXIT_REQUESTED, STOP_NOW


def _service(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    called = []
    service = sc.SessionControl(
        {"state": "GAME_BATTLE", "round": 3},
        finish=lambda: called.append("finish"),
        carry_on=lambda: called.append("carry-on"),
        stop_now=lambda: called.append("stop-now"),
    )
    return service, called


def test_socket_status_and_fixed_commands_are_private_and_stoppable(tmp_path, monkeypatch):
    service, called = _service(tmp_path, monkeypatch)
    assert service.start() is False
    try:
        assert stat.S_IMODE(sc.runtime_dir().stat().st_mode) == 0o700
        assert stat.S_IMODE(sc.socket_path().stat().st_mode) == 0o600
        assert sc.request("status") == {
            "ok": True, "status": {"state": "GAME_BATTLE", "round": 3, "pid": os.getpid(),
                                   "phase": "active"}}
        assert sc.request("finish") == {"ok": True, "request": "finish"}
        assert sc.request("finish") == {"ok": True, "request": "finish"}
        assert sc.request("carry-on") == {"ok": True, "request": "carry-on"}
        assert sc.request("stop-now") == {"ok": True, "request": "stop-now"}
        assert called == ["finish", "finish", "carry-on", "stop-now"]
        assert service.stop_now_requested
        assert service.end_reason(EXIT_REQUESTED) is STOP_NOW
    finally:
        service.stop()
    assert not sc.socket_path().exists()


def test_the_status_names_the_jet_on_record_as_it_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    record = SimpleNamespace(jet=None)
    control = sc.start_live_session(
        live_run=True, cycle=SimpleNamespace(finished=0, rounds=30, _in_round=False),
        ctrl=SimpleNamespace(finish_round_requested=lambda: False, operator_holds=lambda: None),
        analyzer=SimpleNamespace(game_state="GAME_LOBBY"), tracker=SimpleNamespace(run_id="x"),
        exit_requested=threading.Event(), jet=lambda: record.jet)
    try:
        assert sc.request("status")["status"]["jet"] is None
        record.jet = "YF-23 BLACK WIDOW"
        control.publish_current()                    # the main loop does, once a tick
        assert sc.request("status")["status"]["jet"] == "YF-23 BLACK WIDOW"
    finally:
        control.stop()


def test_main_gives_the_launcher_the_jet_the_round_is_tagged_with():
    source = (Path(__file__).resolve().parent.parent / "wingman" / "main.py").read_text()
    assert "jet=lambda: stats_tracker.jet)" in source


def test_malformed_request_does_not_call_an_action(tmp_path, monkeypatch):
    service, called = _service(tmp_path, monkeypatch)
    service.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(sc.socket_path()))
            client.sendall(b'{"request":"finish","extra":"ignored"}\n')
            response = json.loads(client.recv(1024))
        assert response == {
            "ok": False, "error": "request must contain only a request name"}
        assert called == []
    finally:
        service.stop()


def test_startup_finish_note_is_consumed_once(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert sc.request("finish", allow_pending=True) == {
        "ok": True, "queued": True, "request": "finish"}
    assert sc.consume_pending_finish()
    assert not sc.consume_pending_finish()


def test_waiting_finish_ends_relaunch_wait_but_carry_on_is_refused(tmp_path, monkeypatch):
    service, called = _service(tmp_path, monkeypatch)
    waited = []
    service._on_wait_finish = lambda: waited.append(True)
    service.start()
    service.set_phase("waiting")
    try:
        assert sc.request("status")["status"]["phase"] == "waiting"
        assert sc.request("finish") == {"ok": True, "request": "finish"}
        assert sc.request("carry-on") == {
            "ok": False, "error": "the game has closed; carry on is no longer available"}
        assert called == ["finish"] and waited == [True]
    finally:
        service.stop()
