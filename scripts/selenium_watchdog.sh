#!/usr/bin/env bash
# Restart the single-slot Selenium node if its active session becomes
# unresponsive. Selenium 4.52 can leave a stuck session in the slot after its
# HTTP client executor dies; DELETE /session then returns RejectedExecutionException
# and only a container restart clears the slot.
set -u

ROOT="/root/BiliBili-Lucky-Draw"
SEL_URL="http://127.0.0.1:5555"
LOCK="/tmp/bili-selenium-watchdog.lock"
LOG="/var/log/bili-selenium-watchdog.log"

exec 9>"$LOCK"
if ! flock -n 9; then
  exit 0
fi

log() {
  printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >> "$LOG"
}

restart_grid() {
  log "restarting bili-selenium: $1"
  (cd "$ROOT" && docker compose restart bili-selenium >/dev/null 2>&1)
  sleep 8
}

if ! status_json=$(curl -fsS --max-time 8 "$SEL_URL/status" 2>/dev/null); then
  restart_grid "status endpoint unavailable"
  exit 0
fi

session_id=$(printf '%s' "$status_json" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    for node in data.get("value", {}).get("nodes", []):
        for slot in node.get("slots", []):
            session = slot.get("session") or {}
            sid = session.get("sessionId")
            caps = session.get("capabilities") or {}
            # Ignore the Selenium short-lived "reserved" placeholder. It has a
            # session id but no capabilities and /url legitimately returns 404
            # while the real browser session is being allocated.
            if sid and caps:
                print(sid)
                break
except Exception:
    pass
' | head -1)

if [ -z "$session_id" ]; then
  exit 0
fi

# Probe the WebDriver session twice. A healthy browser can be busy briefly;
# two consecutive failed probes indicate a dead executor/session.
for attempt in 1 2; do
  probe=$(curl -sS --max-time 15 -w '\n%{http_code}' \
    "$SEL_URL/session/$session_id/url" 2>/dev/null || true)
  code=$(printf '%s\n' "$probe" | tail -1)
  body=$(printf '%s\n' "$probe" | sed '$d')
  if [ "$code" = "200" ] && printf '%s' "$body" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    value = data.get("value")
    raise SystemExit(0 if isinstance(value, str) else 1)
except Exception:
    raise SystemExit(1)
'; then
    exit 0
  fi
  if [ "$attempt" = "1" ]; then
    sleep 10
  fi
done

restart_grid "session $session_id failed two liveness probes (last http=$code)"
