#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
FLYAI_DIR="${REPO_ROOT}/tools/mcp_servers/flyai"

if ! command -v npm >/dev/null 2>&1; then
  echo "npm is required to install the FlyAI MCP server." >&2
  exit 1
fi

cd "${FLYAI_DIR}"
if [[ -f package-lock.json ]]; then
  npm ci --no-audit --no-fund
else
  npm install --no-audit --no-fund
fi

echo "FlyAI MCP server installed at ${FLYAI_DIR}/node_modules/flyai-mcp-server/src/index.js"
