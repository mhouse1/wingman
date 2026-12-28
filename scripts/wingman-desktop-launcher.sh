#!/usr/bin/env bash
set -uo pipefail

target=${1:-}
case $target in
  r | r1 | r2 | r3 | r4 | alpha | bravo | charlie | delta | epsilon | foxtrot) ;;
  *)
    echo "Usage: wingman-desktop-launcher.sh {r|r1|r2|r3|r4|alpha|bravo|charlie|delta|epsilon|foxtrot}" >&2
    exit 2
    ;;
esac

project_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
lock_dir=${XDG_CACHE_HOME:-"$HOME/.cache"}/wingman
mkdir -p "$lock_dir"

flock --nonblock --close --conflict-exit-code 73 \
  "$lock_dir/desktop-launchers.lock" \
  make -C "$project_root" "$target"
status=$?

if [[ $status -eq 73 ]]; then
  echo "Another Wingman launcher is already running; wait for it to exit before starting another." >&2
fi

exit "$status"
