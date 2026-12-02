#!/usr/bin/env bash
# Breaks the lab on purpose, then fixes it.  Usage: faults.sh <fault> inject|recover
set -u
STATE=/tmp/rootline
cd "$(dirname "$0")/.."
f=$1; action=$2

case "$f:$action" in
  # 1. The shop app crashes: process gone, port 8000 closed
  app_crash:inject)   kill "$(cat $STATE/web.pid)" 2>/dev/null ;;
  app_crash:recover)  bash lab/start_web.sh ;;

  # 2. A firewall rule silently drops traffic to port 8000
  firewall:inject)    ip netns exec web iptables -I INPUT -p tcp --dport 8000 -j DROP ;;
  firewall:recover)   while ip netns exec web iptables -D INPUT -p tcp --dport 8000 -j DROP 2>/dev/null; do :; done ;;

  # 3. Someone changes the DNS record to the wrong IP address
  dns_wrong:inject)   echo "10.0.1.99 shop.lab" > $STATE/hosts; kill -HUP "$(cat $STATE/dnsmasq.pid)" ;;
  dns_wrong:recover)  echo "10.0.1.10 shop.lab" > $STATE/hosts; kill -HUP "$(cat $STATE/dnsmasq.pid)" ;;

  # 4. The network route from the US checker to the server is broken
  route_broken:inject)  ip -n probe-us route add blackhole 10.0.1.0/24 ;;
  route_broken:recover) ip -n probe-us route del blackhole 10.0.1.0/24 2>/dev/null ;;

  # 5. The US link gets slow and loses packets (300ms delay, 30% loss)
  #    (uses netem if the kernel has it, otherwise randomly drops packets with iptables)
  packet_loss:inject)
    ip netns exec router tc qdisc replace dev r-us root netem delay 300ms 50ms loss 30% 2>/dev/null || {
      ip netns exec router iptables -A FORWARD -o r-us -m statistic --mode random --probability 0.3 -j DROP
      ip netns exec router iptables -A FORWARD -i r-us -m statistic --mode random --probability 0.3 -j DROP; } ;;
  packet_loss:recover)
    ip netns exec router tc qdisc replace dev r-us root netem delay 35ms 3ms 2>/dev/null
    ip netns exec router iptables -F FORWARD 2>/dev/null ;;

  # 6. The server's disk runs out of inodes (file slots), so the app can't write files
  disk_full:inject)   mkdir -p $STATE/webdata/junk; i=0; while touch "$STATE/webdata/junk/f$i" 2>/dev/null; do i=$((i+1)); done ;;
  disk_full:recover)  rm -rf $STATE/webdata/junk ;;

  *) echo "unknown fault/action: $f $action"; exit 1 ;;
esac
echo "$f $action done"
