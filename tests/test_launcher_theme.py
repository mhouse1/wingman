"""The launcher's colours (Design 024), without a display: each has one meaning, and every word on
them can be read."""

import ast
import sys
from pathlib import Path

import pytest

from wingman import launcher_model, machine_state
from wingman import launcher_theme as theme

SOURCE = Path(theme.__file__).read_text()


def _luminance(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(one, other):
    light, dark = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_every_pilot_and_every_row_of_tools_has_a_colour_of_its_own():
    assert set(theme.PILOTS) == set(machine_state.TARGETS)
    assert set(theme.TOOL_ROWS) == set(launcher_model.TOOL_ROWS)
    given = [*theme.PILOTS.values(), *theme.TOOL_ROWS.values()]
    assert len(set(given)) == len(given)


def test_no_pilot_looks_like_start_finish_or_stop():
    assert not {theme.ACCENT, theme.GOLD, theme.DANGER} & set(theme.PILOTS.values())


@pytest.mark.parametrize("ink, ground", [
    *((theme.BG, hue) for hue in (*theme.PILOTS.values(), theme.ACCENT, theme.GOLD,
                                theme.DANGER)),
    *((hue, theme.PANEL) for hue in (*theme.PILOTS.values(), *theme.TOOL_ROWS.values(),
                                     *theme.TONES.values(), theme.TEXT, theme.TEXT_DIM)),
    (theme.TEXT, theme.PANEL_HI), (theme.TEXT, theme.GOLD_DIM)])
def test_the_words_can_be_read(ink, ground):
    """WCAG's 4.5 to 1 for text."""
    assert _contrast(ink, ground) >= 4.5


def test_the_theme_loads_nothing():
    imported = {(n.module if isinstance(n, ast.ImportFrom) else n.names[0].name)
                for n in ast.walk(ast.parse(SOURCE)) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert imported <= sys.stdlib_module_names


def test_every_tool_says_what_it_does():
    assert all(tool.hint and tool.icon for tool in launcher_model.TOOLS)
    assert len({tool.icon for tool in launcher_model.TOOLS}) == len(launcher_model.TOOLS)
