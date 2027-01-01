"""
Paper trades and chart page (runs on GitHub Actions after the news logger).

THIS SCRIPT PLACES NO ORDERS. It never sends anything to OANDA except requests for
price history. Every "trade" it shows is hypothetical: it is worked out afterwards from
the news signal log and the real price history on the OANDA practice server.

What it does each run:
  1. Reads news_signal_log_v2.csv (written by news_signal.py).
  2. Downloads hourly and daily price history for the four pairs (practice server).
  3. Replays the paper-trading rules over the signal log (rules below).
  4. Writes paper_trades.csv and chart_data.json, plus the app itself: index.html (also
     saved as dashboard.html), manifest.webmanifest, sw.js and the home-screen icons.

Paper-trading rules (fixed in advance, shown on the page):
  * A signal run is a log row with status ok and at least one currency score not 0.
  * Direction for each pair follows EVALUATION_PLAN.md: sign(score of first currency
    minus score of second). Equal scores means no trade.
  * Entry: the price logged in that row. One paper trade per pair at a time.
  * Stop: 1 x the 14-day average daily range (ATR) away from the entry.
  * Exit: stop hit, OR 24 hours after entry (the first price after that time, so a
    weekend exit is at the reopen), OR an opposite signal arrives (exit at that price).
  * A repeat signal in the same direction while a trade is open changes nothing.
  * Size is not modelled. Results are in R (1 R = the distance from entry to stop).
  * Spread, slippage and financing are NOT included, so real results would be worse.

The pass or fail of the news signal is still judged only by EVALUATION_PLAN.md.

Other paper books (all hypothetical, none places an order):
  * positioning  - one trade per pair from each weekly report in positioning_log.csv, entered at the
                   open of the first finished hourly candle at or after the time it was logged and
                   closed 7 days later. No stop. This matches how EVALUATION_PLAN.md Part B scores it.
  * ema, breakout, boll - "practice" books: three textbook rules replayed on past prices from
                   1 December 2026 (stop 1 x ATR, leave after 48 hours or on the opposite signal).
                   Earlier backtests found no edge in them. They are for watching, not for judging.

Secrets (GitHub repository secrets): OANDA_TOKEN, OANDA_ACCOUNT_ID (practice account).
"""
import base64
import csv
import datetime as dt
import json
import os
import re
import sys

import requests

OANDA_BASE = "https://api-fxpractice.oanda.com/v3"  # practice server only
SIGNAL_LOG = "news_signal_log_v2.csv"
TRADES_CSV = "paper_trades.csv"
DATA_JSON = "chart_data.json"
DASHBOARD = "dashboard.html"      # same page as index.html, kept so the first link keeps working
INDEX = "index.html"
HEADLINES_LOG = "scored_headlines.csv"
WORKFLOW = ".github/workflows/news_signal.yml"
HEADLINES_SHOWN = 30

PAIRS = {  # pair: (currency that goes up when the pair goes up, the other one)
    "EUR_USD": ("EUR", "USD"),
    "GBP_USD": ("GBP", "USD"),
    "USD_JPY": ("USD", "JPY"),
    "AUD_USD": ("AUD", "USD"),
}
PIP = {"EUR_USD": 0.0001, "GBP_USD": 0.0001, "AUD_USD": 0.0001, "USD_JPY": 0.01}
DECIMALS = {"EUR_USD": 5, "GBP_USD": 5, "AUD_USD": 5, "USD_JPY": 3}

HOLD = dt.timedelta(hours=24)
HOUR = dt.timedelta(hours=1)
ATR_DAYS = 14
STOP_ATR_MULT = 1.0
HISTORY_PAGE = 5000     # most candles OANDA gives in one request
HISTORY_PAGES = 20      # safety limit on requests per pair and size
WARMUP_DAYS = 5         # extra history before the first signal, for the averages
DAILY_WARMUP_DAYS = 120 # extra daily history before that, for the 14-day range and the 60-day trend
TREND_LOOKBACK = 60     # trading days the trend book looks back
TREND_HOLD = dt.timedelta(days=60)
TREND_STOP_ATR = 3.0
CARRY_LOG = "carry_log.csv"
CARRY_FIELDS = ["logged_at", "pair", "long_rate", "short_rate"]
CARRY_HOLD = dt.timedelta(days=30)
CARRY_STOP_ATR = 3.0
PRACTICE_START = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
PRACTICE_HOLD = dt.timedelta(hours=48)
POSITIONING_LOG = "positioning_log.csv"
POSITIONING_HOLD = dt.timedelta(days=7)
POSITIONING_MAX_GAP = dt.timedelta(days=4)   # same rule as positioning.py
POSITIONING_WEEKS_NEEDED = 26
TRADES_KEPT_DAYS = 21   # practice books show only recent trades on the page; the csv keeps all
SPREADS = {}            # {pair: typical spread in price units}, filled by main() from order_agent; display only
SHOW_HOURS = 24 * 14    # how many hours of candles the page can show
RUNS_SHOWN = 40
HTTP_TIMEOUT = 20
MIN_CLOSED_FOR_TOTALS = 50

TRADE_FIELDS = ["pair", "direction", "entry_time_utc", "entry_price", "stop_price",
                "exit_time_utc", "exit_price", "exit_reason", "result_R", "result_pips", "status", "book", "result_R_after_spread"]

BOOKS = [
    {"id": "news", "label": "News", "kind": "test",
     "note": "It follows the news scores and is judged by the written news test.",
     "rules": ["A news check counts as a signal when at least one currency score is not 0.",
               "The direction for a pair is the first currency's score minus the second's. A tie means no trade.",
               "It enters at the price logged at the check. One trade per pair at a time.",
               "The stop is one average daily range away. It leaves at the stop, 24 hours later, or when an opposite signal comes."],
     "needed_closed": MIN_CLOSED_FOR_TOTALS},
    {"id": "positioning", "label": "Positioning", "kind": "test",
     "note": "It follows what the big funds hold, from the regulator's Friday report, and is judged by the written positioning test.",
     "rules": ["Each Friday report from the US regulator (CFTC) gives every pair one direction. A pair goes up when funds hold more of its currency than in the Friday report before. The Wednesday report is ignored.",
               "Each report opens its own paper trade on each pair. Trades from two reports can overlap for a few hours.",
               "It enters at the open of the first hourly candle after the report was logged and leaves 7 days later. There is no stop.",
               "1 R here is one average day's range, so results can be read in the same units as the other books."],
     "needed_closed": POSITIONING_WEEKS_NEEDED * 4},
    {"id": "ema", "label": "EMA cross", "kind": "watch",
     "note": "A textbook rule replayed on past prices from 1 December. Our earlier tests found no edge in it, so it is here to watch, not to judge.",
     "rules": ["Buy when the 20-hour average crosses above the 50-hour average. Sell when it crosses below.",
               "One trade per pair at a time. The stop is one average daily range away.",
               "It leaves at the stop, after 48 hours, or when the opposite cross comes."],
     "needed_closed": MIN_CLOSED_FOR_TOTALS},
    {"id": "breakout", "label": "Breakout", "kind": "watch",
     "note": "A textbook rule replayed on past prices from 1 December. Our earlier tests found no edge in it, so it is here to watch, not to judge.",
     "rules": ["Buy when an hour closes above the highest price of the previous 48 hours. Sell when it closes below the lowest.",
               "One trade per pair at a time. The stop is one average daily range away.",
               "It leaves at the stop, after 48 hours, or when the opposite breakout comes."],
     "needed_closed": MIN_CLOSED_FOR_TOTALS},
    {"id": "boll", "label": "Bollinger", "kind": "watch",
     "note": "A textbook rule replayed on past prices from 1 December. Our earlier tests found no edge in it, so it is here to watch, not to judge.",
     "rules": ["Buy when an hour closes below the lower band, which sits two standard deviations under the 20-hour average. Sell when it closes above the upper band.",
               "One trade per pair at a time. The stop is one average daily range away.",
               "It leaves at the stop, after 48 hours, or when the opposite signal comes."],
     "needed_closed": MIN_CLOSED_FOR_TOTALS},
    {"id": "trend", "label": "Trend", "kind": "watch",
     "note": "Follows each pair in the direction it has moved over the last 60 trading days, the way many professional funds do. It's slow, it isn't tested by us yet, and long losing spells between big moves are normal. Replayed from 1 December.",
     "rules": ["Each day at the close, compare the price with 60 trading days earlier. Higher means buy and lower means sell.",
               "It enters on 1 December in the direction of the trend, then turns round whenever the trend flips.",
               "The stop is three average daily ranges away. It leaves at the stop, after 60 days, or when the trend flips."],
     "needed_closed": MIN_CLOSED_FOR_TOTALS},
    {"id": "carry", "label": "Carry", "kind": "watch",
     "note": "Holds each pair the way that earns overnight interest, using the broker's own rates. It isn't tested by us yet. Small steady gains with occasional sharp drops are normal. It started on 21 December with no replay, because past rates aren't available.",
     "rules": ["Every day it reads the broker's overnight interest rates for buying and for selling each pair.",
               "It holds the side that earns interest. If neither side earns anything after the broker's charges, it holds nothing.",
               "The stop is three average daily ranges away. It leaves at the stop, after 30 days, or when the better side changes, then joins again the next day if it still pays.",
               "Results in R are price moves only. The interest earned so far is shown next to each trade."],
     "needed_closed": MIN_CLOSED_FOR_TOTALS},
]


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


def parse_time(text):
    """Accepts '2026-12-14T21:14+00:00' and OANDA's '2026-12-14T21:00:00.000000000Z'."""
    text = text.strip()
    if text.endswith("Z"):
        text = text[:-1]
        if "." in text:
            text = text.split(".")[0]
        return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)
    t = dt.datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def epoch(t):
    return int(t.timestamp())


def need(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing secret {name}")
    return value


# ---------- price history (read only) ----------

def _read_candles(js):
    out = []
    for c in js["candles"]:
        m = c["mid"]
        out.append({
            "t": parse_time(c["time"]),
            "o": float(m["o"]), "h": float(m["h"]), "l": float(m["l"]), "c": float(m["c"]),
            "done": bool(c.get("complete", True)),
        })
    out.sort(key=lambda x: x["t"])
    return out


def get_candles(pair, granularity, count):
    r = requests.get(
        f"{OANDA_BASE}/instruments/{pair}/candles",
        headers={"Authorization": f"Bearer {need('OANDA_TOKEN')}"},
        params={"granularity": granularity, "count": count, "price": "M"},
        timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()
    return _read_candles(r.json())


def get_history(pair, granularity, since, now=None):
    """All candles from `since` up to now, fetched in pages, so old trades are always replayed on
    their own prices (a fixed number of recent candles would silently cut old trades short)."""
    now = now or utc_now()
    out, seen, start = [], set(), since
    for _ in range(HISTORY_PAGES):
        r = requests.get(
            f"{OANDA_BASE}/instruments/{pair}/candles",
            headers={"Authorization": f"Bearer {need('OANDA_TOKEN')}"},
            params={"granularity": granularity, "price": "M", "count": HISTORY_PAGE,
                    "from": start.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")},
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        page = _read_candles(r.json())
        fresh = [c for c in page if c["t"] not in seen]
        if not fresh:
            break
        out += fresh
        seen.update(c["t"] for c in fresh)
        last = fresh[-1]["t"]
        if len(page) < HISTORY_PAGE or last >= now:
            break
        start = last
    out.sort(key=lambda x: x["t"])
    return out


def atr_before(daily, when):
    """Average daily range over the 14 finished days before `when`; None if too little data."""
    days = [c for c in daily if c["done"] and c["t"] + dt.timedelta(days=1) <= when]
    if len(days) < ATR_DAYS + 1:
        return None
    days = days[-(ATR_DAYS + 1):]
    ranges = []
    for prev, cur in zip(days, days[1:]):
        ranges.append(max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"])))
    return sum(ranges) / len(ranges)


# ---------- reading the signal log ----------

def read_log(path):
    rows = []
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    row["_t"] = parse_time(row["time_utc"])
                except (KeyError, ValueError):
                    continue
                rows.append(row)
    except FileNotFoundError:
        pass
    rows.sort(key=lambda r: r["_t"])
    return rows


def read_headlines(path):
    """Newest scored headlines. Titles come from the internet, so the page only ever shows them as text;
    links are kept only if they start with https://."""
    out = []
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    pub = parse_time(row.get("published_utc", ""))
                    ran = parse_time(row.get("run_time_utc", ""))
                except (ValueError, AttributeError):
                    continue
                link = row.get("link", "")
                out.append({"t": epoch(pub), "run": epoch(ran), "source": row.get("source", "")[:60],
                            "title": " ".join(row.get("title", "").split())[:300],
                            "link": link if link.startswith("https://") else ""})
    except FileNotFoundError:
        pass
    out.sort(key=lambda h: h["t"], reverse=True)
    return out[:HEADLINES_SHOWN]


def read_schedule(path=WORKFLOW):
    """Reads the cron line of the workflow so the page always knows when the next check is due."""
    default = {"minute": 17, "hours": [6, 9, 12, 15, 18], "days": [1, 2, 3, 4, 5]}
    try:
        text = open(path, encoding="utf-8").read()
        m = re.search(r'cron:\s*"(\d+)\s+([\d,]+)\s+\*\s+\*\s+([\d,\-]+)"', text)
        if not m:
            return default
        days = []
        for part in m.group(3).split(","):
            a, _, b = part.partition("-")
            days += list(range(int(a), int(b or a) + 1))
        return {"minute": int(m.group(1)), "hours": [int(h) for h in m.group(2).split(",")],
                "days": sorted({d % 7 for d in days})}
    except (OSError, ValueError):
        return default


def feeds_of(row):
    try:
        d = json.loads(row.get("feeds") or "{}")
        return {str(k)[:40]: int(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


def score(row, cur):
    try:
        return int(float(row.get(cur, "")))
    except (TypeError, ValueError):
        return 0


def is_signal_run(row):
    return row.get("status") == "ok" and any(score(row, c) != 0 for c in ("USD", "EUR", "GBP", "JPY", "AUD"))


def signals_for(pair, rows):
    base, quote = PAIRS[pair]
    out = []
    for row in rows:
        if not is_signal_run(row):
            continue
        d = score(row, base) - score(row, quote)
        if d == 0:
            continue
        try:
            price = float(row[pair])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({
            "t": row["_t"], "dir": 1 if d > 0 else -1, "price": price,
            "scores": {c: score(row, c) for c in ("USD", "EUR", "GBP", "JPY", "AUD")},
            "reason": row.get("reason", ""),
        })
    return out


# ---------- the paper trading rules ----------

def hold_label(hold):
    h = int(hold.total_seconds() // 3600)
    return "24h" if h == 24 else (f"{h // 24} days" if h % 24 == 0 else f"{h}h")


def finish(trade, when, price, reason):
    trade["exit_t"], trade["exit"], trade["exit_reason"], trade["open"] = when, price, reason, False
    move = (price - trade["entry"]) * trade["dir"]
    trade["r"] = move / trade["risk"]
    trade["pips"] = move / PIP[trade["pair"]]


def advance(trade, candles, until):
    """Walk the open trade forward through candles up to `until`. Closes it if stop or 24h is reached."""
    hold = trade.get("hold", HOLD)
    exit_time = trade["entry_t"] + hold
    for c in candles:
        if c["t"] <= trade["checked"]:
            continue
        if c["t"] >= exit_time and c["t"] <= until:
            finish(trade, c["t"], c["o"], hold_label(hold))
            return
        if c["t"] + HOUR > until:
            break
        stop = trade["stop"]
        if stop is None:
            trade["checked"] = c["t"]
            continue
        if trade["dir"] == 1 and c["l"] <= stop:
            finish(trade, c["t"], min(c["o"], stop), "stop")
            return
        if trade["dir"] == -1 and c["h"] >= stop:
            finish(trade, c["t"], max(c["o"], stop), "stop")
            return
        trade["checked"] = c["t"]


def simulate(pair, signals, candles, daily, now, hold=HOLD, stop_mult=STOP_ATR_MULT):
    """Returns (trades, markers). markers are signals that did not open a trade.
    stop_mult=None means no stop (the trade only ends by time or an opposite signal);
    1 R is then one average daily range."""
    trades, markers = [], []
    cur = None
    for s in signals:
        if cur is not None:
            advance(cur, candles, s["t"])
            if not cur["open"]:
                cur = None
        if cur is not None:
            if cur["dir"] == s["dir"]:
                markers.append({"t": s["t"], "dir": s["dir"], "price": s["price"], "why": "repeat"})
                continue
            finish(cur, s["t"], s["price"], "opposite signal")
            cur = None
        atr = atr_before(daily, s["t"])
        if atr is None or atr <= 0:
            markers.append({"t": s["t"], "dir": s["dir"], "price": s["price"], "why": "no range data"})
            continue
        risk = atr * (stop_mult if stop_mult is not None else 1.0)
        cur = {
            "pair": pair, "dir": s["dir"], "entry_t": s["t"], "entry": s["price"],
            "risk": risk, "stop": None if stop_mult is None else s["price"] - s["dir"] * risk,
            "open": True, "checked": s["t"], "scores": s["scores"], "reason": s["reason"], "hold": hold,
        }
        trades.append(cur)
    if cur is not None:
        advance(cur, candles, now)
        if cur["open"] and candles:
            last = candles[-1]["c"]
            move = (last - cur["entry"]) * cur["dir"]
            cur["last"] = last
            cur["r"] = move / cur["risk"]
            cur["pips"] = move / PIP[pair]
    return trades, markers


# ---------- the positioning book ----------

def read_positioning(path):
    """Rows of positioning_log.csv with status ok. Each is one weekly report."""
    rows = []
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("status") != "ok":
                    continue
                try:
                    row["_t"] = parse_time(row["logged_at"])
                except (KeyError, ValueError):
                    continue
                rows.append(row)
    except FileNotFoundError:
        pass
    rows.sort(key=lambda r: r["_t"])
    return rows


POS_CURRENCY = {"EUR_USD": ("EUR", "EUR/USD"), "GBP_USD": ("GBP", "GBP/USD"),
                "USD_JPY": ("JPY", "USD/JPY"), "AUD_USD": ("AUD", "AUD/USD")}


def positioning_book(pair, prows, candles, daily, now):
    """One independent paper trade per weekly report, so each matches its row in Part B."""
    trades, markers = [], []
    for row in prows:
        try:
            d = int(float(row.get(f"{pair}_dir") or 0))
        except ValueError:
            d = 0
        if d == 0:
            continue
        entry = None
        for c in candles:
            if c["done"] and c["t"] >= row["_t"]:
                entry = c if c["t"] - row["_t"] <= POSITIONING_MAX_GAP else None
                break
        if entry is None:
            continue   # no finished candle yet; it appears on a later run
        cur, chg = POS_CURRENCY[pair]
        try:
            moved = float(row.get(f"{cur}_chg_pct"))
            why = (f"Report of {row['report_date']}: big funds' {cur} position {'rose' if moved > 0 else 'fell'} "
                   f"{abs(moved):.2f} points of open interest, so {POS_CURRENCY[pair][1]} goes {'up' if d > 0 else 'down'}.")
        except (TypeError, ValueError):
            why = f"Report of {row['report_date']}."
        sig = {"t": entry["t"], "dir": d, "price": entry["o"], "scores": {}, "reason": why}
        t, m = simulate(pair, [sig], candles, daily, now, hold=POSITIONING_HOLD, stop_mult=None)
        trades += t
        markers += m
    return trades, markers


# ---------- the practice books (watch only) ----------

def _signal(c, d, why):
    return {"t": c["t"] + HOUR, "dir": d, "price": c["c"], "scores": {}, "reason": why}


def ema_signals(candles, start=PRACTICE_START, fast=20, slow=50):
    done = [c for c in candles if c["done"]]
    k1, k2 = 2.0 / (fast + 1), 2.0 / (slow + 1)
    out, e1, e2, prev = [], None, None, 0
    for i, c in enumerate(done):
        x = c["c"]
        e1 = x if e1 is None else e1 + k1 * (x - e1)
        e2 = x if e2 is None else e2 + k2 * (x - e2)
        if i < slow:
            continue
        state = 1 if e1 > e2 else -1 if e1 < e2 else 0
        if state != 0 and prev != 0 and state != prev and c["t"] + HOUR >= start:
            out.append(_signal(c, state, f"The {fast}-hour average crossed {'above' if state > 0 else 'below'} the {slow}-hour average."))
        if state != 0:
            prev = state
    return out


def breakout_signals(candles, start=PRACTICE_START, n=48):
    done = [c for c in candles if c["done"]]
    out, prev = [], 0
    for i in range(n, len(done)):
        c, window = done[i], done[i - n:i]
        hi, lo = max(w["h"] for w in window), min(w["l"] for w in window)
        state = 1 if c["c"] > hi else -1 if c["c"] < lo else 0
        if state != 0 and state != prev and c["t"] + HOUR >= start:
            out.append(_signal(c, state, f"Closed {'above the highest' if state > 0 else 'below the lowest'} price of the last {n} hours."))
        prev = state
    return out


def boll_signals(candles, start=PRACTICE_START, n=20, width=2.0):
    done = [c for c in candles if c["done"]]
    out, prev = [], 0
    for i in range(n - 1, len(done)):
        c = done[i]
        closes = [w["c"] for w in done[i - n + 1:i + 1]]
        mean = sum(closes) / n
        sd = (sum((x - mean) ** 2 for x in closes) / n) ** 0.5
        state = 0
        if sd > 0:
            state = -1 if c["c"] > mean + width * sd else 1 if c["c"] < mean - width * sd else 0
        if state != 0 and state != prev and c["t"] + HOUR >= start:
            out.append(_signal(c, state, f"Closed {'below the lower' if state > 0 else 'above the upper'} band, so it bets on a move back to the average."))
        prev = state
    return out


PRACTICE = {"ema": ema_signals, "breakout": breakout_signals, "boll": boll_signals}


def excursions(trade, candles):
    """Best and worst point a trade reached while open, in R (mid prices). Observation only: it never
    changes a trade. A big 'best' on a losing trade means it gave back a winner."""
    end = trade.get("exit_t") if not trade["open"] else None
    best = worst = 0.0
    for c in candles:
        if c["t"] < trade["entry_t"] or (end is not None and c["t"] >= end):
            continue
        hi, lo = c["h"], c["l"]
        up, down = (hi - trade["entry"], lo - trade["entry"]) if trade["dir"] == 1 else (trade["entry"] - lo, trade["entry"] - hi)
        best, worst = max(best, up), min(worst, down)
    last = trade.get("exit") if not trade["open"] else trade.get("last")
    if last is not None:   # the exit (or latest) price itself, e.g. a stop hit inside its candle
        move = (last - trade["entry"]) * trade["dir"]
        best, worst = max(best, move), min(worst, move)
    if trade.get("risk"):
        trade["best_r"], trade["worst_r"] = round(best / trade["risk"], 2), round(worst / trade["risk"], 2)


# ---------- the slow books: trend and carry (watch only) ----------

def trend_signals(daily, start=PRACTICE_START, lookback=TREND_LOOKBACK):
    """Daily time-series momentum. Enters at the first close on or after `start`, then on every flip."""
    done = [c for c in daily if c["done"]]
    out, prev, started = [], 0, False
    for i in range(lookback, len(done)):
        c = done[i]
        move = c["c"] - done[i - lookback]["c"]
        state = 1 if move > 0 else -1 if move < 0 else 0
        t = c["t"] + dt.timedelta(days=1)
        if t >= start and state != 0 and (not started or state != prev):
            out.append({"t": t, "dir": state, "price": c["c"], "scores": {},
                        "reason": f"The price is {'higher' if state > 0 else 'lower'} than {lookback} trading days ago."})
            started = True
        if state != 0:
            prev = state
    return out


def read_carry(path=CARRY_LOG):
    rows = []
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    rows.append({"t": parse_time(row["logged_at"]), "pair": row["pair"],
                                 "long": float(row["long_rate"]), "short": float(row["short_rate"])})
                except (KeyError, ValueError):
                    pass
    except FileNotFoundError:
        pass
    rows.sort(key=lambda r: r["t"])
    return rows


def get_financing():
    """{pair: (long rate, short rate)} a year, from the practice account's instrument details (read only)."""
    r = requests.get(f"{OANDA_BASE}/accounts/{need('OANDA_ACCOUNT_ID')}/instruments",
                     headers={"Authorization": f"Bearer {need('OANDA_TOKEN')}"},
                     params={"instruments": ",".join(PAIRS)}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    out = {}
    for ins in r.json().get("instruments", []):
        f = ins.get("financing") or {}
        if ins.get("name") in PAIRS and "longRate" in f and "shortRate" in f:
            out[ins["name"]] = (float(f["longRate"]), float(f["shortRate"]))
    return out


def log_carry(now, rates, path=CARRY_LOG):
    """One row per pair per day (the first run of the day)."""
    day = now.strftime("%Y-%m-%d")
    if any(r["t"].strftime("%Y-%m-%d") == day for r in read_carry(path)):
        return False
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CARRY_FIELDS)
        if new:
            w.writeheader()
        for pair, (lo, sh) in sorted(rates.items()):
            w.writerow({"logged_at": now.isoformat(timespec="minutes"), "pair": pair, "long_rate": lo, "short_rate": sh})
    return True


def carry_signals(pair, crows, candles):
    """One signal a day: the side that earns interest, entered at the last finished hourly close."""
    out = []
    for r in crows:
        if r["pair"] != pair:
            continue
        best = max(r["long"], r["short"])
        d = 0 if best <= 0 else (1 if r["long"] > r["short"] else -1)
        if d == 0:
            continue
        prior = [c for c in candles if c["done"] and c["t"] + HOUR <= r["t"]]
        if not prior:
            continue
        out.append({"t": r["t"], "dir": d, "price": prior[-1]["c"], "scores": {}, "rate": best,
                    "reason": f"{'Buying' if d > 0 else 'Selling'} earns about {best * 100:.2f}% a year in overnight interest."})
    return out


def carry_interest(trade, rate, now):
    """Interest earned while held, in R: rate x price x days / 365, over the risk."""
    end = trade["exit_t"] if not trade["open"] else now
    days = max(0.0, (end - trade["entry_t"]).total_seconds() / 86400)
    if trade.get("risk"):
        trade["carry_r"] = round(rate * trade["entry"] * days / 365 / trade["risk"], 3)


def all_books(pair, rows, prows, candles, daily, now, crows=()):
    """{book id: (trades, markers)} for one pair."""
    out = {"news": simulate(pair, signals_for(pair, rows), candles, daily, now)}
    out["positioning"] = positioning_book(pair, prows, candles, daily, now)
    for book, make in PRACTICE.items():
        out[book] = simulate(pair, make(candles), candles, daily, now, hold=PRACTICE_HOLD)
    out["trend"] = simulate(pair, trend_signals(daily), candles, daily, now, hold=TREND_HOLD, stop_mult=TREND_STOP_ATR)
    csig = carry_signals(pair, crows, candles)
    ctr, cmk = simulate(pair, csig, candles, daily, now, hold=CARRY_HOLD, stop_mult=CARRY_STOP_ATR)
    rate_at = {s["t"]: s["rate"] for s in csig}
    for t in ctr:
        carry_interest(t, rate_at.get(t["entry_t"], 0.0), now)
    out["carry"] = (ctr, [m for m in cmk if m["why"] != "repeat"])
    for trades, _ in out.values():
        for t in trades:
            excursions(t, candles)
    return out


# ---------- output ----------

def rnd(pair, x):
    return round(x, DECIMALS[pair])


def trade_json(pair, tr):
    return {
        "dir": tr["dir"], "entry_t": epoch(tr["entry_t"]), "entry": rnd(pair, tr["entry"]),
        "stop": rnd(pair, tr["stop"]) if tr.get("stop") is not None else None, "open": tr["open"],
        "hold_h": int(tr.get("hold", HOLD).total_seconds() // 3600),
        "exit_t": epoch(tr["exit_t"]) if not tr["open"] else None,
        "exit": rnd(pair, tr["exit"]) if not tr["open"] else None,
        "exit_reason": tr.get("exit_reason", ""),
        "last": rnd(pair, tr["last"]) if tr["open"] and "last" in tr else None,
        "r": round(tr["r"], 2) if "r" in tr else None,
        "pips": round(tr["pips"], 1) if "pips" in tr else None,
        "scores": tr["scores"], "reason": tr["reason"],
        "cost_r": cost_r(pair, tr),
        "best_r": tr.get("best_r"), "worst_r": tr.get("worst_r"), "carry_r": tr.get("carry_r"),
    }


def cost_r(pair, tr):
    """The spread as a share of 1 R: what one round trip would cost a real account. Display only."""
    if pair not in SPREADS or not tr.get("risk"):
        return None
    return round(SPREADS[pair] / tr["risk"], 3)


def positioning_progress(path):
    """Counts only, on purpose: the written plan says not to look at results before the review date."""
    weeks, errors, last = 0, 0, ""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("status") == "ok":
                    weeks += 1
                    last = max(last, row.get("report_date", ""))
                elif row.get("status") != "superseded":   # rows set aside by a dated plan change are not failures
                    errors += 1
    except FileNotFoundError:
        pass
    return {"weeks": weeks, "errors": errors, "needed": POSITIONING_WEEKS_NEEDED, "last_report": last}


def books_json(per_pair, now):
    """Everything the page needs about each paper book. Practice books only carry recent trades."""
    out = []
    for meta in BOOKS:
        bid = meta["id"]
        trades_all = []
        for pair, p in per_pair.items():
            for t in (p["trades"] if bid == "news" else p.get("extra", {}).get(bid, ([], []))[0]):
                trades_all.append(t)
        closed = [t for t in trades_all if not t["open"]]
        entry = {k: meta[k] for k in ("id", "label", "kind", "note", "rules", "needed_closed")}
        entry.update({"count": len(trades_all), "open": len(trades_all) - len(closed), "closed": len(closed)})
        if len(closed) >= meta["needed_closed"]:
            entry["total_r"] = round(sum(t["r"] for t in closed), 2)
            entry["wins"] = len([t for t in closed if t["r"] > 0])
        if bid != "news":
            keep_t = epoch(now - dt.timedelta(days=TRADES_KEPT_DAYS))
            keep_m = epoch(now - dt.timedelta(hours=SHOW_HOURS))
            pairs = {}
            for pair, p in per_pair.items():
                trades, markers = p.get("extra", {}).get(bid, ([], []))
                if meta["kind"] == "watch":
                    trades = [t for t in trades if t["open"] or epoch(t["entry_t"]) >= keep_t]
                    markers = [m for m in markers if epoch(m["t"]) >= keep_m]
                pairs[pair] = {"trades": [trade_json(pair, t) for t in trades],
                               "markers": [{"t": epoch(m["t"]), "dir": m["dir"], "price": rnd(pair, m["price"]), "why": m["why"]}
                                           for m in markers]}
            entry["pairs"] = pairs
        out.append(entry)
    return out


def shadow_json(sh):
    """The order agent's plan, made safe for the page (times as epochs, prices rounded)."""
    if not sh:
        return {"mode": "off", "rows": [], "error": "The order agent did not run.", "limits": {}, "priced_at": None}
    out = {k: v for k, v in sh.items() if k != "rows"}
    out["rows"] = []
    for r in sh.get("rows", []):
        x = dict(r)
        x["entry_t"] = epoch(r["entry_t"])
        x["stop"] = rnd(r["pair"], r["stop"])
        x["price"] = rnd(r["pair"], r["price"])
        out["rows"].append(x)
    out["spreads_measured"] = sh.get("spreads_measured", False)
    return out


def build_data(rows, per_pair, now, sample=False, headlines=None, schedule=None, positioning=None, shadow=None):
    runs = []
    for row in reversed(rows[-RUNS_SHOWN:]):
        runs.append({
            "t": epoch(row["_t"]), "status": row.get("status", ""),
            "scores": {c: score(row, c) for c in ("USD", "EUR", "GBP", "JPY", "AUD")},
            "reason": row.get("reason", ""), "n_new": row.get("n_new", ""),
            "signal": is_signal_run(row), "errors": row.get("errors", ""),
            "feeds": feeds_of(row),
        })
    ok_rows = [r for r in rows if r.get("status") == "ok"]
    signal_rows = [r for r in ok_rows if is_signal_run(r)]
    matured = [r for r in signal_rows if now - r["_t"] >= HOLD]
    all_trades = [t for p in per_pair.values() for t in p["trades"]]
    closed = [t for t in all_trades if not t["open"]]
    progress = {
        "runs": len(rows), "ok": len(ok_rows), "errors": len(rows) - len(ok_rows),
        "signal_runs": len(signal_rows), "signal_runs_24h_old": len(matured),
        "open_trades": len([t for t in all_trades if t["open"]]),
        "closed_trades": len(closed), "needed_closed": MIN_CLOSED_FOR_TOTALS,
        "last_run": epoch(rows[-1]["_t"]) if rows else None,
    }
    if len(closed) >= MIN_CLOSED_FOR_TOTALS:
        progress["total_r"] = round(sum(t["r"] for t in closed), 2)
        progress["wins"] = len([t for t in closed if t["r"] > 0])
    pairs = {}
    for pair, p in per_pair.items():
        cut = epoch(now - dt.timedelta(hours=SHOW_HOURS))
        pairs[pair] = {
            "decimals": DECIMALS[pair], "pip": PIP[pair],
            "candles": [[epoch(c["t"]), c["o"], c["h"], c["l"], c["c"], int(c["done"])]
                        for c in p["candles"] if epoch(c["t"]) >= cut],
            "trades": [trade_json(pair, t) for t in p["trades"]],
            "markers": [{"t": epoch(m["t"]), "dir": m["dir"], "price": rnd(pair, m["price"]), "why": m["why"]}
                        for m in p["markers"]],
        }
    return {
        "generated": epoch(now), "sample": sample, "progress": progress, "runs": runs, "pairs": pairs,
        "headlines": headlines or [], "schedule": schedule or read_schedule(),
        "books": books_json(per_pair, now),
        "positioning": positioning or {"weeks": 0, "errors": 0, "needed": POSITIONING_WEEKS_NEEDED, "last_report": ""},
        "shadow": shadow_json(shadow),
        "rules": {"hold_hours": 24, "stop": f"{STOP_ATR_MULT:g} x 14-day average daily range"},
    }


def write_trades_csv(path, per_pair):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
        w.writeheader()
        for meta in BOOKS:
            bid = meta["id"]
            for pair, p in per_pair.items():
                for t in (p["trades"] if bid == "news" else p.get("extra", {}).get(bid, ([], []))[0]):
                    w.writerow({
                        "pair": pair, "direction": "long" if t["dir"] == 1 else "short",
                        "entry_time_utc": t["entry_t"].isoformat(timespec="minutes"),
                        "entry_price": rnd(pair, t["entry"]),
                        "stop_price": rnd(pair, t["stop"]) if t.get("stop") is not None else "",
                        "exit_time_utc": t["exit_t"].isoformat(timespec="minutes") if not t["open"] else "",
                        "exit_price": rnd(pair, t["exit"]) if not t["open"] else "",
                        "exit_reason": t.get("exit_reason", ""),
                        "result_R": round(t["r"], 2) if "r" in t else "",
                        "result_pips": round(t["pips"], 1) if "pips" in t else "",
                        "status": "open" if t["open"] else "closed", "book": bid,
                        "result_R_after_spread": round(t["r"] - cost_r(pair, t), 2) if "r" in t and cost_r(pair, t) is not None else "",
                    })


def render_dashboard(data, template_text):
    """Wrap the page fragment in a full web page, with the data filled in."""
    blob = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    page = template_text.replace("/*__DATA__*/null", blob)
    head, body = page.split("<!--BODY-->", 1)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            + head + "</head><body>" + body + "</body></html>")


def write_if_changed(path, data, binary=False):
    mode = "rb" if binary else "r"
    try:
        with open(path, mode, **({} if binary else {"encoding": "utf-8"})) as f:
            if f.read() == data:
                return
    except OSError:
        pass
    with open(path, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
        f.write(data)


def write_site(data):
    page = render_dashboard(data, TEMPLATE)
    write_if_changed(INDEX, page)
    write_if_changed(DASHBOARD, page)
    write_if_changed("manifest.webmanifest", MANIFEST)
    write_if_changed("sw.js", SERVICE_WORKER)
    for name, b64 in ICONS.items():
        write_if_changed(name, base64.b64decode(b64), binary=True)


def main():
    now = utc_now()
    rows = read_log(SIGNAL_LOG)
    prows = read_positioning(POSITIONING_LOG)
    print(f"{len(rows)} log rows, {len([r for r in rows if is_signal_run(r)])} signal runs, {len(prows)} positioning reports")
    starts = [PRACTICE_START] + [r["_t"] for r in rows[:1]] + [r["_t"] for r in prows[:1]]
    h1_since = min(starts).replace(hour=0, minute=0, second=0, microsecond=0) - dt.timedelta(days=WARMUP_DAYS)
    d_since = h1_since - dt.timedelta(days=DAILY_WARMUP_DAYS)
    try:
        rates = get_financing()
        if rates:
            log_carry(now, rates)
        else:
            print("no financing rates returned")
    except Exception as ex:   # the carry book just waits a day if the rates can't be read
        print("financing rates failed:", ex)
    crows = read_carry()
    per_pair, failures = {}, []
    for pair in PAIRS:
        try:
            candles = get_history(pair, "H1", h1_since, now)
            daily = get_history(pair, "D", d_since, now)
        except Exception as ex:
            failures.append(f"{pair}: {ex}")
            print("price history failed:", pair, ex)
            continue
        books = all_books(pair, rows, prows, candles, daily, now, crows)
        trades, markers = books.pop("news")
        per_pair[pair] = {"candles": candles, "trades": trades, "markers": markers, "extra": books}
        print(pair, f"{len(candles)} candles, news {len(trades)} trades, " + ", ".join(f"{b} {len(v[0])}" for b, v in books.items()))
    if failures:
        print("ERRORS:", " | ".join(failures))
        sys.exit(1)  # leave the previous page in place rather than publish a half-empty one
    shadow = None
    try:
        import order_agent   # what a money account would do; places no orders in shadow mode
        shadow = order_agent.run(per_pair, now)
        spreads = order_agent.typical_spreads()
        SPREADS.update({p: v[0] for p, v in spreads.items()})
        shadow["spreads_measured"] = all(v[1] for v in spreads.values())
    except Exception as ex:   # the page must still build if the order agent has a problem
        print("order agent problem:", ex)
        shadow = {"mode": "off", "rows": [], "error": str(ex)[:300], "limits": {}, "priced_at": None}
    write_trades_csv(TRADES_CSV, per_pair)
    data = build_data(rows, per_pair, now, headlines=read_headlines(HEADLINES_LOG), schedule=read_schedule(),
                      positioning=positioning_progress(POSITIONING_LOG), shadow=shadow)
    with open(DATA_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    write_site(data)
    print("Wrote", TRADES_CSV, DATA_JSON, INDEX, DASHBOARD, "and the app files")


MANIFEST = json.dumps({
    "name": "Trading control room", "short_name": "Control room",
    "description": "Watch the news agent and paper trades. Practice account only.",
    "start_url": "./index.html", "scope": "./", "display": "standalone", "orientation": "portrait",
    "background_color": "#14181c", "theme_color": "#14181c",
    "icons": [
        {"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}, indent=2) + "\n"

SERVICE_WORKER = """// Keeps the app opening when the connection is poor. Always asks the network first, so the data is never stale.
const CACHE = "tcr-v1";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  if (new URL(e.request.url).origin !== location.origin) return;
  e.respondWith(
    fetch(e.request, { cache: "no-cache" })
      .then((r) => { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); return r; })
      .catch(() => caches.match(e.request).then((r) => r || caches.match("index.html")))
  );
});
"""

ICON_FILES = ["icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"]


def _png(n, rows):
    """Minimal PNG writer (RGBA), so no extra packages are needed."""
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes(r) for r in rows)

    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _draw_icon(size, rounded, scale):
    """Three candles, a label plate and a pilot lamp on a dark panel. Drawn at 2x then shrunk for smooth edges."""
    import math
    n = size * 2
    rows = [bytearray(n * 4) for _ in range(n)]

    def span(y, x0, x1, col, a=1.0):
        x0, x1 = max(0, int(round(x0))), min(n, int(round(x1)))
        if x1 <= x0 or y < 0 or y >= n:
            return
        r = rows[y]
        if a >= 1.0:
            r[x0 * 4:x1 * 4] = bytes((col[0], col[1], col[2], 255)) * (x1 - x0)
        else:
            for x in range(x0, x1):
                i = x * 4
                for k in range(3):
                    r[i + k] = int(r[i + k] * (1 - a) + col[k] * a)

    def rrect(x0, y0, x1, y1, rad, col):
        for y in range(max(0, int(math.ceil(y0))), min(n, int(y1))):
            d = 0.0
            if y + 0.5 < y0 + rad:
                d = y0 + rad - (y + 0.5)
            elif y + 0.5 > y1 - rad:
                d = (y + 0.5) - (y1 - rad)
            inset = rad - math.sqrt(max(rad * rad - d * d, 0.0)) if rad else 0.0
            span(y, x0 + inset, x1 - inset, col)

    def circle(cx, cy, rad, col, a=1.0):
        for y in range(max(0, int(cy - rad)), min(n, int(cy + rad) + 1)):
            h = math.sqrt(max(rad * rad - (y + 0.5 - cy) ** 2, 0.0))
            span(y, cx - h, cx + h, col, a)

    bg, up, down, lamp, plate = (20, 24, 28), (63, 196, 176), (240, 138, 71), (122, 168, 255), (232, 235, 238)
    if rounded:
        rrect(0, 0, n, n, n * 0.22, bg)
    else:
        rrect(0, 0, n, n, 0, bg)
    u = n * scale / 10000.0
    X = lambda x: n / 2 + (x - 50) * u
    Y = lambda y: n / 2 + (y - 50) * u
    rrect(X(14), Y(80), X(86), Y(88), u * 2, plate)
    for cx, wt, wb, bt, bb, col in [(30, 26, 72, 36, 62, up), (50, 18, 70, 30, 58, down), (70, 22, 68, 28, 52, up)]:
        rrect(X(cx) - u * 1.1, Y(wt), X(cx) + u * 1.1, Y(wb), 0, col)
        rrect(X(cx) - u * 6.5, Y(bt), X(cx) + u * 6.5, Y(bb), u * 1.5, col)
    circle(X(80), Y(16), u * 9, lamp, 0.24)
    circle(X(80), Y(16), u * 7.2, lamp, 0.43)
    circle(X(80), Y(16), u * 4.6, lamp)
    out = []
    for y in range(size):
        a, b = rows[2 * y], rows[2 * y + 1]
        row = bytearray(size * 4)
        for x in range(size):
            i, j = x * 8, x * 8 + 4
            al = a[i + 3] + a[j + 3] + b[i + 3] + b[j + 3]
            if al:
                for k in range(3):
                    row[x * 4 + k] = (a[i + k] * a[i + 3] + a[j + k] * a[j + 3] + b[i + k] * b[i + 3] + b[j + k] * b[j + 3]) // al
                row[x * 4 + 3] = al // 4
        out.append(row)
    return _png(size, out)


def make_icons():
    specs = {"icon-192.png": (192, True, 86), "icon-512.png": (512, True, 86),
             "icon-maskable-512.png": (512, False, 62), "apple-touch-icon.png": (180, False, 78)}
    return {name: base64.b64encode(_draw_icon(*spec)).decode() for name, spec in specs.items()}


# The icons never change, so they are only drawn if the files are missing from the repo.
ICONS = {} if all(os.path.exists(f) for f in ICON_FILES) else make_icons()

TEMPLATE = r"""<title>Trading control room</title>
<meta name="theme-color" content="#14181c" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#e9edf0" media="(prefers-color-scheme: light)">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Control room">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="claude:viewport-fit-sides" content="cover">
<meta name="claude:search" content="Phone app for watching a forex news-signal bot on a practice account. Four screens: candlestick charts with hypothetical entries, stops and exits; the news agent and what it read; the paper trade agent; and test progress. Status lamps like a distribution board. No real orders.">
<link rel="manifest" href="manifest.webmanifest">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="icon" type="image/png" href="icon-192.png">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600&family=Barlow+Condensed:wght@500;600&display=swap">
<style>
/* Layout: a switchboard. A slim board at the top with one pilot lamp per agent, one screen at a time below it, a tab bar at the bottom.
   Section titles are engraved label plates. Logs are ruled schedules, not stacks of cards. */
:root {
  --bg: #e9edf0; --panel: #f8f9fa; --panel-2: #edf0f3; --line: #cdd5dc;
  --ink: #151a1f; --ink-2: #434d58; --ink-3: #64707c;
  --plate: #1b2127; --plate-ink: #f1f3f5;
  --up: #0f8f82; --down: #c4551a; --accent: #2f5fd0;
  --ok: #12894f; --warn: #a86a00; --bad: #c4372b;
  --band: rgba(196,85,26,.10);
  --sans: "Barlow", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --cond: "Barlow Condensed", "Barlow", system-ui, sans-serif;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --bg: #14181c; --panel: #1b2127; --panel-2: #232b33; --line: #323c46;
  --ink: #eef1f3; --ink-2: #b4bcc5; --ink-3: #8c97a3;
  --plate: #e8ebee; --plate-ink: #14181c;
  --up: #3fc4b0; --down: #f08a47; --accent: #7aa8ff;
  --ok: #4ed18a; --warn: #f2b53e; --bad: #ff7468;
  --band: rgba(240,138,71,.13); color-scheme: dark; } }
:root[data-theme="dark"] {
  --bg: #14181c; --panel: #1b2127; --panel-2: #232b33; --line: #323c46;
  --ink: #eef1f3; --ink-2: #b4bcc5; --ink-3: #8c97a3;
  --plate: #e8ebee; --plate-ink: #14181c;
  --up: #3fc4b0; --down: #f08a47; --accent: #7aa8ff;
  --ok: #4ed18a; --warn: #f2b53e; --bad: #ff7468;
  --band: rgba(240,138,71,.13); color-scheme: dark; }
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { background: var(--bg); color: var(--ink); font: 400 15px/1.45 var(--sans); margin: 0;
  padding-block: 12px calc(84px + env(safe-area-inset-bottom, 0px));
  padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }
.app { max-width: 760px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
button { font: inherit; color: inherit; }
button:focus-visible, a:focus-visible, summary:focus-visible, input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* the board */
.board { display: flex; flex-direction: column; gap: 12px; padding-bottom: 14px; border-bottom: 1px solid var(--line); }
.board-top { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px 12px; }
.plate { display: inline-block; margin: 0; background: var(--plate); color: var(--plate-ink); font: 600 17px/1 var(--cond); letter-spacing: .02em; padding: 6px 10px 5px; border-radius: 2px; }
h2.plate { font-size: 15px; margin-bottom: 10px; }
.safe { font-size: 13px; color: var(--ink-2); }
.lamps { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.lamps li { display: flex; gap: 9px; align-items: flex-start; min-width: 0; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 9px 10px; }
.lamp { flex: none; width: 14px; height: 14px; border-radius: 50%; margin-top: 3px; background: var(--c); box-shadow: 0 0 0 3px color-mix(in srgb, var(--c) 22%, transparent), 0 0 10px color-mix(in srgb, var(--c) 55%, transparent); }
.lamp.ok { --c: var(--ok); } .lamp.warn { --c: var(--warn); } .lamp.bad { --c: var(--bad); } .lamp.paper { --c: var(--accent); }
.lamp.off { --c: var(--ink-3); background: transparent; box-shadow: inset 0 0 0 2px var(--ink-3); }
.lamps b { display: block; font: 600 15px/1.15 var(--cond); letter-spacing: .01em; }
.lamps span.t { display: block; font-size: 12.5px; line-height: 1.25; color: var(--ink-2); overflow-wrap: anywhere; }

.banner { border: 1px solid var(--warn); border-radius: 8px; padding: 10px 12px; font-size: 14px; background: var(--panel); }
.note { border-left: 3px solid var(--accent); padding: 6px 0 6px 12px; color: var(--ink-2); font-size: 14px; }

/* screens */
.view[hidden] { display: none; }
.view { display: flex; flex-direction: column; gap: 18px; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 14px; min-width: 0; }
section.block { min-width: 0; }
.seg { display: flex; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; background: var(--panel); }
.seg button { flex: 1; min-width: 0; padding: 9px 4px; border: 0; background: transparent; color: var(--ink-2); font: 500 15px var(--sans); cursor: pointer; border-right: 1px solid var(--line); }
.seg button:last-child { border-right: 0; }
.seg button[aria-selected="true"] { background: var(--plate); color: var(--plate-ink); font-weight: 600; }
.seg i { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: var(--accent); margin-left: 5px; vertical-align: 1px; }
.seg.books { display: flex; flex-wrap: wrap; gap: 6px; border: 0; background: transparent; overflow: visible; margin-bottom: 4px; }
.seg.books button { flex: 0 1 auto; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); padding: 10px 14px; font-size: 15px; }
.seg.books button[aria-selected="true"] { background: var(--plate); color: var(--plate-ink); border-color: var(--plate); font-weight: 600; }
.bookline { font-size: 14px; color: var(--ink-2); margin: 0 0 12px; }
.bookline b { color: var(--ink); font-weight: 600; }
.news-ahead { border-top: 1px solid var(--line); margin-top: 12px; padding-top: 8px; }
.news-ahead p { margin: 2px 0; }
.opn + .opn { border-top: 1px solid var(--line); margin-top: 14px; padding-top: 14px; }
.pricehead { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 8px; margin-bottom: 6px; }
.price { font: 600 38px/1 var(--cond); letter-spacing: -.005em; font-variant-numeric: tabular-nums; }
.sub { font-size: 13px; color: var(--ink-2); margin-top: 3px; }
.rng { display: flex; gap: 4px; }
.rng button { border: 1px solid var(--line); background: transparent; color: var(--ink-3); padding: 4px 10px; border-radius: 4px; cursor: pointer; font: 500 13px var(--sans); }
.rng button[aria-pressed="true"] { background: var(--panel-2); color: var(--ink); border-color: var(--ink-3); }
.readout { font-size: 13px; color: var(--ink-2); min-height: 38px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.readout b { color: var(--ink); font-weight: 500; }
#chart { width: 100%; height: 330px; display: block; touch-action: pan-y; }
#chart text { font: 500 11px var(--sans); fill: var(--ink-3); font-variant-numeric: tabular-nums; }
#chart .grid { stroke: var(--line); stroke-width: 1; }
details.key summary { cursor: pointer; font-size: 13px; color: var(--ink-2); padding: 6px 0 2px; }
.legend { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 13px; color: var(--ink-2); padding-top: 6px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; } .legend svg { width: 14px; height: 14px; }

.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 12px 16px; }
.facts div > span { display: block; font-size: 13px; color: var(--ink-3); }
.facts div > b { font: 600 20px/1.2 var(--cond); font-variant-numeric: tabular-nums; }
.none { color: var(--ink-2); margin: 0; }
.panel > .sub { margin: 10px 0 0; }

.sched { display: flex; flex-direction: column; }
.row { padding: 11px 0; border-top: 1px solid var(--line); display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.row:first-child { border-top: 0; padding-top: 2px; }
.row .l1 { display: flex; flex-wrap: nowrap; gap: 4px 10px; justify-content: space-between; align-items: baseline; }
.row .l1 > span:first-child { min-width: 0; }
.row .l1 > span:last-child { flex: none; }
.row .l2 { color: var(--ink-2); font-size: 14px; overflow-wrap: anywhere; }
.row .meta { color: var(--ink-3); font-size: 13px; }
.row a { color: var(--ink); text-decoration-color: var(--ink-3); text-underline-offset: 2px; }
.num { font-variant-numeric: tabular-nums; }
.side { font: 600 17px var(--cond); }
.tag { font-size: 12.5px; padding: 0 7px; border-radius: 4px; border: 1px solid var(--line); color: var(--ink-2); margin-left: 6px; white-space: nowrap; }
.tag.ok { color: var(--ok); border-color: currentColor; } .tag.bad { color: var(--bad); border-color: currentColor; }
.sc { display: inline-block; font-size: 13px; font-weight: 500; padding: 0 6px; border-radius: 4px; background: var(--panel-2); margin-left: 4px; font-variant-numeric: tabular-nums; }

.gauges { display: flex; flex-direction: column; gap: 7px; margin: 4px 0 8px; }
.gauge { display: grid; grid-template-columns: 38px 1fr 28px; align-items: center; gap: 10px; }
.gauge .cur { font: 600 16px var(--cond); } .gauge .val { font-weight: 600; text-align: right; font-variant-numeric: tabular-nums; }
.track { position: relative; height: 12px; background: var(--panel-2); border-radius: 3px; }
.track::before { content: ""; position: absolute; left: 50%; top: -2px; bottom: -2px; width: 1px; background: var(--ink-3); }
.track i { position: absolute; top: 2px; bottom: 2px; border-radius: 2px; }
.track i.pos { left: 50%; background: var(--up); } .track i.neg { right: 50%; background: var(--down); }
.feeds { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 6px 18px; }
.feeds div { display: flex; justify-content: space-between; gap: 10px; border-bottom: 1px solid var(--line); padding: 5px 0; font-size: 14px; }

.meter { height: 10px; background: var(--panel-2); border-radius: 3px; overflow: hidden; margin: 6px 0 4px; border: 1px solid var(--line); }
.meter > i { display: block; height: 100%; background: var(--accent); }
ul.plain { margin: 0; padding-left: 18px; color: var(--ink-2); } ul.plain li { margin: 5px 0; }
details.rules summary { cursor: pointer; font: 600 16px var(--cond); padding: 4px 0; }
.empty { color: var(--ink-2); margin: 0; }
.file { font-size: 14px; color: var(--ink-2); } .file input { font: inherit; max-width: 100%; margin-top: 6px; }
.install { font-size: 14px; color: var(--ink-2); }

/* tab bar */
.tabbar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 5; background: var(--panel); border-top: 1px solid var(--line);
  padding: 6px max(8px, env(safe-area-inset-right, 0px)) calc(6px + env(safe-area-inset-bottom, 0px)) max(8px, env(safe-area-inset-left, 0px)); }
.tabbar .in { max-width: 760px; margin: 0 auto; display: grid; grid-template-columns: repeat(4, 1fr); gap: 4px; }
.tab { display: flex; flex-direction: column; align-items: center; gap: 3px; padding: 7px 2px 5px; border: 0; background: transparent; color: var(--ink-3); border-radius: 6px; cursor: pointer; font: 500 13px/1 var(--sans); min-height: 52px; position: relative; }
.tab svg { width: 24px; height: 24px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.tab[aria-current="page"] { color: var(--ink); font-weight: 600; }
.tab[aria-current="page"]::after { content: ""; position: absolute; top: 0; width: 22px; height: 3px; border-radius: 0 0 3px 3px; background: var(--accent); }
@media (max-width: 380px) { .lamps { grid-template-columns: 1fr; } .price { font-size: 34px; } }
@media (prefers-reduced-motion: no-preference) { .meter > i { transition: width .4s; } }
</style>
<!--BODY-->
<div class="app">
  <header class="board">
    <div class="board-top"><h1 class="plate">Trading control room</h1><span class="safe">Practice account. No real orders.</span></div>
    <ul class="lamps" id="lamps"></ul>
  </header>
  <div class="banner" id="banner" hidden></div>

  <main>
    <div class="view" id="v-charts" role="region" aria-label="Charts">
      <div class="seg books" role="tablist" id="booksC" aria-label="Paper book"></div>
      <p class="bookline" id="bookLine"></p>
      <div class="seg" role="tablist" id="pairs"></div>
      <section class="panel">
        <div class="pricehead">
          <div><div class="price" id="priceNow">–</div><div class="sub" id="priceSub"></div></div>
          <div class="rng" id="ranges"></div>
        </div>
        <div class="readout" id="readout" aria-live="polite"></div>
        <svg id="chart" role="img" aria-label="Candlestick chart with paper trade entries and exits"></svg>
        <details class="key"><summary>What the marks mean</summary><div class="legend" id="legend"></div></details>
      </section>
      <section class="block"><h2 class="plate">Paper position</h2><div class="panel" id="position"></div></section>
      <section class="block"><h2 class="plate">Paper trades on this pair</h2><div class="sched" id="pairTrades"></div></section>
    </div>

    <div class="view" id="v-news" role="region" aria-label="News agent" hidden>
      <section class="block"><h2 class="plate">Latest read</h2><div class="panel" id="latest"></div></section>
      <section class="block"><h2 class="plate">News sources</h2><div class="feeds" id="feeds"></div></section>
      <section class="block"><h2 class="plate">Recent checks</h2><div class="sched" id="runs"></div></section>
      <section class="block"><h2 class="plate">Headlines it scored</h2><div class="sched" id="headlines"></div></section>
    </div>

    <div class="view" id="v-trades" role="region" aria-label="Trade agent" hidden>
      <div class="note" id="agentNote">Preview. This agent only works out paper trades. It is not connected to any account and cannot place an order. A real one gets built only if a signal passes its written test.</div>
      <div class="seg books" role="tablist" id="booksT" aria-label="Paper book"></div>
      <div class="panel" id="bookInfo"></div>
      <section class="block"><h2 class="plate">Open now</h2><div class="sched" id="openNow"></div></section>
      <section class="block"><h2 class="plate">Closed paper trades</h2><div class="sched" id="closedAll"></div></section>
      <section class="block" id="practiceBlock" hidden><h2 class="plate">Practice account</h2><div class="panel" id="practiceInfo"></div><div class="sched" id="practiceRows"></div></section>
      <section class="block"><h2 class="plate">If this were real money</h2><div class="panel" id="shadowInfo"></div><div class="sched" id="shadowRows"></div>
        <details class="rules"><summary>The safety limits</summary><ul class="plain" id="limitsList"></ul></details></section>
      <section class="block"><details class="rules"><summary>The rules it follows</summary>
        <ul class="plain" id="rulesList"></ul>
        <ul class="plain"><li>Results are in R. Spread, slippage and financing are left out, so real results would be worse.</li></ul></details></section>
    </div>

    <div class="view" id="v-test" role="region" aria-label="Test progress" hidden>
      <section class="block"><h2 class="plate">Is the news signal working?</h2><div class="panel" id="progress"></div></section>
      <section class="block"><h2 class="plate">Is the positioning signal working?</h2><div class="panel" id="posProgress"></div></section>
      <section class="block"><h2 class="plate">Ready for real money?</h2><p class="bookline">Nothing goes near real money until every line here is done.</p><div class="sched" id="ready"></div></section>
      <section class="block"><h2 class="plate">The written test for the news signal</h2>
        <ul class="plain">
          <li>It needs at least 50 signal checks that have had 24 hours to play out.</li>
          <li>The calls must beat a coin flip: at least 32 right out of 50, or 59 out of 100.</li>
          <li>It must also beat a simple baseline that assumes the last 24 hours' move continues.</li>
          <li>Progress checks on 7 January and 4 March 2027 only count checks and errors. The results review is on 4 June 2027, or sooner at 50.</li>
          <li>Passing would only mean the scores predicted direction better than chance. Costs and a real trading test come after that, on the practice account.</li>
        </ul></section>
      <section class="block"><h2 class="plate">The written test for positioning</h2>
        <ul class="plain">
          <li>It needs at least 26 Friday reports that have had 7 days to play out.</li>
          <li>The calls must beat a coin flip: at least 18 right out of 26, or 33 out of 52.</li>
          <li>It must also beat a simple baseline that assumes the last 7 days' move continues.</li>
          <li>Progress checks on 7 January and 4 March 2027 only count reports and errors. The results review is at 26 reports, or on 31 July 2027.</li>
          <li>The EMA cross, Breakout, Bollinger, Trend and Carry books are for watching. They are not tests.</li>
        </ul></section>
      <section class="block"><h2 class="plate">Put it on your phone</h2><div class="install" id="install"></div></section>
      <section class="file panel"><label for="file">Have a newer <b>chart_data.json</b>? Open it here to refresh the page:</label><br><input type="file" id="file" accept=".json,application/json"></section>
    </div>
  </main>
</div>

<nav class="tabbar" aria-label="Screens"><div class="in" id="tabbar"></div></nav>

<script>
(function () {
  "use strict";
  var EMBEDDED = /*__DATA__*/null;
  var PAIR_NAMES = { EUR_USD: "EUR/USD", GBP_USD: "GBP/USD", USD_JPY: "USD/JPY", AUD_USD: "AUD/USD" };
  var CURS = ["USD", "EUR", "GBP", "JPY", "AUD"];
  var VIEWS = [
    ["charts", "Charts", '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>'],
    ["news", "News agent", '<path d="M4 5h16M4 10h10M4 15h16M4 20h8"/>'],
    ["trades", "Trade agent", '<path d="M7 17V7m0 0L3.5 10.5M7 7l3.5 3.5M17 7v10m0 0l-3.5-3.5M17 17l3.5-3.5"/>'],
    ["test", "Test", '<path d="M4 12.5l5 5L20 6.5"/>']
  ];
  var DATA = EMBEDDED;
  var state = { pair: "EUR_USD", hours: 120, idx: null, view: "charts", book: "news" };
  var NS = "http://www.w3.org/2000/svg";
  var $ = function (id) { return document.getElementById(id); };

  try { var saved = JSON.parse(localStorage.getItem("tcr-state") || "{}"); if (PAIR_NAMES[saved.pair]) state.pair = saved.pair; if ([48, 120, 336].indexOf(saved.hours) >= 0) state.hours = saved.hours; if (typeof saved.book === "string") state.book = saved.book; } catch (e) {}
  function persist() { try { localStorage.setItem("tcr-state", JSON.stringify({ pair: state.pair, hours: state.hours, book: state.book })); } catch (e) {} }

  var DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function fmtTime(t) { var d = new Date(t * 1000); return DAYS[d.getUTCDay()] + " " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()); }
  function reportDateText(iso) { var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || ""); if (!m || +m[2] < 1 || +m[2] > 12) return iso || "none yet"; return (+m[3]) + " " + MONTHS[+m[2] - 1] + " " + m[1]; } // end reportDateText
  function positioningLateNote(iso, now) { var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || ""); if (!m) return ""; var due = Date.UTC(+m[1], +m[2] - 1, +m[3]) / 1000 + 10 * 86400; if (now < due) return ""; return "No newer Friday report yet. Holidays can push the regulator's report back a few days. It is logged on the first run after it comes out."; } // end positioningLateNote
  function fmtDay(t) { var d = new Date(t * 1000); return DAYS[d.getUTCDay()] + " " + d.getUTCDate(); }
  function nowS() { return DATA && DATA.sample ? DATA.generated : Date.now() / 1000; }
  function ago(t) { var s = Math.max(0, nowS() - t), m = Math.round(s / 60); if (m < 2) return "just now"; if (m < 90) return m + " min ago"; var h = Math.round(m / 60); if (h < 48) return h + " h ago"; return Math.round(h / 24) + " days ago"; }
  function fx(p, x) { return Number(x).toFixed(DATA.pairs[p].decimals); }
  function sgn(x, d) { return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(d); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function svg(tag, attrs, text) { var e = document.createElementNS(NS, tag); for (var k in attrs) e.setAttribute(k, attrs[k]); if (text != null) e.textContent = text; return e; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function pairName(p) { return PAIR_NAMES[p] || p; }

  // ----- the schedule, read from the workflow -----
  function slots() {
    var s = DATA.schedule || { minute: 17, hours: [6, 9, 12, 15, 18], days: [1, 2, 3, 4, 5] }, out = [], base = new Date(nowS() * 1000);
    for (var d = -9; d <= 9; d++) {
      var day = new Date(Date.UTC(base.getUTCFullYear(), base.getUTCMonth(), base.getUTCDate() + d));
      if (s.days.indexOf(day.getUTCDay()) < 0) continue;
      s.hours.forEach(function (h) { out.push(Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate(), h, s.minute) / 1000); });
    }
    return out.sort(function (a, b) { return a - b; });
  }
  function lastSlot() { var n = nowS(), r = null; slots().forEach(function (t) { if (t <= n) r = t; }); return r; }
  function nextSlot() { var n = nowS(), r = null; slots().forEach(function (t) { if (r === null && t > n) r = t; }); return r; }
  function freshness(t) { var slot = lastSlot(); if (slot === null || t >= slot) return "ok"; return nowS() - slot < 2 * 3600 ? "due" : "late"; }

  // ----- the board: one lamp per agent -----
  // ----- paper books -----
  var NEWS_ONLY = [{ id: "news", label: "News", kind: "test", note: "", rules: [], needed_closed: 50, count: 0, open: 0, closed: 0 }];
  function bookList() { return DATA.books && DATA.books.length ? DATA.books : NEWS_ONLY; }
  function bookMeta(id) { var l = bookList(); for (var i = 0; i < l.length; i++) if (l[i].id === id) return l[i]; return l[0]; }
  function fixBook() { state.book = bookMeta(state.book).id; }
  function bookTrades(p, id) { id = id || state.book; if (id === "news" || !DATA.books) return DATA.pairs[p].trades; var b = bookMeta(id); return (b.pairs && b.pairs[p]) ? b.pairs[p].trades : []; }
  function bookMarkers(p) { var id = state.book; if (id === "news" || !DATA.books) return DATA.pairs[p].markers; var b = bookMeta(id); return (b.pairs && b.pairs[p]) ? b.pairs[p].markers : []; }
  function pairView(p) { var P = DATA.pairs[p]; return { candles: P.candles, decimals: P.decimals, pip: P.pip, trades: bookTrades(p), markers: bookMarkers(p) }; }
  function openCount() { var n = 0; bookList().forEach(function (b) { Object.keys(DATA.pairs).forEach(function (p) { bookTrades(p, b.id).forEach(function (t) { if (t.open) n++; }); }); }); return n; }
  function waitText() { var k = state.book; return k === "news" ? "waiting for a news signal" : k === "positioning" ? "waiting for the next Friday report" : "waiting for its rule to trigger"; }
  function drawBooks() {
    ["booksC", "booksT"].forEach(function (id) {
      var t = $(id); clear(t);
      bookList().forEach(function (b) {
        var x = el("button", null, b.label === "EMA cross" ? "EMA" : b.label); x.type = "button"; x.setAttribute("role", "tab"); x.setAttribute("aria-selected", b.id === state.book ? "true" : "false");
        var n = 0; Object.keys(DATA.pairs).forEach(function (p) { bookTrades(p, b.id).forEach(function (tr) { if (tr.open) n++; }); });
        if (n) { var i = el("i"); i.title = "Paper trade open"; x.appendChild(i); }
        x.addEventListener("click", function () { state.book = b.id; state.idx = null; persist(); drawBooks(); drawCharts(); drawTradeAgent(); });
        t.appendChild(x);
      });
    });
    bookHead($("bookLine"));
  }
  function bookHead(l) {
    var b = bookMeta(state.book); clear(l);
    l.appendChild(el("b", null, b.label)); l.appendChild(el("span", "tag" + (b.kind === "test" ? " ok" : ""), b.kind === "test" ? "Test book" : "Watch only"));
    if (b.note) l.appendChild(document.createTextNode(" " + b.note));
  }

  function drawLamps() {
    var box = $("lamps"); clear(box);
    function lamp(name, cls, text) { var li = el("li"); var l = el("span", "lamp " + cls); l.setAttribute("aria-hidden", "true"); li.appendChild(l); var d = el("div"); d.appendChild(el("b", null, name)); d.appendChild(el("span", "t", text)); li.appendChild(d); box.appendChild(li); }
    var run = DATA.runs[0];
    if (!run) lamp("News agent", "off", "No checks yet");
    else if (run.status !== "ok") lamp("News agent", "bad", "Last check failed");
    else { var f = freshness(run.t); lamp("News agent", f === "late" ? "warn" : "ok", f === "ok" ? "Checking on schedule" : f === "due" ? "Next check is due" : "Check is overdue"); }
    var open = openCount();
    lamp("Trade agent", "paper", agentLampText(shadowData(), open));
    var pf = freshness(DATA.generated); lamp("Prices", pf === "late" ? "warn" : "ok", pf === "late" ? "Not updated lately" : "Updated " + ago(DATA.generated));
  }

  // The Trade agent lamp at the top, worded for the agent's mode. Display only.
  function agentLampText(sh, paperOpen) {
    if (sh && sh.mode === "practice") { var n = ((sh.practice || {}).open || []).length; return "Practice orders, " + (n ? n + " open" : "none open"); }
    return paperOpen ? "Paper only, " + paperOpen + " open" : "Paper only, none open";
  } // end agentLampText
  // The practice account's slippage line, with "fill" or "fills" to match the count. Display only.
  function slipText(avg, n) {
    var p = function (x) { return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(1); };
    return "Average slippage: " + p(avg) + " pips over " + n + (n === 1 ? " fill" : " fills") + " (plus is worse than the price quoted).";
  } // end slipText

  function drawBanner() {
    var b = $("banner");
    if (DATA.sample) { b.hidden = false; b.textContent = "Sample data. The candles and trades are made up to show how the app looks."; } else { b.hidden = true; }
  }

  // ----- tabs and screens -----
  function drawTabbar() {
    var bar = $("tabbar"); clear(bar);
    VIEWS.forEach(function (v) {
      var b = el("button", "tab"); b.type = "button"; if (state.view === v[0]) b.setAttribute("aria-current", "page");
      var s = svg("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }); s.innerHTML = v[2]; b.appendChild(s); b.appendChild(document.createTextNode(v[1]));
      b.addEventListener("click", function () { go(v[0]); });
      bar.appendChild(b);
    });
  }
  function go(v) {
    state.view = v; if (location.hash !== "#" + v) { try { history.replaceState(null, "", "#" + v); } catch (e) { location.hash = v; } }
    VIEWS.forEach(function (x) { $("v-" + x[0]).hidden = x[0] !== v; });
    drawTabbar(); window.scrollTo(0, 0); if (v === "charts") drawChart();
  }
  function fromHash() { var h = (location.hash || "").slice(1); return VIEWS.some(function (x) { return x[0] === h; }) ? h : "charts"; }

  // ----- charts screen -----
  function drawPairs() {
    var t = $("pairs"); clear(t);
    Object.keys(PAIR_NAMES).forEach(function (p) {
      if (!DATA.pairs[p]) return;
      var b = el("button", null, PAIR_NAMES[p]); b.type = "button"; b.setAttribute("role", "tab"); b.setAttribute("aria-selected", p === state.pair ? "true" : "false");
      if (bookTrades(p).some(function (x) { return x.open; })) { var i = el("i"); i.title = "Paper trade open"; b.appendChild(i); }
      b.addEventListener("click", function () { state.pair = p; state.idx = null; persist(); drawCharts(); });
      t.appendChild(b);
    });
    var r = $("ranges"); clear(r);
    [[48, "2d"], [120, "5d"], [336, "14d"]].forEach(function (x) {
      var b = el("button", null, x[1]); b.type = "button"; b.setAttribute("aria-pressed", state.hours === x[0] ? "true" : "false");
      b.addEventListener("click", function () { state.hours = x[0]; state.idx = null; persist(); drawCharts(); });
      r.appendChild(b);
    });
  }

  var view = null;
  function niceStep(range, n) { var raw = range / n, mag = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / mag; return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * mag; }
  function indexAtOrBefore(cs, t) { var lo = 0, hi = cs.length - 1, r = -1; while (lo <= hi) { var m = (lo + hi) >> 1; if (cs[m][0] <= t) { r = m; lo = m + 1; } else hi = m - 1; } return r; }

  function drawChart() {
    var host = $("chart"); if (state.view !== "charts") return; clear(host);
    var P = pairView(state.pair), all = P.candles;
    if (!all.length) { host.appendChild(svg("text", { x: 10, y: 24 }, "No price data yet")); return; }
    var lastT = all[all.length - 1][0], cutT = lastT - state.hours * 3600, first = 0; while (first < all.length && all[first][0] < cutT) first++;
    var cs = all.slice(first), n = cs.length, W = host.clientWidth || 600, H = 330, m = { l: 6, r: 56, t: 10, b: 24 };
    host.setAttribute("viewBox", "0 0 " + W + " " + H);
    var lo = Infinity, hi = -Infinity;
    cs.forEach(function (c) { if (c[3] < lo) lo = c[3]; if (c[2] > hi) hi = c[2]; });
    var tr = P.trades.filter(function (t) { return (t.exit_t || lastT) >= cs[0][0]; });
    tr.forEach(function (t) { [t.entry, t.stop].forEach(function (v) { if (v == null) return; if (v < lo) lo = v; if (v > hi) hi = v; }); });
    var pd = (hi - lo) * 0.06 || P.pip * 10; lo -= pd; hi += pd;
    var cw = W - m.l - m.r, ch = H - m.t - m.b, step = cw / Math.max(n, 1), dec = P.decimals - (P.decimals > 3 ? 1 : 0);
    function X(i) { return m.l + step * (i + 0.5); }
    function Y(v) { return m.t + ch * (1 - (v - lo) / (hi - lo)); }
    function xt(t) { var i = indexAtOrBefore(cs, t); if (i < 0) return null; var span = i + 1 < n ? cs[i + 1][0] - cs[i][0] : 3600; return X(i) + step * Math.min(1, (t - cs[i][0]) / Math.max(span, 1)); }
    view = { cs: cs, X: X, step: step, m: m, W: W, H: H, P: P };
    var ts = niceStep(hi - lo, 5);
    for (var v = Math.ceil(lo / ts) * ts; v <= hi; v += ts) {
      host.appendChild(svg("line", { "class": "grid", x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }));
      host.appendChild(svg("text", { x: W - m.r + 5, y: Y(v) + 4 }, v.toFixed(dec)));
    }
    var prevDay = null, lastLabelX = -99;
    cs.forEach(function (c, i) {
      var d = Math.floor(c[0] / 86400);
      if (prevDay !== null && d !== prevDay) {
        var x = X(i) - step / 2;
        host.appendChild(svg("line", { "class": "grid", x1: x, x2: x, y1: m.t, y2: H - m.b, "stroke-dasharray": "2 4" }));
        if (x - lastLabelX > 48) { host.appendChild(svg("text", { x: x + 3, y: H - 7 }, fmtDay(c[0]))); lastLabelX = x; }
      }
      prevDay = d;
    });
    tr.forEach(function (t) {
      var x1 = xt(t.entry_t), x2 = xt(t.exit_t || lastT); if (x1 === null) x1 = m.l; if (x2 === null) return;
      if (t.stop == null) return;
      host.appendChild(svg("rect", { x: x1, y: Math.min(Y(t.entry), Y(t.stop)), width: Math.max(2, x2 - x1), height: Math.abs(Y(t.stop) - Y(t.entry)), fill: "var(--band)" }));
      host.appendChild(svg("line", { x1: x1, x2: x2, y1: Y(t.stop), y2: Y(t.stop), stroke: "var(--down)", "stroke-width": 1.2, "stroke-dasharray": "5 4" }));
    });
    var bw = Math.max(1.6, Math.min(14, step * 0.62));
    cs.forEach(function (c, i) {
      var up = c[4] >= c[1], col = up ? "var(--up)" : "var(--down)", x = X(i);
      host.appendChild(svg("line", { x1: x, x2: x, y1: Y(c[2]), y2: Y(c[3]), stroke: col, "stroke-width": 1 }));
      host.appendChild(svg("rect", { x: x - bw / 2, y: Y(Math.max(c[1], c[4])), width: bw, height: Math.max(1, Math.abs(Y(c[1]) - Y(c[4]))), fill: up ? "var(--panel)" : col, stroke: col, "stroke-width": 1.2, rx: 1 }));
    });
    tr.forEach(function (t) {
      var x1 = xt(t.entry_t), x2 = xt(t.exit_t || lastT), endV = t.open ? (t.last != null ? t.last : cs[n - 1][4]) : t.exit;
      if (x1 !== null && x2 !== null) host.appendChild(svg("line", { x1: x1, x2: x2, y1: Y(t.entry), y2: Y(endV), stroke: "var(--accent)", "stroke-width": 1.8 }));
      if (x1 !== null) { var y = Y(t.entry), s = 6, d = t.dir === 1 ? [x1, y - s * 1.2, x1 - s, y + s * .6, x1 + s, y + s * .6] : [x1, y + s * 1.2, x1 - s, y - s * .6, x1 + s, y - s * .6]; host.appendChild(svg("polygon", { points: d.join(","), fill: "var(--accent)", stroke: "var(--panel)", "stroke-width": 1.5 })); }
      if (!t.open && x2 !== null) { var yy = Y(t.exit), q = 5; host.appendChild(svg("path", { d: "M" + (x2 - q) + "," + (yy - q) + "L" + (x2 + q) + "," + (yy + q) + "M" + (x2 - q) + "," + (yy + q) + "L" + (x2 + q) + "," + (yy - q), stroke: "var(--ink)", "stroke-width": 2.2, "stroke-linecap": "round" })); }
      if (x2 !== null && t.r != null) { var lab = (t.open ? "open " : "") + sgn(t.r, 1) + "R", flip = x2 + 8 + lab.length * 7 > W - m.r; host.appendChild(svg("text", { x: flip ? x2 - 8 : x2 + 8, y: Math.max(m.t + 10, Y(endV) - 9), "text-anchor": flip ? "end" : "start", style: "fill:var(--ink);font-weight:600" }, lab)); }
    });
    P.markers.forEach(function (mk) {
      var x = xt(mk.t); if (x === null || mk.t < cs[0][0]) return; var y = Y(mk.price);
      host.appendChild(svg("path", { d: "M" + x + "," + (y - 5) + "L" + (x + 5) + "," + y + "L" + x + "," + (y + 5) + "L" + (x - 5) + "," + y + "Z", fill: "none", stroke: "var(--accent)", "stroke-width": 1.5 }));
    });
    var lastC = cs[n - 1][4];
    host.appendChild(svg("line", { x1: m.l, x2: W - m.r, y1: Y(lastC), y2: Y(lastC), stroke: "var(--ink-3)", "stroke-width": 1, "stroke-dasharray": "1 3" }));
    host.appendChild(svg("rect", { x: W - m.r + 1, y: Y(lastC) - 9, width: m.r - 2, height: 18, rx: 2, fill: "var(--plate)" }));
    host.appendChild(svg("text", { x: W - m.r + 5, y: Y(lastC) + 4, style: "fill:var(--plate-ink);font-weight:600" }, lastC.toFixed(dec)));
    view.cross = svg("line", { y1: m.t, y2: H - m.b, stroke: "var(--ink-3)", "stroke-width": 1, visibility: "hidden" }); host.appendChild(view.cross);
    $("priceNow").textContent = fx(state.pair, lastC);
    $("priceSub").textContent = pairName(state.pair) + ", " + sgn((lastC - cs[0][1]) / P.pip, 1) + " pips over this view. Last candle " + fmtTime(cs[n - 1][0]) + " UTC.";
    showReadout(state.idx == null ? n - 1 : state.idx, state.idx != null);
  }

  function showReadout(i, active) {
    var P = view.P, c = view.cs[i], r = $("readout"); clear(r); if (!c) return;
    var line = el("div"); function b(t) { return el("b", null, t); }
    line.appendChild(document.createTextNode(fmtTime(c[0]) + " UTC.  Open ")); line.appendChild(b(fx(state.pair, c[1])));
    line.appendChild(document.createTextNode("  High ")); line.appendChild(b(fx(state.pair, c[2])));
    line.appendChild(document.createTextNode("  Low ")); line.appendChild(b(fx(state.pair, c[3])));
    line.appendChild(document.createTextNode("  Close ")); line.appendChild(b(fx(state.pair, c[4]))); r.appendChild(line);
    var t0 = c[0], t1 = c[0] + 3600, notes = [];
    P.trades.forEach(function (t) {
      var side = t.dir === 1 ? "long" : "short";
      if (t.entry_t >= t0 && t.entry_t < t1) notes.push("Paper " + side + " opened at " + fx(state.pair, t.entry) + (t.stop != null ? ", stop " + fx(state.pair, t.stop) : ", no stop"));
      if (!t.open && t.exit_t >= t0 && t.exit_t < t1) notes.push("Paper " + side + " closed at " + fx(state.pair, t.exit) + " (" + t.exit_reason + "), " + sgn(t.r, 2) + " R");
    });
    P.markers.forEach(function (mk) { if (mk.t >= t0 && mk.t < t1) notes.push("Signal " + (mk.dir === 1 ? "up" : "down") + ": " + (mk.why === "repeat" ? "already in a trade, no change" : "no trade (" + mk.why + ")")); });
    if (notes.length) r.appendChild(el("div", null, notes.join(". "))); else if (!active) r.appendChild(el("div", null, "Tap the chart to read a candle."));
  }

  function bindChart() {
    var host = $("chart");
    function at(ev) {
      if (!view) return; var rect = host.getBoundingClientRect(), x = (ev.clientX - rect.left) * (view.W / rect.width);
      var i = Math.max(0, Math.min(view.cs.length - 1, Math.round((x - view.m.l) / view.step - 0.5)));
      state.idx = i; view.cross.setAttribute("x1", view.X(i)); view.cross.setAttribute("x2", view.X(i)); view.cross.setAttribute("visibility", "visible"); showReadout(i, true);
    }
    host.addEventListener("pointermove", at); host.addEventListener("pointerdown", at);
    host.addEventListener("pointerleave", function (ev) { if (ev.pointerType === "mouse" && view) { state.idx = null; view.cross.setAttribute("visibility", "hidden"); showReadout(view.cs.length - 1, false); } });
  }

  function drawLegend() {
    var l = $("legend"); clear(l);
    function item(inner, text) { var s = el("span"); var g = svg("svg", { viewBox: "0 0 14 14" }); g.innerHTML = inner; s.appendChild(g); s.appendChild(document.createTextNode(text)); l.appendChild(s); }
    item('<rect x="3" y="3" width="8" height="8" fill="var(--panel)" stroke="var(--up)" stroke-width="1.5"/>', "Price rose");
    item('<rect x="3" y="3" width="8" height="8" fill="var(--down)" stroke="var(--down)" stroke-width="1.5"/>', "Price fell");
    item('<polygon points="7,2 2,11 12,11" fill="var(--accent)"/>', "Paper long in");
    item('<polygon points="7,12 2,3 12,3" fill="var(--accent)"/>', "Paper short in");
    item('<path d="M3 3L11 11M3 11L11 3" stroke="var(--ink)" stroke-width="2"/>', "Paper exit");
    item('<line x1="1" x2="13" y1="7" y2="7" stroke="var(--down)" stroke-dasharray="3 2"/>', "Stop");
    item('<path d="M7 2L12 7L7 12L2 7Z" fill="none" stroke="var(--accent)" stroke-width="1.5"/>', "Repeat signal");
  }

  function facts(box, pairs) { var g = el("div", "facts"); pairs.forEach(function (x) { var d = el("div"); d.appendChild(el("span", null, x[0])); d.appendChild(el("b", null, x[1])); g.appendChild(d); }); box.appendChild(g); }

  function drawPosition() {
    var P = pairView(state.pair), box = $("position"); clear(box);
    var opens = P.trades.filter(function (t) { return t.open; });
    if (!opens.length) { box.appendChild(el("p", "none", "No open paper trade on " + pairName(state.pair) + " in this book. It is " + waitText() + ".")); return; }
    opens.forEach(function (open) {
      var w = el("div", "opn");
      facts(w, [["Side", open.dir === 1 ? "Long, up" : "Short, down"], ["Opened", fmtTime(open.entry_t)], ["Entry", fx(state.pair, open.entry)], ["Stop", open.stop != null ? fx(state.pair, open.stop) : "None"],
        ["Latest price", open.last != null ? fx(state.pair, open.last) : "–"], ["Result so far", open.r != null ? sgn(open.r, 2) + " R" : "–"], ["Closes by", fmtTime(open.entry_t + (open.hold_h || 24) * 3600)]]);
      w.appendChild(el("p", "sub", "Why: " + (open.reason || "no reason recorded")));
      box.appendChild(w);
    });
  }

  function tradeRow(t, withPair) {
    var row = el("div", "row"), a = el("div", "l1"), left = el("span");
    left.appendChild(el("span", "side", (withPair ? pairName(t.pair) + " " : "") + (t.dir === 1 ? "Long" : "Short")));
    left.appendChild(el("span", "meta", "  " + fmtTime(t.entry_t))); a.appendChild(left);
    a.appendChild(el("span", "num side", t.r != null ? sgn(t.r, 2) + " R" : ""));
    row.appendChild(a);
    var end = t.open ? "still open, closes by " + fmtTime(t.entry_t + (t.hold_h || 24) * 3600) : fx(t.pair, t.exit) + ", " + t.exit_reason;
    row.appendChild(el("div", "l2 num", fx(t.pair, t.entry) + " to " + end + (t.pips != null ? ". " + sgn(t.pips, 1) + " pips" : "") +
      (t.r != null && t.cost_r != null ? ". After the spread about " + sgn(t.r - t.cost_r, 2) + " R" : "") +
      (t.best_r != null ? ". At best " + sgn(t.best_r, 1) + " R, at worst " + sgn(t.worst_r, 1) + " R" : "") +
      (t.carry_r != null ? ". Interest so far about " + sgn(t.carry_r, 2) + " R" : "")));
    return row;
  }
  function allTrades() { var out = []; Object.keys(DATA.pairs).forEach(function (p) { bookTrades(p).forEach(function (t) { var c = {}; for (var k in t) c[k] = t[k]; c.pair = p; out.push(c); }); }); return out.sort(function (a, b) { return b.entry_t - a.entry_t; }); }

  function drawPairTrades() {
    var box = $("pairTrades"); clear(box);
    var list = allTrades().filter(function (t) { return t.pair === state.pair; }).slice(0, 12);
    if (!list.length) { var k = state.book; box.appendChild(el("p", "empty", "None yet in this book. A trade appears here when " + (k === "news" ? "a news check gives this pair a signal." : k === "positioning" ? "a Friday report gives this pair a direction." : "its rule triggers on this pair."))); return; }
    list.forEach(function (t) { box.appendChild(tradeRow(t, false)); });
  }

  // ----- news agent screen -----
  function gauge(cur, v) {
    var g = el("div", "gauge"); g.appendChild(el("span", "cur", cur)); var tk = el("div", "track"); tk.setAttribute("aria-hidden", "true");
    if (v) { var i = el("i", v > 0 ? "pos" : "neg"); i.style.width = (Math.abs(v) / 2 * 50) + "%"; tk.appendChild(i); }
    g.appendChild(tk); g.appendChild(el("span", "val", v ? sgn(v, 0) : "0")); return g;
  }
  function drawNews() {
    var box = $("latest"); clear(box);
    var run = DATA.runs[0];
    if (!run) { box.appendChild(el("p", "none", "No checks have run yet.")); }
    else {
      box.appendChild(el("p", "sub", "Check at " + fmtTime(run.t) + " UTC (" + ago(run.t) + "). " + (run.status === "ok" ? "Scores run from −2, bearish, to +2, bullish." : "")));
      if (run.status === "ok") { var gs = el("div", "gauges"); CURS.forEach(function (c) { gs.appendChild(gauge(c, run.scores[c])); }); box.appendChild(gs); box.appendChild(el("p", "none", run.reason || "")); }
      else box.appendChild(el("p", "none", "This check failed: " + (run.errors || "unknown problem") + ". The next one tries again."));
    }
    var nx = nextSlot(); box.appendChild(el("p", "sub", nx ? "Next check is due around " + fmtTime(nx) + " UTC. GitHub can start it late or skip it." : ""));

    var fb = $("feeds"); clear(fb);
    var feeds = (DATA.runs.filter(function (r) { return r.status === "ok" || Object.keys(r.feeds || {}).length; })[0] || { feeds: {} }).feeds;
    var names = Object.keys(feeds);
    if (!names.length) fb.appendChild(el("p", "empty", "No source report yet."));
    names.forEach(function (n) { var d = el("div"); d.appendChild(el("span", null, n)); var ok = feeds[n] >= 0; var s = el("span", "tag " + (ok ? "ok" : "bad"), ok ? "OK, " + feeds[n] + " items" : "Failed"); d.appendChild(s); fb.appendChild(d); });

    var rb = $("runs"); clear(rb);
    if (!DATA.runs.length) rb.appendChild(el("p", "empty", "No checks logged yet."));
    DATA.runs.slice(0, 12).forEach(function (r) {
      var row = el("div", "row"), a = el("div", "l1"), left = el("span"); left.appendChild(el("span", "num", fmtTime(r.t)));
      left.appendChild(el("span", "tag " + (r.status === "ok" ? "ok" : "bad"), r.status === "ok" ? (r.signal ? "signal" : "quiet") : "error")); a.appendChild(left);
      var sc = el("span"), any = false; CURS.forEach(function (c) { if (r.scores[c]) { any = true; sc.appendChild(el("span", "sc", c + " " + sgn(r.scores[c], 0))); } });
      if (!any && r.status === "ok") sc.appendChild(el("span", "meta", "all 0")); a.appendChild(sc); row.appendChild(a);
      row.appendChild(el("div", "l2", r.status === "ok" ? (r.reason || "") + (r.n_new !== "" ? " (" + r.n_new + " new items)" : "") : "Problem: " + (r.errors || "unknown")));
      rb.appendChild(row);
    });

    var hb = $("headlines"); clear(hb);
    var hs = DATA.headlines || [];
    if (!hs.length) hb.appendChild(el("p", "empty", "No headlines scored yet. They appear after the first check that finds new news."));
    hs.slice(0, 20).forEach(function (h) {
      var row = el("div", "row"), t = el("div", "l2");
      if (h.link && h.link.indexOf("https://") === 0) { var a = el("a", null, h.title); a.href = h.link; a.target = "_blank"; a.rel = "noopener noreferrer"; t.appendChild(a); } else t.textContent = h.title;
      row.appendChild(t); row.appendChild(el("div", "meta", h.source + ", published " + fmtTime(h.t) + " UTC")); hb.appendChild(row);
    });
  }

  // ----- trade agent screen -----
  function drawTradeAgent() {
    var b = bookMeta(state.book), info = $("bookInfo"); clear(info);
    var hd = el("p", "none"); bookHead(hd); info.appendChild(hd);
    var line = "Paper trades so far: " + b.count + " (" + b.open + " open, " + b.closed + " closed).";
    if (b.total_r != null) line += " Total " + sgn(b.total_r, 1) + " R with " + b.wins + " winners out of " + b.closed + ", before costs." + (b.kind === "test" ? " The written test decides, not this number." : " Remember this book has no proven edge.");
    else line += " Totals and win rate stay hidden until " + b.needed_closed + " are closed, so an early streak does not mislead. Each trade is still listed.";
    info.appendChild(el("p", "sub", line));
    var rl = $("rulesList"); clear(rl); (b.rules || []).forEach(function (r) { rl.appendChild(el("li", null, r)); });
    var all = allTrades(), open = all.filter(function (t) { return t.open; }), closed = all.filter(function (t) { return !t.open; });
    var ob = $("openNow"); clear(ob);
    if (!open.length) ob.appendChild(el("p", "empty", "Nothing open in this book. It is " + waitText() + ".")); open.forEach(function (t) { ob.appendChild(tradeRow(t, true)); });
    var cb = $("closedAll"); clear(cb);
    if (!closed.length) cb.appendChild(el("p", "empty", "No closed paper trades yet.")); closed.slice(0, 20).forEach(function (t) { cb.appendChild(tradeRow(t, true)); });
    drawPractice();
    drawShadow();
  }

  // ----- test screen -----
  // ----- what a money account would do (order agent) -----
  function money(v) { return "\u00a3" + Number(v).toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function pct(v) { return (Math.round(v * 1000) / 10) + "%"; }
  function shadowData() { return DATA.shadow || { mode: "off", rows: [], limits: {}, error: "This page was made before the order agent existed." }; }
  // What really happened to a planned trade: [badge, extra class, note]. Display only.
  function shadowStatus(r, sh) {
    var tag = r.book + ":" + r.pair + ":" + r.entry_t, orders = sh.orders || [], open = (sh.practice || {}).open || [];
    if (r.decision === "off") return ["Off", "", ""];
    if (r.decision !== "hold") return ["Would skip", "", ""];
    if (sh.mode === "practice") {
      if (open.some(function (o) { return o.tag === tag; })) return ["Holding", " ok", "Open on the practice account now."];
      if (orders.indexOf("too late to join " + tag) >= 0) return ["Missed", "", "The bot ran more than " + ((sh.limits || {}).max_join_hours || 4) + " hours after this paper trade began, so the agent stayed out rather than chase a late price."];
    }
    return ["Would hold", " ok", ""];
  } // end shadowStatus
  function drawShadow() {
    var sh = shadowData(), L = sh.limits || {}, info = $("shadowInfo"); clear(info);
    var head = el("p", "none"), practice = sh.mode === "practice";
    head.appendChild(el("b", null, practice ? "Practice orders" : "Shadow mode"));
    head.appendChild(el("span", "tag", practice ? "Pretend money" : "No orders"));
    head.appendChild(document.createTextNode(practice ? " It places orders on the practice account only." : " It works out what it would do with money, but places no orders."));
    info.appendChild(head);
    if (L.account_gbp) info.appendChild(el("p", "sub", "Sized for a pretend " + money(L.account_gbp).replace(".00", "") + " account, risking " + pct(L.risk_per_trade) + " (" + money(L.account_gbp * L.risk_per_trade) + ") a trade. It only follows the two test books."));
    if (sh.error) info.appendChild(el("p", "sub", "On the last run it could not work this out: " + sh.error));
    else if (sh.priced_at) info.appendChild(el("p", "sub", "Live prices from " + fmtTime(sh.priced_at) + "." + (sh.kill ? " The off switch is on." : "")));
    var box = $("shadowRows"); clear(box);
    if (!sh.rows.length && !sh.error) box.appendChild(el("p", "empty", "No open trades in the test books, so it would hold nothing."));
    sh.rows.forEach(function (r) {
      var row = el("div", "row"), a = el("div", "l1"), left = el("span");
      left.appendChild(el("span", "side", pairName(r.pair) + " " + (r.dir === 1 ? "Long" : "Short")));
      left.appendChild(el("span", "meta", "  " + bookMeta(r.book).label + " book")); a.appendChild(left);
      var st = shadowStatus(r, sh);
      a.appendChild(el("span", "tag" + st[1], st[0]));
      row.appendChild(a);
      row.appendChild(el("div", "l2", r.units.toLocaleString("en-GB") + " units. " + (r.stop_kind === "stop" ? "Stop " : "Safety stop ") + fx(r.pair, r.stop) + ", " + r.stop_pips + " pips from the entry, risking " + money(r.risk_gbp) +
        ". Spread " + r.spread_pips + " pips, costing " + (r.spread_r != null ? r.spread_r.toFixed(2) : "\u2013") + " R. Margin " + money(r.margin_gbp) + "."));
      if (r.why) row.appendChild(el("div", "l2", r.why));
      if (st[2]) row.appendChild(el("div", "l2", st[2]));
      box.appendChild(row);
    });
    var ll = $("limitsList"); clear(ll);
    if (!L.account_gbp) return;
    ["Risk at most " + pct(L.risk_per_trade) + " of the account on one trade.",
     "At most " + L.max_open + " positions at once, one per pair, and at most " + pct(L.max_total_risk) + " of the account at risk in total.",
     "Skip a trade when the spread is more than " + pct(L.max_spread_share) + " of the distance to the stop.",
     "Every position has a stop. Positioning trades get a safety stop " + L.safety_stop_atr + " average daily ranges away.",
     "Never tie up more than half the account in margin. UK rules allow up to " + L.leverage + " to 1 on major pairs.",
     "With orders on: no new trades for the rest of the day after a " + pct(L.daily_loss_limit) + " loss, and never join a signal more than " + L.max_join_hours + " hours late.",
     "At most " + L.max_same_currency + " trades betting on the same currency going the same way, so one currency can't sink everything.",
     "No new trades " + L.news_blackout_min + " minutes either side of big scheduled news for either currency.",
     "If its own trades ever lose " + pct(L.max_drawdown) + " of the account in total, it stops opening trades until you say otherwise.",
     "At most " + L.max_orders_per_run + " new trades in one run and " + L.max_orders_per_day + " in a day, so a fault can't fire off a flood of orders.",
     "No new trades from Friday " + L.weekend_pause_from + ":00 GMT until the market reopens, because weekend gaps can jump straight past a stop.",
     "Any of its trades found without a stop is closed straight away.",
     "Off switch: adding a file called STOP_TRADING to the repository stops it holding anything."
    ].forEach(function (x) { ll.appendChild(el("li", null, x)); });
  }
  function cash(v, cur) { var sym = { GBP: "\u00a3", USD: "$", EUR: "\u20ac" }[cur]; var n = Math.abs(v).toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); return (v < 0 ? "\u2212" : "") + (sym ? sym + n : n + " " + (cur || "")); }
  function signedCash(v, cur) { return (v > 0 ? "+" : "") + cash(v, cur); }
  // The note at the top of the Trade agent screen, worded for the agent's mode. Display only.
  function agentNoteText(mode) {
    if (mode === "practice") return "Practice mode. The agent copies the News and Positioning books onto the broker's practice account, with pretend money (about \u00a35 risk a trade). No real money and no live account.";
    return "Preview. This agent only works out paper trades. It is not connected to any account and cannot place an order. A real one gets built only if a signal passes its written test.";
  } // end agentNoteText
  function drawPractice() {
    $("agentNote").textContent = agentNoteText(shadowData().mode);
    var sh = shadowData(), pr = sh.practice, blk = $("practiceBlock");
    blk.hidden = !(sh.mode === "practice");
    blk.style.display = blk.hidden ? "none" : "";
    if (blk.hidden) return;
    var info = $("practiceInfo"); clear(info);
    if (!pr) { info.appendChild(el("p", "none", "The practice account could not be read on the last run." + (sh.error ? " " + sh.error : ""))); clear($("practiceRows")); return; }
    var cur = pr.currency;
    facts(info, [["Closed trades result", signedCash(pr.realised || 0, cur)], ["Open trades now", signedCash(pr.unrealised, cur)], ["Open trades", pr.open.length], ["Closed trades", pr.closed_count]]);
    info.appendChild(el("p", "sub", "Pretend money on the OANDA practice account. The agent copies the two test books with real fills and spreads, risking about " + money(5) + " a trade. These are its own trades only. A few days of results mean very little either way."));
    var ps = sh.pauses || [];
    var safe = el("p", "sub"); safe.appendChild(el("span", "tag" + (ps.length ? " bad" : " ok"), ps.length ? "Paused" : "All clear"));
    safe.appendChild(document.createTextNode(" " + (ps.length ? ps.join(". ") + "." : "No safety limit is stopping new trades.")));
    info.appendChild(safe);
    if (pr.avg_slip_pips != null) info.appendChild(el("p", "sub", slipText(pr.avg_slip_pips, pr.slip_count)));
    (sh.orders || []).filter(function (x) { return /error|rejected|could not|limit|waiting/.test(x); }).forEach(function (x) { info.appendChild(el("p", "sub", "Last run: " + x)); });
    var ev = sh.events || [];
    if (ev.length || sh.calendar_error) {
      var nb = el("div", "news-ahead"); nb.appendChild(el("p", "sub", sh.calendar_error ? "The news calendar could not be read, so the news pause is off for now." : "Big news coming up. No new practice trades on these currencies 30 minutes either side:"));
      ev.slice(0, 6).forEach(function (e) { nb.appendChild(el("p", "sub", fmtTime(e.t) + "  " + e.cur + "  " + e.title)); });
      info.appendChild(nb);
    }
    var box = $("practiceRows"); clear(box);
    function line(pair, units, book, when, right, detail) {
      var row = el("div", "row"), a = el("div", "l1"), left = el("span");
      left.appendChild(el("span", "side", pairName(pair) + " " + (units > 0 ? "Long" : "Short")));
      left.appendChild(el("span", "meta", "  " + bookMeta(book).label + " book")); a.appendChild(left);
      a.appendChild(el("span", "num side", right)); row.appendChild(a); row.appendChild(el("div", "l2", detail)); box.appendChild(row);
    }
    if (!pr.open.length && !pr.closed.length) box.appendChild(el("p", "empty", "No practice trades yet. One opens when a test book opens a paper trade and the agent sees it within 4 hours."));
    function when(iso) { var e = Date.parse(iso + "Z") / 1000; return isNaN(e) ? iso.replace("T", " ") : fmtTime(e); }
    function slip(t) { return t.slip_pips != null ? " Filled " + Math.abs(t.slip_pips) + " pips " + (t.slip_pips > 0 ? "worse" : "better") + " than quoted, " + Math.abs(t.late_pips) + " pips " + (t.late_pips > 0 ? "worse" : "better") + " than the paper entry." : ""; }
    pr.open.forEach(function (t) { line(t.pair, t.units, t.book, t.opened, signedCash(t.upl, cur), Math.abs(t.units).toLocaleString("en-GB") + " units at " + fx(t.pair, t.price) + ", opened " + when(t.opened) + ". Still open." + slip(t)); });
    pr.closed.forEach(function (t) { line(t.pair, t.units, t.book, t.closed, signedCash(t.pl, cur), Math.abs(t.units).toLocaleString("en-GB") + " units, " + fx(t.pair, t.price) + " to " + fx(t.pair, t.close) + ", closed " + when(t.closed) + "." + slip(t)); });
  }
  function drawReady() {
    var p = DATA.progress, pp = DATA.positioning || { weeks: 0, needed: 26 }, sh = shadowData(), box = $("ready"); clear(box);
    var running = (sh.mode === "shadow" || sh.mode === "practice") && !sh.error && sh.priced_at;
    [["News test passed", false, "Not reviewed yet. " + p.signal_runs_24h_old + " of 50 signal checks so far. Review by 4 June 2027."],
     ["Positioning test passed", false, "Not reviewed yet. " + pp.weeks + " of " + pp.needed + " Friday reports so far. Review by 31 July 2027."],
     ["Order agent working out sizes and real spreads", running, running ? (sh.mode === "practice" ? "Running every check, placing practice orders with pretend money only." : "Running every check, with no orders.") : "Not running right now." + (sh.error ? " " + sh.error : "")],
     ["At least 4 weeks of orders on the practice account", false, sh.mode === "practice" ? "Started, with pretend money." : "Not started. Only after a test passes and you say yes."],
     ["A private repository with its own passwords", false, "Not started. The steps are written down in LIVE_SETUP.md."],
     ["Your go-ahead, with a small first stake", false, "Your decision, and it comes last."]
    ].forEach(function (x) {
      var row = el("div", "row"), a = el("div", "l1");
      a.appendChild(el("span", "side", x[0]));
      a.appendChild(el("span", "tag" + (x[1] ? " ok" : ""), x[1] ? "Done" : "Not yet"));
      row.appendChild(a); row.appendChild(el("div", "l2", x[2])); box.appendChild(row);
    });
  }

  function drawTest() {
    drawReady();
    var p = DATA.progress, box = $("progress"); clear(box);
    facts(box, [["Checks run", p.runs], ["Failed checks", p.errors], ["Signal checks", p.signal_runs], ["Open paper trades", p.open_trades]]);
    box.appendChild(el("p", "sub", "Signal checks old enough to score: " + p.signal_runs_24h_old + " of the 50 needed."));
    var m = el("div", "meter"), i = el("i"); i.style.width = Math.min(100, Math.round(100 * p.signal_runs_24h_old / 50)) + "%"; m.appendChild(i); box.appendChild(m);
    if (p.total_r != null) box.appendChild(el("p", "sub", "Closed paper trades: " + p.closed_trades + ". Total " + sgn(p.total_r, 1) + " R with " + p.wins + " winners, before costs. The written test decides, not this number."));
    else box.appendChild(el("p", "sub", "Closed paper trades: " + p.closed_trades + " of " + p.needed_closed + ". Totals and win rate stay hidden until then so an early lucky or unlucky streak does not mislead. Each trade is still listed."));
    var pp = DATA.positioning || { weeks: 0, errors: 0, needed: 26, last_report: "" }, pb = $("posProgress"); clear(pb);
    facts(pb, [["Reports logged", pp.weeks], ["Failed checks", pp.errors], ["Latest report", reportDateText(pp.last_report)]]);
    pb.appendChild(el("p", "sub", "Reports logged: " + pp.weeks + " of the " + pp.needed + " needed. A report is scored once it is 7 days old."));
    pb.appendChild(el("p", "sub", "The regulator now publishes twice a week. Only the Friday report counts, compared with the Friday before, so expect about one a week."));
    var pl = positioningLateNote(pp.last_report, nowS()); if (pl) pb.appendChild(el("p", "sub", pl));
    var pm = el("div", "meter"), pi = el("i"); pi.style.width = Math.min(100, Math.round(100 * pp.weeks / pp.needed)) + "%"; pm.appendChild(pi); pb.appendChild(pm);
    pb.appendChild(el("p", "sub", "Results stay hidden until the review, so an early streak does not mislead."));
    var ib = $("install"); clear(ib);
    var standalone = (window.matchMedia && matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone;
    ib.textContent = standalone ? "You are using it as an app already." : "On iPhone, open this page in Safari, tap Share, then Add to Home Screen. On Android, open it in Chrome, tap the menu, then Add to Home screen or Install app.";
  }

  function drawCharts() { drawPairs(); drawLegend(); drawChart(); drawPosition(); drawPairTrades(); }
  function drawAll() { fixBook(); drawBooks(); drawBanner(); drawLamps(); drawCharts(); drawNews(); drawTradeAgent(); drawTest(); drawTabbar(); }

  $("file").addEventListener("change", function (ev) {
    var f = ev.target.files && ev.target.files[0]; if (!f) return; var rd = new FileReader();
    rd.onload = function () { try { var d = JSON.parse(rd.result); if (!d.pairs || !d.progress) throw new Error("not a chart_data.json file"); DATA = d; if (!DATA.pairs[state.pair]) state.pair = Object.keys(DATA.pairs)[0]; state.idx = null; drawAll(); } catch (e) { var b = $("banner"); b.hidden = false; b.textContent = "Could not read that file: " + e.message; } };
    rd.readAsText(f);
  });

  if (!DATA) { var bn = $("banner"); bn.hidden = false; bn.textContent = "No data in this page yet. Open a chart_data.json file on the Test screen."; }
  else { if (!DATA.pairs[state.pair]) state.pair = Object.keys(DATA.pairs)[0]; }
  bindChart();
  if (DATA) drawAll();
  window.addEventListener("hashchange", function () { go(fromHash()); });
  go(fromHash());
  var rt; window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(drawChart, 120); });
  if ("serviceWorker" in navigator && location.protocol === "https:") { navigator.serviceWorker.register("sw.js").catch(function () {}); }
})();
</script>
"""

if __name__ == "__main__":
    main()
