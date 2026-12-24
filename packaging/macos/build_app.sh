#!/bin/bash
# Build OpenDive.app (launcher + icon only, see launcher.c) into the given folder.
#   packaging/macos/build_app.sh <output folder>
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
assets="$here/../../assets"
app="${1:?output folder}/OpenDive.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$here/Info.plist" "$app/Contents/Info.plist"
cc -O2 -Wall -Wextra -mmacosx-version-min=14.0 -framework CoreFoundation -o "$app/Contents/MacOS/OpenDive" "$here/launcher.c"
cp "$assets/opendive-64.png" "$app/Contents/Resources/menubar.png"
work="$(mktemp -d)"
set="$work/AppIcon.iconset"
mkdir "$set"
for s in 16 32 128 256; do
  cp "$assets/opendive-$s.png" "$set/icon_${s}x${s}.png"
  cp "$assets/opendive-$((s * 2)).png" "$set/icon_${s}x${s}@2x.png"
done
cp "$assets/opendive-512.png" "$set/icon_512x512.png"
iconutil -c icns -o "$app/Contents/Resources/AppIcon.icns" "$set"
rm -r "$work"
# Ad-hoc signature: enough for a locally built app. Set CODESIGN_IDENTITY to sign with your own certificate.
codesign --force --sign "${CODESIGN_IDENTITY:--}" ${CODESIGN_KEYCHAIN:+--keychain "$CODESIGN_KEYCHAIN"} "$app"
