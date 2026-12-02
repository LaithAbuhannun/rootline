"""The demo website being monitored: a small online shop API.
Every request writes a short-lived session file to disk, like many real apps do,
so if the disk runs out of space or inodes the app starts failing."""
import logging, os, sys, time, uuid
from flask import Flask, jsonify, request, g

sys.path.insert(0, os.path.dirname(__file__))
from logship import log

DATA = "/tmp/rootline/webdata"
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)


@app.before_request
def start_timer():
    g.t0 = time.perf_counter()


@app.after_request
def access_log(resp):
    ms = round((time.perf_counter() - g.t0) * 1000, 1)
    level = "ERROR" if resp.status_code >= 500 else "INFO"
    log("web", level, f"{request.method} {request.path} {resp.status_code}", status=resp.status_code, ms=ms,
        client=request.remote_addr)
    return resp


@app.get("/")
def home():
    return jsonify(shop="Rootline Demo Shop", products=["Hoodie", "Cap", "Bottle"])


@app.get("/api/checkout")
def checkout():
    # Write a session file, then clean it up (this is what breaks when the disk is full)
    path = os.path.join(DATA, f"session-{uuid.uuid4().hex}")
    try:
        with open(path, "w") as f:
            f.write("cart=3 items")
        os.remove(path)
    except OSError as e:
        log("web", "ERROR", f"could not write session file: {e.strerror}", errno=e.errno, path=DATA)
        return jsonify(error="internal error"), 500
    return jsonify(ok=True, order=uuid.uuid4().hex[:8])


if __name__ == "__main__":
    log("web", "INFO", "shop app started", port=8000, pid=os.getpid())
    app.run(host="0.0.0.0", port=8000, threaded=True)
