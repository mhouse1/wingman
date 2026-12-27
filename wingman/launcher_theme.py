"""The launcher window's look (Design 024): the palette of anacondaapp's Theme.qml, a dark forest
ground, viper green and the gold of the snake's belly, and which colour stands for what. Values
only and the standard library only, so it is tested without a display.

A colour says what a button is, and a word or a shape always says the same:

- an action is solid: green starts, gold finishes, red stops;
- a pilot has its own colour wherever it is named, on its button, in a team and while it flies;
- a tool has the colour of its row, as a tint with a coloured icon.

No pilot shares a colour with a tool or an action. Two rows of tools share theirs with an action.
"""

from __future__ import annotations

# Theme.qml's names and its dark values. `sky` is the rim light of the app's snake wallpaper.
BG, SURFACE, PANEL, PANEL_HI = "#0C130F", "#111A15", "#16221B", "#1E2E25"
BORDER, BORDER_HI = "#2A3D31", "#3A5142"
TEXT, TEXT_DIM = "#E6F0E9", "#9DB3A5"
ACCENT, ACCENT_HI, ACCENT_DIM = "#3DD68C", "#5EE8A3", "#173A2A"
GOLD, GOLD_HI, GOLD_DIM = "#E0B341", "#F0C75E", "#3E3416"
DANGER, DANGER_HI = "#E5665B", "#F0857B"
TEAL, LIME, ORANGE, VIOLET, ROSE = "#3DB8C9", "#9FD356", "#E5825B", "#C77BE0", "#E0607E"
SKY = "#5C9DFF"

PILOTS = {"r": LIME, "r1": TEXT, "r2": TEAL, "r3": VIOLET, "r4": ORANGE}
TOOL_ROWS = {"watch": ACCENT, "pictures": ROSE, "checks": SKY, "reports": GOLD,
             "settings": TEXT_DIM}
# A line of a log or a report, by launcher_model.tone().
TONES = {"bad": DANGER, "warn": GOLD, "good": ACCENT}


def _scales() -> str:
    """The band under the title bar: an anaconda's back, dark blotches rimmed in gold."""
    svg = (f"<svg xmlns='http://www.w3.org/2000/svg' width='36' height='12' viewBox='0 0 36 12'>"
           f"<rect width='36' height='12' fill='{ACCENT_DIM}'/>"
           f"<path d='M3 6 L12 1.2 L21 6 L12 10.8 Z' fill='{BG}' stroke='{GOLD}' stroke-width='1.1'/>"
           f"<path d='M25.5 6 L28.5 4 L31.5 6 L28.5 8 Z' fill='{ACCENT}'/></svg>")
    return "data:image/svg+xml;utf8," + svg.replace("#", "%23").replace("<", "%3C").replace(
        ">", "%3E").replace(" ", "%20").replace("'", "%27")


def _machines() -> str:
    """The switch between the machines: its dots and versions."""
    return f"""\
toggle-group {{ background-color: {PANEL_HI}; border: 1px solid {BORDER}; border-radius: 6px;
               padding: 3px; color: {TEXT_DIM}; }}
toggle-group > toggle {{ border-radius: 5px; padding: 5px 4px; }}
.version {{ font-size: 0.82em; color: {TEXT_DIM}; }}
.version.behind {{ color: {GOLD}; }}
.version.ahead {{ color: {DANGER}; }}
toggle-group > toggle:checked {{ background-color: {ACCENT_DIM}; color: {ACCENT};
                               box-shadow: inset 0 0 0 1px {ACCENT}; }}
.dot {{ min-width: 9px; min-height: 9px; border-radius: 5px; border: 1px solid {TEXT_DIM}; }}
.dot.flying {{ background-color: {ACCENT}; border-color: {ACCENT}; }}
.dot.starting {{ background-color: {GOLD}; border-color: {GOLD}; }}
.dot.warning {{ background-color: {DANGER}; border-color: {DANGER}; }}
"""


def css() -> str:
    """The style sheet. libadwaita's own widgets take their colours from its variables."""
    pilots = "".join(f"""
.chip.{name} {{ background-color: {hue}; color: {BG}; }}
.chip.{name}.out {{ background-color: transparent; color: {hue}; border-color: {hue}; }}
button.pilot.{name} {{ background-color: {hue}; color: {BG}; border-color: {hue}; }}
button.pilot.{name}:hover {{ background-color: shade({hue}, 1.12); }}
button.pilot.{name}:disabled {{ background-color: alpha({hue}, 0.10); color: {hue};
                               border-color: alpha({hue}, 0.45); }}
button.pilot.{name}.flying:disabled {{ background-color: alpha({hue}, 0.28); border-color: {hue}; }}
""" for name, hue in PILOTS.items())
    tools = "".join(f"""
.tools-title.{name}, button.tool.{name} image {{ color: {hue}; }}
button.tool.{name} {{ background-color: alpha({hue}, 0.11); border-color: alpha({hue}, 0.38); }}
button.tool.{name}:hover {{ background-color: alpha({hue}, 0.24); border-color: {hue}; }}
""" for name, hue in TOOL_ROWS.items())
    return f"""
:root {{
  --window-bg-color: {BG}; --window-fg-color: {TEXT};
  --view-bg-color: {BG}; --view-fg-color: {TEXT};
  --headerbar-bg-color: {SURFACE}; --headerbar-fg-color: {TEXT};
  --headerbar-backdrop-color: {SURFACE}; --headerbar-shade-color: transparent;
  --card-bg-color: {PANEL}; --card-fg-color: {TEXT}; --card-shade-color: {BORDER};
  --dialog-bg-color: {SURFACE}; --dialog-fg-color: {TEXT};
  --popover-bg-color: {PANEL_HI}; --popover-fg-color: {TEXT};
  --accent-bg-color: {ACCENT}; --accent-fg-color: {BG}; --accent-color: {ACCENT};
  --success-color: {ACCENT}; --warning-color: {GOLD}; --error-color: {DANGER};
  --destructive-bg-color: {DANGER}; --destructive-fg-color: {BG}; --destructive-color: {DANGER};
}}
.scales {{ min-height: 12px; background-image: url("{_scales()}"); background-repeat: repeat-x; }}

.panel {{ background-color: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px;
          padding: 14px 16px; }}
.panel.notice {{ background-color: {GOLD_DIM}; border-color: {GOLD}; }}
.panel-title, .tools-title {{ font-size: 0.82em; font-weight: 700; letter-spacing: 1.5px;
                              text-transform: uppercase; }}
.panel-title, .quiet-text {{ color: {TEXT_DIM}; }}
.panel list, .panel row {{ background-color: transparent; }}
.panel row {{ border-bottom: 1px solid {BORDER}; padding: 0; }}
.panel row:last-child {{ border-bottom: none; }}
.who {{ font-weight: 600; }}
.told {{ font-size: 0.9em; }}

button.go, button.finish, button.back, button.quiet, button.stop, button.pilot, button.tool {{
  border: 1px solid transparent; border-radius: 6px; }}
button.go {{ background-color: {ACCENT}; color: {BG}; }}
button.go:hover {{ background-color: {ACCENT_HI}; }}
button.go:disabled {{ background-color: transparent; color: {BORDER_HI}; border-color: {BORDER}; }}
button.finish {{ background-color: {GOLD}; color: {BG}; }}
button.finish:hover {{ background-color: {GOLD_HI}; }}
button.back {{ background-color: {ACCENT_DIM}; color: {ACCENT}; border-color: {ACCENT}; }}
button.quiet {{ background-color: {PANEL_HI}; color: {TEXT}; border-color: {BORDER_HI}; }}
button.quiet:hover {{ background-color: {BORDER_HI}; }}
button.stop {{ background-color: {DANGER}; color: {BG}; }}
button.stop:hover {{ background-color: {DANGER_HI}; }}

.chip {{ border: 1px solid transparent; border-radius: 6px; padding: 0 6px; font-weight: 700;
         font-size: 0.9em; }}
button.pilot {{ padding: 6px 2px; }}
button.pilot:disabled, button.go:disabled {{ filter: none; opacity: 1; }}
button.pilot .name {{ font-size: 1.15em; font-weight: 800; }}
button.pilot .account {{ font-size: 0.8em; font-weight: 600; }}
{pilots}
button.tool {{ color: {TEXT}; padding: 8px 2px 6px; font-weight: 600; font-size: 0.92em; }}
{tools}
.value {{ border: 1px solid transparent; border-radius: 8px; padding: 0 7px; font-size: 0.9em;
          font-weight: 700; }}
.value.on {{ background-color: {ACCENT}; color: {BG}; }}
.value.off, .value.unknown {{ color: {TEXT_DIM}; border-color: {TEXT_DIM}; }}
{_machines()}textview {{ font-size: 0.95em; }}
"""
