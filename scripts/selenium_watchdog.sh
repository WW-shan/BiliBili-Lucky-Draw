#!/usr/bin/env bash
# Restart the single-slot Selenium node if its active session becomes
# unresponsive. Selenium 4.52 can leave a stuck session in the slot after its
# HTTP client executor dies; DELETE /session then returns RejectedExecutionException
# and only a container restart clears the slot.
set -u

ROOT="${BILI_WATCHDOG_ROOT:-/root/BiliBili-Lucky-Draw}"
SEL_URL="${BILI_WATCHDOG_SELENIUM_URL:-http://127.0.0.1:5555}"
LOCK="${BILI_WATCHDOG_LOCK:-/tmp/bili-selenium-watchdog.lock}"
LOG="${BILI_WATCHDOG_LOG:-/var/log/bili-selenium-watchdog.log}"
RESTART_STAMP="${BILI_WATCHDOG_RESTART_STAMP:-/tmp/bili-selenium-watchdog.last_restart}"
RESTART_REQUEST="${BILI_WATCHDOG_RESTART_REQUEST:-$ROOT/Log/selenium_restart_requested}"
# WebDriver commands are serialized. A legitimate page/script command may
# remain busy for up to the worker's 90-second script timeout, so a short
# probe timeout creates false positives and kills healthy actions. Allow the
# in-flight command to finish before treating the session as unresponsive.
PROBE_TIMEOUT_SECONDS="${BILI_WATCHDOG_PROBE_TIMEOUT_SECONDS:-600}"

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
  date +%s > "$RESTART_STAMP"
  sleep 10
}

# A worker that cannot create a session writes this marker after it has
# exhausted its own cleanup path. Consume it only when the worker explicitly
# asks for a reset; never probe/restart a healthy but busy session from cron.
if [ -f "$RESTART_REQUEST" ]; then
  rm -f "$RESTART_REQUEST"
  restart_grid "worker requested selenium session reset"
  exit 0
fi

# Do not fight Docker while a previous restart is still booting.
if [ -f "$RESTART_STAMP" ]; then
  last_restart=$(cat "$RESTART_STAMP" 2>/dev/null || echo 0)
  now=$(date +%s)
  if [ "$last_restart" -gt 0 ] 2>/dev/null && [ $((now - last_restart)) -lt 120 ]; then
    exit 0
  fi
fi

get_status() {
  for _ in 1 2 3; do
    if curl -fsS --max-time 8 "$SEL_URL/status" 2>/dev/null; then
      return 0
    fi
    sleep 4
  done
  return 1
}

if ! status_json=$(get_status); then
  restart_grid "status endpoint unavailable after retries"
  exit 0
fi

get_session_id() {
  printf '%s' "$1" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    for node in data.get("value", {}).get("nodes", []):
        for slot in node.get("slots", []):
            session = slot.get("session") or {}
            sid = session.get("sessionId")
            caps = session.get("capabilities") or {}
            # Ignore the Selenium short-lived reserved placeholder. It has a
            # session id but no capabilities and /url legitimately returns 404
            # while the real browser session is being allocated.
            if sid and sid != "reserved" and caps and (
                caps.get("chrome") or caps.get("se:cdp")
            ):
                print(sid)
                break
except Exception:
    pass
' | head -1
}

session_id=$(get_session_id "$status_json")

if [ -z "$session_id" ]; then
  exit 0
fi

# Give the in-flight WebDriver command the full script-timeout window to
# finish. Probing with a shorter timeout aborts the upstream HTTP request and
# can turn a healthy long-running share/comment command into a dead session.
probe=$(curl -sS --max-time "$PROBE_TIMEOUT_SECONDS" -w '\n%{http_code}' \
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

# A normal worker can quit between the initial status read and our probes.
# Re-read the slot before restarting: if the session disappeared or changed,
# this was a normal close, not a stuck session.
if ! latest_status=$(get_status); then
  log "status unavailable during final check; not restarting"
  exit 0
fi
current_session_id=$(get_session_id "$latest_status")
if [ -z "$current_session_id" ] || [ "$current_session_id" != "$session_id" ]; then
  exit 0
fi
restart_grid "session $session_id failed a full-timeout liveness probe (last http=$code)"
