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
SERVER="uvicorn app.main:app --host 127.0.0.1 --port $PORT"

# Une ancienne instance de JobSwipe tourne encore : on l'arrête pour démarrer la dernière version du code.
if pgrep -f "$SERVER" >/dev/null; then
  echo "Une instance de JobSwipe tourne déjà : redémarrage avec la dernière version…"
  pkill -f "$SERVER" || true
  for _ in $(seq 1 20); do
    curl -s -o /dev/null "$URL/api/status" || break
    sleep 0.5
  done
fi

if curl -s -o /dev/null "$URL/api/status"; then
  echo "Le port $PORT est occupé par un autre programme. Ferme-le, ou lance : PORT=8001 $0"
  exit 1
fi

( sleep 2
  if command -v explorer.exe >/dev/null; then explorer.exe "$URL"
  elif command -v xdg-open >/dev/null; then xdg-open "$URL"; fi ) >/dev/null 2>&1 &
echo "JobSwipe démarre sur $URL (Ctrl+C pour arrêter)"
exec .venv/bin/$SERVER
