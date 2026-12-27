"""Linux X11 input injection and hotkey observation.

Extracted from `controller.py` (Future 002 finding A-01). This subsystem is the
one that produced three distinct production incidents — stuck keys, delayed-echo
false takeovers, and XTest release latency under load — so it is isolated here
with its own tests and ownership rather than buried in the Controller god object.

Two responsibilities, deliberately kept together because they share the
XAUTHORITY bootstrap and the keysym alias table:

- **Injection** (`_linux_click`, `_linux_key_event`): XTest fake_input over a
  throwaway Display per call. No root required; works against XWayland windows.
- **Observation** (`_LinuxXTestKeyboard`): XRecord passive observation of real
  keystrokes, chosen over XGrabKey because a grab prevents the key from reaching
  the game window.

Two invariants this file must keep:

1. **XTest key state lives in the X server, not in this process.** A key pressed
   here and not released stays held for the rest of the X session, surviving
   process death. Every press path must have a release path that runs even on
   error.

2. **This module must stay importable on Windows.** Wingman is platform-agnostic
   (Windows and Linux), and `controller.py` imports this module *unconditionally*
   so it can re-export the symbols `conftest.py`, `move_game_window.py` and the
   tests reach for. That works only because every import at module scope is
   stdlib: `Xlib` is imported lazily inside the functions that use it, and
   `_LinuxXTestKeyboard` is only instantiated behind the platform check in
   `maybe_install_linux_keyboard`. Hoisting any `from Xlib import ...` to the top
   of this file would break Windows startup and nothing on Linux would notice —
   `test_input_linux.py::test_module_scope_imports_are_stdlib_only` fails the
   build instead.
"""

import contextlib
import logging
import os
import socket
import sys
import threading
import time

logger = logging.getLogger(__name__)


_WINGMAN_XAUTH = "/tmp/wingman_click_auth.db"


def _ensure_xauthority() -> None:
    """Ensure XAUTHORITY points to an xauth file with an explicit display entry.

    The mutter XWayland auth file uses an empty display number (wildcard) that
    libX11 accepts but python-xlib does not match. We copy the cookie into a new
    file with an explicit entry for the current DISPLAY so python-xlib can
    connect.
    """
    import glob
    import subprocess

    if os.environ.get("XAUTHORITY") == _WINGMAN_XAUTH and os.path.exists(_WINGMAN_XAUTH):
        return

    # Locate the mutter XWayland auth file
    uid = os.getuid() if hasattr(os, "getuid") else 0
    src = None
    for path in glob.glob(f"/run/user/{uid}/.mutter-Xwaylandauth.*"):
        src = path
        break
    if src is None:
        src = os.environ.get("XAUTHORITY", "")
    if not src or not os.path.exists(src):
        logger.warning("Controller: no XWayland auth file found — click may fail")
        return

    # Extract the cookie and write a new db with an explicit entry for the
    # actual display number (not necessarily ":0" — DISPLAY varies by session).
    display_entry = os.environ.get("DISPLAY", ":0").strip()
    try:
        r = subprocess.run(
            ["xauth", "-f", src, "list"],
            capture_output=True, text=True, timeout=5,
        )
        cookie = None
        for line in r.stdout.splitlines():
            if "MIT-MAGIC-COOKIE-1" in line:
                cookie = line.split()[-1]
                break
        if not cookie:
            logger.warning("Controller: could not extract MIT-MAGIC-COOKIE-1 from %s", src)
            return
        subprocess.run(
            ["xauth", "-f", _WINGMAN_XAUTH, "add", display_entry, "MIT-MAGIC-COOKIE-1", cookie],
            check=True, timeout=5,
        )
        os.environ["XAUTHORITY"] = _WINGMAN_XAUTH
        logger.debug(
            "Controller: XAUTHORITY set to %s (explicit %s entry)",
            _WINGMAN_XAUTH, display_entry,
        )
    except Exception as e:
        logger.warning("Controller: failed to create xauth db: %s", e)


# A pointer within this many pixels of the requested point counts as on target.
_CLICK_AIM_TOLERANCE_PX = 2

# Seconds a detached click waits after its last button release before the host
# pointer is reattached. Reattaching puts the pointer back where the operator's
# mouse is. On 2026-12-10 at 07:11:45 an ACCEPT click sent with their mouse over
# the game window at (1648, 64) did not close the invite dialog, while the same
# click with their mouse off the window closed it at 07:11:11 and at 07:12:19.
# The game is likely to have handled the click after the pointer had gone back.
_REATTACH_SETTLE_S = 0.15

# ADR 156: the display whose host-pointer devices a click may detach while it
# is being sent, or None. Set by main with the nested lane.
_isolate_pointer_display = None

# Clicks can overlap (the lobby scanner clicks from its own thread while the
# main loop is mid-burst), so the detach is counted: the first click that needs
# it detaches, the last one to finish reattaches.
_isolation_lock = threading.Lock()
_isolation_holders = 0
_ISOLATION_LOCK_TIMEOUT_S = 2.0


def set_pointer_isolation_display(display_name) -> None:
    """Name the display whose host-pointer devices a click may detach, or None."""
    global _isolate_pointer_display
    _isolate_pointer_display = display_name or None


def _hold_host_pointer_away(display_name: str) -> bool:
    """Detach the host pointer for a click in progress. True when held."""
    global _isolation_holders
    if not _isolation_lock.acquire(timeout=_ISOLATION_LOCK_TIMEOUT_S):
        logger.warning("XTest click on %s: host-pointer lock timeout - clicking "
                       "without detaching", display_name)
        return False
    try:
        if _isolation_holders == 0:
            from .pointer_isolation import set_host_pointer_isolated
            set_host_pointer_isolated(display_name, True)
        _isolation_holders += 1
        return True
    finally:
        _isolation_lock.release()


def _release_host_pointer(display_name: str) -> None:
    """Give the operator's mouse back once the last overlapping click is done."""
    global _isolation_holders
    if not _isolation_lock.acquire(timeout=_ISOLATION_LOCK_TIMEOUT_S):
        # main reattaches at shutdown, and the next click's release does too.
        logger.warning("XTest click on %s: host-pointer lock timeout - not "
                       "reattached by this click", display_name)
        return
    try:
        _isolation_holders = max(0, _isolation_holders - 1)
        if _isolation_holders == 0:
            from .pointer_isolation import set_host_pointer_isolated
            set_host_pointer_isolated(display_name, False)
    finally:
        _isolation_lock.release()


def _linux_click(x: int, y: int, count: int = 1, detach: bool = False) -> None:
    """Left-click at absolute screen coordinates via python-xlib XTest.

    Works for XWayland windows (Wine/DXVK games) without root.
    XAUTHORITY is resolved from the mutter socket if not set in the environment.

    Anomaly 009: the pointer is read back before every click. A click lands
    where the pointer IS, and in the window the server says it is over, not
    where it was sent. A pointer that is off target is logged with its real
    position and re-aimed.

    ADR 156: the host pointer devices are detached for as long as this click
    takes, and reattached in the finally block, in the two cases where the
    click would otherwise miss:

    - the server reports the pointer over NO window. Xwayland 24.1.10 delivers
      XTest clicks to a window only while the operator's real mouse is over the
      nested window, so their mouse is elsewhere;
    - the pointer is not where it was just sent. The operator's mouse is over
      the window and moving, and is steering the pointer (2026-10-02: a
      PLAY click read back at (210, 382), then (360, 486) after a re-aim, and
      went out there).

    With their mouse at rest over the window nothing is touched. Outside the
    click the operator's mouse works in the game window as it always did.
    A detached click waits `_REATTACH_SETTLE_S` after its last release before
    reattaching, so the game handles the click before the pointer goes back.

    ADR 213: `detach` holds the host pointer away for this click in that case
    too. The end-of-round click-through asks for it when it clicks a "Click to
    Continue" prompt that is still up after its page clicks. On 2026-12-08 at
    17:02, seven clicks sent with the pointer over the window and on target did
    not move the podium page. Twenty seconds later, the same prompt took clicks
    sent with the host pointer detached.
    """
    _ensure_xauthority()
    try:
        from Xlib import display as _xdisplay, X as _X
        from Xlib.ext import xtest as _xtest
        display_name = _inject_display_name()
        d = _xdisplay.Display(display_name)
        root = d.screen().root
        may_detach = _isolate_pointer_display == display_name
        holding = False
        why = ""

        def _aim():
            _xtest.fake_input(d, _X.MotionNotify, x=x, y=y)
            d.sync()
            time.sleep(0.05)
            p = root.query_pointer()
            return (p.root_x, p.root_y), bool(p.child)

        def _on_target(pos):
            return (abs(pos[0] - x) <= _CLICK_AIM_TOLERANCE_PX
                    and abs(pos[1] - y) <= _CLICK_AIM_TOLERANCE_PX)

        try:
            pos, over_window = _aim()
            seen = []
            for i in range(count):
                if i:
                    p = root.query_pointer()
                    pos, over_window = (p.root_x, p.root_y), bool(p.child)
                if (may_detach and not holding
                        and (detach or not over_window or not _on_target(pos))):
                    if not over_window:
                        why = "pointer over no window"
                    elif not _on_target(pos):
                        why = "operator's mouse had it at (%d,%d)" % pos
                    else:
                        why = "asked for: a click that did not take (ADR 213)"
                    holding = _hold_host_pointer_away(display_name)
                    pos, over_window = _aim()
                if not over_window:
                    logger.warning(
                        "XTest click %d/%d on %s: pointer is over no window at "
                        "(%d, %d) - this click will not reach the game "
                        "(Anomaly 009)%s", i + 1, count, display_name, pos[0], pos[1],
                        "" if may_detach else "; nested.isolate_pointer is off")
                if not _on_target(pos):
                    was = pos
                    pos, over_window = _aim()
                    logger.warning(
                        "XTest click %d/%d on %s: pointer at (%d, %d), not the "
                        "(%d, %d) it was sent to; re-aimed, now (%d, %d)%s",
                        i + 1, count, display_name, was[0], was[1], x, y,
                        pos[0], pos[1],
                        "" if _on_target(pos) else " — STILL OFF TARGET")
                seen.append(pos)
                _note_own_click(display_name)
                _xtest.fake_input(d, _X.ButtonPress, detail=1)
                d.sync()
                time.sleep(0.05)
                _xtest.fake_input(d, _X.ButtonRelease, detail=1)
                d.sync()
                if i < count - 1:
                    time.sleep(0.5)
            logger.debug("XTest click: (%d, %d) x%d on %s, pointer at each click: %s%s",
                         x, y, count, display_name,
                         " ".join("(%d,%d)" % p for p in seen),
                         (" (host pointer detached for this click: %s)" % why)
                         if holding else "")
        finally:
            if holding:
                time.sleep(_REATTACH_SETTLE_S)
                _release_host_pointer(display_name)
        d.close()
    except Exception as e:
        logger.error("Linux click at (%d, %d) failed: %s", x, y, e)


# XK name overrides for key names that differ from python-xlib's XK strings
_XKEY_ALIASES = {
    "space": "space",
    "backspace": "BackSpace",
    "enter": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "tab": "Tab",
    "shift": "Shift_L",
    "ctrl": "Control_L",
    "alt": "Alt_L",
    "end": "End",
    "home": "Home",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    # Punctuation must use its X11 keysym NAME — string_to_keysym(';') returns
    # 0 (observed 2026-08-11: "unknown keysym for ';'" from cleanup's
    # YAW_LEFT release; ADR 070 V1). Letters and digits resolve as themselves.
    ";": "semicolon",
    "'": "apostrophe",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "\\": "backslash",
    "[": "bracketleft",
    "]": "bracketright",
    "-": "minus",
    "=": "equal",
    "`": "grave",
}


# --- Injection vs observation display (ADR 099) ------------------------------
#
# DISPLAY does three jobs in this module and they do NOT want the same value
# once the game runs on a nested display:
#
#   capture + injection  ->  the nested display, where the game lives
#   hotkey observation   ->  the OPERATOR's display, where their hands are
#
# XRecord in `_listener_loop` observes real keypresses so the operator can hit
# backspace to exit or i/j/k/l to take over. Point that at the nested display
# and those keys are only seen while the nested window has focus - i.e. exactly
# when the operator is NOT working elsewhere, which is the entire point of the
# lane. Manual takeover is a safety property, so the two displays are split:
# injection reads this override, observation keeps reading os.environ.
_injection_display = None
_injected_keys = frozenset()
# SAF-001: flight-control and arrow keys must ALWAYS reach the handler, even on
# the injection display where wingman presses them itself. Discriminating
# wingman's own echoes from the operator's hand is SAF-001.1's job and belongs
# to `_programmatic_key_counts` plus its post-release grace window, which is the
# mechanism that ran for a year before the nested lane existed — injection and
# observation shared one display then, so every injected maneuver key echoed
# back and was correctly ignored.
#
# Filtering them here instead silently removed manual takeover: with the game on
# its own display, pressing i/j/k/l at the game window did nothing at all.
_takeover_keys = frozenset()
# SAF-001: keys the operator uses to hand the aircraft BACK. Delivered on the
# injection display too, but only while the takeover is active — wingman
# injects nothing during manual except flares, so there is nothing they could
# be confused with. Outside manual they stay filtered by default (see
# _echo_safe_keys below for the one exception).
_handback_keys = frozenset()
_manual_state_fn = None

# Keys that must ALWAYS reach the handler on the injection display, in every
# state — not just the _handback_keys carve-out, which only applies during
# manual takeover. The start key (MISSION_J20_KEY) is the operator's way to
# force GAME_BATTLE out of a wedged lobby. When it was 'u', wingman pressed it
# too (game_starting_loop, every 5s while waiting for Good Luck), so the
# blanket `key not in _injected_keys` filter below silently dropped every
# genuine press outside GAME_BATTLE_MANUAL (observed 2026-09-01: the
# operator's 'u' while stuck in a GAME_LOBBY blackout did nothing, no log
# line). Since ADR 212 the key is Home, which wingman never presses and which
# is not in INJECTABLE_KEYS, so the filter cannot drop it today; main.py keeps
# the carve-out in case the key is rebound to one wingman presses (CR-020-09).
#
# Echo discrimination for these keys is the caller's job (controller.py's
# `_programmatic_key_counts` bracket + `_prog_release_grace_until` grace
# window around its own presses) — the same mechanism SAF-001.1 already
# validated for maneuver keys.
_echo_safe_keys = frozenset()


def set_echo_safe_keys(keys) -> None:
    """Declare keys that bypass the injection-display echo filter entirely.

    Unlike _handback_keys, these are delivered regardless of FSM state — the
    caller is responsible for its own echo discrimination.
    """
    global _echo_safe_keys
    _echo_safe_keys = {str(k).lower() for k in (keys or ())}


def set_handback_keys(keys, manual_state_fn=None) -> None:
    """Declare the hand-back keys and how to ask whether manual is active."""
    global _handback_keys, _manual_state_fn
    _handback_keys = {str(k).lower() for k in (keys or ())}
    if manual_state_fn is not None:
        _manual_state_fn = manual_state_fn


def _manual_active() -> bool:
    try:
        return bool(_manual_state_fn and _manual_state_fn())
    except Exception:
        return False


# ADR 099 D4c: keys that bypass the OPERATOR-display ctrl+alt requirement
# once wingman has already stopped acting — the operator-display analogue of
# _handback_keys above, keyed on "wingman is no longer flying" instead of
# manual-takeover FSM state (STANDBY, the state this exists for, is not an
# FSM state at all). Backspace's second press (close everything) only fires
# after the first press already set the operator-stop signal, so by the time
# it is possible there is nothing left running for a stray keypress to
# hijack — unlike the first press, which can still land while wingman is
# actively flying and is exactly the case D4a's 2026-08-30 incident measured
# ('backspace' among the keys that incident named). The first press keeps
# requiring ctrl+alt; only the second is exempted.
_operator_release_keys = frozenset()
_operator_stopped_fn = None


def set_operator_release_keys(keys, operator_stopped_fn=None) -> None:
    """Declare operator-display hotkeys that skip ctrl+alt once wingman has
    already stopped acting, and how to ask whether that is true."""
    global _operator_release_keys, _operator_stopped_fn
    _operator_release_keys = {str(k).lower() for k in (keys or ())}
    if operator_stopped_fn is not None:
        _operator_stopped_fn = operator_stopped_fn


def _operator_stopped() -> bool:
    try:
        return bool(_operator_stopped_fn and _operator_stopped_fn())
    except Exception:
        return False


# SAF-001.5: how to ask whether lobby manual is on, and the keys that still answer bare
# at the game's window while it is. Any other key pressed there is then typing.
_lobby_manual_fn = None
_lobby_manual_keys = frozenset()


def set_lobby_manual(active_fn, keys=()) -> None:
    """Install SAF-001.5's predicate and the keys lobby manual lets through."""
    global _lobby_manual_fn, _lobby_manual_keys
    _lobby_manual_fn = active_fn
    _lobby_manual_keys = frozenset(str(k).lower() for k in keys)


def _typed_in_lobby_manual(key: str, state: int) -> bool:
    """SAF-001.5: whether a key pressed at the game's window is the operator typing."""
    if key in _lobby_manual_keys or (state & _OPERATOR_MOD_MASK) == _OPERATOR_MOD_MASK:
        return False
    try:
        return bool(_lobby_manual_fn and _lobby_manual_fn())
    except Exception:
        return False


# ADR 099: X modifier mask required for hotkeys observed on the OPERATOR's
# display while the nested lane is active. ControlMask (1<<2) | Mod1Mask (1<<3).
#
# Before the nested lane the game held focus on the operator's display, so bare
# single-letter hotkeys were unreachable by ordinary typing — the keys went to
# the game. Moving the game to its own display freed the operator's keyboard,
# which is the point, and simultaneously made every hotkey fire from ordinary
# typing: observed 2026-08-30, stray 'm' presses forced GAME_LOBBY three times
# and cancelled matchmaking so the session never reached battle. 'z' would have
# closed the game outright.
#
# On the NESTED display bare keys still work: the only way to type there is to
# focus the game window, which is an explicit act.
_OPERATOR_MOD_MASK = (1 << 2) | (1 << 3)
# ADR 220: Mod1Mask, Alt_L and Alt_R on the nested server's keymap.
_ALT_MASK = 1 << 3


def set_injection_display(display_name) -> None:
    """Route key/mouse injection to `display_name` (None restores DISPLAY).

    Observation is deliberately unaffected - see the note above.
    """
    global _injection_display
    _injection_display = display_name.strip() if display_name else None
    if _injection_display:
        logger.info("ADR 099: injection routed to display %r; hotkeys observed "
                    "on %s", _injection_display,
                    ", ".join(repr(n) for n in _observe_display_names()))


def _inject_display_name() -> str:
    """Display for XTest injection: the override if set, else DISPLAY."""
    return _injection_display or os.environ.get("DISPLAY", ":0").strip()


def set_takeover_keys(keys) -> None:
    """Declare the keys that must never be filtered (SAF-001)."""
    global _takeover_keys
    _takeover_keys = {str(k).lower() for k in (keys or ())}


def set_injected_keys(keys) -> None:
    """Declare the keys wingman itself injects (ADR 099).

    On the INJECTION display these are wingman's own keystrokes, never the
    operator's, and must not fire operator hotkeys. Before the nested lane this
    could not happen — injection went to one display and observation to another —
    so adding the second listener introduced it.

    Observed 2026-08-30: wingman's own 'u', 'p' and 'm' injections fired
    the J20-mission, padlock and force-lobby hotkeys, which drove the FSM into a
    GAME_STARTING/GAME_LOBBY oscillation that never reached battle.

    Filtering by display is race-free, unlike counting presses and debiting them
    on observation: XRecord delivery is asynchronous, so a count can already
    have been decremented by the time its own event arrives. The maneuver path
    needs a post-release grace window for exactly that reason.
    """
    global _injected_keys
    _injected_keys = {str(k).lower() for k in (keys or ())}


def should_deliver_hotkey(display_name: str, key_name: str, state: int) -> bool:
    """Should an observed keypress fire its operator hotkey? ADR 099.

    Three filters, by display:

    - On the INJECTION display, a key wingman injects is wingman's own. Filtering
      by display is race-free, unlike counting presses and debiting them on
      observation, because XRecord delivery is asynchronous.
    - On the OPERATOR's display, while the game lives elsewhere, a bare keypress
      is ordinary typing and must not drive the aircraft — except a declared
      release key once wingman has already stopped (ADR 099 D4c), since by
      then there is nothing left for a stray keypress to hijack.
    - At the GAME'S WINDOW, while lobby manual holds (SAF-001.5), it is typing
      there too: the party chat, or a menu. On 2026-12-25 between 10:50 and
      10:54 an `n` in a chat message ended the hold three times. Enter and the
      arrow keys still answer, and ctrl+alt still reaches every hotkey.

    With no nested lane there is one display, the game holds focus on it, and
    only the last filter applies.

    @relation(SAF-001.5, scope=function)
    """
    if (_injection_display in (None, display_name)
            and _typed_in_lobby_manual(key_name.lower(), state)):
        return False
    if _injection_display is None:
        return True
    if display_name == _injection_display:
        # ADR 220: Enter with Alt held is the game's window-mode toggle, never a
        # takeover. Wingman's frame repair sends exactly that, and the modifier
        # state travels in the event itself, so this is race-free where an
        # echo-timing filter is not. The operator's own Enter carries no Alt in
        # X even when Wine believes Alt is down (Anomaly 010: `mods=none`).
        if key_name.lower() == "enter" and state & _ALT_MASK:
            return False
        # Keys with their own robust echo discrimination (see _echo_safe_keys
        # above) bypass the blanket _injected_keys filter entirely, in every
        # state — checked first since it is unconditional, unlike the
        # handback carve-out below.
        if key_name.lower() in _echo_safe_keys:
            return True
        # SAF-001: the hand-back key gets through while the operator holds the
        # aircraft. Wingman injects nothing during manual but flares, so this
        # cannot be one of its own presses; outside manual it stays filtered
        # because wingman does press it itself.
        if _manual_active() and key_name.lower() in _handback_keys:
            return True
        # SAF-001: takeover on this display uses only keys wingman NEVER injects
        # — ENTER and the arrow keys. On a shared display wingman's own presses
        # and the operator's are indistinguishable in content, and telling them
        # apart by timing was measured failing: echoes arrived 1.67-9.74 s after
        # release against a 1.0 s grace, producing four spurious takeovers in
        # 23 minutes on 2026-08-30. A key wingman never presses has nothing to
        # discriminate.
        # — the arrow keys, which the requirement names explicitly alongside
        # i/j/k/l. For i/j/k/l here the two sources are indistinguishable:
        #
        # Echo discrimination (SAF-001.1) assumes an injected key echoes back
        # promptly, and it did while injection and observation shared one
        # display. On the nested lane, under 13 OCR workers, echoes were
        # measured arriving 1.67-9.74 s after release against a 1.0 s grace
        # window — four spurious takeovers in 23 minutes on 2026-08-30, each
        # dropping the aircraft out of automation mid-round.
        #
        # Widening the grace is not a fix: it would suppress the operator's own
        # presses for the same seconds, against SAF-001's 2.0 s cessation bound.
        # Arrow keys carry no such ambiguity, so takeover on the injection
        # display is unconditional and race-free through them.
        return key_name.lower() not in _injected_keys
    # ADR 099 D4c: once wingman has already stopped acting, a declared
    # release key (Backspace's second press) bypasses ctrl+alt — see
    # _operator_release_keys above for why this is safe where the first
    # press is not.
    if key_name.lower() in _operator_release_keys and _operator_stopped():
        return True
    return (state & _OPERATOR_MOD_MASK) == _OPERATOR_MOD_MASK


# --- deliberate display teardown (ADR 121) ----------------------------------
# Closing the nested display kills the XRecord connection the hotkey listener is
# blocked on, and the listener cannot tell that from a crash. Measured on every
# session that tears :3 down — 2026-09-05 and twice on 2026-09-06 — the
# listener logged ERROR one millisecond after wingman's own "closing Xwayland"
# line, then scheduled a reconnect to the display it had just destroyed:
#
# Nested display: closing Xwayland for :3
# [ERROR] XKey listener thread died: Display connection closed by server
# XKey: reconnecting display in 3s (attempt 1)
#
# Harmless — the process exits before the timer fires — but it puts an ERROR in
# every clean shutdown, and an ERROR that always fires cannot be used to notice
# the listener dying for a reason that matters.
#
# Per DISPLAY, deliberately, rather than one global "shutting down" flag: the
# operator's :0 listener dying during shutdown is still a real failure, and a
# blanket flag would hide exactly the case worth keeping.
_expected_close_lock = threading.Lock()
_expected_close: set = set()


def expect_display_close(display_name) -> None:
    """Declare that `display_name` is about to be torn down on purpose."""
    if not display_name:
        return
    with _expected_close_lock:
        _expected_close.add(str(display_name).strip())


def close_is_expected(display_name) -> bool:
    """Was this display's disconnection asked for? Never raises."""
    if not display_name:
        return False
    with _expected_close_lock:
        return str(display_name).strip() in _expected_close


def _reset_expected_closes() -> None:
    """Test seam: forget every declared teardown."""
    with _expected_close_lock:
        _expected_close.clear()


def describe_key_source(display: "str | None", state: int = 0) -> str:
    """Human-readable origin of an observed keypress, for the takeover log.

    Names the display AND what it means, because the display alone is not
    self-explanatory in a log read weeks later: ':3' is where the operator has
    deliberately focused the game window, ':0' is their ordinary desktop where a
    hotkey additionally needs ctrl+alt. Which of those a takeover came from is
    the difference between "the operator took the aircraft" and "a stray key
    did", and the two were indistinguishable before this.
    """
    if not display:
        return "source=unknown"
    if _injection_display and display == _injection_display:
        role = "nested, game focused"
    elif display == os.environ.get("DISPLAY", ":0").strip():
        role = "operator desktop"
    else:
        role = "unrecognised"
    mods = []
    if state & (1 << 2):
        mods.append("ctrl")
    if state & (1 << 3):
        mods.append("alt")
    return f"source={display!r} ({role}) mods={'+'.join(mods) if mods else 'none'}"


_X_SOCKET_DIR = "/tmp/.X11-unix"


def _observe_display_names() -> "list[str]":
    """Displays the hotkey listener must watch. ADR 099.

    Keeping observation on the operator's DISPLAY is necessary but NOT
    sufficient. On a Wayland session that DISPLAY is a *rootless* Xwayland,
    which only receives key events while an X11 client holds focus. Before the
    nested lane the game was that client, so the operator's keys reached
    Xwayland and XRecord saw them. Moving the game to its own display removed
    the only X client that was ever focused, and every hotkey went dead —
    backspace and the SAF-001 manual takeover included.

    So the injection display is observed too. When the operator is looking at
    the nested window, their keys are delivered into that server and are only
    visible there. Observing it also means wingman sees its OWN injected keys,
    which is exactly the pre-nested topology that `_programmatic_key_counts`
    already exists to handle.

    Native-Wayland windows (e.g. VS Code) remain invisible to both — a
    pre-existing X11 limitation this does not change.

    With nobody logged in there is no operator display (ADR 272). DISPLAY is
    unset then, and the ":0" that stands in for it is left out when no server
    has it, or its listener would log an error every 3 s for the whole session.
    """
    operator = os.environ.get("DISPLAY", "").strip()
    inject = _inject_display_name()
    if not operator and inject != ":0" and not os.path.exists(f"{_X_SOCKET_DIR}/X0"):
        return [inject]
    names = [operator or ":0"]
    if inject and inject not in names:
        names.append(inject)
    return names


# --- Shared XTest display (ADR 091) -----------------------------------------
# Key injection used to open a throwaway Xlib Display per event. Every
# Display.__init__ rebuilds the resource classes at Xlib/display.py:121, and
# those survive both close() and gc.collect() — measured at ~16.2 KB retained
# per construction. Over a 1h46m session that was 1,277 MB from this one site,
# 96% of all post-warm-up heap growth (Performance 008).
#
# So: one connection, reused. Xlib Display objects are NOT safe for concurrent
# use, and injection comes from the main loop, the behaviour tree and hotkey
# callbacks — the per-call Displays were providing isolation for free, so the
# shared one has to take a lock instead.
_display_lock = threading.RLock()
_shared_display = None


def _shared_xtest_display(display_name: str):
    """Return the process-wide XTest display, opening it on first use.

    Callers must hold `_display_lock`.
    """
    global _shared_display
    if _shared_display is None:
        from Xlib import display as _xdisplay
        _shared_display = _xdisplay.Display(display_name)
        logger.debug("XTest: opened shared display %r", display_name)
    return _shared_display


def _drop_shared_display() -> None:
    """Close and forget the shared display so the next call reconnects.

    Called on any injection failure: a half-dead connection must not be reused
    for the release half of a press/release pair.
    """
    global _shared_display
    d, _shared_display = _shared_display, None
    if d is None:
        return
    # A connection dropped because it broke will usually fail to close cleanly;
    # that is the normal path here, not an error worth surfacing.
    with contextlib.suppress(Exception):
        d.close()


# --- Modifier keys left held on the nested display (ADR 157) -----------------
# Rootful Xwayland 24.1.10 does not release held keys when keyboard focus leaves
# its window (`keyboard_handle_leave` only does so when rootless). An operator
# who Alt+Tabs away from the game window leaves Alt down on the nested display
# for as long as they are away; on return Xwayland clears its own state without
# sending a KeyRelease, so Wine still believes Alt is held and the next Enter is
# Alt+Enter: the game drops to a framed window, shifted 4 px right and 30 px
# down, and every crop and click is off (2026-10-02: Alt held 6.3 s and 24.1 s;
# a bare Enter with mods=none framed the window in the same second).
#
# While the key is still down in X, a real KeyRelease does reach the game. So
# any modifier held here longer than a human chord is released. Wingman binds
# no modifier, so it cannot be releasing one of its own.
_OPERATOR_MODIFIERS = ("Alt_L", "Alt_R", "Meta_L", "Meta_R", "Super_L", "Super_R",
                       "Control_L", "Control_R", "Shift_L", "Shift_R")
_STUCK_MODIFIER_AFTER_S = 1.5
_STUCK_MODIFIER_POLL_S = 0.5


class StuckModifierGuard:
    """Release modifier keys that stay held on `display_name` (ADR 157)."""

    def __init__(self, display_name: str, after_s: float = _STUCK_MODIFIER_AFTER_S,
                 poll_s: float = _STUCK_MODIFIER_POLL_S, clock=time.monotonic):
        self._display_name = display_name
        self._after_s = float(after_s)
        self._poll_s = float(poll_s)
        self._clock = clock
        self._codes = None              # keycode -> keysym name, read once
        self._since = {}                # keycode -> first time seen held
        self._stop = threading.Event()
        self._thread = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="stuck-modifier-guard")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.wait(timeout=self._poll_s):
            try:
                self.check()
            except Exception as e:
                # The nested server going away mid-session is the usual cause;
                # the injection path reports that loudly on its own.
                logger.debug("XKey: stuck-modifier check on %s failed: %s",
                             self._display_name, e)

    def check(self) -> list:
        """Release every modifier held past the threshold. Returns their names."""
        from Xlib import X as _X, XK as _XK
        from Xlib.ext import xtest as _xtest
        released = []
        with _display_lock:
            try:
                d = _shared_xtest_display(self._display_name)
                if self._codes is None:
                    self._codes = {}
                    for name in _OPERATOR_MODIFIERS:
                        keycode = d.keysym_to_keycode(_XK.string_to_keysym(name))
                        if keycode:
                            self._codes.setdefault(keycode, name)
                keymap = d.query_keymap()
                now = self._clock()
                down = [kc for kc in self._codes if keymap[kc >> 3] & (1 << (kc & 7))]
                for kc in [kc for kc in self._since if kc not in down]:
                    del self._since[kc]
                for kc in down:
                    held_s = now - self._since.setdefault(kc, now)
                    if held_s >= self._after_s:
                        _xtest.fake_input(d, _X.KeyRelease, kc)
                        d.sync()
                        del self._since[kc]
                        released.append((self._codes[kc], held_s))
            except Exception:
                _drop_shared_display()
                raise
        for name, held_s in released:
            logger.info(
                "XKey: released %s on %s — held %.1fs with no release, the "
                "operator's keyboard left the game window (ADR 157)",
                name, self._display_name, held_s)
        return [name for name, _ in released]


# --- Game window grown a frame (ADR 220) --------------------------------------
# The game toggles borderless and framed on Alt+Enter. WindowFrameGuard
# (window_frame_guard.py) sends it here when the window has grown a frame. Alt
# goes down first, so the Return carries Mod1 in its state and
# `should_deliver_hotkey` does not take it for the operator's Enter. The Alt
# release is also the one Wine missed when the frame came from a stuck Alt.
def send_window_mode_toggle(display_name: str) -> None:
    """Press and release Alt+Enter on `display_name` through XTest (ADR 220)."""
    _ensure_xauthority()
    from Xlib import X as _X, XK as _XK
    from Xlib.ext import xtest as _xtest
    with _display_lock:
        try:
            d = _shared_xtest_display(display_name)
            alt = d.keysym_to_keycode(_XK.string_to_keysym("Alt_L"))
            enter = d.keysym_to_keycode(_XK.string_to_keysym("Return"))
            if not alt or not enter:
                raise LookupError(f"no keycode for Alt_L ({alt}) or Return ({enter})")
            sent = []
            try:
                for event_type, keycode in ((_X.KeyPress, alt), (_X.KeyPress, enter),
                                            (_X.KeyRelease, enter)):
                    _xtest.fake_input(d, event_type, keycode)
                    sent.append(keycode)
                    d.sync()
            finally:
                # Alt comes up whatever happened above: a stray Alt left down by
                # wingman is the very fault this exists to undo.
                if alt in sent:
                    _xtest.fake_input(d, _X.KeyRelease, alt)
                    d.sync()
            _note_injected_press(display_name)
            _note_injected_press(display_name)
        except Exception:
            _drop_shared_display()
            raise


# Deaf-listener watchdog (2026-09-26, SAF-001). Wingman's own KeyPress
# injections per display: a listener on a display where wingman pressed keys
# in the last interval must have heard them. Measured: 3 of 21 sessions that
# day had the :3 listener hear 0 presses in every
# one-minute interval, from the start, with nothing in the log to say why, and
# an ENTER typed into the game window was not heard. Xlib's X.KeyPress is 2.
_KEYPRESS = 2
_injected_press_lock = threading.Lock()
_injected_press_counts: "dict[str, int]" = {}
# A listener hearing nothing while wingman pressed at least this many keys on
# its display in the same interval is deaf. A named guess; wingman fires
# about three a second in battle.
_DEAF_MIN_INJECTED = 5


def _note_injected_press(display_name: str) -> None:
    with _injected_press_lock:
        _injected_press_counts[display_name] = _injected_press_counts.get(display_name, 0) + 1


def injected_presses(display_name: str) -> int:
    """KeyPress events wingman has injected on `display_name` so far."""
    with _injected_press_lock:
        return _injected_press_counts.get(display_name, 0)


def _linux_key_event(key: str, event_type) -> None:
    """Inject a single KeyPress or KeyRelease event via XTest.

    Retries once on transient failure, dropping the shared connection in
    between so the retry reconnects: a single failed injection between a press
    and its release would otherwise leave the key logically held in the X
    server for the rest of the session (XTest key state is server-side and does
    not die with this client).
    """
    _ensure_xauthority()
    from Xlib import XK as _XK
    from Xlib.ext import xtest as _xtest
    xk_name = _XKEY_ALIASES.get(key.lower(), key.lower())
    keysym = _XK.string_to_keysym(xk_name)
    if keysym == 0:
        logger.warning("Linux key: unknown keysym for %r", key)
        return
    display_name = _inject_display_name()
    last_err = None
    with _display_lock:
        for attempt in (1, 2):
            try:
                d = _shared_xtest_display(display_name)
                keycode = d.keysym_to_keycode(keysym)
                if keycode == 0:
                    logger.warning("Linux key: no keycode for keysym %d (%r)", keysym, key)
                    return
                _xtest.fake_input(d, event_type, keycode)
                d.sync()
                if event_type in (_KEYPRESS, "KeyPress"):
                    _note_injected_press(display_name)
                return
            except Exception as e:
                last_err = e
                _drop_shared_display()
                if attempt == 1:
                    time.sleep(0.05)
    logger.error("Linux key event for %r failed after retry: %s", key, last_err)


# When the operator last used a display (ADR 260). A session that ends on a failure
# closes the game and relaunches it, which must not happen under the operator's
# hands. On the game's display wingman's own input is recorded beside theirs, and the
# counts cannot separate the two: X repeats a held key, so the listener there hears
# far more presses than wingman sends. So two things count as theirs:
#
# - a key wingman never presses, SAF-001's rule for takeover on that display;
# - a mouse click that does not follow one of wingman's own.
_BUTTONPRESS = 4                # Xlib's X.ButtonPress
# How long after a click of wingman's a recorded click is taken to be that one. A
# recorded press has been measured arriving up to 9.74 s late (2026-08-30).
_CLICK_ECHO_S = 15.0
_own_click_ts: "dict[str, float]" = {}
_operator_input_ts: "dict[str, float]" = {}


def _note_own_click(display_name: str) -> None:
    _own_click_ts[display_name] = time.time()


def operator_input_age_s(display_name: str) -> "float | None":
    """Seconds since the operator last pressed a key or clicked on `display_name`,
    or None when they have not, as far as its listener heard."""
    ts = _operator_input_ts.get(display_name)
    return None if ts is None else max(0.0, time.time() - ts)


def _operator_keycodes(d) -> "frozenset[int]":
    """The keycodes on `d` that only a person presses: every key with a symbol, less
    those wingman injects and the Alt of its window toggle (ADR 220). Its probe key
    has no symbol (_probe_keycode).

    Empty when they cannot be read: this runs while the listener starts, and the
    takeover path (SAF-001) must not fail for a bookkeeping question."""
    try:
        from Xlib import XK as _XK
        first, last = d.display.info.min_keycode, d.display.info.max_keycode
        symbols = d.get_keyboard_mapping(first, last - first + 1)
        bound = {first + i for i, syms in enumerate(symbols) if any(syms)}
        own = {d.keysym_to_keycode(_XK.string_to_keysym(_XKEY_ALIASES.get(k, k)))
               for k in (*_injected_keys, "alt")}
        return frozenset(bound - own)
    except Exception as e:
        logger.warning("XKey: the operator's keys cannot be told from wingman's on this "
                       "display (%s) - only their clicks count as theirs (ADR 260)", e)
        return frozenset()


def _note_if_operator(display_name: str, event, operator_keycodes) -> None:
    """Remember a recorded key or click that cannot be wingman's own."""
    now = time.time()
    if event.type == _KEYPRESS:
        # Wingman's window toggle is Alt and Enter; the modifier travels in the event.
        theirs = (event.detail in operator_keycodes
                  and not getattr(event, "state", 0) & _ALT_MASK)
    else:
        theirs = (event.type == _BUTTONPRESS
                  and now - _own_click_ts.get(display_name, 0.0) > _CLICK_ECHO_S)
    if theirs:
        _operator_input_ts[display_name] = now


# --- text typed at the game (SAF-001.5) -------------------------------------
# Enter is the game's send key and wingman's lobby-manual toggle. Wingman cannot see the
# chat box, but it hears every key, so an Enter that follows typed text is taken for the
# one that sends it. Wingman presses nothing under lobby manual, so what is typed is the
# operator's.
_text_typed_ts: "dict[str, float]" = {}
_BACKSPACE_KEYSYM = 0xff08


def text_typed_at() -> float:
    """When text was last typed at the game's window, by time.time(); 0.0 for never."""
    return _text_typed_ts.get(_inject_display_name(), 0.0)


def _types_text(keysym: int) -> bool:
    """Whether a key puts a character in a text box or takes one out. X keeps 0x20 to
    0xfcff for the characters of its keyboards, and 0x01000100 up for those it names by
    their Unicode number; the cursor, function and modifier keys lie between."""
    return (0x20 <= keysym < 0xfd00 or 0x01000100 <= keysym <= 0x0110ffff
            or keysym == _BACKSPACE_KEYSYM)


def _text_keycodes(d) -> "frozenset[int]":
    """The keycodes on `d` that type text. Empty when they cannot be read, for the
    reason _operator_keycodes gives: every Enter then counts as pressed on its own."""
    try:
        first, last = d.display.info.min_keycode, d.display.info.max_keycode
        symbols = d.get_keyboard_mapping(first, last - first + 1)
        return frozenset(first + i for i, syms in enumerate(symbols)
                         if syms and _types_text(syms[0]))
    except Exception as e:
        logger.warning("XKey: the keys that type text cannot be told on this display (%s) - "
                       "an Enter that sends a chat message ends lobby manual (SAF-001.5)", e)
        return frozenset()


def _note_text(display_name: str, keycode: int, state: int, text_keycodes) -> None:
    """Remember a recorded key that types text. With ctrl or alt down it is a command."""
    if keycode in text_keycodes and not state & _OPERATOR_MOD_MASK:
        _text_typed_ts[display_name] = time.time()


class _XKeyEvent:
    """Minimal keyboard event passed to hotkey callbacks, mirroring keyboard.KeyboardEvent.

    `display` and `state` are wingman's own additions, not part of the
    `keyboard` module's shape. They exist because a delivered hotkey was
    otherwise unattributable: `should_deliver_hotkey` decides from
    (display, key, modifier state) and recorded none of it, so a takeover
    arriving from the nested display (the operator focused the game and pressed
    ENTER) and one arriving from the operator's display (ctrl+alt held) produced
    byte-identical log lines. Two sessions on 2026-09-05 logged ENTER takeovers
    mid-eject that could not be attributed to either source afterwards.

    Callers must read them with getattr(): the Windows `keyboard` fallback
    delivers real KeyboardEvents, which carry neither.
    """
    __slots__ = ("name", "is_injected", "event_type", "display", "state")

    def __init__(self, name: str, is_injected: bool,
                 display: "str | None" = None, state: int = 0) -> None:
        self.name = name
        self.is_injected = is_injected
        self.event_type = "down"
        self.display = display
        self.state = state


# How often a listener reports its tally (see _KeyTally). A named guess.
_TALLY_INTERVAL_S = 60.0
# How long the deaf-listener watchdog waits for the recording to return after
# disabling it, and again after shutting its connection down.
_DEAF_RESTART_WAIT_S = 5.0


def _wake_record_connection(d_rec, display_name: str) -> None:
    """Wake the listener thread blocked reading `d_rec`'s X connection.

    Closing a socket does not wake a thread blocked reading it on Linux, and
    python-xlib's close() flushes first, under the lock that blocked read holds:
    on 2026-10-15 the deaf-listener watchdog's close left the :3
    listener blocked, and the operator's keys on the game window unheard, for 19
    minutes (Code Review 019 CR-019-16). Shutting the socket down does wake the
    reader, without python-xlib's locks; its read then fails, and the loop's
    error path closes the connection and reconnects."""
    sock = getattr(getattr(d_rec, "display", None), "socket", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError as e:
            logger.debug("XKey[%s]: watchdog could not shut the record connection down: %s",
                         display_name, e)


def _restart_recording(display_name: str, iter_done, d_ctrl, d_rec, ctx, deaf_restart) -> None:
    """Stop a deaf recording so the listener loop sets it up again (SAF-001).

    If the blocked recording does not return, shut its connection down: its
    read fails and the loop reconnects on the error (_wake_record_connection).
    """
    deaf_restart.set()
    try:
        d_ctrl.record_disable_context(ctx)
        d_ctrl.flush()
    except Exception as e:
        logger.debug("XKey: watchdog could not disable the record context: %s", e)
    if not iter_done.wait(timeout=_DEAF_RESTART_WAIT_S):
        _wake_record_connection(d_rec, display_name)
        if not iter_done.wait(timeout=_DEAF_RESTART_WAIT_S):
            logger.error(
                "XKey[%s]: the deaf listener did not restart - keys "
                "on %s are not heard (SAF-001 takeover path)",
                display_name, display_name)


# Start-up probe (Anomaly 024). Six sessions from 2026-12-10 to 2026-12-13 had
# the game window's listener deaf from the moment it started, and the watchdog
# above could only tell once wingman pressed keys in battle, 1 to 4 minutes in.
# So a new recording on the injection display is tested with one key press of
# its own. How long the recording may take to report that it started, and then
# to hear the probe: named guesses.
_PROBE_START_WAIT_S = 3.0
_PROBE_HEAR_WAIT_S = 2.0
# Unheard probes in a row before the probe stops restarting the listener for
# the session and leaves it to the battle watchdog: a probe that can never be
# heard must not restart the listener every few seconds forever.
_PROBE_MAX_MISSES = 3
# XRecord's StartOfData reply category (the protocol's value): the server sends
# it once when a context is enabled.
_RECORD_START_OF_DATA = 4


def _probe_keycode(d) -> "int | None":
    """The highest keycode on `d` with no keysym bound, or None.

    Pressing it types nothing and maps to no key the game can bind, yet XRecord
    still records the press. On the nested display that was keycode 248 on
    2026-12-13, one of 18 unbound keycodes.
    """
    first = d.display.info.min_keycode
    last = d.display.info.max_keycode
    mapping = d.get_keyboard_mapping(first, last - first + 1)
    for offset in range(len(mapping) - 1, -1, -1):
        if not any(mapping[offset]):
            return first + offset
    return None


def _send_probe_key(display_name: str) -> "int | None":
    """Press and release an unbound keycode on `display_name` by XTest.

    Returns the keycode, or None when there is none or the injection failed.
    Not counted as a wingman press: the deaf watchdog's count stays wingman's
    own keys.
    """
    _ensure_xauthority()
    from Xlib import X as _X
    from Xlib.ext import xtest as _xtest
    with _display_lock:
        try:
            d = _shared_xtest_display(display_name)
            keycode = _probe_keycode(d)
            if keycode is None:
                logger.warning("XKey[%s]: no unbound keycode for the probe key", display_name)
                return None
            _xtest.fake_input(d, _X.KeyPress, keycode)
            _xtest.fake_input(d, _X.KeyRelease, keycode)
            d.sync()
            return keycode
        except Exception as e:
            _drop_shared_display()
            logger.warning("XKey[%s]: could not send the probe key: %s", display_name, e)
            return None


class _KeyTally:
    """What one hotkey listener has seen since its last report (Cycle 9,
    2026-09-24). Logging only: nothing reads it but the log.

    Why: synthetic `z` and `v` presses to the nested display were ignored twice
    in one day (an earlier trial and an ADR 146 replay run) while four other runs
    acknowledged `z`, and the log could not say whether the listener never
    received the event or received it and dropped it, because it recorded no
    received events at all. On the injection display wingman's own injected keys
    are recorded too (about three a second while it fires), so a listener that is
    alive shows a non-zero `seen` even when nobody presses a hotkey, and a deaf
    one shows zero. It is reported from the stop-watcher thread, not the record
    loop, so it keeps ticking when the record loop stops delivering.
    """

    def __init__(self, display: str, clock=time.time) -> None:
        self.display = display
        self._clock = clock
        self._lock = threading.Lock()
        self._since = clock()
        self._seen = 0
        self._matched = 0
        self._delivered = 0
        self._injected_at_start = injected_presses(display)
        # Set by report(): heard nothing while wingman pressed at least
        # _DEAF_MIN_INJECTED keys on this display in the same interval.
        self.deaf = False

    def note(self, matched: bool, delivered: bool) -> None:
        with self._lock:
            self._seen += 1
            self._matched += bool(matched)
            self._delivered += bool(delivered)

    def report(self) -> str:
        """One line for the interval just ended, and start the next interval.

        Also sets `deaf` (heard nothing while wingman pressed keys here).

        @relation(SAF-001.3, scope=function)
        """
        with self._lock:
            now = self._clock()
            injected_now = injected_presses(self.display)
            injected = injected_now - self._injected_at_start
            line = ("XKey[%s]: %d KeyPress events in the last %.0fs "
                    "(%d matched a registered key, %d delivered; wingman pressed %d)"
                    % (self.display, self._seen, now - self._since,
                       self._matched, self._delivered, injected))
            self.deaf = self._seen == 0 and injected >= _DEAF_MIN_INJECTED
            self._since = now
            self._injected_at_start = injected_now
            self._seen = self._matched = self._delivered = 0
        return line


class _LinuxXTestKeyboard:
    """Drop-in shim for the `keyboard` module on Linux.

    - press / release / press_and_release: XTest injection, no root required.
    - on_press_key / add_hotkey: XGrabKey passive grab on the root window,
      no root required. Works for XWayland windows (including Wine/DXVK games).
      Keys are caught when any XWayland window has focus; native-Wayland windows
      (e.g. VS Code) will not trigger the grab.
    - Callbacks receive an _XKeyEvent with .name and .is_injected matching the
      keyboard.KeyboardEvent interface. XTest-injected events have is_injected=True
      (X11 send_event bit), so maneuver-key takeover logic ignores them correctly.
    """

    def __init__(self) -> None:
        self._pending: dict[str, object] = {}        # key_name -> callback, not yet grabbed
        self._grabbed: dict[int, tuple] = {}          # keycode -> (key_name, callback)
        self._lock = threading.Lock()
        self._stop = threading.Event()

        # ADR 099: one listener per observed display, so the maps are keyed by
        # display name. Used by unhook_all to disable every record context.
        self._contexts: dict = {}   # display name -> (d_ctrl, ctx)
        self._threads: dict = {}    # display name -> Thread
        self._probe_misses: dict = {}  # display name -> unheard probes in a row

    # --- Key injection (transient Display, no shared state) ---

    def press(self, key: str) -> None:
        from Xlib import X as _X
        _linux_key_event(key, _X.KeyPress)

    def release(self, key: str) -> None:
        from Xlib import X as _X
        _linux_key_event(key, _X.KeyRelease)

    def press_and_release(self, key: str) -> None:
        from Xlib import X as _X
        _linux_key_event(key, _X.KeyPress)
        time.sleep(0.05)
        _linux_key_event(key, _X.KeyRelease)

    # --- Hotkey registration ---

    def on_press_key(self, key: str, callback, suppress=False) -> None:  # noqa: ARG002 — `suppress` matches the keyboard module's signature and is passed by keyword
        with self._lock:
            self._pending[key.lower()] = callback
        self._ensure_listener()

    def add_hotkey(self, key: str, callback, *args, **kwargs) -> None:
        self.on_press_key(key, callback)

    def unhook_all(self) -> None:
        self._stop.set()
        # Every hook goes, not only the recording: standby registers Backspace and
        # z next, and a listener that outlives this, or the one started for them,
        # read the old table. On 2026-11-02 a `u` in standby started
        # mission_j20 with no main loop, and it fired into the operator's game
        # every second (ADR 169 named the leak).
        with self._lock:
            self._grabbed.clear()
            self._pending.clear()
        for _disp, (_ctrl, _ctx) in list(self._contexts.items()):
            try:
                _ctrl.record_disable_context(_ctx)
                _ctrl.flush()
            except Exception as e:
                # Shutdown path: the listener thread is a daemon and exits with
                # the process either way, so this is benign — but it is the only
                # evidence that unhook_all did not stop the context cleanly.
                logger.debug("XKey: unhook_all could not disable the record context: %s", e)

    # --- Listener thread ---

    def _ensure_listener(self) -> None:
        names = _observe_display_names()
        if all(t is not None and t.is_alive()
               for t in (self._threads.get(n) for n in names)):
            return
        self._stop.clear()
        for name in names:
            t = self._threads.get(name)
            if t is not None and t.is_alive():
                continue
            t = threading.Thread(
                target=self._listener_loop, args=(name,), daemon=True,
                name=f"XKeyListener{name}",
            )
            self._threads[name] = t
            t.start()
            logger.info("XKey: observing hotkeys on display %r", name)

    def _ended(self, iter_done) -> bool:
        return iter_done.is_set() or self._stop.is_set()

    def _wait_for(self, event, iter_done, timeout: float) -> bool:
        """Wait for `event`, giving up early when the iteration ends or _stop is set."""
        deadline = time.monotonic() + timeout
        while not event.is_set() and not self._ended(iter_done):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            event.wait(timeout=min(0.05, left))
        return event.is_set()

    def _probe_recording(self, display_name: str, iter_done, started, heard) -> "bool | None":
        """Anomaly 024: test a new recording on the injection display with one press.

        Once the recording reports that it started, press a keycode with no
        keysym bound (_send_probe_key) unless a key was already heard, and wait
        for the recording to hear it. True: it heard a key. False: it heard
        nothing, so it is deaf. None: not judged (the operator's display, the
        probe gave up for the session, the key could not be sent, or the
        iteration ended).

        @relation(SAF-001.3, scope=function)
        """
        operator_display = os.environ.get("DISPLAY", ":0").strip()
        if display_name != _injection_display or display_name == operator_display:
            return None
        if self._probe_misses.get(display_name, 0) >= _PROBE_MAX_MISSES:
            return None
        t0 = time.monotonic()
        recording = self._wait_for(started, iter_done, _PROBE_START_WAIT_S)
        keycode = None
        if not heard.is_set() and not self._ended(iter_done):
            keycode = _send_probe_key(display_name)
            if keycode is None:
                return None
            self._wait_for(heard, iter_done, _PROBE_HEAR_WAIT_S)
        if self._ended(iter_done):
            return None
        if heard.is_set():
            self._probe_misses[display_name] = 0
            logger.info("XKey[%s]: heard %s %.1fs after the recording was set up - the "
                        "listener hears keys (SAF-001.3, Anomaly 024)", display_name,
                        "a key before the probe" if keycode is None
                        else f"its probe key (keycode {keycode})",
                        time.monotonic() - t0)
            return True
        misses = self._probe_misses.get(display_name, 0) + 1
        self._probe_misses[display_name] = misses
        logger.warning("XKey[%s]: did not hear its probe key (keycode %d) within %.0fs; the "
                       "recording %s - the listener is deaf; restarting it (SAF-001 takeover "
                       "path, Anomaly 024, probe miss %d of %d)", display_name, keycode,
                       _PROBE_HEAR_WAIT_S,
                       "had started" if recording else "never reported starting",
                       misses, _PROBE_MAX_MISSES)
        if misses >= _PROBE_MAX_MISSES:
            logger.error("XKey[%s]: %d probe keys in a row went unheard - no more probe "
                         "restarts this session; the battle watchdog still runs "
                         "(SAF-001 takeover path)", display_name, misses)
        return False

    def _watch_recording(self, display_name: str, *, iter_done, d_ctrl, d_rec, ctx,
                         tally, deaf_restart, started, heard) -> None:
        """One recording's watcher, on its own thread.

        Probes the recording when it starts (_probe_recording), reports its
        tally each interval, restarts it when it is deaf, and disables it when
        _stop is set (e.g. on abnormal exit where cleanup() never runs). It
        exits without acting once its iteration has ended (e.g. a reconnect
        after a transient error), so it never touches the next iteration's
        recording.

        @relation(SAF-001.3, scope=function)
        """
        next_report = time.time() + _TALLY_INTERVAL_S
        if self._probe_recording(display_name, iter_done, started, heard) is False:
            _restart_recording(display_name, iter_done, d_ctrl, d_rec, ctx, deaf_restart)
            return
        while not self._stop.is_set() and not iter_done.is_set():
            if self._stop.wait(timeout=0.5):
                break
            if time.time() >= next_report:
                logger.debug("%s", tally.report())
                next_report += _TALLY_INTERVAL_S
                if tally.deaf:
                    # Deaf-listener watchdog (SAF-001): restart the recording
                    # rather than trust a listener that heard none of wingman's
                    # own presses.
                    logger.warning(
                        "XKey[%s]: heard no key presses in the last %.0fs "
                        "while wingman pressed keys there - the listener is "
                        "deaf; restarting it (SAF-001 takeover path)",
                        display_name, _TALLY_INTERVAL_S)
                    _restart_recording(display_name, iter_done, d_ctrl, d_rec, ctx,
                                       deaf_restart)
                    return
        if iter_done.is_set() and not self._stop.is_set():
            return
        try:
            d_ctrl.record_disable_context(ctx)
            d_ctrl.flush()
        except Exception as e:
            logger.debug("XKey: stop-watcher could not disable the record context: %s", e)

    def _listener_loop(self, display_name: str) -> None:
        """Observe keyboard events via XRecord without consuming them.

        XGrabKey was ruled out because it prevents grabbed keys from reaching the
        game window. XRecord delivers events to our handler non-destructively —
        the game still receives every keystroke.

        XRecord requires two display connections:
          d_rec  — creates the context + calls record_enable_context (blocks)
          d_ctrl — calls record_disable_context to stop d_rec (stored for unhook_all)

        The outer loop retries on transient display errors (e.g. XWayland dropping
        the connection), and restarts the recording when the deaf-listener
        watchdog finds it heard none of wingman's own presses. It exits only when
        _stop is set (via unhook_all).

        @relation(SAF-001.3, scope=function)
        """
        reconnect_attempts = 0
        while not self._stop.is_set():
            _ensure_xauthority()
            d_rec = None
            d_ctrl = None
            iter_done = threading.Event()  # wakes _stop_watcher when this iteration ends, so it can't outlive its Display connections
            # Set by the deaf-listener watchdog; read by the error path below too.
            deaf_restart = threading.Event()
            try:
                from Xlib import display as _xdisplay, X as _X, XK as _XK
                from Xlib.ext import record as _record
                from Xlib.protocol import rq as _rq

                # display_name is this listener's own display, passed in by
                # _ensure_listener - NOT read from the environment, which would
                # collapse every listener onto the operator's display.

                # Resolve keycodes for pending registrations. On reconnect, _pending is
                # empty but _grabbed still holds previously resolved keycodes, which are
                # stable across reconnects to the same X server.
                d_setup = _xdisplay.Display(display_name)
                with self._lock:
                    snapshot = dict(self._pending)
                    self._pending.clear()
                for key_name, callback in snapshot.items():
                    xk_name = _XKEY_ALIASES.get(key_name, key_name)
                    keysym = _XK.string_to_keysym(xk_name)
                    if not keysym:
                        logger.warning("XKey: unknown keysym for %r", key_name)
                        continue
                    keycode = d_setup.keysym_to_keycode(keysym)
                    if not keycode:
                        logger.warning("XKey: no keycode for %r", key_name)
                        continue
                    self._grabbed[keycode] = (key_name, callback)
                    logger.debug("XKey: registered %r (keycode=%d)", key_name, keycode)
                operator_keycodes = _operator_keycodes(d_setup)      # ADR 260
                text_keycodes = _text_keycodes(d_setup)              # SAF-001.5
                d_setup.close()

                # d_rec: owns the recording context (create + enable, blocks)
                # d_ctrl: used only to disable the context (stored for unhook_all)
                d_rec = _xdisplay.Display(display_name)
                d_ctrl = _xdisplay.Display(display_name)

                ctx = d_rec.record_create_context(
                    0,
                    [_record.AllClients],
                    [{
                        "core_requests": (0, 0),
                        "core_replies": (0, 0),
                        "ext_requests": (0, 0, 0, 0),
                        "ext_replies": (0, 0, 0, 0),
                        "delivered_events": (0, 0),
                        # One range each: KeyRelease lies between the two (ADR 260).
                        "device_events": (kind, kind),
                        "errors": (0, 0),
                        "client_started": False,
                        "client_died": False,
                    } for kind in (_KEYPRESS, _BUTTONPRESS)],
                )

                self._contexts[display_name] = (d_ctrl, ctx)

                # Watcher: unblocks record_enable_context when _stop is set (e.g. on
                # abnormal exit where cleanup() never runs), or exits without acting
                # once this iteration has already ended (e.g. a reconnect after a
                # transient error) so it doesn't linger holding a stale Display.
                # Loop variables are bound as defaults, not captured. This thread
                # can outlive its iteration (the reconnect path sets iter_done
                # and sleeps 3 s before rebinding), and a late-bound closure
                # would then read the NEXT iteration's Event and Display: the
                # iter_done guard below would test a fresh, unset Event and the
                # watcher would go on to disable the *live* record context,
                # silently killing hotkeys — and with them the SAF-001 manual
                # takeover path. Found by ruff B023 (Research 006).
                tally = _KeyTally(display_name)
                started = threading.Event()  # the server's StartOfData: recording is on
                heard = threading.Event()    # any KeyPress recorded (Anomaly 024 probe)

                def _stop_watcher(iter_done=iter_done, d_ctrl=d_ctrl, d_rec=d_rec, ctx=ctx,
                                  tally=tally, deaf_restart=deaf_restart,
                                  started=started, heard=heard):
                    self._watch_recording(
                        display_name, iter_done=iter_done, d_ctrl=d_ctrl, d_rec=d_rec,
                        ctx=ctx, tally=tally, deaf_restart=deaf_restart,
                        started=started, heard=heard)

                threading.Thread(target=_stop_watcher, daemon=True, name="XKeyListener-stop").start()

                _ef = _rq.EventField(None)

                # Same binding discipline as _stop_watcher. This one is consumed
                # synchronously by record_enable_context below, so it cannot
                # actually outlive the iteration — bound explicitly anyway so the
                # rule holds for every closure in this loop rather than relying on
                # a call-ordering argument that a later edit could invalidate.
                def _record_handler(reply, _ef=_ef, d_rec=d_rec, display_name=display_name,
                                    tally=tally, started=started, heard=heard,
                                    operator_keycodes=operator_keycodes,
                                    text_keycodes=text_keycodes):
                    if reply.category != _record.FromServer:
                        if reply.category == _RECORD_START_OF_DATA:
                            started.set()
                        return
                    data = reply.data
                    while len(data) >= 32:
                        event, data = _ef.parse_binary_value(
                            data, d_rec.display, None, None
                        )
                        _note_if_operator(display_name, event, operator_keycodes)
                        if event.type != _X.KeyPress:
                            continue
                        heard.set()
                        state = getattr(event, "state", 0)
                        _note_text(display_name, event.detail, state, text_keycodes)
                        # Pick up any keys registered after the loop started
                        with self._lock:
                            new = dict(self._pending)
                            self._pending.clear()
                        if new:
                            d_tmp = _xdisplay.Display(display_name)
                            for kn, cb in new.items():
                                xkn = _XKEY_ALIASES.get(kn, kn)
                                ks = _XK.string_to_keysym(xkn)
                                kc = d_tmp.keysym_to_keycode(ks) if ks else 0
                                if kc:
                                    self._grabbed[kc] = (kn, cb)
                                    logger.debug("XKey: registered %r (keycode=%d)", kn, kc)
                            d_tmp.close()

                        entry = self._grabbed.get(event.detail)
                        if not entry:
                            tally.note(False, False)
                            continue
                        key_name, cb = entry
                        if not should_deliver_hotkey(display_name, key_name, state):
                            tally.note(True, False)
                            # Wingman's own injected keys are filtered on every
                            # press by design; a registered key that is NOT one of
                            # them and was still dropped is the case worth a line.
                            if key_name.lower() not in _injected_keys:
                                logger.debug("XKey: %r on %s not delivered (state=%#x)",
                                             key_name, display_name, state)
                            continue
                        tally.note(True, True)
                        ev_obj = _XKeyEvent(name=key_name,
                                            is_injected=bool(event.send_event),
                                            display=display_name, state=state)
                        try:
                            cb(ev_obj)
                        except Exception as exc:
                            logger.error("XKey callback error for %r: %s", key_name, exc)

                if reconnect_attempts:
                    logger.info("XKey: display reconnected after %d attempt(s) — hotkeys active again", reconnect_attempts)
                    reconnect_attempts = 0

                # Blocks until record_disable_context is called (from unhook_all,
                # or from the deaf-listener watchdog)
                d_rec.record_enable_context(ctx, _record_handler)
                d_rec.record_free_context(ctx)
                d_rec.close()
                d_ctrl.close()
                self._contexts.pop(display_name, None)
                iter_done.set()
                if deaf_restart.is_set() and not self._stop.is_set():
                    logger.info("XKey: restarting the %s listener after the deaf watchdog",
                                display_name)
                    continue
                break  # clean exit: _stop was set via unhook_all
            except Exception as e:
                # A teardown we asked for is not a failure. See the note by
                # expect_display_close above.
                _expected = close_is_expected(display_name)
                if _expected:
                    logger.info("XKey: %s closed as expected — listener stopping",
                                display_name)
                elif deaf_restart.is_set() and not self._stop.is_set():
                    # The watchdog shut this recording's connection down.
                    logger.info("XKey: restarting the %s listener after the deaf watchdog "
                                "(its recording was shut down: %s)", display_name, e)
                else:
                    logger.error("XKey listener thread died: %s", e)
                iter_done.set()  # let this iteration's _stop_watcher exit instead of leaking
                for d_name, d in (("d_rec", d_rec), ("d_ctrl", d_ctrl)):
                    if d is not None:
                        try:
                            d.close()
                        except Exception as close_err:
                            logger.debug("XKey: %s.close() failed during reconnect: %s",
                                         d_name, close_err)
                self._contexts.pop(display_name, None)
                if _expected:
                    break       # the display is gone because we closed it
                if not self._stop.is_set():
                    reconnect_attempts += 1
                    logger.info("XKey: reconnecting display in 3s (attempt %d)", reconnect_attempts)
                    self._stop.wait(timeout=3.0)


def maybe_install_linux_keyboard(fallback):
    """Return the XTest shim on Linux, or `fallback` (the `keyboard` module) elsewhere.

    Called on **every** platform — on Windows it returns `fallback` untouched and
    never instantiates the shim, which is why importing this module there costs
    nothing (see invariant 2 in the module docstring).

    Callers keep the result in their own module-level `keyboard_module` name so
    tests can monkeypatch it per-module; this function only decides which
    implementation that name starts out holding.
    """
    if sys.platform != "win32":
        logger.debug("Controller: using XTest keyboard shim (no root required)")
        return _LinuxXTestKeyboard()
    return fallback
