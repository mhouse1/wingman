#!/usr/bin/env bash
# The desktop icon's command (Design 024). A window that cannot open says so on the desktop: the
# icon has no terminal, and its output goes only to the user journal.
set -uo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." || exit 1
uv run --active python scripts/launcher.py "$@"
status=$?
if [[ $status -ne 0 ]] && command -v notify-send >/dev/null 2>&1; then
  notify-send --app-name=Wingman --icon=org.wingman.Launcher "The Wingman window ended" \
    "Status $status. Run make launcher in a terminal to see why."
fi
exit "$status"
