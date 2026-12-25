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
