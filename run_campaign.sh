#!/usr/bin/env bash
# run_campaign.sh — launch an ms_harness AI campaign against a chosen provider/model.
#
# Usage:
#   ./run_campaign.sh <model> <db-name> [provider=ppq] [sweeps=3]
#     provider: ppq (default) | maple
#   DRY_RUN=1 ./run_campaign.sh ...   → print resolved settings and exit
#
# Env overrides (optional):
#   HARNESS_MAX_TOKENS  — per-model token budget (sane default picked automatically)
#   HARNESS_TIMEOUT     — HTTP timeout seconds (default 300)
#   CONFIG              — harness config path (default tools/bayes_sampler/harness_config.local.json)
#
# Examples:
#   ./run_campaign.sh claude-sonnet-4.6 sonnet_demo          # ppq (default endpoint)
#   ./run_campaign.sh kimi-k3-1-pro maple_kimi maple 3       # local Maple TEE proxy
#
# Keys are read at runtime from ~/.openclaw/openclaw.json (never stored in this repo).
set -euo pipefail

MODEL="${1:?usage: run_campaign.sh <model> <db-name> [provider=ppq] [sweeps=3]}"
DB="${2:?usage: run_campaign.sh <model> <db-name> [provider=ppq] [sweeps=3]}"
DB="${DB%.db}"   # normalize: harness takes --db literally, keep names extension-free
PROVIDER="${3:-ppq}"
SWEEPS="${4:-3}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

CONFIG="${CONFIG:-tools/bayes_sampler/harness_config.local.json}"
OC_CONF="$HOME/.openclaw/openclaw.json"

key_for() {
  python3 -c "import json; print(json.load(open('$OC_CONF'))['models']['providers']['$1']['apiKey'])"
}

# Per-model token budgets: thinking models need room for reasoning + content.
# glm-5-3 capped at 8192: Maple's upstream gateway 504s on ~16k generations.
budget() {
  case "$1" in
    glm-5-3)                              echo 8192 ;;
    kimi-k3-1-pro)                        echo 16384 ;;
    glm-5-3-flash|inkling-2-small)        echo 12288 ;;
    deepseek-v4-1-flash|deepseek-v4-1-flash-1017-uncensored) echo 12288 ;;
    gpt-oss-120b|gpt-oss-safeguard-120b)  echo 8192 ;;
    *)                                    echo 4096 ;;
  esac
}
MAX_TOKENS="${HARNESS_MAX_TOKENS:-$(budget "$MODEL")}"
TIMEOUT="${HARNESS_TIMEOUT:-300}"

case "$PROVIDER" in
  maple)
    KEY="$(key_for maple)"
    export HARNESS_API_URL="${HARNESS_API_URL:-http://localhost:8080/v1/chat/completions}"
    ;;
  ppq)
    KEY="$(key_for ppq)"
    unset HARNESS_API_URL || true   # ppq is the harness's default endpoint
    ;;
  *)
    echo "unknown provider: $PROVIDER (use ppq or maple)" >&2
    exit 1
    ;;
esac

export ANTHROPIC_API_KEY="$KEY" HARNESS_API_FORMAT=openai HARNESS_MODEL="$MODEL"
export HARNESS_MAX_TOKENS="$MAX_TOKENS" HARNESS_TIMEOUT="$TIMEOUT"

if [ "${DRY_RUN:-0}" = "1" ]; then
  echo "model=$MODEL  provider=$PROVIDER  db=db/$DB.db  sweeps=$SWEEPS"
  echo "endpoint=${HARNESS_API_URL:-<ppq default: api.ppq.ai>}  max_tokens=$MAX_TOKENS  timeout=${TIMEOUT}s"
  echo "key=${KEY:0:6}…(resolved from openclaw.json)"
  exit 0
fi

DBPATH="db/$DB"
[ -f "$DBPATH.db" ] && DBPATH="$DBPATH.db"
echo "▶ campaign: model=$MODEL provider=$PROVIDER db=$DBPATH sweeps=$SWEEPS max_tokens=$MAX_TOKENS"
.venv/bin/python harness.py run --config "$CONFIG" --db "$DB" --sweeps "$SWEEPS" --yes

# Post-run AI summary: did the AI layer engage?
python3 - "$DBPATH" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
rows = db.execute("SELECT sweep_id, kind, length(content) FROM ai_outputs ORDER BY ai_output_id").fetchall()
print(f"\nAI outputs: {len(rows)}")
for r in rows:
    print(f"  sweep {r[0]} [{r[1]}] {r[2]} chars")
if not rows:
    print("  ⚠ none — AI layer did not engage (check log for 'AI ... failed')")
PY
