#!/usr/bin/env bash
# Start StudyLab locally: database + backend (:8000) + frontend (:3000). Ctrl+C stops everything.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"

if [ ! -f "$ROOT/backend/.env" ]; then
  cp "$ROOT/backend/.env.example" "$ROOT/backend/.env"
  echo "Created backend/.env - set NVIDIA_API_KEY there (or PROVIDER=fake) and run ./dev.sh again."
  exit 1
fi

echo "==> database"
docker compose -f "$ROOT/docker-compose.yml" up -d --wait db

echo "==> dependencies"
uv sync --project "$ROOT/backend" --quiet
[ -d "$ROOT/frontend/node_modules" ] || npm --prefix "$ROOT/frontend" install

trap 'kill 0' EXIT INT TERM

echo "==> backend  http://localhost:8000"
(cd "$ROOT/backend" && uv run uvicorn app.main:app --reload --port 8000) &

echo "==> frontend http://localhost:3000"
(cd "$ROOT/frontend" && npm run dev) &

wait
