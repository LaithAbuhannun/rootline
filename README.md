# Rootline

**Most uptime tools tell you a site is down. Rootline tells you _why_.**

Rootline checks a website from two locations, layer by layer (DNS → network route → TCP → HTTP → the server itself), collects every service's logs in one place, and works out the root cause in plain English. Then it opens and closes incidents for you on a live monitoring dashboard.

To prove it works, the repo includes a **lab**: a small fake network built with Linux network namespaces, which you can break in 6 realistic ways from the dashboard's *Chaos lab*. A benchmark breaks it 30 times and scores the diagnosis.

**Live:** https://rootline-je9x.onrender.com: the real thing, checking real websites 24/7 on Render (password-protected; paste any link to monitor it).
**Demo:** https://laithabuhannun.github.io/rootline/: a replay of a recorded lab run, no login needed. Click *Break* in the Chaos lab to jump to that incident.

**Features:** paste-a-link monitoring of up to 20 sites · DNS, route, TCP, TLS certificate, HTTP and optional backend checks · plain-English root cause · automatic incidents with debouncing · live logs · Docker + Gunicorn deploy with password and SSRF protection.

![dashboard](docs/dashboard.png)

![real-site mode](docs/dashboard-real.png)

## Results

| Version | Runs | Correct root cause | Mean time to detect |
|---|---|---|---|
| v1 | 30 | 28 (93%) | 6.3 s |
| v2 | 30 | 29 (96.7%) | 6.4 s |
| v3 | 30 | **30 (100%)** | 6.8 s |

**What each version got wrong (and how it was fixed):**

- **v1:** with packet loss on the US link, DNS lookups (single UDP packets) were sometimes lost, and v1 blamed DNS. v2 retries DNS lookups and, when DNS still fails, pings the DNS server. If that ping also loses packets, the real cause is the network path, not DNS.
- **v2:** at ~50% loss, all 5 pings in one check were lost by chance, so it looked like a dead route. v3 sends 10 pings and only calls a route "broken" when nothing gets through.
- **v2:** the US checker's own reports got slow over the lossy link, and a missing checker was treated as healthy. v3 keeps a quiet checker's last result for 60s and flags "No data from …" instead of assuming all is well.

## How it works

```
  probe-syd (Sydney)  ─┐                      ┌─ web: shop app :8000 + host agent :9100
  probe-us  (US West) ─┼──────  router  ──────┼─ dns: dnsmasq (shop.lab → 10.0.1.10)
  collector + dashboard┘   (forwards packets) └
```

| Part | File | What it does |
|---|---|---|
| Lab network | `lab/up.sh` | Builds 5 "machines" (network namespaces) joined by virtual cables (veth pairs) through a router, with real IP routing and a real DNS server |
| Shop app | `services/web.py` | The website being monitored. Writes a session file per request, so it fails when the disk is full |
| Host agent | `services/hostagent.py` | Reports disk, inodes (`statvfs`), memory, load, and whether the app process is alive (`kill(pid, 0)` system call) |
| Checker | `probe/probe.py` | Every 4s: DNS lookup, ping + traceroute, TCP handshake, HTTP request, host stats. Sends the result to the collector |
| Log shipping | `services/logship.py` | Every service sends structured JSON logs to the collector in the background |
| Diagnosis | `collector/diagnosis.py` | Walks the layers and compares locations to name the root cause |
| Collector | `collector/app.py` | Stores checks and logs in SQLite, runs the diagnosis, opens/closes incidents (with debounce), serves the API and dashboard |
| Dashboard | `collector/static/` | Root-cause path, response time, packet loss, availability, server health, incidents, live logs, chaos buttons |

### How the diagnosis thinks

1. **Does every location fail, or only some?** If only one fails, the server is fine and the problem is the network path from there.
2. **DNS:** no answer → DNS is broken. Answer differs from the last working IP → the DNS record was changed.
3. **Route:** traceroute never reaches the server → it's unreachable or a route is broken.
4. **TCP:** *refused* means the server replied "nothing is listening" (app crashed). *Timeout* means the packets were silently dropped (firewall).
5. **HTTP:** the app answered with 500 → check the host. Inodes at 100% → disk full.

### The 6 faults

| Fault | How it's done | Expected diagnosis |
|---|---|---|
| App crash | kill the app process | App has crashed (TCP refused) |
| Firewall block | `iptables -j DROP` on port 8000 | Port blocked by firewall (TCP timeout) |
| Wrong DNS record | change the dnsmasq record | DNS points to the wrong server |
| Broken route (US) | `ip route add blackhole` on the US checker | Route broken from US West only |
| Packet loss (US) | `tc netem` delay + loss (or iptables random drop) | Slow/unreliable network from US West |
| Disk full | fill every inode on the app's volume | Server out of disk space |

## Check a real website

Works on macOS or Linux, no root needed. It checks DNS, the network route, the TCP connection, the **SSL certificate** (valid? days until it expires?) and the page itself, then tells you what's wrong.

```bash
git clone https://github.com/LaithAbuhannun/rootline && cd rootline
./run_real.sh                # dashboard opens at http://localhost:8080
./run_real.sh example.com    # or start with a site already added
```

Then **paste any link into the Websites box** on the left and press Add. Rootline watches every site you add (up to 20), shows a green/amber/red dot for each, and remembers them next time. Click a site to see its full diagnosis.

**Backend checks.** From the outside Rootline can't see inside a server, but it can check the backend through the front door. Add an optional backend URL such as `https://example.com/api/health`. If the page loads but that URL fails, Rootline reports "Website loads, but its backend is failing". A 5xx on the page means the app is broken, and "connection refused" means the app process is down.

Real-site mode only looks; it never changes anything, so the Chaos lab is hidden. Server health (disk, inodes) needs the agent running on the server, so it only shows for servers you run. Many sites block ping/traceroute; Rootline treats a server that answers on TCP as reachable even if ping is blocked.

## Put it online (Render, free)

The repo has a `Dockerfile` and `render.yaml`. On render.com: New → Blueprint → pick this repo, set `ROOTLINE_PASSWORD` (the dashboard password) and optionally `ROOTLINE_SEED_SITES` (e.g. `example.com,other.com`). The online version refuses private/internal addresses and asks for the password before showing anything. The free tier sleeps when idle and forgets added sites, so seed the ones you care about.

## Run the lab

Needs Linux with root, e.g. an Ubuntu VM. On a Mac: `brew install multipass && multipass launch -n rootline -c 2 -m 2G`.

```bash
bash setup.sh        # install packages (once)
sudo make up         # build the lab and start everything → http://<vm-ip>:8080
sudo make bench      # break it 30 times and score it
make test            # unit tests for the diagnosis rules
sudo make down       # clean up
```

CI (GitHub Actions) runs the unit tests and a full lab benchmark on every push. A second workflow publishes the dashboard to GitHub Pages; `record_demo.py` makes the recording it replays.
