"""Presses the launcher window's buttons and prints what they opened, as JSON lines. Run by
test_launcher_window.py on a private display. Given another first argument it is the stand-in for
session-ctl.py, so no machine is asked and nothing starts."""

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOSTS = ["veda", "impulse"]
WIDE = "  pursuit    4 engagements   any lock 4 (100%)   locked scans 227/445 (51%)   " + "x" * 40


def say(answer):
    print(json.dumps(answer), flush=True)


def stand_in(command, *rest):
    """What session-ctl.py would print. The flying session changes every 0.2 s."""
    if command == "plan":
        say({"here": "veda", "hosts": HOSTS, "pilots": ["r", "r1", "r2", "r3", "r4"], "teams": [
            {"name": name, "problem": None, "seats": [{"target": "r", "host": "veda"},
                                                      {"target": "r3", "host": "impulse"}]}
            for name in ("alpha", "bravo", "charlie", "delta", "epsilon", "foxtrot")]})
    elif command == "watch":
        say({"host": "impulse", "state": "free"})
        for n in range(1, 1000):
            say({"host": "veda", "state": "flying", "target": "r4", "team": None, "since": 1.0,
                 "session": {"phase": "active", "round": n, "state": "GAME_BATTLE",
                             "jet": "F/A-18F SUPER HORNET"}})
            time.sleep(0.2)
    elif command == "log":
        for n in range(2300):
            print(f"2026-12-25 21:00:00,000 [INFO] \x1b[96mline {n}\x1b[0m", flush=n == 2299)
        time.sleep(60)
    elif rest[:1] == ("session-report",):
        print("SESSION REPORT\n" + "\n".join([WIDE] * 60))
    elif rest[:1] == ("preflight",):
        print("[FAIL] rrsync   missing\n[PASS] others   fine")
        return 1
    elif command == "settings":
        toggled = Path(os.environ["XDG_RUNTIME_DIR"], "toggled").exists()
        nothing = {"commits": [], "files": []}
        code = {"number": "1.10.0", "commit": "952df88", "at": 1.0, "subject": "aim & <fire>",
                "sent": None, "differ": 0, "behind": nothing, "ahead": nothing,
                "waiting": {"at": None, "files": []}, "changed": ["wingman/a.py"], "refused": False, "unflown": ["wingman/a.py"]}
        say({"host": "impulse", "settings": None, "version": {
            **code, "differ": 2, "unflown": None,
            "behind": {"commits": ["aim & <fire>", "gun"], "files": ["wingman/a.py", "Makefile"]}}})
        say({"host": "veda", "settings": {"rounds": 30, "invite": not toggled, "hud": False},
             "version": code})
    elif rest[:1] == ("invite",):
        Path(os.environ["XDG_RUNTIME_DIR"], "toggled").touch()
        print("Party invites: REJECT")
    elif command == "finish":
        say({"host": "veda", "ok": False, "error": "the machine does not answer"})
        return 1
    return 0


def drive():
    spec = importlib.util.spec_from_file_location("launcher", REPO / "scripts" / "launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    from gi.repository import GLib, Graphene, Gtk
    app = launcher.Launcher()

    def under(widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from under(child)
            child = child.get_next_sibling()

    def says(widget):
        return next((w.get_label() for w in under(widget)
                     if isinstance(w, Gtk.Label) and w.get_label()
                     and not w.has_css_class("value")), None)

    def buttons(root):
        return {says(b): b for b in reversed(list(under(root)))
                if isinstance(b, Gtk.Button) and says(b)}

    def place(widget):
        found, at = widget.compute_point(app.window, Graphene.Point())
        return [found, round(at.x), round(at.y)]

    def press(label):
        buttons(app.window)[label].emit("clicked")

    def opened():
        return next((w for w in app.get_windows() if isinstance(w, launcher.TextWindow)), None)

    def steps():
        """Each `yield` is waited for: a condition that must become true."""
        yield lambda: app.window and "Session report" in buttons(app.window) and app.model.states["veda"]
        side, kept = app.scroll.get_vadjustment(), buttons(app.window)["Preflight"]
        yield lambda: side.get_page_size() > 0 and kept.get_width() > 0
        before, flying = place(kept), app.model.states
        app.model.states = {host: {"state": "free"} for host in HOSTS}
        app.draw()                       # at once: the next line of the watch brings veda back
        idle = "Finish round" not in buttons(app.window)
        yield lambda: True
        app.failure = ("Finish round failed", "veda: the machine does not answer")
        app.model.states = flying
        app.draw()
        yield lambda: (b := buttons(app.window).get("Finish round")) and b.get_height() > 0
        say({"step": "the window", "idle": idle, "needs": side.get_upper(), "has": side.get_page_size(),
             "before": before, "after": place(kept), "colours": {
                 name: sorted(b.get_css_classes()) for name, b in buttons(app.window).items()},
             "missing icons": [t.icon for t in launcher.launcher_model.TOOLS
                               if not Gtk.IconTheme.get_for_display(app.window.get_display())
                               .has_icon(f"{t.icon}-symbolic")]})
        app.failure = None
        app.draw()

        def values():
            return {action: value.get_label() for action, (_, value) in app.values.items()}
        yield lambda: values()["invite"] == "On" and "impulse" in app.model.versions
        machine = list(under(app.places["machine"]))
        say({"step": "versions", "row": app.told["host:veda"].get_label(), "shown": [
            (w.get_label(), w.get_css_classes()[-1]) for w in machine
            if isinstance(w, Gtk.Label) and w.has_css_class("version")],
            "hints": [w.get_tooltip_text() for w in machine if w.get_tooltip_text()]})
        shown, button = [values()], buttons(app.window)["Invites"]
        press("Invites")
        yield lambda: values()["invite"] == "Off"
        shown.append(values())
        same = buttons(app.window)["Invites"] is button
        for host in ("impulse", "veda"):         # at once: no other change may come to draw them
            app.pilot_host = host
            app.draw()
            shown.append(values())
        say({"step": "settings", "shown": shown, "same button": same,
             "hint": app.values["invite"][0].get_tooltip_text()})

        app.window.set_default_size(560, 600)
        yield lambda: app.window.get_width() < 600 and side.get_upper() > side.get_page_size() + 100
        # GTK drops the focus when the columns become one, and places it again some frames later.
        seen = []
        yield lambda: seen.append(app.window.get_focus()) or (
            len(seen) > 20 and seen[-1] is not None and len(set(map(id, seen[-20:]))) == 1)
        side.set_value(100)
        held = buttons(app.window)["Finish round"]
        held.grab_focus()
        had = app.window.get_focus() is held
        side.set_value(100)
        drawn = app.model.states["veda"]["session"]["round"]
        yield lambda: app.model.states["veda"]["session"]["round"] >= drawn + 3
        say({"step": "redraws", "scroll": side.get_value(), "width": app.window.get_width(),
             "same button": buttons(app.window)["Finish round"] is held,
             "focus kept": had and app.window.get_focus() is held,
             "text": app.told["host:veda"].get_label(), "round": drawn + 3})

        press("Session report")
        yield lambda: opened() and opened().command is None and opened().get_width() > 0
        report = opened()
        yield lambda: report.scroll.get_vadjustment().get_upper() > 900
        say({"step": "report", "width": report.get_width(), "height": report.get_height(),
             "says": report.heading.get_subtitle(), "lines": report.text.get_line_count(),
             "scroll": report.scroll.get_vadjustment().get_value(),
             "selected": report.text.get_has_selection(), "monospace": report.view.get_monospace()})
        report.close()

        press("Preflight")
        yield lambda: opened() and opened().command is None
        say({"step": "a failing report", "says": opened().heading.get_subtitle(),
             "text": opened().said()})
        opened().close()

        press("Live log")
        yield lambda: opened() and "line 2299" in opened().said()
        log = opened()
        end = log.scroll.get_vadjustment()
        yield lambda: end.get_value() > 0 and end.get_value() + end.get_page_size() >= end.get_upper()
        say({"step": "log", "lines": log.text.get_line_count(), "text": log.said()[-60:],
             "title bar": any(isinstance(w, Gtk.WindowControls) for w in under(log))})
        log.close()

        press("Details")
        yield app.window.get_visible_dialog
        dialog = app.window.get_visible_dialog()
        say({"step": "a blocked team", "buttons": sorted(buttons(dialog)), "text": [
            w.get_label() for w in under(dialog) if isinstance(w, Gtk.Label)]})
        dialog.close()

        seats = [(host, "finish") for host in HOSTS]
        app._details(launcher.launcher_model.Row(
            "team:alpha", "Team Alpha", "", "flying", "finish", tuple(HOSTS), tuple(seats)))
        yield lambda: app.window.get_visible_dialog() not in (None, dialog)
        dialog = app.window.get_visible_dialog()
        last = [b for b in under(dialog) if isinstance(b, Gtk.Button) and says(b)][-1]
        yield lambda: last.get_height() > 0
        page = dialog.get_child()
        found, at = last.compute_point(page, Graphene.Point())
        say({"step": "a flying team", "buttons": sum(says(b) == "Finish round" for b in under(dialog)
                                                     if isinstance(b, Gtk.Button)),
             "last ends": at.y + last.get_height(), "height": page.get_height()})
        dialog.close()

        pressed = buttons(app.window)["Finish round"]
        pressed.emit("clicked")
        at_once = [pressed.get_label(), pressed.get_sensitive()]
        yield lambda: app.failure
        again = buttons(app.window)["Finish round"]
        say({"step": "a finish that failed", "says": app.failure, "at once": at_once,
             "can be pressed again": again is not pressed and again.get_sensitive()})

        asked, app.ask_settings = [], lambda host=None: asked.append(host)
        for host, state in (("impulse", "starting"), ("impulse", "free"), ("veda", "starting")):
            app._state(json.dumps({"host": host, "state": state, "target": "r4"}))
        say({"step": "a start", "asked": asked})

    running, waiting, since = steps(), [lambda: True], [time.monotonic()]

    def step():
        if waiting[0]():
            since[0] = time.monotonic()
            try:
                waiting[0] = next(running)
            except StopIteration:
                app.quit()
                return GLib.SOURCE_REMOVE
        elif time.monotonic() - since[0] > 10:
            print(f"Traceback: stuck at line {running.gi_frame.f_lineno}", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    GLib.timeout_add(50, step)
    app.run(["launcher"])


if __name__ == "__main__":
    if sys.argv[1:]:
        sys.exit(stand_in(*sys.argv[1:]))
    os.environ["WINGMAN_SESSION_CTL"] = __file__
    drive()
