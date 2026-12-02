#!/usr/bin/env bash
# Builds a small fake "internet" on one Linux machine using network namespaces.
# Each namespace is like its own computer with its own network card, IP and routes.
#
#   probe-syd (10.0.3.10) ─┐                     ┌─ web (10.0.1.10)  shop app :8000 + host agent :9100
#   probe-us  (10.0.4.10) ─┼──── router ─────────┼─ dns (10.0.2.53)  dnsmasq, answers shop.lab
#   host/collector (10.0.9.2) ┘  (forwards packets) └
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
STATE=/tmp/rootline; mkdir -p "$STATE"

bash lab/down.sh >/dev/null 2>&1 || true

for ns in router web dns probe-syd probe-us; do ip netns add "$ns"; ip -n "$ns" link set lo up; done
ip netns exec router sysctl -qw net.ipv4.ip_forward=1

# link <leaf-namespace> <router-side-name> <leaf-side-name> <subnet-prefix> <leaf-ip>
link() {
  local ns=$1 rif=$2 lif=$3 net=$4 ip=$5
  ip link add "$rif" type veth peer name "$lif"
  ip link set "$rif" netns router
  if [ "$ns" != host ]; then ip link set "$lif" netns "$ns"; fi
  ip -n router addr add "$net.1/24" dev "$rif"; ip -n router link set "$rif" up
  if [ "$ns" = host ]; then
    ip addr add "$net.$ip/24" dev "$lif"; ip link set "$lif" up
    ip route replace 10.0.0.0/16 via "$net.1"
  else
    ip -n "$ns" addr add "$net.$ip/24" dev "$lif"; ip -n "$ns" link set "$lif" up
    ip -n "$ns" route add default via "$net.1"
  fi
}
link web       r-web web0 10.0.1 10
link dns       r-dns dns0 10.0.2 53
link probe-syd r-syd syd0 10.0.3 10
link probe-us  r-us  us0  10.0.4 10
link host      r-host rl-host 10.0.9 2

# Realistic distance: Sydney is close to the server (~8 ms round trip), US West is far (~70 ms).
# Uses the kernel's netem module; some sandboxes/containers don't have it, so it's optional.
delay() { ip netns exec "$1" tc qdisc add dev "$2" root netem delay "$3" "$4" 2>/dev/null || NO_NETEM=1; }
delay router r-syd 4ms 1ms; delay router r-us 35ms 3ms
delay probe-syd syd0 4ms 1ms; delay probe-us us0 35ms 3ms
[ -n "${NO_NETEM:-}" ] && echo "note: netem not available here, skipping simulated distance"

# DNS server: answers shop.lab -> 10.0.1.10 (the fault scripts edit this file)
echo "10.0.1.10 shop.lab" > "$STATE/hosts"
ip netns exec dns dnsmasq --no-resolv --no-hosts --addn-hosts="$STATE/hosts" \
  --listen-address=10.0.2.53 --bind-interfaces --pid-file="$STATE/dnsmasq.pid" --log-facility=/dev/null

# Small disk for the shop app (200 file slots) so we can fill it up on purpose
mkdir -p "$STATE/webdata"; mount -t tmpfs -o size=4m,nr_inodes=200 tmpfs "$STATE/webdata"

echo "lab is up"
