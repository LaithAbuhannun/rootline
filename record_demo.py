"""Records a real lab run for the static demo site (GitHub Pages can't run the Python collector or
the Linux lab). Breaks each fault once, captures the dashboard state every 2s plus all logs, and
writes collector/static/demo/recording.json. The site replays it when no live collector is found."""
import json, os, time, urllib.request

API = "http://localhost:8080"
OUT = os.path.join(os.path.dirname(__file__), "collector", "static", "demo", "recording.json")
PLAN = [("app_crash", 16), ("firewall", 18), ("dns_wrong", 24), ("route_broken", 16), ("packet_loss", 20), ("disk_full", 16)]


def get(path):
    return json.loads(urllib.request.urlopen(API + path, timeout=30).read())


def post(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


frames, marks = [], {}
history = get("/api/state")["series"]


def snap(n):
    for _ in range(n):
        s = get("/api/state")
        frames.append({k: s[k] for k in ("now", "diagnosis", "latest", "incidents", "faults", "uptime", "mttd")})
        time.sleep(2)


first_log = get("/api/logs")[-1]["id"] if get("/api/logs") else 0
snap(15)                                   # 30 s of normal traffic
for fault, hold in PLAN:
    marks[fault] = len(frames)
    post(f"/api/faults/{fault}", {"action": "inject"})
    snap(hold // 2)
    post(f"/api/faults/{fault}", {"action": "recover"})
    snap(10)                               # 20 s to recover

logs, since = [], first_log
while True:
    rows = get(f"/api/logs?since={since}")
    if not rows:
        break
    logs += rows; since = rows[-1]["id"]
os.makedirs(os.path.dirname(OUT), exist_ok=True)
json.dump({"recorded": time.time(), "history": history, "frames": frames, "marks": marks, "logs": logs},
          open(OUT, "w"), separators=(",", ":"))
print(len(frames), "frames,", len(logs), "logs,", os.path.getsize(OUT) // 1024, "KB")
