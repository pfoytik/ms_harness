#!/usr/bin/env bash
# Launch ms_harness stages for the Hampton Roads evacuation adapter, detached.
# usage: launch.sh screen        # Morris screen (10 trajectories x 12 = 120 runs)
#        launch.sh run           # manual-AI discovery campaign (3 sweeps)
#        launch.sh run-resume    # continue that campaign after an interruption
#        launch.sh screen-resume # finish an interrupted Morris screen
#        launch.sh fleet-screen | fleet-run | fleet-run-resume | fleet-screen-resume
#                                # same, in fleet mode: 'scenario' input over 6 base scenarios,
#                                # critical metric added_clearance_h, own DBs, 9.5 h timeout
#        launch.sh bands-run | bands-run-resume
#                                # band mode: band1..4_loss capacity inputs, no closures, own DB
#        launch.sh lanes-run | lanes-run-resume
#                                # fleet mode with three-state corridors (open / one lane / closed)
#        launch.sh arterials-sweep | arterials-sweep-resume
#                                # lanes mode + 2 main routes + 5 arterials: wide sweep only, no AI step
# Logs: $LOG_DIR/harness_<stage>.log (LOG_DIR defaults to the current directory)
set -euo pipefail
H="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CFG=$H/tools/hr_evac/harness_config.local.json
SCREEN_CFG=$H/tools/hr_evac/harness_config.screen.local.json  # closure_threshold 0.5
DB=hr_evac.db                 # -> $H/db/hr_evac.db
WORKERS=${WORKERS:-16}
TIMEOUT=25200                 # 7 h per scenario (default 120 s would kill every run)
case "$1" in fleet-*)
  CFG=$H/tools/hr_evac/harness_config.fleet.local.json
  SCREEN_CFG=$H/tools/hr_evac/harness_config.fleet.screen.local.json
  DB=hr_evac_fleet.db
  SCREEN_DB=hr_evac_fleet_screen.db
  XCHG=hr_evac_fleet
  TIMEOUT=34200 ;;            # 9.5 h; engine_timeout 9h in the config
bands-*)
  CFG=$H/tools/hr_evac/harness_config.bands.local.json
  DB=hr_evac_bands.db
  SCREEN_DB=none             # no screen stage in band mode
  XCHG=hr_evac_bands
  TIMEOUT=34200 ;;
lanes-*)
  CFG=$H/tools/hr_evac/harness_config.lanes.local.json
  DB=hr_evac_lanes.db
  SCREEN_DB=none             # no screen stage in lanes mode
  XCHG=hr_evac_lanes
  TIMEOUT=34200 ;;
arterials-*)
  CFG=$H/tools/hr_evac/harness_config.arterials.local.json
  DB=hr_evac_arterials.db
  SCREEN_DB=none
  XCHG=hr_evac_arterials
  TIMEOUT=34200 ;;
*) SCREEN_DB=hr_evac_screen.db; XCHG=hr_evac ;;
esac
LOG="${LOG_DIR:-$PWD}/harness_$1.log"
cd "$H"
case "$1" in
  screen|fleet-screen)
    setsid nohup .venv/bin/python harness.py screen --config "$SCREEN_CFG" --db "$SCREEN_DB" \
      --trajectories ${TRAJ:-10} --levels 4 --seed 42 \
      --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  run|fleet-run|bands-run|lanes-run)
    HARNESS_AI_MODE=manual HARNESS_AI_EXCHANGE_DIR=$H/ai_exchange/$XCHG \
    setsid nohup .venv/bin/python harness.py run --config "$CFG" --db "$DB" \
      --sweeps 3 --yes --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  run-resume|fleet-run-resume|bands-run-resume|lanes-run-resume)
    HARNESS_AI_MODE=manual HARNESS_AI_EXCHANGE_DIR=$H/ai_exchange/$XCHG \
    setsid nohup .venv/bin/python harness.py run --config "$CFG" --db "$DB" --resume \
      --sweeps 3 --yes --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  arterials-sweep|arterials-sweep-resume)
    RESUME=; [ "$1" = arterials-sweep-resume ] && RESUME=--resume
    setsid nohup .venv/bin/python harness.py run --config "$CFG" --db "$DB" $RESUME \
      --sweeps 1 --no-ai --yes --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  screen-resume|fleet-screen-resume)
    setsid nohup .venv/bin/python harness.py resume --config "$SCREEN_CFG" --db "$SCREEN_DB" \
      --workers "$WORKERS" --timeout "$TIMEOUT" > "$LOG" 2>&1 < /dev/null & ;;
  *) echo "usage: $0 [fleet-]screen|[fleet-|bands-|lanes-]run|[fleet-|bands-|lanes-]run-resume|[fleet-]screen-resume|arterials-sweep|arterials-sweep-resume"; exit 1 ;;
esac
echo "launched $1 (pid $!), log $LOG"
