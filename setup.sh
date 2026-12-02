#!/usr/bin/env bash
# One-time setup on a fresh Ubuntu machine (a Multipass VM on your Mac, or an Azure/AWS VM).
set -e
sudo apt-get update -q
sudo apt-get install -y -q iproute2 iptables iputils-ping traceroute dnsmasq python3-pip python3-flask python3-dnspython python3-pytest
# We only use dnsmasq inside the lab, so stop the system copy from grabbing port 53
sudo systemctl disable --now dnsmasq 2>/dev/null || true
echo "setup done. start the lab with:  sudo make up"
