# Evaluation plan

This file holds two separate tests: **Part A, the news signal** (below) and **Part B, the
positioning signal** (at the end). Each is judged on its own.

## Part A: news signal

Written on 12 December 2026, **before any version 2 data exists**. The test below is
fixed now so the rules can't be bent to fit the results later. Any change to this plan
must be dated and explained, and must happen before the review.

## Data used

- Only rows in `news_signal_log_v2.csv` with `status = ok`.
- Version 1 rows (`news_signal_log.csv`) are excluded, because they could score the
  same news more than once.
- A **signal run** is a row where at least one currency score is not 0.

## What counts as a prediction

For each signal run, each of the four pairs gets a predicted direction from the
currency scores. For pair X/Y, the direction is the sign of (score of X minus score of Y).

| Pair | Predicted up when |
|---|---|
| EUR/USD | EUR score > USD score |
| GBP/USD | GBP score > USD score |
| USD/JPY | USD score > JPY score |
| AUD/USD | AUD score > USD score |

Pairs where the two scores are equal are not predictions and are skipped.

## Measuring the outcome

- **Start price:** the mid price logged in that row.
- **End price:** the OANDA mid price **24 hours later**. If the market is closed at
  that moment (a weekend), use the first price after it reopens.
- **Hit:** the price moved in the predicted direction. An exact zero move is skipped.

## Pass mark

Pairs in the same run move together, so they are not independent. The main test
therefore counts **one vote per signal run**:

- A run **wins** if more than half of its pair predictions were hits, and **loses** if
  fewer than half were. Exactly half is a tie and is skipped.
- A run that wins or loses is a **decided run**.

The signal **passes** only if all of these are true:

1. At least **50 decided runs**.
2. The win rate beats a coin flip with one-sided binomial p < 0.05. With 50 decided
   runs that means at least **32 wins (64%)**. With 100 it means at least 59 (59%).
3. Across all pair predictions, the hit rate is at least **55%**.
4. It beats a simple baseline: "predict that the last 24 hours' move continues", tested
   on the same runs and pairs. This checks that the AI isn't just repeating a move that
   had already happened.

Anything less is a **fail**.

## When to review

- **Progress checks** (7 January and 4 March 2027): confirm that runs happen and errors
  are rare, and count signal runs. **Don't look at hit rates at these checks.**
- **Results review:** when there are 50 decided runs, or on **4 June 2027**, whichever
  comes first. If there are fewer than 50 by then, the result is **inconclusive**. Decide
  then whether to keep collecting or stop.

## What a pass would and would not mean

A pass means the scores predicted 24-hour direction better than chance on this sample.
It does not mean a trading strategy would make money after spreads, slippage and
financing. That would be a separate test, run on the demo account only.

---

## Part B: positioning signal

Written on **14 December 2026**, **before any positioning data has been logged**. Same
rules as Part A: the test is fixed now, and any change must be dated, explained and made
before the review.

### What it is

Each week the US regulator (CFTC) publishes the Commitments of Traders report. Part B
uses the **Traders in Financial Futures** table, **futures only**, and one trader group
only: **Leveraged Funds** (hedge funds and similar). It does not use any other group, and
that choice is not to be changed after the first row is logged.

For each of EUR, GBP, JPY and AUD futures:

- **Net position** = Leveraged Funds long minus short, as a percent of open interest.
- **Signal** = this week's net position minus last week's, in percent points.

### What counts as a prediction

| Pair | Predicted up when |
|---|---|
| EUR/USD | EUR net position rose |
| GBP/USD | GBP net position rose |
| USD/JPY | JPY net position **fell** (JPY futures fall when USD/JPY rises) |
| AUD/USD | AUD net position rose |

Predicted down when the opposite is true. If the net position did not change at all, there
is no prediction for that pair that week.

### Data used

- Only rows in `positioning_log.csv` with `status = ok`. One row is logged per new weekly
  report, the first time the bot sees it. Missed or late runs do not matter, because the
  row simply appears on a later run.
- Old reports are **not** back-filled. Only reports that appear from now on count.
- Outcomes come from `positioning_scored.csv`, written by the same script.

### Measuring the outcome

- **Start price:** the OANDA mid **open of the first finished hourly candle at or after the
  moment the row was logged**. The report is published on Fridays and describes the
  Tuesday before, so in practice the start is the next scheduled run, often a Monday
  morning. The data is already about six days old at that point. That is part of what is
  being tested.
- **End price:** the same measure **7 days after the start**. If the market is closed at
  that moment, the first finished candle after it reopens. A price more than 4 days late
  counts as missing, and that prediction is skipped.
- **Hit:** the price moved in the predicted direction. An exact zero move is skipped.

### Pass mark

The four pairs in one week move together, so the main test counts **one vote per weekly
report**:

- A week **wins** if more than half of its pair predictions were hits, and **loses** if
  fewer than half were. Exactly half is a tie and is skipped.
- A week that wins or loses is a **decided week**.

The signal **passes** only if all of these are true:

1. At least **26 decided weeks**.
2. The win rate beats a coin flip with one-sided binomial p < 0.05. Wins needed:

   | Decided weeks | Wins needed |
   |---|---|
   | 26 | 18 (69%) |
   | 30 | 20 (67%) |
   | 35 | 23 (66%) |
   | 40 | 26 (65%) |
   | 52 | 33 (63%) |

3. Across all pair predictions, the hit rate is at least **55%**.
4. It beats a simple baseline: "predict that the last 7 days' move continues" (using the
   price 7 days before the start, against the start price), tested on the same
   predictions. Its hit rate must be higher than the baseline's.

Anything less is a **fail**.

### When to review

- **Progress checks** (7 January and 4 March 2027): confirm the weekly rows are appearing
  and errors are rare. **Don't look at hit rates or at `positioning_scored.csv`.**
- **Results review:** when there are 26 decided weeks, or on **31 July 2027**, whichever
  comes first. Fewer than 26 decided weeks by then means the result is **inconclusive**.
  Decide then whether to keep collecting or stop.

### What a pass would and would not mean

This is a small sample: about half a year of weekly data. A pass would be weak evidence
that fund positioning changes pointed the right way, no more. It would not show that a
trading strategy would make money after spreads, slippage and financing. That would be a
separate test, on the demo account only. A fail is a useful result too.


### Amendment, 21 December 2026: only the Friday report counts

Approved by Harry on 21 December 2026, before the review and before any outcome had been
scored or looked at.

**Why.** From 16 December 2026 the CFTC publishes this report twice a week: Monday's positions
on Wednesday, and Wednesday's positions on Friday. This test was written for one report a week.
Counting both would fill it about twice as fast with overlapping predictions, and would measure
changes over two to five days instead of a week.

**What changes.**
- Only the Friday report counts, at most one per calendar week. The Wednesday report (Monday's
  positions) is ignored.
- The signal is this Friday report's net position minus that of the last Friday report before
  it. The report of 16 December is compared with 8 December, the last under the old schedule.
- If a week has no Friday report, that week has no prediction, and the next one is compared with
  the last Friday report available.
- "Weekly report" in Part B now means this Friday report. Its positions are from Wednesday, no
  longer Tuesday.

**Rows already logged.** The 8 December row is unchanged. The rows for 14 December (a Wednesday
report) and 16 December (compared with that Wednesday report) are kept in the log but marked
`superseded` and do not count. The bot logs the 16 December report again on its next run, with
that run's time as the start, so the prediction still comes before its outcome.

**What does not change.** The pairs, the direction rule, the 7-day measure, the pass marks, the
26 decided weeks and the review dates.
