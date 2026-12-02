"""Unit tests for the diagnosis rules, using hand-made checker results."""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collector"))
from diagnosis import diagnose

HOST = {"ok": True, "disk_pct": 10, "inode_pct": 10, "inodes_free": 180, "mem_pct": 20, "load1": 0.1, "app_up": True}


def probe(name, ip="10.0.1.10", dns_ok=True, reached=True, loss=0, rtt=5, tcp="open", http_ok=True, status=200,
          http_ms=10, host=HOST):
    return {"probe": name, "ts": 0, "dns": {"ok": dns_ok, "ip": ip if dns_ok else None, "error": None if dns_ok else "NXDOMAIN"},
            "ping": {"loss": loss, "rtt_ms": rtt}, "route": {"reached": reached, "hops": ["10.0.3.1"] + ([ip] if reached else [])},
            "tcp": {"state": tcp}, "http": {"ok": http_ok, "status": status, "ms": http_ms}, "host": host}


def code(results, last_ip="10.0.1.10"):
    return diagnose(results, last_ip)["code"]


def test_all_good():
    assert code([probe("Sydney"), probe("US")]) == "ok"


def test_app_crash():
    bad = dict(tcp="refused", http_ok=False, status=None, host={**HOST, "app_up": False})
    assert code([probe("Sydney", **bad), probe("US", **bad)]) == "app_down"


def test_firewall():
    bad = dict(tcp="timeout", http_ok=False, status=None)
    assert code([probe("Sydney", **bad), probe("US", **bad)]) == "firewall"


def test_dns_wrong():
    bad = dict(ip="10.0.1.99", reached=False, tcp="unreachable", http_ok=False, status=None, host={"ok": False})
    assert code([probe("Sydney", **bad), probe("US", **bad)]) == "dns_wrong"


def test_dns_fail():
    bad = dict(dns_ok=False, http_ok=False, status=None)
    assert code([probe("Sydney", **bad), probe("US", **bad)]) == "dns_fail"


def test_route_broken_one_location():
    bad = dict(reached=False, loss=100, tcp="unreachable", http_ok=False, status=None, host={"ok": False})
    d = diagnose([probe("Sydney"), probe("US", **bad)], "10.0.1.10")
    assert d["code"] == "route_broken" and d["affected"] == ["US"]


def test_packet_loss_one_location():
    assert code([probe("Sydney"), probe("US", loss=40, rtt=320, http_ms=1400)]) == "net_degraded"


def test_disk_full():
    bad = dict(http_ok=False, status=500, host={**HOST, "inode_pct": 100.0, "inodes_free": 0})
    assert code([probe("Sydney", **bad), probe("US", **bad)]) == "disk_full"


def test_server_error_seen_by_one_location_first_is_still_server_side():
    bad = dict(http_ok=False, status=500, host={**HOST, "inode_pct": 100.0, "inodes_free": 0})
    assert code([probe("Sydney", **bad), probe("US")]) == "disk_full"


def test_dns_lost_to_packet_loss_is_a_network_problem():
    bad = probe("US", dns_ok=False, http_ok=False, status=None)
    bad["dns"]["server_ping"] = {"loss": 40.0, "rtt_ms": 320}
    assert code([probe("Sydney"), bad]) == "net_degraded"


def test_heavy_loss_but_some_pings_get_through_is_not_a_broken_route():
    bad = probe("US", reached=False, loss=60, tcp="timeout", http_ok=False, status=None)
    assert code([probe("Sydney"), bad]) == "net_degraded"


def test_real_site_that_blocks_traceroute_but_has_bad_certificate():
    bad = probe("Mac", reached=False, loss=100, http_ok=False, status=None, host=None)
    bad["tls"] = {"ok": False, "error": "certificate has expired"}
    assert code([bad]) == "tls_bad"


def test_certificate_expiring_soon():
    good = probe("Mac", host=None)
    good["tls"] = {"ok": True, "days_left": 5}
    assert code([good]) == "cert_expiring"


def test_slow_site():
    bad = probe("Mac", http_ok=False, status=None, host=None)
    bad["http"]["error"] = "TimeoutError"
    assert code([bad]) == "http_timeout"
