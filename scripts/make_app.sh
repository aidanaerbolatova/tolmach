#!/bin/bash
# Builds ~/Applications/Tolmach.app: an icon for the Dock and Launchpad that
# starts Tolmach from this project folder, without opening Terminal.
#
# The bundle holds no copy of the code. It points at this folder's .venv, so
# after `git pull` or any edit you just restart the app. Run this script again
# only if the project folder moves or `uv sync` recreated .venv with another
# Python. Output of the app goes to ~/Library/Logs/Tolmach.log.
#
# How it shows up as "Tolmach" and not as "Python": macOS takes the app name
# and icon from the bundle the running program lives in. So the bundle holds a
# link to the Python interpreter (Contents/MacOS/tolmach-python) plus the venv
# marker file (Contents/pyvenv.cfg) and a link to the venv's packages
# (Contents/lib). Python started through that link finds the packages, and
# macOS sees a program inside Tolmach.app.

set -euo pipefail

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
APP="${1:-$HOME/Applications/Tolmach.app}"
VENV="$PROJECT/.venv"

if [ ! -x "$VENV/bin/python" ]; then
  echo "No .venv in $PROJECT. Run 'uv sync' first." >&2
  exit 1
fi
if [ ! -f "$PROJECT/frontend/vendor/xterm.js" ]; then
  echo "Frontend libraries are missing. Run ./scripts/fetch_vendor.sh first." >&2
  exit 1
fi

# Follow one link only: uv points .venv at ".../cpython-3.12-macos-..." and moves
# that link itself on patch updates, so the app keeps working after them.
PYTHON="$(readlink "$VENV/bin/python")"
case "$PYTHON" in /*) ;; *) PYTHON="$VENV/bin/$PYTHON" ;; esac
VERSION="$("$VENV/bin/python" -c 'import tolmach; print(tolmach.__version__)')"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# Icon: draw a 1024px PNG, cut it into the sizes macOS wants, pack into .icns.
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
"$VENV/bin/python" "$PROJECT/scripts/make_icon.py" "$WORK/icon.png"
mkdir "$WORK/Tolmach.iconset"
for size in 16 32 128 256 512; do
  sips -z $size $size "$WORK/icon.png" --out "$WORK/Tolmach.iconset/icon_${size}x${size}.png" >/dev/null
  double=$((size * 2))
  sips -z $double $double "$WORK/icon.png" --out "$WORK/Tolmach.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$WORK/Tolmach.iconset" -o "$APP/Contents/Resources/Tolmach.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Tolmach</string>
  <key>CFBundleDisplayName</key><string>Tolmach</string>
  <key>CFBundleIdentifier</key><string>dev.tolmach.app</string>
  <key>CFBundleExecutable</key><string>Tolmach</string>
  <key>CFBundleIconFile</key><string>Tolmach</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

# The interpreter and the venv, seen from inside the bundle.
ln -s "$PYTHON" "$APP/Contents/MacOS/tolmach-python"
cp "$VENV/pyvenv.cfg" "$APP/Contents/pyvenv.cfg"
ln -s "$VENV/lib" "$APP/Contents/lib"

# The program macOS runs when you click the icon.
cat > "$APP/Contents/MacOS/Tolmach" <<LAUNCHER
#!/bin/bash
# Apps started from the Dock get a bare environment: no PATH from your shell
# profile, sometimes no SHELL or LANG. Give the terminal sensible defaults;
# zsh then reads your own profile as usual.
export SHELL="\${SHELL:-/bin/zsh}"
export LANG="\${LANG:-en_US.UTF-8}"
export PATH="/opt/homebrew/bin:/usr/local/bin:\$PATH"
cd "\$HOME"
exec "\$(dirname "\$0")/tolmach-python" -m tolmach >>"\$HOME/Library/Logs/Tolmach.log" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/Tolmach"

# Tell Finder and the Dock about the new icon.
touch "$APP"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP" || true

echo "Built $APP"
