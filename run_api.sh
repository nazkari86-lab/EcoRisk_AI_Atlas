#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export VIRTUAL_ENV="$PWD/.venv"
export PATH="$VIRTUAL_ENV/bin:$PATH"
# WeasyPrint / pango native libs (Homebrew on macOS — must be set before Python starts)
exec env DYLD_LIBRARY_PATH="/opt/homebrew/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}" \
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
