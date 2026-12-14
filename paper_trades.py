"""
Paper trades and chart page (runs on GitHub Actions after the news logger).

THIS SCRIPT PLACES NO ORDERS. It never sends anything to OANDA except requests for
price history. Every "trade" it shows is hypothetical: it is worked out afterwards from
the news signal log and the real price history on the OANDA practice server.

What it does each run:
  1. Reads news_signal_log_v2.csv (written by news_signal.py).
  2. Downloads hourly and daily price history for the four pairs (practice server).
  3. Replays the paper-trading rules over the signal log (rules below).
  4. Writes paper_trades.csv, chart_data.json and dashboard.html.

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

Secrets (GitHub repository secrets): OANDA_TOKEN, OANDA_ACCOUNT_ID (practice account).
"""
import csv
import datetime as dt
import json
import os
import sys

import requests

OANDA_BASE = "https://api-fxpractice.oanda.com/v3"  # practice server only
SIGNAL_LOG = "news_signal_log_v2.csv"
TRADES_CSV = "paper_trades.csv"
DATA_JSON = "chart_data.json"
DASHBOARD = "dashboard.html"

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
H1_COUNT = 500          # about three weeks of hourly candles
D1_COUNT = 40
SHOW_HOURS = 24 * 14    # how many hours of candles the page can show
RUNS_SHOWN = 40
HTTP_TIMEOUT = 20
MIN_CLOSED_FOR_TOTALS = 50

TRADE_FIELDS = ["pair", "direction", "entry_time_utc", "entry_price", "stop_price",
                "exit_time_utc", "exit_price", "exit_reason", "result_R", "result_pips", "status"]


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

def get_candles(pair, granularity, count):
    r = requests.get(
        f"{OANDA_BASE}/instruments/{pair}/candles",
        headers={"Authorization": f"Bearer {need('OANDA_TOKEN')}"},
        params={"granularity": granularity, "count": count, "price": "M"},
        timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()
    out = []
    for c in r.json()["candles"]:
        m = c["mid"]
        out.append({
            "t": parse_time(c["time"]),
            "o": float(m["o"]), "h": float(m["h"]), "l": float(m["l"]), "c": float(m["c"]),
            "done": bool(c.get("complete", True)),
        })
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

def finish(trade, when, price, reason):
    trade["exit_t"], trade["exit"], trade["exit_reason"], trade["open"] = when, price, reason, False
    move = (price - trade["entry"]) * trade["dir"]
    trade["r"] = move / trade["risk"]
    trade["pips"] = move / PIP[trade["pair"]]


def advance(trade, candles, until):
    """Walk the open trade forward through candles up to `until`. Closes it if stop or 24h is reached."""
    exit_time = trade["entry_t"] + HOLD
    for c in candles:
        if c["t"] <= trade["checked"]:
            continue
        if c["t"] >= exit_time and c["t"] <= until:
            finish(trade, c["t"], c["o"], "24h")
            return
        if c["t"] + HOUR > until:
            break
        stop = trade["stop"]
        if trade["dir"] == 1 and c["l"] <= stop:
            finish(trade, c["t"], min(c["o"], stop), "stop")
            return
        if trade["dir"] == -1 and c["h"] >= stop:
            finish(trade, c["t"], max(c["o"], stop), "stop")
            return
        trade["checked"] = c["t"]


def simulate(pair, signals, candles, daily, now):
    """Returns (trades, markers). markers are signals that did not open a trade."""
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
        risk = atr * STOP_ATR_MULT
        cur = {
            "pair": pair, "dir": s["dir"], "entry_t": s["t"], "entry": s["price"],
            "risk": risk, "stop": s["price"] - s["dir"] * risk,
            "open": True, "checked": s["t"], "scores": s["scores"], "reason": s["reason"],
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


# ---------- output ----------

def rnd(pair, x):
    return round(x, DECIMALS[pair])


def trade_json(pair, tr):
    return {
        "dir": tr["dir"], "entry_t": epoch(tr["entry_t"]), "entry": rnd(pair, tr["entry"]),
        "stop": rnd(pair, tr["stop"]), "open": tr["open"],
        "exit_t": epoch(tr["exit_t"]) if not tr["open"] else None,
        "exit": rnd(pair, tr["exit"]) if not tr["open"] else None,
        "exit_reason": tr.get("exit_reason", ""),
        "last": rnd(pair, tr["last"]) if tr["open"] and "last" in tr else None,
        "r": round(tr["r"], 2) if "r" in tr else None,
        "pips": round(tr["pips"], 1) if "pips" in tr else None,
        "scores": tr["scores"], "reason": tr["reason"],
    }


def build_data(rows, per_pair, now, sample=False):
    runs = []
    for row in reversed(rows[-RUNS_SHOWN:]):
        runs.append({
            "t": epoch(row["_t"]), "status": row.get("status", ""),
            "scores": {c: score(row, c) for c in ("USD", "EUR", "GBP", "JPY", "AUD")},
            "reason": row.get("reason", ""), "n_new": row.get("n_new", ""),
            "signal": is_signal_run(row), "errors": row.get("errors", ""),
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
        "rules": {"hold_hours": 24, "stop": f"{STOP_ATR_MULT:g} x 14-day average daily range"},
    }


def write_trades_csv(path, per_pair):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
        w.writeheader()
        for pair, p in per_pair.items():
            for t in p["trades"]:
                w.writerow({
                    "pair": pair, "direction": "long" if t["dir"] == 1 else "short",
                    "entry_time_utc": t["entry_t"].isoformat(timespec="minutes"),
                    "entry_price": rnd(pair, t["entry"]), "stop_price": rnd(pair, t["stop"]),
                    "exit_time_utc": t["exit_t"].isoformat(timespec="minutes") if not t["open"] else "",
                    "exit_price": rnd(pair, t["exit"]) if not t["open"] else "",
                    "exit_reason": t.get("exit_reason", ""),
                    "result_R": round(t["r"], 2) if "r" in t else "",
                    "result_pips": round(t["pips"], 1) if "pips" in t else "",
                    "status": "open" if t["open"] else "closed",
                })


def render_dashboard(data, template_text):
    """Wrap the page fragment in a full web page, with the data filled in."""
    blob = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    page = template_text.replace("/*__DATA__*/null", blob)
    head, body = page.split("<!--BODY-->", 1)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            + head + "</head><body>" + body + "</body></html>")


def main():
    now = utc_now()
    rows = read_log(SIGNAL_LOG)
    print(f"{len(rows)} log rows, {len([r for r in rows if is_signal_run(r)])} signal runs")
    per_pair, failures = {}, []
    for pair in PAIRS:
        try:
            candles = get_candles(pair, "H1", H1_COUNT)
            daily = get_candles(pair, "D", D1_COUNT)
        except Exception as ex:
            failures.append(f"{pair}: {ex}")
            print("price history failed:", pair, ex)
            continue
        trades, markers = simulate(pair, signals_for(pair, rows), candles, daily, now)
        per_pair[pair] = {"candles": candles, "trades": trades, "markers": markers}
        print(pair, f"{len(candles)} candles, {len(trades)} paper trades")
    if failures:
        print("ERRORS:", " | ".join(failures))
        sys.exit(1)  # leave the previous page in place rather than publish a half-empty one
    write_trades_csv(TRADES_CSV, per_pair)
    data = build_data(rows, per_pair, now)
    with open(DATA_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    with open(DASHBOARD, "w", encoding="utf-8") as f:
        f.write(render_dashboard(data, TEMPLATE))
    print("Wrote", TRADES_CSV, DATA_JSON, DASHBOARD)


TEMPLATE = r"""<title>Trading control room</title>
<meta name="claude:viewport-fit-sides" content="cover">
<meta name="claude:search" content="Live paper-trading monitor for a forex news-signal bot on a practice account. Candlestick charts for EUR/USD, GBP/USD, USD/JPY and AUD/USD with hypothetical entries, stops and exits marked, a run log of the news agent, and test progress. Dark, phone-friendly dashboard. No real orders.">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap">
<style>
/* Layout: one column on a phone. Status strip, pair tabs, chart with readout, open position, trade list, news-agent feed, test progress. */
:root {
  --bg: #f4f5f8; --surface: #ffffff; --surface-2: #eceef3; --line: #dde0e8;
  --ink: #161a23; --ink-2: #4b5365; --ink-3: #6f778a;
  --up: #0f8f82; --down: #d4621f; --accent: #3d5afe; --warn: #b7791f; --bad: #c0392b; --good: #1b8a4c;
  --band: rgba(212,98,31,.10);
  --font: "Inter", system-ui, -apple-system, "Segoe UI", sans-serif;
  --mono: "JetBrains Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --bg: #0d1117; --surface: #151b24; --surface-2: #1d2531; --line: #263042;
  --ink: #e8ecf3; --ink-2: #aab3c5; --ink-3: #8993a8;
  --up: #2ec4b0; --down: #f08a47; --accent: #7b93ff; --warn: #e3b341; --bad: #f2776b; --good: #4cc38a;
  --band: rgba(240,138,71,.12); color-scheme: dark; } }
:root[data-theme="dark"] {
  --bg: #0d1117; --surface: #151b24; --surface-2: #1d2531; --line: #263042;
  --ink: #e8ecf3; --ink-2: #aab3c5; --ink-3: #8993a8;
  --up: #2ec4b0; --down: #f08a47; --accent: #7b93ff; --warn: #e3b341; --bad: #f2776b; --good: #4cc38a;
  --band: rgba(240,138,71,.12); color-scheme: dark; }
* { box-sizing: border-box; }
body { background: var(--bg); color: var(--ink); font: 14px/1.45 var(--font); margin: 0;
  padding-block: 16px 40px; padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }
.wrap { max-width: 880px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }
h1 { font-size: 20px; margin: 0; letter-spacing: -.01em; font-weight: 600; }
h2 { font-size: 13px; margin: 0 0 10px; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; color: var(--ink-2); }
.top { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; justify-content: space-between; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { font-size: 12px; padding: 3px 9px; border-radius: 999px; background: var(--surface-2); color: var(--ink-2); border: 1px solid var(--line); white-space: nowrap; }
.chip.safe { color: var(--good); border-color: currentColor; background: transparent; font-weight: 500; }
.chip.warn { color: var(--warn); border-color: currentColor; background: transparent; }
.banner { background: var(--surface-2); border: 1px dashed var(--warn); color: var(--ink); border-radius: 10px; padding: 10px 12px; font-size: 13px; }
.banner b { color: var(--warn); }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 14px; min-width: 0; }
.tabs { display: flex; gap: 6px; flex-wrap: wrap; }
.tab { font: 500 13px var(--font); color: var(--ink-2); background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 7px 12px; cursor: pointer; }
.tab[aria-selected="true"] { color: var(--ink); border-color: var(--accent); box-shadow: inset 0 -2px 0 var(--accent); }
.tab:focus-visible, .rng:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.bar { display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.rng-wrap { display: flex; gap: 4px; }
.rng { font: 500 12px var(--font); background: transparent; color: var(--ink-3); border: 1px solid var(--line); border-radius: 6px; padding: 4px 9px; cursor: pointer; }
.rng[aria-pressed="true"] { color: var(--ink); background: var(--surface-2); }
.price { font: 500 22px var(--mono); letter-spacing: -.02em; }
.readout { font: 12px var(--mono); color: var(--ink-2); min-height: 34px; overflow-wrap: anywhere; }
.readout b { color: var(--ink); font-weight: 500; }
#chart { width: 100%; height: 340px; display: block; touch-action: pan-y; }
#chart text { font: 10.5px var(--mono); fill: var(--ink-3); }
#chart .grid { stroke: var(--line); stroke-width: 1; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--ink-2); margin-top: 8px; }
.legend span { display: inline-flex; align-items: center; gap: 5px; }
.legend svg { width: 14px; height: 14px; }
.pos { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 10px 14px; }
.pos div > span { display: block; font-size: 11px; color: var(--ink-3); text-transform: uppercase; letter-spacing: .05em; }
.pos div > b { font: 500 15px var(--mono); }
.none { color: var(--ink-2); }
.list { display: flex; flex-direction: column; }
.row { padding: 10px 0; border-top: 1px solid var(--line); display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.row:first-child { border-top: 0; padding-top: 0; }
.row .l1 { display: flex; flex-wrap: wrap; gap: 4px 10px; justify-content: space-between; }
.row .l2 { color: var(--ink-2); font-size: 13px; overflow-wrap: anywhere; }
.num { font-family: var(--mono); font-variant-numeric: tabular-nums; }
.side { font-weight: 600; }
.pill { font-size: 11px; padding: 1px 7px; border-radius: 999px; border: 1px solid var(--line); color: var(--ink-2); margin-left: 6px; }
.pill.ok { color: var(--good); border-color: currentColor; } .pill.err { color: var(--bad); border-color: currentColor; }
.sc { display: inline-block; font: 12px var(--mono); padding: 0 6px; border-radius: 5px; background: var(--surface-2); margin-right: 4px; }
.meter { height: 8px; background: var(--surface-2); border-radius: 4px; overflow: hidden; margin: 6px 0 4px; }
.meter > i { display: block; height: 100%; background: var(--accent); border-radius: 4px; }
.kv { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 14px; margin-bottom: 10px; }
.kv span { display: block; font-size: 11px; color: var(--ink-3); text-transform: uppercase; letter-spacing: .05em; }
.kv b { font: 500 18px var(--mono); }
.small { font-size: 12.5px; color: var(--ink-2); }
details summary { cursor: pointer; font-weight: 500; color: var(--ink-2); }
details ul { margin: 8px 0 0; padding-left: 18px; color: var(--ink-2); } details li { margin: 3px 0; }
.empty { color: var(--ink-2); padding: 6px 0; }
.file { font-size: 12.5px; color: var(--ink-2); }
.file input { font: inherit; max-width: 100%; }
@media (prefers-reduced-motion: no-preference) { .meter > i { transition: width .4s; } }
</style>
<!--BODY-->
<div class="wrap">
  <div class="top">
    <h1>Trading control room</h1>
    <div class="chips" id="status"></div>
  </div>
  <div class="banner" id="sampleBanner" hidden><b>Sample data.</b> The candles and trades below are made up to show how the page looks. Real data replaces them once the bot's price history is connected.</div>

  <div class="tabs" role="tablist" id="tabs"></div>

  <section class="card">
    <div class="bar">
      <div><div class="price num" id="priceNow">–</div><div class="small" id="priceSub"></div></div>
      <div class="rng-wrap" id="ranges"></div>
    </div>
    <div class="readout" id="readout" aria-live="polite"></div>
    <svg id="chart" role="img" aria-label="Candlestick chart with paper trade entries and exits"></svg>
    <div class="legend" id="legend"></div>
  </section>

  <section class="card"><h2>Paper position</h2><div id="position"></div></section>
  <section class="card"><h2>Paper trades, this pair</h2><div class="list" id="trades"></div></section>
  <section class="card"><h2>News agent: latest checks</h2><div class="list" id="runs"></div></section>
  <section class="card"><h2>Test progress</h2><div id="progress"></div></section>

  <section class="card"><details><summary>How the paper trades work</summary>
    <ul>
      <li>Nothing here places an order. The bot only logs news scores, and this page replays what a simple rule <em>would</em> have done.</li>
      <li>A signal needs at least one non-zero currency score. A pair's direction is the first currency's score minus the second's.</li>
      <li>Entry is the price logged at the check. The stop sits one average daily range away. Exit is the stop, 24 hours later, or an opposite signal.</li>
      <li>Results are in R, where 1 R is the distance from entry to stop. Spread, slippage and financing are left out, so real results would be worse.</li>
      <li>Whether the news signal works is decided only by the written test plan, not by this page.</li>
      <li>All times are UTC, which matches UK time in winter.</li>
    </ul></details></section>

  <section class="card file" id="fileBox"><label for="file">Have a newer <b>chart_data.json</b>? Open it here to refresh this page:</label><br><input type="file" id="file" accept=".json,application/json"></section>
</div>

<script>
(function () {
  "use strict";
  var EMBEDDED = /*__DATA__*/null;
  var PAIR_NAMES = { EUR_USD: "EUR/USD", GBP_USD: "GBP/USD", USD_JPY: "USD/JPY", AUD_USD: "AUD/USD" };
  var DATA = EMBEDDED;
  var state = { pair: "EUR_USD", hours: 120, idx: null };
  var NS = "http://www.w3.org/2000/svg";
  var $ = function (id) { return document.getElementById(id); };

  try { var saved = JSON.parse(localStorage.getItem("tcr-state") || "{}"); if (PAIR_NAMES[saved.pair]) state.pair = saved.pair; if (saved.hours) state.hours = saved.hours; } catch (e) {}
  function persist() { try { localStorage.setItem("tcr-state", JSON.stringify({ pair: state.pair, hours: state.hours })); } catch (e) {} }

  var DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function fmtTime(t) { var d = new Date(t * 1000); return DAYS[d.getUTCDay()] + " " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()); }
  function fmtDay(t) { var d = new Date(t * 1000); return DAYS[d.getUTCDay()] + " " + d.getUTCDate(); }
  function ago(t) { var s = Math.max(0, Date.now() / 1000 - t), m = Math.round(s / 60); if (m < 90) return m + " min ago"; var h = Math.round(m / 60); if (h < 48) return h + " h ago"; return Math.round(h / 24) + " days ago"; }
  function fx(p, x) { return Number(x).toFixed(DATA.pairs[p].decimals); }
  function sgn(x, d) { return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(d); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function svg(tag, attrs, text) { var e = document.createElementNS(NS, tag); for (var k in attrs) e.setAttribute(k, attrs[k]); if (text != null) e.textContent = text; return e; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }

  // ----- status strip -----
  function drawStatus() {
    var s = $("status"); clear(s);
    s.appendChild(el("span", "chip safe", "Paper only · no orders"));
    s.appendChild(el("span", "chip", "Practice account"));
    var stale = (Date.now() / 1000 - DATA.generated) > 10 * 3600;
    s.appendChild(el("span", "chip" + (stale && !DATA.sample ? " warn" : ""), "Data updated " + ago(DATA.generated)));
    $("sampleBanner").hidden = !DATA.sample;
  }

  // ----- tabs and ranges -----
  function drawTabs() {
    var t = $("tabs"); clear(t);
    Object.keys(PAIR_NAMES).forEach(function (p) {
      if (!DATA.pairs[p]) return;
      var b = el("button", "tab", PAIR_NAMES[p]); b.type = "button"; b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", p === state.pair ? "true" : "false");
      b.addEventListener("click", function () { state.pair = p; state.idx = null; persist(); drawAll(); });
      var open = DATA.pairs[p].trades.some(function (x) { return x.open; });
      if (open) { var dot = el("span", "pill ok", "open"); b.appendChild(dot); }
      t.appendChild(b);
    });
    var r = $("ranges"); clear(r);
    [[48, "2d"], [120, "5d"], [336, "14d"]].forEach(function (x) {
      var b = el("button", "rng", x[1]); b.type = "button"; b.id = "rng" + x[0];
      b.setAttribute("aria-pressed", state.hours === x[0] ? "true" : "false");
      b.addEventListener("click", function () { state.hours = x[0]; state.idx = null; persist(); drawAll(); });
      r.appendChild(b);
    });
  }

  // ----- chart -----
  var view = null;
  function niceStep(range, n) { var raw = range / n, mag = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / mag; return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * mag; }
  function indexAtOrBefore(cs, t) { var lo = 0, hi = cs.length - 1, r = -1; while (lo <= hi) { var m = (lo + hi) >> 1; if (cs[m][0] <= t) { r = m; lo = m + 1; } else hi = m - 1; } return r; }

  function drawChart() {
    var P = DATA.pairs[state.pair], all = P.candles, host = $("chart"); clear(host);
    if (!all.length) { host.appendChild(svg("text", { x: 10, y: 24 }, "No price data yet")); return; }
    var lastT = all[all.length - 1][0], cutT = lastT - state.hours * 3600;
    var first = 0; while (first < all.length && all[first][0] < cutT) first++;
    var cs = all.slice(first), n = cs.length;
    var W = host.clientWidth || 600, H = 340, m = { l: 8, r: 58, t: 10, b: 24 };
    host.setAttribute("viewBox", "0 0 " + W + " " + H);
    var lo = Infinity, hi = -Infinity;
    cs.forEach(function (c) { if (c[3] < lo) lo = c[3]; if (c[2] > hi) hi = c[2]; });
    var tr = P.trades.filter(function (t) { return (t.exit_t || lastT) >= cs[0][0]; });
    tr.forEach(function (t) { [t.entry, t.stop].forEach(function (v) { if (v < lo) lo = v; if (v > hi) hi = v; }); });
    var pad2 = (hi - lo) * 0.06 || P.pip * 10; lo -= pad2; hi += pad2;
    var cw = W - m.l - m.r, ch = H - m.t - m.b, step = cw / Math.max(n, 1);
    function X(i) { return m.l + step * (i + 0.5); }
    function Y(v) { return m.t + ch * (1 - (v - lo) / (hi - lo)); }
    function xt(t) { var i = indexAtOrBefore(cs, t); if (i < 0) return null; var span = i + 1 < n ? cs[i + 1][0] - cs[i][0] : 3600; var f = Math.min(1, (t - cs[i][0]) / Math.max(span, 1)); return X(i) + step * f; }
    view = { cs: cs, X: X, step: step, m: m, W: W, H: H, P: P };

    // grid and price axis
    var ts = niceStep(hi - lo, 5);
    for (var v = Math.ceil(lo / ts) * ts; v <= hi; v += ts) {
      host.appendChild(svg("line", { class: "grid", x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }));
      host.appendChild(svg("text", { x: W - m.r + 6, y: Y(v) + 3.5 }, v.toFixed(P.decimals - (P.decimals > 3 ? 1 : 0))));
    }
    // day labels where the UTC day changes
    var prevDay = null, lastLabelX = -99;
    cs.forEach(function (c, i) {
      var d = Math.floor(c[0] / 86400);
      if (prevDay !== null && d !== prevDay) {
        var x = X(i) - step / 2;
        host.appendChild(svg("line", { class: "grid", x1: x, x2: x, y1: m.t, y2: H - m.b, "stroke-dasharray": "2 4" }));
        if (x - lastLabelX > 46) { host.appendChild(svg("text", { x: x + 3, y: H - 7 }, fmtDay(c[0]))); lastLabelX = x; }
      }
      prevDay = d;
    });

    // paper trade bands (entry to stop) under the candles
    tr.forEach(function (t) {
      var x1 = xt(t.entry_t), x2 = xt(t.exit_t || lastT);
      if (x1 === null) x1 = m.l; if (x2 === null) return;
      host.appendChild(svg("rect", { x: x1, y: Math.min(Y(t.entry), Y(t.stop)), width: Math.max(2, x2 - x1), height: Math.abs(Y(t.stop) - Y(t.entry)), fill: "var(--band)" }));
      host.appendChild(svg("line", { x1: x1, x2: x2, y1: Y(t.stop), y2: Y(t.stop), stroke: "var(--down)", "stroke-width": 1.2, "stroke-dasharray": "5 4" }));
    });

    // candles
    var bw = Math.max(1.6, Math.min(14, step * 0.62));
    cs.forEach(function (c, i) {
      var up = c[4] >= c[1], col = up ? "var(--up)" : "var(--down)", x = X(i);
      host.appendChild(svg("line", { x1: x, x2: x, y1: Y(c[2]), y2: Y(c[3]), stroke: col, "stroke-width": 1 }));
      var y1 = Y(Math.max(c[1], c[4])), hgt = Math.max(1, Math.abs(Y(c[1]) - Y(c[4])));
      host.appendChild(svg("rect", { x: x - bw / 2, y: y1, width: bw, height: hgt, fill: up ? "var(--surface)" : col, stroke: col, "stroke-width": 1.2, rx: 1 }));
    });

    // trade lines, entry and exit marks
    tr.forEach(function (t) {
      var x1 = xt(t.entry_t), x2 = xt(t.exit_t || lastT);
      var endV = t.open ? (t.last != null ? t.last : cs[n - 1][4]) : t.exit;
      if (x1 !== null && x2 !== null) host.appendChild(svg("line", { x1: x1, x2: x2, y1: Y(t.entry), y2: Y(endV), stroke: "var(--accent)", "stroke-width": 1.8 }));
      if (x1 !== null) {
        var y = Y(t.entry), s = 6, d = t.dir === 1 ? [x1, y - s * 1.2, x1 - s, y + s * .6, x1 + s, y + s * .6] : [x1, y + s * 1.2, x1 - s, y - s * .6, x1 + s, y - s * .6];
        host.appendChild(svg("polygon", { points: d.join(","), fill: "var(--accent)", stroke: "var(--surface)", "stroke-width": 1.5 }));
      }
      if (!t.open && x2 !== null) {
        var yy = Y(t.exit), q = 5;
        host.appendChild(svg("path", { d: "M" + (x2 - q) + "," + (yy - q) + "L" + (x2 + q) + "," + (yy + q) + "M" + (x2 - q) + "," + (yy + q) + "L" + (x2 + q) + "," + (yy - q), stroke: "var(--ink)", "stroke-width": 2.2, "stroke-linecap": "round" }));
      }
      if (x2 !== null && t.r != null) {
        var lx = Math.min(x2 + 8, W - m.r - 40), ly = Y(endV) - 9;
        host.appendChild(svg("text", { x: lx, y: Math.max(m.t + 10, ly), style: "fill:var(--ink);font-weight:500" }, (t.open ? "open " : "") + sgn(t.r, 1) + "R"));
      }
    });
    P.markers.forEach(function (mk) {
      var x = xt(mk.t); if (x === null || mk.t < cs[0][0]) return;
      var y = Y(mk.price);
      host.appendChild(svg("path", { d: "M" + x + "," + (y - 5) + "L" + (x + 5) + "," + y + "L" + x + "," + (y + 5) + "L" + (x - 5) + "," + y + "Z", fill: "none", stroke: "var(--accent)", "stroke-width": 1.5 }));
    });

    // last price line
    var lastC = cs[n - 1][4];
    host.appendChild(svg("line", { x1: m.l, x2: W - m.r, y1: Y(lastC), y2: Y(lastC), stroke: "var(--ink-3)", "stroke-width": 1, "stroke-dasharray": "1 3" }));
    host.appendChild(svg("rect", { x: W - m.r + 1, y: Y(lastC) - 8, width: m.r - 2, height: 16, rx: 3, fill: "var(--ink)" }));
    host.appendChild(svg("text", { x: W - m.r + 5, y: Y(lastC) + 3.5, style: "fill:var(--bg)" }, lastC.toFixed(P.decimals - (P.decimals > 3 ? 1 : 0))));

    // crosshair
    view.cross = svg("line", { y1: m.t, y2: H - m.b, stroke: "var(--ink-3)", "stroke-width": 1, visibility: "hidden" });
    host.appendChild(view.cross);
    $("priceNow").textContent = fx(state.pair, lastC);
    var first1 = cs[0][1], chg = lastC - first1;
    $("priceSub").textContent = PAIR_NAMES[state.pair] + " · " + sgn(chg / P.pip, 1) + " pips over this view · last candle " + fmtTime(cs[n - 1][0]) + " UTC";
    showReadout(state.idx == null ? n - 1 : state.idx, state.idx != null);
  }

  function showReadout(i, active) {
    var v = view, P = v.P, c = v.cs[i], r = $("readout"); clear(r);
    if (!c) return;
    var line = el("div"); line.innerHTML = "";
    var b = function (t) { var e = el("b", null, t); return e; };
    line.appendChild(document.createTextNode(fmtTime(c[0]) + " UTC  O ")); line.appendChild(b(fx(state.pair, c[1])));
    line.appendChild(document.createTextNode("  H ")); line.appendChild(b(fx(state.pair, c[2])));
    line.appendChild(document.createTextNode("  L ")); line.appendChild(b(fx(state.pair, c[3])));
    line.appendChild(document.createTextNode("  C ")); line.appendChild(b(fx(state.pair, c[4])));
    r.appendChild(line);
    var t0 = c[0], t1 = c[0] + 3600, notes = [];
    P.trades.forEach(function (t) {
      var side = t.dir === 1 ? "long" : "short";
      if (t.entry_t >= t0 && t.entry_t < t1) notes.push("Paper " + side + " opened at " + fx(state.pair, t.entry) + ", stop " + fx(state.pair, t.stop));
      if (!t.open && t.exit_t >= t0 && t.exit_t < t1) notes.push("Paper " + side + " closed at " + fx(state.pair, t.exit) + " (" + t.exit_reason + "), " + sgn(t.r, 2) + "R");
    });
    P.markers.forEach(function (mk) { if (mk.t >= t0 && mk.t < t1) notes.push("Signal " + (mk.dir === 1 ? "up" : "down") + ": " + (mk.why === "repeat" ? "already in a trade, no change" : "no trade (" + mk.why + ")")); });
    if (notes.length) r.appendChild(el("div", null, notes.join(" · ")));
    else if (!active) r.appendChild(el("div", null, "Tap or hover the chart to read a candle."));
  }

  function bindChart() {
    var host = $("chart");
    function at(ev) {
      if (!view) return;
      var rect = host.getBoundingClientRect(), x = (ev.clientX - rect.left) * (view.W / rect.width);
      var i = Math.round((x - view.m.l) / view.step - 0.5); i = Math.max(0, Math.min(view.cs.length - 1, i));
      state.idx = i; view.cross.setAttribute("x1", view.X(i)); view.cross.setAttribute("x2", view.X(i)); view.cross.setAttribute("visibility", "visible");
      showReadout(i, true);
    }
    host.addEventListener("pointermove", at); host.addEventListener("pointerdown", at);
    host.addEventListener("pointerleave", function (ev) { if (ev.pointerType === "mouse") { state.idx = null; if (view) { view.cross.setAttribute("visibility", "hidden"); showReadout(view.cs.length - 1, false); } } });
  }

  function drawLegend() {
    var l = $("legend"); clear(l);
    function item(inner, text) { var s = el("span"); var g = svg("svg", { viewBox: "0 0 14 14" }); g.innerHTML = inner; s.appendChild(g); s.appendChild(document.createTextNode(text)); l.appendChild(s); }
    item('<rect x="3" y="3" width="8" height="8" fill="var(--surface)" stroke="var(--up)" stroke-width="1.5"/>', "Price rose");
    item('<rect x="3" y="3" width="8" height="8" fill="var(--down)" stroke="var(--down)" stroke-width="1.5"/>', "Price fell");
    item('<polygon points="7,2 2,11 12,11" fill="var(--accent)"/>', "Paper long in");
    item('<polygon points="7,12 2,3 12,3" fill="var(--accent)"/>', "Paper short in");
    item('<path d="M3 3L11 11M3 11L11 3" stroke="var(--ink)" stroke-width="2"/>', "Paper exit");
    item('<line x1="1" x2="13" y1="7" y2="7" stroke="var(--down)" stroke-dasharray="3 2"/>', "Stop");
    item('<path d="M7 2L12 7L7 12L2 7Z" fill="none" stroke="var(--accent)" stroke-width="1.5"/>', "Repeat signal");
  }

  // ----- position and trades -----
  function drawPosition() {
    var P = DATA.pairs[state.pair], box = $("position"); clear(box);
    var open = P.trades.filter(function (t) { return t.open; })[0];
    if (!open) { box.appendChild(el("div", "none", "No open paper trade on " + PAIR_NAMES[state.pair] + ". The bot is waiting for a news signal.")); return; }
    var g = el("div", "pos");
    function cell(k, v) { var d = el("div"); d.appendChild(el("span", null, k)); d.appendChild(el("b", null, v)); g.appendChild(d); }
    cell("Side", open.dir === 1 ? "Long (up)" : "Short (down)"); cell("Opened", fmtTime(open.entry_t));
    cell("Entry", fx(state.pair, open.entry)); cell("Stop", fx(state.pair, open.stop));
    cell("Latest", open.last != null ? fx(state.pair, open.last) : "–"); cell("Now", open.r != null ? sgn(open.r, 2) + " R" : "–");
    cell("Closes by", fmtTime(open.entry_t + 86400));
    box.appendChild(g);
    box.appendChild(el("div", "small", "Why: " + (open.reason || "no reason recorded")));
  }

  function drawTrades() {
    var P = DATA.pairs[state.pair], box = $("trades"); clear(box);
    var list = P.trades.slice().reverse().slice(0, 15);
    if (!list.length) { box.appendChild(el("div", "empty", "No paper trades yet. A trade appears when a news check gives this pair a signal.")); return; }
    list.forEach(function (t) {
      var row = el("div", "row"), a = el("div", "l1");
      var left = el("span"); left.appendChild(el("span", "side", t.dir === 1 ? "Long" : "Short")); left.appendChild(document.createTextNode(" · " + fmtTime(t.entry_t))); a.appendChild(left);
      a.appendChild(el("span", "num", t.r != null ? (t.open ? "open " : "") + sgn(t.r, 2) + " R" + (t.pips != null ? "  (" + sgn(t.pips, 1) + " pips)" : "") : ""));
      var b = el("div", "l2", fx(state.pair, t.entry) + " → " + (t.open ? "open" : fx(state.pair, t.exit) + " · " + t.exit_reason));
      row.appendChild(a); row.appendChild(b); box.appendChild(row);
    });
  }

  // ----- news agent feed and progress -----
  function drawRuns() {
    var box = $("runs"); clear(box);
    if (!DATA.runs.length) { box.appendChild(el("div", "empty", "No checks logged yet.")); return; }
    DATA.runs.slice(0, 12).forEach(function (r) {
      var row = el("div", "row"), a = el("div", "l1"), left = el("span", "num", fmtTime(r.t));
      var pill = el("span", "pill " + (r.status === "ok" ? "ok" : "err"), r.status === "ok" ? (r.signal ? "signal" : "quiet") : "error"); left.appendChild(pill); a.appendChild(left);
      var sc = el("span"); var any = false;
      ["USD", "EUR", "GBP", "JPY", "AUD"].forEach(function (c) { var v = r.scores[c]; if (v) { any = true; sc.appendChild(el("span", "sc", c + " " + sgn(v, 0))); } });
      if (!any) sc.appendChild(el("span", "small", "all 0")); a.appendChild(sc);
      row.appendChild(a);
      row.appendChild(el("div", "l2", r.status === "ok" ? (r.reason || "") + (r.n_new !== "" ? "  (" + r.n_new + " new items)" : "") : "Problem: " + (r.errors || "unknown")));
      box.appendChild(row);
    });
  }

  function drawProgress() {
    var p = DATA.progress, box = $("progress"); clear(box);
    var kv = el("div", "kv");
    function cell(k, v) { var d = el("div"); d.appendChild(el("span", null, k)); d.appendChild(el("b", null, String(v))); kv.appendChild(d); }
    cell("Checks run", p.runs); cell("Failed checks", p.errors); cell("Signal checks", p.signal_runs); cell("Open paper trades", p.open_trades);
    box.appendChild(kv);
    var pct = Math.min(100, Math.round(100 * p.signal_runs_24h_old / 50));
    box.appendChild(el("div", "small", "Signal checks old enough to score (24 h): " + p.signal_runs_24h_old + " of the 50 needed"));
    var m = el("div", "meter"), i = el("i"); i.style.width = pct + "%"; m.appendChild(i); box.appendChild(m);
    if (p.total_r != null) box.appendChild(el("div", "small", "Closed paper trades: " + p.closed_trades + ". Total " + sgn(p.total_r, 1) + " R, " + p.wins + " winners. Before costs. The written test, not this number, decides."));
    else box.appendChild(el("div", "small", "Closed paper trades: " + p.closed_trades + " of " + p.needed_closed + ". Totals and win rate stay hidden until then, so an early lucky or unlucky streak does not mislead. Each trade above is still shown."));
  }

  function drawAll() { drawStatus(); drawTabs(); drawLegend(); drawChart(); drawPosition(); drawTrades(); drawRuns(); drawProgress(); }

  // ----- loading a newer file -----
  $("file").addEventListener("change", function (ev) {
    var f = ev.target.files && ev.target.files[0]; if (!f) return;
    var rd = new FileReader();
    rd.onload = function () { try { var d = JSON.parse(rd.result); if (!d.pairs || !d.progress) throw new Error("not a chart_data.json file"); DATA = d; if (!DATA.pairs[state.pair]) state.pair = Object.keys(DATA.pairs)[0]; state.idx = null; drawAll(); } catch (e) { alert_("Could not read that file: " + e.message); } };
    rd.readAsText(f);
  });
  function alert_(msg) { var b = $("sampleBanner"); b.hidden = false; b.textContent = msg; }

  if (!DATA) { $("status").appendChild(el("span", "chip warn", "No data yet")); return; }
  if (!DATA.pairs[state.pair]) state.pair = Object.keys(DATA.pairs)[0];
  bindChart(); drawAll();
  var rt; window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(drawChart, 120); });
})();
</script>
"""

if __name__ == "__main__":
    main()
