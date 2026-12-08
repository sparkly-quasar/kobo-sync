#!/bin/sh
# Auto-update: pull the latest KoboSync from GitHub and restart it.
# launchd runs this every hour (com.kobosync.update). It does nothing when
# there is nothing new, when KoboSync is busy (an upload, or the Kobo is
# syncing), or when this folder has local edits. A version that fails to
# import, or doesn't answer within 30 seconds of restarting, is rolled back.
# `update.sh --manual` (the Settings button) also says when there is nothing new.
#
# For tests: KOBOSYNC_RESTART replaces the restart command, and
# KOBOSYNC_HEALTH_SECONDS=0 skips waiting for the new version to answer.
set -u
cd "$(dirname "$0")" || exit 1
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
PY=.venv/bin/python
RESTART=${KOBOSYNC_RESTART:-launchctl kickstart -k "gui/$(id -u)/com.kobosync"}
HEALTH=${KOBOSYNC_HEALTH_SECONDS:-30}

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  log "local changes in this folder; not updating"; exit 0
fi
git fetch --quiet origin || { log "could not reach GitHub; will retry"; exit 0; }
old=$(git rev-parse HEAD)
new=$(git rev-parse '@{u}' 2>/dev/null) || { log "this branch does not track a remote branch"; exit 0; }
if [ "$old" = "$new" ]; then
  [ "${1:-}" = "--manual" ] && log "already up to date ($(git rev-parse --short HEAD))"
  exit 0
fi
git merge-base --is-ancestor "$old" "$new" || { log "local history differs from GitHub; not updating"; exit 0; }

url=$($PY -c "from kobosync import config; c = config.load(); print('http://%s:%s/api/status' % (c['host'], c['port']))" 2>/dev/null)
case "$(curl -fsS -m 5 "$url" 2>/dev/null)" in
  *'"busy":true'*) log "KoboSync is busy; will update later"; exit 0 ;;
esac

deps_changed=0
git diff --quiet "$old" "$new" -- requirements.txt || deps_changed=1

rollback() {
  log "version $(git rev-parse --short "$new") $1; rolling back to $(git rev-parse --short "$old")"
  git reset --hard --quiet "$old"
  [ "$deps_changed" = 1 ] && $PY -m pip install -q -r requirements.txt
}

git merge --ff-only --quiet "$new" || { log "could not fast-forward"; exit 1; }
ok=1
if [ "$deps_changed" = 1 ]; then $PY -m pip install -q -r requirements.txt || ok=0; fi
[ "$ok" = 1 ] && { $PY -c "import kobosync.app, kobosync.kobo_api" 2>/dev/null || ok=0; }
if [ "$ok" = 0 ]; then rollback "does not import"; exit 1; fi

if ! sh -c "$RESTART"; then log "restart command failed"; exit 1; fi

# Wait for the new version to answer; if it never does, go back.
short=$(git rev-parse --short HEAD)
i=0
while [ "$i" -lt "$HEALTH" ]; do
  case "$(curl -fsS -m 2 "$url" 2>/dev/null)" in
    *"\"version\":\"$short\""*) break ;;
  esac
  sleep 1; i=$((i + 1))
done
if [ "$HEALTH" -gt 0 ] && [ "$i" -ge "$HEALTH" ]; then
  rollback "did not start"
  sh -c "$RESTART" || log "restart command failed"
  exit 1
fi
log "updated $(git rev-parse --short "$old") -> $short"
