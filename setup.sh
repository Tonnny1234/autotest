#!/usr/bin/env bash
# One-time setup for the AI Test Automation Platform.
set -euo pipefail
cd "$(dirname "$0")"

echo "==> Python dependencies"
python3 -m venv .venv 2>/dev/null || true
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt

echo "==> Playwright (Node)"
if ! command -v npm >/dev/null 2>&1; then
  echo "!! Node.js is required. Install Node 18+ from https://nodejs.org and re-run." >&2
  exit 1
fi
(cd runner && npm install --no-audit --no-fund)
(cd runner && npx playwright install chromium)

echo "==> Config"
[ -f .env ] || cp .env.example .env

echo "==> Sample data"
python samples/make_samples.py

cat <<'EOF'

Setup complete.

  source .venv/bin/activate
  uvicorn backend.main:app --reload --port 8000

then open http://127.0.0.1:8000

For fully local AI:  ollama pull qwen2.5-coder:7b   (and set LLM_PROVIDER=ollama in .env)
EOF
