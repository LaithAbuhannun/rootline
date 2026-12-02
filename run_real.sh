#!/usr/bin/env bash
# Monitor a REAL website from this computer (works on macOS and Linux, no root needed).
#   ./run_real.sh https://example.com
# Then open http://localhost:8080   (Ctrl+C to stop)
set -e
cd "$(dirname "$0")"
URL=${1:?usage: ./run_real.sh https://example.com}
NAME=${2:-"This computer"}
python3 -c "import flask" 2>/dev/null || python3 -m pip install --user -q flask
export ROOTLINE_MODE=real ROOTLINE_DB="$HOME/.rootline/rootline.db" ROOTLINE_COLLECTOR=http://127.0.0.1:8080
rm -f "$ROOTLINE_DB"
python3 collector/app.py > /tmp/rootline-collector.log 2>&1 &
C=$!
sleep 2
python3 probe/probe.py --name "$NAME" --url "$URL" > /tmp/rootline-probe.log 2>&1 &
P=$!
trap 'kill $C $P 2>/dev/null; echo; echo stopped' INT TERM EXIT
echo "Rootline is checking $URL"
echo "Dashboard: http://localhost:8080   (Ctrl+C to stop)"
( sleep 3; open http://localhost:8080 2>/dev/null || xdg-open http://localhost:8080 2>/dev/null ) &
wait $P
