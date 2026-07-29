#!/usr/bin/env bash
# One-click launcher for macOS and Linux.
set -euo pipefail

cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

if [ ! -f models.json ] && [ -z "${VLM_MODELS:-}" ]; then
  echo "缺少模型配置：请复制 models.example.json 为 models.json 并填入你的模型名称。"
  exit 2
fi

if [ -z "${VLM_API_BASE_URL:-}" ] || [ -z "${VLM_API_KEY:-}" ]; then
  echo "缺少接口配置：请复制 .env.example 为 .env 并填入 VLM_API_BASE_URL 与 VLM_API_KEY。"
  exit 2
fi

"$PYTHON_BIN" -m pip install --quiet --user -r requirements.txt
exec "$PYTHON_BIN" -u screen_solver_server.py "$@"
