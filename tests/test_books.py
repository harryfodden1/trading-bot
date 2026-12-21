"""Tests for the paper books added to paper_trades.py: paging, positioning, practice rules, end to end."""
import csv, datetime as dt, importlib.util, json, math, os, statistics, sys, tempfile

import os as _os; ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
SCRIPT = _os.path.join(ROOT, "paper_trades.py")
UTC = dt.timezone.utc
passed = failed = 0
def check(name, cond, extra=""):
    global passed, failed
    if cond: passed += 1; print("PASS", name)
    else: failed += 1; print("FAIL", name, extra)

spec = importlib.util.spec_from_file_location("pt", SCRIPT); pt = importlib.util.module_from_spec(spec); spec.loader.exec_module(pt)
def T(s): return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)
NOW = T("2026-12-14T21:30")
H = dt.timedelta(hours=1)

def market_open(t):
    wd = t.weekday()
    if wd == 5: return False
    if wd == 4 and t.hour >= 22: return False
    if wd == 6 and t.hour < 22: return False
    return True

def hourly(start, end, fn=None):
    out, t = [], start.replace(minute=0, second=0, microsecond=0)
    while t < end:
        if market_open(t):
            o, h, l, c = (fn(t) if fn else (1.08, 1.0803, 1.0797, 1.08))
            out.append({"t": t, "o": o, "h": h, "l": l, "c": c, "done": t + H <= end})
        t += H
    return out

def daily(end, n=80, rng=0.008):
    out, d = [], end.replace(hour=0, minute=0) - dt.timedelta(days=n)
    for i in range(n):
        out.append({"t": d + dt.timedelta(days=i), "o": 1.08, "h": 1.08 + rng / 2, "l": 1.08 - rng / 2, "c": 1.08, "done": True})
    return out
DAILY = daily(NOW)

# ---- mock OANDA that honours from and count
CALLS = []
SERIES = {"H1": None, "D": None}
class Resp:
    def __init__(s, js): s._js = js
    def raise_for_status(s): pass
    def json(s): return s._js
def iso_o(t): return t.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
def fake_get(url, headers=None, params=None, timeout=None):
    assert "fxpractice" in url and "/orders" not in url and "/trades" not in url
    CALLS.append(dict(params))
    cs = SERIES[params["granularity"]]
    if "from" in params:
        f = pt.parse_time(params["from"]); cs = [c for c in cs if c["t"] >= f]
    cs = cs[:params["count"]] if "from" in params else cs[-params["count"]:]
    return Resp({"candles": [{"time": iso_o(c["t"]), "complete": c["done"], "mid": {k: str(c[k]) for k in ("o", "h", "l", "c")}} for c in cs]})
pt.requests.get = fake_get
os.environ["OANDA_TOKEN"] = "x"

# 1. paging
long_series = hourly(T("2025-01-01T00:00"), NOW)
SERIES["H1"] = long_series
check("1 fixture is longer than two pages", len(long_series) > 2 * pt.HISTORY_PAGE, len(long_series))
CALLS.clear()
got = pt.get_history("EUR_USD", "H1", T("2025-01-01T00:00"), NOW)
check("1 paging returns every candle exactly once", len(got) == len(long_series) and len({c["t"] for c in got}) == len(got), (len(got), len(long_series)))
check("1 paging is in time order", all(a["t"] < b["t"] for a, b in zip(got, got[1:])))
check("1 it used 4 or fewer requests", 3 <= len(CALLS) <= 4, len(CALLS))
check("1 requests carry from and count only on this form", all("from" in c and c["count"] == pt.HISTORY_PAGE for c in CALLS))
check("1 the last candle is the unfinished one", got[-1]["done"] is False and got[-1]["t"] == T("2026-12-14T21:00"))
pt.HISTORY_PAGE = 100
CALLS.clear(); small = pt.get_history("EUR_USD", "H1", T("2026-11-01T00:00"), NOW)
expect = [c for c in long_series if c["t"] >= T("2026-11-01T00:00")]
check("1 small pages still give everything", len(small) == len(expect) and len(CALLS) > 5, (len(small), len(expect), len(CALLS)))
pt.HISTORY_PAGE = 5000
check("1 a start in the weekend gives the next candle", pt.get_history("EUR_USD", "H1", T("2026-12-12T10:00"), NOW)[0]["t"] == T("2026-12-13T22:00"))

# 2. an old news trade is replayed on its own candles (the old 500-candle window would have missed the stop)
def path_old(t):
    if t >= T("2026-11-05T00:00"): return (1.0600, 1.0603, 1.0597, 1.0600)   # far below the stop later
    return (1.08, 1.0803, 1.0797, 1.08)
SERIES["H1"] = hourly(T("2026-10-20T00:00"), NOW, path_old)
SERIES["D"] = DAILY
h = pt.get_history("EUR_USD", "H1", T("2026-10-25T00:00"), NOW); dly = pt.get_history("EUR_USD", "D", T("2026-09-20T00:00"), NOW)
tr, mk = pt.simulate("EUR_USD", [{"t": T("2026-11-03T09:00"), "dir": 1, "price": 1.08, "scores": {}, "reason": "x"}], h, dly, NOW)
check("2 old trade entered 3 Nov, flat until the drop, leaves after 24h at 1.08", not tr[0]["open"] and tr[0]["exit_reason"] == "24h" and tr[0]["exit_t"] == T("2026-11-04T09:00") and abs(tr[0]["exit"] - 1.08) < 1e-9, tr[0].get("exit_t"))
tr, mk = pt.simulate("EUR_USD", [{"t": T("2026-11-04T23:30"), "dir": 1, "price": 1.08, "scores": {}, "reason": "x"}], h, dly, NOW)
check("2 trade entered just before the drop closes by stop at the candle open", tr[0]["exit_reason"] == "stop" and abs(tr[0]["exit"] - 1.06) < 1e-9 and tr[0]["exit_t"] == T("2026-11-05T00:00"), (tr[0].get("exit_reason"), tr[0].get("exit")))
check("2 that loss is 2.5 R (0.02 gap on 0.008 risk)", abs(tr[0]["r"] + 2.5) < 1e-6, tr[0]["r"])
recent = pt.get_candles("EUR_USD", "H1", 500)
check("2 the fixed-count fetch alone would have lacked those candles", recent[0]["t"] > T("2026-11-05T00:00"), recent[0]["t"])

# 3. no-stop trades, hold labels
check("3 hold labels", [pt.hold_label(dt.timedelta(hours=24)), pt.hold_label(dt.timedelta(hours=48)), pt.hold_label(dt.timedelta(days=7))] == ["24h", "2 days", "7 days"])
SERIES["H1"] = hourly(T("2026-11-20T00:00"), NOW)
base = SERIES["H1"]
tr, _ = pt.simulate("EUR_USD", [{"t": T("2026-12-07T10:00"), "dir": -1, "price": 1.08, "scores": {}, "reason": "x"}], base, DAILY, NOW, hold=pt.POSITIONING_HOLD, stop_mult=None)
check("3 no stop given", tr[0]["stop"] is None)
check("3 closes at first candle after 7 days", not tr[0]["open"] and tr[0]["exit_t"] == T("2026-12-14T10:00") and tr[0]["exit_reason"] == "7 days", (tr[0]["exit_t"], tr[0].get("exit_reason")))
def spike(t): return (1.20, 1.21, 1.0, 1.20) if T("2026-12-09T00:00") <= t < T("2026-12-09T05:00") else (1.08, 1.0803, 1.0797, 1.08)
tr, _ = pt.simulate("EUR_USD", [{"t": T("2026-12-07T10:00"), "dir": 1, "price": 1.08, "scores": {}, "reason": "x"}], hourly(T("2026-11-20T00:00"), NOW, spike), DAILY, NOW, hold=pt.POSITIONING_HOLD, stop_mult=None)
check("3 a spike cannot stop out a no-stop trade", tr[0]["exit_reason"] == "7 days")
tr, _ = pt.simulate("EUR_USD", [{"t": T("2026-12-07T10:00"), "dir": 1, "price": 1.08, "scores": {}, "reason": "x"}], base, DAILY, NOW, hold=pt.PRACTICE_HOLD)
check("3 practice hold exits after 48h", tr[0]["exit_reason"] == "2 days" and tr[0]["exit_t"] == T("2026-12-09T10:00"), tr[0].get("exit_t"))

# 4. positioning book
os.chdir(tempfile.mkdtemp())
cols = ["logged_at","report_date","status","error","EUR_net_pct","EUR_chg_pct","GBP_net_pct","GBP_chg_pct","JPY_net_pct","JPY_chg_pct","AUD_net_pct","AUD_chg_pct","EUR_USD_dir","GBP_USD_dir","USD_JPY_dir","AUD_USD_dir"]
def prow(logged, report, d, status="ok", chg=-2.0869):
    return dict(zip(cols, [logged, report, status, "", -8.9, chg, 2.2, -5.1, -0.14, 5.4, 1.69, -0.26, d[0], d[1], d[2], d[3]]))
def write_pos(rows):
    with open(pt.POSITIONING_LOG, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols); w.writeheader()
        for r in rows: w.writerow(r)
def path_drop(t):  # price falls by exactly 1 ATR (0.008) from Monday 7 Dec 00:00
    return (1.072, 1.0723, 1.0717, 1.072) if t >= T("2026-12-07T00:00") else (1.08, 1.0803, 1.0797, 1.08)
write_pos([
    prow("2026-12-04T22:10:04Z", "2026-12-01", (-1, 1, 1, 1)),          # Friday evening: market shut, entry at Sunday reopen
    prow("2026-12-09T22:10:04Z", "2026-12-08", (1, -1, 0, 1)),
    prow("2026-12-10T05:00:00Z", "2026-12-09", (1, 1, 1, 1), status="error"),
    prow("2026-12-14T21:25:00Z", "2026-12-15", (1, 1, 1, 1)),           # no finished candle yet
])
prows = pt.read_positioning(pt.POSITIONING_LOG)
check("4 error rows are not reports", len(prows) == 3)
cd = hourly(T("2026-11-20T00:00"), NOW, path_drop)
tr, mk = pt.positioning_book("EUR_USD", prows, cd, DAILY, NOW)
check("4 two trades for EUR/USD (the last report has no finished candle yet)", len(tr) == 2, len(tr))
a, b = tr
check("4 first entry is the open of the first finished candle after logging", a["entry_t"] == T("2026-12-06T22:00") and a["dir"] == -1, a["entry_t"])
check("4 entry price is that candle's open", abs(a["entry"] - 1.08) < 1e-9, a["entry"])
check("4 7 days later at the first candle", not a["open"] and a["exit_t"] == T("2026-12-13T22:00") and a["exit_reason"] == "7 days", (a.get("exit_t"), a.get("exit_reason")))
check("4 short with a 1 ATR fall is +1.0 R", abs(a["r"] - 1.0) < 1e-6 and abs(a["pips"] - 80) < 1e-6, (a.get("r"), a.get("pips")))
check("4 no stop", a["stop"] is None)
check("4 second trade is independent: up, opened 9 Dec 23:00, still open", b["dir"] == 1 and b["entry_t"] == T("2026-12-09T23:00") and b["open"] and b["hold"] == pt.POSITIONING_HOLD)
check("4 open trade has a live price and a result of 0 R (entered at the new level)", b["last"] == 1.072 and abs(b["r"]) < 1e-9 and abs(b["entry"] - 1.072) < 1e-9, (b.get("last"), b.get("r")))
check("4 reason names the report date and says the pair goes down", "2026-12-01" in a["reason"] and "EUR" in a["reason"] and "down" in a["reason"], a["reason"])
tr, _ = pt.positioning_book("GBP_USD", prows, cd, DAILY, NOW)
check("4 GBP/USD: report 1 up, report 2 down", [t["dir"] for t in tr] == [1, -1], [t["dir"] for t in tr])
tr, _ = pt.positioning_book("USD_JPY", prows, cd, DAILY, NOW)
check("4 USD/JPY skips the report whose direction is 0", len(tr) == 1 and tr[0]["dir"] == 1 and "JPY" in tr[0]["reason"], [t["dir"] for t in tr])
old_row = prow("2026-11-20T22:10:04Z", "2026-11-17", (1, 1, 1, 1))
tr, _ = pt.positioning_book("EUR_USD", [dict(old_row, _t=T("2026-11-20T22:10:04"))], hourly(T("2026-12-01T00:00"), NOW), DAILY, NOW)
check("4 more than 4 days from the first candle means no trade", tr == [])
js = pt.trade_json("EUR_USD", a)
check("4 json has null stop and hold_h 168", js["stop"] is None and js["hold_h"] == 168 and js["exit_reason"] == "7 days", js)
pp = pt.positioning_progress(pt.POSITIONING_LOG)
check("4 progress counts only: 3 reports, 1 error, latest 2026-12-15", pp["weeks"] == 3 and pp["errors"] == 1 and pp["last_report"] == "2026-12-15", pp)
check("4 progress has no results in it", set(pp) == {"weeks", "errors", "needed", "last_report"})

# 5. practice signals
def mk_series(closes, hi=None, lo=None, start="2026-12-02T00:00"):
    out, t = [], T(start)
    for i, c in enumerate(closes):
        out.append({"t": t, "o": c, "h": (hi[i] if hi else c), "l": (lo[i] if lo else c), "c": c, "done": True}); t += H
    return out
seq = [1.0] * 60 + [1.05] * 200 + [0.95] * 30 + [1.05] * 30
cs = mk_series(seq)
sg = pt.ema_signals(cs, start=T("2026-12-01T00:00"))
check("5 EMA: the first reading is not a cross, then one down and one up", [s["dir"] for s in sg] == [-1, 1], [s["dir"] for s in sg])
check("5 EMA down signal is the first low candle, at its close", sg[0]["t"] == cs[260]["t"] + H and sg[0]["price"] == 0.95, sg[0]["t"])
ea, eb, first_up = None, None, None
for i, c in enumerate(seq):
    ea = c if ea is None else 0.0952380952 * c + (1 - 0.0952380952) * ea
    eb = c if eb is None else (2 / 51) * c + (1 - 2 / 51) * eb
    if i >= 290 and ea > eb and first_up is None: first_up = i
check("5 EMA up signal is where the fast average first gets above the slow one (worked separately)", first_up is not None and sg[1]["t"] == cs[first_up]["t"] + H and sg[1]["price"] == 1.05 and first_up > 290, (first_up, sg[1]["t"]))
check("5 EMA signals before the start date are dropped", [s["dir"] for s in pt.ema_signals(cs, start=cs[280]["t"])] == [1])
check("5 the down cross is the first low candle (fast drops faster)", sg[0]["t"] == cs[260]["t"] + H)
check("5 EMA unfinished candles are ignored", len(pt.ema_signals(cs[:-1] + [dict(cs[-1], done=False)], start=T("2026-12-01"))) == 2)
brk_hi = [1.01] * 60; brk_lo = [0.99] * 60; brk_c = [1.0] * 60
more = [(1.02, 1.021, 1.0), (1.03, 1.031, 1.02), (1.0, 1.0, 1.0), (1.05, 1.051, 1.0), (0.90, 1.0, 0.89)]
for c, h_, l_ in more: brk_c.append(c); brk_hi.append(h_); brk_lo.append(l_)
cs = mk_series(brk_c, brk_hi, brk_lo)
sg = pt.breakout_signals(cs, start=T("2026-12-01"))
check("5 breakout: up, (still above: no repeat), back inside, up again, then down", [s["dir"] for s in sg] == [1, 1, -1], [s["dir"] for s in sg])
check("5 first breakout is the 61st candle at its close", sg[0]["t"] == cs[60]["t"] + H and sg[0]["price"] == 1.02)
check("5 second up signal is the 64th candle", sg[1]["t"] == cs[63]["t"] + H)
check("5 breakout needs the full 48-candle window", pt.breakout_signals(mk_series([1.0] * 40 + [1.5], [1.0] * 40 + [1.5], [1.0] * 40 + [1.5]), start=T("2026-12-01")) == [])
closes = [1.0000, 1.0002] * 15 + [1.01, 1.0001, 1.0001]
cs = mk_series(closes)
sg = pt.boll_signals(cs, start=T("2026-12-01"))
win = closes[30 - 19:31]
m_, sd_ = statistics.mean(win), statistics.pstdev(win)
check("5 Bollinger: spike is above the upper band (checked by hand)", closes[30] > m_ + 2 * sd_)
check("5 Bollinger: a close above the upper band is a short at the close", len(sg) >= 1 and sg[0]["dir"] == -1 and sg[0]["t"] == cs[30]["t"] + H and sg[0]["price"] == 1.01, sg[:1])
check("5 Bollinger: flat prices give no signal", pt.boll_signals(mk_series([1.0] * 80), start=T("2026-12-01")) == [])
check("5 Bollinger: a drop below the lower band is a long", [s["dir"] for s in pt.boll_signals(mk_series([1.0000, 1.0002] * 15 + [0.99]), start=T("2026-12-01"))] == [1])
src = open(SCRIPT).read()
check("5 the script never posts or sends orders", "requests.post" not in src and "requests.put" not in src and "/orders" not in src and "api-fxpractice.oanda.com" in src and "api-fxtrade" not in src)

# 6. end to end
d = tempfile.mkdtemp(); os.chdir(d)
def wave(t):
    h = (t - T("2026-10-01")).total_seconds() / 3600
    c = 1.08 + 0.012 * math.sin(2 * math.pi * h / 240)
    return (c, c + 0.0004, c - 0.0004, c)
SERIES["H1"] = hourly(T("2026-10-01T00:00"), NOW, wave)
SERIES["D"] = daily(NOW, n=90)
hdr = ["time_utc","version","status","USD","EUR","GBP","JPY","AUD","reason","n_new","n_fulltexts","n_skipped_old","n_skipped_undated","feeds","errors","EUR_USD","GBP_USD","USD_JPY","AUD_USD"]
with open(pt.SIGNAL_LOG, "w", newline="") as f:
    w = csv.writer(f); w.writerow(hdr)
    w.writerow(["2026-12-02T09:00+00:00",2,"ok",0,1,0,0,0,"ECB hawkish",3,1,0,0,"{}","",1.08,1.27,150,0.65])
    w.writerow(["2026-12-10T13:00+00:00",2,"ok",0,0,-1,0,0,"UK weak",0,0,0,0,"{}","",1.08,1.27,150,0.65])
write_pos([prow("2026-12-04T22:10:04Z", "2026-12-01", (-1, 1, 1, 1)), prow("2026-12-09T22:10:04Z", "2026-12-08", (1, -1, 1, 1))])
os.makedirs(".github/workflows"); open(pt.WORKFLOW, "w").write('on:\n  schedule:\n    - cron: "17 6,9,12,15,18 * * 1-5"\n    - cron: "40 6,9,12,15,18 * * 1-5"\n')
pt.utc_now = lambda: NOW
CALLS.clear(); pt.main()
data = json.load(open(pt.DATA_JSON)); html = open(pt.INDEX).read()
ids = [b["id"] for b in data["books"]]
check("6 seven books in order", ids == ["news", "positioning", "ema", "breakout", "boll", "trend", "carry"], ids)
check("6 kinds: two tests, five watch", [b["kind"] for b in data["books"]] == ["test", "test", "watch", "watch", "watch", "watch", "watch"])
check("6 news book is not duplicated into books (page reads pairs)", "pairs" not in data["books"][0])
check("6 other books carry all four pairs", all(set(b["pairs"]) == set(pt.PAIRS) for b in data["books"][1:]))
check("6 schedule still reads the first cron line only", data["schedule"]["minute"] == 17, data["schedule"])
check("6 history requests used 'from' (no count-only fetch)", all("from" in c for c in CALLS))
check("6 history starts before the first practice day", min(pt.parse_time(c["from"]) for c in CALLS if c["granularity"] == "H1") < pt.PRACTICE_START)
rowsq = list(csv.DictReader(open(pt.TRADES_CSV)))
by = {}
for r in rowsq: by[r["book"]] = by.get(r["book"], 0) + 1
check("6 csv has a book column for every book that traded (flat daily prices: no trend; no rates: no carry)", set(by) == {"news", "positioning", "ema", "breakout", "boll"}, by)
check("6 news trades in csv match the page", by["news"] == data["books"][0]["count"])
check("6 positioning: 2 reports x 4 pairs, one skipped is none -> 8 trades", by["positioning"] == 8, by)
check("6 every practice trade starts on or after 1 Dec", all(r["entry_time_utc"] >= "2026-12-01" for r in rowsq if r["book"] in ("ema", "breakout", "boll")))
check("6 no-stop rows have a blank stop in csv", all(r["stop_price"] == "" for r in rowsq if r["book"] == "positioning") and all(r["stop_price"] != "" for r in rowsq if r["book"] == "news"))
check("6 practice summary counts all trades", data["books"][2]["count"] == by["ema"], (data["books"][2]["count"], by["ema"]))
check("6 totals hidden on every book below the threshold", all("total_r" not in b for b in data["books"]) and "total_r" not in data["progress"])
check("6 positioning needs 104 closed trades before totals", data["books"][1]["needed_closed"] == 104)
check("6 positioning progress on the page", data["positioning"]["weeks"] == 2 and data["positioning"]["needed"] == 26)
check("6 news book: EUR up from the first check, GBP down from the second", [t["dir"] for t in data["pairs"]["EUR_USD"]["trades"]] == [1] and [t["dir"] for t in data["pairs"]["GBP_USD"]["trades"]] == [-1], (data["pairs"]["EUR_USD"]["trades"], data["pairs"]["GBP_USD"]["trades"]))
check("6 page says only the Friday report counts", "Only the Friday report counts" in html)
with open("superseded.csv", "w") as _f: _f.write("report_date,status\n2026-12-08,ok\n2026-12-14,superseded\n2026-12-16,superseded\n")
_sp = pt.positioning_progress("superseded.csv")
check("6 superseded rows count neither as reports nor as failures", (_sp["weeks"], _sp["errors"], _sp["last_report"]) == (1, 0, "2026-12-08"), _sp)
check("6 superseded rows open no paper trades", [r["report_date"] for r in pt.read_positioning("superseded.csv")] == [])
check("6 page has a switcher and no leftover placeholder", 'id="booksC"' in html and 'id="booksT"' in html and "/*__DATA__*/null" not in html)
check("6 no raw < in the embedded data", "</script>" not in html.split("var EMBEDDED =")[1].split("var PAIR_NAMES")[0])
# the 21-day trimming of practice books
older = [t for b in data["books"][2:] for p in b["pairs"].values() for t in p["trades"] if t["entry_t"] < pt.epoch(NOW - dt.timedelta(days=21)) and not t["open"]]
check("6 practice trades older than 21 days are not sent to the page", older == [])
check("6 positioning trades are all sent", sum(len(p["trades"]) for p in data["books"][1]["pairs"].values()) == 8)
# a data file written by the older version still works for the page logic (no books key) - checked in the browser test
print(f"\n{passed} passed, {failed} failed"); sys.exit(1 if failed else 0)
