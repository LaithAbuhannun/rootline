"""The collector: receives check results and logs, stores them in SQLite, runs the diagnosis,
opens/closes incidents, and serves the dashboard on http://localhost:8080.

Two modes:
  lab  - the checkers (separate processes) POST their results to /api/report (one site, id 0)
  real - you paste website links into the dashboard; the collector checks each one itself,
         every 10 seconds, from this computer. Sites are saved, so they survive a restart."""
import hmac, ipaddress, json, logging, os, socket, sqlite3, subprocess, sys, threading, time, urllib.parse
from flask import Flask, jsonify, request, send_from_directory

sys.path.insert(0, os.path.dirname(__file__))
from diagnosis import diagnose

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB = os.environ.get("ROOTLINE_DB", "/tmp/rootline/rootline.db")
os.makedirs(os.path.dirname(DB), exist_ok=True)
REAL = os.environ.get("ROOTLINE_MODE") == "real"   # real websites: no lab, no chaos buttons
FAULTS = {
    "app_crash": ("App crash", "Kill the shop app process"),
    "firewall": ("Firewall block", "Drop all traffic to port 8000"),
    "dns_wrong": ("Wrong DNS record", "Point shop.lab at 10.0.1.99"),
    "route_broken": ("Broken route (US)", "Blackhole the route from US West"),
    "packet_loss": ("Packet loss (US)", "300 ms delay + 30% loss on US link"),
    "disk_full": ("Disk out of inodes", "Fill every file slot on the server"),
}
if REAL:
    FAULTS = {}
STALE_S = 60  # a quiet checker is NOT a healthy checker: keep its last result for a minute
CHECK_EVERY = float(os.environ.get("ROOTLINE_EVERY", 10))
MAX_SITES = 20
PASSWORD = os.environ.get("ROOTLINE_PASSWORD")        # online version: ask for this before showing anything
PUBLIC = os.environ.get("ROOTLINE_PUBLIC") == "1"     # online version: refuse private/internal addresses

app = Flask(__name__, static_folder="static")
logging.getLogger("werkzeug").setLevel(logging.ERROR)
lock = threading.RLock()
db = sqlite3.connect(DB, check_same_thread=False)
db.executescript("""
CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY, ts REAL, probe TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, ts REAL, source TEXT, level TEXT, message TEXT, fields TEXT);
CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY, code TEXT, title TEXT, summary TEXT, status TEXT,
  evidence TEXT, affected TEXT, started REAL, detected REAL, resolved REAL);
CREATE TABLE IF NOT EXISTS faults(name TEXT PRIMARY KEY, active INTEGER, since REAL);
CREATE TABLE IF NOT EXISTS sites(id INTEGER PRIMARY KEY, url TEXT, api_url TEXT, host TEXT, added REAL);
CREATE INDEX IF NOT EXISTS checks_ts ON checks(ts);
""")
for table, col in (("checks", "site INTEGER DEFAULT 0"), ("checks", "ok INTEGER"), ("incidents", "site INTEGER DEFAULT 0")):
    try:  # older databases don't have these columns yet
        db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
    except sqlite3.OperationalError:
        pass
db.commit()

EMPTY = diagnose([])
S = {}  # site id -> {"latest", "last_good_ip", "diagnosis", "pending"}
MONITORS = {}  # site id -> {"stop": Event}


def site_state(site):
    return S.setdefault(site, {"latest": {}, "last_good_ip": None, "diagnosis": EMPTY, "pending": None})


def add_log(source, level, message, **fields):
    db.execute("INSERT INTO logs(ts,source,level,message,fields) VALUES(?,?,?,?,?)",
               (time.time(), source, level, message, json.dumps(fields)))


def evaluate(site):
    st = site_state(site)
    now = time.time()
    fresh = [r for r in st["latest"].values() if now - r["ts"] < STALE_S]
    silent = [r["probe"] for r in st["latest"].values() if now - r["ts"] >= STALE_S]
    d = diagnose(fresh, st["last_good_ip"])
    if silent and d["status"] == "ok":
        d = {"status": "degraded", "code": "probe_silent", "title": f"No data from {silent[0]}",
             "summary": f"The {silent[0]} checker has stopped reporting, so we can't see the site from there.",
             "evidence": [f"last report {int(now - st['latest'][silent[0]]['ts'])}s ago"], "affected": silent,
             "layer": None}
    # Debounce: only act on a new problem once two evaluations in a row agree (avoids flapping alerts)
    if d["code"] != st["pending"]:
        st["pending"] = d["code"]
        if d["status"] != "ok":
            return st["diagnosis"]
    st["diagnosis"] = d
    open_inc = db.execute("SELECT id, code FROM incidents WHERE resolved IS NULL AND site=?", (site,)).fetchone()
    host = (next(iter(st["latest"].values()), {}) or {}).get("target") or "site"
    if d["status"] in ("ok", "unknown"):
        if open_inc:
            db.execute("UPDATE incidents SET resolved=? WHERE id=?", (now, open_inc[0]))
            add_log("rootline", "INFO", f"{host}: incident #{open_inc[0]} resolved", code=open_inc[1])
    elif not open_inc or open_inc[1] != d["code"]:
        if open_inc:
            db.execute("UPDATE incidents SET resolved=? WHERE id=?", (now, open_inc[0]))
        fault = db.execute("SELECT since FROM faults WHERE active=1 ORDER BY since DESC").fetchone() if not REAL else None
        started = fault[0] if fault else now
        cur = db.execute("INSERT INTO incidents(code,title,summary,status,evidence,affected,started,detected,site) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (d["code"], d["title"], d["summary"], d["status"],
                                                       json.dumps(d["evidence"]), json.dumps(d["affected"]), started, now, site))
        add_log("rootline", "ERROR" if d["status"] == "down" else "WARN",
                f"{host}: incident #{cur.lastrowid} opened: {d['title']}", code=d["code"])
    db.commit()
    return d


def ingest(site, r):
    """Store one check result for a site and re-run the diagnosis."""
    with lock:
        st = site_state(site)
        st["latest"][r["probe"]] = r
        if r.get("http", {}).get("ok") and r.get("dns", {}).get("ip"):
            st["last_good_ip"] = r["dns"]["ip"]
        db.execute("INSERT INTO checks(ts,probe,data,site,ok) VALUES(?,?,?,?,?)",
                   (r["ts"], r["probe"], json.dumps(r), site, 1 if r.get("http", {}).get("ok") else 0))
        db.execute("DELETE FROM checks WHERE ts < ?", (time.time() - 3 * 3600,))
        evaluate(site)


# ---------- real-site monitoring: one background thread per site ----------
def monitor(site, url, api_url, stop):
    sys.path.insert(0, os.path.join(ROOT, "probe"))
    import probe  # the same checker the lab uses
    cache, last_ok, host = {}, None, urllib.parse.urlparse(url).hostname
    while not stop.is_set():
        t0 = time.time()
        try:
            res = probe.check_site(url, "This computer", cache, api_url)
        except Exception as e:  # never let one bad site kill its checker
            res = {"probe": "This computer", "ts": time.time(), "target": host, "url": url,
                   "dns": {"ok": False, "ip": None, "error": type(e).__name__}}
        if stop.is_set():
            break
        ok = bool(res.get("http", {}).get("ok"))
        with lock:
            if ok != last_ok:
                add_log(f"probe:{host}", "INFO" if ok else "ERROR", f"{host} is {'reachable' if ok else 'failing'}",
                        dns=res["dns"].get("ip"), tcp=res.get("tcp", {}).get("state"), http=res.get("http", {}).get("status"))
                last_ok = ok
            ingest(site, res)
        stop.wait(max(0.5, CHECK_EVERY - (time.time() - t0)))


def start_monitor(row):
    sid, url, api_url = row
    stop = threading.Event()
    MONITORS[sid] = {"stop": stop}
    threading.Thread(target=monitor, args=(sid, url, api_url, stop), daemon=True).start()


def normalize(raw):
    """Turn what a person pastes ('uts.edu.au', 'https://x.com/a') into a clean URL, or None."""
    raw = (raw or "").strip()
    if not raw or " " in raw:
        return None
    if "://" not in raw:
        raw = "https://" + raw
    u = urllib.parse.urlparse(raw)
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname and u.hostname != "localhost":
        return None
    return raw


def current_site(arg):
    if not REAL:
        return 0
    ids = [r[0] for r in db.execute("SELECT id FROM sites ORDER BY id")]
    try:
        sid = int(arg)
    except (TypeError, ValueError):
        sid = None
    return sid if sid in ids else (ids[0] if ids else None)


@app.before_request
def require_password():
    if request.path == "/healthz":   # Render's health check must work without the password
        return None
    if not PASSWORD:
        return None
    auth = request.authorization
    if auth and hmac.compare_digest(auth.password or "", PASSWORD):
        return None
    return ("Password needed", 401, {"WWW-Authenticate": 'Basic realm="Rootline"'})


def is_internal(host):
    """True if the host points at this machine or a private network (blocked in the online version,
    so nobody can use Rootline to poke around the server's own network)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return any(not ipaddress.ip_address(i[4][0]).is_global for i in infos)


@app.get("/api/sites")
def list_sites():
    now = time.time()
    with lock:
        rows = db.execute("SELECT id,url,api_url,host FROM sites ORDER BY id").fetchall()
        out = []
        for sid, url, api_url, host in rows:
            d = site_state(sid)["diagnosis"]
            up = db.execute("SELECT AVG(ok) FROM checks WHERE site=? AND ts>?", (sid, now - 3600)).fetchone()[0]
            out.append({"id": sid, "url": url, "api_url": api_url, "host": host, "status": d["status"],
                        "title": d["title"], "uptime": None if up is None else round(100 * up, 1)})
    return jsonify(out)


@app.post("/api/sites")
def add_site():
    if not REAL:
        return jsonify(error="adding sites only works in real-site mode"), 400
    body = request.get_json(silent=True) or {}
    url = normalize(body.get("url"))
    if not url:
        return jsonify(error="That doesn't look like a website. Try something like example.com"), 400
    api_url = None
    if (body.get("api_url") or "").strip():
        api_url = normalize(body["api_url"])
        if not api_url:
            return jsonify(error="The backend check URL doesn't look right"), 400
    host = urllib.parse.urlparse(url).hostname
    if PUBLIC and (is_internal(host) or (api_url and is_internal(urllib.parse.urlparse(api_url).hostname))):
        return jsonify(error="That address is on a private network, so it can't be checked from the internet"), 400
    with lock:
        n = db.execute("SELECT COUNT(*) FROM sites").fetchone()[0]
        if n >= MAX_SITES:
            return jsonify(error=f"Up to {MAX_SITES} sites at a time"), 400
        dup = db.execute("SELECT id FROM sites WHERE url=?", (url,)).fetchone()
        if dup:
            return jsonify(id=dup[0], existing=True)
        cur = db.execute("INSERT INTO sites(url,api_url,host,added) VALUES(?,?,?,?)", (url, api_url, host, time.time()))
        add_log("rootline", "INFO", f"now watching {host}", url=url)
        db.commit()
        start_monitor((cur.lastrowid, url, api_url))
    return jsonify(id=cur.lastrowid)


@app.delete("/api/sites/<int:sid>")
def remove_site(sid):
    with lock:
        m = MONITORS.pop(sid, None)
        if m:
            m["stop"].set()
        row = db.execute("SELECT host FROM sites WHERE id=?", (sid,)).fetchone()
        db.execute("DELETE FROM sites WHERE id=?", (sid,))
        db.execute("DELETE FROM checks WHERE site=?", (sid,))
        db.execute("DELETE FROM incidents WHERE site=?", (sid,))
        S.pop(sid, None)
        if row:
            add_log("rootline", "INFO", f"stopped watching {row[0]}")
        db.commit()
    return jsonify(ok=True)


@app.post("/api/report")
def report():
    r = request.get_json()
    ingest(0, r)
    return jsonify(ok=True)


@app.post("/api/logs")
def ingest_logs():
    with lock:
        db.executemany("INSERT INTO logs(ts,source,level,message,fields) VALUES(?,?,?,?,?)",
                       [(e["ts"], e["source"], e["level"], e["message"], json.dumps(e.get("fields", {})))
                        for e in request.get_json()])
        db.commit()
    return jsonify(ok=True)


@app.get("/api/logs")
def get_logs():
    since = int(request.args.get("since", 0))
    q, args = "SELECT id,ts,source,level,message,fields FROM logs WHERE id>?", [since]
    if request.args.get("level"):
        q += " AND level=?"; args.append(request.args["level"])
    if request.args.get("q"):
        q += " AND (message LIKE ? OR source LIKE ?)"; args += [f"%{request.args['q']}%"] * 2
    rows = db.execute(q + " ORDER BY id DESC LIMIT 300", args).fetchall()
    return jsonify([{"id": i, "ts": t, "source": s, "level": l, "message": m, "fields": json.loads(f)}
                    for i, t, s, l, m, f in reversed(rows)])


@app.get("/api/state")
def get_state():
    now = time.time()
    with lock:
        site = current_site(request.args.get("site"))
        if site is None:   # real mode, nothing added yet
            d = {"status": "unknown", "code": "no_sites", "title": "Add a website to start",
                 "summary": "Paste a link in the box on the left, like example.com. Rootline will check it every 10 seconds "
                            "and tell you the root cause if something breaks.", "evidence": [], "affected": [], "layer": None}
            return jsonify(now=now, mode="real", site=None, diagnosis=d, latest={}, series={}, uptime=None, mttd=None,
                           incidents=[], faults=[])
        st = site_state(site)
        d = st["diagnosis"]
        rows = db.execute("SELECT ts, probe, data FROM checks WHERE ts > ? AND site=? ORDER BY ts", (now - 600, site)).fetchall()
        incs = db.execute("SELECT id,code,title,summary,status,evidence,affected,started,detected,resolved "
                          "FROM incidents WHERE site=? ORDER BY id DESC LIMIT 12", (site,)).fetchall()
        faults = dict(db.execute("SELECT name, active FROM faults").fetchall())
        up = db.execute("SELECT AVG(ok) FROM checks WHERE site=? AND ts > ?", (site, now - 3600)).fetchone()[0]
        latest = dict(st["latest"])
    series = {}
    for ts, probe, data in rows:
        r = json.loads(data)
        series.setdefault(probe, []).append({
            "ts": ts, "ok": bool(r.get("http", {}).get("ok")), "http_ms": r.get("http", {}).get("ms"),
            "rtt_ms": (r.get("ping") or {}).get("rtt_ms"), "loss": (r.get("ping") or {}).get("loss"),
            "inode_pct": (r.get("host") or {}).get("inode_pct"), "mem_pct": (r.get("host") or {}).get("mem_pct"),
            "disk_pct": (r.get("host") or {}).get("disk_pct"), "load1": (r.get("host") or {}).get("load1")})
    det = [i[8] - i[7] for i in incs if i[8] and i[7]]
    return jsonify(
        now=now, mode="real" if REAL else "lab", site=site, diagnosis=d, latest=latest, series=series,
        uptime=None if up is None else round(100 * up, 2),
        mttd=round(sum(det) / len(det), 1) if det else None,
        incidents=[{"id": i[0], "code": i[1], "title": i[2], "summary": i[3], "status": i[4],
                    "evidence": json.loads(i[5]), "affected": json.loads(i[6]), "started": i[7],
                    "detected": i[8], "resolved": i[9]} for i in incs],
        faults=[{"name": k, "label": v[0], "desc": v[1], "active": bool(faults.get(k))} for k, v in FAULTS.items()])


@app.post("/api/faults/<name>")
def fault(name):
    if name not in FAULTS:
        return jsonify(error="unknown fault"), 404
    action = request.get_json().get("action", "inject")
    out = subprocess.run(["bash", os.path.join(ROOT, "lab", "faults.sh"), name, action],
                         capture_output=True, text=True, timeout=30)
    with lock:
        db.execute("INSERT OR REPLACE INTO faults(name,active,since) VALUES(?,?,?)",
                   (name, 1 if action == "inject" else 0, time.time()))
        add_log("chaos", "WARN" if action == "inject" else "INFO",
                f"fault {'injected' if action == 'inject' else 'recovered'}: {FAULTS[name][0]}", fault=name)
        db.commit()
    return jsonify(ok=out.returncode == 0, output=(out.stdout + out.stderr).strip())


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


def boot():
    with lock:
        add_log("rootline", "INFO", "collector started", port=8080)
        db.commit()
        if REAL:   # resume watching the sites saved last time
            # ROOTLINE_SEED_SITES="a.com,b.com" adds these on startup (the free online server forgets its data)
            for raw in filter(None, (s.strip() for s in os.environ.get("ROOTLINE_SEED_SITES", "").split(","))):
                url = normalize(raw)
                if url and not db.execute("SELECT 1 FROM sites WHERE url=?", (url,)).fetchone():
                    db.execute("INSERT INTO sites(url,api_url,host,added) VALUES(?,?,?,?)",
                               (url, None, urllib.parse.urlparse(url).hostname, time.time()))
            db.commit()
            for row in db.execute("SELECT id,url,api_url FROM sites ORDER BY id").fetchall():
                start_monitor(row)


boot()

if __name__ == "__main__":
    app.run(host=os.environ.get("ROOTLINE_HOST", "127.0.0.1" if REAL else "0.0.0.0"), port=int(os.environ.get("ROOTLINE_PORT", 8080)), threaded=True)
