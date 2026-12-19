#!/usr/bin/env bash
# Block until the harness writes a manual-mode AI request that has no response yet,
# or the campaign process exits. Prints which, then exits (one notification per event).
# usage: wait_for_ai_request.sh [exchange_dir] [campaign_pid]
EX="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/ai_exchange/hr_evac}"
PID="${2:-$(pgrep -f 'harness.py run --config' | head -1)}"
mkdir -p "$EX"
while true; do
  for r in $(ls "$EX"/request_*.md 2>/dev/null | sort); do
    resp="${r/request_/response_}"
    if [ ! -e "$resp" ]; then
      sleep 2   # let the harness finish writing the prompt
      echo "AI REQUEST PENDING: $r ($(date +%H:%M:%S)); reply goes to $resp"; exit 0
    fi
  done
  if [ -n "$PID" ] && ! kill -0 "$PID" 2>/dev/null; then
    echo "CAMPAIGN PROCESS $PID EXITED ($(date +%H:%M:%S))"; exit 0
  fi
  sleep 3
done
