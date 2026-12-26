#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: install-launchers.sh install [--desktop] [--pin] | uninstall" >&2
  exit 2
}

[[ $# -ge 1 ]] || usage
action=$1
shift
[[ $action == install || $action == uninstall ]] || usage

desktop=false
pin=false
while (($#)); do
  case $1 in
    --desktop) desktop=true; shift ;;
    --pin) pin=true; shift ;;
    *) usage ;;
  esac
done
[[ $action == install || ( $desktop == false && $pin == false ) ]] || usage

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
project_root=$(cd -- "$script_dir/.." && pwd -P)
data_home=${XDG_DATA_HOME:-"$HOME/.local/share"}
applications=$data_home/applications
theme=$data_home/icons/hicolor
icons=$theme/scalable/apps
desktop_dir=${XDG_DESKTOP_DIR:-}
launcher=$script_dir/wingman-desktop-launcher.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

if [[ -z $desktop_dir ]] && command -v xdg-user-dir >/dev/null 2>&1; then
  desktop_dir=$(xdg-user-dir DESKTOP)
fi
desktop_dir=${desktop_dir:-$HOME/Desktop}

desktop_exec_quote() {
  local s=$1 reserved=$'[[:space:]"\'\\\\><~|&;$*?#()`]'
  if [[ $s =~ $reserved ]]; then
    s=${s//\\/\\\\}
    s=${s//\"/\\\"}
    s=${s//\`/\\\`}
    s=${s//\$/\\\$}
    s="\"$s\""
  fi
  s=${s//\\/\\\\}
  printf '%s\n' "${s//%/%%}"
}

desktop_string_escape() {
  local s=$1
  printf '%s\n' "${s//\\/\\\\}"
}

gnome_favorites_available() {
  command -v gsettings >/dev/null 2>&1 &&
    gsettings list-keys org.gnome.shell 2>/dev/null | grep -qx favorite-apps
}

favorites_add() {
  local id=$1 current
  current=$(gsettings get org.gnome.shell favorite-apps)
  [[ $current == *"'$id'"* ]] && return 0
  if [[ $current == "@as []" || $current == "[]" ]]; then
    gsettings set org.gnome.shell favorite-apps "['$id']"
  else
    gsettings set org.gnome.shell favorite-apps "${current%]}, '$id']"
  fi
}

favorites_remove() {
  local id=$1 current updated
  current=$(gsettings get org.gnome.shell favorite-apps)
  [[ $current == *"'$id'"* ]] || return 0
  updated=${current//", '$id'"/}
  updated=${updated//"'$id', "/}
  updated=${updated//"'$id'"/}
  [[ $updated == "[]" ]] && updated="@as []"
  gsettings set org.gnome.shell favorite-apps "$updated"
}

refresh_caches() {
  if command -v update-desktop-database >/dev/null 2>&1 && [[ -d $applications ]]; then
    update-desktop-database -q "$applications"
  fi
  if [[ -d $theme ]]; then
    touch "$theme"
    if [[ -f $theme/icon-theme.cache ]] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
      gtk-update-icon-cache --quiet --force --ignore-theme-index "$theme"
    fi
  fi
}

if [[ $action == install ]]; then
  mkdir -p "$applications" "$icons"
  if $desktop && ! command -v gio >/dev/null 2>&1; then
    echo "install-launchers: gio is required for trusted desktop shortcuts." >&2
    exit 1
  fi
  if $pin && ! gnome_favorites_available; then
    echo "install-launchers: GNOME dash favorites are not available." >&2
    exit 1
  fi

  # GNOME Shell keeps the app it built for an entry while the entry's name,
  # Exec, comment and icon stay the same, so changing only Terminal= did not
  # reach the dash: icons still opened a terminal until the next login
  # (ADR 244). Removing the old entries first makes the shell drop those apps,
  # so it reads the fresh install anew. The shell rescans 5 s after the last
  # change (shell-app-cache.c), so the wait must outlast that or the removal
  # and the reinstall merge into one unchanged rescan.
  stale=false
  for target in r r1 r2 r3 r4; do
    old=$applications/org.wingman.Wingman${target^^}.desktop
    if [[ -e $old ]]; then
      rm -f "$old"
      stale=true
    fi
  done
  if $stale; then
    refresh_caches
    sleep "${WINGMAN_LAUNCHER_RELOAD_WAIT:-8}"
  fi

  for target in r r1 r2 r3 r4; do
    name=Wingman${target^^}
    id=org.wingman.$name
    source=$project_root/examples/linux/$id.desktop
    entry=$work/$id.desktop

    while IFS= read -r line || [[ -n $line ]]; do
      case $line in
        Exec=*) printf 'Exec=%s %s\n' "$(desktop_exec_quote "$launcher")" "$target" ;;
        TryExec=*) printf 'TryExec=%s\n' "$(desktop_string_escape "$launcher")" ;;
        Path=*) printf 'Path=%s\n' "$(desktop_string_escape "$project_root")" ;;
        *) printf '%s\n' "$line" ;;
      esac
    done <"$source" >"$entry"

    if command -v desktop-file-validate >/dev/null 2>&1; then
      desktop-file-validate "$entry"
    fi
    install -m 644 "$entry" "$applications/$id.desktop"
    install -m 644 "$project_root/examples/icon/$id.svg" "$icons/$id.svg"

    if $desktop; then
      mkdir -p "$desktop_dir"
      shortcut=$desktop_dir/$id.desktop
      install -m 755 "$applications/$id.desktop" "$shortcut"
      gio set "$shortcut" metadata::trusted true
    fi

    if $pin; then
      favorites_add "$id.desktop"
    fi
  done

  echo "Installed Wingman R, R1, R2, R3, and R4 launchers"
  echo "Application menu: $applications"
  $desktop && echo "Desktop: $desktop_dir"
else
  for target in r r1 r2 r3 r4; do
    id=org.wingman.Wingman${target^^}
    rm -f "$applications/$id.desktop" "$icons/$id.svg" "$desktop_dir/$id.desktop"
    if gnome_favorites_available; then favorites_remove "$id.desktop"; fi
  done
  echo "Removed Wingman R, R1, R2, R3, and R4 launchers"
fi

refresh_caches
