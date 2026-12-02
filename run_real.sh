#!/usr/bin/env bash
# Monitor REAL websites from this computer (works on macOS and Linux, no root needed).
#   ./run_real.sh                      start it, then paste links into the dashboard
#   ./run_real.sh example.com          start it and add a site straight away
# Then open http://localhost:8080   (Ctrl+C to stop). Your sites are saved for next time.
set -e
cd "$(dirname "$0")"
python3 -c "import flask" 2>/dev/null || python3 -m pip install --user -q flask
export ROOTLINE_MODE=real ROOTLINE_DB="$HOME/.rootline/rootline.db"
mkdir -p "$HOME/.rootline"
python3 collector/app.py > /tmp/rootline-collector.log 2>&1 &
C=$!
trap 'kill $C 2>/dev/null; echo; echo stopped' INT TERM EXIT
sleep 2
if [ -n "$1" ]; then
  curl -s -X POST http://127.0.0.1:8080/api/sites -H 'Content-Type: application/json' \
       -d "{\"url\": \"$1\"}" > /dev/null || true
fi
echo "Rootline is running."
echo "Dashboard: http://localhost:8080   (paste a link into the box on the left; Ctrl+C to stop)"
( sleep 1; open http://localhost:8080 2>/dev/null || xdg-open http://localhost:8080 2>/dev/null ) &
wait $C
