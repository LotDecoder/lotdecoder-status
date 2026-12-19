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
Announced publish window (Dec 19 2026, /root): release_integrator writes window.json in this repo at "publish
started" (ops/publish_window.sh). While a window is open the owner's inbox stays quiet: every failure is still
recorded for the team (::warning annotation + job summary), but the job only ends FAILED (= GitHub's one "Run failed"
mail to team@, the owner's inbox) when the site has been down for 5+ minutes in a row, or 8 failed minutes in total
inside the window (a site that flaps), and only once per window
(a later run that finds a failed run since the window opened stays green). A window lasts at most 60 min from its
"from", whatever "until" says, so a forgotten window expires on its own. Outside a window nothing changed: two failed
checks 20 s apart end the run FAILED.
Until the release with /api/health is live, a health answer that is the app page (HTML) counts as "not yet
deployed" and is skipped, not an alarm.
"""
import json, sys, time, urllib.request, urllib.error, argparse, os, base64, calendar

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


WINDOW_MAX_S = 3600
OWNER_AFTER_S = 300
OWNER_TOTAL_MIN = 8  # flapping: 8 failed minutes inside one window, in a row or not (/root Dec 19 2026)
REPO = os.environ.get("GITHUB_REPOSITORY", "LotDecoder/lotdecoder-status")


def ts(v):
    """ISO time (2026-12-19T19:00:00Z) -> epoch seconds, or None."""
    try:
        return calendar.timegm(time.strptime(str(v).replace(".000", "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None


def active_window(doc, now):
    """(from, until) when the announced window is open at `now`, else None. Pure (tested)."""
    if not isinstance(doc, dict):
        return None
    a, b = ts(doc.get("from")), ts(doc.get("until"))
    if a is None or b is None:
        return None
    b = min(b, a + WINDOW_MAX_S)
    return (a, b) if a <= now < b else None


def gh(path):
    hdr = {"accept": "application/vnd.github+json", "user-agent": "lotdecoder-status/3"}
    if os.environ.get("GITHUB_TOKEN"):
        hdr["authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(f"https://api.github.com{path}", headers=hdr), timeout=10) as r:
        return json.loads(r.read())


def read_window():
    """window.json on main, fresh through the API (raw.githubusercontent caches 5 min). None = no window."""
    try:
        return json.loads(base64.b64decode(gh(f"/repos/{REPO}/contents/window.json?ref=main")["content"]))
    except Exception:
        return None


def owner_mailed_since(start):
    """True when a live-check run already FAILED (= GitHub mailed) since the window opened (not this run)."""
    try:
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start))
        runs = gh(f"/repos/{REPO}/actions/workflows/check.yml/runs?status=failure&created=%3E%3D{iso}&per_page=5")["workflow_runs"]
        me = str(os.environ.get("GITHUB_RUN_ID", ""))
        return any(str(r.get("id")) != me for r in runs)
    except Exception:
        return False


def decide(down, now, win, st):
    """One round's verdict. st = {"since": epoch of the first failed round or None, "mailed": bool}. Pure (tested).
    ok | fail (outside a window: unchanged) | quiet (in a window: team record only) | owner (in a window, down 5+ min
    in a row, or 8 failed minutes in total inside the window (a flapping site): end FAILED once so GitHub mails the owner)."""
    if not down:
        st["since"] = None
        return "ok"
    if st.get("since") is None:
        st["since"] = now
    if win is None:
        return "fail"
    if st.get("win") != win[0]:
        st["win"], st["total"] = win[0], 0
    st["total"] = st.get("total", 0) + 1  # one failed round = one minute down inside this window
    if st.get("mailed") or (now - st["since"] < OWNER_AFTER_S and st["total"] < OWNER_TOTAL_MIN):
        return "quiet"
    st["mailed"] = True
    return "owner"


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


def summary(text):
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a").write(text + "\n")


def main(argv=None, round_fn=one_round, clock=time.time, sleep=time.sleep, window_fn=read_window, mailed_fn=owner_mailed_since):
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=50)
    ap.add_argument("--drill", action="store_true", help="fail on purpose once to prove the alert email reaches team@")
    a = ap.parse_args(argv)
    if a.drill:
        print("LOT DECODER DRILL: test alert, nothing is down")
        sys.exit(1)
    end = clock() + a.minutes * 60
    i = 0
    st = {"since": None, "mailed": False}
    seen = None  # window start we already asked GitHub about
    while True:
        t = clock()
        down = round_fn(i)
        now = clock()
        stamp = time.strftime("%H:%M:%SZ", time.gmtime(now))
        win = active_window(window_fn(), now) if down or st["since"] is not None else None
        if win and seen != win[0]:
            seen = win[0]
            st["mailed"] = st["mailed"] or mailed_fn(win[0])
        verdict = decide(down, now, win, st)
        if verdict == "fail":
            msg = "LOT DECODER DOWN: " + " | ".join(down)
            print(f"{stamp} {msg}")
            summary(f"## {msg}\n\nOwner: release_integrator (answer within 15 minutes), backup uptime_architect.")
            sys.exit(1)
        if verdict == "owner":
            mins = round((now - st["since"]) / 60, 1)
            why = f"STILL DOWN after {mins} min" if now - st["since"] >= OWNER_AFTER_S else f"DOWN {st['total']} min in total, on and off,"
            msg = f"LOT DECODER {why} during an announced publish: " + " | ".join(down)
            print(f"{stamp} {msg}")
            summary(f"## {msg}\n\nWindow {time.strftime('%H:%M', time.gmtime(win[0]))}-{time.strftime('%H:%M', time.gmtime(win[1]))}Z. Owner: release_integrator (answer within 15 minutes), backup uptime_architect.")
            sys.exit(1)
        if verdict == "quiet":
            mins = round((now - st["since"]) / 60, 1)
            why = " | ".join(down)
            print(f"::warning title=Down {mins} min (publish window, owner not mailed{', already mailed once' if st['mailed'] else ''})::{why}")
            print(f"{stamp} QUIET DOWN ({mins} min, publish window): {why}", flush=True)
            summary(f"- {stamp} down {mins} min in the publish window (team record only): {why}")
        else:
            print(f"{stamp} ok ({i})", flush=True)
        i += 1
        if clock() + 60 > end:
            return
        sleep(max(0, 60 - (clock() - t)))


if __name__ == "__main__":
    main()
