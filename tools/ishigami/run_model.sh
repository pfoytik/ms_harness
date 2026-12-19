#!/usr/bin/env bash
set -euo pipefail
mkdir -p "$3"
exec python3 -I "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/model.py" "$1" "$2" "$3"
