# shellcheck shell=sh
# gate-display.sh — run a gate lane on a private Xvfb display (ADR 153).
#
# Sourced, not executed, by the Makefile's ADR 044/045 lane recipes:
#
#   . scripts/gate-display.sh; \
#   <commands that need a display>
#
# Starts Xvfb on a free display number from :100 up, points every display consumer at it
# (DISPLAY for injection, capture, the presenter and hotkey observation;
# XDG_SESSION_TYPE=x11 so Capture picks mss rather than the PipeWire portal),
# and stops it when the recipe's shell exits.
#
# Why: GNOME 50 (Ubuntu 26.04) starts the session's Xwayland with
# -enable-ei-portal, so every X client that injects through XTest on :0 raises
# a "Remote Desktop — Allow remote interaction" dialog, one per X connection
# and never remembered. The lanes' clicks and keys used to land on :0. Xvfb has
# no portal, and the gates no longer take over the operator's screen.
#
# No-op off Linux, and when WINGMAN_GATE_DISPLAY is already set (a nested make,
# or WINGMAN_GATE_DISPLAY=real to drive the session display on purpose).
#
# Xvfb gets no -auth, like the nested Xwayland in scripts/nested-display.py:
# input_linux copies the session's cookie for whatever DISPLAY is, and a server
# without authorization accepts local clients regardless.

if [ -z "${WINGMAN_GATE_DISPLAY:-}" ] && [ "$(uname -s)" = "Linux" ]; then
    if ! command -v Xvfb >/dev/null 2>&1; then
        echo "ERROR: Xvfb is not installed. The gate lanes run on a private display" \
             "(ADR 153); run: make upgrade-linux" >&2
        exit 1
    fi
    _gate_fd_file="$(mktemp)"
    _gate_xvfb_pid=
    _gate_cleanup() {
        [ -n "$_gate_xvfb_pid" ] && kill "$_gate_xvfb_pid" 2>/dev/null
        rm -f "$_gate_fd_file"
    }
    trap _gate_cleanup EXIT
    trap '_gate_cleanup; exit 130' INT TERM
    # Numbers from 100 up, never the lowest free one (bare -displayfd): with
    # :0-:2 taken, a bare -displayfd Xvfb took :3 whenever the nested Xwayland
    # (ADR 099, nested.display) was down, and `make r` then refused to start.
    # A number another server takes between the check and the start makes
    # Xvfb exit at once; the loop moves to the next one.
    _gate_num=100
    while :; do
        if [ "$_gate_num" -ge 200 ]; then
            echo "ERROR: no free X display between :100 and :199 for Xvfb" >&2
            exit 1
        fi
        if [ -e "/tmp/.X11-unix/X$_gate_num" ] || [ -e "/tmp/.X$_gate_num-lock" ]; then
            _gate_num=$((_gate_num + 1))
            continue
        fi
        : >"$_gate_fd_file"
        # 1920x1200 matches region in wingman/config.yaml, which the presenter
        # fills and the capture is pinned to; the Dockerfile's xvfb-run uses
        # the same size for the same reason. Keep them in step.
        Xvfb ":$_gate_num" -displayfd 3 -nolisten tcp -screen 0 1920x1200x24 \
            3>"$_gate_fd_file" >/dev/null 2>&1 &
        _gate_xvfb_pid=$!
        # Xvfb writes its display number to the fd once it accepts connections.
        _gate_tries=0
        while [ ! -s "$_gate_fd_file" ] && kill -0 "$_gate_xvfb_pid" 2>/dev/null; do
            if [ "$_gate_tries" -ge 100 ]; then
                echo "ERROR: Xvfb did not start within 10s" >&2
                exit 1
            fi
            sleep 0.1
            _gate_tries=$((_gate_tries + 1))
        done
        [ -s "$_gate_fd_file" ] && break
        _gate_xvfb_pid=
        _gate_num=$((_gate_num + 1))
    done
    WINGMAN_GATE_DISPLAY=":$(head -n 1 "$_gate_fd_file")"
    DISPLAY="$WINGMAN_GATE_DISPLAY"
    XDG_SESSION_TYPE=x11
    export WINGMAN_GATE_DISPLAY DISPLAY XDG_SESSION_TYPE
    unset WAYLAND_DISPLAY
    echo "Gate display: private Xvfb on $DISPLAY (ADR 153)"
fi
