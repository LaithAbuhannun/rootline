"""Host agent: runs next to the app on the server and reports how the machine itself is doing
(disk space, inodes, memory, CPU load, whether the app process is alive).
It runs as a separate process, so it still answers when the app has crashed."""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(__file__))
from logship import log

DATA = "/tmp/rootline/webdata"
PIDFILE = "/tmp/rootline/web.pid"


def app_alive():
    try:
        pid = int(open(PIDFILE).read().strip())
        os.kill(pid, 0)  # signal 0 = "does this process exist?" (a system call, no signal sent)
        return True
    except (OSError, ValueError):
        return False


def mem_pct():
    info = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":")
        info[k] = int(v.split()[0])
    return round(100 * (1 - info["MemAvailable"] / info["MemTotal"]), 1)


def snapshot():
    st = os.statvfs(DATA)  # filesystem stats: blocks and inodes, used vs free
    disk = 100 * (1 - st.f_bavail / st.f_blocks) if st.f_blocks else 0
    inodes = 100 * (1 - st.f_favail / st.f_files) if st.f_files else 0
    return {"disk_pct": round(disk, 1), "inode_pct": round(inodes, 1), "inodes_free": st.f_favail,
            "mem_pct": mem_pct(), "load1": round(os.getloadavg()[0], 2), "app_up": app_alive()}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(snapshot()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    log("agent", "INFO", "host agent started", port=9100)
    last = None
    import threading

    def watch():  # log when something on the host changes, so it shows in the log stream
        global last
        while True:
            s = snapshot()
            if last is not None:
                if s["app_up"] != last["app_up"]:
                    log("agent", "INFO" if s["app_up"] else "ERROR",
                        "app process is running" if s["app_up"] else "app process is not running")
                if s["inode_pct"] >= 95 and last["inode_pct"] < 95:
                    log("agent", "WARN", f"inodes almost exhausted on {DATA}", inode_pct=s["inode_pct"])
            last = s
            time.sleep(2)
    threading.Thread(target=watch, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 9100), Handler).serve_forever()
