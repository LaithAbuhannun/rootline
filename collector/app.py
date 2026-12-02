"""The collector: receives check results and logs, stores them in SQLite, runs the diagnosis,
opens/closes incidents, and serves the dashboard on http://localhost:8080."""
import json, logging, os, sqlite3, subprocess, sys, threading, time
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

app = Flask(__name__, static_folder="static")
logging.getLogger("werkzeug").setLevel(logging.ERROR)
lock = threading.Lock()
db = sqlite3.connect(DB, check_same_thread=False)
db.executescript("""
CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY, ts REAL, probe TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, ts REAL, source TEXT, level TEXT, message TEXT, fields TEXT);
CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY, code TEXT, title TEXT, summary TEXT, status TEXT,
  evidence TEXT, affected TEXT, started REAL, detected REAL, resolved REAL);
CREATE TABLE IF NOT EXISTS faults(name TEXT PRIMARY KEY, active INTEGER, since REAL);
CREATE INDEX IF NOT EXISTS checks_ts ON checks(ts);
""")
state = {"latest": {}, "last_good_ip": None, "diagnosis": diagnose([])}


def add_log(source, level, message, **fields):
    db.execute("INSERT INTO logs(ts,source,level,message,fields) VALUES(?,?,?,?,?)",
               (time.time(), source, level, message, json.dumps(fields)))


def evaluate():
    now = time.time()
    fresh = [r for r in state["latest"].values() if now - r["ts"] < STALE_S]
    silent = [r["probe"] for r in state["latest"].values() if now - r["ts"] >= STALE_S]
    d = diagnose(fresh, state["last_good_ip"])
    if silent and d["status"] == "ok":
        d = {"status": "degraded", "code": "probe_silent", "title": f"No data from {silent[0]}",
             "summary": f"The {silent[0]} checker has stopped reporting, so we can't see the site from there.",
             "evidence": [f"last report {int(now - state['latest'][silent[0]]['ts'])}s ago"], "affected": silent,
             "layer": None}
    # Debounce: only act on a new problem once two evaluations in a row agree (avoids flapping alerts)
    if d["code"] != state.get("pending"):
        state["pending"] = d["code"]
        if d["status"] != "ok":
            return state["diagnosis"]
    state["diagnosis"] = d
    open_inc = db.execute("SELECT id, code FROM incidents WHERE resolved IS NULL").fetchone()
    if d["status"] in ("ok", "unknown"):
        if open_inc:
            db.execute("UPDATE incidents SET resolved=? WHERE id=?", (now, open_inc[0]))
            add_log("rootline", "INFO", f"incident #{open_inc[0]} resolved", code=open_inc[1])
    elif not open_inc or open_inc[1] != d["code"]:
        if open_inc:
            db.execute("UPDATE incidents SET resolved=? WHERE id=?", (now, open_inc[0]))
        fault = db.execute("SELECT since FROM faults WHERE active=1 ORDER BY since DESC").fetchone()
        started = fault[0] if fault else now
        cur = db.execute("INSERT INTO incidents(code,title,summary,status,evidence,affected,started,detected) "
                         "VALUES(?,?,?,?,?,?,?,?)", (d["code"], d["title"], d["summary"], d["status"],
                                                     json.dumps(d["evidence"]), json.dumps(d["affected"]), started, now))
        add_log("rootline", "ERROR" if d["status"] == "down" else "WARN",
                f"incident #{cur.lastrowid} opened: {d['title']}", code=d["code"])
    db.commit()
    return d


@app.post("/api/report")
def report():
    r = request.get_json()
    with lock:
        state["latest"][r["probe"]] = r
        if r.get("http", {}).get("ok"):
            state["last_good_ip"] = r["dns"]["ip"]
        db.execute("INSERT INTO checks(ts,probe,data) VALUES(?,?,?)", (r["ts"], r["probe"], json.dumps(r)))
        db.execute("DELETE FROM checks WHERE ts < ?", (time.time() - 3 * 3600,))
        evaluate()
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
        d = state["diagnosis"]
        rows = db.execute("SELECT ts, probe, data FROM checks WHERE ts > ? ORDER BY ts", (now - 600,)).fetchall()
        incs = db.execute("SELECT id,code,title,summary,status,evidence,affected,started,detected,resolved "
                          "FROM incidents ORDER BY id DESC LIMIT 12").fetchall()
        faults = dict(db.execute("SELECT name, active FROM faults").fetchall())
        hour = db.execute("SELECT data FROM checks WHERE ts > ?", (now - 3600,)).fetchall()
    series = {}
    for ts, probe, data in rows:
        r = json.loads(data)
        series.setdefault(probe, []).append({
            "ts": ts, "ok": bool(r.get("http", {}).get("ok")), "http_ms": r.get("http", {}).get("ms"),
            "rtt_ms": (r.get("ping") or {}).get("rtt_ms"), "loss": (r.get("ping") or {}).get("loss"),
            "inode_pct": (r.get("host") or {}).get("inode_pct"), "mem_pct": (r.get("host") or {}).get("mem_pct"),
            "disk_pct": (r.get("host") or {}).get("disk_pct"), "load1": (r.get("host") or {}).get("load1")})
    oks = [json.loads(x[0]).get("http", {}).get("ok") for x in hour]
    det = [i[8] - i[7] for i in incs if i[8] and i[7]]
    return jsonify(
        now=now, mode="real" if REAL else "lab", diagnosis=d, latest=state["latest"], series=series,
        uptime=round(100 * sum(1 for o in oks if o) / len(oks), 2) if oks else None,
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


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


if __name__ == "__main__":
    with lock:
        add_log("rootline", "INFO", "collector started", port=8080)
        db.commit()
    app.run(host=os.environ.get("ROOTLINE_HOST", "127.0.0.1" if REAL else "0.0.0.0"), port=int(os.environ.get("ROOTLINE_PORT", 8080)), threaded=True)
