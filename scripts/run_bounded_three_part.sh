#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

echo "Waiting for current bounded campaign to finish..."
while pgrep -f 'run_campaign.sh.*bounded_logodds_25|harness.py run --config tools/bayes_sampler/harness_config.bounded_logodds_25.json' >/dev/null; do
  sleep 20
done
echo "Current bounded campaign finished at $(date -Is)"

for seed in 101 202 303; do
  cfg="tools/bayes_sampler/harness_config.bounded_lhs_seed${seed}.json"
  db="bounded_lhs_seed${seed}"
  echo "=== LHS seed ${seed}: $(date -Is) ==="
  .venv/bin/python harness.py run --config "$cfg" --db "$db" --sweeps 1 --yes --no-ai
done

echo "=== Focused arms: $(date -Is) ==="
.venv/bin/python scripts/run_bounded_focused.py --per-arm 300 --seeds 101,202,303

echo "=== Three-part bounded experiment complete: $(date -Is) ==="
