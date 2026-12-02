"""The 'brain': looks at the latest result from every checker location and works out
the root cause in plain English. It walks down the layers (DNS -> route -> TCP -> HTTP
-> host) and compares locations: if only one location fails, the problem is the network
path from there, not the server."""

SLOW_RTT_MS = 150
LOSSY_PCT = 10
HTTP_SLOW_MS = 1000


def _http_ok(r):
    return bool(r.get("http", {}).get("ok"))


def _host(results):
    for r in results:
        h = r.get("host") or {}
        if h.get("ok"):
            return h
    return None


def diagnose(results, last_good_ip=None):
    if not results:
        return _d("unknown", "unknown", "Waiting for checkers", "No checker has reported yet.", [], [])

    names = [r["probe"] for r in results]
    failing = [r for r in results if not _http_ok(r)]
    passing = [r for r in results if _http_ok(r)]
    host = _host(results)

    # ---------- everything answers: look for early warning signs ----------
    if not failing:
        slow = [r for r in results if (r.get("ping", {}).get("loss") or 0) >= LOSSY_PCT
                or (r.get("ping", {}).get("rtt_ms") or 0) >= SLOW_RTT_MS
                or (r.get("http", {}).get("ms") or 0) >= HTTP_SLOW_MS]
        if slow and len(slow) < len(results):
            r = slow[0]
            p = r.get("ping", {})
            return _d("degraded", "net_degraded", f"Slow network from {r['probe']}",
                      f"The site still works, but the network path from {r['probe']} is losing packets "
                      f"and is slow. Other locations are fine, so the server is not the problem.",
                      [f"packet loss {p.get('loss')}% from {r['probe']}", f"ping {p.get('rtt_ms')} ms",
                       f"HTTP {r['http'].get('ms')} ms"], [r["probe"]], layer="route")
        bad_api = next((r for r in results if r.get("api") and not r["api"].get("ok")), None)
        if bad_api:
            a = bad_api["api"]
            what = f"HTTP {a['status']}" if a.get("status") else (a.get("error") or "no answer")
            return _d("degraded", "backend_down", "Website loads, but its backend is failing",
                      f"The page itself answers, but the backend check ({a.get('url')}) does not. "
                      f"Visitors can see the site but anything that needs the backend (logins, data, "
                      f"checkout) will probably fail.",
                      [f"backend check: {what}", f"page: HTTP {bad_api['http'].get('status')}"],
                      [bad_api["probe"]], layer="api")
        tls = next((r["tls"] for r in results if r.get("tls", {}).get("ok")), None)
        if tls and tls["days_left"] < 14:
            return _d("degraded", "cert_expiring", "SSL certificate expires soon",
                      f"The site works, but its certificate expires in {tls['days_left']} days. After that, "
                      f"browsers will show a security warning and most visitors will leave.",
                      [f"certificate valid for {tls['days_left']} more days"], names, layer="tls")
        if host and (host["inode_pct"] >= 90 or host["disk_pct"] >= 90):
            return _d("degraded", "disk_pressure", "Server disk almost full",
                      "The site works, but the server is close to running out of disk space or inodes.",
                      [f"inodes {host['inode_pct']}% used", f"disk {host['disk_pct']}% used"], names, layer="host")
        return _d("ok", "ok", "All systems operational", "Every location can reach the site and it is answering normally.",
                  [], [])

    # ---------- only some locations fail: probably the path, not the server ----------
    # ...unless the server actually answered (refused the connection or sent an HTTP error):
    # then it's a server problem that the other location just hasn't seen yet.
    server_answered = any(x.get("tcp", {}).get("state") == "refused" or x.get("http", {}).get("status")
                          for x in failing)
    if passing and not server_answered:
        r = failing[0]
        sp = r["dns"].get("server_ping") or {}
        if not r["dns"]["ok"] and 0 < (sp.get("loss") or 0) < 100:
            return _d("degraded", "net_degraded", f"Unreliable network from {r['probe']}",
                      f"Even DNS lookups from {r['probe']} are getting lost. The DNS server answers some "
                      f"pings but drops others, so the network path is the problem, not DNS.",
                      [f"DNS timed out", f"{sp.get('loss')}% packet loss to the DNS server",
                       f"{passing[0]['probe']}: HTTP 200"], [x["probe"] for x in failing], layer="route")
        if not r["dns"]["ok"]:
            return _d("degraded", "dns_partial", f"DNS failing from {r['probe']}",
                      f"{r['probe']} can't look up the name, but other locations can.",
                      [f"DNS error: {r['dns'].get('error')}"], [x["probe"] for x in failing], layer="dns")
        route = r.get("route", {})
        # A dead route loses everything. If some pings still get through, the path is just unreliable.
        if not route.get("reached") and (r.get("ping", {}).get("loss") or 100) >= 100:
            stop = route["hops"][-1] if route.get("hops") else "the checker itself"
            return _d("degraded", "route_broken", f"Network route broken from {r['probe']}",
                      f"The server is fine ({passing[0]['probe']} can reach it), but packets from "
                      f"{r['probe']} never arrive. The path stops at {stop}.",
                      [f"traceroute stops at {stop}", route.get("error") or "no reply from server",
                       f"ping loss {r.get('ping', {}).get('loss')}%", f"{passing[0]['probe']}: HTTP 200"],
                      [x["probe"] for x in failing], layer="route")
        p = r.get("ping", {})
        return _d("degraded", "net_degraded", f"Unreliable network from {r['probe']}",
                  f"Requests from {r['probe']} time out because the path is losing packets. Other locations work.",
                  [f"packet loss {p.get('loss')}%", f"ping {p.get('rtt_ms')} ms",
                   f"TCP {r.get('tcp', {}).get('state')}"], [x["probe"] for x in failing], layer="route")

    # ---------- every location fails: it's the server side ----------
    r = failing[0]
    host = _host(failing) or host
    tcp = {x.get("tcp", {}).get("state") for x in failing}
    if all(not x["dns"]["ok"] for x in failing):
        return _d("down", "dns_fail", "Domain name doesn't resolve",
                  "No location can turn the name into an IP address, so nobody can find the site.",
                  [f"DNS error: {r['dns'].get('error')}"], names, layer="dns")
    ip = r["dns"]["ip"]
    if last_good_ip and ip != last_good_ip and "open" not in tcp:
        return _d("down", "dns_wrong", "DNS points to the wrong server",
                  f"The name now resolves to {ip}, but it used to be {last_good_ip}. Every location is "
                  f"connecting to the wrong address. Fix the DNS record.",
                  [f"shop.lab → {ip}", f"last working IP {last_good_ip}", f"TCP {', '.join(sorted(tcp))}"],
                  names, layer="dns")
    if all(not x.get("route", {}).get("reached") for x in failing) and not tcp & {"open", "refused"}:
        return _d("down", "server_unreachable", "Server is unreachable",
                  "No location can reach the server at all. The machine is off or its network is down.",
                  [f"traceroute never reaches {ip}", f"ping loss {r.get('ping', {}).get('loss')}%"], names, layer="route")
    if tcp == {"refused"}:
        port = r.get("tcp", {}).get("port", 8000)
        ev = [f"TCP connection refused on port {port}",
              "traceroute reaches the server" if r.get("route", {}).get("reached") else "server answers, so the network path works"]
        if host and not host.get("app_up"):
            ev.append("host agent: app process not running")
        return _d("down", "app_down", "App has crashed",
                  f"The server is up and reachable, but nothing is listening on port {port}, so the app "
                  "process has stopped. Restart it and check its last logs.", ev, names, layer="tcp")
    if tcp == {"timeout"}:
        port = r.get("tcp", {}).get("port", 8000)
        return _d("down", "firewall", "Port blocked by firewall",
                  f"The server is reachable but connections to port {port} get no "
                  "answer at all. Something is silently dropping them, usually a firewall rule.",
                  [f"TCP SYN timed out on port {port}", "traceroute reaches server", "host agent on :9100 still answers"
                   if host else "ping works"], names, layer="tcp")
    status = r.get("http", {}).get("status")
    tls = r.get("tls") or {}
    if "open" in tcp and tls and not tls.get("ok"):
        return _d("down", "tls_bad", "SSL certificate problem",
                  f"The server accepts connections, but its certificate is rejected ({tls.get('error')}). "
                  f"Browsers will block the site with a security warning.",
                  [f"TLS: {tls.get('error')}", "TCP connection works"], names, layer="tls")
    if "open" in tcp and not status and r.get("http", {}).get("error"):
        return _d("down", "http_timeout", "Site is too slow to answer",
                  "The server accepts the connection but the page never comes back in time. The app is "
                  "probably overloaded or stuck.",
                  ["TCP connection works", f"HTTP: {r['http']['error']}"], names, layer="http")
    if host and (host["inode_pct"] >= 95 or host["disk_pct"] >= 95):
        return _d("down", "disk_full", "Server out of disk space",
                  f"The app is running but returns errors because the server can't write files. "
                  f"Inodes are {host['inode_pct']}% used. Free up space or clean old files.",
                  [f"HTTP {status}", f"inodes {host['inode_pct']}% used", f"{host.get('inodes_free')} inodes free"],
                  names, layer="host")
    if status and status >= 500:
        return _d("down", "app_error", "App is returning errors",
                  "The app answers but with server errors. Check the app logs.", [f"HTTP {status}"], names, layer="http")
    return _d("down", "unknown", "Site is down", "The site is failing but the cause isn't clear yet.",
              [f"TCP {', '.join(sorted(tcp))}", f"HTTP {status}"], names, layer="http")


def _d(status, code, title, summary, evidence, affected, layer=None):
    return {"status": status, "code": code, "title": title, "summary": summary,
            "evidence": [e for e in evidence if e], "affected": affected, "layer": layer}
