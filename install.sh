#!/bin/bash
# Free Space installer: builds the app from source into /Applications and schedules the daily pass.
# Needs the Xcode Command Line Tools (swiftc and /usr/bin/python3):  xcode-select --install
#
#   ./install.sh                       build and install
#   ./install.sh --folder ~/Projects   ...and start watching that folder for large idle files
#   ./install.sh --time 09:30          run the daily background pass at this time (default 12:40)
#   ./install.sh --no-agent            the app only, without the daily background pass
#
# Running it again updates the app in place; settings and the offload log are kept.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="/Applications/Free Space.app"
LABEL="io.github.darkedid89.freespace.offload"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
AGENT=1
TIME="12:40"
FOLDERS=()

while [ $# -gt 0 ]; do
  case "$1" in
    --folder)
      [ $# -ge 2 ] || { echo "--folder needs a path" >&2; exit 2; }
      FOLDERS+=("$2"); shift 2 ;;
    --time)
      [ $# -ge 2 ] || { echo "--time needs a time like 09:30" >&2; exit 2; }
      TIME="$2"; shift 2 ;;
    --no-agent) AGENT=0; shift ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

case "$TIME" in
  [0-9]:[0-5][0-9]|[01][0-9]:[0-5][0-9]|2[0-3]:[0-5][0-9]) ;;
  *) echo "--time must look like 09:30" >&2; exit 2 ;;
esac
HOUR=$((10#${TIME%%:*}))
MINUTE=$((10#${TIME##*:}))

command -v swiftc >/dev/null 2>&1 \
  || { echo "The Xcode Command Line Tools are missing. Run:  xcode-select --install" >&2; exit 1; }
/usr/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null \
  || { echo "/usr/bin/python3 (3.8 or newer) is missing. Run:  xcode-select --install" >&2; exit 1; }

echo "Building Free Space..."
BUILD="$(mktemp -d)"
trap 'rm -rf "$BUILD"' EXIT
B="$BUILD/Free Space.app"
mkdir -p "$B/Contents/MacOS" "$B/Contents/Resources"
cp "$ROOT/app/Info.plist" "$B/Contents/Info.plist"
cp "$ROOT/app/AppIcon.icns" "$B/Contents/Resources/"
cp -R "$ROOT/app/en.lproj" "$ROOT/app/ru.lproj" "$B/Contents/Resources/"
cp "$ROOT/engine/icloud-offload.py" "$B/Contents/Resources/"
swiftc -O "$ROOT/engine/icloud-tool.swift" -o "$B/Contents/Resources/icloud-tool"
swiftc -swift-version 5 -parse-as-library -O "$ROOT/app/FreeSpace.swift" -o "$B/Contents/MacOS/FreeSpace"
# Ad-hoc signature: enough to run on this Mac. macOS ties its privacy permissions to it,
# so after every rebuild it asks for folder access again.
codesign --force -s - "$B/Contents/Resources/icloud-tool" 2>/dev/null \
  && codesign --force -s - "$B" 2>/dev/null \
  || { echo "codesign failed" >&2; exit 1; }

# The installed copy is replaced only after a successful build.
mkdir -p "$APP"
rsync -a --delete "$B/" "$APP/"
touch "$APP"
echo "Installed: $APP"

ENGINE="$APP/Contents/Resources/icloud-offload.py"
if [ ${#FOLDERS[@]} -gt 0 ]; then
  for f in "${FOLDERS[@]}"; do
    if /usr/bin/python3 "$ENGINE" --lang en --add-folder "$f" >/dev/null; then
      echo "Watching: $f"
    fi
  done
fi

if [ "$AGENT" = 1 ]; then
  mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$APP/Contents/MacOS/FreeSpace</string>
    <string>--agent</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key><integer>$HOUR</integer>
    <key>Minute</key><integer>$MINUTE</integer>
  </dict>
  <key>RunAtLoad</key><false/>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/icloud-offload.out.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/icloud-offload.out.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "Daily pass scheduled for $TIME ($LABEL)."
fi

echo
echo "Done. Open Free Space from Applications."
echo "On the first scan macOS asks for access to your folders and iCloud Drive: allow it."
