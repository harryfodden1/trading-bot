"""Tests for positioning.py: rules checked against hand-worked answers, then end to end with fakes."""
import csv, datetime as dt, importlib.util, json, os, sys, tempfile

import os as _os; ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
SCRIPT = _os.path.join(ROOT, "positioning.py")
spec = importlib.util.spec_from_file_location("pos", SCRIPT)
pos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pos)

passed = failed = 0
def check(name, cond, extra=""):
    global passed, failed
    if cond: passed += 1; print("PASS", name)
    else: failed += 1; print("FAIL", name, extra)

def row(date, code, name, oi, lg, sh, long_key="lev_money_positions_long_all", short_key="lev_money_positions_short_all", with_code=True):
    r = {"report_date_as_yyyy_mm_dd": date + "T00:00:00.000", "market_and_exchange_names": name,
         "open_interest_all": str(oi), long_key: str(lg), short_key: str(sh)}
    if with_code: r["cftc_contract_market_code"] = code
    return r

def week(date, eur, gbp, jpy, aud, **kw):
    """each arg is (long, short); open interest is 10000 for all."""
    return [row(date, "099741", "EURO FX - CHICAGO MERCANTILE EXCHANGE", 10000, *eur, **kw),
            row(date, "096742", "BRITISH POUND - CHICAGO MERCANTILE EXCHANGE", 10000, *gbp, **kw),
            row(date, "097741", "JAPANESE YEN - CHICAGO MERCANTILE EXCHANGE", 10000, *jpy, **kw),
            row(date, "232741", "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE", 10000, *aud, **kw),
            row(date, "399999", "EURO FX/BRITISH POUND XRATE - CHICAGO MERCANTILE EXCHANGE", 10000, 9000, 1, **kw)]

# newest first, like the API
RAW = week("2026-12-08", (1000, 500), (400, 900), (300, 1300), (700, 700)) + \
      week("2026-12-01", (800, 500), (400, 500), (200, 900), (800, 700)) + \
      week("2026-11-24", (800, 500), (400, 500), (200, 900), (800, 700))

# 1. net percent of open interest, hand worked: EUR (1000-500)/10000 = 5.0%
w = pos.positions_by_week(RAW)
check("EUR net is 5.0 percent", w["EUR"]["2026-12-08"] == 5.0, w["EUR"])
check("GBP net is -5.0 percent", w["GBP"]["2026-12-08"] == -5.0)
check("cross-rate market is ignored", all(len(w[c]) == 3 for c in w), {c: len(d) for c, d in w.items()})

# 2. signal: EUR 5.0 vs 3.0 = +2.0 up; GBP -5.0 vs -1.0 = -4.0 down; JPY -10.0 vs -7.0 = -3.0, USD/JPY flips to up; AUD 0 vs 1.0 = -1.0 down
s = pos.latest_signal(w)
check("report date is the newest shared", s["report_date"] == "2026-12-08")
check("EUR change +2.0", s["EUR_chg_pct"] == 2.0, s["EUR_chg_pct"])
check("EUR/USD up", s["EUR_USD_dir"] == 1)
check("GBP/USD down", s["GBP_USD_dir"] == -1)
check("USD/JPY up when JPY futures fall", s["USD_JPY_dir"] == 1, s["USD_JPY_dir"])
check("AUD/USD down", s["AUD_USD_dir"] == -1)

# 3. zero change is no signal
flat = week("2026-12-08", (800, 500), (400, 500), (200, 900), (800, 700)) + week("2026-12-01", (800, 500), (400, 500), (200, 900), (800, 700))
sf = pos.latest_signal(pos.positions_by_week(flat))
check("no change means direction 0", all(sf[f"{p}_dir"] == 0 for p in pos.PAIRS))

# 4. shared dates: one currency missing the newest week uses the older shared week
partial = [r for r in RAW if not (r["report_date_as_yyyy_mm_dd"].startswith("2026-12-08") and r["cftc_contract_market_code"] == "097741")]
check("uses newest week shared by all four", pos.latest_signal(pos.positions_by_week(partial))["report_date"] == "2026-12-01")
try:
    pos.latest_signal(pos.positions_by_week(RAW[:5])); check("one week only raises", False)
except RuntimeError as e:
    check("one week only raises", "two shared" in str(e))

# 4b. twice-weekly reports: only the Friday one (never Monday's positions) counts, against the Friday one before
twice = week("2026-12-21", (9000, 0), (9000, 0), (9000, 0), (9000, 0)) + week("2026-12-16", (900, 500), (400, 500), (300, 900), (900, 700)) + \
        week("2026-12-14", (100, 500), (900, 500), (900, 900), (100, 700)) + week("2026-12-08", (1000, 500), (400, 900), (200, 900), (800, 700))
st2 = pos.latest_signal(pos.positions_by_week(twice))
check("Monday's positions are ignored", st2["report_date"] == "2026-12-16", st2["report_date"])
check("change is Friday against Friday, not against Wednesday's report", (st2["EUR_chg_pct"], st2["GBP_chg_pct"], st2["JPY_chg_pct"], st2["AUD_chg_pct"]) == (-1.0, 4.0, 1.0, 1.0), st2)
check("one report per week, across a year end", pos.friday_reports(["2026-12-28", "2026-12-29", "2026-12-30", "2027-01-04", "2027-01-06"]) == ["2026-12-30", "2027-01-06"])
check("a missing week falls back to the last Friday report before it", pos.friday_reports(["2026-12-16", "2026-12-21", "2026-12-28", "2026-12-30"]) == ["2026-12-16", "2026-12-30"])

# 5. column surprises give a useful message
try:
    pos.positions_by_week([{"foo": 1, "bar": 2}]); check("missing columns raise", False)
except RuntimeError as e:
    check("missing columns raise and list what exists", "Columns seen: bar, foo" in str(e), str(e))
try:
    pos.positions_by_week([]); check("empty raises", False)
except RuntimeError:
    check("empty raises", True)

# 6. alternative column names and the name fallback (no code column)
alt = week("2026-12-08", (1000, 500), (400, 900), (300, 1300), (700, 700), long_key="lev_money_positions_long", short_key="lev_money_positions_short", with_code=False) + \
      week("2026-12-01", (800, 500), (400, 500), (200, 900), (800, 700), long_key="lev_money_positions_long", short_key="lev_money_positions_short", with_code=False)
wa = pos.positions_by_week(alt)
check("works with short column names and no code column", wa["EUR"]["2026-12-08"] == 5.0 and all(len(d) == 2 for d in wa.values()), {c: len(d) for c, d in wa.items()})

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    # 7. logging is once per report
    t0 = dt.datetime(2026, 12, 14, 6, 17, tzinfo=dt.timezone.utc)
    d, added = pos.log_new_report(RAW, t0)
    check("first call adds a row", added and d == "2026-12-08")
    d, added = pos.log_new_report(RAW, t0 + dt.timedelta(hours=3))
    check("second call adds nothing", not added)
    rows = pos.read_csv(pos.LOG)
    check("one row in the log with the right values", len(rows) == 1 and rows[0]["EUR_USD_dir"] == "1" and rows[0]["USD_JPY_dir"] == "1" and rows[0]["logged_at"] == "2026-12-14T06:17:00Z", rows)

    # 7b. superseded rows stay on file, are never scored, and let the report be logged again under the current rule
    LOG2 = "log2.csv"
    pos.append_csv(LOG2, pos.LOG_COLUMNS, {"logged_at": "2026-12-20T20:29:36Z", "report_date": "2026-12-16", "status": "superseded", "EUR_USD_dir": 1})
    check("superseded rows are not scored", pos.score_rows(t0 + dt.timedelta(days=60), lambda p, w: (w, 1.0), LOG2, "s2.csv") == 0)
    d, added = pos.log_new_report(twice, t0, LOG2)
    check("superseded report is logged once more", added and d == "2026-12-16" and not pos.log_new_report(twice, t0, LOG2)[1] and len(pos.read_csv(LOG2)) == 2)

    # 8. scoring: nothing before 7 days + 2 hours
    calls = []
    def price(pair, when):
        calls.append((pair, when))
        # entry 1.1000, exit (t0+7d) 1.1050, prior (t0-7d) 1.0900, for every pair; JPY scaled
        base = {"EUR_USD": 1.10, "GBP_USD": 1.30, "AUD_USD": 0.65, "USD_JPY": 150.0}[pair]
        if when < t0: return (when, base * 0.99)
        if when == t0: return (when, base)
        return (when, base * 1.004)
    check("too early scores nothing", pos.score_rows(t0 + dt.timedelta(days=6, hours=23), price) == 0 and not os.path.exists(pos.SCORED))
    n = pos.score_rows(t0 + dt.timedelta(days=8), price)
    sc = {r["pair"]: r for r in pos.read_csv(pos.SCORED)}
    check("scores the four pairs with a signal", n == 4 and len(sc) == 4, sc.keys())
    # all prices rose 0.4% over the week. EUR/USD dir +1 => hit. GBP/USD dir -1 => miss. USD/JPY dir +1 => hit. AUD/USD dir -1 => miss
    check("EUR/USD hit", sc["EUR_USD"]["hit"] == "1")
    check("GBP/USD miss", sc["GBP_USD"]["hit"] == "0")
    check("USD/JPY hit", sc["USD_JPY"]["hit"] == "1")
    check("AUD/USD miss", sc["AUD_USD"]["hit"] == "0")
    check("EUR/USD move in pips (0.4% of 1.10 = 44 pips)", abs(float(sc["EUR_USD"]["move_pips"]) - 44.0) < 0.01, sc["EUR_USD"]["move_pips"])
    check("USD/JPY move in pips (0.4% of 150 = 0.6 yen = 60 pips)", abs(float(sc["USD_JPY"]["move_pips"]) - 60.0) < 0.01, sc["USD_JPY"]["move_pips"])
    # baseline: prior price was 1% lower, so "last week's move continues" says up for every pair; price rose => baseline hit everywhere
    check("baseline says up and was right", all(r["baseline_dir"] == "1" and r["baseline_hit"] == "1" for r in sc.values()))
    check("running again repeats nothing", pos.score_rows(t0 + dt.timedelta(days=9), price) == 0 and len(pos.read_csv(pos.SCORED)) == 4)

    # 9. no data yet at the far end: row is tried again later, not recorded
    os.remove(pos.SCORED)
    def holey(pair, when): return None if when > t0 else price(pair, when)
    check("missing future price is retried later", pos.score_rows(t0 + dt.timedelta(days=8), holey) == 0 and not os.path.exists(pos.SCORED))

    # 10. direction 0 pairs are not scored
    os.remove(pos.LOG)
    pos.log_new_report(flat, t0)
    check("no-signal pairs are skipped", pos.score_rows(t0 + dt.timedelta(days=8), price) == 0)

    # 11. exact zero move is skipped (blank hit)
    os.remove(pos.LOG)
    pos.log_new_report(RAW, t0)
    zero = lambda pair, when: (when, 1.0)
    pos.score_rows(t0 + dt.timedelta(days=8), zero)
    z = pos.read_csv(pos.SCORED)
    check("zero move has blank hit and blank baseline hit", all(r["hit"] == "" and r["baseline_hit"] == "" for r in z) and len(z) == 4)

    # 12. the OANDA candle helper: first finished candle at or after, with a gap limit
    class R:
        def __init__(self, data): self.data = data
        def raise_for_status(self): pass
        def json(self): return self.data
    want = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)   # a Sunday: market closed
    os.environ["OANDA_TOKEN"] = "test"
    def fake_get(url, headers=None, params=None, timeout=None):
        assert "api-fxpractice.oanda.com" in url, "must use the practice server"
        assert params["from"] == "2026-12-20T12:00:00.000000000Z", params["from"]
        return R({"candles": [{"time": "2026-12-20T22:00:00.000000000Z", "complete": True, "mid": {"o": "1.2345"}}]})
    orig = pos.requests.get; pos.requests.get = fake_get
    got = pos.candle_at_or_after("EUR_USD", want)
    check("weekend target uses the reopen candle", got == (dt.datetime(2026, 12, 20, 22, 0, tzinfo=dt.timezone.utc), 1.2345), got)
    pos.requests.get = lambda *a, **k: R({"candles": [{"time": "2026-12-25T22:00:00.000000000Z", "complete": True, "mid": {"o": "1.2"}}]})
    check("a price more than 4 days late counts as no data", pos.candle_at_or_after("EUR_USD", want) is None)
    pos.requests.get = lambda *a, **k: R({"candles": [{"time": "2026-12-20T12:00:00.000000000Z", "complete": False, "mid": {"o": "1.2"}}]})
    check("an unfinished candle is not used", pos.candle_at_or_after("EUR_USD", want) is None)
    pos.requests.get = orig
    del os.environ["OANDA_TOKEN"]
    try:
        pos.candle_at_or_after("EUR_USD", want); check("missing token raises", False)
    except RuntimeError:
        check("missing token raises", True)

    # 13. main: success path with fakes, and failure path
    for f in (pos.LOG, pos.SCORED, pos.STATUS):
        if os.path.exists(f): os.remove(f)
    pos.fetch_cftc_rows = lambda today=None: RAW
    code = pos.main()   # scoring will skip (no OANDA_TOKEN) but must not break logging
    st = json.load(open(pos.STATUS))
    check("main logs a new report and has nothing to score yet", code == 0 and st["status"] == "ok" and st["logged_new"] and st["outcomes_added"] == 0 and st["scoring_error"] == "", st)
    # an old row plus a missing OANDA token must not stop logging or crash: it reports the scoring problem and carries on
    old = pos.read_csv(pos.LOG)[0]; old["logged_at"] = "2026-11-01T06:17:00Z"
    with open(pos.LOG, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=pos.LOG_COLUMNS); wr.writeheader(); wr.writerow(old)
    code = pos.main(); st = json.load(open(pos.STATUS))
    check("old row with no OANDA token: exits 0, reports the scoring problem", code == 0 and st["status"] == "ok" and "OANDA_TOKEN" in st["scoring_error"], st)
    old["logged_at"] = "2026-12-14T06:17:00Z"
    with open(pos.LOG, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=pos.LOG_COLUMNS); wr.writeheader(); wr.writerow(old)
    code = pos.main()
    st = json.load(open(pos.STATUS))
    check("second main run adds nothing", code == 0 and not st["logged_new"] and len(pos.read_csv(pos.LOG)) == 1)
    def boom(today=None): raise RuntimeError("network down")
    pos.fetch_cftc_rows = boom
    code = pos.main()
    st = json.load(open(pos.STATUS))
    rows = pos.read_csv(pos.LOG)
    check("failure exits 1, writes status and an error row", code == 1 and st["status"] == "error" and rows[-1]["status"] == "error" and len(rows) == 2, (code, st, len(rows)))
    pos.main()
    check("the same error is not logged again and again", len(pos.read_csv(pos.LOG)) == 2)
    # an error row never blocks the next real report
    pos.fetch_cftc_rows = lambda today=None: RAW
    pos.main()
    check("recovery after an error logs nothing twice", [r["status"] for r in pos.read_csv(pos.LOG)] == ["ok", "error"])

    # 14. the log never contains a hit-rate column
    header = open(pos.LOG).readline()
    check("log has no hit column (no peeking)", "hit" not in header)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
