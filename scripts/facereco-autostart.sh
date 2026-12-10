#!/usr/bin/env bash
# FaceReco launcher for desktop autostart (and manual restarts).
#
# - Stops any running FaceReco (Electron + the backend it spawned) first.
# - Rebuilds the frontend only when its sources are newer than the build.
# - Restarts the app if it crashes; a normal window close (exit 0) ends the loop.
#
# Usage: scripts/facereco-autostart.sh [electron args, e.g. --fullscreen | --kiosk]
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/facereco"
LOG="$LOG_DIR/launcher.log"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

mkdir -p "$LOG_DIR"
[ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 5242880 ] && mv -f "$LOG" "$LOG.1"
exec >>"$LOG" 2>&1
log() { echo "[$(date '+%F %T')] $*"; }

stop_running() {
  local patterns=(
    "node $ROOT/electron/launch.cjs"
    "$ROOT/node_modules/electron/dist/electron"
    "uvicorn server:app --host 127.0.0.1 --port 8000"
  )
  local found=0
  for p in "${patterns[@]}"; do
    # Never match this launcher itself.
    for pid in $(pgrep -f -- "$p"); do
      [ "$pid" = "$$" ] && continue
      kill "$pid" 2>/dev/null && found=1
    done
  done
  if [ "$found" = 1 ]; then
    log "stopping previous FaceReco instance"
    for _ in $(seq 20); do
      pgrep -f -- "uvicorn server:app --host 127.0.0.1 --port 8000" >/dev/null \
        || pgrep -f -- "$ROOT/node_modules/electron/dist/electron" >/dev/null || return 0
      sleep 0.5
    done
    pkill -9 -f -- "$ROOT/node_modules/electron/dist/electron"
    pkill -9 -f -- "uvicorn server:app --host 127.0.0.1 --port 8000"
  fi
}

# Only one launcher loop at a time.
for pid in $(pgrep -f -- "$ROOT/scripts/facereco-autostart.sh"); do
  [ "$pid" != "$$" ] && kill "$pid" 2>/dev/null
done
stop_running

cd "$ROOT" || exit 1
if [ ! -f frontend/dist/index.html ] || \
   [ -n "$(find frontend/src frontend/index.html -newer frontend/dist/index.html -print -quit)" ]; then
  log "frontend changed; rebuilding"
  npm run build || log "frontend build failed; starting with the previous build"
fi

delay=5
while true; do
  log "starting FaceReco $*"
  started=$(date +%s)
  node "$ROOT/electron/launch.cjs" "$@"
  code=$?
  if [ "$code" = 0 ]; then
    log "FaceReco closed normally"
    break
  fi
  # A run that lasted a while resets the backoff.
  [ $(( $(date +%s) - started )) -gt 300 ] && delay=5
  log "FaceReco exited with code $code; restarting in ${delay}s"
  stop_running
  sleep "$delay"
  delay=$(( delay * 2 > 60 ? 60 : delay * 2 ))
done
