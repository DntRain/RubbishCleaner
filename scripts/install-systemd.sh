#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

ON_CALENDAR="${1:-*-*-* 03:30:00}"

PYTHONPATH="${PROJECT_ROOT}/src" python3 -m rubbish_cleaner install-timer \
  --on-calendar "${ON_CALENDAR}" \
  --enable
