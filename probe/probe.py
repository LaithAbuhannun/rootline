"""The checker. Runs from a location (e.g. Sydney, US West) and checks the website
layer by layer, the same way a request travels:

  1. DNS   - turn the name shop.lab into an IP address
  2. Route - is there a network path to that IP? (ping + traceroute)
  3. TCP   - does the server accept a connection on the port?
  4. HTTP  - does the app actually answer correctly?
  5. Host  - how is the server machine itself doing? (disk, inodes, memory)

Every few seconds it sends the full result to the collector."""
import argparse, json, os, re, socket, subprocess, sys, time, urllib.request

import dns.resolver

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services"))
from logship import log, COLLECTOR


def check_dns(name, server):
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
    out = subprocess.run(["ping", "-n", "-c", str(count), "-i", "0.2", "-W", "1", ip],
                         capture_output=True, text=True).stdout
    loss = re.search(r"([\d.]+)% packet loss", out)
    rtt = re.search(r"= [\d.]+/([\d.]+)/", out)
    return {"loss": float(loss.group(1)) if loss else 100.0, "rtt_ms": float(rtt.group(1)) if rtt else None}


def check_route(ip):
    """traceroute lists every router (hop) the packets pass through on the way."""
    res = subprocess.run(["traceroute", "-n", "-q", "2", "-w", "1", "-m", "6", ip],
                         capture_output=True, text=True)
    hops = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            hops.append(parts[1])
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
        return {"state": "open", "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except ConnectionRefusedError:
        return {"state": "refused"}  # server answered "nothing listening here" (TCP RST)
    except socket.timeout:
        return {"state": "timeout"}  # no answer at all: packets dropped somewhere
    except OSError as e:
        return {"state": "unreachable", "error": e.strerror}
    finally:
        s.close()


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


def run_once(a):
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
    a = p.parse_args()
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
            urllib.request.urlopen(req, timeout=3).read()
        except Exception as e:
            print("could not reach collector:", e, flush=True)
        time.sleep(max(0.5, a.every - (time.time() - t0)))


if __name__ == "__main__":
    main()
