"""Benchmark: break the lab in 6 different ways, several times each, and measure
whether Rootline names the right root cause and how quickly.
Usage (lab must be running):  python3 bench.py --rounds 3"""
import argparse, json, time, urllib.request

API = "http://localhost:8080"
EXPECTED = {"app_crash": "app_down", "firewall": "firewall", "dns_wrong": "dns_wrong",
            "route_broken": "route_broken", "packet_loss": "net_degraded", "disk_full": "disk_full"}


def call(path, body=None):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=40).read())


def diag():
    return call("/api/state")["diagnosis"]["code"]


def wait_for(pred, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        c = diag()
        if pred(c):
            return c, time.time() - t0
        time.sleep(0.5)
    return diag(), None


def main():
    a = argparse.ArgumentParser(); a.add_argument("--rounds", type=int, default=3); a.add_argument("--only"); a = a.parse_args()
    results = []
    for rnd in range(1, a.rounds + 1):
        for fault, want in EXPECTED.items():
            if a.only and fault != a.only:
                continue
            wait_for(lambda c: c == "ok", 60)
            time.sleep(3)
            call(f"/api/faults/{fault}", {"action": "inject"})
            got, secs = wait_for(lambda c: c != "ok", 45)
            # give it a moment to settle, then take the final answer
            time.sleep(6)
            final = diag()
            call(f"/api/faults/{fault}", {"action": "recover"})
            ok = final == want
            results.append({"round": rnd, "fault": fault, "expected": want, "diagnosis": final,
                            "first_alert_s": round(secs, 1) if secs else None, "correct": ok})
            print(f"round {rnd}  {fault:13} expected {want:13} got {final:13} "
                  f"detected in {secs and round(secs, 1)}s  {'✓' if ok else '✗'}", flush=True)
    wait_for(lambda c: c == "ok", 60)
    correct = sum(r["correct"] for r in results)
    times = [r["first_alert_s"] for r in results if r["first_alert_s"]]
    summary = {"runs": len(results), "correct": correct, "accuracy_pct": round(100 * correct / len(results), 1),
               "mean_detect_s": round(sum(times) / len(times), 1), "max_detect_s": max(times)}
    print(json.dumps(summary, indent=2))
    json.dump({"summary": summary, "results": results}, open(f"bench_results{'_' + a.only if a.only else ''}.json", "w"), indent=2)


if __name__ == "__main__":
    main()
