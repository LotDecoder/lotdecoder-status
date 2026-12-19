#!/usr/bin/env python3
"""Lot Decoder 1-minute live check (uptime plan item 5, Dec 19 2026). $0: public repo, standard runner.

One run checks every 60 s for --minutes (default 50); the next scheduled run waits in the queue and takes over.
A check that fails is rechecked 20 s later; failing twice = DOWN -> the run ends FAILED -> GitHub emails
team@lotdecoder.com (the account that owns this workflow). The summary line starts with "LOT DECODER DOWN:".

Checks (both app hosts + the public site):
  /api/health ok:true          pplx host and lotdecoder.com (503 while booting or saves stuck)
  /api/sync-status ready:true  pplx host and lotdecoder.com
  https://lotdecoder.com/      home page HTML
  every 5th minute: saves accepted (POST /api/finder savedOnly) and saves not stuck
Until the release with /api/health is live, a health answer that is the app page (HTML) counts as "not yet
deployed" and is skipped, not an alarm.
"""
import json, sys, time, urllib.request, urllib.error, argparse, os

PPLX = "https://lotunlocked.pplx.app/port/5000"
EDGE = "https://lotdecoder.com/port/5000"
UA = {"user-agent": "lotdecoder-status/2", "cache-control": "no-cache"}


def get(url, method="GET", body=None, timeout=15):
    t = time.time()
    req = urllib.request.Request(url, method=method, headers={**UA, **({"content-type": "application/json"} if body else {})}, data=body)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(20000).decode("utf8", "replace"), time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000).decode("utf8", "replace"), time.time() - t
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}", time.time() - t


def js(body):
    try:
        return json.loads(body)
    except Exception:
        return None


def health(base):
    def run():
        s, b, _ = get(f"{base}/api/health")
        j = js(b)
        if s == 200 and j is None and "<html" in b.lower():
            return "skip", "health route not deployed yet"
        if s == 200 and j and j.get("ok") is True:
            return "ok", ""
        return "bad", f"HTTP {s} {b[:120]!r}"
    return run


def ready(base):
    def run():
        s, b, _ = get(f"{base}/api/sync-status")
        j = js(b) or {}
        if s == 200 and j.get("ready") is True:
            if j.get("savesStuck"):
                return "bad", f"saves stuck {j.get('failingSec')}s {j.get('errorKind', '')}"
            return "ok", ""
        return "bad", f"HTTP {s} ready={j.get('ready')} {b[:100]!r}"
    return run


def home():
    s, b, _ = get("https://lotdecoder.com/")
    return ("ok", "") if s == 200 and "<html" in b.lower() else ("bad", f"HTTP {s}")


def saves():
    s, b, _ = get(f"{PPLX}/api/finder", "POST", b'{"savedOnly":true}', 30)
    return ("bad", f"HTTP {s}") if s == 0 or s >= 500 else ("ok", "")


CHECKS = [
    ("app health (pplx host)", health(PPLX), 1),
    ("app health (lotdecoder.com)", health(EDGE), 1),
    ("live data ready (pplx host)", ready(PPLX), 1),
    ("live data ready (lotdecoder.com)", ready(EDGE), 1),
    ("lotdecoder.com home page", home, 1),
    ("saves accepted", saves, 5),
]


def one_round(i, recheck_s=20):
    down = []
    for name, fn, every in CHECKS:
        if i % every:
            continue
        st, why = fn()
        if st == "bad":
            time.sleep(recheck_s)
            st, why = fn()
        if st == "bad":
            down.append(f"{name}: {why}")
        elif st == "skip" and i == 0:
            print(f"note: {name}: {why}")
    return down


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=50)
    ap.add_argument("--drill", action="store_true", help="fail on purpose once to prove the alert email reaches team@")
    a = ap.parse_args()
    if a.drill:
        print("LOT DECODER DRILL: test alert, nothing is down")
        sys.exit(1)
    end = time.time() + a.minutes * 60
    i = 0
    while True:
        t = time.time()
        down = one_round(i)
        stamp = time.strftime("%H:%M:%SZ", time.gmtime())
        if down:
            msg = "LOT DECODER DOWN: " + " | ".join(down)
            print(f"{stamp} {msg}")
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                open(os.environ["GITHUB_STEP_SUMMARY"], "a").write(f"## {msg}\n\nOwner: release_integrator (answer within 15 minutes), backup uptime_architect.\n")
            sys.exit(1)
        print(f"{stamp} ok ({i})", flush=True)
        i += 1
        if time.time() + 60 > end:
            return
        time.sleep(max(0, 60 - (time.time() - t)))


if __name__ == "__main__":
    main()
