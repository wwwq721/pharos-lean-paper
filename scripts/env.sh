#!/usr/bin/env bash
# Optional environment helper; source it without starting a service or model.
PHAROS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
export PHAROS_ROOT
export PHAROS_CONFIG="${PHAROS_CONFIG:-$PHAROS_ROOT/config/pharos.json}"
export PHAROS_API_URL="${PHAROS_API_URL:-http://127.0.0.1:8765}"
export PHAROS_ROLE="${PHAROS_ROLE:-researcher}"

if [ -z "${PHAROS_PY:-}" ]; then
  if [ -x "$PHAROS_ROOT/runtime/venv/bin/python" ]; then
    PHAROS_PY="$PHAROS_ROOT/runtime/venv/bin/python"
  else
    PHAROS_PY="$(command -v python3 || true)"
  fi
fi
export PHAROS_PY

if [ "${PHAROS_ENV_VERBOSE:-0}" = "1" ]; then
  printf '%s\n' "PHAROS_ROOT=$PHAROS_ROOT" "PHAROS_PY=$PHAROS_PY" "PHAROS_API_URL=$PHAROS_API_URL"
fi
