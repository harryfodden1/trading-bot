"""
Positioning logger (Part B of EVALUATION_PLAN.md). Runs on GitHub Actions.

THIS SCRIPT PLACES NO ORDERS AND TRADES NOTHING. It only reads public data and, later,
price history from the OANDA practice server, and writes log files.

What it does each run:
  1. Downloads the latest weekly Commitments of Traders report from the US regulator
     (CFTC, "Traders in Financial Futures", futures only). No key is needed.
  2. For EUR, GBP, JPY and AUD futures it works out how Leveraged Funds are positioned:
     net position (long minus short) as a percent of open interest.
  3. If a report it has not logged before has appeared, it adds ONE row to
     positioning_log.csv. The signal is the CHANGE in that net percent since the previous
     week's report. Since 16 December 2026 the CFTC publishes twice a week; only the Friday
     report counts (see friday_reports and the amendment in EVALUATION_PLAN.md). Rising net long in EUR, GBP or AUD futures predicts the pair goes up.
     Rising net long in JPY futures predicts USD/JPY goes down.
  4. For rows that are more than 7 days old it adds the outcome to positioning_scored.csv
     (price 7 days later, and the "last 7 days' move continues" baseline).
  5. Writes positioning_status.json so the control room can show whether it is running.

It does NOT print hit rates. Part B of the plan says not to look until the review date.

Secrets (GitHub repository secrets): OANDA_TOKEN (practice account) for step 4 only.
"""
import csv
import datetime as dt
import json
import os
import re
import sys

import requests

CFTC_URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"  # TFF, futures only
OANDA_BASE = "https://api-fxpractice.oanda.com/v3"  # practice server only
LOG = "positioning_log.csv"
SCORED = "positioning_scored.csv"
STATUS = "positioning_status.json"
HTTP_TIMEOUT = 30
LOOKBACK_DAYS = 35

# CFTC contract market codes, with name patterns as a backup if the code field ever changes.
CURRENCIES = {
    "EUR": ("099741", re.compile(r"^EURO FX - ")),
    "GBP": ("096742", re.compile(r"^BRITISH POUND( STERLING)? - ")),
    "JPY": ("097741", re.compile(r"^JAPANESE YEN - ")),
    "AUD": ("232741", re.compile(r"^AUSTRALIAN DOLLAR - ")),
}
# pair: (currency whose futures it follows, +1 if the pair moves with the futures, -1 if against)
PAIRS = {"EUR_USD": ("EUR", 1), "GBP_USD": ("GBP", 1), "USD_JPY": ("JPY", -1), "AUD_USD": ("AUD", 1)}
PIP = {"EUR_USD": 0.0001, "GBP_USD": 0.0001, "AUD_USD": 0.0001, "USD_JPY": 0.01}

HORIZON = dt.timedelta(days=7)
MATURE_AFTER = HORIZON + dt.timedelta(hours=2)   # the 7-day price must be a finished candle
MAX_GAP = dt.timedelta(days=4)                   # a price this far after the target is "no data"

FIELDS = {  # the data set's column names; the first one found is used
    "date": ["report_date_as_yyyy_mm_dd"],
    "name": ["market_and_exchange_names"],
    "code": ["cftc_contract_market_code"],
    "oi": ["open_interest_all"],
    "long": ["lev_money_positions_long_all", "lev_money_positions_long"],
    "short": ["lev_money_positions_short_all", "lev_money_positions_short"],
}

LOG_COLUMNS = (["logged_at", "report_date", "status", "error"]
               + [f"{c}_{k}" for c in CURRENCIES for k in ("net_pct", "chg_pct")]
               + [f"{p}_dir" for p in PAIRS])
SCORED_COLUMNS = ["report_date", "pair", "dir", "entry_t", "entry", "exit_t", "exit",
                  "move_pips", "hit", "baseline_dir", "baseline_hit"]


# ----- small helpers -----
def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(s):
    s = s.strip().replace("Z", "+00:00")
    m = re.match(r"^(.*?)(\.\d+)?(\+00:00)?$", s)
    base = m.group(1)
    frac = (m.group(2) or "")[:7]
    return dt.datetime.fromisoformat(base + frac).replace(tzinfo=dt.timezone.utc)


def sign(x):
    return (x > 0) - (x < 0)


def pick(row, names):
    for n in names:
        if n in row and row[n] not in (None, ""):
            return row[n]
    return None


# ----- the CFTC report -----
def fetch_cftc_rows(today=None):
    """Raw rows for the last few weeks (all markets), newest first."""
    today = today or now_utc()
    since = (today - dt.timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%dT00:00:00.000")
    r = requests.get(CFTC_URL, params={
        "$where": f"report_date_as_yyyy_mm_dd > '{since}'",
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": 5000,
    }, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def positions_by_week(raw):
    """{currency: {report_date: net percent of open interest}}. Raises a clear error on surprises."""
    out = {c: {} for c in CURRENCIES}
    if not raw:
        raise RuntimeError("the CFTC data set returned no rows")
    missing = [k for k, names in FIELDS.items() if k not in ("code", "name") and not any(n in raw[0] for n in names)]
    if missing:
        raise RuntimeError("expected columns not found: " + ", ".join(missing)
                           + ". Columns seen: " + ", ".join(sorted(raw[0].keys())[:60]))
    for row in raw:
        code = pick(row, FIELDS["code"])
        name = (pick(row, FIELDS["name"]) or "").upper()
        for cur, (want_code, pattern) in CURRENCIES.items():
            if (code is not None and str(code).strip() == want_code) or (code is None and pattern.match(name)):
                oi = float(pick(row, FIELDS["oi"]))
                if oi <= 0:
                    continue
                net = float(pick(row, FIELDS["long"])) - float(pick(row, FIELDS["short"]))
                out[cur][pick(row, FIELDS["date"])[:10]] = round(100.0 * net / oi, 4)
    return out


def iso_week(date):
    return tuple(dt.date.fromisoformat(date).isocalendar())[:2]


def friday_reports(dates):
    """One report date per week: the one published on Friday. Since 16 December 2026 Monday's
    positions come out on Wednesday (ignored here) and Wednesday's on Friday (used). Before that
    the single Friday report held Tuesday's positions, so any day but Monday is accepted."""
    by_week = {}
    for d in sorted(dates):
        if dt.date.fromisoformat(d).weekday() != 0:
            by_week[iso_week(d)] = d
    return sorted(by_week.values())


def latest_signal(weeks):
    """The newest Friday report that all four currencies share, and the Friday report before it."""
    common = friday_reports(set.intersection(*[set(d) for d in weeks.values()])) if weeks else []
    if len(common) < 2:
        raise RuntimeError("need two shared weekly reports for EUR, GBP, JPY and AUD; found %d: %s" % (
            len(common), {c: sorted(d)[-2:] for c, d in weeks.items()}))
    cur, prev = common[-1], common[-2]
    row = {"report_date": cur}
    for c in CURRENCIES:
        net, chg = weeks[c][cur], round(weeks[c][cur] - weeks[c][prev], 4)
        row[f"{c}_net_pct"], row[f"{c}_chg_pct"] = net, chg
    for pair, (c, flip) in PAIRS.items():
        row[f"{pair}_dir"] = sign(row[f"{c}_chg_pct"]) * flip
    return row


# ----- the log -----
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_csv(path, columns, row):
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def log_new_report(raw, logged_at, path=LOG):
    """Adds a row if the newest Friday report is new (one per week). Returns (report_date, added?)."""
    sig = latest_signal(positions_by_week(raw))
    if any(r["status"] == "ok" and iso_week(r["report_date"]) == iso_week(sig["report_date"]) for r in read_csv(path)):
        return sig["report_date"], False
    sig.update({"logged_at": iso(logged_at), "status": "ok", "error": ""})
    append_csv(path, LOG_COLUMNS, sig)
    return sig["report_date"], True


# ----- scoring old rows -----
def candle_at_or_after(pair, when):
    """Open of the first finished hourly candle at or after `when`, as (time, price); None if no data."""
    token = os.environ.get("OANDA_TOKEN")
    if not token:
        raise RuntimeError("OANDA_TOKEN is not set")
    r = requests.get(f"{OANDA_BASE}/instruments/{pair}/candles",
                     headers={"Authorization": f"Bearer {token}"},
                     params={"granularity": "H1", "price": "M", "count": 2,
                             "from": when.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")},
                     timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    for c in r.json().get("candles", []):
        t = parse_time(c["time"])
        if c.get("complete", True) and t >= when:
            return (t, float(c["mid"]["o"])) if t - when <= MAX_GAP else None
    return None


def score_rows(now, price_at=candle_at_or_after, log_path=LOG, scored_path=SCORED):
    """Adds outcomes for rows that are old enough. Safe to run every time: it never repeats a row."""
    done = {(r["report_date"], r["pair"]) for r in read_csv(scored_path)}
    added = 0
    for row in read_csv(log_path):
        if row["status"] != "ok":
            continue
        logged = parse_time(row["logged_at"])
        if now < logged + MATURE_AFTER:
            continue
        for pair in PAIRS:
            d = int(float(row.get(f"{pair}_dir") or 0))
            if d == 0 or (row["report_date"], pair) in done:
                continue
            entry, exit_, prior = price_at(pair, logged), price_at(pair, logged + HORIZON), price_at(pair, logged - HORIZON)
            if entry is None or exit_ is None:
                continue  # try again on a later run
            move = exit_[1] - entry[1]
            base = sign(entry[1] - prior[1]) if prior else 0
            append_csv(scored_path, SCORED_COLUMNS, {
                "report_date": row["report_date"], "pair": pair, "dir": d,
                "entry_t": iso(entry[0]), "entry": entry[1], "exit_t": iso(exit_[0]), "exit": exit_[1],
                "move_pips": round(move / PIP[pair], 1),
                "hit": "" if move == 0 else int(sign(move) == d),
                "baseline_dir": base,
                "baseline_hit": "" if (move == 0 or base == 0) else int(sign(move) == base),
            })
            added += 1
    return added


# ----- main -----
def write_status(**kw):
    kw["checked_at"] = iso(now_utc())
    with open(STATUS, "w", encoding="utf-8") as f:
        json.dump(kw, f, indent=1)
        f.write("\n")


def main():
    try:
        raw = fetch_cftc_rows()
        report, added = log_new_report(raw, now_utc())
    except Exception as e:  # logged as an error row so a failure is visible, never silent
        msg = str(e).replace("\n", " ")[:300]
        rows = read_csv(LOG)
        if not (rows and rows[-1]["status"] == "error" and rows[-1]["error"] == msg):  # don't repeat the same error
            append_csv(LOG, LOG_COLUMNS, {"logged_at": iso(now_utc()), "report_date": "", "status": "error", "error": msg})
        write_status(status="error", error=msg)
        print("Positioning check failed:", msg)
        return 1
    print("Latest report %s: %s" % (report, "new row added" if added else "already logged"))
    scored, err = 0, ""
    try:
        scored = score_rows(now_utc())
    except Exception as e:
        err = str(e)[:200]
        print("Scoring skipped this time:", err)
    print("Outcomes added: %d" % scored)
    write_status(status="ok", latest_report=report, logged_new=added, outcomes_added=scored, scoring_error=err)
    return 0


if __name__ == "__main__":
    sys.exit(main())
