#!/usr/bin/env bash
# Tears the lab down again.
STATE=/tmp/rootline
[ -f "$STATE/pids" ] && xargs -r kill < "$STATE/pids" 2>/dev/null; rm -f "$STATE/pids"
[ -f "$STATE/dnsmasq.pid" ] && kill "$(cat $STATE/dnsmasq.pid)" 2>/dev/null
for ns in router web dns probe-syd probe-us; do
  ip netns pids "$ns" 2>/dev/null | xargs -r kill 2>/dev/null
  ip netns del "$ns" 2>/dev/null
done
ip link del rl-host 2>/dev/null
umount "$STATE/webdata" 2>/dev/null
echo "lab is down"
