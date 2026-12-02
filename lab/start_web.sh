#!/usr/bin/env bash
# Starts the shop app inside the "web" namespace and remembers its process id.
cd "$(dirname "$0")/.."
STATE=/tmp/rootline
setsid ip netns exec web python3 services/web.py >>$STATE/web.out 2>&1 &
echo $! > $STATE/web.pid
