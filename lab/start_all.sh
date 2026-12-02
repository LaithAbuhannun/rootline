#!/usr/bin/env bash
# One command: build the lab, start every service, open the dashboard on :8080.
set -e
cd "$(dirname "$0")/.."
STATE=/tmp/rootline
bash lab/up.sh
: > $STATE/pids
setsid python3 collector/app.py >>$STATE/collector.out 2>&1 & echo $! >> $STATE/pids
sleep 1
bash lab/start_web.sh
setsid ip netns exec web python3 services/hostagent.py >>$STATE/agent.out 2>&1 & echo $! >> $STATE/pids
setsid ip netns exec probe-syd python3 probe/probe.py --name Sydney >>$STATE/probe-syd.out 2>&1 & echo $! >> $STATE/pids
setsid ip netns exec probe-us  python3 probe/probe.py --name "US West" >>$STATE/probe-us.out 2>&1 & echo $! >> $STATE/pids
echo "dashboard: http://localhost:8080"
