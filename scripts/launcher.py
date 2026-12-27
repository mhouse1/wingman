"""Design 024: the Wingman window. One icon starts every team and pilot, shows what flies on each
machine, and says why something cannot start.

    launcher.py                 open the window, or bring the open one to the front
    launcher.py --start alpha   start it without a window; the window opens if it is refused

GTK only, and no decision: `scripts/session-ctl.py` does the work and `wingman/launcher_model.py`
says what to show. The window owns nothing, so closing it changes nothing for a session.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# The software renderer: the graphics card is the game's (Design 024, "Keeping it light").
os.environ.setdefault("GSK_RENDERER", "cairo")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import launcher_model, launcher_theme, machine_state  # noqa: E402

APP_ID = "org.wingman.Launcher"
# A stand-in for the control script, so the window can be tried with no fleet behind it.
CTL = os.environ.get("WINGMAN_SESSION_CTL") or str(REPO / "scripts" / "session-ctl.py")
RECHECK_AFTER_S = 30                 # coming back to the window asks again after this long
MARKS = {"flying": ("media-playback-start-symbolic", "success"),
         "starting": ("content-loading-symbolic", "accent"),
         "busy": ("media-playback-pause-symbolic", "quiet-text"),
         "warning": ("dialog-warning-symbolic", "warning")}
# What each action is called, its colour in launcher_theme, and what its button says once pressed.
ACTIONS = {"finish": ("Finish round", "finish", "Finishing…"),
           "carry-on": ("Carry on", "back", "Carrying on…"), "stop-now": ("Stop now", "stop", "")}
PRESSED_S = 6                        # by then the watch has told what the press did
NO_PLAN = {"here": "this machine", "hosts": [], "teams": [], "pilots": []}
MAIN_SIZE, TEXT_SIZE, DIALOG_WIDTH = (1040, 780), (1100, 760), 560
ONE_COLUMN = "max-width: 900px"      # a narrower window puts the two columns below each other
LOG_LINES = 2000


class Command:
    """One run of the control script; its lines come back on the main loop."""

    def __init__(self, args, on_line, on_end=None):
        self.on_line, self.on_end = on_line, on_end
        self.proc = Gio.Subprocess.new(
            [sys.executable, CTL, *args],
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
        self.stream = Gio.DataInputStream.new(self.proc.get_stdout_pipe())
        self._next()

    def _next(self):
        self.stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._read)

    def _read(self, stream, result):
        try:
            # The utf8 one: at the end it gives None, where read_line_finish gives an empty line.
            line, _ = stream.read_line_finish_utf8(result)
        except GLib.Error:                # a line that is not UTF-8 ends the reading too
            line = None
        if line is None:
            self.proc.wait_async(None, self._ended)
            return
        self.on_line(line)
        self._next()

    def _ended(self, proc, result):
        proc.wait_finish(result)
        if self.on_end:
            self.on_end(proc.get_exit_status() if proc.get_if_exited() else 1)

    def stop(self):
        self.on_line, self.on_end = (lambda _line: None), None
        self.proc.send_signal(15)


def as_json(line):
    try:
        found = json.loads(line)
        return found if isinstance(found, dict) else None
    except ValueError:
        return None


def text_label(text, **props):
    """Text to read and to copy from. A selectable label selects all of itself when the focus
    lands on it, so the focus passes it by."""
    return Gtk.Label(label=text, wrap=True, selectable=True, focusable=False, xalign=0,
                     wrap_mode=Pango.WrapMode.WORD_CHAR, **props)


def styled(widget, *classes):
    for name in classes:
        widget.add_css_class(name)
    return widget


def button_of(label, look, clicked, **props):
    button = styled(Gtk.Button(label=label, valign=Gtk.Align.CENTER, **props), look)
    button.connect("clicked", clicked)
    return button


def chip(pilot):
    """A pilot's name in its colour; hollow for a seat that does not fly."""
    label = Gtk.Label(label=pilot.label, valign=Gtk.Align.CENTER, tooltip_text=" ".join(
        (pilot.label, "on" if pilot.up else "is not flying on", pilot.host)))
    return styled(label, "chip", pilot.target, *([] if pilot.up else ["out"]))


def panel(title=""):
    """A titled card, after anacondaapp's RobotPanel."""
    box = styled(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10), "panel")
    if title:
        box.append(styled(Gtk.Label(label=title, xalign=0), "panel-title"))
    return box


def shapes(rows):
    """The rows without their texts, which change every few seconds and need no new buttons."""
    return [row._replace(subtitle="", seats=(), details=("",) if row.details else ())
            for row in rows]


def sized(window, size):
    """`window` at `size`, or as much of it as the smallest screen has room for."""
    screens = [m.get_geometry() for m in Gdk.Display.get_default().get_monitors()]
    window.set_default_size(*(launcher_model.fitted(want, room) for want, room in zip(
        size, (min((s.width for s in screens), default=0),
               min((s.height for s in screens), default=0)), strict=True)))


class TextWindow(Adw.ApplicationWindow):
    """A tool's output or a log in a window of its own, in a fixed-width face so that columns line
    up, with a button that copies it. `follow` keeps the end in view until it is scrolled away
    from; a report stays at its top."""

    def __init__(self, app, title, doing, follow=False):
        super().__init__(application=app, title=title)
        sized(self, TEXT_SIZE)
        self.follow, self.command = follow, None
        self.view = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                 left_margin=12, right_margin=12, top_margin=12, bottom_margin=12,
                                 wrap_mode=Gtk.WrapMode.NONE if follow else Gtk.WrapMode.WORD_CHAR)
        self.text = self.view.get_buffer()
        for name, hue in launcher_theme.TONES.items():
            self.text.create_tag(name, foreground=hue)
        self.scroll = Gtk.ScrolledWindow(child=self.view, vexpand=True, hexpand=True)
        self.heading = Adw.WindowTitle(title=title, subtitle=doing)
        self.busy = Gtk.Spinner(spinning=True, visible=not follow)
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy all of it")
        copy.connect("clicked", lambda _b: self.get_clipboard().set(self.said()))
        header = Adw.HeaderBar(title_widget=self.heading)
        header.pack_start(copy)
        header.pack_start(self.busy)
        page = Adw.ToolbarView(content=self.scroll)
        page.add_top_bar(header)
        self.set_content(page)
        self.connect("close-request", self._closed)
        self.present()

    def said(self):
        return self.text.get_text(self.text.get_start_iter(), self.text.get_end_iter(), False)

    def run(self, args):
        self.command = Command(args, self.add, self.ended)

    def add(self, line):
        side = self.scroll.get_vadjustment()
        at_end = side.get_value() + side.get_page_size() >= side.get_upper() - 40
        line = launcher_model.plain(line)
        tone = launcher_model.tone(line)
        self.text.insert_with_tags_by_name(self.text.get_end_iter(), line + "\n",
                                           *([tone] if tone else []))
        extra = self.text.get_line_count() - LOG_LINES
        if self.follow and extra > 0:
            self.text.delete(self.text.get_start_iter(), self.text.get_iter_at_line(extra)[1])
        if self.follow and at_end:
            GLib.idle_add(lambda: side.set_value(side.get_upper()) or GLib.SOURCE_REMOVE)

    def ended(self, status):
        self.command = None
        self.busy.set_visible(False)
        self.busy.set_spinning(False)
        self.heading.set_subtitle("The log has ended" if self.follow else
                                  "Done" if status == 0 else f"Found a problem (exit {status})")
        if not self.said().strip():
            self.add("It printed nothing.")

    def _closed(self, _window):
        if self.command:
            self.command.stop()
        return False


class Launcher(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("start", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             "Start a team or a pilot without opening the window", "TARGET")
        self.model = launcher_model.Model(NO_PLAN)
        self.window = self.watch = None
        self.error, self.failure = "", None     # asking the machines; the last control: (title, why)
        self.shown, self.pilot_host, self.asked_at = {}, None, 0.0
        self.rows, self.told = {}, {}           # by a row's key: the row as it is now, its text
        self.values = {}                        # by a setting's action: its button, its value

    def do_startup(self):
        Adw.Application.do_startup(self)
        # The palette is dark only, whatever the desktop is.
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        look = Gtk.CssProvider()
        look.connect("parsing-error", lambda _p, where, error: print(
            f"launcher_theme: {where.to_string()}: {error.message}", file=sys.stderr, flush=True))
        look.load_from_string(launcher_theme.css())
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), look,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    # -- opening --

    def do_command_line(self, line):
        target = line.get_options_dict().lookup_value("start", GLib.VariantType("s"))
        if target is None:
            self.activate()
        elif target.get_string() in (*machine_state.TEAM_TARGETS, *machine_state.TARGETS):
            self.start(target.get_string(), None)
        else:
            line.printerr_literal(f"launcher: no target {target.get_string()}\n")
            return 2
        return 0

    def do_activate(self):
        if self.window is None:
            self._build()
            self.refresh()
        self.window.present()

    def _build(self):
        self.window = Adw.ApplicationWindow(application=self, title="Wingman")
        sized(self.window, MAIN_SIZE)
        self.title = Adw.WindowTitle(title="Wingman")
        again = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Ask every machine again")
        again.connect("clicked", lambda _b: self.refresh())
        header = Adw.HeaderBar(title_widget=self.title)
        header.pack_start(again)
        # What changes is on the left, so the buttons on the right keep their places.
        columns = Gtk.Box(spacing=16, homogeneous=True, margin_top=16, margin_bottom=16,
                          margin_start=16, margin_end=16)
        left, right = (Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14) for _ in "lr")
        columns.append(left)
        columns.append(right)
        self.places = {}
        for column, names in ((left, ("notices", "flying", "teams")),
                              (right, ("machine", "pilots", "tools", "stop"))):
            for name in names:
                self.places[name] = Adw.Bin(visible=False)
                column.append(self.places[name])
        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.add_top_bar(styled(Gtk.Box(), "scales"))
        self.scroll = Gtk.ScrolledWindow(child=columns, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         vexpand=True)
        self.toasts = Adw.ToastOverlay(child=self.scroll)
        view.set_content(self.toasts)
        self.window.set_content(view)
        self.window.set_size_request(400, 300)       # a breakpoint needs a least size
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(ONE_COLUMN))
        narrow.add_setter(columns, "orientation", Gtk.Orientation.VERTICAL)
        narrow.add_setter(columns, "homogeneous", False)
        self.window.add_breakpoint(narrow)
        self.window.connect("close-request", self._closed)
        self.window.connect("notify::is-active", self._came_back)

    def _closed(self, _window):
        if self.watch:
            self.watch.stop()
        self.window = self.watch = None
        self.shown = {}
        return False

    def do_shutdown(self):
        if self.watch:
            self.watch.stop()
        Adw.Application.do_shutdown(self)

    def _came_back(self, window, _param):
        if window.is_active() and GLib.get_monotonic_time() / 1e6 - self.asked_at > RECHECK_AFTER_S:
            self.refresh(watch=False)

    # -- asking --

    def refresh(self, watch=True):
        """The roster and hosts again, then the watch and the checks."""
        self.asked_at = GLib.get_monotonic_time() / 1e6
        if watch:                         # the button, not a return to the window
            self.failure = None
        said = []

        def planned(status):
            plan = next((p for p in map(as_json, said) if p and "hosts" in p), None)
            self.error = "" if plan else (launcher_model.reason_of(said) if said
                                          else f"session-ctl.py ended with {status}")
            if plan:
                self.model.set_plan(plan)
                if self.pilot_host not in plan["hosts"]:
                    self.pilot_host = plan["here"]
                self.check()
                self.ask_settings()
                if self.window and (watch or not self.watch):
                    if self.watch:
                        self.watch.stop()
                    self.watch = Command(["watch"], self._state, self._watch_ended)
            self.draw()
        Command(["plan"], said.append, planned)

    def check(self):
        def checked(line):
            found = as_json(line)
            if found and "team" in found:
                self.model.set_check(found)
                self.draw()
        if self.model.teams:
            Command(["check"], checked)

    def ask_settings(self, host=None):
        def told(line):
            found = as_json(line)
            if found and "settings" in found:
                self.model.set_settings(found)
                self.draw()
        Command(["settings", *(["--host", host] if host else [])], told)

    def _state(self, line):
        found = as_json(line)
        if found and "host" in found:
            old = self.model.states.get(found["host"])
            if self.model.set_state(found):
                self.check()
            if old and old["state"] != found["state"]:       # a start here sends every peer this code
                self.ask_settings(None if found["host"] == self.model.here else found["host"])
        self.draw()

    def _watch_ended(self, status):
        self.watch, self.error = None, f"The machines are no longer watched (status {status})"
        self.draw()

    # -- starting --

    def start(self, target, host):
        run = self.model.begin(target, host)
        self.hold()                       # a start with no window keeps this process until it ends

        def said(line):
            run.lines.append(line)
            self.draw()

        def ended(status):
            self.model.finished(run, status)
            if status != 0:
                print("\n".join(run.lines), file=sys.stderr, flush=True)
                self.activate()
            self.draw()
            self.release()
        Command(["start", target, *(["--host", host] if host else [])], said, ended)
        self.draw()

    # -- drawing --

    def draw(self):
        if self.window is None:
            return
        m, host = self.model, self.pilot_host or self.model.here
        notices = [n for n in (("Cannot ask the machines", self.error) if self.error else None,
                               self.failure) if n]
        self.title.set_subtitle(m.subtitle())
        asked = bool(m.hosts)
        self._place("notices", notices or None, self._notices)
        flying, teams = m.flying_rows(), m.team_rows()
        self.rows = {row.key: row for row in (*teams, *flying)}
        self._place("flying", (shapes(flying), None in m.states.values()) if asked else None,
                    self._flying)
        self._place("teams", shapes(teams) or None, self._teams)
        for key, row in self.rows.items():
            self.told[key].set_label(row.subtitle)
        self._place("machine", ([(h, mark, m.version(h)) for h, mark in m.host_marks()], host)
                    if len(m.hosts) > 1 else None, self._machine)
        self._place("pilots", (host, m.pilot_buttons(host), m.pilot_note(host)) if asked else None,
                    self._pilots)
        self._place("tools", (host,) if asked else None, self._tools)
        self._place("stop", (host, m.can_stop_now(host)) if asked else None, self._stop)
        if asked:
            for action, (button, value) in self.values.items():
                now = m.setting(action, host)
                value.set_label(now.text)
                value.set_css_classes(["value", now.look])
                button.set_tooltip_text(now.hint)

    def _place(self, name, now, build):
        """Draw one part of the window again, only when more than a text in it has changed. None
        hides it. The focus is let go first: else it moves to the next button, and the window
        scrolls to that."""
        if name in self.shown and self.shown[name] == now:
            return
        self.shown[name] = now
        place, focus = self.places[name], self.window.get_focus()
        if focus is not None and focus.is_ancestor(place):
            self.window.set_focus(None)
        place.set_child(None if now is None else build(now))
        place.set_visible(now is not None)

    def _notices(self, notices):
        box = styled(panel(), "notice")
        for title, why in notices:
            box.append(styled(Gtk.Label(label=title, xalign=0), "heading"))
            box.append(text_label(why))
        return box

    def _flying(self, now):
        rows, asking = now
        box = panel("Flying now")
        if rows:
            box.append(self._list(rows))
        if asking or not rows:
            box.append(styled(Gtk.Label(label="Asking the machines" if asking else
                                        "Nothing is flying", xalign=0), "quiet-text"))
        return box

    def _teams(self, rows):
        box = panel("Teams")
        box.append(self._list(rows))
        return box

    def _list(self, rows):
        listed = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        for row in rows:
            listed.append(Gtk.ListBoxRow(child=self._row(row), activatable=False,
                                         focusable=False))
        return listed

    def _row(self, row):
        """Who it is and what it offers on one line; under it, as wide as the card, its pilots and
        what is going on."""
        if row.mark:
            icon, look = MARKS[row.mark]
            mark = styled(Gtk.Image(icon_name=icon), look)
        else:
            mark = styled(Gtk.Box(valign=Gtk.Align.CENTER, margin_start=3, margin_end=4), "dot")
        head = Gtk.Box(spacing=8)
        head.append(mark)
        kind, name = row.key.split(":", 1)
        told = Gtk.Box(spacing=4, margin_start=24)
        title, pilots = row.title, row.pilots
        if kind == "host" and pilots:                # the chip says R4, and the title "R4 here"
            head.append(chip(pilots[0]))
            title, pilots = title.removeprefix(pilots[0].label).strip(), ()
        head.append(styled(Gtk.Label(label=title, xalign=0, hexpand=True), "who"))
        for pilot in pilots:
            told.append(chip(pilot))
        if row.details:
            head.append(button_of("Details", "quiet", lambda _b: self._details(self.rows[row.key])))
        if row.mark in ("flying", "starting"):
            host = self.model.here if kind == "team" else name
            head.append(button_of("Log", "quiet", lambda _b: self.open_log(host)))
        if row.action in ("start", "wait"):
            ready = row.action == "start"
            head.append(button_of(
                "Start", "go", lambda _b: self.start(name, None), sensitive=ready,
                tooltip_text=f"Start team {row.title}" if ready else None))
        elif row.action:
            head.append(self._control_button(row.key, row.action))
        self.told[row.key] = styled(Gtk.Label(
            xalign=0, wrap=True, hexpand=True, margin_start=4 if pilots else 0,
            wrap_mode=Pango.WrapMode.WORD_CHAR), "quiet-text", "told")
        told.append(self.told[row.key])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin_top=7, margin_bottom=8)
        box.append(head)
        box.append(told)
        return box

    def _control_button(self, key, action, first=lambda: None):
        label, look, pressed = ACTIONS[action]

        def press(button):
            button.set_label(pressed)
            button.set_sensitive(False)
            first()
            self.control(key, action)
        return button_of(label, look, press)

    def _fresh_buttons(self):
        """The flying rows drawn anew, for a pressed button whose session has not changed."""
        self.shown.pop("flying", None)
        self.draw()
        return GLib.SOURCE_REMOVE

    def control(self, key, action):
        args = [action]
        kind, name = key.split(":", 1)
        if kind == "team":
            self.model.request_team_finish(name, action)
        args.extend(["--team" if kind == "team" else "--host", name])
        lines = []

        def ended(status):
            failures = [f"{host}: {answer['error']}" for line in lines
                        if (answer := as_json(line)) and answer.get("ok") is False
                        for host in (answer.get("host", "session"),)]
            self.failure = None if status == 0 else (
                f"{ACTIONS[action][0]} failed", "; ".join(failures) or launcher_model.reason_of(lines))
            if status != 0 and kind == "team" and action == "finish":
                self.model.request_team_finish(name, "carry-on")
            if status != 0:
                self._fresh_buttons()
            else:
                self.draw()
                GLib.timeout_add_seconds(PRESSED_S, self._fresh_buttons)

        Command(args, lines.append, ended)

    def open_log(self, host):
        TextWindow(self, f"Wingman log on {host}", "INFO and higher, as it is written",
                   follow=True).run(launcher_model.tool_command("log", host))

    def _machine(self, now):
        """The machine that the pilots, the tools and Stop now are for."""
        marks, host = now
        choice = Adw.ToggleGroup(homogeneous=True, hexpand=True)
        for name, mark, version in marks:
            top = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            top.append(styled(Gtk.Box(valign=Gtk.Align.CENTER), "dot", *([mark] if mark else [])))
            top.append(Gtk.Label(label=name))
            face = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            face.append(top)
            face.append(styled(Gtk.Label(label=version.text), "version", version.look))
            how = {"flying": f"{name} is flying", "starting": f"{name} is starting",
                   "warning": f"{name} does not answer"}.get(mark, f"Pilots and tools on {name}")
            choice.add(Adw.Toggle(name=name, child=face, tooltip=GLib.markup_escape_text(
                f"{how}\n{version.hint}")))         # a toggle reads its tooltip as markup
        choice.set_active_name(host)
        choice.connect("notify::active-name", lambda c, _p: self._choose(c.get_active_name()))
        box = panel("Pilots and tools on")
        box.append(choice)
        return box

    def _tools(self, now):
        host, = now
        box = panel("Tools")
        grid = Gtk.Grid(row_spacing=8, column_spacing=8)
        alike = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for y, (name, tools) in enumerate(launcher_model.TOOL_ROWS.items()):
            grid.attach(styled(Gtk.Label(label=name, xalign=0), "tools-title", name), 0, y, 1, 1)
            for x, tool in enumerate(tools, 1):
                button = self._tool(name, tool, host)
                alike.add_widget(button)
                grid.attach(button, x, y, 1, 1)
        box.append(grid)
        return box

    def _tool(self, row, tool, host):
        face = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        top, value = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER), Gtk.Label()
        top.append(Gtk.Image(icon_name=f"{tool.icon}-symbolic"))
        face.append(top)
        face.append(Gtk.Label(label=tool.label))
        away = tool.local and host != self.model.here
        button = styled(Gtk.Button(child=face, hexpand=True, sensitive=not away, tooltip_text=(
            f"{tool.label} is for {self.model.here} only" if away else tool.hint)), "tool", row)
        button.connect("clicked", lambda _b: self.use(tool, host))
        if tool.action in launcher_model.SETTINGS:
            top.append(value)
            self.values[tool.action] = button, value
        return button

    def _stop(self, now):
        host, can = now
        box = Gtk.Box(spacing=12, margin_start=16, margin_end=16)
        box.append(styled(Gtk.Label(label=f"Ends the session on {host} without its round", xalign=0,
                                    hexpand=True, wrap=True), "quiet-text"))
        box.append(button_of("Stop now", "stop", lambda _b: self._confirm_stop(host),
                             sensitive=can))
        return box

    def use(self, tool, host):
        if tool.action == "log":
            self.open_log(host)
        elif tool.action == "rounds":
            self._ask_rounds(host)
        elif tool.report:
            TextWindow(self, f"{tool.label} on {host}", "Running").run(
                launcher_model.tool_command(tool.action, host))
        else:
            self.run_tool(tool.label, tool.action, host)

    def _confirm_stop(self, host):
        label = Gtk.Label(label="This ends the session immediately and closes MetalStorm, "
                                "without waiting for the round to finish.",
                          wrap=True, xalign=0)
        dialog = Adw.AlertDialog(heading=f"Stop Wingman on {host} now?", extra_child=label)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("stop", "Stop now")
        dialog.set_response_appearance("stop", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, response:
                       self.control(f"host:{host}", "stop-now") if response == "stop" else None)
        dialog.present(self.window)

    def _ask_rounds(self, host):
        now = self.model.setting("rounds", host).text
        entry = Gtk.Entry(placeholder_text="Whole number of rounds",
                          text=now if now.isdecimal() else "")
        dialog = Adw.AlertDialog(heading=f"Session rounds on {host}", extra_child=entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("set", "Set rounds")
        dialog.set_response_appearance("set", Adw.ResponseAppearance.SUGGESTED)
        def respond(_dialog, response):
            if response != "set":
                return
            value = entry.get_text()
            if not re.fullmatch(r"[0-9]+", value) or value.strip("0") == "":
                self._message("Invalid rounds", "Enter a whole number of 1 or more")
                return
            self.run_tool("Rounds", "rounds", host, value)

        dialog.connect("response", respond)
        dialog.present(self.window)

    def run_tool(self, label, action, host, value=None):
        lines = []

        def ended(status):
            if self.window is None:
                return
            if action in launcher_model.SETTINGS:
                self.ask_settings(host)
            brief = launcher_model.as_toast(lines)
            if status == 0 and brief is not None:
                self.toasts.add_toast(Adw.Toast(title=brief or f"{label}: done on {host}",
                                                use_markup=False))
            else:
                self._message(label if status == 0 else f"{label} failed",
                              "\n".join(map(launcher_model.plain, lines)).strip()
                              or f"It ended with status {status}.")
        Command(launcher_model.tool_command(action, host, value), lines.append, ended)

    def _message(self, title, message):
        self._dialog(title, text_label(message))

    def _dialog(self, title, content):
        """Something to read, as wide as it needs. An Adw.AlertDialog holds a question: 300 px."""
        content.set_margin_top(12)
        for side in ("bottom", "start", "end"):
            content.set_property(f"margin-{side}", 24)
        dialog = Adw.Dialog(title=title, content_width=DIALOG_WIDTH, follows_content_size=False)
        page = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=content, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True))
        page.add_top_bar(Adw.HeaderBar())
        dialog.set_child(page)
        dialog.present(self.window)
        return dialog

    def _details(self, row):
        if not row.seats:
            self._message(row.title, "\n".join(row.details))
            return
        # Filled before it is shown: a dialog takes its height from what it holds then.
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        chips = {pilot.host: pilot for pilot in row.pilots}
        for (host, action), told in zip(row.seats, row.details, strict=True):
            line = Gtk.Box(spacing=12)
            if host in chips:
                line.append(chip(chips[host]))
            line.append(text_label(told, hexpand=True))
            if action:
                line.append(self._control_button(f"host:{host}", action,
                                                 first=lambda: dialog.close()))
            content.append(line)
        dialog = self._dialog(row.title, content)

    def _pilots(self, now):
        host, buttons, note = now
        box = panel("One pilot")
        line = Gtk.Box(spacing=8, homogeneous=True)
        for b in buttons:
            face = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            face.append(styled(Gtk.Label(label=b.label), "name"))
            face.append(styled(Gtk.Label(label=b.note), "account"))
            button = styled(Gtk.Button(child=face, sensitive=not b.reason,
                                       tooltip_text=b.reason or f"Start {b.label} on {host}"),
                            "pilot", b.target, *(["flying"] if b.flying else []))
            button.connect("clicked", lambda _b, t=b.target: self.start(t, host))
            line.append(button)
        box.append(line)
        box.append(styled(Gtk.Label(label=note or f"Starts one pilot alone on {host}", wrap=True,
                                    xalign=0), "quiet-text"))
        return box

    def _choose(self, host):
        self.pilot_host = host
        # Once the click is done: drawing replaces the switch it was made on.
        GLib.idle_add(lambda: self.draw() or GLib.SOURCE_REMOVE)


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    sys.exit(Launcher().run(sys.argv))
