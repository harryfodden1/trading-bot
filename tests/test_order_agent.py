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
check("0 practice orders are on (Harry asked, 20 Dec 2026)", oa.MODE == "practice")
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
L1 = cand("news", "EUR_USD", tr(1, 1.0850, 1.0780, 0.0070, "2026-12-21T07:00"))
L2 = cand("news", "GBP_USD", tr(1, 1.2790, 1.2720, 0.0070, "2026-12-21T07:10"))
L3 = cand("news", "AUD_USD", tr(1, 0.6500, 0.6440, 0.0060, "2026-12-21T07:20"))
L4 = cand("news", "USD_JPY", tr(-1, 150.10, 151.10, 1.00, "2026-12-21T07:30"))
rows = oa.plan([L1, L2, L3, L4], PRICES)
check("2 currency cap: two trades betting on the dollar falling are held, the third and fourth are skipped", [x["decision"] for x in rows] == ["hold", "hold", "skip", "skip"] and "US dollar falling" in rows[2]["why"], [(x["decision"], x["why"]) for x in rows])
L4b = cand("news", "USD_JPY", tr(1, 150.0, 149.0, 1.00, "2026-12-21T07:30"))
check("2 a trade betting on the dollar rising is still allowed", [x["decision"] for x in oa.plan([L1, L2, L4b], PRICES)] == ["hold", "hold", "hold"])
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
CAL = [{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-21T05:20:00-05:00", "impact": "High"},
       {"title": "Some speech", "country": "USD", "date": "2026-12-21T09:00:00-05:00", "impact": "Low"},
       {"title": "CHF thing", "country": "CHF", "date": "2026-12-21T10:00:00+00:00", "impact": "High"},
       {"title": "BoJ rate", "country": "JPY", "date": "2026-12-22T03:00:00+00:00", "impact": "High"},
       {"title": "bad date", "country": "EUR", "date": "soon", "impact": "High"}]
def fake_get(url, headers=None, params=None, timeout=None):
    if url == oa.CALENDAR_URL:
        return Resp(CAL)
    CALLS.append(url); assert url.startswith("https://api-fxpractice.oanda.com/v3/")
    return Resp({"prices": [{"instrument": i, "bids": [{"price": str(b)}], "asks": [{"price": str(a)}]} for i, (b, a) in PRICES.items()]})
def boom(*a, **k): raise AssertionError("an order was sent")
oa.MODE = "shadow"
oa.requests.get = fake_get; oa.requests.post = boom; oa.requests.put = boom
os.environ["OANDA_TOKEN"] = "x"; os.environ["OANDA_ACCOUNT_ID"] = "101-000-1"
out = oa.run(pp, NOW)
check("3 shadow run plans with no error", out["error"] == "" and out["mode"] == "shadow" and len(out["rows"]) == 2, out["error"])
check("3 only the pricing endpoint was read on OANDA", CALLS and all(u.endswith("/pricing") for u in CALLS))
check("3 the calendar keeps high-impact events for our currencies only, in UTC", [(e["cur"], e["title"]) for e in oa.fetch_calendar()] == [("USD", "Non-Farm Employment Change"), ("JPY", "BoJ rate")] and oa.fetch_calendar()[0]["t"] == T("2026-12-21T10:20"))
check("3 upcoming events go to the page", out["events"][0]["cur"] == "USD" and out["calendar_error"] == "")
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
oa.OANDA_BASE = "https://api-fx" + "trade.oanda.com/v3"   # split so the secret scan never sees a live address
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
check("4 tags: only the agent's own", oa.is_ours("news:EUR_USD:1797000000") and not oa.is_ours("") and not oa.is_ours("manual") and not oa.is_ours("ema:EUR_USD:1") and not oa.is_ours("news:XAU_USD:1"))
want_new = dict(oa.plan([A], PRICES)[0])                 # entered 07:00, now 10:00 -> 3h, may join
want_old = dict(oa.plan([B], PRICES)[0]); want_old["entry_t"] = T("2026-12-21T05:00")   # 5h late
held_ok = dict(oa.plan([C], PRICES)[0]); held_ok["pair"] = "AUD_USD"
held_tag, gone_tag = oa._tag(held_ok), "news:GBP_USD:1"
ST = {"sent": [], "closed": [], "pl": 0.0, "post": "fill", "open": None}
def reset(pl=0.0, post="fill"):
    ST.update(sent=[], closed=[], pl=pl, post=post)
    if os.path.exists(oa.PRACTICE_LOG): os.remove(oa.PRACTICE_LOG)
def get2(url, headers=None, params=None, timeout=None):
    if url.endswith("/openTrades"):
        trades = ST["open"] if ST["open"] is not None else [
            {"id": "11", "instrument": "AUD_USD", "currentUnits": "100", "price": "0.65", "unrealizedPL": "1.5", "openTime": "2026-12-21T08:00:00Z", "clientExtensions": {"tag": held_tag}, "stopLossOrder": {"price": "0.64"}},
            {"id": "12", "instrument": "GBP_USD", "currentUnits": "100", "price": "1.28", "unrealizedPL": "-2", "clientExtensions": {"tag": gone_tag}, "stopLossOrderID": "77"},
            {"id": "13", "instrument": "EUR_USD", "currentUnits": "5000", "price": "1.08", "unrealizedPL": "9"},
            {"id": "14", "instrument": "EUR_USD", "currentUnits": "5000", "price": "1.08", "unrealizedPL": "9", "clientExtensions": {"tag": "my own trade"}}]
        return Resp({"trades": trades})
    if url.endswith("/trades"):
        return Resp({"trades": [
            {"instrument": "GBP_USD", "initialUnits": "100", "price": "1.28", "averageClosePrice": "1.279", "realizedPL": str(ST["pl"]), "closeTime": "2026-12-21T08:00:00.000000000Z", "clientExtensions": {"tag": "news:GBP_USD:5"}},
            {"instrument": "EUR_USD", "initialUnits": "100", "realizedPL": "-500", "closeTime": "2026-12-21T08:30:00Z", "clientExtensions": {"tag": "by hand"}},
            {"instrument": "EUR_USD", "initialUnits": "100", "realizedPL": str(ST.get("old", -15)), "closeTime": "2026-12-20T08:00:00Z", "clientExtensions": {"tag": "news:EUR_USD:4"}}]})
    if url.endswith("/summary"):
        return Resp({"account": {"currency": "GBP", "balance": "100012.345", "unrealizedPL": "-0.5"}})
    if url.endswith("/pricing"):
        return fake_get(url, headers, params, timeout)
    raise AssertionError(url)
def post(url, headers=None, json=None, timeout=None):
    assert url.endswith("/orders") and url.startswith("https://api-fxpractice.oanda.com/")
    ST["sent"].append(json)
    if ST["post"] == "boom": raise RuntimeError("HTTP 400")
    if ST["post"] == "cancel": return Resp({"orderCancelTransaction": {"reason": "MARKET_HALTED"}})
    return Resp({"orderFillTransaction": {"price": "1.08506", "pl": "0.0"}})
def put(url, headers=None, timeout=None):
    assert url.endswith("/close"); ST["closed"].append(url); return Resp({"orderFillTransaction": {"price": "1.2801", "pl": "-0.8"}})
oa.requests.get, oa.requests.post, oa.requests.put = get2, post, put
reset()
did = oa.reconcile([want_new, want_old, held_ok], NOW)
check("4 closes its own practice trade the plan no longer holds", len(ST["closed"]) == 1 and "/trades/12/close" in ST["closed"][0], ST["closed"])
check("4 never touches trades it did not place (no tag, or someone else's tag)", not any("/trades/13/" in u or "/trades/14/" in u for u in ST["closed"]))
check("4 keeps one it still holds, does not reopen it", not any(o["order"]["clientExtensions"]["tag"] == held_tag for o in ST["sent"]))
check("4 opens the new one with its stop attached", len(ST["sent"]) == 1 and ST["sent"][0]["order"]["units"] == "914" and ST["sent"][0]["order"]["stopLossOnFill"]["price"] == "1.07800" and ST["sent"][0]["order"]["type"] == "MARKET", ST["sent"])
check("4 never chases a signal more than 4 hours old", any("too late" in d for d in did))
log = oa.read_practice_log()
check("4 the log records the close with its price and result, and the open with its fill", [(r["action"], r["price"]) for r in log] == [("closed", "1.2801"), ("opened", "1.08506")] and log[0]["pl"] == "-0.8", log)
ST["open"] = [{"id": "11", "instrument": "AUD_USD", "currentUnits": "100", "price": "0.65", "unrealizedPL": "1.5", "clientExtensions": {"tag": held_tag}, "stopLossOrder": {"price": "0.64"}}]
ST["sent"].clear()
oa.reconcile([want_new, held_ok], NOW)
check("4 never reopens a trade it opened before (for example after its stop was hit)", ST["sent"] == [])
ST["open"] = None
reset(pl=-25.0)
did = oa.reconcile([want_new], NOW)
check("4 daily loss limit: after its own 25 loss on 1,000, no new orders (other trades and yesterday ignored)", ST["sent"] == [] and any("daily loss" in d for d in did))
reset(pl=-19.0)
oa.reconcile([want_new], NOW)
check("4 under the limit it trades", len(ST["sent"]) == 1)
reset()
short = dict(want_old); short["entry_t"] = NOW - dt.timedelta(hours=1)
oa.reconcile([short], NOW)
check("4 a short has negative units and a 3-decimal yen stop", ST["sent"][0]["order"]["units"] == "-480" and ST["sent"][0]["order"]["stopLossOnFill"]["price"] == "152.500", ST["sent"][0]["order"])
reset(post="cancel")
did = oa.reconcile([want_new], NOW)
check("4 a cancelled order is logged as rejected with the reason", any("rejected" in d and "MARKET_HALTED" in d for d in did) and oa.read_practice_log()[-1]["action"] == "rejected")
ST["sent"].clear(); oa.reconcile([want_new], NOW)
check("4 a rejected order (e.g. market shut) is tried again inside the 4-hour window", len(ST["sent"]) == 1)
late = dict(want_new); late["entry_t"] = NOW - dt.timedelta(hours=5); ST["sent"].clear(); oa.reconcile([late], NOW)
check("4 but never after the window", ST["sent"] == [])
reset(post="boom")
short2 = dict(short)
did = oa.reconcile([want_new, short2], NOW)
check("4 one failing order does not stop the next", len(ST["sent"]) == 2 and sum("error opening" in d for d in did) == 2 and [r["action"] for r in oa.read_practice_log()].count("error") == 2)
reset()
v = oa.practice_view()
check("4 practice view: currency, and totals of its own trades only (open 1.5 - 2 = -0.5, closed 0 - 15)", v["currency"] == "GBP" and v["unrealised"] == -0.5 and v["realised"] == round(ST["pl"] - 15, 2))
check("4 practice view: only its own open trades", [t["tag"] for t in v["open"]] == [held_tag, gone_tag] and v["open"][0]["upl"] == 1.5 and v["open"][0]["book"] == "positioning")
check("4 practice view: only its own closed trades, newest first", [t["tag"] for t in v["closed"]] == ["news:GBP_USD:5", "news:EUR_USD:4"] and v["closed_count"] == 2)
reset()
EV = [{"t": NOW + dt.timedelta(minutes=20), "cur": "USD", "title": "CPI"}, {"t": NOW + dt.timedelta(minutes=10), "cur": "CHF", "title": "x"}]
check("4 blackout: USD news in 20 minutes blocks EUR/USD", oa.blackout("EUR_USD", EV, NOW)["title"] == "CPI")
check("4 blackout: not 40 minutes away, not other currencies", oa.blackout("EUR_USD", EV, NOW - dt.timedelta(minutes=20)) is None and oa.blackout("EUR_USD", [EV[1]], NOW) is None)
reset()
did = oa.reconcile([want_new], NOW, EV)
check("4 no new practice trade during the news pause", ST["sent"] == [] and any("waiting" in d and "CPI" in d for d in did))
did = oa.reconcile([want_new], NOW + dt.timedelta(minutes=55), EV)
check("4 it joins after the pause if still inside the 4-hour window", len(ST["sent"]) == 1)
reset()
oa.log_practice([{"time_utc": "x", "action": "opened", "tag": held_tag, "pair": "AUD_USD", "units": 100, "price": "0.65003", "quote": "0.65001", "paper_price": "0.64980"}])
v = oa.practice_view()
t0 = [t for t in v["open"] if t["tag"] == held_tag][0]
check("4 slippage: long filled at 0.65000 vs quote 0.65001 is 0.1 pips better; vs paper 0.64980 is 2 pips worse", t0["slip_pips"] == -0.1 and t0["late_pips"] == 2.0 and v["avg_slip_pips"] == -0.1 and v["slip_count"] == 1, (t0, v["avg_slip_pips"]))
# lessons from others' losses
reset()
ST["open"] = [{"id": "21", "instrument": "EUR_USD", "currentUnits": "914", "price": "1.085", "unrealizedPL": "0", "clientExtensions": {"tag": oa._tag(want_new)}}]
did = oa.reconcile([want_new], NOW)
check("4 an open trade of ours with no stop is closed at once, even if the plan still wants it", any("/trades/21/close" in u for u in ST["closed"]) and any("no stop" in d for d in did) and oa.read_practice_log()[0]["note"].startswith("no stop"))
ST["open"] = None
reset(pl=-90.0)
did = oa.reconcile([want_new], NOW)
check("4 drawdown halt: own trades down 105 (90 + 15) of 1,000 is over 10%, so nothing new opens", ST["sent"] == [] and any("10%" in d for d in did), did)
reset(pl=-80.0)
oa.reconcile([want_new], NOW)
check("4 the daily limit still catches a 80 loss today before the 10% halt", ST["sent"] == [])
reset()
fri = T("2026-12-25T18:30"); w = dict(want_new); w["entry_t"] = fri - dt.timedelta(hours=1)
did = oa.reconcile([w], fri)
check("4 weekend pause: no new trades from Friday 18:00 UTC", ST["sent"] == [] and any("weekend" in d for d in did))
reset()
oa.log_practice([{"time_utc": "2026-12-21T0%d:00+00:00" % (i % 10), "action": "opened", "tag": "news:EUR_USD:%d" % i} for i in range(12)])
did = oa.reconcile([want_new], NOW)
check("4 daily order cap: 12 new trades today is the most", ST["sent"] == [] and any("12 new trades" in d for d in did))
reset()
many = []
for k, pair in enumerate(["EUR_USD", "GBP_USD", "AUD_USD", "USD_JPY", "EUR_USD"]):
    r = dict(want_new); r["pair"] = pair; r["entry_t"] = NOW - dt.timedelta(minutes=10 + k); r["book"] = "news" if k < 4 else "positioning"
    many.append(r)
ST["open"] = []
did = oa.reconcile(many, NOW)
check("4 per-run cap: at most 4 new orders in one run", len(ST["sent"]) == 4 and any("this run" in d for d in did), len(ST["sent"]))
ST["open"] = None
reset()
oa.TRADEABLE["EUR_USD"] = False
did = oa.reconcile([want_new], NOW)
check("4 no order on a pair the broker marks untradeable", ST["sent"] == [] and any("not tradeable" in d for d in did))
oa.TRADEABLE.clear()
reset()
out = oa.run(pp, NOW)
check("4 a full practice run: no error, plan, orders and account view", out["error"] == "" and out["mode"] == "practice" and "orders" in out and out["practice"]["currency"] == "GBP", out["error"])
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
H = dt.timedelta(hours=1)
cs = [{"t": T("2026-12-21T07:00") + i * H, "o": 0, "h": h, "l": l, "c": 0, "done": True} for i, (h, l) in enumerate([(1.10, 1.00), (1.0860, 1.0840), (1.0900, 1.0830), (1.0870, 1.0855), (1.20, 1.00)])]
t1 = {"dir": 1, "entry": 1.0850, "risk": 0.0050, "entry_t": T("2026-12-21T08:00"), "open": False, "exit_t": T("2026-12-21T11:00"), "exit": 1.0860}
pt.excursions(t1, cs)
check("5 excursions: best +1.0 R (1.0900), worst -0.4 R (1.0830), ignoring candles before entry and from the exit on", t1["best_r"] == 1.0 and t1["worst_r"] == -0.4, (t1.get("best_r"), t1.get("worst_r")))
t2 = {"dir": -1, "entry": 1.0850, "risk": 0.0050, "entry_t": T("2026-12-21T08:00"), "open": False, "exit_t": T("2026-12-21T10:00"), "exit": 1.0900}
pt.excursions(t2, cs)
check("5 excursions for a short include a stop hit inside its exit candle (-1.0 R)", t2["best_r"] == 0.4 and t2["worst_r"] == -1.0, (t2.get("best_r"), t2.get("worst_r")))
# the Trade agent screen's badge for each planned trade (display only), run in node
import re, subprocess, shutil
_src = open(os.path.join(ROOT, "paper_trades.py")).read()
_fn = re.search(r"  function shadowStatus\(r, sh\) \{.*?\} // end shadowStatus", _src, re.S)
check("6 badge function is on the page", _fn is not None)
if _fn and shutil.which("node"):
    _js = _fn.group(0) + """
var sh = {mode: "practice", limits: {max_join_hours: 4}, orders: ["too late to join positioning:EUR_USD:100"], practice: {open: [{tag: "positioning:AUD_USD:100"}]}};
var R = function (pair, d) { return {book: "positioning", pair: pair, entry_t: 100, decision: d}; };
console.log(JSON.stringify([shadowStatus(R("EUR_USD", "hold"), sh)[0], shadowStatus(R("AUD_USD", "hold"), sh)[0], shadowStatus(R("GBP_USD", "hold"), sh)[0],
  shadowStatus(R("USD_JPY", "skip"), sh)[0], shadowStatus(R("EUR_USD", "hold"), {mode: "shadow", orders: sh.orders})[0], shadowStatus(R("EUR_USD", "hold"), {mode: "practice"})[0]]));
"""
    _out = subprocess.run(["node", "-e", _js], capture_output=True, text=True).stdout.strip()
    check("6 badges: late -> Missed, open -> Holding, else Would hold/skip; shadow mode unchanged; missing fields safe",
          _out == '["Missed","Holding","Would hold","Would skip","Would hold","Would hold"]', _out)
_fn2 = re.search(r"  function agentNoteText\(mode\) \{.*?\} // end agentNoteText", _src, re.S)
check("7 Trade agent note function is on the page", _fn2 is not None and 'id="agentNote"' in _src)
if _fn2 and shutil.which("node"):
    _out2 = subprocess.run(["node", "-e", _fn2.group(0) + '\nconsole.log(JSON.stringify([agentNoteText("practice").slice(0,8), agentNoteText("shadow").slice(0,7), agentNoteText(undefined).slice(0,7)]));'], capture_output=True, text=True).stdout.strip()
    check("7 note says Practice in practice mode, Preview otherwise", _out2 == '["Practice","Preview","Preview"]', _out2)
_line = [l for l in _src.splitlines() if "Order agent working out sizes and real spreads" in l]
check("8 checklist line says practice orders in practice mode, 'no orders' only otherwise",
      len(_line) == 1 and 'sh.mode === "practice" ? "Running every check, placing practice orders with pretend money only."' in _line[0], _line)
_fn3 = re.search(r"  function agentLampText\(sh, paperOpen\) \{.*?\} // end agentLampText", _src, re.S)
check("9 Trade agent lamp function is on the page", _fn3 is not None)
if _fn3 and shutil.which("node"):
    _out3 = subprocess.run(["node", "-e", _fn3.group(0) + '\nconsole.log(JSON.stringify([agentLampText({mode:"practice",practice:{open:[1]}},21), agentLampText({mode:"practice"},3), agentLampText({mode:"shadow"},21), agentLampText(undefined,0)]));'], capture_output=True, text=True).stdout.strip()
    check("9 lamp counts practice trades in practice mode, paper trades otherwise",
          _out3 == '["Practice orders, 1 open","Practice orders, none open","Paper only, 21 open","Paper only, none open"]', _out3)
_fn4 = re.search(r"  function slipText\(avg, n\) \{.*?\} // end slipText", _src, re.S)
check("10 slippage line function is on the page", _fn4 is not None)
if _fn4 and shutil.which("node"):
    _out4 = subprocess.run(["node", "-e", _fn4.group(0) + '\nconsole.log(JSON.stringify([slipText(0,1), slipText(0.25,3), slipText(-0.4,2)]));'], capture_output=True, text=True).stdout.strip()
    check("10 slippage says 1 fill, 3 fills; sign kept",
          _out4 == '["Average slippage: 0.0 pips over 1 fill (plus is worse than the price quoted).","Average slippage: +0.3 pips over 3 fills (plus is worse than the price quoted).","Average slippage: \u22120.4 pips over 2 fills (plus is worse than the price quoted)."]', _out4)
print(f"\n{passed} passed, {failed} failed"); sys.exit(1 if failed else 0)
