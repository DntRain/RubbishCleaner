#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
TARGET="${BIN_DIR}/rubbish-cleaner"

mkdir -p "${BIN_DIR}"

PYTHON_BIN="/usr/bin/python3"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

cat > "${TARGET}" <<EOF
#!${PYTHON_BIN}
import sys

sys.path.insert(0, "${PROJECT_ROOT}/src")

from rubbish_cleaner.cli import main

raise SystemExit(main())
EOF

chmod +x "${TARGET}"
echo "已安装 CLI 命令: ${TARGET}"
