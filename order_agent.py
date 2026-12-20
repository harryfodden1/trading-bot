"""Order agent: what the bot WOULD do with money, worked out every run.

MODE = "shadow"   It plans trade sizes, stops, spread costs and safety limits for a pretend
                  account. It sends NO orders anywhere.
MODE = "practice" (on since 20 Dec 2026, at Harry's request) It also places and closes orders on the
                  OANDA PRACTICE account (pretend money), so we see real fills, spreads and slippage.
                  It only ever touches trades it tagged itself.

There is deliberately no live mode in this file or this repository. The repository is public.
A real-money version will live in a separate PRIVATE repository, with its own keys kept there
(see LIVE_SETUP.md), and only after the written tests in EVALUATION_PLAN.md have passed.

It follows only the two test books (news and positioning). The practice books are never followed.
"""
import csv
import datetime as dt
import os
import statistics

import requests

OANDA_BASE = "https://api-fxpractice.oanda.com/v3"     # practice server only, never change here
MODE = "practice"                                        # "shadow" or "practice" (switched on 20 Dec 2026 at Harry's request)
KILL_SWITCH_FILE = "STOP_TRADING"                        # if this file exists in the repo, nothing is held

ACCOUNT_GBP = 1000.0          # the pretend account the plan is sized for
RISK_PER_TRADE = 0.005        # 0.5% of the account per trade (GBP 5 on GBP 1,000)
MAX_OPEN = 4                  # at most 4 positions at once
MAX_TOTAL_RISK = 0.02         # at most 2% of the account at risk across all positions
MAX_SPREAD_SHARE = 0.20       # skip if the spread is more than a fifth of the stop distance
LEVERAGE = 30                 # UK retail limit for major pairs, used for the margin check
MAX_MARGIN_SHARE = 0.5        # never tie up more than half the account in margin
SAFETY_STOP_ATR = 2.0         # positioning trades have no stop in the test; real money gets one at 2 x ATR
DAILY_LOSS_LIMIT = 0.02       # practice mode: no new trades once the day's realised loss reaches 2%
MAX_JOIN_DELAY = dt.timedelta(hours=4)   # practice mode: never chase a signal older than this
MAX_SAME_CURRENCY = 2         # at most 2 positions backing the same currency in the same direction
NEWS_BLACKOUT = dt.timedelta(minutes=30) # no new practice trades 30 minutes either side of high-impact news
CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"   # free weekly calendar (Forex Factory)
CALENDAR_CURRENCIES = ("USD", "EUR", "GBP", "JPY", "AUD")
# Lessons from others' losses (see SAFEGUARDS.md):
MAX_DRAWDOWN = 0.10           # stop opening trades for good once its own trades are down 10% of the account
MAX_ORDERS_PER_RUN = 4        # a runaway bot can't fire off hundreds of orders (Knight Capital, 2012)
MAX_ORDERS_PER_DAY = 12
WEEKEND_PAUSE_FROM_FRIDAY_UTC = 18   # no new trades into the weekend gap, when stops can't protect (Swiss franc, 2015)
TRADEABLE = {}                # {instrument: bool} from the last price check
FOLLOWED_BOOKS = ("news", "positioning")

PAIRS = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD"]
CURRENCY_NAMES = {"USD": "US dollar", "EUR": "euro", "GBP": "pound", "JPY": "yen", "AUD": "Australian dollar"}
PRICE_INSTRUMENTS = PAIRS + ["GBP_JPY"]                  # GBP_JPY only converts yen to pounds
PIP = {"EUR_USD": 0.0001, "GBP_USD": 0.0001, "USD_JPY": 0.01, "AUD_USD": 0.0001}
TYPICAL_SPREAD_PIPS = {"EUR_USD": 1.4, "GBP_USD": 2.0, "USD_JPY": 1.4, "AUD_USD": 1.4}  # used until measured
SPREAD_LOG = "spread_log.csv"
SPREAD_FIELDS = ["time_utc", "pair", "bid", "ask", "spread_pips"]
MIN_SPREAD_SAMPLES = 5
HTTP_TIMEOUT = 20


def _headers():
    token = os.environ.get("OANDA_TOKEN")
    if not token:
        raise RuntimeError("missing secret OANDA_TOKEN")
    return {"Authorization": f"Bearer {token}"}


def _account():
    acct = os.environ.get("OANDA_ACCOUNT_ID")
    if not acct:
        raise RuntimeError("missing secret OANDA_ACCOUNT_ID")
    return acct


def _check_server():
    # A second lock on top of the constant: this file may only ever talk to the practice server.
    if not OANDA_BASE.startswith("https://api-fxpractice.oanda.com/"):
        raise RuntimeError("order agent refuses to run against anything but the practice server")


# ---------- prices and costs ----------

def fetch_prices():
    """{instrument: (bid, ask)} from the practice account's pricing (a read-only request)."""
    _check_server()
    r = requests.get(f"{OANDA_BASE}/accounts/{_account()}/pricing", headers=_headers(),
                     params={"instruments": ",".join(PRICE_INSTRUMENTS)}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    out = {}
    for p in r.json()["prices"]:
        out[p["instrument"]] = (float(p["bids"][0]["price"]), float(p["asks"][0]["price"]))
        TRADEABLE[p["instrument"]] = bool(p.get("tradeable", True))
    missing = [i for i in PRICE_INSTRUMENTS if i not in out]
    if missing:
        raise RuntimeError("no price for " + ", ".join(missing))
    return out


def log_spreads(prices, now, path=SPREAD_LOG):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=SPREAD_FIELDS)
        if new:
            w.writeheader()
        for pair in PAIRS:
            bid, ask = prices[pair]
            w.writerow({"time_utc": now.isoformat(timespec="minutes"), "pair": pair, "bid": bid, "ask": ask,
                        "spread_pips": round((ask - bid) / PIP[pair], 2)})


def typical_spreads(path=SPREAD_LOG):
    """{pair: (spread in price units, measured?)}: the median of logged spreads, or the estimate."""
    seen = {p: [] for p in PAIRS}
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    if row["pair"] in seen:
                        seen[row["pair"]].append(float(row["spread_pips"]))
                except (KeyError, ValueError):
                    pass
    except FileNotFoundError:
        pass
    out = {}
    for p in PAIRS:
        if len(seen[p]) >= MIN_SPREAD_SAMPLES:
            out[p] = (statistics.median(seen[p]) * PIP[p], True)
        else:
            out[p] = (TYPICAL_SPREAD_PIPS[p] * PIP[p], False)
    return out


def quote_to_gbp(pair, prices):
    """How many pounds one unit of the pair's second currency is worth."""
    def mid(i):
        b, a = prices[i]
        return (b + a) / 2
    quote = pair.split("_")[1]
    if quote == "USD":
        return 1.0 / mid("GBP_USD")
    if quote == "JPY":
        return 1.0 / mid("GBP_JPY")
    raise ValueError(pair)


def base_to_gbp(pair, prices):
    b, a = prices[pair]
    return (b + a) / 2 * quote_to_gbp(pair, prices)


# ---------- the news calendar ----------

def fetch_calendar():
    """High-impact events this week for our currencies: [{"t": datetime UTC, "cur", "title"}]."""
    r = requests.get(CALENDAR_URL, timeout=HTTP_TIMEOUT, headers={"User-Agent": "paper-trading-bot"})
    r.raise_for_status()
    out = []
    for e in r.json():
        if str(e.get("impact", "")).lower() != "high" or e.get("country") not in CALENDAR_CURRENCIES:
            continue
        try:
            t = dt.datetime.fromisoformat(str(e["date"]).replace("Z", "+00:00")).astimezone(dt.timezone.utc)
        except (KeyError, ValueError):
            continue
        out.append({"t": t, "cur": e["country"], "title": str(e.get("title", ""))[:80]})
    out.sort(key=lambda x: x["t"])
    return out


def blackout(pair, events, now):
    """The first high-impact event for either currency of the pair within the blackout window, or None."""
    curs = pair.split("_")
    for e in events:
        if e["cur"] in curs and abs(e["t"] - now) <= NEWS_BLACKOUT:
            return e
    return None


# ---------- the plan ----------

def candidates(per_pair):
    """Open trades in the followed books, oldest first (an older position keeps its place)."""
    out = []
    for pair, p in per_pair.items():
        books = {"news": p["trades"]}
        books.update({k: v[0] for k, v in p.get("extra", {}).items()})
        for book in FOLLOWED_BOOKS:
            for t in books.get(book, []):
                if t["open"]:
                    out.append({"book": book, "pair": pair, "trade": t})
    out.sort(key=lambda c: (c["trade"]["entry_t"], FOLLOWED_BOOKS.index(c["book"])))
    return out


def plan(cands, prices, kill=False):
    """Decide which open paper trades a money account would hold, and at what size. No side effects."""
    rows, held_pairs, risk_used, margin_used = [], set(), 0.0, 0.0
    backing = {}   # {(currency, +1 rising / -1 falling): positions}
    risk_gbp = ACCOUNT_GBP * RISK_PER_TRADE
    for c in cands:
        pair, t = c["pair"], c["trade"]
        bid, ask = prices[pair]
        price = ask if t["dir"] == 1 else bid
        if t.get("stop") is not None:
            dist, stop_kind = abs(t["entry"] - t["stop"]), "stop"
        else:
            dist, stop_kind = SAFETY_STOP_ATR * t["risk"], "safety stop"
        stop = t["entry"] - t["dir"] * dist
        q = quote_to_gbp(pair, prices)
        units = int(risk_gbp / (dist * q)) if dist > 0 else 0
        spread = ask - bid
        row = {
            "book": c["book"], "pair": pair, "dir": t["dir"], "entry_t": t["entry_t"],
            "units": units, "stop": stop, "stop_kind": stop_kind, "stop_pips": round(dist / PIP[pair], 1),
            "risk_gbp": round(units * dist * q, 2), "price": price,
            "spread_pips": round(spread / PIP[pair], 2), "spread_r": round(spread / dist, 3) if dist else None,
            "margin_gbp": round(units * base_to_gbp(pair, prices) / LEVERAGE, 2),
            "decision": "hold", "why": "", "paper_entry": t["entry"],
        }
        base, quote = pair.split("_")
        bets = [(base, t["dir"]), (quote, -t["dir"])]
        crowded = [b for b in bets if backing.get(b, 0) >= MAX_SAME_CURRENCY]
        past_stop = (t["dir"] == 1 and price <= stop) or (t["dir"] == -1 and price >= stop)
        if kill:
            row["decision"], row["why"] = "off", "The off switch is on, so nothing is held."
        elif past_stop:
            row["decision"], row["why"] = "skip", "The price is already past the stop."
        elif pair in held_pairs:
            row["decision"], row["why"] = "skip", "Another book already holds this pair."
        elif units < 1:
            row["decision"], row["why"] = "skip", "The stop is too far away for this account size."
        elif spread > MAX_SPREAD_SHARE * dist:
            row["decision"], row["why"] = "skip", "The spread is too wide compared with the stop."
        elif len(held_pairs) >= MAX_OPEN:
            row["decision"], row["why"] = "skip", f"Already holding {MAX_OPEN} positions."
        elif risk_used + row["risk_gbp"] > ACCOUNT_GBP * MAX_TOTAL_RISK + 1e-9:
            row["decision"], row["why"] = "skip", "That would put more than 2% of the account at risk."
        elif margin_used + row["margin_gbp"] > ACCOUNT_GBP * MAX_MARGIN_SHARE:
            row["decision"], row["why"] = "skip", "Not enough margin left."
        elif crowded:
            cur, d = crowded[0]
            row["decision"], row["why"] = "skip", f"Already {MAX_SAME_CURRENCY} trades betting on the {CURRENCY_NAMES.get(cur, cur)} {'rising' if d > 0 else 'falling'}."
        if row["decision"] == "hold":
            held_pairs.add(pair)
            risk_used += row["risk_gbp"]
            margin_used += row["margin_gbp"]
            for b in bets:
                backing[b] = backing.get(b, 0) + 1
        rows.append(row)
    return rows


def limits():
    return {"account_gbp": ACCOUNT_GBP, "risk_per_trade": RISK_PER_TRADE, "max_open": MAX_OPEN,
            "max_total_risk": MAX_TOTAL_RISK, "max_spread_share": MAX_SPREAD_SHARE, "leverage": LEVERAGE,
            "safety_stop_atr": SAFETY_STOP_ATR, "daily_loss_limit": DAILY_LOSS_LIMIT,
            "max_join_hours": int(MAX_JOIN_DELAY.total_seconds() // 3600),
            "max_same_currency": MAX_SAME_CURRENCY, "max_drawdown": MAX_DRAWDOWN,
            "max_orders_per_run": MAX_ORDERS_PER_RUN, "max_orders_per_day": MAX_ORDERS_PER_DAY,
            "weekend_pause_from": WEEKEND_PAUSE_FROM_FRIDAY_UTC, "news_blackout_min": int(NEWS_BLACKOUT.total_seconds() // 60),
            "books": list(FOLLOWED_BOOKS)}


def run(per_pair, now):
    """Called by paper_trades.py every run. Never raises: a problem here must not stop the page."""
    out = {"mode": MODE, "limits": limits(), "rows": [], "error": "", "priced_at": None}
    try:
        prices = fetch_prices()
        log_spreads(prices, now)
        out["priced_at"] = int(now.timestamp())
        out["rows"] = plan(candidates(per_pair), prices, kill=os.path.exists(KILL_SWITCH_FILE))
        out["kill"] = os.path.exists(KILL_SWITCH_FILE)
        events, out["calendar_error"] = [], ""
        try:
            events = fetch_calendar()
        except Exception as ex:   # noqa: BLE001 - without the calendar it still trades, and says so
            out["calendar_error"] = str(ex)[:200]
        out["events"] = [{"t": int(e["t"].timestamp()), "cur": e["cur"], "title": e["title"]}
                         for e in events if now - NEWS_BLACKOUT <= e["t"] <= now + dt.timedelta(hours=36)][:12]
        if MODE == "practice":
            out["orders"] = reconcile(out["rows"], now, events)
            out["pauses"] = [d.split(": ", 1)[1] for d in out["orders"] if d.startswith("paused: ")]
            out["practice"] = practice_view()
    except Exception as ex:   # noqa: BLE001 - reported on the page instead
        out["error"] = str(ex)[:300]
        print("order agent:", out["error"])
    return out


# ---------- practice orders (used only when MODE == "practice") ----------
# Every order is tagged "book:pair:entry time", so the agent only ever touches its own trades.

PRACTICE_LOG = "practice_log.csv"
PRACTICE_FIELDS = ["time_utc", "action", "tag", "pair", "units", "price", "pl", "note", "quote", "paper_price"]


def _tag(row):
    return f"{row['book']}:{row['pair']}:{int(row['entry_t'].timestamp())}"


def is_ours(tag):
    parts = (tag or "").split(":")
    return len(parts) == 3 and parts[0] in FOLLOWED_BOOKS and parts[1] in PAIRS and parts[2].isdigit()


def _get(path, params=None):
    _check_server()
    r = requests.get(f"{OANDA_BASE}/accounts/{_account()}{path}", headers=_headers(), params=params, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def open_trades():
    return _get("/openTrades").get("trades", [])


def own_closed():
    """The agent's own closed practice trades (newest first, as OANDA returns them)."""
    trades = _get("/trades", {"state": "CLOSED", "count": 500}).get("trades", [])
    return [t for t in trades if is_ours(t.get("clientExtensions", {}).get("tag", ""))]


def realised_today(now):
    """Realised profit or loss of the agent's own practice trades closed today (UTC), in account currency."""
    day = now.strftime("%Y-%m-%d")
    return sum(float(t.get("realizedPL", 0)) for t in own_closed() if t.get("closeTime", "")[:10] == day)


def pauses(now, held, closed):
    """Reasons not to open any new trade this run. Empty means all clear."""
    out = []
    total = sum(float(t.get("realizedPL", 0)) for t in closed) + sum(float(t.get("unrealizedPL", 0)) for t in held.values())
    if total <= -MAX_DRAWDOWN * ACCOUNT_GBP:
        out.append(f"paused: its trades are down {abs(total):.2f}, over the {MAX_DRAWDOWN:.0%} limit. Only Harry can restart it")
    day = now.strftime("%Y-%m-%d")
    if sum(float(t.get("realizedPL", 0)) for t in closed if t.get("closeTime", "")[:10] == day) <= -DAILY_LOSS_LIMIT * ACCOUNT_GBP:
        out.append("paused: daily loss limit reached, no new trades today")
    wd = now.weekday()
    if (wd == 4 and now.hour >= WEEKEND_PAUSE_FROM_FRIDAY_UTC) or wd in (5, 6):
        out.append("paused: no new trades going into the weekend")
    opened_today = sum(1 for r in read_practice_log() if r["action"] == "opened" and r["time_utc"][:10] == day)
    if opened_today >= MAX_ORDERS_PER_DAY:
        out.append(f"paused: already {opened_today} new trades today, the most allowed")
    return out


def read_practice_log(path=PRACTICE_LOG):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def log_practice(rows, path=PRACTICE_LOG):
    if not rows:
        return
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=PRACTICE_FIELDS)
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in PRACTICE_FIELDS})


def _fill(js):
    """(filled?, price, realised pl, note) from an OANDA order or close response."""
    f = js.get("orderFillTransaction")
    if f:
        return True, f.get("price", ""), f.get("pl", ""), ""
    c = js.get("orderCancelTransaction") or js.get("orderRejectTransaction") or {}
    return False, "", "", c.get("reason", "") or c.get("rejectReason", "") or "not filled"


def reconcile(rows, now, events=()):
    """Make the practice account hold exactly the rows marked hold. Returns a list of what it did."""
    _check_server()
    if MODE != "practice":
        raise RuntimeError("reconcile only runs in practice mode")
    did, logrows, stamp = [], [], now.isoformat(timespec="minutes")
    held = {}
    for t in open_trades():
        tag = t.get("clientExtensions", {}).get("tag", "")
        if is_ours(tag):
            held[tag] = t          # trades placed by hand or by anything else are never touched
    want = {_tag(r): r for r in rows if r["decision"] == "hold"}
    # A trade that was opened once is never reopened. A rejected one (for example the market was shut)
    # may be tried again, but only inside the 4-hour join window.
    tried = {r["tag"] for r in read_practice_log() if r["action"] == "opened"}
    for tag, t in held.items():
        no_stop = not (t.get("stopLossOrder") or t.get("stopLossOrderID"))
        if tag in want and not no_stop:
            continue
        if no_stop:
            did.append(f"closing {tag}: it had no stop")
        try:
            r = requests.put(f"{OANDA_BASE}/accounts/{_account()}/trades/{t['id']}/close", headers=_headers(), timeout=HTTP_TIMEOUT)
            r.raise_for_status()
            ok, price, pl, note = _fill(r.json())
            logrows.append({"time_utc": stamp, "action": "closed" if ok else "close failed", "tag": tag,
                            "pair": t.get("instrument", ""), "units": t.get("currentUnits", ""), "price": price, "pl": pl,
                            "note": note or ("no stop found, closed for safety" if no_stop else "")})
            did.append(f"closed {tag}" if ok else f"could not close {tag}: {note}")
        except Exception as ex:   # noqa: BLE001
            logrows.append({"time_utc": stamp, "action": "error", "tag": tag, "note": str(ex)[:200]})
            did.append(f"error closing {tag}")
    stop_now = pauses(now, held, own_closed())
    if stop_now:
        did.extend(stop_now)
        log_practice(logrows)
        return did
    opened_now = 0
    for tag, row in want.items():
        if tag in held or tag in tried:
            continue                       # never reopen a trade that was opened before (e.g. its stop was hit)
        if opened_now >= MAX_ORDERS_PER_RUN:
            did.append(f"paused: {MAX_ORDERS_PER_RUN} new trades this run is the most allowed")
            break
        if not TRADEABLE.get(row["pair"], True):
            did.append(f"waiting: {row['pair']} is not tradeable right now, {tag}")
            continue
        if now - row["entry_t"] > MAX_JOIN_DELAY:
            did.append(f"too late to join {tag}")
            continue
        ev = blackout(row["pair"], events, now)
        if ev:
            did.append(f"waiting: {ev['cur']} news ({ev['title']}) at {ev['t']:%H:%M} UTC, {tag}")
            continue
        digits = 3 if row["pair"].endswith("JPY") else 5
        body = {"order": {
            "type": "MARKET", "instrument": row["pair"], "units": str(row["units"] * row["dir"]),
            "timeInForce": "FOK", "positionFill": "DEFAULT",
            "stopLossOnFill": {"price": f"{row['stop']:.{digits}f}"},
            "clientExtensions": {"tag": tag, "comment": "paper-bot practice order"},
            "tradeClientExtensions": {"tag": tag},
        }}
        try:
            r = requests.post(f"{OANDA_BASE}/accounts/{_account()}/orders", headers=_headers(), json=body, timeout=HTTP_TIMEOUT)
            r.raise_for_status()
            ok, price, _, note = _fill(r.json())
            logrows.append({"time_utc": stamp, "action": "opened" if ok else "rejected", "tag": tag, "pair": row["pair"],
                            "units": row["units"] * row["dir"], "price": price, "note": note,
                            "quote": row["price"], "paper_price": row["paper_entry"]})
            did.append(f"opened {tag}" if ok else f"rejected {tag}: {note}")
            opened_now += 1
        except Exception as ex:   # noqa: BLE001
            logrows.append({"time_utc": stamp, "action": "error", "tag": tag, "pair": row["pair"], "note": str(ex)[:200]})
            did.append(f"error opening {tag}")
    log_practice(logrows)
    return did


def practice_view():
    """What the page shows about the practice account: balance, the agent's open trades, recent actions."""
    a = _get("/summary")["account"]
    opens = []
    for t in open_trades():
        tag = t.get("clientExtensions", {}).get("tag", "")
        if is_ours(tag):
            opens.append({"tag": tag, "book": tag.split(":")[0], "pair": t.get("instrument", ""),
                          "units": int(float(t.get("currentUnits", 0))), "price": float(t.get("price", 0)),
                          "upl": round(float(t.get("unrealizedPL", 0)), 2), "opened": t.get("openTime", "")[:16]})
    closed = []
    for t in _get("/trades", {"state": "CLOSED", "count": 500}).get("trades", []):
        tag = t.get("clientExtensions", {}).get("tag", "")
        if is_ours(tag):
            closed.append({"tag": tag, "book": tag.split(":")[0], "pair": t.get("instrument", ""),
                           "units": int(float(t.get("initialUnits", 0))), "price": float(t.get("price", 0)),
                           "close": float(t.get("averageClosePrice", 0) or 0), "pl": round(float(t.get("realizedPL", 0)), 2),
                           "closed": t.get("closeTime", "")[:16]})
    closed.sort(key=lambda x: x["closed"], reverse=True)
    # Execution quality: how far each fill was from the price quoted when deciding (slippage) and from the
    # paper trade's entry (the cost of joining later). Positive pips are worse for us.
    opened = {r["tag"]: r for r in read_practice_log() if r["action"] == "opened"}
    slips = []
    for t in opens + closed:
        o, side = opened.get(t["tag"]), (1 if t["units"] > 0 else -1)
        t["slip_pips"] = t["late_pips"] = None
        try:
            pip = PIP[t["pair"]]
            t["slip_pips"] = round((t["price"] - float(o["quote"])) * side / pip, 1)
            t["late_pips"] = round((t["price"] - float(o["paper_price"])) * side / pip, 1)
            slips.append(t["slip_pips"])
        except (TypeError, KeyError, ValueError):
            pass
    recent = [r for r in read_practice_log() if r["action"] in ("opened", "closed", "rejected", "error", "close failed")][-12:]
    return {"currency": a.get("currency", ""), "balance": round(float(a.get("balance", 0)), 2),
            "unrealised": round(sum(t["upl"] for t in opens), 2), "realised": round(sum(t["pl"] for t in closed), 2),
            "open": opens, "closed": closed[:15],
            "closed_count": len(closed), "recent": list(reversed(recent)),
            "avg_slip_pips": round(sum(slips) / len(slips), 2) if slips else None, "slip_count": len(slips)}
