#!/bin/bash
# Removes the Free Space app and its daily background pass.
#
# Your files are not touched. Whatever was offloaded stays in iCloud Drive/Mac-offload, and the
# links at the old places keep working. To bring a file back to the Mac first, run
#   "/Applications/Free Space.app/Contents/Resources/icloud-offload.py" --restore <path>
# before uninstalling. Settings and the offload log stay in
#   ~/Library/Application Support/icloud-offload   and   ~/Library/Logs/icloud-offload.log
set -euo pipefail

APP="/Applications/Free Space.app"
LABEL="io.github.darkedid89.freespace.offload"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
rm -rf "$APP"
echo "Free Space is removed. Offloaded files remain in iCloud Drive/Mac-offload."
