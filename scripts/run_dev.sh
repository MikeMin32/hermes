#!/usr/bin/env bash
# Start Hermes Relay in local development mode (long polling).
#
# Does not modify .env, does not use sudo/root, and does not open HTTP ports.
# Requires BOT_TOKEN and ALLOWED_USER_IDS in the ignored .env (or the process env).
#
# Note: only one long-polling process may use a given bot token at a time.
# Stop any other Hermes instance before running this script.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "$(id -u)" -eq 0 ]]; then
  echo "Refusing to run as root." >&2
  exit 2
fi

if [[ -d "$ROOT/.venv" ]]; then
  # shellcheck disable=SC1091
  source "$ROOT/.venv/bin/activate"
elif [[ -d "$ROOT/venv" ]]; then
  # shellcheck disable=SC1091
  source "$ROOT/venv/bin/activate"
fi

if ! python -c "import aiogram, pydantic, dotenv, aiosqlite" 2>/dev/null; then
  echo "Missing dependencies. Install with:" >&2
  echo "  python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt" >&2
  exit 2
fi

mkdir -p "$ROOT/.local"
chmod 750 "$ROOT/.local" 2>/dev/null || true

# Non-secret development defaults. Existing process env and .env.development win
# over these for keys already set; secrets stay in .env.
export HERMES_ENV="${HERMES_ENV:-development}"
export HERMES_VM_FEATURE_ENABLED="${HERMES_VM_FEATURE_ENABLED:-false}"
export HERMES_DATABASE_PATH="${HERMES_DATABASE_PATH:-./.local/hermes-dev.db}"

if [[ "${HERMES_ENV}" != "development" ]]; then
  echo "scripts/run_dev.sh requires HERMES_ENV=development (got ${HERMES_ENV})." >&2
  exit 2
fi

if [[ "${HERMES_VM_FEATURE_ENABLED}" != "false" ]]; then
  echo "scripts/run_dev.sh expects HERMES_VM_FEATURE_ENABLED=false for local use." >&2
  exit 2
fi

exec python "$ROOT/app.py"
