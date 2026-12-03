#!/bin/bash
# Build "RAM Health.app" and a DMG holding it, from this checkout, on a Mac.
# Usage: packaging/build-dmg.sh   ->  dist/RAM-Health.dmg
#
# The app carries its own copy of ramhealth/ and web/, so rebuild it after a code change. It needs python3 on the
# Mac (Homebrew's, or the macOS one from the Command Line Tools). It is signed ad hoc only, not with a Developer
# ID: on another Mac, open it the first time with right-click > Open.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG="$ROOT/packaging"
DIST="$ROOT/dist"
NAME="RAM Health"
ID="ram-health"
DMG="$DIST/RAM-Health.dmg"
read -r VERSION BUILD < <(cd "$ROOT" && python3 -B -c 'from ramhealth import version; i = version.build_info(); print(i["version"], i["build"])')
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

APP="$WORK/stage/$NAME.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "▶ Copy RAM Health into the app"
rsync -a --exclude __pycache__ "$ROOT/ramhealth" "$ROOT/web" "$APP/Contents/Resources/"
install -m 755 "$PKG/launcher.sh" "$APP/Contents/Resources/launcher.sh"

# Built for this Mac's processor only: a universal build needs lipo, which endpoint security on a managed Mac
# can stop from reading the fresh binaries.
ARCH="$(uname -m)"
echo "▶ Build the native launcher for $ARCH (a script as the executable makes macOS ask for Rosetta)"
clang -O2 -arch "$ARCH" -mmacosx-version-min=12.0 -o "$APP/Contents/MacOS/ram-health" "$PKG/launcher.c"

echo "▶ Make the icon"
# Swift keeps the corners transparent; qlmanage (no Xcode tools) fills them with white
if ! swift "$PKG/render-icon.swift" "$ROOT/web/icon.svg" "$WORK/icon.svg.png" 2>/dev/null; then
  cp "$ROOT/web/icon.svg" "$WORK/icon.svg"
  qlmanage -t -s 1024 -o "$WORK" "$WORK/icon.svg" >/dev/null 2>&1
fi
SET="$WORK/AppIcon.iconset"
mkdir -p "$SET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$WORK/icon.svg.png" --out "$SET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$WORK/icon.svg.png" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$APP/Contents/Resources/AppIcon.icns"

cat >"$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>local.$ID</string>
  <key>CFBundleExecutable</key><string>ram-health</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>RAMHealthBuild</key><string>$BUILD</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
</dict></plist>
EOF

echo "▶ Sign ad hoc (no Developer ID)"
codesign --force --deep -s - "$APP"

echo "▶ Make the DMG"
ln -s /Applications "$WORK/stage/Applications"
mkdir -p "$DIST"
rm -f "$DMG"
hdiutil create -volname "$NAME" -srcfolder "$WORK/stage" -ov -format UDZO "$DMG" >/dev/null
echo "✔ $DMG ($VERSION, build $BUILD)"
