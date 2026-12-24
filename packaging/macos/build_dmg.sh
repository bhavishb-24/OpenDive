#!/bin/bash
# Build the Mac download: OpenDive.app with its own Python inside, in a drag-to-Applications disk image.
#   packaging/macos/build_dmg.sh [output folder, default dist]        (Apple silicon)
set -euo pipefail
cd "$(dirname "$0")/../.."
out="${1:-dist}"
version="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' opendive/__init__.py)"
[ "$(uname -sm)" = "Darwin arm64" ] || { echo "build this on an Apple silicon Mac" >&2; exit 1; }
[ -n "$version" ] || { echo "no version found" >&2; exit 1; }

# A Python made to be moved around (https://github.com/astral-sh/python-build-standalone), pinned by hash.
release=20261215
file="cpython-3.12.16+$release-aarch64-apple-darwin-install_only_stripped.tar.gz"
sha=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255
cache="$HOME/Library/Caches/opendive-build"
mkdir -p "$cache" "$out"
if ! echo "$sha  $cache/$file" | shasum -a 256 -c - >/dev/null 2>&1; then
  echo "==> Python"
  curl -fsSL -o "$cache/$file" "https://github.com/astral-sh/python-build-standalone/releases/download/$release/${file/+/%2B}"
  echo "$sha  $cache/$file" | shasum -a 256 -c - >/dev/null || { echo "the Python download is not what it should be" >&2; exit 1; }
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
packaging/macos/build_app.sh "$work/image" 2>/dev/null
app="$work/image/OpenDive.app"
python="$app/Contents/Resources/python"
tar -xzf "$cache/$file" -C "$app/Contents/Resources"
echo "==> OpenDive $version and its packages"
"$python/bin/python3" -m pip install --quiet --disable-pip-version-check --no-warn-script-location ".[gemini]" > "$work/pip.log" 2>&1 ||
  { cat "$work/pip.log" >&2; exit 1; }
ln -sf libpython3.12.dylib "$python/lib/libpython3.dylib"

echo "==> Tidying up"
site="$python/lib/python3.12"
rm -rf "$python"/{include,share} "$python"/lib/{tcl,tk,itcl,thread}* "$python"/lib/pkgconfig \
  "$site"/{idlelib,tkinter,turtledemo,ensurepip,test,lib2to3} "$site"/site-packages/{pip,pip-*,setuptools,setuptools-*}
find "$python/bin" -type f ! -name 'python3.12' -delete
find -L "$python" -type l -exec rm {} +                 # links to what was just removed
find "$site/site-packages" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} +
rm -f "$site"/site-packages/opendive-*.dist-info/direct_url.json      # says which folder it was built in
find "$python" -name '__pycache__' -prune -exec rm -rf {} +
"$python/bin/python3" -m compileall -q --invalidation-mode unchecked-hash "$site" || true     # templates inside packages fail
plutil -replace CFBundleShortVersionString -string "$version" "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$version" "$app/Contents/Info.plist"
plutil -replace LSArchitecturePriority -json '["arm64"]' "$app/Contents/Info.plist"

echo "==> Signing"
# CODESIGN_IDENTITY names a certificate in the keychain (CODESIGN_KEYCHAIN: in that one). Every release has to use the
# same one: it is how macOS keeps the permissions after an update and how the app knows an update is ours. Without it the
# signature is ad hoc. Only a Developer ID also stops macOS from asking people to confirm the first start.
id="${CODESIGN_IDENTITY:--}"
opts=(--force --sign "$id")
[ -z "${CODESIGN_KEYCHAIN:-}" ] || opts+=(--keychain "$CODESIGN_KEYCHAIN")
case "$id" in "Developer ID"*) opts+=(--options runtime --timestamp --entitlements packaging/macos/entitlements.plist) ;; esac
find "$python" -type f \( -name '*.so' -o -name '*.dylib' -o -name 'python3.12' \) -print0 | xargs -0 -P 8 -n 20 codesign "${opts[@]}" 2>/dev/null
codesign "${opts[@]}" "$app"
codesign --verify --deep --strict "$app"

echo "==> Disk image"
ln -s /Applications "$work/image/Applications"
dmg="$out/OpenDive-mac.dmg"
rm -f "$dmg"
hdiutil create -quiet -volname "OpenDive" -srcfolder "$work/image" -format ULMO -fs APFS "$dmg"
case "$id" in "Developer ID"*) codesign --force --sign "$id" --timestamp "$dmg" ;; esac
echo "$dmg  $(du -h "$dmg" | cut -f1 | tr -d ' ')  app $(du -sh "$app" | cut -f1 | tr -d ' ')"
shasum -a 256 "$dmg"
