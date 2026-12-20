"""Checks for the trend and carry watch books in paper_trades.py."""
import csv, datetime as dt, importlib.util, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(tempfile.mkdtemp())
spec = importlib.util.spec_from_file_location("pt", os.path.join(ROOT, "paper_trades.py")); pt = importlib.util.module_from_spec(spec); spec.loader.exec_module(pt)
UTC = dt.timezone.utc
passed = failed = 0
def check(name, cond, extra=""):
    global passed, failed
    if cond: passed += 1; print("PASS", name)
    else: failed += 1; print("FAIL", name, extra)
def T(s): return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)
D, H = dt.timedelta(days=1), dt.timedelta(hours=1)

# 1. trend signals
start = T("2026-09-01T22:00")
closes = [1.00 + 0.001 * i for i in range(90)] + [1.09 - 0.004 * i for i in range(40)]
daily = [{"t": start + i * D, "o": c, "h": c, "l": c, "c": c, "done": True} for i, c in enumerate(closes)]
sig = pt.trend_signals(daily, start=start + 70 * D)
check("1 enters the existing up-trend at the first close on or after the start", sig[0]["dir"] == 1 and sig[0]["t"] == start + 70 * D and sig[0]["price"] == closes[69], (sig[0]["t"], sig[0]["dir"]))
flip = next(i for i in range(60, len(closes)) if i >= 69 and closes[i] < closes[i - 60])
check("1 then turns round the first day the close is below the close 60 days earlier", len(sig) == 2 and sig[1]["dir"] == -1 and sig[1]["t"] == start + (flip + 1) * D, (len(sig), flip))
check("1 no signal before 60 days of history", pt.trend_signals(daily[:60], start=start) == [])
check("1 an unfinished daily candle is ignored", len(pt.trend_signals(daily[:-1] + [dict(daily[-1], c=5.0, done=False)], start=start + 70 * D)) == 2)

# 2. carry rates: fetch, log once a day, read
class Resp:
    def __init__(s, js): s._js = js
    def raise_for_status(s): pass
    def json(s): return s._js
def fake_get(url, headers=None, params=None, timeout=None):
    assert url.startswith("https://api-fxpractice.oanda.com/v3/accounts/101/instruments") and params == {"instruments": "EUR_USD,GBP_USD,USD_JPY,AUD_USD"}
    return Resp({"instruments": [
        {"name": "EUR_USD", "financing": {"longRate": "-0.0329", "shortRate": "0.0124"}},
        {"name": "GBP_USD", "financing": {"longRate": "-0.0100", "shortRate": "-0.0150"}},
        {"name": "USD_JPY", "financing": {"longRate": "0.0310", "shortRate": "-0.0520"}},
        {"name": "AUD_USD"}]})
pt.requests.get = fake_get
os.environ["OANDA_TOKEN"] = "x"; os.environ["OANDA_ACCOUNT_ID"] = "101"
rates = pt.get_financing()
check("2 rates read from the broker; a pair without rates is left out", rates == {"EUR_USD": (-0.0329, 0.0124), "GBP_USD": (-0.01, -0.015), "USD_JPY": (0.031, -0.052)}, rates)
now = T("2026-12-21T07:00")
check("2 first run of the day logs the rates", pt.log_carry(now, rates) is True)
check("2 a second run the same day does not", pt.log_carry(now + 3 * H, rates) is False)
pt.log_carry(now + D, rates)
crows = pt.read_carry()
check("2 two days logged, three pairs each", len(crows) == 6)

# 3. carry signals
candles = [{"t": T("2026-12-20T22:00") + i * H, "o": 1.10, "h": 1.101, "l": 1.099, "c": 1.10 + 0.0001 * i, "done": True} for i in range(60)]
cs = pt.carry_signals("EUR_USD", crows, candles)
check("3 EUR/USD: selling earns 1.24% a year, so it sells", [s["dir"] for s in cs] == [-1, -1] and cs[0]["rate"] == 0.0124 and "1.24%" in cs[0]["reason"])
check("3 entry at the last finished hourly close before the log time (06:00 candle, close 1.1008)", cs[0]["t"] == now and abs(cs[0]["price"] - (1.10 + 0.0001 * 8)) < 1e-12, cs[0]["price"])
check("3 GBP/USD: both sides cost interest, so it holds nothing", pt.carry_signals("GBP_USD", crows, candles) == [])
check("3 USD/JPY: buying earns 3.1%", [s["dir"] for s in pt.carry_signals("USD_JPY", crows, candles)] == [1, 1])

# 4. interest in R: 2% a year on 1.10 for 73 days = 0.0044, over a risk of 0.011 = 0.4 R
tr = {"entry": 1.10, "risk": 0.011, "entry_t": T("2026-01-01T00:00"), "open": False, "exit_t": T("2026-03-15T00:00")}
pt.carry_interest(tr, 0.02, T("2026-06-01T00:00"))
check("4 interest earned in R", tr["carry_r"] == 0.4, tr["carry_r"])
tr2 = dict(tr, open=True); pt.carry_interest(tr2, 0.02, T("2026-03-15T00:00"))
check("4 open trades count up to now", tr2["carry_r"] == 0.4)

# 5. the carry book end to end on one pair: daily repeats are not shown as markers
dl = [{"t": T("2026-10-01T22:00") + i * D, "o": 1.1, "h": 1.105, "l": 1.095, "c": 1.1, "done": True} for i in range(90)]
h1 = [{"t": T("2026-12-20T22:00") + i * H, "o": 1.1, "h": 1.1002, "l": 1.0998, "c": 1.1, "done": True} for i in range(40)]
books = pt.all_books("EUR_USD", [], [], h1, dl, T("2026-12-22T13:00"), crows)
ct, cm = books["carry"]
check("5 one carry trade opened (the second day's signal is the same side)", len(ct) == 1 and ct[0]["dir"] == -1 and ct[0]["open"])
check("5 its 3 x ATR stop: 3 x 0.010 = 0.030 above entry", abs(ct[0]["stop"] - (ct[0]["entry"] + 0.03)) < 1e-9, ct[0]["stop"])
check("5 the repeat is not drawn as a marker", cm == [])
check("5 interest so far is shown", ct[0].get("carry_r") is not None and ct[0]["carry_r"] > 0)
tt, _ = books["trend"]
check("5 flat prices give no trend trade", tt == [])
check("5 the json has carry_r", "carry_r" in pt.trade_json("EUR_USD", ct[0]))
print(f"\n{passed} passed, {failed} failed"); sys.exit(1 if failed else 0)
