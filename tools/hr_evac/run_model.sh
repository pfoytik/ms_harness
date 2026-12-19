#!/usr/bin/env bash
# Hampton Roads evacuation executor.
# Usage: run_model.sh <spec_json> <scenario_id> <output_dir> [unused] [unused]
# The spec (from input_processor.process) carries the engine path and settings.
set -euo pipefail
SPEC="$1"; SCENARIO_ID="$2"; OUTPUT_DIR="$3"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$OUTPUT_DIR"
exec python3 -I "$HERE/build_and_run.py" "$SPEC" "$SCENARIO_ID" "$OUTPUT_DIR"
