"""`make preflight` (ADR 047) on a machine being set up to fly (Job Aid 015)."""

import importlib.util
import types
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("preflight", Path("tests/preflight.py"))
preflight = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(preflight)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the game host checks are Linux's")


def _host(tmp_path, monkeypatch, *, installed):
    """The Makefile's three paths, there or not, on a machine with every tool or none."""
    umu, proton, game = tmp_path / "umu-run", tmp_path / "GE-Proton-latest", tmp_path / "game.exe"
    if installed:
        umu.write_text("#!/bin/sh\n")
        umu.chmod(0o755)
        proton.mkdir()
        (proton / "toolmanifest.vdf").touch()
        game.touch()
    monkeypatch.setattr(preflight.shutil, "which", lambda name: name if installed else None)
    monkeypatch.setattr(preflight, "_foreign_architectures", lambda: ["i386"] if installed else [])
    return {"UMU_RUN": str(umu), "PROTON_ROOT": str(proton), "GAME_EXE": str(game)}


def test_a_machine_ready_to_fly_has_no_warning(tmp_path, monkeypatch):
    found = preflight.check_game_host(_host(tmp_path, monkeypatch, installed=True))
    assert [status for status, _line in found] == [preflight.PASS] * 6


def test_each_thing_missing_is_a_warning_that_says_where_it_comes_from(tmp_path, monkeypatch):
    """A warning, not a failure: a machine that only runs the tests has no game."""
    found = preflight.check_game_host(_host(tmp_path, monkeypatch, installed=False))
    assert [status for status, _line in found] == [preflight.WARN] * 6
    assert all("Job Aid 010" in line or "sudo apt install" in line for _status, line in found)
    assert str(tmp_path) not in "".join(line for _status, line in found)    # no home path


def test_without_the_makefiles_paths_there_is_nothing_to_check():
    assert preflight.check_game_host({}) == []


def test_no_check_asks_for_the_input_group():
    """ADR 053: XTest and XRecord need neither root nor that group."""
    assert "/dev/input" not in Path("tests/preflight.py").read_text(encoding="utf-8")


def test_the_makefile_tells_preflight_where_a_launch_looks():
    recipe = Path("Makefile").read_text(encoding="utf-8").split("\npreflight:\n", 1)[1].split("\n\n")[0]
    for name in ("UMU_RUN", "PROTON_ROOT", "GAME_EXE"):
        assert f'{name}="$({name})"' in recipe


def test_launcher_preflight_imports_both_gtk_libraries(monkeypatch):
    gi = types.ModuleType("gi")
    gi.__path__ = []
    gi.require_version = lambda *_: None
    repository = types.ModuleType("gi.repository")
    repository.Gtk = object()
    repository.Adw = object()
    monkeypatch.setattr(preflight.sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    assert preflight.check_launcher()[0][0] == preflight.PASS
