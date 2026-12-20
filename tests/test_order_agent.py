"""Checks for order_agent.py (shadow mode sizing and limits, practice-order logic with mocks) and its use in paper_trades.py."""
import csv, datetime as dt, importlib.util, json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(tempfile.mkdtemp())
UTC = dt.timezone.utc
passed = failed = 0
def check(name, cond, extra=""):
    global passed, failed
    if cond: passed += 1; print("PASS", name)
    else: failed += 1; print("FAIL", name, extra)
def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, name + ".py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
oa = load("order_agent")
def T(s): return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)
NOW = T("2026-12-21T10:00")
PRICES = {"EUR_USD": (1.08490, 1.08504), "GBP_USD": (1.27990, 1.28010), "USD_JPY": (150.000, 150.014),
          "AUD_USD": (0.65000, 0.65014), "GBP_JPY": (192.000, 192.040)}
def tr(d, entry, stop, risk, t, open_=True):
    return {"dir": d, "entry": entry, "stop": stop, "risk": risk, "entry_t": T(t), "open": open_}
def cand(book, pair, t): return {"book": book, "pair": pair, "trade": t}

# 0. safety of the file itself
src = open(os.path.join(ROOT, "order_agent.py")).read()
check("0 practice server only, no live address anywhere", oa.OANDA_BASE == "https://api-fxpractice.oanda.com/v3" and "fxtrade" not in src)
check("0 shipped in shadow mode", oa.MODE == "shadow")
check("0 follows only the two test books", oa.FOLLOWED_BOOKS == ("news", "positioning"))
pt_src = open(os.path.join(ROOT, "paper_trades.py")).read()
check("0 paper_trades never posts", "requests.post" not in pt_src and "requests.put" not in pt_src)

# 1. sizing, worked by hand
A = cand("news", "EUR_USD", tr(1, 1.0850, 1.0780, 0.0070, "2026-12-21T07:00"))
rows = oa.plan([A], PRICES)
r = rows[0]
q = 1 / 1.28                                     # pounds per dollar at GBP/USD 1.28
check("1 units = 5 / (0.0070 x 0.78125) = 914", r["units"] == 914, r["units"])
check("1 risk is 914 x 0.0070 x 0.78125 = 5.00", r["risk_gbp"] == 5.0, r["risk_gbp"])
check("1 stop stays where the paper trade had it", abs(r["stop"] - 1.0780) < 1e-12 and r["stop_kind"] == "stop" and r["stop_pips"] == 70.0)
check("1 buys at the ask", r["price"] == 1.08504)
check("1 spread 1.4 pips costs 0.02 R", r["spread_pips"] == 1.4 and r["spread_r"] == 0.02, (r["spread_pips"], r["spread_r"]))
check("1 margin = 914 x 1.08497 x 0.78125 / 30 = 25.82", r["margin_gbp"] == round(914 * 1.08497 * q / 30, 2) == 25.82, r["margin_gbp"])
check("1 held", r["decision"] == "hold" and r["why"] == "")
B = cand("positioning", "USD_JPY", tr(-1, 150.50, None, 1.00, "2026-12-21T08:00"))
r = oa.plan([B], PRICES)[0]
check("1 positioning gets a safety stop 2 ATR away: 152.50", r["stop_kind"] == "safety stop" and abs(r["stop"] - 152.5) < 1e-9 and r["stop_pips"] == 200.0)
check("1 yen pair: units = 5 / (2.0 / 192.02) = 480", r["units"] == 480, r["units"])
check("1 sells at the bid", r["price"] == 150.000)

# 2. limits
C = cand("positioning", "EUR_USD", tr(1, 1.0850, None, 0.0080, "2026-12-21T08:30"))
D = cand("news", "AUD_USD", tr(1, 0.6502, 0.6497, 0.0005, "2026-12-21T09:00"))
E = cand("news", "GBP_USD", tr(1, 1.2900, 1.2850, 0.0050, "2026-12-21T09:30"))
rows = oa.plan(oa.candidates({}) + [A, B, C, D, E], PRICES)
dec = [(x["pair"], x["book"], x["decision"]) for x in rows]
check("2 order kept, oldest first", [x[0] for x in dec] == ["EUR_USD", "USD_JPY", "EUR_USD", "AUD_USD", "GBP_USD"])
check("2 second EUR/USD skipped: pair already held", rows[2]["decision"] == "skip" and "already holds" in rows[2]["why"])
check("2 AUD/USD skipped: 1.4 pip spread is more than a fifth of a 5 pip stop", rows[3]["decision"] == "skip" and "spread" in rows[3]["why"])
check("2 GBP/USD skipped: the ask 1.2801 is already below the stop 1.2850", rows[4]["decision"] == "skip" and "past the stop" in rows[4]["why"])
check("2 kill switch turns everything off", all(x["decision"] == "off" for x in oa.plan([A, B], PRICES, kill=True)))
oa.MAX_OPEN = 1
check("2 max open positions", [x["decision"] for x in oa.plan([A, B], PRICES)] == ["hold", "skip"]); oa.MAX_OPEN = 4
oa.MAX_TOTAL_RISK = 0.007
check("2 total risk cap (5 + 5 > 7)", [x["decision"] for x in oa.plan([A, B], PRICES)] == ["hold", "skip"]); oa.MAX_TOTAL_RISK = 0.02
oa.MAX_MARGIN_SHARE = 0.03
check("2 margin cap (25.82 + 20.06 > 30)", [x["decision"] for x in oa.plan([A, B], PRICES)] == ["hold", "skip"]); oa.MAX_MARGIN_SHARE = 0.5
oa.ACCOUNT_GBP = 1.0
check("2 too small for the account gives a skip, not a 0-unit order", oa.plan([A], PRICES)[0]["decision"] == "skip"); oa.ACCOUNT_GBP = 1000.0
pp = {"EUR_USD": {"trades": [A["trade"], tr(1, 1.08, 1.07, 0.01, "2026-12-01T00:00", open_=False)],
                  "extra": {"positioning": ([C["trade"]], []), "ema": ([tr(1, 1, 0.9, 0.1, "2026-12-21T01:00")], [])}}}
cs = oa.candidates(pp)
check("2 candidates: open trades of news and positioning only (never practice books)", [(c["book"], c["pair"]) for c in cs] == [("news", "EUR_USD"), ("positioning", "EUR_USD")])

# 3. run(): prices, spread log, never an order in shadow mode
class Resp:
    def __init__(s, js): s._js = js
    def raise_for_status(s): pass
    def json(s): return s._js
CALLS = []
def fake_get(url, headers=None, params=None, timeout=None):
    CALLS.append(url); assert url.startswith("https://api-fxpractice.oanda.com/v3/")
    return Resp({"prices": [{"instrument": i, "bids": [{"price": str(b)}], "asks": [{"price": str(a)}]} for i, (b, a) in PRICES.items()]})
def boom(*a, **k): raise AssertionError("an order was sent")
oa.requests.get = fake_get; oa.requests.post = boom; oa.requests.put = boom
os.environ["OANDA_TOKEN"] = "x"; os.environ["OANDA_ACCOUNT_ID"] = "101-000-1"
out = oa.run(pp, NOW)
check("3 shadow run plans with no error", out["error"] == "" and out["mode"] == "shadow" and len(out["rows"]) == 2, out["error"])
check("3 only the pricing endpoint was read", CALLS and all(u.endswith("/pricing") for u in CALLS))
logged = list(csv.DictReader(open(oa.SPREAD_LOG)))
check("3 spreads logged for the four pairs", [x["pair"] for x in logged] == oa.PAIRS and logged[0]["spread_pips"] == "1.4")
sp = oa.typical_spreads()
check("3 estimates are used until 5 samples exist", sp["GBP_USD"] == (2.0 * 0.0001, False))
for _ in range(4): oa.run(pp, NOW)
sp = oa.typical_spreads()
check("3 then the measured median is used", abs(sp["EUR_USD"][0] - 0.00014) < 1e-12 and sp["EUR_USD"][1] is True and abs(sp["USD_JPY"][0] - 0.014) < 1e-9)
open(oa.KILL_SWITCH_FILE, "w").close()
out = oa.run(pp, NOW)
check("3 a STOP_TRADING file turns it off", out.get("kill") is True and all(x["decision"] == "off" for x in out["rows"])); os.remove(oa.KILL_SWITCH_FILE)
def down(*a, **k): raise RuntimeError("network down")
oa.requests.get = down
out = oa.run(pp, NOW)
check("3 a failure is reported, never raised", out["rows"] == [] and "network down" in out["error"])
oa.requests.get = fake_get
oa.OANDA_BASE = "https://api-fxtrade.oanda.com/v3"
out = oa.run(pp, NOW)
check("3 refuses any server but practice", "practice server" in out["error"] and out["rows"] == []); oa.OANDA_BASE = "https://api-fxpractice.oanda.com/v3"
del os.environ["OANDA_ACCOUNT_ID"]
check("3 missing account id is a clear error", "OANDA_ACCOUNT_ID" in oa.run(pp, NOW)["error"]); os.environ["OANDA_ACCOUNT_ID"] = "101-000-1"

# 4. practice orders (only with MODE practice), mocked
try:
    oa.reconcile([], NOW); check("4 reconcile refuses in shadow mode", False)
except RuntimeError:
    check("4 reconcile refuses in shadow mode", True)
oa.MODE = "practice"
want_new = dict(oa.plan([A], PRICES)[0])                 # entered 07:00, now 10:00 -> 3h, may join
want_old = dict(oa.plan([B], PRICES)[0]); want_old["entry_t"] = T("2026-12-21T05:00")   # 5h late
held_ok = dict(oa.plan([C], PRICES)[0]); held_ok["pair"] = "AUD_USD"
held_tag, gone_tag = oa._tag(held_ok), "news:GBP_USD:1"
SENT, CLOSED, PL = [], [], {"v": 0.0}
def get2(url, headers=None, params=None, timeout=None):
    if url.endswith("/openTrades"):
        return Resp({"trades": [{"id": "11", "clientExtensions": {"tag": held_tag}}, {"id": "12", "clientExtensions": {"tag": gone_tag}}]})
    if url.endswith("/trades"):
        assert params == {"state": "CLOSED", "count": 500}
        return Resp({"trades": [{"realizedPL": str(PL["v"]), "closeTime": "2026-12-21T08:00:00.000000000Z"}, {"realizedPL": "-500", "closeTime": "2026-12-20T08:00:00Z"}]})
    raise AssertionError(url)
def post(url, headers=None, json=None, timeout=None):
    assert url.endswith("/orders") and url.startswith("https://api-fxpractice.oanda.com/"); SENT.append(json); return Resp({})
def put(url, headers=None, timeout=None):
    assert url.endswith("/close"); CLOSED.append(url); return Resp({})
oa.requests.get, oa.requests.post, oa.requests.put = get2, post, put
did = oa.reconcile([want_new, want_old, held_ok], NOW)
check("4 closes a practice trade the plan no longer holds", len(CLOSED) == 1 and "/trades/12/close" in CLOSED[0], CLOSED)
check("4 keeps one it still holds, does not reopen it", not any(o["order"]["clientExtensions"]["tag"] == held_tag for o in SENT))
check("4 opens the new one with its stop attached", len(SENT) == 1 and SENT[0]["order"]["units"] == "914" and SENT[0]["order"]["stopLossOnFill"]["price"] == "1.07800" and SENT[0]["order"]["type"] == "MARKET", SENT)
check("4 never chases a signal more than 4 hours old", any("too late" in d for d in did))
SENT.clear(); CLOSED.clear(); PL["v"] = -25.0
did = oa.reconcile([want_new], NOW)
check("4 daily loss limit: after a 25 loss on 1,000, no new orders (yesterday's loss ignored)", SENT == [] and any("daily loss" in d for d in did))
PL["v"] = -19.0; SENT.clear()
oa.reconcile([want_new], NOW)
check("4 under the limit it trades", len(SENT) == 1)
short = dict(want_old); short["entry_t"] = NOW - dt.timedelta(hours=1); SENT.clear()
oa.reconcile([short], NOW)
check("4 a short has negative units and a 3-decimal yen stop", SENT[0]["order"]["units"] == "-480" and SENT[0]["order"]["stopLossOnFill"]["price"] == "152.500", SENT[0]["order"])
oa.MODE = "shadow"

# 5. paper_trades uses it: costs on trades and the plan on the page
pt = load("paper_trades")
pt.SPREADS.update({"EUR_USD": 0.00014})
j = pt.trade_json("EUR_USD", {"dir": 1, "entry": 1.085, "stop": 1.078, "risk": 0.007, "entry_t": NOW, "open": True, "scores": {}, "reason": "", "last": 1.086, "r": 0.14, "pips": 10})
check("5 a trade shows its spread cost in R (1.4 pips on 70 = 0.02)", j["cost_r"] == 0.02, j["cost_r"])
check("5 no cost shown when the spread is unknown", pt.trade_json("AUD_USD", {"dir": 1, "entry": 1, "stop": 0.9, "risk": 0.1, "entry_t": NOW, "open": True, "scores": {}, "reason": ""})["cost_r"] is None)
sh = pt.shadow_json({"mode": "shadow", "limits": oa.limits(), "rows": oa.plan([A], PRICES), "error": "", "priced_at": 1})
check("5 plan on the page has epoch times and rounded prices", sh["rows"][0]["entry_t"] == int(T("2026-12-21T07:00").timestamp()) and sh["rows"][0]["stop"] == 1.078)
json.dumps(sh)
check("5 plan is valid json", True)
check("5 missing plan is shown as not running", pt.shadow_json(None)["mode"] == "off")
print(f"\n{passed} passed, {failed} failed"); sys.exit(1 if failed else 0)
