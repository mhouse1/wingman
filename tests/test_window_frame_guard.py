"""ADR 220: a game window that grows a frame is put back to borderless."""

import pytest

from wingman import input_linux
from wingman.window_frame_guard import WindowFrameGuard, find_game_window, frame_of

# Measured on VEDA (Anomaly 010, 2026-10-02): the framed game window inside the
# 1920x1200 Wine desktop.
DESKTOP = (1920, 1200)
FRAMED = (1928, 1234)

# X11 core protocol event codes, as in Xlib.X. Xlib is imported inside the
# tests, never at module level: collection must not load the real submodules
# ahead of test_input_linux's fake ones.
_KEY_PRESS, _KEY_RELEASE = 2, 3
_ALT_L, _RETURN = 64, 36
_MOD1 = 1 << 3


class _Geometry:
    def __init__(self, width, height):
        self.width, self.height = width, height


class _Tree:
    def __init__(self, parent, children):
        self.parent, self.children = parent, children


class _Window:
    def __init__(self, name, size, children=()):
        self.name, self.size = name, size
        self.children = list(children)
        self.parent = None
        for child in self.children:
            child.parent = self

    def get_wm_name(self):
        return self.name

    def get_geometry(self):
        return _Geometry(*self.size)

    def query_tree(self):
        return _Tree(self.parent, self.children)


class _Display:
    def __init__(self, root):
        self._root = root

    def screen(self):
        return type("Screen", (), {"root": self._root})()


def _nested(game_size=DESKTOP, game_name="Metalstorm"):
    """:3 as `xwininfo -root -tree` showed it on 2026-12-09."""
    game = _Window(game_name, game_size)
    desktop = _Window("Wine Desktop", DESKTOP, [game])
    root = _Window(None, DESKTOP, [desktop])
    return root, game


@pytest.fixture
def rig():
    root, game = _nested()
    sent = []
    clock = {"now": 100.0}
    guard = WindowFrameGuard(":3", toggle=sent.append, clock=lambda: clock["now"])
    return guard, _Display(root), game, sent, clock


def test_the_game_window_is_found_under_the_wine_desktop():
    root, game = _nested()
    assert find_game_window(root) is game
    root, _ = _nested(game_name="steam")
    assert find_game_window(root) is None


def test_framed_means_larger_than_the_desktop_both_ways():
    _, game = _nested(FRAMED)
    assert frame_of(game) == (*FRAMED, *DESKTOP)
    for size in (DESKTOP, (1280, 720), (1928, 1200)):
        _, game = _nested(size)
        assert frame_of(game) is None, size


def test_a_frame_seen_twice_is_sent_alt_enter(rig, caplog):
    """2026-12-09 06:04:20: a `mods=none` Enter framed the window, with no
    ADR 157 release in the session; the weapon panel went unread for the round."""
    guard, display, game, sent, clock = rig
    assert guard.check_once(display) is False      # borderless: nothing to do
    game.size = FRAMED
    clock["now"] += 0.5
    assert guard.check_once(display) is False      # one read could be mid-resize
    clock["now"] += 0.5
    with caplog.at_level("WARNING"):
        assert guard.check_once(display) is True
    assert sent == [":3"]
    assert "grew a frame (1928x1234 in 1920x1200)" in caplog.text


def test_the_game_gets_time_to_redraw_before_another_toggle(rig):
    guard, display, game, sent, clock = rig
    game.size = FRAMED
    guard.check_once(display)
    guard.check_once(display)
    assert len(sent) == 1
    clock["now"] += 1.0
    assert guard.check_once(display) is False
    clock["now"] += 2.5
    assert guard.check_once(display) is True
    assert len(sent) == 2


def test_back_to_borderless_resets_and_is_logged(rig, caplog):
    guard, display, game, sent, clock = rig
    game.size = FRAMED
    guard.check_once(display)
    clock["now"] += 0.5
    guard.check_once(display)
    game.size = DESKTOP
    clock["now"] += 0.7
    with caplog.at_level("INFO"):
        guard.check_once(display)
    assert "borderless again, 1.2s after it grew a frame" in caplog.text
    # A later frame is a fresh fault, repaired on its own two reads.
    game.size = FRAMED
    clock["now"] += 10.0
    guard.check_once(display)
    assert guard.check_once(display) is True
    assert guard.repairs == 2


def test_a_game_that_ignores_the_toggle_is_left_alone_after_three(rig, caplog):
    guard, display, game, sent, clock = rig
    game.size = FRAMED
    guard.check_once(display)
    for _ in range(10):
        clock["now"] += 3.0
        with caplog.at_level("WARNING"):
            guard.check_once(display)
    assert len(sent) == 3
    assert caplog.text.count("still framed") == 1


def test_a_missing_game_window_is_looked_up_again():
    root, _ = _nested(game_name="loading")
    display = _Display(root)
    sent = []
    guard = WindowFrameGuard(":3", toggle=sent.append, clock=lambda: 0.0)
    assert guard.check_once(display) is False
    root.children[0].children[0].name = "Metalstorm"
    root.children[0].children[0].size = FRAMED
    guard.check_once(display)
    guard.check_once(display)
    assert sent == [":3"]


# --- the Alt+Enter itself, and the listener's view of it --------------------

class _FakeXTestDisplay:
    def __init__(self):
        self.syncs = 0

    def keysym_to_keycode(self, keysym):
        from Xlib import XK
        return {XK.string_to_keysym("Alt_L"): _ALT_L,
                XK.string_to_keysym("Return"): _RETURN}.get(keysym, 0)

    def sync(self):
        self.syncs += 1


@pytest.fixture
def xtest(monkeypatch):
    import Xlib.ext.xtest
    from Xlib import X
    assert (X.KeyPress, X.KeyRelease) == (_KEY_PRESS, _KEY_RELEASE)
    sent = []
    fail_on = {}

    def fake_input(_d, event_type, detail=0, **_kw):
        if fail_on.get((event_type, detail)):
            raise ConnectionError("Display connection closed by server")
        sent.append((event_type, detail))

    monkeypatch.setattr(input_linux, "_shared_xtest_display", lambda name: _FakeXTestDisplay())
    monkeypatch.setattr(input_linux, "_drop_shared_display", lambda: None)
    monkeypatch.setattr(Xlib.ext.xtest, "fake_input", fake_input)
    return sent, fail_on


def test_alt_goes_down_first_and_comes_up_last(xtest):
    sent, _ = xtest
    input_linux.send_window_mode_toggle(":3")
    assert sent == [(_KEY_PRESS, _ALT_L), (_KEY_PRESS, _RETURN),
                    (_KEY_RELEASE, _RETURN), (_KEY_RELEASE, _ALT_L)]


def test_alt_is_released_even_when_return_fails(xtest):
    sent, fail_on = xtest
    fail_on[(_KEY_PRESS, _RETURN)] = True
    with pytest.raises(ConnectionError):
        input_linux.send_window_mode_toggle(":3")
    assert sent == [(_KEY_PRESS, _ALT_L), (_KEY_RELEASE, _ALT_L)]


def test_the_repair_enter_is_not_a_takeover_but_the_operators_is(monkeypatch):
    """The repair's Return carries Alt in its state; the operator's Enter that
    framed the window logged `mods=none` (Anomaly 010, 2026-12-09)."""
    from wingman.controller import INJECTABLE_KEYS
    from wingman.keybindings import MANUAL_TAKEOVER_KEY
    # monkeypatch restores both module globals; the old finally reset only the
    # display and left every later test with wingman's injected keys (CR-021-09).
    monkeypatch.setattr(input_linux, "_injection_display", input_linux._injection_display)
    monkeypatch.setattr(input_linux, "_injected_keys", input_linux._injected_keys)
    input_linux.set_injection_display(":3")
    input_linux.set_injected_keys(INJECTABLE_KEYS)
    assert input_linux.should_deliver_hotkey(":3", MANUAL_TAKEOVER_KEY, 0) is True
    assert input_linux.should_deliver_hotkey(":3", MANUAL_TAKEOVER_KEY, 0x10) is True  # NumLock
    assert input_linux.should_deliver_hotkey(":3", MANUAL_TAKEOVER_KEY, _MOD1) is False
    assert input_linux.should_deliver_hotkey(":3", MANUAL_TAKEOVER_KEY, _MOD1 | 0x10) is False
