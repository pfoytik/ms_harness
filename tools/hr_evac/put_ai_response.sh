#!/usr/bin/env bash
# Deliver a manual-mode AI reply atomically: copy SRC to response_NNN.md.tmp in the
# exchange dir, then rename it into place, so the harness can never read a partial
# reply. If request_NNN.md asks for a proposal, SRC must be valid JSON with
# focus_parameters (checked before anything is moved into place).
# usage: put_ai_response.sh NNN SRC [exchange_dir]
set -euo pipefail
N=$(printf "%03d" "$((10#$1))"); SRC="$2"
EX="${3:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/ai_exchange/hr_evac}"
REQ="$EX/request_$N.md"; RESP="$EX/response_$N.md"; TMP="$RESP.tmp"
[ -f "$REQ" ]  || { echo "no $REQ" >&2; exit 1; }
[ -e "$RESP" ] && { echo "$RESP already exists; not overwriting" >&2; exit 1; }
[ -s "$SRC" ]  || { echo "$SRC is empty" >&2; exit 1; }
if grep -q '"focus_parameters"' "$REQ"; then
  python3 -I -c '
import json, sys
t = open(sys.argv[1]).read().strip()
if t.startswith("```"):
    t = t.strip("`").split("\n", 1)[1]
d = json.loads(t)
assert isinstance(d.get("focus_parameters"), dict), "focus_parameters must be an object"
for k, v in d["focus_parameters"].items():
    assert set(v) <= {"lower", "upper"}, f"{k}: only lower/upper allowed"
print("proposal JSON ok:", ", ".join(d["focus_parameters"]) or "(empty box)")
' "$SRC"
fi
cp "$SRC" "$TMP" && sync "$TMP" && mv -f "$TMP" "$RESP"
echo "delivered $RESP ($(wc -c < "$RESP") bytes)"
