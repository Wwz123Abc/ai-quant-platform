#!/usr/bin/env python3
"""How late is each free US quote source? Run on the server at the US open (cron, see tools/README).

For a few liquid stocks it asks Tencent, Sina and Nasdaq every INTERVAL seconds for WINDOW seconds and records, per answer, the
time the source stamps on it against this server's clock:
  - Tencent: the quote time (New York clock, seconds)
  - Sina: the time Sina last refreshed the quote (Beijing clock, seconds), and the last-trade time (minutes)
  - Nasdaq: only a price and whether it calls itself real-time (its timestamp has no time of day)
It also notes, for every price seen by more than one source, which source showed it first.
Output: data/latency/probe-YYYYMMDD.json (a summary and the raw samples). Nothing else on the server is touched.
Usage: latency_probe.py [--force]   (without --force it only runs in the minutes around 09:30 New York time)
"""
import datetime as dt
import json
import os
import statistics
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

SYMBOLS = {"NVDA": "usNVDA", "QQQM": "usQQQM"}   # Tencent codes; Sina uses gb_<lower>
INTERVAL, WINDOW = 3, 360
NY, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "latency")


def get(url, referer=None):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **({"Referer": referer} if referer else {})})
    t0 = time.time()
    raw = urllib.request.urlopen(req, timeout=8).read()
    return raw, t0, time.time()


def tencent(sym):
    raw, t0, t1 = get("https://qt.gtimg.cn/q=" + SYMBOLS[sym], "https://gu.qq.com/")
    f = raw.decode("gbk", "ignore").split("~")
    stamp = dt.datetime.strptime(f[30], "%Y-%m-%d %H:%M:%S").replace(tzinfo=NY)
    return {"price": float(f[3]), "stamp": stamp.timestamp(), "t0": t0, "t1": t1}


def sina(sym):
    raw, t0, t1 = get("https://hq.sinajs.cn/list=gb_" + sym.lower(), "https://finance.sina.com.cn/")
    f = raw.decode("gbk", "ignore").split('="', 1)[1].rsplit('"', 1)[0].split(",")
    stamp = dt.datetime.strptime(f[3], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    return {"price": float(f[1]), "stamp": stamp.timestamp(), "t0": t0, "t1": t1}


def nasdaq(sym):
    raw, t0, t1 = get("https://api.nasdaq.com/api/quote/%s/info?assetclass=%s" % (sym, "stocks" if sym == "NVDA" else "etf"), "https://www.nasdaq.com/")
    p = json.loads(raw)["data"]["primaryData"]
    return {"price": float(p["lastSalePrice"].replace("$", "").replace(",", "")), "stamp": None, "realtime": p.get("isRealTime"), "t0": t0, "t1": t1}


SOURCES = {"tencent": tencent, "sina": sina, "nasdaq": nasdaq}


def in_window(now):
    n = now.astimezone(NY)
    return n.weekday() < 5 and 9 * 60 + 25 <= n.hour * 60 + n.minute <= 9 * 60 + 45


def main():
    if "--force" not in sys.argv and not in_window(dt.datetime.now(dt.timezone.utc)):
        return
    samples, end = [], time.time() + WINDOW
    while time.time() < end:
        for sym in SYMBOLS:
            for name, fn in SOURCES.items():
                try:
                    r = fn(sym)
                    samples.append({"sym": sym, "src": name, **r})
                except Exception as e:
                    samples.append({"sym": sym, "src": name, "error": str(e)[:80], "t0": time.time()})
        time.sleep(INTERVAL)
    summary = {"ran_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "per_source": {}, "first_seen": {}}
    for name in SOURCES:
        ok = [s for s in samples if s["src"] == name and "price" in s]
        lag = [s["t1"] - s["stamp"] for s in ok if s.get("stamp")]
        rt = [s["t1"] - s["t0"] for s in ok]
        summary["per_source"][name] = {
            "answers": len(ok), "errors": sum(1 for s in samples if s["src"] == name and "error" in s),
            "stamp_lag_s": {"median": round(statistics.median(lag), 1), "p90": round(sorted(lag)[int(len(lag) * 0.9)], 1), "min": round(min(lag), 1)} if lag else None,
            "request_s_median": round(statistics.median(rt), 2) if rt else None,
            "calls_itself_realtime": sorted({str(s.get("realtime")) for s in ok if "realtime" in s}) or None}
    # for each price that two sources both showed: how much later the slower one first showed it
    for sym in SYMBOLS:
        first = {}
        for s in samples:
            if s["sym"] == sym and "price" in s:
                first.setdefault(s["src"], {}).setdefault(s["price"], s["t1"])
        for a in SOURCES:
            for b in SOURCES:
                if a < b and a in first and b in first:
                    d = [first[b][p] - first[a][p] for p in first[a] if p in first[b]]
                    if len(d) >= 5:
                        summary["first_seen"]["%s: %s vs %s" % (sym, a, b)] = {"prices_in_common": len(d), "median_s_later_for_second": round(statistics.median(d), 1)}
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "probe-%s.json" % dt.datetime.now(NY).strftime("%Y%m%d"))
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "samples": samples}, f, ensure_ascii=False)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
