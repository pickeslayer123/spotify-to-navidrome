#!/usr/bin/env bash
# Linux/macOS launcher.
#   ./run.sh setup        # bootstrap deps + ffmpeg
#   ./run.sh scan
#   ./run.sh download --workers 3
set -euo pipefail

cd "$(dirname "$0")"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info[0]==3 else 1)'; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "No Python 3 found. Install python3 (3.9+)." >&2
  exit 1
fi

if [ "${1:-}" = "setup" ]; then
  "$PY" bootstrap.py
else
  "$PY" fetch.py "$@"
fi
