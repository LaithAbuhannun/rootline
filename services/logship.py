"""Tiny log shipper: every service sends its logs to the collector in the background,
so all logs end up in one place (like a mini Datadog / ELK)."""
import json, os, queue, threading, time, urllib.request

COLLECTOR = os.environ.get("ROOTLINE_COLLECTOR", "http://10.0.9.2:8080")
_q: "queue.Queue[dict]" = queue.Queue(maxsize=5000)


def log(source: str, level: str, message: str, **fields):
    entry = {"ts": time.time(), "source": source, "level": level, "message": message, "fields": fields}
    print(json.dumps(entry), flush=True)  # also print locally, like any normal service
    try:
        _q.put_nowait(entry)
    except queue.Full:
        pass  # never let logging take the service down


def _sender():
    while True:
        batch = [_q.get()]
        time.sleep(0.5)
        while not _q.empty() and len(batch) < 200:
            batch.append(_q.get_nowait())
        try:
            req = urllib.request.Request(COLLECTOR + "/api/logs", data=json.dumps(batch).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=2).read()
        except Exception:
            pass  # collector unreachable: drop the batch instead of blocking


threading.Thread(target=_sender, daemon=True).start()
