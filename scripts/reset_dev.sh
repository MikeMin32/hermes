#!/usr/bin/env bash
# Remove only the repository-local .local/ development runtime directory.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL_DIR="$ROOT/.local"

if [[ "$(id -u)" -eq 0 ]]; then
  echo "Refusing to run as root." >&2
  exit 2
fi

if [[ ! -d "$LOCAL_DIR" ]]; then
  echo "Nothing to reset: .local/ does not exist."
  exit 0
fi

# Resolve and confirm we are deleting exactly ROOT/.local — never follow env paths.
RESOLVED_LOCAL="$(cd "$LOCAL_DIR" && pwd -P)"
RESOLVED_ROOT="$(cd "$ROOT" && pwd -P)"
EXPECTED="${RESOLVED_ROOT}/.local"

if [[ "$RESOLVED_LOCAL" != "$EXPECTED" ]]; then
  echo "Refusing to delete unexpected path: $RESOLVED_LOCAL" >&2
  exit 2
fi

rm -rf -- "$RESOLVED_LOCAL"
echo "Removed local development state under .local/"
