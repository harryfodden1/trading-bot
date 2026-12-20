"""Builds a sample site from made-up prices (no token needed): python tests/make_sample_site.py <empty folder>"""
import csv, datetime as dt, importlib.util, json, math, os, random, sys, shutil
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
spec = importlib.util.spec_from_file_location("pt", os.path.join(ROOT, "paper_trades.py")); pt = importlib.util.module_from_spec(spec); spec.loader.exec_module(pt)
UTC = dt.timezone.utc; H = dt.timedelta(hours=1)
def T(s): return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)
NOW = T("2026-12-15T12:30")
def market_open(t):
    wd = t.weekday()
    return not (wd == 5 or (wd == 4 and t.hour >= 22) or (wd == 6 and t.hour < 22))
random.seed(7)
def series(pair, base, vol, start):
    out, t, c = [], start, base
    while t < NOW:
        if market_open(t):
            o = c; c = o + random.gauss(0, vol)
            out.append({"t": t, "o": o, "h": max(o, c) + abs(random.gauss(0, vol/2)), "l": min(o, c) - abs(random.gauss(0, vol/2)), "c": c, "done": t + H <= NOW})
        t += H
    return out
BASE = {"EUR_USD": (1.0850, 0.0004), "GBP_USD": (1.2800, 0.0005), "USD_JPY": (150.0, 0.045), "AUD_USD": (0.6500, 0.0003)}
S = {p: series(p, b, v, T("2026-10-01T00:00")) for p, (b, v) in BASE.items()}
def dly(p):
    cs = S[p]; days = {}
    for c in cs: days.setdefault(c["t"].date(), []).append(c)
    out = []
    for d, l in sorted(days.items()):
        out.append({"t": dt.datetime(d.year, d.month, d.day, tzinfo=UTC), "o": l[0]["o"], "h": max(x["h"] for x in l), "l": min(x["l"] for x in l), "c": l[-1]["c"], "done": d < NOW.date()})
    return out
D = {p: dly(p) for p in S}
class R:
    def __init__(s, j): s.j = j
    def raise_for_status(s): pass
    def json(s): return s.j
SENT = []
def get(url, headers=None, params=None, timeout=None):
    if url.endswith("/instruments"):
        return R({"instruments": [{"name": "EUR_USD", "financing": {"longRate": "-0.0329", "shortRate": "0.0124"}},
                                  {"name": "GBP_USD", "financing": {"longRate": "-0.0100", "shortRate": "-0.0150"}},
                                  {"name": "USD_JPY", "financing": {"longRate": "0.0310", "shortRate": "-0.0520"}},
                                  {"name": "AUD_USD", "financing": {"longRate": "-0.0200", "shortRate": "0.0010"}}]})
    if "faireconomy" in url:
        return R([{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-15T13:30:00+00:00", "impact": "High"},
                  {"title": "BoE rate decision", "country": "GBP", "date": "2026-12-16T12:00:00+00:00", "impact": "High"}])
    if url.endswith("/openTrades"):
        return R({"trades": [{"id": str(i), "instrument": o["order"]["instrument"], "currentUnits": o["order"]["units"], "price": "1.0",
                              "unrealizedPL": "-1.25", "openTime": "2026-12-15T09:00:00Z", "clientExtensions": {"tag": o["order"]["clientExtensions"]["tag"]}, "stopLossOrder": {"price": "1.0"}} for i, o in enumerate(SENT)]})
    if url.endswith("/trades"):
        return R({"trades": [{"instrument": "EUR_USD", "initialUnits": "-1200", "price": "1.08610", "averageClosePrice": "1.08540", "realizedPL": "0.66",
                              "closeTime": "2026-12-14T15:00:00Z", "clientExtensions": {"tag": "news:EUR_USD:1797000000"}}]})
    if url.endswith("/summary"):
        return R({"account": {"currency": "GBP", "balance": "100000.66", "unrealizedPL": "-2.50"}})
    if url.endswith("/pricing"):
        last = {p: S[p][-1]["c"] for p in S}; last["GBP_JPY"] = last["GBP_USD"] * last["USD_JPY"]
        half = {"EUR_USD": 0.00007, "GBP_USD": 0.0001, "USD_JPY": 0.007, "AUD_USD": 0.00007, "GBP_JPY": 0.015}
        return R({"prices": [{"instrument": i, "bids": [{"price": str(round(v - half[i], 5))}], "asks": [{"price": str(round(v + half[i], 5))}]} for i, v in last.items()]})
    pair = url.split("/instruments/")[1].split("/")[0]
    cs = S[pair] if params["granularity"] == "H1" else D[pair]
    if "from" in params:
        f = pt.parse_time(params["from"]); cs = [c for c in cs if c["t"] >= f][:params["count"]]
    else: cs = cs[-params["count"]:]
    return R({"candles": [{"time": c["t"].strftime("%Y-%m-%dT%H:%M:%S.000000000Z"), "complete": c["done"], "mid": {k: str(c[k]) for k in "ohlc"}} for c in cs]})
def post(url, headers=None, json=None, timeout=None):
    SENT.append(json); return R({"orderFillTransaction": {"price": "1.0", "pl": "0"}})
def put(url, headers=None, timeout=None):
    return R({"orderFillTransaction": {"price": "1.0", "pl": "0"}})
pt.requests.get = get; pt.requests.post = post; pt.requests.put = put; os.environ["OANDA_TOKEN"] = "x"; os.environ["OANDA_ACCOUNT_ID"] = "101-000-1"; pt.utc_now = lambda: NOW
out = sys.argv[1]; shutil.rmtree(out, ignore_errors=True); os.makedirs(out + "/.github/workflows"); os.chdir(out)
open(pt.WORKFLOW, "w").write('on:\n  schedule:\n    - cron: "17 6,9,12,15,18 * * 1-5"\n')
hdr = ["time_utc","version","status","USD","EUR","GBP","JPY","AUD","reason","n_new","n_fulltexts","n_skipped_old","n_skipped_undated","feeds","errors","EUR_USD","GBP_USD","USD_JPY","AUD_USD"]
def px(t):
    return [S[p][min(range(len(S[p])), key=lambda i: abs((S[p][i]["t"] - t).total_seconds()))]["c"] for p in BASE]
with open(pt.SIGNAL_LOG, "w", newline="") as f:
    w = csv.writer(f); w.writerow(hdr)
    for ts, sc, why in [("2026-12-09T09:17", (0, 1, 0, 0, 0), "ECB sounds hawkish"), ("2026-12-10T12:17", (1, 0, 0, 0, 0), "US data strong"), ("2026-12-14T09:17", (0, 0, 0, 0, 0), "quiet"), ("2026-12-15T08:27", (1, 0, -1, 0, 0), "UK pay growth falling behind inflation")]:
        w.writerow([ts + "+00:00", 2, "ok", *sc, why, 3, 1, 0, 0, '{"BBC":12,"ECB":3}', "", *[round(x, 5) for x in px(T(ts))]])
pcols = ["logged_at","report_date","status","error","EUR_net_pct","EUR_chg_pct","GBP_net_pct","GBP_chg_pct","JPY_net_pct","JPY_chg_pct","AUD_net_pct","AUD_chg_pct","EUR_USD_dir","GBP_USD_dir","USD_JPY_dir","AUD_USD_dir"]
with open(pt.POSITIONING_LOG, "w", newline="") as f:
    w = csv.writer(f); w.writerow(pcols)
    w.writerow(["2026-12-04T22:10:04Z","2026-12-01","ok","",-8.9,-2.08,2.2,-5.1,-0.14,5.4,1.69,-0.26,-1,-1,-1,-1])
    w.writerow(["2026-12-08T22:10:04Z","2026-12-08","ok","",-7.0,1.9,2.9,0.7,-0.5,-0.4,1.9,0.2,1,1,1,1])
with open(pt.CARRY_LOG, "w", newline="") as f:
    w = csv.writer(f); w.writerow(pt.CARRY_FIELDS)
    for pair, lo, sh in [("EUR_USD", -0.0329, 0.0124), ("USD_JPY", 0.031, -0.052), ("AUD_USD", -0.02, 0.001)]:
        w.writerow(["2026-12-14T07:00+00:00", pair, lo, sh])
pt.main()
tr = list(csv.DictReader(open("paper_trades.csv")))
from collections import Counter
print(Counter(r["book"] for r in tr)); print("index bytes", os.path.getsize("index.html"), "json", os.path.getsize("chart_data.json"))
