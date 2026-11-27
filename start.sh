#!/usr/bin/env bash
# Lance JobSwipe : crée l'environnement Python si besoin, démarre le serveur et ouvre le navigateur.
set -e
cd "$(dirname "$0")"
PORT="${PORT:-8000}"

if [ ! -x .venv/bin/python ]; then
  echo "Première installation…"
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi

URL="http://localhost:$PORT"
if curl -s -o /dev/null "$URL/api/status"; then
  echo "JobSwipe tourne déjà sur $URL"
else
  ( sleep 2
    if command -v explorer.exe >/dev/null; then explorer.exe "$URL"
    elif command -v xdg-open >/dev/null; then xdg-open "$URL"; fi ) >/dev/null 2>&1 &
  echo "JobSwipe démarre sur $URL (Ctrl+C pour arrêter)"
  exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
fi
if command -v explorer.exe >/dev/null; then explorer.exe "$URL"; fi
