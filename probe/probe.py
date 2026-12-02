"""The checker. Runs from a location (e.g. Sydney, US West) and checks the website
layer by layer, the same way a request travels:

  1. DNS   - turn the name shop.lab into an IP address
  2. Route - is there a network path to that IP? (ping + traceroute)
  3. TCP   - does the server accept a connection on the port?
  4. HTTP  - does the app actually answer correctly?
  5. Host  - how is the server machine itself doing? (disk, inodes, memory)

Every few seconds it sends the full result to the collector."""
import argparse, json, os, platform, re, socket, ssl, subprocess, sys, time, urllib.parse, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services"))
from logship import log, COLLECTOR


MAC = platform.system() == "Darwin"


def check_dns_system(name):
    """Real-site mode: use the computer's normal DNS, exactly what your browser would use."""
    t0 = time.perf_counter()
    try:
        ip = socket.getaddrinfo(name, None, socket.AF_INET)[0][4][0]
        return {"ok": True, "ip": ip, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except socket.gaierror as e:
        return {"ok": False, "ip": None, "error": "NXDOMAIN" if e.errno in (socket.EAI_NONAME, 8) else str(e)}


def check_dns(name, server):
    import dns.resolver
    r = dns.resolver.Resolver(configure=False)
    r.nameservers = [server]
    r.timeout = 0.8   # wait up to 0.8s per try...
    r.lifetime = 3    # ...and keep retrying for up to 3s, because single UDP packets can get lost
    t0 = time.perf_counter()
    try:
        ip = r.resolve(name, "A")[0].to_text()
        return {"ok": True, "ip": ip, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as e:
        # Is DNS itself broken, or is the network to the DNS server dropping packets?
        return {"ok": False, "ip": None, "error": type(e).__name__, "server_ping": check_ping(server)}


def check_ping(ip, count=10):
    # macOS only lets normal users ping once a second, Linux can go faster
    cmd = ["ping", "-n", "-c", "4", "-i", "1", "-t", "5", ip] if MAC else \
          ["ping", "-n", "-c", str(count), "-i", "0.2", "-W", "1", ip]
    out = subprocess.run(cmd, capture_output=True, text=True).stdout
    loss = re.search(r"([\d.]+)% packet loss", out)
    rtt = re.search(r"= [\d.]+/([\d.]+)/", out)
    return {"loss": float(loss.group(1)) if loss else 100.0, "rtt_ms": float(rtt.group(1)) if rtt else None}


def check_route(ip, max_hops=6):
    """traceroute lists every router (hop) the packets pass through on the way."""
    res = subprocess.run(["traceroute", "-n", "-q", "2", "-w", "1", "-m", str(max_hops), ip],
                         capture_output=True, text=True)
    hops = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            hops.append(next((p for p in parts[1:] if re.match(r"^\d+\.\d+\.\d+\.\d+$", p)), "*"))
    while hops and hops[-1] == "*" and len(hops) > 1 and hops[-2] == "*":
        hops.pop()
    reached = bool(hops) and hops[-1] == ip
    err = res.stderr.strip().splitlines()[-1] if res.stderr.strip() else None
    return {"reached": reached, "hops": hops, "error": err}


def check_tcp(ip, port):
    """Open a TCP connection (the 3-way handshake: SYN, SYN-ACK, ACK)."""
    s = socket.socket()
    s.settimeout(2)
    t0 = time.perf_counter()
    try:
        s.connect((ip, port))
        return {"state": "open", "port": port, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except ConnectionRefusedError:
        return {"state": "refused", "port": port}  # server answered "nothing listening here" (TCP RST)
    except socket.timeout:
        return {"state": "timeout", "port": port}  # no answer at all: packets dropped somewhere
    except OSError as e:
        return {"state": "unreachable", "port": port, "error": e.strerror}
    finally:
        s.close()


def check_tls(host, ip, port):
    """For https sites: is the certificate valid, and how many days until it expires?"""
    t0 = time.perf_counter()
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((ip, port), timeout=4) as raw, ctx.wrap_socket(raw, server_hostname=host) as s:
            cert = s.getpeercert()
        days = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
        return {"ok": True, "days_left": days, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except ssl.SSLCertVerificationError as e:
        return {"ok": False, "error": e.verify_message or "certificate rejected"}
    except Exception as e:
        return {"ok": False, "error": type(e).__name__}


NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check_http_url(url):
    """Real-site mode: request the actual URL like a browser would (following redirects)."""
    t0 = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Rootline uptime checker)"})
    try:
        with NO_PROXY.open(req, timeout=8) as r:
            return {"ok": True, "status": r.status, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except urllib.error.HTTPError as e:
        # 4xx means the server is up and answering (often a bot block); only 5xx counts as down
        return {"ok": e.code < 500, "status": e.code, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as e:
        reason = getattr(e, "reason", e)
        return {"ok": False, "status": None, "error": type(reason).__name__ if not isinstance(reason, str) else reason}


def check_http(ip, port, path):
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(f"http://{ip}:{port}{path}", timeout=3) as r:
            return {"ok": True, "status": r.status, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as e:
        return {"ok": False, "status": None, "error": type(e).__name__}


def check_host(ip):
    try:
        with urllib.request.urlopen(f"http://{ip}:9100/", timeout=1.5) as r:
            return {"ok": True, **json.loads(r.read())}
    except Exception:
        return {"ok": False}


def check_api(url):
    """Optional backend check: a URL such as https://site.com/api/health. 401/403 still means the
    backend answered; a 404 means the URL is wrong; 5xx or no answer means the backend is failing."""
    r = check_http_url(url)
    st = r.get("status")
    if st == 404:
        return {**r, "ok": False, "error": "404 not found - check the backend URL"}
    if st in (401, 403):
        return {**r, "ok": True}
    return r


def check_site(url, name, cache, api_url=None):
    """Checks one real website. Traceroute is slow on the real internet, so it only runs
    every minute, or straight away when something looks wrong. `cache` keeps the last traceroute."""
    u = urllib.parse.urlparse(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    res = {"probe": name, "ts": time.time(), "target": u.hostname, "url": url}
    res["dns"] = check_dns_system(u.hostname)
    ip = res["dns"]["ip"]
    if not ip:
        return res
    res["ping"] = check_ping(ip)
    res["tcp"] = check_tcp(ip, port)
    if u.scheme == "https" and res["tcp"]["state"] == "open":
        res["tls"] = check_tls(u.hostname, ip, port)
    res["http"] = check_http_url(url) if res["tcp"]["state"] == "open" else {"ok": False, "skipped": True}
    if api_url and res["tcp"]["state"] == "open":
        res["api"] = {**check_api(api_url), "url": api_url}
    trouble = not res["http"].get("ok")
    if trouble or time.time() - cache.get("at", 0) > 60 or cache.get("res") is None:
        cache.update(at=time.time(), res=check_route(ip, max_hops=20))
    res["route"] = cache["res"]
    return res


ROUTE_CACHE = {}


def run_once_real(a):
    return check_site(a.url, a.name, ROUTE_CACHE)


def run_once(a):
    if a.url:
        return run_once_real(a)
    res = {"probe": a.name, "ts": time.time(), "target": a.target}
    res["dns"] = check_dns(a.target, a.dns)
    ip = res["dns"]["ip"]
    if ip:
        res["ping"] = check_ping(ip)
        res["route"] = check_route(ip)
        res["tcp"] = check_tcp(ip, a.port)
        res["http"] = check_http(ip, a.port, a.path) if res["tcp"]["state"] == "open" else {"ok": False, "skipped": True}
        res["host"] = check_host(ip)
    return res


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--name", required=True)
    p.add_argument("--target", default="shop.lab")
    p.add_argument("--dns", default="10.0.2.53")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--path", default="/api/checkout")
    p.add_argument("--every", type=float, default=4)
    p.add_argument("--url", help="check a real website instead of the lab, e.g. https://example.com")
    a = p.parse_args()
    if a.url:
        if "://" not in a.url:
            a.url = "https://" + a.url
        a.target = urllib.parse.urlparse(a.url).hostname
        a.every = max(a.every, 10)
    log(f"probe:{a.name}", "INFO", "checker started", target=a.target)
    last_ok = None
    while True:
        t0 = time.time()
        res = run_once(a)
        ok = bool(res.get("http", {}).get("ok"))
        if ok != last_ok:
            log(f"probe:{a.name}", "INFO" if ok else "ERROR",
                f"{a.target} is {'reachable' if ok else 'failing'} from {a.name}",
                dns=res["dns"].get("ip"), tcp=res.get("tcp", {}).get("state"),
                http=res.get("http", {}).get("status"))
            last_ok = ok
        try:
            req = urllib.request.Request(COLLECTOR + "/api/report", data=json.dumps(res).encode(),
                                         headers={"Content-Type": "application/json"})
            NO_PROXY.open(req, timeout=3).read()
        except Exception as e:
            print("could not reach collector:", e, flush=True)
        time.sleep(max(0.5, a.every - (time.time() - t0)))


if __name__ == "__main__":
    main()
