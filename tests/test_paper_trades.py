"""Tests for paper_trades.py: rules checked against hand-worked answers, then an end-to-end run."""
import csv, datetime as dt, importlib.util, json, os, shutil, sys, tempfile, types

import os as _os; ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
SCRIPT = _os.path.join(ROOT, "paper_trades.py")
_os.chdir(__import__("tempfile").mkdtemp())  # import from an empty folder, as on a fresh checkout without icons
UTC = dt.timezone.utc
passed = failed = 0
def check(name, cond, extra=""):
    global passed, failed
    if cond: passed += 1; print("PASS", name)
    else: failed += 1; print("FAIL", name, extra)

spec = importlib.util.spec_from_file_location("pt", SCRIPT); pt = importlib.util.module_from_spec(spec); spec.loader.exec_module(pt)

def T(s): return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)
NOW = T("2026-12-14T21:30")   # Monday evening

def market_open(t):
    wd = t.weekday()   # Mon=0
    if wd == 5: return False
    if wd == 4 and t.hour >= 22: return False
    if wd == 6 and t.hour < 22: return False
    return True

def hourly(start, end, fn=None):
    out, t = [], start.replace(minute=0, second=0, microsecond=0)
    while t < end:
        if market_open(t):
            o, h, l, c = (fn(t) if fn else (1.08, 1.0803, 1.0797, 1.08))
            out.append({"t": t, "o": o, "h": h, "l": l, "c": c, "done": t + dt.timedelta(hours=1) <= end})
        t += dt.timedelta(hours=1)
    return out

def daily(end, n=40, rng=0.008):
    out, d = [], end.replace(hour=0, minute=0) - dt.timedelta(days=n)
    for i in range(n):
        out.append({"t": d + dt.timedelta(days=i), "o": 1.08, "h": 1.08 + rng / 2, "l": 1.08 - rng / 2, "c": 1.08, "done": True})
    return out

def sig(ts, direction, price=1.08): return {"t": T(ts), "dir": direction, "price": price, "scores": {"USD": 0, "EUR": 1, "GBP": 0, "JPY": 0, "AUD": 0}, "reason": "test"}

DAILY = daily(NOW)
START = T("2026-11-20T00:00")

# 1. long, nothing special, exits after 24h at that candle's open
def drift(t): return (1.0810, 1.0813, 1.0807, 1.0810) if t >= T("2026-12-10T12:00") else (1.08, 1.0803, 1.0797, 1.08)
tr, mk = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", 1)], hourly(START, NOW, drift), DAILY, NOW)
t = tr[0]
check("1 closes by 24h", not t["open"] and t["exit_reason"] == "24h", t.get("exit_reason"))
check("1 exit time is 24h after entry's hour boundary", t["exit_t"] == T("2026-12-10T11:00"), t["exit_t"])
check("1 exit price is that candle's open", abs(t["exit"] - 1.08) < 1e-9, t["exit"])
check("1 risk is 1 x ATR = 0.008", abs(t["risk"] - 0.008) < 1e-9, t["risk"])
check("1 stop below entry for long", abs(t["stop"] - 1.072) < 1e-9, t["stop"])

# 2. gain: price steps up before the 24h mark, exit at 24h open
def up(t): return (1.0880, 1.0883, 1.0877, 1.0880) if t >= T("2026-12-10T00:00") else (1.08, 1.0803, 1.0797, 1.08)
tr, _ = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", 1)], hourly(START, NOW, up), DAILY, NOW)
check("2 gain is +1.0R", abs(tr[0]["r"] - 1.0) < 1e-6, tr[0]["r"])
check("2 pips +80", abs(tr[0]["pips"] - 80) < 1e-6, tr[0]["pips"])

# 3. short, spike through stop
def spike(t):
    if t == T("2026-12-09T15:00"): return (1.0800, 1.0900, 1.0795, 1.0890)
    return (1.08, 1.0803, 1.0797, 1.08)
tr, _ = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", -1)], hourly(START, NOW, spike), DAILY, NOW)
check("3 short stopped out", tr[0]["exit_reason"] == "stop" and abs(tr[0]["exit"] - 1.088) < 1e-9, (tr[0]["exit_reason"], tr[0]["exit"]))
check("3 loss is -1.0R", abs(tr[0]["r"] + 1.0) < 1e-6, tr[0]["r"])
check("3 stop time is the candle", tr[0]["exit_t"] == T("2026-12-09T15:00"))

# 4. gap through stop exits at the open (worse than stop)
def gap(t):
    if t >= T("2026-12-09T15:00") and t < T("2026-12-09T20:00"): return (1.0920, 1.0925, 1.0915, 1.0920)
    return (1.08, 1.0803, 1.0797, 1.08)
tr, _ = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", -1)], hourly(START, NOW, gap), DAILY, NOW)
check("4 gap exit at open 1.092 = -1.5R", abs(tr[0]["exit"] - 1.092) < 1e-9 and abs(tr[0]["r"] + 1.5) < 1e-6, (tr[0]["exit"], tr[0]["r"]))

# 5. repeat same direction ignored
tr, mk = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", 1), sig("2026-12-09T15:14", 1)], hourly(START, NOW), DAILY, NOW)
check("5 one trade, one repeat marker", len(tr) == 1 and len(mk) == 1 and mk[0]["why"] == "repeat", (len(tr), mk))

# 6. opposite signal closes at that price and opens new
tr, mk = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", 1, 1.0800), sig("2026-12-09T15:14", -1, 1.0840)], hourly(START, NOW), DAILY, NOW)
check("6 two trades", len(tr) == 2, len(tr))
check("6 first closed by reversal at 1.084, +0.5R", tr[0]["exit_reason"] == "opposite signal" and abs(tr[0]["exit"] - 1.084) < 1e-9 and abs(tr[0]["r"] - 0.5) < 1e-6, (tr[0]["exit_reason"], tr[0].get("r")))
check("6 second is short and closed at 24h", tr[1]["dir"] == -1 and tr[1]["exit_reason"] == "24h")

# 7. Friday evening entry exits at Monday reopen... use a Friday signal with data to Monday
now2 = T("2026-12-14T09:30")
tr, _ = pt.simulate("EUR_USD", [sig("2026-12-11T20:10", 1)], hourly(START, now2), daily(now2), now2)
check("7 weekend: exit is first candle after Sunday reopen", tr[0]["exit_t"] == T("2026-12-13T22:00") and tr[0]["exit_reason"] == "24h", tr[0].get("exit_t"))

# 8. open trade shows unrealised result and latest price
now3 = T("2026-12-14T12:30")
def lastup(t): return (1.0840, 1.0843, 1.0837, 1.0840) if t >= T("2026-12-14T09:00") else (1.08, 1.0803, 1.0797, 1.08)
tr, _ = pt.simulate("EUR_USD", [sig("2026-12-14T08:10", 1)], hourly(START, now3, lastup), daily(now3), now3)
check("8 still open", tr[0]["open"])
check("8 unrealised +0.5R", abs(tr[0]["r"] - 0.5) < 1e-6, tr[0].get("r"))

# 9. not enough daily data -> no trade, marker says why
tr, mk = pt.simulate("EUR_USD", [sig("2026-12-09T10:14", 1)], hourly(START, NOW), daily(NOW, n=5), NOW)
check("9 no range data -> no trade", not tr and mk and mk[0]["why"] == "no range data")

# 10. signals_for: scores and direction rules
rows = [
 {"_t": T("2026-12-09T10:00"), "status": "ok", "USD": "1", "EUR": "1", "GBP": "0", "JPY": "0", "AUD": "0", "EUR_USD": "1.08", "GBP_USD": "1.27", "USD_JPY": "150", "AUD_USD": "0.65", "reason": "a"},
 {"_t": T("2026-12-09T11:00"), "status": "ok", "USD": "1", "EUR": "-1", "GBP": "0", "JPY": "-1", "AUD": "2", "EUR_USD": "1.08", "GBP_USD": "1.27", "USD_JPY": "150", "AUD_USD": "0.65", "reason": "b"},
 {"_t": T("2026-12-09T12:00"), "status": "error", "USD": "", "EUR": "", "GBP": "", "JPY": "", "AUD": "", "EUR_USD": "", "reason": ""},
 {"_t": T("2026-12-09T13:00"), "status": "ok", "USD": "0", "EUR": "0", "GBP": "0", "JPY": "0", "AUD": "0", "EUR_USD": "1.08", "reason": ""},
]
check("10 equal EUR=USD gives no EUR/USD signal on row 1", [s["reason"] for s in pt.signals_for("EUR_USD", rows)] == ["b"])
check("10 EUR/USD row 2 is down", pt.signals_for("EUR_USD", rows)[0]["dir"] == -1)
check("10 GBP/USD row1 is down (GBP 0 < USD 1)", [s["dir"] for s in pt.signals_for("GBP_USD", rows)] == [-1, -1])
check("10 USD/JPY row2 is up (USD 1 > JPY -1)", pt.signals_for("USD_JPY", rows)[1]["dir"] == 1 if len(pt.signals_for("USD_JPY", rows)) > 1 else False)
check("10 AUD/USD: row1 down (0 < 1), row2 up (2 > 1)", [x["dir"] for x in pt.signals_for("AUD_USD", rows)] == [-1, 1], pt.signals_for("AUD_USD", rows))
check("10 error and all-zero rows give no signals", len(pt.signals_for("EUR_USD", rows)) == 1)

# 11. end to end with mocked OANDA
d = tempfile.mkdtemp(); os.chdir(d)
hdr = ["time_utc","version","status","USD","EUR","GBP","JPY","AUD","reason","n_new","n_fulltexts","n_skipped_old","n_skipped_undated","feeds","errors","EUR_USD","GBP_USD","USD_JPY","AUD_USD"]
with open(pt.SIGNAL_LOG, "w", newline="") as f:
    w = csv.writer(f); w.writerow(hdr)
    w.writerow(["2026-12-10T09:00+00:00",2,"ok",0,1,0,0,0,"ECB hawkish",3,1,0,0,"{}","",1.08,1.27,150,0.65])
    w.writerow(["2026-12-10T13:00+00:00",2,"ok",0,0,0,0,0,"quiet",0,0,0,0,"{}","",1.08,1.27,150,0.65])
    w.writerow(["2026-12-11T09:00+00:00",2,"error","","","","","","",0,0,0,0,"{}","prices: boom","","","",""])
FAIL = [False]
def iso_o(t): return t.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
class Resp:
    def __init__(s, js): s._js = js
    def raise_for_status(s):
        if FAIL[0]: raise ConnectionError("oanda down")
    def json(s): return s._js
def fake_get(url, headers=None, params=None, timeout=None):
    if FAIL[0]: raise ConnectionError("oanda down")
    assert "fxpractice" in url and "/orders" not in url and "/trades" not in url
    gran = params["granularity"]
    cs = hourly(NOW - dt.timedelta(days=21), NOW) if gran == "H1" else daily(NOW)
    return Resp({"candles": [{"time": iso_o(c["t"]), "complete": c["done"], "mid": {k: str(c[k[0]]) for k in ("o","h","l","c")} if False else {"o": str(c["o"]), "h": str(c["h"]), "l": str(c["l"]), "c": str(c["c"])}} for c in cs]})
pt.requests.get = fake_get
os.environ["OANDA_TOKEN"] = "x"; os.environ["OANDA_ACCOUNT_ID"] = "y"
pt.utc_now = lambda: NOW
os.makedirs(".github/workflows"); open(pt.WORKFLOW, "w").write('on:\n  schedule:\n    - cron: "17 6,9,12,15,18 * * 1-5"\n')
with open(pt.HEADLINES_LOG, "w", newline="") as f:
    w = csv.writer(f); w.writerow(["run_time_utc","source","published_utc","title","link"])
    w.writerow(["2026-12-10T09:00+00:00","ECB","2026-12-10T08:30+00:00","ECB keeps rates <b>on hold</b>","https://www.ecb.europa.eu/x"])
    w.writerow(["2026-12-10T09:00+00:00","BBC Business","2026-12-10T08:50+00:00","Shops report busy week","javascript:alert(1)"])
pt.main()
check("11 wrote the main files", all(os.path.exists(x) for x in (pt.TRADES_CSV, pt.DATA_JSON, pt.DASHBOARD, pt.INDEX, "manifest.webmanifest", "sw.js", "icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png")))
data = json.load(open(pt.DATA_JSON))
html = open(pt.DASHBOARD).read()
check("11 progress counts", data["progress"]["runs"] == 3 and data["progress"]["ok"] == 2 and data["progress"]["errors"] == 1 and data["progress"]["signal_runs"] == 1, data["progress"])
check("11 totals hidden below 50 closed trades", "total_r" not in data["progress"])
check("11 EUR/USD got one paper trade (long)", len(data["pairs"]["EUR_USD"]["trades"]) == 1 and data["pairs"]["EUR_USD"]["trades"][0]["dir"] == 1)
check("11 candle rows are 6 numbers", len(data["pairs"]["EUR_USD"]["candles"][0]) == 6)
html = open(pt.DASHBOARD).read()
check("11 dashboard has data and no placeholder", "/*__DATA__*/null" not in html and '"generated"' in html and html.startswith("<!doctype html>"))
check("11 Test screen names every watch-only book", all(b in html for b in ("EMA cross, Breakout, Bollinger, Trend and Carry books are for watching",)))
check("11 dashboard page has no < inside the JSON", "</script>" not in html.split("var EMBEDDED =")[1].split("var PAIR_NAMES")[0])
rowsq = list(csv.DictReader(open(pt.TRADES_CSV)))
check("11 index.html and dashboard.html are the same page", open(pt.INDEX).read() == open(pt.DASHBOARD).read())
man = json.load(open("manifest.webmanifest"))
check("11 manifest is valid with standalone display and 3 icons", man["display"] == "standalone" and len(man["icons"]) == 3 and man["start_url"] == "./index.html")
check("11 every icon in the manifest exists and is a PNG", all(open(i["src"], "rb").read(8) == b"\x89PNG\r\n\x1a\n" for i in man["icons"]) and open("apple-touch-icon.png", "rb").read(4) == b"\x89PNG")
check("11 service worker written, asks network first", "fetch(e.request" in open("sw.js").read())
check("11 schedule read from the workflow file", data["schedule"] == {"minute": 17, "hours": [6, 9, 12, 15, 18], "days": [1, 2, 3, 4, 5]}, data["schedule"])
check("11 headlines kept, newest first, javascript: link dropped", len(data["headlines"]) == 2 and data["headlines"][0]["source"] == "BBC Business" and data["headlines"][0]["link"] == "" and data["headlines"][1]["link"].startswith("https://"), data["headlines"])
check("11 headline markup is escaped inside the page data", "<b>" in data["headlines"][1]["title"] and "rates \\u003cb>on hold" in html and "rates <b>on hold" not in html)
check("11 runs carry feed health", data["runs"][0]["feeds"] == {} and isinstance(data["runs"][0]["feeds"], dict))
check("11 csv has the trade", len(rowsq) == 1 and rowsq[0]["pair"] == "EUR_USD" and rowsq[0]["direction"] == "long", rowsq)
# 12. outage: exits 1 and leaves earlier files alone
before = open(pt.DASHBOARD).read(); FAIL[0] = True
try: pt.main(); code = 0
except SystemExit as e: code = e.code
check("12 OANDA outage exits with 1", code == 1)
check("12 old dashboard left untouched", open(pt.DASHBOARD).read() == before)
check("12 old index left untouched", open(pt.INDEX).read() == before)
# 13. no log yet
os.remove(pt.SIGNAL_LOG); FAIL[0] = False; pt.main()
check("13 schedule falls back to default without the workflow file", pt.read_schedule("nope.yml")["hours"] == [6, 9, 12, 15, 18])
check("13 works with no log file", json.load(open(pt.DATA_JSON))["progress"]["runs"] == 0)
# 14. Test screen: latest positioning report date in plain words (display only), run in node
import re as _re, subprocess as _sp
_src = open(os.path.join(ROOT, "paper_trades.py")).read()
_fn = _re.search(r"  var DAYS = .*?\n.*?  function reportDateText\(iso\) \{.*?\} // end reportDateText", _src, _re.S)
check("14 report date function is on the page and used for Latest report", _fn is not None and '["Latest report", reportDateText(pp.last_report)]' in _src)
if _fn and shutil.which("node"):
    _out = _sp.run(["node", "-e", _fn.group(0) + '\nconsole.log(JSON.stringify([reportDateText("2026-12-16"), reportDateText("2027-01-02"), reportDateText(""), reportDateText(undefined), reportDateText("odd")]));'], capture_output=True, text=True).stdout.strip()
    check("14 report date reads 16 Dec 2026; empty says none yet; odd text shown as is",
          _out == '["16 Dec 2026","2 Jan 2027","none yet","none yet","odd"]', _out)
# 15. Test screen: a note when no newer Friday positioning report has come (display only), run in node
_fn15 = _re.search(r"  function positioningLateNote\(iso, now\) \{.*?\} // end positioningLateNote", _src)
check("15 late positioning note function is on the page and shown under the count", _fn15 is not None and "positioningLateNote(pp.last_report, nowS())" in _src)
if _fn15 and shutil.which("node"):
    _js = _fn15.group(0) + '\nvar d=Date.UTC(2026,11,16)/1000, day=86400;console.log(JSON.stringify([positioningLateNote("2026-12-16", d+9*day), positioningLateNote("2026-12-16", d+10*day)!=="", positioningLateNote("2026-12-16", d+16*day)!=="", positioningLateNote("", d), positioningLateNote("odd", d)]));'
    _out15 = _sp.run(["node", "-e", _js], capture_output=True, text=True).stdout.strip()
    check("15 note stays hidden up to 9 days after the report date, shows from day 10, never for empty or odd dates",
          _out15 == '["",true,true,"",""]', _out15)
print(f"\n{passed} passed, {failed} failed"); sys.exit(1 if failed else 0)
