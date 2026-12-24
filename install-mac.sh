#!/bin/bash
# OpenDive installer for macOS 14 or newer. Safe to run again: that is also how you update.
#   ./install-mac.sh               install into Applications and open it
#   ./install-mac.sh --no-open     install only
#   ./install-mac.sh --uninstall   remove the app and its Python environment (keeps your settings and key)
set -euo pipefail
cd "$(dirname "$0")"
support="$HOME/Library/Application Support/OpenDive"
venv="$support/venv"
apps=/Applications
[ -w "$apps" ] || { apps="$HOME/Applications"; mkdir -p "$apps"; }
app="$apps/OpenDive.app"

die() { echo "ERROR: $*" >&2; exit 1; }
quit_app() {  # ask the running app to quit and wait for it
  local pids
  pids="$(pgrep -x OpenDive || true)"
  [ -n "$pids" ] || return 0
  echo "==> Closing the running OpenDive"
  kill $pids 2>/dev/null || true
  for _ in $(seq 50); do pgrep -x OpenDive >/dev/null || return 0; sleep 0.1; done
  die "OpenDive did not quit. Quit it from the menu bar and run this again."
}

[ "$(uname)" = Darwin ] || die "this is the macOS installer; on Ubuntu use ./install.sh"
[ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] || die "OpenDive needs macOS 14 or newer"

if [ "${1:-}" = "--uninstall" ]; then
  quit_app
  rm -rf "$app" "$venv" "$support/libpython"
  rmdir "$support" 2>/dev/null || true
  echo "Removed. Your settings are still in ~/.config/opendive."
  exit 0
fi

xcode-select -p >/dev/null 2>&1 || die "Apple's command line tools are missing. Run: xcode-select --install"

# A Python that stays put: Homebrew or python.org. ($PYTHON overrides.) Not whatever is first in PATH, which may
# belong to another project.
echo "==> Python"
py=""
for p in ${PYTHON:+"$PYTHON"} /opt/homebrew/opt/python@3.1{2,3}/bin/python3.1{2,3} /usr/local/opt/python@3.1{2,3}/bin/python3.1{2,3} \
         /Library/Frameworks/Python.framework/Versions/3.1{2,3}/bin/python3; do
  if [ -x "$p" ]; then py="$p"; break; fi
done
if [ -z "$py" ]; then
  command -v brew >/dev/null || die "install Python 3.12 from python.org or Homebrew from brew.sh, then run this again"
  brew install python@3.12
  py="$(brew --prefix python@3.12)/bin/python3.12"
fi
echo "    $("$py" --version) ($py)"

quit_app
mkdir -p "$support"
if ! "$venv/bin/python3" -c "import sys; sys.exit(sys.base_prefix != '$("$py" -c 'import sys; print(sys.base_prefix)')')" 2>/dev/null; then
  rm -rf "$venv"
  "$py" -m venv "$venv"
fi
"$py" - > "$support/libpython" <<'PY'
import sys, sysconfig
from pathlib import Path
v = sysconfig.get_config_var
framework = v("PYTHONFRAMEWORK")
print(Path(sys.base_prefix) / framework if framework else Path(v("LIBDIR")) / v("LDLIBRARY"))
PY
[ -f "$(cat "$support/libpython")" ] || die "$py has no shared library; use Homebrew's or python.org's Python"

echo "==> OpenDive and its packages (a few minutes the first time)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pip() { "$venv/bin/python3" -m pip "$@" --quiet --disable-pip-version-check; }
pip wheel --no-deps --wheel-dir "$tmp" .
wheel="$(echo "$tmp"/opendive-*.whl)"
pip install "$wheel[gemini]"
pip install --force-reinstall --no-deps "$wheel"          # the version number may be the same as last time

echo "==> $app"
packaging/macos/build_app.sh "$tmp"
hash_of() { codesign -dvvv "$1" 2>&1 | sed -n 's/^CDHash=//p'; }
if [ -d "$app" ] && [ "$(hash_of "$app")" = "$(hash_of "$tmp/OpenDive.app")" ]; then
  echo "    unchanged, so macOS keeps its permissions"
else
  [ -d "$app" ] && echo "    the launcher changed: macOS will ask for the permissions again"
  rm -rf "$app"
  ditto "$tmp/OpenDive.app" "$app"
fi

if [ "${1:-}" = "--no-open" ]; then
  echo "Done. Open OpenDive from Applications."
else
  open "$app"
  echo "Done. OpenDive is in your menu bar; its window lists anything that is still needed."
fi
