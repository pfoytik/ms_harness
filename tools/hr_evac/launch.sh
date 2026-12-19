#!/usr/bin/env bash
# Launch ms_harness stages for the Hampton Roads evacuation adapter, detached.
# usage: launch.sh screen        # Morris screen (10 trajectories x 12 = 120 runs)
#        launch.sh run           # manual-AI discovery campaign (3 sweeps)
#        launch.sh run-resume    # continue that campaign after an interruption
#        launch.sh screen-resume # finish an interrupted Morris screen
# Logs: $LOG_DIR/harness_<stage>.log (LOG_DIR defaults to the current directory)
set -euo pipefail
H="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CFG=$H/tools/hr_evac/harness_config.local.json
SCREEN_CFG=$H/tools/hr_evac/harness_config.screen.local.json  # closure_threshold 0.5
DB=hr_evac.db                 # -> $H/db/hr_evac.db
WORKERS=${WORKERS:-16}
TIMEOUT=25200                 # 7 h per scenario (default 120 s would kill every run)
LOG="${LOG_DIR:-$PWD}/harness_$1.log"
cd "$H"
case "$1" in
  screen)
    setsid nohup .venv/bin/python harness.py screen --config "$SCREEN_CFG" --db hr_evac_screen.db \
      --trajectories ${TRAJ:-10} --levels 4 --seed 42 \
      --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  run)
    HARNESS_AI_MODE=manual HARNESS_AI_EXCHANGE_DIR=$H/ai_exchange/hr_evac \
    setsid nohup .venv/bin/python harness.py run --config "$CFG" --db "$DB" \
      --sweeps 3 --yes --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  run-resume)
    HARNESS_AI_MODE=manual HARNESS_AI_EXCHANGE_DIR=$H/ai_exchange/hr_evac \
    setsid nohup .venv/bin/python harness.py run --config "$CFG" --db "$DB" --resume \
      --sweeps 3 --yes --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  screen-resume)
    setsid nohup .venv/bin/python harness.py resume --config "$SCREEN_CFG" --db hr_evac_screen.db \
      --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  *) echo "usage: $0 screen|run|run-resume|screen-resume"; exit 1 ;;
esac
echo "launched $1 (pid $!), log $LOG"
