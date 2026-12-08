#!/bin/sh
# Install KoboSync on this Mac: dependencies, start at login, hourly auto-update.
# Safe to run again.
set -e
cd "$(dirname "$0")"
DIR=$(pwd)
AGENTS="$HOME/Library/LaunchAgents"
./setup.sh
mkdir -p "$AGENTS"
for name in com.kobosync com.kobosync.update; do
  sed "s|KOBOSYNC_DIR|$DIR|g" "$name.plist" > "$AGENTS/$name.plist"
  launchctl bootout "gui/$(id -u)/$name" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$AGENTS/$name.plist"
done
echo "KoboSync is running and will start at login. It checks GitHub for updates every hour."
echo "Logs: $DIR/kobosync.log and $DIR/update.log"
