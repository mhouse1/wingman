"""When the operator last used the game's display (ADR 260).

A session that ends on a failure closes the game and relaunches it. That must not
happen under the operator's hands, and on the nested display wingman's own keys and
clicks are recorded beside theirs.
"""

import logging
import os
import threading
import time
import types

import pytest

from wingman import input_linux as il

GAME = ":3"
OWN_KEY, THEIR_KEY, ALT, PROBE = 31, 71, 64, 248      # keycodes on the fake display


@pytest.fixture(autouse=True)
def _nothing_noted(monkeypatch):
    monkeypatch.setattr(il, "_operator_input_ts", {})
    monkeypatch.setattr(il, "_own_click_ts", {})


def _event(kind, detail=1, state=0):
    return types.SimpleNamespace(type=kind, detail=detail, state=state)


def _noted(event, display=GAME):
    il._note_if_operator(display, event, frozenset({THEIR_KEY}))
    return il.operator_input_age_s(display) is not None


# --- keys ----------------------------------------------------------------------------

@pytest.mark.parametrize("event, theirs", [
    (_event(il._KEYPRESS, THEIR_KEY), True),
    (_event(il._KEYPRESS, OWN_KEY), False),
    (_event(il._KEYPRESS, THEIR_KEY, state=il._ALT_MASK), False),    # wingman's Alt and Enter
    (_event(3, THEIR_KEY), False),                                   # a release says nothing new
], ids=["a key wingman never presses", "a key wingman presses", "with Alt held", "a release"])
def test_a_key_is_the_operators_only_when_wingman_never_presses_it(event, theirs):
    assert _noted(event) is theirs


class _Keyboard:
    """Eight keys from keycode 60: two with no symbol, wingman's own, Alt, and the rest."""

    display = types.SimpleNamespace(info=types.SimpleNamespace(min_keycode=60, max_keycode=67))
    symbols = {60: (0, 0), 61: (0x69,), 62: (0xff52,), 63: (0xffe9,), 64: (0xffbe,),
               65: (0xff0d, 0), 66: (0x41,), 67: ()}

    def get_keyboard_mapping(self, first, count):
        return [self.symbols[first + i] for i in range(count)]

    def keysym_to_keycode(self, keysym):
        return next((k for k, syms in self.symbols.items() if keysym and keysym in syms), 0)


def test_the_operators_keys_are_the_bound_ones_wingman_never_presses(monkeypatch):
    """Not the probe key either: it has no symbol, which is how it is chosen (Anomaly 024)."""
    monkeypatch.setattr(il, "_injected_keys", frozenset({"i", "up"}))
    assert il._operator_keycodes(_Keyboard()) == {64, 65, 66}


def test_an_unreadable_keyboard_never_stops_the_listener(caplog):
    """It starts the takeover path (SAF-001). Their clicks still count."""
    with caplog.at_level(logging.WARNING):
        codes = il._operator_keycodes(object())
    assert codes == frozenset() and "only their clicks count" in caplog.text
    il._note_if_operator(GAME, _event(il._BUTTONPRESS), codes)
    assert il.operator_input_age_s(GAME) is not None


# --- clicks ----------------------------------------------------------------------------

@pytest.mark.parametrize("own_click_s_ago, theirs", [
    (None, True), (0.0, False), (9.74, False), (il._CLICK_ECHO_S + 1, True)])
def test_a_click_is_the_operators_unless_it_follows_wingmans(own_click_s_ago, theirs):
    """A recorded press has arrived 9.74 s after it was sent (2026-08-30)."""
    if own_click_s_ago is not None:
        il._own_click_ts[GAME] = time.time() - own_click_s_ago
    assert _noted(_event(il._BUTTONPRESS)) is theirs


def test_a_click_on_one_display_does_not_explain_one_on_another():
    il._note_own_click(GAME)
    assert _noted(_event(il._BUTTONPRESS), display=":0")


def test_wingmans_click_is_noted_before_it_is_sent(monkeypatch):
    """The recording can hear it before the call returns."""
    import Xlib.display
    import Xlib.ext.xtest
    from Xlib import X

    noted_at_press = []

    def fake_input(_d, event_type, *_a, **_k):
        if event_type == X.ButtonPress:
            noted_at_press.append(GAME in il._own_click_ts)

    root = types.SimpleNamespace(query_pointer=lambda: types.SimpleNamespace(
        root_x=5, root_y=6, child=object()))
    fake = types.SimpleNamespace(screen=lambda: types.SimpleNamespace(root=root),
                                 sync=lambda: None, close=lambda: None)
    monkeypatch.setattr(Xlib.display, "Display", lambda _name: fake)
    monkeypatch.setattr(Xlib.ext.xtest, "fake_input", fake_input)
    monkeypatch.setattr(il, "_ensure_xauthority", lambda: None)
    monkeypatch.setattr(il, "_inject_display_name", lambda: GAME)
    monkeypatch.setattr(il.time, "sleep", lambda _s: None)
    il._linux_click(5, 6, 2)
    assert noted_at_press == [True, True]


# --- the age -----------------------------------------------------------------------------

def test_the_age_is_counted_from_the_last_input():
    assert il.operator_input_age_s(GAME) is None
    il._operator_input_ts[GAME] = time.time() - 60
    assert il.operator_input_age_s(GAME) == pytest.approx(60, abs=2)
    il._operator_input_ts[GAME] = time.time() + 60          # the clock was set back
    assert il.operator_input_age_s(GAME) == 0.0


# --- on a real X server ---------------------------------------------------------------------

@pytest.mark.skipif(not os.environ.get("WINGMAN_GATE_DISPLAY", "").startswith(":"),
                    reason="needs the suite's private X server (ADR 153)")
def test_the_listener_hears_a_persons_key_and_click_on_a_real_server(monkeypatch):
    """What a fake cannot show: that the recording asks the server for clicks too, that no
    key release comes with them, and that the keyboard's own mapping tells the keys apart."""
    from Xlib import X, XK, display
    from Xlib.ext import xtest

    name = os.environ["WINGMAN_GATE_DISPLAY"]
    monkeypatch.setattr(il, "_injected_keys", frozenset({"i", "k"}))
    heard, note = [], il._note_if_operator
    monkeypatch.setattr(il, "_note_if_operator",
                        lambda *a: (note(*a), heard.append(a[1].type)))
    listener = il._LinuxXTestKeyboard()
    thread = threading.Thread(target=listener._listener_loop, args=(name,), daemon=True)
    d = display.Display(name)

    def send(*events):
        """Send them, and wait for the recording. True when it took them for a person's."""
        heard.clear()
        il._operator_input_ts.clear()
        for kind, detail in events:
            xtest.fake_input(d, kind, detail)
        d.sync()
        deadline = time.monotonic() + 1.0
        while not heard and time.monotonic() < deadline:
            time.sleep(0.01)
        return il.operator_input_age_s(name) is not None

    def key(symbol):
        code = d.keysym_to_keycode(XK.string_to_keysym(symbol))
        return (X.KeyPress, code), (X.KeyRelease, code)

    click = (X.ButtonPress, 1), (X.ButtonRelease, 1)
    try:
        thread.start()
        deadline = time.monotonic() + 15.0
        while not send(*key("F5")):
            assert time.monotonic() < deadline, "the listener never heard a key"
        assert not send(*key("i")) and heard == [il._KEYPRESS]
        assert send(*click) and heard == [il._BUTTONPRESS]
        il._note_own_click(name)
        assert not send(*click) and heard == [il._BUTTONPRESS]
        assert send(*key("F5")) and heard == [il._KEYPRESS]
    finally:
        listener._stop.set()
        thread.join(timeout=5.0)
        d.close()


# --- text typed at the game (SAF-001.5) -----------------------------------------------------

class _TextKeyboard(_Keyboard):
    """i, the letters of three layouts and a Unicode one, space, Backspace, and keys that type
    nothing: Up, Alt, F1, Return, Escape, the keypad's Home."""

    display = types.SimpleNamespace(info=types.SimpleNamespace(min_keycode=60, max_keycode=74))
    symbols = {60: (0, 0), 61: (0x69, 0x49), 62: (0xe9,), 63: (0x06c1,), 64: (0x01000e01,),
               65: (0x20,), 66: (0xff08,), 67: (0xff52,), 68: (0xffe9,), 69: (0xffbe,),
               70: (0xff0d,), 71: (0xff1b,), 72: (0xff95, 0xffb7), 73: (), 74: (0x1008ff13,)}


def test_the_keys_that_type_text_are_the_characters_and_backspace():
    """Alt is heard when the operator leaves by Alt+Tab, and says nothing about a message."""
    assert il._text_keycodes(_TextKeyboard()) == {61, 62, 63, 64, 65, 66}


def test_an_unreadable_keyboard_still_starts_the_listener(caplog):
    with caplog.at_level(logging.WARNING):
        assert il._text_keycodes(object()) == frozenset()
    assert "ends lobby manual" in caplog.text


def test_a_command_key_is_not_text(monkeypatch):
    monkeypatch.setattr(il, "_injection_display", GAME)
    for state in (il._ALT_MASK, 1 << 2):
        il._note_text(GAME, 5, state, {5})
    il._note_text(GAME, 6, 0, {5})
    il._note_text(":0", 5, 0, {5})                  # typed at the desktop, not at the game
    assert il.text_typed_at() == 0.0
    il._note_text(GAME, 5, 1, {5})                  # with Shift down it is a capital
    assert il.text_typed_at() == pytest.approx(time.time(), abs=2)


@pytest.mark.skipif(not os.environ.get("WINGMAN_GATE_DISPLAY", "").startswith(":"),
                    reason="needs the suite's private X server (ADR 153)")
def test_a_message_typed_on_a_real_server_ends_no_hold(monkeypatch):
    """The whole path on a real recording: the server's own keymap, the listener, the
    delivery rule and the toggle. "nobody" holds an n and two o's."""
    from Xlib import X, XK, display
    from Xlib.ext import xtest

    from wingman.lobby_manual import LobbyManual
    from wingman.state import GameState

    name = os.environ["WINGMAN_GATE_DISPLAY"]
    monkeypatch.setattr(il, "_injection_display", name)
    monkeypatch.setattr(il, "_injected_keys", frozenset({"i", "k"}))
    toggle = LobbyManual(il.text_typed_at, lambda: None, lambda: None)
    il.set_lobby_manual(toggle.active, ("enter",))
    fired, entered = [], []
    listener = il._LinuxXTestKeyboard()
    monkeypatch.setattr(listener, "_ensure_listener", lambda: None)
    for key in ("n", "o", "backspace", "z"):
        listener.on_press_key(key, lambda e: fired.append(e.name))
    listener.on_press_key("enter", lambda _e: entered.append(
        toggle.enter(GameState.GAME_LOBBY)))
    listener.on_press_key("home", lambda _e: entered.append("heard"))
    thread = threading.Thread(target=listener._listener_loop, args=(name,), daemon=True)
    d = display.Display(name)

    def press(*symbols):
        """Type them, then Enter, and wait for it. Whether lobby manual is on."""
        n = len(entered)
        for symbol in (*symbols, "Return"):
            code = d.keysym_to_keycode(XK.string_to_keysym(symbol))
            xtest.fake_input(d, X.KeyPress, code)
            xtest.fake_input(d, X.KeyRelease, code)
        d.sync()
        deadline = time.monotonic() + 5.0
        while len(entered) == n and time.monotonic() < deadline:
            time.sleep(0.01)
        toggle._last_enter -= 1.0             # the next Enter is another press, not a repeat
        il._text_typed_ts.update({k: t - 1.0 for k, t in il._text_typed_ts.items()})
        return toggle.active()

    try:
        thread.start()
        deadline = time.monotonic() + 15.0
        home = d.keysym_to_keycode(XK.string_to_keysym("Home"))
        while not entered:
            assert time.monotonic() < deadline, "the listener never heard a key"
            xtest.fake_input(d, X.KeyPress, home)
            xtest.fake_input(d, X.KeyRelease, home)
            d.sync()
            time.sleep(0.05)
        time.sleep(0.2)
        assert press("n") is True and fired == ["n"], "the control: no hold, so 'n' is a hotkey"
        assert press(*"nobody", "BackSpace", "z") is True
        assert fired == ["n"], "typing in lobby manual fires nothing"
        assert press("Up", "Alt_L", "Escape") is False, "none of them is a message"
        assert press("z") is True and fired == ["n", "z"]
    finally:
        listener._stop.set()
        thread.join(timeout=5.0)
        d.close()
