#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/Users/dulatnurlanuly/Downloads/ecorisk-ai-atlas"
URL="http://127.0.0.1:8020"
LOG_FILE="$PROJECT_DIR/exports/api-launcher.log"

cd "$PROJECT_DIR"
mkdir -p exports

if ! curl --max-time 2 -fsS "$URL/api/health" >/dev/null 2>&1; then
  if [ ! -x "$PROJECT_DIR/scripts/run_api.sh" ]; then
    echo "Missing scripts/run_api.sh"
    exit 1
  fi
  nohup "$PROJECT_DIR/scripts/run_api.sh" >"$LOG_FILE" 2>&1 &
  for _ in $(seq 1 30); do
    if curl --max-time 2 -fsS "$URL/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
fi

echo "EcoRisk AI Atlas opened: $URL"
open "$URL/" >/dev/null 2>&1 &
exit 0
